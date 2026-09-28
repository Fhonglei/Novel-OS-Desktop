"""真实工具对话必须逐轮入账，只保存结果形状，不保存作者的私稿与工具内容。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from agents.tool_conversation import ToolConversationAgent, ToolConversationRoundAudit
from database.agent_run_audit import AgentRunAuditStore
from database.connection import Database
from providers.base import CompletionRequest, CompletionResponse, TokenUsage, ToolCall
from providers.fake import FakeBehavior, FakeProvider, FakeProviderConfig
from schemas.chat_tools import ToolLoopStop, ToolName, ToolOutcome, ToolResult
from services.chat_tool_loop import ChatToolLoop
from tests.conftest_db import make_test_db


_SYSTEM = "仅供本轮使用的系统秘密：银鸦印记不能写入审计。"
_USER = "作者未公开的正文：陆遥把秘密账本藏进旧井。"
_ARGUMENT = "工具参数中的秘密关键字：第九页铜印"
_TOOL_DATA = "工具返回的私有设定：持印者其实是渡船人。"
_ANSWER = "回复中的未公开剧情：先铺垫渡船人的动机。"
_KNOWN_USAGE = TokenUsage(input_tokens=1000, output_tokens=250, cached_tokens=80)
_ROUND_COST = 0.003


class _OfflineToolExecutor:
    """只替换领域工具执行；Agent、信封校验和审计写入均使用真实实现。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def execute(self, **kwargs: Any) -> ToolResult:
        self.calls.append(kwargs)
        return ToolResult(
            call_id=kwargs["call_id"], tool_name=kwargs["tool_name"],
            outcome=ToolOutcome.OK, data={"excerpt": _TOOL_DATA},
        )


class _TimeoutOnSecondCall(FakeProvider):
    """第一次照脚本返回工具，第二次离线模拟上游超时。"""

    async def complete(self, request: CompletionRequest) -> CompletionResponse:
        if len(self.calls) == 1:
            self.config.behavior = FakeBehavior.TIMEOUT
        return await super().complete(request)


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path, "tool-conversation-audit.db")
    try:
        yield database
    finally:
        database.close()


def _config(*, tool_calls: list[list[ToolCall]] | None = None, behavior=FakeBehavior.NORMAL) -> FakeProviderConfig:
    return FakeProviderConfig(
        responses=[_ANSWER], scripted_tool_calls=tool_calls or [], behavior=behavior,
        input_tokens=_KNOWN_USAGE.input_tokens, output_tokens=_KNOWN_USAGE.output_tokens,
        cached_tokens=_KNOWN_USAGE.cached_tokens,
    )


def _call(call_id: str = "read-private-note") -> ToolCall:
    return ToolCall(
        call_id=call_id, tool_name=ToolName.SEARCH_PROJECT.value,
        arguments=json.dumps({"keyword": _ARGUMENT}, ensure_ascii=False),
    )


def _agent(provider: FakeProvider, *, max_cost: float | None = None) -> ToolConversationAgent:
    return ToolConversationAgent(
        provider, model_id="fake/audit-model", prompt_version="v2",
        price_input_per_1m=2.0, price_output_per_1m=4.0, max_cost=max_cost,
    )


def _run(db: Database, provider: FakeProvider, *, max_rounds=6, max_cost=None):
    agent = _agent(provider, max_cost=max_cost)
    executor = _OfflineToolExecutor()
    loop = ChatToolLoop(
        agent=agent, executor=executor, record_run=AgentRunAuditStore(db).record,
        max_rounds=max_rounds,
    )
    result = loop.run(
        project_id="isolated-audit-project", system_prompt=_SYSTEM,
        messages=[{"role": "user", "content": _USER}],
    )
    rows = [dict(row) for row in db.query_all("SELECT * FROM agent_runs ORDER BY rowid")]
    return result, rows, executor


def _assert_known_usage(rows: list[dict[str, Any]], rounds: int) -> None:
    assert len(rows) == rounds
    for row in rows:
        assert row["status"] == "ok"
        assert row["agent_id"] == "conversation_responder"
        assert row["capability_slot"] == "conversation_reasoning"
        assert row["prompt_version"] == "v2"
        assert row["provider"] == "fake" and row["model_name"] == "audit-model"
        assert row["model_config_id"] is None
        assert row["input_tokens"] == _KNOWN_USAGE.input_tokens
        assert row["output_tokens"] == _KNOWN_USAGE.output_tokens
        assert row["cached_tokens"] == _KNOWN_USAGE.cached_tokens
        assert row["cost"] == pytest.approx(_ROUND_COST)
        assert row["latency_ms"] >= 0
    assert sum(row["cost"] for row in rows) == pytest.approx(rounds * _ROUND_COST)


def _assert_no_private_content(rows: list[dict[str, Any]]) -> None:
    # 检查整条数据库记录，同时守住 output_payload、evidence 和其他可选文本字段。
    stored = json.dumps(rows, ensure_ascii=False)
    for private_text in (_SYSTEM, _USER, _ARGUMENT, _TOOL_DATA, _ANSWER):
        assert private_text not in stored


def _assert_failed_row(row: dict[str, Any]) -> None:
    assert row["status"] == "model_error"
    assert row["error_type"] == "provider_timeout"
    assert row["output_payload"] is None
    assert row["prompt_version"] == "v2"
    # 上游未返回 usage，表内数值占位不能被解释成已确认免费。
    assert "用量" in row["error_detail"]
    assert "费用" in row["error_detail"]
    assert "未知" in row["error_detail"]


