"""瞬时错误重试层（规格 17.5）。

## 为什么单独一层，而不是写进 LiteLLMProvider

`litellm` 自带 `num_retries`，本项目把它设成 0（见 `litellm_provider.py` 顶部的
说明）：SDK 重试与本项目重试叠加会让真实调用次数不可预测，而按 token 计费时
那是钱的问题。所以重试必须由本项目控制，且只能有一层。

包装成装饰器而不是改各 Provider：`ProviderErrorType` 的分类已经在
`litellm_provider` 里做完了，重试要的只是「哪几类值得再试」这个判断。
包一层的好处是所有调用点（12 处 `self._provider.complete(...)`）零改动
——它们拿到的仍然是一个 `ModelProvider`。

## 只重试三类

`_RETRYABLE` 只含 TIMEOUT、RATE_LIMITED、UPSTREAM_UNAVAILABLE。判据是
「同一个请求原样再发一次，有没有可能成功」：

- TIMEOUT / RATE_LIMITED / UPSTREAM_UNAVAILABLE：上游侧的瞬时状况，会好。
- AUTH_FAILED / NOT_FOUND / INVALID_REQUEST：请求本身就不对，重试一万次
  也是同样的错，只会烧钱并把用户该看到的错误信息延后几秒。
- NETWORK：**刻意不重试**。它的语义是「本地网络问题」（见
  `ProviderErrorType.UPSTREAM_UNAVAILABLE` 那段注释里的教训），本机断网时
  重试只是让用户多等 6 秒才看到「检查你的网络」。
- EMPTY_RESPONSE / INVALID_RESPONSE：上游返回了但内容不对。重试可能碰巧
  成功，但也可能是模型名配错导致的稳定行为，代价是每次都多花两次调用的钱。
  宁可让它立刻失败并把错误摆到用户面前。

## 为什么不重试流式

`stream_complete` 是异步生成器，第一个 chunk 产出之后调用方已经开始把文本
写进界面了。此时重试意味着要么产出重复文本，要么丢掉已产出的部分——两者都比
报错更坏。所以流式只在**首个 chunk 之前**可重试，而那个边界在生成器语义下
需要缓冲首块才能判定，会让「流式」的首字延迟变成一次完整往返。
不做，直接透传。
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import AsyncIterator, Callable
from typing import Any

from providers.base import (
    CompletionRequest,
    CompletionResponse,
    ModelProvider,
    ProviderError,
    ProviderErrorType,
    TokenUsage,
)

logger = logging.getLogger("novel_os.providers.retrying")

#: 值得重试的错误类型。判据见模块 docstring。
_RETRYABLE: frozenset[ProviderErrorType] = frozenset({
    ProviderErrorType.TIMEOUT,
    ProviderErrorType.RATE_LIMITED,
    ProviderErrorType.UPSTREAM_UNAVAILABLE,
})

#: 额外尝试次数。总调用次数最多 1 + 2 = 3。
#:
#: 取 2 而不是更多：正文生成一次调用可能几十秒，三次失败已经说明不是抖动。
#: 而按 token 计费下，每次重试都是真金白银——失败的调用照样计费。
DEFAULT_MAX_RETRIES = 2

#: 首次退避秒数。指数退避的基数。
DEFAULT_BASE_DELAY = 1.0

#: 退避上限。限流的 Retry-After 通常在几秒到几十秒，但等太久不如让用户
#: 看到失败自己决定——他可能想改小并发再试，而不是干等。
DEFAULT_MAX_DELAY = 8.0


class RetryingProvider(ModelProvider):
    """给任意 Provider 套一层瞬时错误重试。

    `provider_type` 透传被包装者的值：上层有代码按它做判断
    （日志、错误文案），包装不应该改变 Provider 的身份。
    """

    def limit_attempts(self, maximum: int) -> None:
        """持久化助手逐次预留预算，禁止装饰器在预算层之外暗中重发。"""
        if maximum < 1:
            raise ValueError("调用次数上限至少为 1。")
        self._max_retries = min(self._max_retries, maximum - 1)

    def __init__(
        self,
        inner: ModelProvider,
        *,
        max_retries: int = DEFAULT_MAX_RETRIES,
        base_delay: float = DEFAULT_BASE_DELAY,
        max_delay: float = DEFAULT_MAX_DELAY,
        sleep: Callable[[float], Any] | None = None,
    ) -> None:
        """
        Args:
            sleep: 退避用的等待函数，签名同 `asyncio.sleep`。测试注入以免
                真等几秒——退避逻辑本身要能被断言，而不是靠跑得慢来验证。
        """
        self._inner = inner
        self._max_retries = max(0, int(max_retries))
        self._base_delay = max(0.0, float(base_delay))
        self._max_delay = max(0.0, float(max_delay))
        self._sleep = sleep or asyncio.sleep
        self.provider_type = inner.provider_type

    @property
    def inner(self) -> ModelProvider:
        """被包装的 Provider。测试与诊断用，业务代码不该关心。"""
        return self._inner

    def _delay_for(self, attempt: int) -> float:
        """第 `attempt` 次重试前等多久（attempt 从 1 起）。

        指数退避加抖动。抖动是必要的：多个 Agent 并发撞上同一个限流时，
        固定退避会让它们在同一时刻一起重试，于是再一起被限流。
        """
        raw = min(self._base_delay * (2 ** (attempt - 1)), self._max_delay)
        # 抖动取 [0.5, 1.0) 倍：只往下抖不往上抖，保证不越过 max_delay。
        return raw * (0.5 + random.random() * 0.5)

    async def complete(self, request: CompletionRequest) -> CompletionResponse:
        attempt = 0
        while True:
            try:
                return await self._inner.complete(request)
            except ProviderError as exc:
                if exc.error_type not in _RETRYABLE or attempt >= self._max_retries:
                    raise
                attempt += 1
                delay = self._delay_for(attempt)
                # 记 error_type 与次数，不记请求正文：上游错误文本可能回显
                # 凭据或 prompt（规格 19.1），而那一层脱敏在 message 里，
                # 这里只记分类更安全。
                logger.info(
                    "模型调用遇到可重试错误（%s），第 %d/%d 次重试前等待 %.2f 秒",
                    exc.error_type.value, attempt, self._max_retries, delay,
                )
                await self._sleep(delay)

    async def stream_complete(
        self,
        request: CompletionRequest,
        usage_sink: Callable[[TokenUsage], None] | None = None,
    ) -> AsyncIterator[str]:
        """流式不重试，原样透传。理由见模块 docstring。"""
        async for chunk in self._inner.stream_complete(request, usage_sink):
            yield chunk

    async def test_connection(self) -> dict[str, Any]:
        """连接测试不重试。

        这个接口的语义是「现在通不通」，用户点了要的是当前状态。
        套上重试会让一个限流中的配置显示为「正常」，那是误导——
        真正生成时它照样会限流。
        """
        return await self._inner.test_connection()

    async def embed(self, texts: list[str], *, model_name: str) -> list[list[float]]:
        """向量化，原样转发给内层。

        ## 为什么需要这个方法

        实测真实上游跑整章时日志里反复出现：

            语义检索取用失败：'RetryingProvider' object has no attribute 'embed'

        `embed()` 只定义在 `LiteLLMProvider` 上，`ModelProvider` 抽象基类没有
        声明它，于是这个包装器也没有转发。而 `build_provider()` 返回的一律是
        包装后的实例——也就是说生产路径上**任何**调用方都拿不到 `embed`，
        语义检索（槽位 10）整条失效。

        这个缺陷格外难发现，因为调用侧被 `try/except` 兜住并降级成「取不到
        就算了」：生成照常完成、状态机走到终态、测试全绿，只有日志里一行
        WARNING。桩模式也撞不到——那条路没走重试包装。

        ## 为什么不重试

        与 `test_connection` 同理但理由不同：向量化失败时调用方已经有降级
        路径（检索结果为空，写作提示词少一段可选内容）。在这里重试会把一次
        限流放大成数次，而收益只是一段可选上下文。重试策略应由调用方按
        「这段内容有多要紧」自己决定。
        """
        return await self._inner.embed(texts, model_name=model_name)
