"""Model Provider 抽象接口。

规格依据：第 3 章（模型配置系统）、第 9.5 节（所有模型调用必须经过本项目自己的
Model Provider Adapter，不允许 LangGraph 或 langchain-core 自行决定用哪个模型）。

Phase 0 只定义契约和 Fake 实现。真实 Provider（Anthropic / DeepSeek / OpenAI /
OpenAI 兼容）在 Phase 2 落地。

硬性规则（规格最高原则 15、16）：
- 不硬编码 API Key、供应商或具体模型名。
- 模型解析走能力槽位四级优先级，找不到就阻止运行，不静默回退。
"""

from __future__ import annotations

import abc
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ProviderErrorType(str, Enum):
    """Provider 调用失败的分类。

    用于第 23.1 节的错误处理与第 17.5 节的重试策略判定。
    """

    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    AUTH_FAILED = "auth_failed"
    NOT_FOUND = "not_found"
    INVALID_RESPONSE = "invalid_response"
    EMPTY_RESPONSE = "empty_response"
    NETWORK = "network"
    UNKNOWN = "unknown"


class ProviderError(Exception):
    """Provider 调用失败。

    面向用户的错误信息必须是中文，说明发生了什么、可以怎么做（规格 23.1）。
    request_url 一定要带上：规格 25.1.1 第 5 条明确要求 404 时给出实际请求 URL，
    否则会被误诊成「模型不存在」。
    """

    def __init__(
        self,
        error_type: ProviderErrorType,
        message: str,
        *,
        request_url: str | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.message = message
        self.request_url = request_url
        self.status_code = status_code

    def __str__(self) -> str:
        parts = [self.message]
        if self.status_code is not None:
            parts.append(f"HTTP 状态码 {self.status_code}")
        if self.request_url:
            parts.append(f"实际请求地址 {self.request_url}")
        return "；".join(parts)


@dataclass(frozen=True)
class CompletionRequest:
    """一次模型调用的请求。

    这里刻意不含 provider 名与 model 名之外的供应商细节：
    具体协议差异由各 Adapter 内部消化。
    """

    model_name: str
    system_prompt: str | None
    messages: list[dict[str, str]]
    max_output_tokens: int
    temperature: float | None = None
    top_p: float | None = None
    # 需要结构化输出时传入 JSON Schema（规格 3.4、17 章）。
    response_schema: dict[str, Any] | None = None
    stream: bool = False


@dataclass(frozen=True)
class TokenUsage:
    """token 用量。对应规格 3.6 的运行记录字段。"""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0


@dataclass(frozen=True)
class CompletionResponse:
    """一次模型调用的响应。"""

    text: str
    model_name: str
    usage: TokenUsage = field(default_factory=TokenUsage)
    # 供应商原始响应的裁剪版，仅用于排错。不含完整正文。
    raw_meta: dict[str, Any] = field(default_factory=dict)


class ModelProvider(abc.ABC):
    """Provider 适配器基类。

    每个 Provider 实现负责：Base URL 拼接、鉴权、协议转换、错误分类。
    不负责：选哪个模型（由能力槽位解析决定）、上下文组装（由 Context Builder 决定）。
    """

    #: Provider 类型标识，如 "anthropic" / "openai_compatible" / "fake"。
    provider_type: str = "abstract"

    @abc.abstractmethod
    async def complete(self, request: CompletionRequest) -> CompletionResponse:
        """执行一次非流式调用。"""

    @abc.abstractmethod
    async def stream_complete(self, request: CompletionRequest) -> AsyncIterator[str]:
        """执行一次流式调用，逐块产出文本增量。"""

    @abc.abstractmethod
    async def test_connection(self) -> dict[str, Any]:
        """连通性自检。

        规格 25.1.1 第 4 条：不能只探测主机可达。必须真发一次业务请求
        并断言返回体里有内容。返回值含延迟与可用模型信息。
        """


def normalize_base_url(raw: str) -> str:
    """规范化 Provider 的 Base URL。

    规格依据：第 25.1.1 节。配置里只存协议加主机，末尾不加 `/`，也不加 `/v1`；
    请求路径由代码统一补全为 `/v1/messages` 等。两边都带 `/v1` 会拼出
    `/v1/v1/messages`，上游返回 404，然后被误报成「模型不存在」。

    >>> normalize_base_url("https://example.com/")
    'https://example.com'
    >>> normalize_base_url("https://example.com/v1")
    'https://example.com'
    >>> normalize_base_url("https://example.com/v1/")
    'https://example.com'
    """
    url = raw.strip()
    if not url:
        raise ValueError("Base URL 不能为空。")

    # 反复去尾，能处理 "https://example.com/v1/" 这类组合。
    while True:
        if url.endswith("/"):
            url = url[:-1]
            continue
        if url.endswith("/v1"):
            url = url[:-3]
            continue
        break

    if not url:
        raise ValueError("Base URL 规范化后为空，请检查输入是否只写了 '/v1'。")

    return url
