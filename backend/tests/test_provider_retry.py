"""瞬时错误重试层（规格 17.5）。

在此之前 `ProviderErrorType` 把 TIMEOUT / RATE_LIMITED / UPSTREAM_UNAVAILABLE
分得很干净、注释也写明「用于 17.5 的重试策略判定」，但全仓库没有任何重试实现：
一次 429 就让整章任务进 failed，要用户手动 resume。写长篇时这会反复发生。

本文件钉住三件事：该重试的重试了、不该重试的一次就抛、重试不改变错误语义。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

from providers.base import (
    CompletionRequest,
    CompletionResponse,
    ModelProvider,
    ProviderError,
    ProviderErrorType,
    TokenUsage,
)
from providers.retrying import RetryingProvider


def _request() -> CompletionRequest:
    return CompletionRequest(
        model_name="wire-model-id",
        system_prompt=None,
        messages=[{"role": "user", "content": "写一段"}],
        max_output_tokens=64,
    )


class _ScriptedProvider(ModelProvider):
    """按脚本抛错或返回。`script` 里每项要么是异常要么是文本。"""

    provider_type = "fake"

    def __init__(self, script: list[Any]) -> None:
        self._script = list(script)
        self.calls = 0
        self.stream_calls = 0
        self.test_connection_calls = 0

    async def complete(self, request: CompletionRequest) -> CompletionResponse:
        self.calls += 1
        item = self._script.pop(0) if self._script else "兜底"
        if isinstance(item, Exception):
            raise item
        return CompletionResponse(text=str(item), model_name=request.model_name)

    async def stream_complete(
        self,
        request: CompletionRequest,
        usage_sink: Callable[[TokenUsage], None] | None = None,
    ) -> AsyncIterator[str]:
        self.stream_calls += 1
        item = self._script.pop(0) if self._script else "兜底"
        if isinstance(item, Exception):
            raise item
        yield str(item)

    async def test_connection(self) -> dict[str, Any]:
        self.test_connection_calls += 1
        item = self._script.pop(0) if self._script else {"ok": True}
        if isinstance(item, Exception):
            raise item
        return dict(item) if isinstance(item, dict) else {"ok": True}


class _SleepRecorder:
    """记录退避时长，不真等。"""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def _wrap(script: list[Any], **kwargs: Any) -> tuple[RetryingProvider, _ScriptedProvider, _SleepRecorder]:
    inner = _ScriptedProvider(script)
    sleeper = _SleepRecorder()
    provider = RetryingProvider(inner, sleep=sleeper, **kwargs)
    return provider, inner, sleeper


def _err(kind: ProviderErrorType) -> ProviderError:
    return ProviderError(kind, f"模拟 {kind.value}", status_code=503)


class TestRetryableTypes:
    """三类瞬时错误重试后成功。"""

    @pytest.mark.parametrize(
        "kind",
        [
            ProviderErrorType.TIMEOUT,
            ProviderErrorType.RATE_LIMITED,
            ProviderErrorType.UPSTREAM_UNAVAILABLE,
        ],
    )
    def test_retries_then_succeeds(self, kind: ProviderErrorType) -> None:
        provider, inner, sleeper = _wrap([_err(kind), "成功正文"])
        result = asyncio.run(provider.complete(_request()))
        assert result.text == "成功正文"
        assert inner.calls == 2, "应当重试一次后成功"
        assert len(sleeper.delays) == 1, "重试前必须退避"

    def test_exhausts_retries_and_raises_original_type(self) -> None:
        """全部尝试都失败时抛出的仍是原分类，不能被包装成 UNKNOWN。

        错误分类是用户看到的处置指引的依据（规格 23.1）。重试层改掉它，
        用户就会拿着「未知错误」去查一个其实是限流的问题。
        """
        kind = ProviderErrorType.RATE_LIMITED
        provider, inner, sleeper = _wrap([_err(kind), _err(kind), _err(kind)])
        with pytest.raises(ProviderError) as excinfo:
            asyncio.run(provider.complete(_request()))
        assert excinfo.value.error_type is kind
        assert inner.calls == 3, "默认 2 次重试 → 总共 3 次调用"
        assert len(sleeper.delays) == 2

    def test_max_retries_zero_disables_retry(self) -> None:
        provider, inner, sleeper = _wrap(
            [_err(ProviderErrorType.TIMEOUT), "不该到这里"], max_retries=0
        )
        with pytest.raises(ProviderError):
            asyncio.run(provider.complete(_request()))
        assert inner.calls == 1
        assert sleeper.delays == []


class TestNonRetryableTypes:
    """请求本身不对的错误立刻抛，不烧钱。"""

    @pytest.mark.parametrize(
        "kind",
        [
            ProviderErrorType.AUTH_FAILED,
            ProviderErrorType.NOT_FOUND,
            ProviderErrorType.INVALID_REQUEST,
            ProviderErrorType.INVALID_RESPONSE,
            ProviderErrorType.EMPTY_RESPONSE,
            # NETWORK 语义是「本地网络问题」，重试只让用户多等几秒
            # 才看到「检查你的网络」。
            ProviderErrorType.NETWORK,
            ProviderErrorType.UNKNOWN,
        ],
    )
    def test_raises_immediately(self, kind: ProviderErrorType) -> None:
        provider, inner, sleeper = _wrap([_err(kind), "不该到这里"])
        with pytest.raises(ProviderError) as excinfo:
            asyncio.run(provider.complete(_request()))
        assert excinfo.value.error_type is kind
        assert inner.calls == 1, f"{kind.value} 不该重试"
        assert sleeper.delays == []

    def test_non_provider_error_is_not_retried(self) -> None:
        """非 ProviderError 一律透传。

        重试层只认自己的分类。捕获 Exception 会把编程错误（比如
        AttributeError）也重试三次，让真正的 bug 更难定位。
        """
        provider, inner, _ = _wrap([ValueError("代码 bug"), "不该到这里"])
        with pytest.raises(ValueError):
            asyncio.run(provider.complete(_request()))
        assert inner.calls == 1


class TestBackoff:
    """退避是指数的、带抖动的、有上限的。"""

    def test_delays_grow_and_stay_bounded(self) -> None:
        kind = ProviderErrorType.TIMEOUT
        provider, _, sleeper = _wrap(
            [_err(kind)] * 6, max_retries=5, base_delay=1.0, max_delay=8.0
        )
        with pytest.raises(ProviderError):
            asyncio.run(provider.complete(_request()))
        assert len(sleeper.delays) == 5
        # 抖动取 [0.5, 1.0) 倍，所以每次都在 [raw/2, raw) 区间内。
        for index, delay in enumerate(sleeper.delays):
            raw = min(1.0 * (2 ** index), 8.0)
            assert raw * 0.5 <= delay < raw or delay == pytest.approx(raw), (
                f"第 {index + 1} 次退避 {delay} 不在 [{raw * 0.5}, {raw}) 内"
            )
        assert all(delay <= 8.0 for delay in sleeper.delays), "不得越过 max_delay"

    def test_jitter_is_applied(self) -> None:
        """同一档退避两次不应恒等。

        固定退避会让并发的多个 Agent 撞上同一次限流后在同一时刻一起重试，
        于是再一起被限流。抖动是必要的，不是装饰。
        """
        kind = ProviderErrorType.RATE_LIMITED
        observed: set[float] = set()
        for _ in range(12):
            provider, _, sleeper = _wrap([_err(kind), "ok"], base_delay=4.0)
            asyncio.run(provider.complete(_request()))
            observed.update(sleeper.delays)
        assert len(observed) > 1, "退避必须带抖动"


class TestPassthrough:
    """包装不改变 Provider 的身份与其余行为。"""

    def test_provider_type_is_transparent(self) -> None:
        provider, inner, _ = _wrap([])
        assert provider.provider_type == inner.provider_type

    def test_stream_is_not_retried(self) -> None:
        """流式首块产出后无法回滚，所以整段不重试（见模块 docstring）。"""
        provider, inner, sleeper = _wrap(
            [_err(ProviderErrorType.TIMEOUT), "不该到这里"]
        )

        async def drain() -> list[str]:
            return [chunk async for chunk in provider.stream_complete(_request())]

        with pytest.raises(ProviderError):
            asyncio.run(drain())
        assert inner.stream_calls == 1
        assert sleeper.delays == []

    def test_stream_yields_through(self) -> None:
        provider, _, _ = _wrap(["流式内容"])

        async def drain() -> list[str]:
            return [chunk async for chunk in provider.stream_complete(_request())]

        assert asyncio.run(drain()) == ["流式内容"]

    def test_connection_test_is_not_retried(self) -> None:
        """连接测试要报告当前状态，重试会把限流中的配置显示成正常。"""
        provider, inner, sleeper = _wrap(
            [_err(ProviderErrorType.RATE_LIMITED), {"ok": True}]
        )
        with pytest.raises(ProviderError):
            asyncio.run(provider.test_connection())
        assert inner.test_connection_calls == 1
        assert sleeper.delays == []


class TestRegistryWiring:
    """生产构造路径必须套上重试，连接测试路径必须不套。"""

    def test_build_provider_wraps(self, tmp_path: Any) -> None:
        from providers.registry import build_provider
        from schemas.model_config import ProviderType, ResolvedModel

        resolved = ResolvedModel(
            model_config_id="mc-1",
            model_name="some-wire-id",
            wire_model_id="some-wire-id",
            provider_id="p-1",
            provider_type=ProviderType.OPENAI_COMPATIBLE,
            # 回环地址免 Key：这条判据由 `is_loopback_base_url` 负责，
            # 这里借它避免在测试里造 SecretStore。
            base_url="http://127.0.0.1:11434",
            api_key_ref=None,
            context_window=8192,
            max_output_tokens=1024,
            supports_structured=True,
            supports_streaming=True,
            supports_embedding=False,
            embedding_dimensions=None,
        )

        class _NoSecrets:
            def load_key(self, ref: str) -> str:  # pragma: no cover - 不该被调用
                raise AssertionError("回环地址不该解密任何 Key")

        provider = build_provider(resolved, _NoSecrets())  # type: ignore[arg-type]
        assert isinstance(provider, RetryingProvider)
        assert provider.provider_type == provider.inner.provider_type

    def test_build_provider_for_test_does_not_wrap(self) -> None:
        from providers.registry import build_provider_for_test
        from schemas.model_config import ProviderType

        provider = build_provider_for_test(
            provider_type=ProviderType.OPENAI_COMPATIBLE,
            base_url="http://127.0.0.1:11434",
            api_key="placeholder",
        )
        assert not isinstance(provider, RetryingProvider), (
            "连接测试不该重试：它要报告的是「现在通不通」"
        )
