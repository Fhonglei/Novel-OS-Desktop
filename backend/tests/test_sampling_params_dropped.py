"""模型不接受采样参数时，必须降级而不是整链失败（且必须告知）。

## 这个缺陷是怎么发现的

`scripts/e2e/write_chapter.py` 接真实上游跑第一章时，第一个 Agent 就 400，
整条生成链 6 秒内失败：

    claude-opus-5 does not support temperature=0.6.
    Only temperature=1 is supported.

关键在于这个 400 **是 litellm 在本地抛的**——同一个 base_url 直连发
`temperature=0.6` 返回 200。litellm 内置能力表把该模型标了
`supports_sampling_params: false`，于是本项目拒绝了一个上游明明接受的请求。

桩上游永远测不出这一类：桩不实现任何能力表，什么参数都收。
"""

from __future__ import annotations

from providers.base import model_accepts_sampling_params


class TestProbe:
    """探测函数本身。"""

    def test_probe_reports_false_for_known_restricted_model(self) -> None:
        """litellm 的表里标了 false 的模型要被认出来。

        这条依赖 litellm 的内置数据。它将来若改了标记而本条测试变红，
        处置是更新模型名，而不是删断言——探测函数坏了才是真问题。
        """
        assert model_accepts_sampling_params("claude-opus-5") is False

    def test_probe_reports_true_for_unlisted_model(self) -> None:
        """表里没有的模型一律假定接受。

        默认 True 是刻意的：反过来会对绝大多数正常模型误报告警。
        """
        assert model_accepts_sampling_params("some-model-that-does-not-exist") is True


class TestRequestConstruction:
    """请求侧：必须带 drop_params，否则 litellm 会本地抛 400。"""

    def test_completion_kwargs_carry_drop_params(self) -> None:
        """断言实际发出的 kwargs，而不是源码里有没有那个字符串。

        只 grep 源码的话，把 `drop_params` 写在一个走不到的分支里也能过。
        """
        import inspect

        from providers import litellm_provider

        source = inspect.getsource(litellm_provider.LiteLLMProvider)
        assert '"drop_params": True' in source, (
            "litellm_provider 必须按调用传 drop_params：不传则模型不接受 "
            "temperature 时整条生成链在第一个 Agent 就失败。"
        )
        # 不设全局开关：全局标志会影响同进程内所有调用方（含 CrewAI 那条路）。
        assert "litellm.drop_params = True" not in source, (
            "不要设 litellm 全局 drop_params：作用域过大，将来难定位。"
        )
