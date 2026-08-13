"""Anthropic 兼容 Provider 适配器。

规格依据：第 3 章（Provider 类型）、第 9.5 节（所有模型调用必须经过本项目
自己的 Model Provider Adapter）、第 25.1.1 节（Base URL 拼接规则）、
第 23.1 节（错误处理）、第 19.3 节（日志不记完整 Key 与完整 prompt）。

## Base URL 拼接（规格 25.1.1，一类高频误诊来源）

配置里存的是协议加主机，例如 `https://example.com`，末尾不带 `/`、不带 `/v1`。
请求路径由本模块统一补全为 `/v1/messages`。两边都带 `/v1` 会拼出
`/v1/v1/messages`，上游返回 404，然后被误报成「模型不存在」。

因此：
- 存库前经 `normalize_base_url()` 去尾（`model_config_store` 负责）
- 拼接时只加一次 `/v1`（本模块负责）
- 404 的错误信息必须带上实际请求 URL（规格 25.1.1 第 5 条）

这套规则同样适用于 Anthropic 兼容的第三方中转站——本项目的实际使用场景。
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx

from providers.base import (
    CompletionRequest,
    CompletionResponse,
    ModelProvider,
    ProviderError,
    ProviderErrorType,
    TokenUsage,
)

logger = logging.getLogger("novel_os.providers.anthropic")

#: Anthropic API 版本头。不是模型名，是协议版本，可以写死。
_API_VERSION = "2023-06-01"

#: 默认超时。规格 23.1 要求超时时间可配置。
DEFAULT_TIMEOUT_SECONDS = 120.0


class AnthropicProvider(ModelProvider):
    """走 `/v1/messages` 的 Provider。

    覆盖 Anthropic 官方 API 与 Anthropic 兼容的第三方中转站。
    """

    provider_type = "anthropic"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """
        Args:
            base_url: 已规范化的 Base URL（无尾斜杠、无 `/v1`）。
            api_key: 明文 Key。**只用于构造请求头，不存字段、不写日志。**
            transport: 测试注入 `httpx.MockTransport` 用。
                生产环境传 None，走真实网络。
        """
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._timeout = timeout_seconds
        self._transport = transport

    # ---------- URL ----------

    @property
    def messages_url(self) -> str:
        """`/v1/messages`。只加一次 `/v1`（规格 25.1.1 第 2 条）。"""
        return f"{self._base_url}/v1/messages"

    @property
    def count_tokens_url(self) -> str:
        return f"{self._base_url}/v1/messages/count_tokens"

    # ---------- 请求构造 ----------

    def _headers(self) -> dict[str, str]:
        """Anthropic 用 `x-api-key`，不是 Bearer。"""
        return {
            "x-api-key": self._api_key,
            "anthropic-version": _API_VERSION,
            "content-type": "application/json",
        }

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=self._timeout,
            transport=self._transport,
        )

    def _build_payload(self, request: CompletionRequest) -> dict[str, Any]:
        """把本项目的请求契约转成 Anthropic 的请求体。

        协议差异由这里消化，调用方不需要知道。
        """
        payload: dict[str, Any] = {
            "model": request.model_name,
            "max_tokens": request.max_output_tokens,
            "messages": list(request.messages),
        }

        # Anthropic 的 system 是顶层字段，不是 messages 里的一条。
        if request.system_prompt:
            payload["system"] = request.system_prompt
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.top_p is not None:
            payload["top_p"] = request.top_p
        if request.stream:
            payload["stream"] = True

        # Anthropic 没有 response_format 参数。结构化输出靠 prompt 里的
        # schema 说明 + 本项目的 Pydantic 校验（规格 17.5 的三次重试策略）。
        # 这里刻意不用 tool calling 硬套 schema：那会改变模型的输出行为，
        # 与「Agent 只输出结构化 JSON」的契约反而更难对齐。

        return payload

    # ---------- 错误分类 ----------

    def _classify_error(self, response: httpx.Response, url: str) -> ProviderError:
        """把 HTTP 错误映射成带中文文案的 ProviderError（规格 23.1）。"""
        status = response.status_code
        detail = self._extract_error_detail(response)

        if status in (401, 403):
            return ProviderError(
                ProviderErrorType.AUTH_FAILED,
                f"鉴权失败（{detail}）。请检查该 Provider 的 API Key 是否正确、是否已过期。",
                request_url=url,
                status_code=status,
            )

        if status == 404:
            # 规格 25.1.1 第 5 条：404 时必须给出实际请求 URL，
            # 否则会被误诊成「模型不存在」。
            return ProviderError(
                ProviderErrorType.NOT_FOUND,
                (
                    f"上游返回 404（{detail}）。请先确认 Base URL 是否多写了 /v1"
                    "（配置里只应填协议加主机），再确认模型名是否正确。"
                ),
                request_url=url,
                status_code=status,
            )

        if status == 429:
            return ProviderError(
                ProviderErrorType.RATE_LIMITED,
                f"触发限流（{detail}）。请稍后重试，或降低并发运行的 Agent 数量。",
                request_url=url,
                status_code=status,
            )

        if status >= 500:
            return ProviderError(
                ProviderErrorType.NETWORK,
                f"上游服务返回 {status}（{detail}）。这通常是服务商侧的问题，稍后重试。",
                request_url=url,
                status_code=status,
            )

        return ProviderError(
            ProviderErrorType.UNKNOWN,
            f"请求失败，状态码 {status}（{detail}）。",
            request_url=url,
            status_code=status,
        )

    @staticmethod
    def _extract_error_detail(response: httpx.Response) -> str:
        """从错误响应里取可读信息。

        截断到 300 字符：错误体可能很长，也可能回显了请求内容，
        而日志不得记录完整 prompt（规格 19.3）。
        """
        try:
            body = response.json()
        except Exception:  # noqa: BLE001
            return response.text[:300] or "无响应内容"

        if isinstance(body, dict):
            error = body.get("error")
            if isinstance(error, dict):
                message = error.get("message") or error.get("type")
                if message:
                    return str(message)[:300]
            if body.get("message"):
                return str(body["message"])[:300]

        return json.dumps(body, ensure_ascii=False)[:300]

    # ---------- ModelProvider 接口 ----------

    async def complete(self, request: CompletionRequest) -> CompletionResponse:
        url = self.messages_url
        payload = self._build_payload(request)

        try:
            async with self._client() as client:
                response = await client.post(url, headers=self._headers(), json=payload)
        except httpx.TimeoutException as exc:
            raise ProviderError(
                ProviderErrorType.TIMEOUT,
                f"模型调用超时（超过 {self._timeout:.0f} 秒）。可以稍后重试，或在设置中调大超时时间。",
                request_url=url,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                ProviderErrorType.NETWORK,
                f"网络请求失败：{exc}。请检查网络连接与 Base URL 是否可达。",
                request_url=url,
            ) from exc

        if response.status_code >= 400:
            raise self._classify_error(response, url)

        return self._parse_completion(response, request, url)

    def _parse_completion(
        self, response: httpx.Response, request: CompletionRequest, url: str
    ) -> CompletionResponse:
        try:
            body = response.json()
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(
                ProviderErrorType.INVALID_RESPONSE,
                "上游返回的内容不是合法 JSON，无法解析。",
                request_url=url,
                status_code=response.status_code,
            ) from exc

        # 规格 25.1.1 第 4 条：断言返回体里有 content。
        blocks = body.get("content")
        if not isinstance(blocks, list):
            raise ProviderError(
                ProviderErrorType.INVALID_RESPONSE,
                "上游响应缺少 content 字段，不符合 Anthropic Messages API 格式。"
                "请确认 Base URL 指向的是 Anthropic 兼容接口。",
                request_url=url,
                status_code=response.status_code,
            )

        text = "".join(
            block.get("text", "")
            for block in blocks
            if isinstance(block, dict) and block.get("type") == "text"
        )

        if not text:
            raise ProviderError(
                ProviderErrorType.EMPTY_RESPONSE,
                "上游返回了空内容。可能是触发了内容过滤，或 max_tokens 设得过小。",
                request_url=url,
                status_code=response.status_code,
            )

        usage_body = body.get("usage") or {}
        usage = TokenUsage(
            input_tokens=int(usage_body.get("input_tokens", 0) or 0),
            output_tokens=int(usage_body.get("output_tokens", 0) or 0),
            cached_tokens=int(usage_body.get("cache_read_input_tokens", 0) or 0),
        )

        return CompletionResponse(
            text=text,
            model_name=body.get("model", request.model_name),
            usage=usage,
            # raw_meta 只留排错用的元信息，不含正文（规格 19.3）。
            raw_meta={
                "provider": self.provider_type,
                "stop_reason": body.get("stop_reason"),
                "response_id": body.get("id"),
            },
        )

    async def stream_complete(self, request: CompletionRequest) -> AsyncIterator[str]:
        """流式调用。逐块产出文本增量（规格 9.5「正文写手的 token 流」）。"""
        url = self.messages_url
        payload = self._build_payload(request)
        payload["stream"] = True

        try:
            async with self._client() as client:
                async with client.stream(
                    "POST", url, headers=self._headers(), json=payload
                ) as response:
                    if response.status_code >= 400:
                        # 必须先读完响应体才能拿到错误详情。
                        await response.aread()
                        raise self._classify_error(response, url)

                    async for line in response.aiter_lines():
                        delta = self._parse_sse_line(line)
                        if delta:
                            yield delta
        except httpx.TimeoutException as exc:
            raise ProviderError(
                ProviderErrorType.TIMEOUT,
                f"流式输出超时（超过 {self._timeout:.0f} 秒）。已生成的部分会保留为草稿。",
                request_url=url,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                ProviderErrorType.NETWORK,
                f"流式请求失败：{exc}。已生成的部分会保留为草稿。",
                request_url=url,
            ) from exc

    @staticmethod
    def _parse_sse_line(line: str) -> str | None:
        """解析一行 SSE，取出文本增量。

        Anthropic 的流式事件里只有 `content_block_delta` 携带正文；
        `message_start` / `ping` / `message_stop` 等一律忽略。
        """
        if not line.startswith("data:"):
            return None

        raw = line[5:].strip()
        if not raw or raw == "[DONE]":
            return None

        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            # 上游偶发的畸形行不应中断整个流。
            return None

        if event.get("type") != "content_block_delta":
            return None

        delta = event.get("delta") or {}
        text = delta.get("text")
        return text if isinstance(text, str) and text else None

    async def test_connection(self) -> dict[str, Any]:
        """不带模型名无法构造合法请求。

        规格 25.1.1 第 4 条要求真发一次 `POST /v1/messages`，
        而这个请求必须带 model 字段。因此连接测试必须指定模型，
        用 `test_connection_with_model()`。
        """
        raise ProviderError(
            ProviderErrorType.UNKNOWN,
            "连接测试需要指定一个模型配置。请先为该 Provider 添加至少一个模型配置。",
        )

    async def test_connection_with_model(
        self, model_name: str, *, max_output_tokens: int = 16
    ) -> dict[str, Any]:
        """真发一次最小请求并断言返回体里有 content（规格 25.1.1 第 4 条）。

        不能只探测主机可达：`GET /` 返回 200 只说明网站活着，
        不代表这个 Base URL 能正确响应业务请求。
        """
        request = CompletionRequest(
            model_name=model_name,
            system_prompt=None,
            messages=[{"role": "user", "content": "ping"}],
            max_output_tokens=max_output_tokens,
        )

        started = time.perf_counter()
        response = await self.complete(request)
        latency_ms = int((time.perf_counter() - started) * 1000)

        return {
            "ok": True,
            "provider_type": self.provider_type,
            "latency_ms": latency_ms,
            "request_url": self.messages_url,
            "model_name": response.model_name,
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
        }