def test_plain_answer_records_real_envelope_usage_and_only_shape(db):
    provider = FakeProvider(_config())
    outcome, rows, executor = _run(db, provider)
    assert outcome.stop is ToolLoopStop.ANSWERED
    assert outcome.text == _ANSWER and outcome.rounds == 1
    assert outcome.usage == _KNOWN_USAGE
    assert len(provider.calls) == 1 and executor.calls == []
    assert provider.calls[0].system_prompt == _SYSTEM
    _assert_known_usage(rows, 1)
    assert json.loads(rows[0]["output_payload"]) == {
        "kind": "tool_conversation_round", "response_kind": "answer",
        "tool_call_count": 0, "text_length": len(_ANSWER),
    }
    _assert_no_private_content(rows)


def test_tools_then_answer_records_each_real_round_without_tool_contents(db):
    provider = FakeProvider(_config(tool_calls=[[_call("first-read"), _call("second-read")], []]))
    outcome, rows, executor = _run(db, provider)
    assert outcome.stop is ToolLoopStop.ANSWERED
    assert outcome.text == _ANSWER and outcome.rounds == 2
    assert len(provider.calls) == 2 and len(executor.calls) == 2
    assert outcome.usage == TokenUsage(input_tokens=2000, output_tokens=500, cached_tokens=160)
    # 确认私稿、参数和工具返回确实经过了真实调用链，避免空输入让隔离断言虚假通过。
    assert _ARGUMENT in executor.calls[0]["arguments"]
    forwarded = json.dumps(provider.calls[1].messages, ensure_ascii=False)
    assert _USER in forwarded and _TOOL_DATA in forwarded and _ARGUMENT in forwarded
    _assert_known_usage(rows, 2)
    assert [json.loads(row["output_payload"]) for row in rows] == [
        {"kind": "tool_conversation_round", "response_kind": "tool_calls", "tool_call_count": 2, "text_length": 0},
        {"kind": "tool_conversation_round", "response_kind": "answer", "tool_call_count": 0, "text_length": len(_ANSWER)},
    ]
    _assert_no_private_content(rows)


@pytest.mark.parametrize("limit", ["rounds", "cost"])
def test_limit_closing_answer_is_a_second_audited_model_call(db, limit):
    provider = FakeProvider(_config(tool_calls=[[_call()], []]))
    outcome, rows, executor = _run(
        db, provider, max_rounds=1 if limit == "rounds" else 6,
        max_cost=0.001 if limit == "cost" else None,
    )
    assert outcome.stop is (ToolLoopStop.MAX_ROUNDS if limit == "rounds" else ToolLoopStop.COST_LIMIT)
    assert outcome.text == _ANSWER and outcome.rounds == 2
    assert outcome.usage == TokenUsage(input_tokens=2000, output_tokens=500, cached_tokens=160)
    assert len(provider.calls) == 2 and len(executor.calls) == 1
    assert provider.calls[0].tools
    assert provider.calls[1].tools is None
    _assert_known_usage(rows, 2)
    assert [json.loads(row["output_payload"])["response_kind"] for row in rows] == ["tool_calls", "answer"]
    _assert_no_private_content(rows)


def test_provider_failure_still_records_a_failed_envelope_with_null_output(db):
    provider = FakeProvider(_config(behavior=FakeBehavior.TIMEOUT))
    outcome, rows, executor = _run(db, provider)
    assert outcome.stop is ToolLoopStop.FAILED
    assert outcome.rounds == 0 and outcome.usage == TokenUsage()
    assert len(provider.calls) == 1 and executor.calls == []
    assert len(rows) == 1
    _assert_failed_row(rows[0])
    _assert_no_private_content(rows)


@pytest.mark.parametrize("limit", ["rounds", "cost"])
def test_failed_limit_closing_call_is_recorded_once_without_changing_known_totals(db, limit):
    provider = _TimeoutOnSecondCall(_config(tool_calls=[[_call()]]))
    outcome, rows, executor = _run(
        db, provider, max_rounds=1 if limit == "rounds" else 6,
        max_cost=0.001 if limit == "cost" else None,
    )
    assert outcome.stop is ToolLoopStop.FAILED
    assert outcome.rounds == 1 and outcome.usage == _KNOWN_USAGE
    assert len(provider.calls) == 2 and len(executor.calls) == 1
    assert provider.calls[1].tools is None
    assert len(rows) == 2
    _assert_known_usage(rows[:1], 1)
    _assert_failed_row(rows[1])
    assert [row["status"] for row in rows] == ["ok", "model_error"]
    _assert_no_private_content(rows)


def test_success_audit_requires_a_real_round_result(db):
    provider = FakeProvider(_config())
    with pytest.raises(ValueError, match="真实结果"):
        _agent(provider).envelope_for(usage=_KNOWN_USAGE, latency_ms=1)
    assert provider.calls == []
    assert db.query_scalar("SELECT COUNT(*) FROM agent_runs") == 0


@pytest.mark.parametrize("invalid", [
    {"tool_call_count": -1}, {"text_length": -1}, {"prompt": _SYSTEM},
])
def test_audit_shape_rejects_negative_counts_and_private_extra_fields(invalid):
    with pytest.raises(ValidationError):
        ToolConversationRoundAudit.model_validate({
            "response_kind": "answer", "tool_call_count": 0, "text_length": 1, **invalid,
        })
