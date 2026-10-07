"""精简工作流仍须保留完整上下文、候选事实、失败审计和成本限制。"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agents.compact_planning import CompactPlanningAgent
from agents.comprehensive_reviewer import ComprehensiveReviewerAgent
from agents.envelope import AgentRunStatus
from agents.prompt_loader import current_prompt_version
from providers.fake import FakeProvider, FakeProviderConfig
from schemas.compact_workflow import ChapterPlanBundle
from workflows.compact_adapters import CompactPlanningAdapter, ComprehensiveReviewAdapter
from workflows.ports import ContextPacketUnavailableError, WorkflowDomainError


def _bundle() -> dict:
    return {
        "chapter_blueprint": {
            "scene_list": [{"summary": "查出船夫隐瞒的来客"}],
            "key_beats": ["核对红泥", "决定守候"],
            "chapter_goal": "推进对送信者的调查",
            "reader_pull": {
                "opening_hook": "船夫否认靠岸，甲板却留有红泥",
                "central_question": "船夫在隐瞒谁",
                "question_resolution": "partial",
                "ending_hook": "主角决定留下等候第二趟船",
                "hook_type": "promise",
                "expectation_curve": "确认隐瞒，转向主动调查",
            },
        },
        "pacing_plan": {"tension_curve": [0.6]},
        "foreshadow_plan": {"plant": [], "payoff": [], "items": []},
        "character_constraints": [{"kind": "knowledge", "rule": "主角尚不知道送信者身份", "severity": "major"}],
        "worldbuilding_constraints": [],
    }


def _report() -> dict:
    return {
        "perspective": "comprehensive",
        "findings": [{
            "source_agent": "模型自报的角色",
            "category": "fact",
            "severity": "major",
            "description": "交接前应澄清钥匙归属。",
            "evidence": "林舟把钥匙交给守卫。",
            "suggestion": "核对前章物品状态。",
        }],
        "truth_events": [{
            "chapter_id": "chapter_12", "event_type": "item_lost", "subject_id": "linzhou",
            "object_id": "key", "predicate": "持有", "value_before": "钥匙", "value_after": None,
            "confidence": 1, "source_span": {"start": 0, "end": 10},
        }],
        "summary": "核对一处事实。",
    }


def _provider(payload: dict) -> FakeProvider:
    return FakeProvider(FakeProviderConfig(structured_response=payload))


def _review_context() -> dict:
    return {
        "project_id": "project_1", "chapter_id": "chapter_12", "context_packet_id": "packet_1",
        "prose_draft": "林舟把钥匙交给守卫。", **_bundle(),
    }


def _bridge() -> Mock:
    bridge = Mock()
    bridge.get.return_value = SimpleNamespace(render=lambda: "唯一上下文标记：主角不知道送信者身份。")
    return bridge


def test_single_planning_call_returns_all_five_writer_inputs() -> None:
    provider = _provider(_bundle())
    audit, bridge = Mock(), _bridge()
    factory = Mock(return_value=CompactPlanningAgent(provider=provider, model_id="fake/wire", model_max_output_tokens=777))
    adapter = CompactPlanningAdapter(factory, audit, bridge)

    result = adapter.plan_chapter(
        context={
            "project_id": "project_1", "context_packet_id": "packet_1",
            "intent_request": {"payload": {"chapter_goal": "今晚等船"}},
            "recent_hook_types": ["suspense", "suspense"],
            "max_same_hook_type_streak": 3,
        },
        job_id="job", node_name="compact_plan",
    )

    assert result == ChapterPlanBundle.model_validate(_bundle()).model_dump(mode="json")
    assert len(provider.calls) == 1
    request = provider.calls[0]
    assert request.max_output_tokens == 777
    assert request.model_name == "wire"
    prompt = request.messages[0]["content"]
    assert prompt.count("唯一上下文标记") == 1
    assert "今晚等船" in prompt and "必须换一种 hook_type" in prompt
    assert request.response_schema["required"] == list(_bundle())
    bridge.get.assert_called_once_with(packet_id="packet_1", project_id="project_1")
    audit.record.assert_called_once()
    envelope = audit.record.call_args.args[0]
    assert envelope.agent_id == "plot_planner" and envelope.prompt_version == "v2"
    assert envelope.tokens_in == 100 and envelope.tokens_out == 50


def test_single_comprehensive_review_preserves_facts_and_real_source() -> None:
    provider, audit, bridge = _provider(_report()), Mock(), _bridge()
    adapter = ComprehensiveReviewAdapter(
        lambda job: ComprehensiveReviewerAgent(provider=provider, model_id="fake/wire"), audit, bridge
    )
    result = adapter.review_structured(context=_review_context(), job_id="job", node_name="comprehensive_review")

    assert len(provider.calls) == 1
    assert result["findings"][0]["source_agent"] == "reviewer_editor"
    assert result["truth_events"][0]["event_type"] == "item_lost"
    assert result["truth_events"][0]["subject_id"] == "linzhou"
    assert result["truth_events"][0]["source_span"] == {"start": 0, "end": 10}
    prompt = provider.calls[0].messages[0]["content"]
    assert prompt.count("唯一上下文标记") == 1
    assert "当前章节 ID：chapter_12" in prompt
    assert "本次审稿范围为整章正文" in prompt
    assert '"tension_curve": [0.6]' in prompt
    assert '"plant": []' in prompt
    assert "主角尚不知道送信者身份" in prompt
    audit.record.assert_called_once()
    assert audit.record.call_args.args[0].prompt_version == "v4"
    assert audit.record.call_args.args[0].capability_slot == "review_reasoning"


def test_selection_scope_reaches_the_actual_model_prompt() -> None:
    scope_note = (
        "本次仅审查 selection_rewrite 的局部片段，原选区 [120, 135)。"
        "不评价整章推进、伏笔和章末钩子，不提取全章事实。"
    )
    provider = _provider({"perspective": "comprehensive", "findings": [], "truth_events": []})
    adapter = ComprehensiveReviewAdapter(
        lambda job: ComprehensiveReviewerAgent(provider=provider, model_id="fake/wire"), Mock(), _bridge(),
    )
    report = adapter.review_structured(
        context={**_review_context(), "prose_draft": "雨停了。", "scope_note": scope_note,
                 "selection_operation": "selection_rewrite", "selection_start": 120, "selection_end": 135},
        job_id="job", node_name="review_selection",
    )
    prompt = provider.calls[0].messages[0]["content"]
    assert len(provider.calls) == 1
    assert prompt.count(scope_note) == 1
    assert "本次审稿范围为整章正文" not in prompt
    assert "待审的本章完整正文" not in prompt
    assert "待审文本长度：4 个字符" in prompt
    assert "`truth_events` 必须返回空数组" in prompt
    assert report["truth_events"] == []


@pytest.mark.parametrize("missing", list(_bundle()))
def test_omitted_planning_work_is_retried_instead_of_accepted(missing: str) -> None:
    partial = _bundle()
    partial.pop(missing)
    provider = FakeProvider(FakeProviderConfig(responses=[json.dumps(partial), json.dumps(_bundle())]))
    result = CompactPlanningAgent(provider=provider, model_id="fake/wire").run_plan(
        context_packet="已确认设定", chapter_goal="查明线索"
    )
    assert result.status is AgentRunStatus.OK
    assert result.retry_count == 1 and len(provider.calls) == 2
    assert missing in provider.calls[1].messages[0]["content"]
    assert "第 1 次尝试失败" in provider.calls[1].messages[0]["content"]


def test_missing_truth_events_is_not_treated_as_clean_review() -> None:
    partial = _report()
    partial.pop("truth_events")
    provider = _provider(partial)
    agent = ComprehensiveReviewerAgent(provider=provider, model_id="fake/wire", max_attempts=1)
    audit = Mock()
    adapter = ComprehensiveReviewAdapter(lambda job: agent, audit, _bridge())

    with pytest.raises(WorkflowDomainError, match="truth_events"):
        adapter.review_structured(context=_review_context(), job_id="job", node_name="review")
    assert len(provider.calls) == 1
    audit.record.assert_called_once()
    assert audit.record.call_args.args[0].status is AgentRunStatus.SCHEMA_ERROR


def test_explicit_empty_findings_and_events_is_valid() -> None:
    provider = _provider({"perspective": "comprehensive", "findings": [], "truth_events": []})
    result = ComprehensiveReviewerAgent(provider=provider, model_id="fake/wire").run_review(
        prose_draft="雨停了。", context_packet="已确认设定", chapter_blueprint={}, chapter_id="chapter_1"
    )
    assert result.status is AgentRunStatus.OK
    assert result.output is not None and result.output.findings == [] and result.output.truth_events == []
    assert len(provider.calls) == 1


def test_format_failure_is_charged_before_retry_cost_gate() -> None:
    provider = FakeProvider(FakeProviderConfig(responses=["[]", json.dumps(_bundle())]))
    agent = CompactPlanningAgent(
        provider=provider, model_id="fake/wire", price_input_per_1m=1, price_output_per_1m=1,
        max_cost=0.00001,
    )
    result = agent.run_plan(context_packet="已确认设定", chapter_goal="查明线索")
    assert result.status is AgentRunStatus.MODEL_ERROR
    assert result.error_type == "cost_limit_exceeded"
    assert len(provider.calls) == 1


def test_missing_packet_aborts_before_creating_agent() -> None:
    factory = Mock()
    adapter = CompactPlanningAdapter(factory, Mock(), _bridge())
    with pytest.raises(ContextPacketUnavailableError):
        adapter.plan_chapter(context={"project_id": "project_1"}, job_id="job", node_name="plan")
    factory.assert_not_called()


def test_compact_prompt_uses_do_not_change_historical_templates() -> None:
    assert current_prompt_version("plot_planner") == "v1"
    assert current_prompt_version("plot_planner", "compact") == "v2"
    assert current_prompt_version("reviewer_editor") == "v1"
    assert current_prompt_version("reviewer_editor", "editorial") == "v2"
    assert current_prompt_version("reviewer_editor", "comprehensive") == "v4"


def test_factory_resolves_the_existing_agent_bindings() -> None:
    from workflows.agent_factory import WorkflowAgentFactory

    factory = WorkflowAgentFactory.__new__(WorkflowAgentFactory)
    factory._create = Mock()
    factory.compact_planner("job")
    factory._create.assert_called_with("plot_planner", CompactPlanningAgent, "job")
    factory.comprehensive_reviewer("job")
    factory._create.assert_called_with("reviewer_editor", ComprehensiveReviewerAgent, "job")


def test_confirmed_blueprint_is_preserved_when_only_supplementing_plans() -> None:
    confirmed = _bundle()["chapter_blueprint"]
    provider = _provider(_bundle())
    adapter = CompactPlanningAdapter(
        lambda job: CompactPlanningAgent(provider=provider, model_id="fake/wire"), Mock(), _bridge(),
    )
    result = adapter.plan_chapter(
        context={"project_id": "project_1", "context_packet_id": "packet_1", "confirmed_blueprint": confirmed},
        job_id="job", node_name="plan",
    )
    assert result["chapter_blueprint"] == confirmed
    assert result["chapter_blueprint"] is not confirmed
    assert "仅补配套计划" in provider.calls[0].messages[0]["content"]


def test_model_cannot_change_an_authored_confirmed_blueprint() -> None:
    changed = _bundle()
    changed["chapter_blueprint"]["scene_list"][0]["summary"] = "擅自换成一场打斗"
    audit = Mock()
    adapter = CompactPlanningAdapter(
        lambda job: CompactPlanningAgent(provider=_provider(changed), model_id="fake/wire"), audit, _bridge(),
    )
    with pytest.raises(WorkflowDomainError, match="改动了作者已确认的蓝图"):
        adapter.plan_chapter(
            context={"project_id": "project_1", "context_packet_id": "packet_1", "confirmed_blueprint": _bundle()["chapter_blueprint"]},
            job_id="job", node_name="plan",
        )
    audit.record.assert_called_once()
