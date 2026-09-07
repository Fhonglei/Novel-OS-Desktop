"""Fake Provider：不调用任何真实网络的测试用 Provider。

规格依据：第 24.1 节。要求：
- 返回可预测的固定内容与可预设的结构化 JSON
- 可模拟超时、限流、返回非法 JSON、返回空内容
- 所有 Agent 与工作流测试默认使用它
- CI 与本地测试不得依赖真实 API Key

这个类不进生产路径。Provider 注册表在 Phase 2 落地时，
必须保证 fake 只能由测试显式构造，不能被 UI 选中。
"""

from __future__ import annotations

import asyncio
import json
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from providers.base import (
    CompletionRequest,
    CompletionResponse,
    ModelProvider,
    ProviderError,
    ProviderErrorType,
    TokenUsage,
    ToolCall,
)


class FakeBehavior(str, Enum):
    """预设行为。测试按需切换，覆盖规格 24.1 要求的各类失败路径。"""

    #: 正常返回 scripted 内容。
    NORMAL = "normal"
    #: 抛出超时错误。
    TIMEOUT = "timeout"
    #: 抛出限流错误。
    RATE_LIMITED = "rate_limited"
    #: 返回语法非法的 JSON，用于验证 Schema 校验与 17.5 节的三次重试策略。
    INVALID_JSON = "invalid_json"
    #: 返回空字符串。
    EMPTY = "empty"
    #: 返回 404，附带请求 URL，用于验证规格 25.1.1 第 5 条的错误提示。
    NOT_FOUND = "not_found"


@dataclass
class FakeProviderConfig:
    """Fake Provider 的行为配置。

    responses 是一个队列：每次 complete 弹出一条。队列空了就重复用最后一条，
    这样测试不必精确匹配调用次数。
    """

    behavior: FakeBehavior = FakeBehavior.NORMAL
    responses: list[str] = field(default_factory=lambda: ["这是 Fake Provider 的固定回复。"])
    #: 结构化输出时返回的对象。设了它就忽略 responses。
    structured_response: dict[str, Any] | None = None
    #: 按轮预设的工具调用。第 N 次 `complete()` 取第 N 项。
    #:
    #: ## 与 responses 的耗尽行为刻意不同
    #:
    #: `responses` 耗尽后重复最后一条，好让测试不必数准调用次数。工具调用
    #: **绝不能**这样：重复最后一轮意味着模型永远在要求调工具，工具循环就
    #: 永远不会结束——测试要么撞上轮数上限（把一个本该几行的断言变成一次
    #: 满轮跑），要么真的挂住。所以耗尽后一律返回空列表，语义是「模型给出了
    #: 最终答复」，循环正常收敛。
    #:
    #: 空列表项表示那一轮不调工具，用 `responses` 的文本作答。
    scripted_tool_calls: list[list[ToolCall]] = field(default_factory=list)
    #: 流式调用时每块之间的延迟秒数，用于测试流式 UI。默认 0 不等待。
    stream_chunk_delay: float = 0.0
    #: 流式切块大小（字符数）。
    stream_chunk_size: int = 8
    input_tokens: int = 100
    output_tokens: int = 50
    cached_tokens: int = 0
    #: 模拟的请求地址，仅用于错误信息展示，不会真的请求。
    fake_request_url: str = "https://fake.invalid/v1/messages"


