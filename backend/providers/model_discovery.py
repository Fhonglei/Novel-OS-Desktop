"""模型发现：拉取上游真实可用的 model ID 列表。

规格依据：第 3 章（模型信息由用户配置）、第 23.1 节（错误处理）、
第 25.1.1 节（Base URL 拼接）、最高原则 15（代码里不得出现真实模型名）。

## 为什么需要这个模块

一次真实故障：用户在 UI 里手输模型 ID，填的是人类可读的显示名，上游返回
503「找不到该模型的渠道」。请求已到达上游、鉴权通过、路径正确 —— 纯粹是
wire ID 填错了。

成熟客户端都不让用户手输 wire ID，而是调 `GET {base}/v1/models` 拉真实列表
让用户选。本模块就是这个能力。手输通道仍然保留（有些自建站不提供
`/v1/models`），但不再是唯一选择。

## 为什么不用 litellm 的 get_valid_models()

它是同步函数且内部用 `litellm.module_level_client`，没有 transport 注入口，
测试无法离线覆盖（规格 24.1 要求测试不依赖网络）。而这里要做的事只有
「发一个 GET、解析 data[].id」，直接用 httpx 更可控，也复用了项目既有的
`transport` 注入约定。

## 三层名字的取舍

上游 `/v1/models` 只给 `id` 与 `owned_by`。`id` 就是 wire ID —— 这是唯一
可信的值，原样存、原样发。显示名由用户自己填（缺省等于 wire ID），本模块
**不做任何猜测性的美化映射**：不同 Provider 可以用相同显示名对应不同
wire ID，自动映射会掩盖配置错误。
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from providers.base import (
    ProviderError,
    ProviderErrorType,
    base_url_mode,
    redact_error_detail,
    strip_base_url_marker,
)

logger = logging.getLogger("novel_os.providers.model_discovery")

DEFAULT_TIMEOUT_SECONDS = 30.0


def _auth_headers(provider_type: str, api_key: str) -> dict[str, str]:
    """按协议给出鉴权头。

    Anthropic 用 `x-api-key` + `anthropic-version`，OpenAI 家族用 Bearer。
    注意 Anthropic 官方并没有公开的 `/v1/models` 契约，但绝大多数中转站
    都以 OpenAI 格式提供该端点，所以两种头都按各自协议发，能拉到就用。
    """
    if provider_type == "anthropic":
        return {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }


def _classify(status: int, detail: str, url: str) -> ProviderError:
    """按状态码分类。与 LiteLLMProvider 的映射保持同一套语义。"""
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
            f"上游没有提供模型列表接口（{detail}）。"
            "请先确认 Base URL 是否多写了 /v1（配置里只应填协议加主机）。"
            "若该服务商确实不支持列出模型，请手动填写模型 ID。",
            request_url=url,
            status_code=status,
        )
    if status == 429:
        return ProviderError(
            ProviderErrorType.RATE_LIMITED,
            f"触发上游限流（{detail}）。请稍后重试。",
            request_url=url,
            status_code=status,
        )
    if status >= 500:
        return ProviderError(
            ProviderErrorType.UPSTREAM_UNAVAILABLE,
            f"上游服务不可用（{detail}）。请求已到达服务商，是服务商侧暂时无法处理，"
            "请稍后重试，或手动填写模型 ID。",
            request_url=url,
            status_code=status,
        )
    return ProviderError(
        ProviderErrorType.INVALID_REQUEST,
        f"拉取模型列表失败（{detail}）。",
        request_url=url,
        status_code=status,
    )


def _extract_detail(response: httpx.Response) -> str:
    """提取不含凭据或请求正文的错误摘要。"""
    try:
        body = response.json()
    except Exception:  # noqa: BLE001
        return redact_error_detail(response.text)

    candidate = ""
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            for key in ("message", "code", "type"):
                if error.get(key):
                    candidate = str(error[key])
                    break
        elif isinstance(error, str):
            candidate = error
        if not candidate and body.get("message"):
            candidate = str(body["message"])
    return redact_error_detail(candidate or "上游未提供可安全展示的错误摘要")


def _parse_entries(body: Any, url: str, status: int) -> list[tuple[str, str | None]]:
    """从响应体解析出 [(wire_model_id, owned_by), ...]。

    兼容两种形态：OpenAI 标准的 `{"data": [{"id": ...}]}`，
    以及少数站点直接返回数组。
    """
    if isinstance(body, dict):
        items = body.get("data")
    elif isinstance(body, list):
        items = body
    else:
        items = None

    if not isinstance(items, list):
        raise ProviderError(
            ProviderErrorType.INVALID_RESPONSE,
            "上游返回的模型列表格式不符合预期（缺少 data 数组）。"
            "请确认 Base URL 指向的是 OpenAI 兼容接口，或手动填写模型 ID。",
            request_url=url,
            status_code=status,
        )

    entries: list[tuple[str, str | None]] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, dict):
            raw_id = item.get("id") or item.get("model") or item.get("name")
            owned_by = item.get("owned_by") or item.get("ownedBy")
        elif isinstance(item, str):
            raw_id, owned_by = item, None
        else:
            continue

        if not isinstance(raw_id, str):
            continue
        # 原样保留，不做大小写转换或去空格之外的规范化 ——
        # wire ID 大小写敏感，改一个字符就找不到渠道。
        wire = raw_id.strip()
        if not wire or wire in seen:
            continue
        seen.add(wire)
        entries.append((wire, str(owned_by) if owned_by else None))

    if not entries:
        raise ProviderError(
            ProviderErrorType.EMPTY_RESPONSE,
            "上游返回的模型列表是空的。可能是该 API Key 没有可用模型，"
            "或该服务商需要在控制台先启用模型。也可以手动填写模型 ID。",
            request_url=url,
            status_code=status,
        )

    return entries


async def fetch_model_list(
    *,
    provider_type: str,
    base_url: str,
    api_key: str,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[list[tuple[str, str | None]], str]:
    """拉取模型列表。

    Args:
        base_url: 已规范化的 Base URL（纯协议加主机）。
        transport: 测试注入 `httpx.MockTransport`，全程无网络。

    Returns:
        ([(wire_model_id, owned_by), ...], 实际请求 URL)

    Raises:
        ProviderError: 任何失败形态。调用方负责转成 200 + success=false
            的结果，而不是让它变成 HTTP 500 —— 前端要展示失败原因。
    """
    # 按用户表达的拼接模式取模型列表端点，与实际发请求的适配器同一套规则。
    # 三种模式见 `providers.base.base_url_mode()`。
    mode = base_url_mode(base_url)
    trimmed = strip_base_url_marker(base_url)
    if mode == "exact":
        # 原样模式下这个地址就是用户给的完整端点，它是聊天端点而不是模型列表
        # 端点，猜不出对应的 /models 在哪。如实拒绝并指向手动通道，
        # 比拿一个猜出来的 URL 去打上游要好。
        raise ProviderError(
            ProviderErrorType.INVALID_REQUEST,
            "这个 Provider 的 Base URL 以 # 结尾，表示原样使用该地址，"
            "因此无法推断模型列表接口的位置。请手动填写模型 ID。",
            request_url=trimmed,
        )
    url = f"{trimmed}/models" if mode == "no_version" else f"{trimmed}/v1/models"

    try:
        async with httpx.AsyncClient(
            timeout=timeout_seconds, transport=transport
        ) as client:
            response = await client.get(
                url, headers=_auth_headers(provider_type, api_key)
            )
    except httpx.TimeoutException as exc:
        raise ProviderError(
            ProviderErrorType.TIMEOUT,
            f"拉取模型列表超时（超过 {timeout_seconds:.0f} 秒）。"
            "可以稍后重试，或手动填写模型 ID。",
            request_url=url,
        ) from exc
    except httpx.HTTPError as exc:
        raise ProviderError(
            ProviderErrorType.NETWORK,
            f"无法连接到上游（{redact_error_detail(str(exc))}）。"
            "请检查本机网络与 Base URL 是否可达。",
            request_url=url,
        ) from exc

    if response.status_code >= 400:
        raise _classify(response.status_code, _extract_detail(response), url)

    try:
        body = response.json()
    except Exception as exc:  # noqa: BLE001
        raise ProviderError(
            ProviderErrorType.INVALID_RESPONSE,
            "上游返回的内容不是合法 JSON，无法解析模型列表。"
            "请确认 Base URL 指向的是 API 根地址而不是网页。",
            request_url=url,
            status_code=response.status_code,
        ) from exc

    entries = _parse_entries(body, url, response.status_code)
    # 只记条数，不记模型名 —— 日志里出现真实模型名等同于把用户配置写进日志。
    logger.info("从 Provider 拉取到 %s 个可用模型", len(entries))
    return entries, url
