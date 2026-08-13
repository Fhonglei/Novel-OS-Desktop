"""OpenAI 兼容 Provider 适配器。

规格依据：第 3 章（支持 OpenAI API、OpenAI-compatible API、DeepSeek API）、
第 9.5 节、第 25.1.1 节、第 23.1 节。

覆盖三种 provider_type：`openai`、`openai_compatible`、`deepseek`。
它们的协议一致（`/v1/chat/completions`），差异只在 Base URL 与模型名，
而这两者都由用户配置（规格最高原则 15），因此共用一个适配器。

## 与 Anthropic 的协议差异

| 项 | Anthropic | OpenAI 兼容 |
| --- | --- | --- |
| 鉴权头 | `x-api-key` | `Authorization: Bearer` |
| system | 顶层字段 | messages 里 role=system 的一条 |
| 端点 | `/v1/messages` | `/v1/chat/completions` |
| 正文位置 | `content[].text` | `choices[0].message.content` |
| 流式增量 | `content_block_delta.delta.text` | `choices[0].delta.content` |
| 输出上限 | `max_tokens` | `max_tokens` |
| 结构化输出 | 无原生参数 | `response_format` |

差异全部在本层消化，调用方只看到统一的 `CompletionRequest` / `CompletionResponse`。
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

logger = logging.getLogger("novel_os.providers.openai_compatible")

DEFAULT_TIMEOUT_SECONDS = 120.0


class OpenAICompatibleProvider(ModelProvider):
    """走 `/v1/chat/completions` 的 Provider。"""

    provider_type = "openai_compatible"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
        provider_type: str | None = None,
    ) -> None:
        """
        Args:
            provider_type: 覆盖类型标识，用于区分 openai / deepseek /
                openai_compatible。只影响日志与返回值里的标识，不改协议。
        """
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._timeout = timeout_seconds
        self._transport = transport
        if provider_type:
            self.provider_type = provider_type

    # ---------- URL ----------

    @property
    def chat_url(self) -> str:
        """只加一次 `/v1`（规格 25.1.1 第 2 条）。"""
        return f"{self._base_url}/v1/chat/completions"

    @property
    def models_url(self) -> str:
        return f"{self._base_url}/v1/models"

    @property
    def embeddings_url(self) -> str:
        return f"{self._base_url}/v1/embeddings"

    # ---------- 请求构造 ----------

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self._timeout, transport=self._transport)

    def _build_payload(self, request: CompletionRequest) -> dict[str, Any]:
        """转成 OpenAI Chat Completions 请求体。"""
        messages: list[dict[str, str]] = []

        # OpenAI 把 system 放进 messages 的第一条。
        if request.system_prompt:
            messages.append({"role": "system", "content": request.system_prompt})
        messages.extend(request.messages)

        payload: dict[str, Any] = {
            "model": request.model_name,
            "messages": messages,
            "max_tokens": request.max_output_tokens,
        }

        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.top_p is not None:
            payload["top_p"] = request.top_p
        if request.stream:
            payload["stream"] = True
            # 流式下也要拿 usage，否则 token 统计会缺失（规格 3.6）。
            payload["stream_options"] = {"include_usage": True}

        # OpenAI 支持原生结构化输出。有 schema 就用，让上游帮我们保证格式。
        if request.response_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "agent_output",
                    "schema": request.response_schema,
                    "strict": True,
                },
            }

        return payload

    # ---------- 错误分类 ----------

    def _classify_error(self, response: httpx.Response, url: str) -> ProviderError:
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
        """取错误详情，截断到 300 字符（规格 19.3 不记完整 prompt）。"""
        try:
            body = response.json()
        except Exception:  # noqa: BLE001
            return response.text[:300] or "无响应内容"

        if isinstance(body, dict):
            error = body.get("error")
            if isinstance(error, dict):
                for key in ("message", "code", "type"):
                    if error.get(key):
                        return str(error[key])[:300]
            if body.get("message"):
                return str(body["message"])[:300]

        return json.dumps(body, ensure_ascii=False)[:300]

    # ---------- ModelProvider 接口 ----------

    async def complete(self, request: CompletionRequest) -> CompletionResponse:
        url = self.chat_url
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

        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderError(
                ProviderErrorType.INVALID_RESPONSE,
                "上游响应缺少 choices 字段，不符合 OpenAI Chat Completions 格式。"
                "请确认 Base URL 指向的是 OpenAI 兼容接口。",
                request_url=url,
                status_code=response.status_code,
            )

        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        text = message.get("content") if isinstance(message, dict) else None

        if not text:
            raise ProviderError(
                ProviderErrorType.EMPTY_RESPONSE,
                "上游返回了空内容。可能是触发了内容过滤，或 max_tokens 设得过小。",
                request_url=url,
                status_code=response.status_code,
            )

        usage_body = body.get("usage") or {}
        details = usage_body.get("prompt_tokens_details") or {}
        usage = TokenUsage(
            input_tokens=int(usage_body.get("prompt_tokens", 0) or 0),
            output_tokens=int(usage_body.get("completion_tokens", 0) or 0),
            cached_tokens=int(details.get("cached_tokens", 0) or 0),
        )

        return CompletionResponse(
            text=text,
            model_name=body.get("model", request.model_name),
            usage=usage,
            raw_meta={
                "provider": self.provider_type,
                "finish_reason": choices[0].get("finish_reason"),
                "response_id": body.get("id"),
            },
        )

    async def stream_complete(self, request: CompletionRequest) -> AsyncIterator[str]:
        url = self.chat_url
        payload = self._build_payload(request)
        payload["stream"] = True

        try:
            async with self._client() as client:
                async with client.stream(
                    "POST", url, headers=self._headers(), json=payload
                ) as response:
                    if response.status_code >= 400:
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
        """解析一行 SSE，取出 `choices[0].delta.content`。"""
        if not line.startswith("data:"):
            return None

        raw = line[5:].strip()
        if not raw or raw == "[DONE]":
            return None

        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            return None

        choices = event.get("choices")
        if not isinstance(choices, list) or not choices:
            # 末尾只带 usage 的块没有 choices，正常忽略。
            return None

        delta = choices[0].get("delta") if isinstance(choices[0], dict) else None
        content = delta.get("content") if isinstance(delta, dict) else None
        return content if isinstance(content, str) and content else None

    async def test_connection(self) -> dict[str, Any]:
        raise ProviderError(
            ProviderErrorType.UNKNOWN,
            "连接测试需要指定一个模型配置。请先为该 Provider 添加至少一个模型配置。",
        )

    async def test_connection_with_model(
        self, model_name: str, *, max_output_tokens: int = 16
    ) -> dict[str, Any]:
        """真发一次最小请求并断言返回体有内容（规格 25.1.1 第 4 条）。"""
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
            "request_url": self.chat_url,
            "model_name": response.model_name,
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
        }

    async def embed(self, texts: list[str], *, model_name: str) -> list[list[float]]:
        """生成 embedding（规格 3.1 的 embedding 槽位）。

        Phase 2 提供接口，实际的向量检索属 MVP 暂缓项（规格 21.2），
        由 Phase 后续阶段接入 Chroma 时使用。
        """
        url = self.embeddings_url
        payload = {"model": model_name, "input": texts}

        try:
            async with self._client() as client:
                response = await client.post(url, headers=self._headers(), json=payload)
        except httpx.TimeoutException as exc:
            raise ProviderError(
                ProviderErrorType.TIMEOUT,
                f"embedding 调用超时（超过 {self._timeout:.0f} 秒）。",
                request_url=url,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                ProviderErrorType.NETWORK,
                f"embedding 请求失败：{exc}。",
                request_url=url,
            ) from exc

        if response.status_code >= 400:
            raise self._classify_error(response, url)

        body = response.json()
        data = body.get("data")
        if not isinstance(data, list) or not data:
            raise ProviderError(
                ProviderErrorType.INVALID_RESPONSE,
                "embedding 响应缺少 data 字段。",
                request_url=url,
                status_code=response.status_code,
            )

        return [item["embedding"] for item in data]