class FakeProvider(ModelProvider):
    """可预测、离线、可注入失败的 Provider。"""

    provider_type = "fake"

    def __init__(self, config: FakeProviderConfig | None = None) -> None:
        self.config = config or FakeProviderConfig()
        self._queue: deque[str] = deque(self.config.responses)
        self._tool_queue: deque[list[ToolCall]] = deque(self.config.scripted_tool_calls)
        #: 记录每次调用的请求，供测试断言（例如断言 prompt 里含红线内容）。
        self.calls: list[CompletionRequest] = []

    # ---------- 内部 ----------

    def _next_text(self, request: CompletionRequest) -> str:
        """取出下一条预设回复。"""
        if self.config.structured_response is not None:
            return json.dumps(self.config.structured_response, ensure_ascii=False)

        if not self._queue:
            # 队列耗尽后重复最后一条，避免测试因调用次数变化而脆断。
            return self.config.responses[-1] if self.config.responses else ""

        if len(self._queue) == 1:
            return self._queue[0]
        return self._queue.popleft()

    def _next_tool_calls(self) -> list[ToolCall]:
        """取出这一轮的预设工具调用。耗尽后返回空列表。

        耗尽不重复最后一项，理由见 `FakeProviderConfig.scripted_tool_calls`。
        """
        if not self._tool_queue:
            return []
        return self._tool_queue.popleft()

    def _raise_for_behavior(self) -> None:
        """按预设行为抛出对应错误。NORMAL 时什么也不做。"""
        behavior = self.config.behavior

        if behavior is FakeBehavior.TIMEOUT:
            raise ProviderError(
                ProviderErrorType.TIMEOUT,
                "模型调用超时。可以稍后重试，或在设置中调大超时时间。",
                request_url=self.config.fake_request_url,
            )
        if behavior is FakeBehavior.RATE_LIMITED:
            raise ProviderError(
                ProviderErrorType.RATE_LIMITED,
                "模型服务返回限流。请稍后重试，或降低并发的 Agent 数量。",
                request_url=self.config.fake_request_url,
                status_code=429,
            )
        if behavior is FakeBehavior.NOT_FOUND:
            raise ProviderError(
                ProviderErrorType.NOT_FOUND,
                "模型服务返回 404。请先确认 Base URL 是否多写了 /v1，再确认模型名是否正确。",
                request_url=self.config.fake_request_url,
                status_code=404,
            )

    # ---------- ModelProvider 接口 ----------

    async def complete(self, request: CompletionRequest) -> CompletionResponse:
        self.calls.append(request)
        self._raise_for_behavior()

        behavior = self.config.behavior

        # 工具调用先取：这一轮要是调工具，正文通常为空，不该消耗 responses
        # 队列里的那一条——否则「第 2 轮的答复」会被第 1 轮的工具调用吃掉，
        # 测试看到的是错位一格的文本，而错位不会报错。
        tool_calls = self._next_tool_calls()

        if behavior is FakeBehavior.EMPTY:
            text = ""
        elif behavior is FakeBehavior.INVALID_JSON:
            # 故意缺右括号，且键名用单引号，确保 json.loads 一定失败。
            text = "{'chapter_title': '缺了右括号的非法 JSON'"
        elif tool_calls:
            # 只发工具调用、不带正文，与真实上游同形（见
            # `CompletionResponse.tool_calls` 的说明）。
            text = ""
        else:
            text = self._next_text(request)

        return CompletionResponse(
            text=text,
            tool_calls=tool_calls,
            model_name=request.model_name,
            usage=TokenUsage(
                input_tokens=self.config.input_tokens,
                output_tokens=self.config.output_tokens,
                cached_tokens=self.config.cached_tokens,
            ),
            raw_meta={"provider": self.provider_type, "behavior": behavior.value},
        )

    async def stream_complete(
        self,
        request: CompletionRequest,
        usage_sink: Callable[[TokenUsage], None] | None = None,
    ) -> AsyncIterator[str]:
        self.calls.append(request)
        self._raise_for_behavior()

        if self.config.behavior is FakeBehavior.EMPTY:
            return

        if self.config.behavior is FakeBehavior.INVALID_JSON:
            yield "{'chapter_title': '缺了右括号的非法 JSON'"
            return

        text = self._next_text(request)
        size = max(1, self.config.stream_chunk_size)
        for start in range(0, len(text), size):
            if self.config.stream_chunk_delay > 0:
                await asyncio.sleep(self.config.stream_chunk_delay)
            yield text[start : start + size]

        #: 与真实 Provider 一致：usage 在文本流完之后才给。
        #: Fake 也要走这条路，否则「流式的 usage 有没有被记下来」这件事
        #: 在测试里永远是绿的，而线上恒为 0。
        if usage_sink is not None:
            usage_sink(
                TokenUsage(
                    input_tokens=self.config.input_tokens,
                    output_tokens=self.config.output_tokens,
                    cached_tokens=self.config.cached_tokens,
                )
            )

    async def test_connection(self) -> dict[str, Any]:
        self._raise_for_behavior()
        return {
            "ok": True,
            "provider_type": self.provider_type,
            "latency_ms": 0,
            "models": ["fake-model-a", "fake-model-b"],
            "note": "Fake Provider 不发起任何网络请求，仅用于自动化测试。",
        }
