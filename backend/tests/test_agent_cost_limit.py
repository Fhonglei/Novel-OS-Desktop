"""`agents.max_cost` 成本闸门（规格 3.3）。

两层设计，这个文件只测第二层：

1. 事前提示：`ModelResolver` 在解析时按输入侧估算给警告（可能超、单价缺失
   导致上限形同虚设）。它只能是警告——输出 token 在调用前不可知。
2. 硬闸门：`BaseAgent` 累计**真实**花费，超限就不再重试。

最贵的那条路径是「三次全失败」：每次都花了钱，一个 output 都没换到。
所以闸门的价值全在失败路径上，这里的测试也都走失败路径。
"""

from __future__ import annotations

import pytest

from agents.envelope import AgentRunStatus
from agents.intent_dispatcher import IntentDispatcherAgent
from providers.fake import FakeBehavior, FakeProvider, FakeProviderConfig


def _intent_payload() -> dict[str, object]:
    return {"intent": "casual_chat", "confidence": 0.7, "reasoning": "测试"}


def _expensive_failing_provider() -> FakeProvider:
    """每次调用都返回一大堆 token，但 JSON 是坏的。

    坏 JSON 而不是超时：超时路径上 Provider 抛异常，`response` 根本没拿到，
    也就没有 usage 可记——那条路径的钱确实记不到（真实世界里也常常没有
    可靠 usage）。要测「花了钱又失败」，必须让调用本身成功、解析失败。
    """
    return FakeProvider(
        FakeProviderConfig(
            behavior=FakeBehavior.INVALID_JSON,
            input_tokens=1_000_000,
            output_tokens=1_000_000,
        )
    )


class TestGateStopsRetries:
    """超限后不再重试。"""

    def test_over_budget_stops_after_first_attempt(self) -> None:
        provider = _expensive_failing_provider()
        envelope = IntentDispatcherAgent(
            provider,
            model_id="fake/paid",
            price_input_per_1m=1.0,
            price_output_per_1m=1.0,
            max_cost=1.5,  # 一次调用就要 2.0，第一次之后必然超
        ).run("测试")

        # 只调了一次：默认会重试到三次，闸门砍掉了后两次。
        assert len(provider.calls) == 1
        assert envelope.retry_count == 0
        assert envelope.status is AgentRunStatus.MODEL_ERROR
        assert envelope.error_type == "cost_limit_exceeded"

    def test_budget_allows_a_retry_before_tripping(self) -> None:
        """上限够两次就该让它重试第二次——闸门不是「一失败就停」。"""
        provider = _expensive_failing_provider()
        envelope = IntentDispatcherAgent(
            provider,
            model_id="fake/paid",
            price_input_per_1m=1.0,
            price_output_per_1m=1.0,
            max_cost=3.0,  # 一次 2.0：第一次后 2.0 未超，第二次后 4.0 超
        ).run("测试")

        assert len(provider.calls) == 2
        assert envelope.retry_count == 1
        assert envelope.error_type == "cost_limit_exceeded"

    def test_error_detail_says_how_much_and_what_to_do(self) -> None:
        """规格 23.1：错误要说明发生了什么、可以怎么做。"""
        envelope = IntentDispatcherAgent(
            _expensive_failing_provider(),
            model_id="fake/paid",
            price_input_per_1m=1.0,
            price_output_per_1m=1.0,
            max_cost=0.5,
        ).run("测试")

        detail = envelope.error_detail or ""
        assert "2.0000" in detail, "要给出实际花了多少，否则用户不知道离上限有多远"
        assert "0.5" in detail
        assert "调高上限" in detail and "更便宜" in detail

    def test_failure_reason_is_kept_alongside_the_cost_message(self) -> None:
        """别把原始失败原因盖掉：那才是「为什么会重试」的答案。"""
        envelope = IntentDispatcherAgent(
            _expensive_failing_provider(),
            model_id="fake/paid",
            price_input_per_1m=1.0,
            price_output_per_1m=1.0,
            max_cost=0.5,
        ).run("测试")

        detail = envelope.error_detail or ""
        assert "第 1 次尝试失败" in detail


class TestGateStaysOutOfTheWay:
    """不该触发的时候一次都不触发。"""

    def test_no_limit_means_three_attempts(self) -> None:
        provider = _expensive_failing_provider()
        envelope = IntentDispatcherAgent(
            provider,
            model_id="fake/paid",
            price_input_per_1m=1.0,
            price_output_per_1m=1.0,
            max_cost=None,
        ).run("测试")

        assert len(provider.calls) == 3
        assert envelope.retry_count == 2
        assert envelope.error_type == "output_format_error"

    def test_missing_prices_make_the_gate_inert(self) -> None:
        """没填单价时闸门不生效，而且**不能**假装生效。

        `_cost()` 在缺单价时一律返回 0，于是永远不超限。这是刻意的：
        凭空估一个价会让用户以为自己有防线。真正的补救在解析层——
        `ModelResolver` 会给 `cost_limit_unenforceable` 警告。
        """
        provider = _expensive_failing_provider()
        envelope = IntentDispatcherAgent(
            provider,
            model_id="fake/unpriced",
            max_cost=0.0001,
        ).run("测试")

        assert len(provider.calls) == 3
        assert envelope.error_type == "output_format_error"

    def test_success_path_never_trips(self) -> None:
        """成功就直接返回了，哪怕这一次的花费已经超过上限。

        上限拦的是「继续烧钱」，不是「事后作废已经拿到的结果」——
        把已付费且合格的产出丢掉，用户只会再点一次，钱花两遍。
        """
        provider = FakeProvider(
            FakeProviderConfig(
                structured_response=_intent_payload(),
                input_tokens=1_000_000,
                output_tokens=1_000_000,
            )
        )
        envelope = IntentDispatcherAgent(
            provider,
            model_id="fake/paid",
            price_input_per_1m=1.0,
            price_output_per_1m=1.0,
            max_cost=0.5,
        ).run("测试")

        assert envelope.status is AgentRunStatus.OK
        assert envelope.cost == pytest.approx(2.0)
        assert len(provider.calls) == 1


class TestSpendIsPerRun:
    """累计花费按「单次任务」起算（规格 3.3），不是进程生命期。"""

    def test_second_run_starts_from_zero(self) -> None:
        agent = IntentDispatcherAgent(
            _expensive_failing_provider(),
            model_id="fake/paid",
            price_input_per_1m=1.0,
            price_output_per_1m=1.0,
            max_cost=3.0,
        )
        first = agent.run("第一次")
        second = agent.run("第二次")

        # 不清零的话第二次会在第一次调用之前就已经超限，
        # 表现为 retry_count 从 1 掉到 0——复用同一个实例的调用点就此静默降级。
        assert first.retry_count == 1
        assert second.retry_count == 1
