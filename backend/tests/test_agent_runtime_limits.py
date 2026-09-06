"""Agent 运行限制：输出上限、总尝试次数、哪些失败值得重试（规格 3.3、17.5）。

这三件事此前都是写死的：`max_output_tokens` 各 Agent 一个数字、
`range(3)` 固定三次、所有失败一律重试满。三者共同的问题是**用户配的值
没有任何作用**——列在库里，读它的人不存在。

`max_cost` 那道闸门在 `test_agent_cost_limit.py`。
"""

from __future__ import annotations

import pytest

from agents.envelope import AgentRunStatus
from agents.intent_dispatcher import IntentDispatcherAgent
from providers.base import ProviderErrorType
from providers.fake import FakeBehavior, FakeProvider, FakeProviderConfig


def _intent_payload() -> dict[str, object]:
    return {"intent": "casual_chat", "confidence": 0.7, "reasoning": "测试"}


def _good_provider() -> FakeProvider:
    return FakeProvider(FakeProviderConfig(structured_response=_intent_payload()))


class TestOutputLimitIsClamped:
    """请求里的 max_tokens 不得超过用户给模型填的上限。"""

    def test_model_ceiling_wins_when_lower(self) -> None:
        """模型上限低于 Agent 偏好值时，发出去的是模型上限。

        这是最要紧的一条：绑一个输出上限小的模型，请求带着 Agent 自己那个
        大数字发出去，严格的服务商直接 400、宽松的静默截断——而用户的模型
        配置「明明填对了」。
        """
        provider = _good_provider()
        IntentDispatcherAgent(
            provider,
            model_id="fake/unit",
            model_max_output_tokens=256,
        ).run("测试")

        assert provider.calls[0].max_output_tokens == 256

    def test_agent_preference_wins_when_lower(self) -> None:
        """模型上限更高时用 Agent 自己的偏好值，不去顶满。

        天花板高不等于该申请那么多：意图分类要不了几千 token，而按额度预留
        显存的本地推理后端会因此明显变慢。
        """
        provider = _good_provider()
        IntentDispatcherAgent(
            provider,
            model_id="fake/unit",
            model_max_output_tokens=100_000,
        ).run("测试")

        sent = provider.calls[0].max_output_tokens
        assert sent is not None and sent < 100_000

    @pytest.mark.parametrize("ceiling", [None, 0, -1])
    def test_missing_ceiling_falls_back_to_preference(self, ceiling: int | None) -> None:
        """模型没填上限时不猜一个数字。

        `model_configs.max_output_tokens` 可空。猜一个值与写死无异，而且猜错
        的方向不可控：猜大了被上游拒，猜小了正文被截。
        """
        provider = _good_provider()
        IntentDispatcherAgent(
            provider,
            model_id="fake/unit",
            model_max_output_tokens=ceiling,
        ).run("测试")

        baseline = _good_provider()
        IntentDispatcherAgent(baseline, model_id="fake/unit").run("测试")

        assert provider.calls[0].max_output_tokens == baseline.calls[0].max_output_tokens


class TestAttemptCountComesFromConfig:
    """总尝试次数来自 `agents.max_retries`，不是写死的 3。"""

    def test_single_attempt_means_no_retry(self) -> None:
        provider = FakeProvider(FakeProviderConfig(behavior=FakeBehavior.INVALID_JSON))
        envelope = IntentDispatcherAgent(
            provider, model_id="fake/unit", max_attempts=1
        ).run("测试")

        assert len(provider.calls) == 1
        assert envelope.retry_count == 0
        assert envelope.status is AgentRunStatus.SCHEMA_ERROR

    def test_five_attempts_are_honoured(self) -> None:
        provider = FakeProvider(FakeProviderConfig(behavior=FakeBehavior.INVALID_JSON))
        envelope = IntentDispatcherAgent(
            provider, model_id="fake/unit", max_attempts=5
        ).run("测试")

        assert len(provider.calls) == 5
        assert envelope.retry_count == 4

    @pytest.mark.parametrize("configured", [0, -3])
    def test_zero_or_negative_is_clamped_to_one(self, configured: int) -> None:
        """0 不代表禁用。

        库里那一列的 CHECK 只保证非空，没有表达「禁用这个 Agent」的意图
        （禁用有 `enabled` 列）。把 0 当禁用会让一个填错的数字变成静默失效。
        """
        provider = FakeProvider(FakeProviderConfig(behavior=FakeBehavior.INVALID_JSON))
        IntentDispatcherAgent(
            provider, model_id="fake/unit", max_attempts=configured
        ).run("测试")

        assert len(provider.calls) == 1

    def test_default_stays_three(self) -> None:
        """不传时仍是三次——与迁移 001 的列默认值一致。"""
        provider = FakeProvider(FakeProviderConfig(behavior=FakeBehavior.INVALID_JSON))
        IntentDispatcherAgent(provider, model_id="fake/unit").run("测试")

        assert len(provider.calls) == 3


