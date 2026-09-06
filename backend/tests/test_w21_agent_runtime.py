"""W21 Agent 的真实 Provider 链路与运行审计测试。"""

from __future__ import annotations

import pytest

from agents.envelope import AgentRunStatus
from agents.intent_dispatcher import IntentDispatcherAgent
from agents.setting_structurer import SettingStructurerAgent
from database.agent_run_audit import AgentRunAuditStore
from providers.fake import FakeBehavior, FakeProvider, FakeProviderConfig
from tests.conftest_db import make_test_db


def _intent_payload() -> dict[str, object]:
    return {"intent": "casual_chat", "confidence": 0.7, "reasoning": "测试"}


def _setting_payload() -> dict[str, object]:
    return {
        "source_text": "角色A 是主角",
        "items": [{"asset_type": "character", "name": "角色A", "payload": {"identity": "主角"}}],
        "open_questions": [],
    }


def test_intent_dispatcher_uses_provider_structured_json_and_usage():
    provider = FakeProvider(FakeProviderConfig(structured_response=_intent_payload(), input_tokens=17, output_tokens=9, cached_tokens=4))
    envelope = IntentDispatcherAgent(provider, model_id="fake/unit").run("你好")
    assert envelope.status is AgentRunStatus.OK
    assert envelope.output is not None
    assert envelope.tokens_in == 17
    assert envelope.tokens_out == 9
    assert envelope.cached_tokens == 4
    assert provider.calls[0].response_schema is not None


def test_setting_structurer_uses_provider_structured_json():
    provider = FakeProvider(FakeProviderConfig(structured_response=_setting_payload()))
    envelope = SettingStructurerAgent(provider, model_id="fake/unit").run("角色A 是主角")
    assert envelope.status is AgentRunStatus.OK
    assert envelope.output is not None
    assert envelope.capability_slot == "setting_structuring"


@pytest.mark.parametrize(
    ("behavior", "status", "error_type", "attempts"),
    [
        # 超时与限流由 `RetryingProvider` 负责（规格 17.5），本层不再叠一遍：
        # 两层相乘会让一个持续超时变成 9 次上游调用。所以只调一次就返回。
        (FakeBehavior.TIMEOUT, AgentRunStatus.MODEL_ERROR, "provider_timeout", 1),
        (FakeBehavior.RATE_LIMITED, AgentRunStatus.MODEL_ERROR, "provider_rate_limited", 1),
        # 这两类换个 prompt 有可能改变结果，本层照旧重试满。
        (FakeBehavior.INVALID_JSON, AgentRunStatus.SCHEMA_ERROR, "output_format_error", 3),
        (FakeBehavior.EMPTY, AgentRunStatus.MODEL_ERROR, "provider_empty_response", 3),
    ],
)
def test_provider_failures_return_envelope_without_output(
    behavior, status, error_type, attempts
):
    provider = FakeProvider(FakeProviderConfig(behavior=behavior))
    envelope = IntentDispatcherAgent(provider, model_id="fake/unit").run("测试")
    assert envelope.status is status
    assert envelope.error_type == error_type
    assert envelope.retry_count == attempts - 1
    assert envelope.output is None
    assert len(provider.calls) == attempts


@pytest.fixture
def db(tmp_path):
    """临时库，用完即关。

    这一条原先在测试体里直连 `make_test_db` 而不关——Windows 上未关闭的 SQLite
    连接会让临时目录删不掉，而 pytest 的 basetemp 是固定的
    `.tmp/pytest`（见 pytest.ini 的说明），删不掉就会攒。
    """
    database = make_test_db(tmp_path)
    try:
        yield database
    finally:
        database.close()


def test_cost_and_audit_record_preserve_real_usage(db):
    provider = FakeProvider(FakeProviderConfig(structured_response=_intent_payload(), input_tokens=2_000_000, output_tokens=500_000, cached_tokens=77))
    envelope = IntentDispatcherAgent(
        provider,
        model_id="fake/paid",
        model_config_id=None,
        price_input_per_1m=2.0,
        price_output_per_1m=4.0,
    ).run("测试")
    assert envelope.cost == pytest.approx(6.0)
    run_id = AgentRunAuditStore(db).record(envelope)
    row = db.query_one("SELECT * FROM agent_runs WHERE run_id = ?", (run_id,))
    assert row is not None
    assert row["input_tokens"] == 2_000_000
    assert row["output_tokens"] == 500_000
    assert row["cached_tokens"] == 77
    assert row["cost"] == pytest.approx(6.0)
    assert row["model_name"] == "paid"
    assert row["prompt_version"] == "v1"
    assert row["status"] == "ok"


def test_missing_price_is_distinguished_by_model_config_id():
    envelope = IntentDispatcherAgent(
        FakeProvider(FakeProviderConfig(structured_response=_intent_payload())),
        model_id="fake/unpriced",
        model_config_id="configured-but-unpriced",
    ).run("测试")
    assert envelope.cost == 0.0
    assert envelope.model_config_id == "configured-but-unpriced"