class TestRetryIsNarrowedToWhatAPromptCanFix:
    """本层只重试「换个 prompt 有可能改变结果」的失败（规格 17.5）。

    重试有两层：`RetryingProvider` 在内（最多 3 次调用），本层在外。
    两层相乘 = 一个持续超时最多 9 次上游调用，每次都计费、每次都要等退避。
    `providers/retrying.py` 自己写着「只能有一层」，那条约定此前被本层违反。
    """

    @pytest.mark.parametrize(
        "behavior",
        [FakeBehavior.TIMEOUT, FakeBehavior.RATE_LIMITED, FakeBehavior.NOT_FOUND],
    )
    def test_transient_and_fatal_errors_are_not_retried_here(
        self, behavior: FakeBehavior
    ) -> None:
        provider = FakeProvider(FakeProviderConfig(behavior=behavior))
        envelope = IntentDispatcherAgent(provider, model_id="fake/unit").run("测试")

        assert len(provider.calls) == 1
        assert envelope.retry_count == 0
        assert envelope.status is AgentRunStatus.MODEL_ERROR

    def test_empty_response_is_still_retried(self) -> None:
        """空响应保留重试：内层刻意不重试它，而本层重发的不是同一个请求。

        prompt 变了——空响应恰恰常由「模型被 schema 绕晕了」引起，这是本层
        唯一能救的那类。
        """
        provider = FakeProvider(FakeProviderConfig(behavior=FakeBehavior.EMPTY))
        envelope = IntentDispatcherAgent(provider, model_id="fake/unit").run("测试")

        assert len(provider.calls) == 3
        assert envelope.retry_count == 2

    def test_bad_json_is_still_retried(self) -> None:
        """契约错误照旧重试满：本层追加的就是契约提醒。"""
        provider = FakeProvider(FakeProviderConfig(behavior=FakeBehavior.INVALID_JSON))
        IntentDispatcherAgent(provider, model_id="fake/unit").run("测试")

        assert len(provider.calls) == 3

    def test_error_detail_still_names_the_cause(self) -> None:
        """少重试不等于少信息：用户要看到的那句话仍然在。

        这条盯的是「为省钱而顺手削掉了错误说明」——失败只调一次时，
        `errors` 列表里只有一条，格式化仍要走通。
        """
        provider = FakeProvider(FakeProviderConfig(behavior=FakeBehavior.TIMEOUT))
        envelope = IntentDispatcherAgent(provider, model_id="fake/unit").run("测试")

        assert envelope.error_detail is not None
        assert "第 1 次尝试失败" in envelope.error_detail
        assert "超时" in envelope.error_detail

    def test_whitelist_matches_the_inner_layer_exactly_once(self) -> None:
        """白名单与内层的可重试集合不得相交。

        相交就是叠层：同一类错误被两层各试一遍，次数相乘。这条断言把
        「只能有一层」写成机器可查的形式——将来谁往任一边加一类，
        这里立刻红。
        """
        from agents.base import _AGENT_RETRYABLE_PROVIDER_ERRORS
        from providers.retrying import _RETRYABLE

        assert not (_AGENT_RETRYABLE_PROVIDER_ERRORS & _RETRYABLE), (
            "这几类错误两层都会重试，实际调用次数是两层相乘："
            f"{_AGENT_RETRYABLE_PROVIDER_ERRORS & _RETRYABLE}"
        )
        # 两边合起来也不该漏掉「模型返回了但内容不对」这类：漏了意味着
        # 空响应一次机会都没有，而那是模型被 schema 绕晕的常见形态。
        assert ProviderErrorType.EMPTY_RESPONSE in _AGENT_RETRYABLE_PROVIDER_ERRORS
