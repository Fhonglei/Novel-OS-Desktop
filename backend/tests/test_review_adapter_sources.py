"""审校边界回归：收齐真实 Task 输出，意见来源绑定执行元数据。"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from crewai.crews.crew_output import CrewOutput
from crewai.tasks.task_output import TaskOutput

from agents.envelope import AgentEnvelope, AgentRunStatus
from schemas.writing import ReviewReport
from workflows.adapters import AgentCheckerAdapter, AgentReviewerAdapter
from workflows.crews.editorial_review_crew import EDITORIAL_REVIEW_MEMBERS, build_editorial_review_crew
from workflows.editorial_adapter import EditorialReviewCrewAdapter
from workflows.ports import WorkflowDomainError


_PROSE = "夜里三点，河面的雾还没散。沈砚按约交出了铜印。"
_EVIDENCE = "沈砚按约交出了铜印。"
_START = _PROSE.index(_EVIDENCE)
_CONTEXT = {
    "project_id": "project", "context_packet_id": "packet", "prose_draft": _PROSE,
    "chapter_blueprint": {"chapter_goal": "交出铜印。"},
}


def _finding(source: str = "模型自报的未注册来源", *, description: str = "交出铜印前缺少决定的依据。") -> dict[str, Any]:
    return {
        "source_agent": source, "category": "logic", "severity": "major", "finding_kind": "defect",
        "span_start": _START, "span_end": len(_PROSE), "description": description,
        "evidence": _EVIDENCE, "suggestion": "补一句作出决定的原因。",
        "auto_fixable": False, "revision_round": 1,
    }


def _task(index: int, payload: Any) -> TaskOutput:
    member = EDITORIAL_REVIEW_MEMBERS[index]
    return TaskOutput(
        name=member.agent_id, agent=member.role, description=member.goal,
        raw=json.dumps(payload, ensure_ascii=False),
    )


def _crew_result(outputs: list[TaskOutput]) -> CrewOutput:
    # 采用真实 SDK 形状：raw 只包含末任务，所有成员输出在 tasks_output。
    return CrewOutput(raw=outputs[-1].raw if outputs else "[]", tasks_output=outputs)


def _bridge() -> Any:
    return SimpleNamespace(get=Mock(return_value=SimpleNamespace(render=lambda: "本章只读设定。")))


def _crew_adapter(result: Any) -> EditorialReviewCrewAdapter:
    return EditorialReviewCrewAdapter(
        lambda **kwargs: object(),
        crew_builder=lambda **kwargs: SimpleNamespace(kickoff=lambda: result),
        bridge=_bridge(),
    )


def _review(adapter: EditorialReviewCrewAdapter) -> list[dict[str, Any]]:
    return adapter.review(context=_CONTEXT, job_id="job", node_name="review_editorial")


@pytest.mark.parametrize("reverse", [False, True])
def test_crew_keeps_all_three_task_outputs_and_binds_actual_members(reverse: bool) -> None:
    """未知、自报成另一合法 Agent、冒充规则检查器都不能改变意见归属。"""
    claims = ["桩内容中的未注册来源", "reviewer_editor", "fact_validator"]
    findings = [_finding(source, description=f"第 {index + 1} 个视角的意见。") for index, source in enumerate(claims)]
    outputs = [
        _task(0, [findings[0]]),
        _task(1, {"findings": [findings[1]]}),
        _task(2, [findings[2]]),
    ]
    result = _crew_result(list(reversed(outputs)) if reverse else outputs)
    adapter = _crew_adapter(result)
    actual = _review(adapter)

    assert actual == [
        {**finding, "source_agent": member.agent_id}
        for member, finding in zip(EDITORIAL_REVIEW_MEMBERS, findings, strict=True)
    ]
    assert adapter.reviewed_agent_ids == ("reviewer_reader", "reviewer_professional", "reviewer_editor")
    assert json.loads(outputs[0].raw)[0]["source_agent"] == claims[0]
    assert _PROSE[actual[0]["span_start"]:actual[0]["span_end"]] == actual[0]["evidence"]


def test_last_task_empty_does_not_erase_reader_and_professional_findings() -> None:
    adapter = _crew_adapter(_crew_result([_task(0, [_finding()]), _task(1, [_finding()]), _task(2, [])]))
    assert [item["source_agent"] for item in _review(adapter)] == ["reviewer_reader", "reviewer_professional"]


def test_three_successful_empty_tasks_remain_a_real_zero_finding_review() -> None:
    adapter = _crew_adapter(_crew_result([_task(index, []) for index in range(3)]))
    assert _review(adapter) == []
    assert adapter.reviewed_agent_ids == ("reviewer_reader", "reviewer_professional", "reviewer_editor")


def test_validated_reports_reach_each_member_audit_contract():
    llms = {member.agent_id: SimpleNamespace(accept_task_output=Mock()) for member in EDITORIAL_REVIEW_MEMBERS}
    result = _crew_result([_task(index, []) for index in range(3)])
    adapter = EditorialReviewCrewAdapter(
        lambda **kw: llms[kw['agent_id']],
        crew_builder=lambda **kw: SimpleNamespace(kickoff=lambda: result), bridge=_bridge(),
    )
    assert _review(adapter) == []
    for member in EDITORIAL_REVIEW_MEMBERS:
        report = llms[member.agent_id].accept_task_output.call_args.args[0]
        assert report.perspective == member.agent_id
        assert report.findings == []


@pytest.mark.parametrize("defect", ["missing", "extra", "duplicate", "unknown", "unnamed", "wrong_executor"])
def test_missing_or_mismatched_task_identity_cannot_be_treated_as_complete(defect: str) -> None:
    outputs = [_task(index, []) for index in range(3)]
    if defect == "missing":
        outputs.pop(1)
    elif defect == "extra":
        outputs.append(_task(0, []))
    elif defect == "duplicate":
        outputs[1] = outputs[0]
    elif defect == "unknown":
        outputs[1] = outputs[1].model_copy(update={"name": "unknown_reviewer"})
    elif defect == "unnamed":
        outputs[1] = outputs[1].model_copy(update={"name": None})
    else:
        outputs[1] = outputs[1].model_copy(update={"agent": EDITORIAL_REVIEW_MEMBERS[0].role})

    with pytest.raises(WorkflowDomainError):
        _review(_crew_adapter(_crew_result(outputs)))


def test_raw_only_crew_result_does_not_claim_three_completed_members() -> None:
    with pytest.raises(WorkflowDomainError, match="完整"):
        _review(_crew_adapter(SimpleNamespace(raw="[]")))


@pytest.mark.parametrize("raw", [
    "不是 JSON", json.dumps(_finding()), "[7]",
    json.dumps([{**_finding(), "severity": "critical"}]),
])
def test_bad_middle_task_aborts_even_when_last_task_is_valid(raw: str) -> None:
    outputs = [_task(0, [_finding()]), _task(1, []), _task(2, [])]
    outputs[1] = outputs[1].model_copy(update={"raw": raw})
    with pytest.raises(WorkflowDomainError):
        _review(_crew_adapter(_crew_result(outputs)))


def test_crew_execution_failure_is_not_converted_to_empty_findings() -> None:
    failure = RuntimeError("第二个审校任务执行失败。")
    adapter = EditorialReviewCrewAdapter(
        lambda **kwargs: object(), bridge=_bridge(),
        crew_builder=lambda **kwargs: SimpleNamespace(kickoff=Mock(side_effect=failure)),
    )
    with pytest.raises(RuntimeError, match="第二个审校任务"):
        _review(adapter)


def test_builder_assigns_fixed_task_names_to_the_real_executors() -> None:
    crew = build_editorial_review_crew(
        llms={member.agent_id: "stub/not-a-real-model" for member in EDITORIAL_REVIEW_MEMBERS},
        context=_CONTEXT,
    )
    assert len(crew.tasks) == 3
    for task, member in zip(crew.tasks, EDITORIAL_REVIEW_MEMBERS, strict=True):
        assert task.name == member.agent_id
        assert task.agent is not None and task.agent.role == member.role
        assert task.agent.allow_delegation is False


def _report(source: str, *, empty: bool = False) -> ReviewReport:
    return ReviewReport.model_validate({
        "perspective": "continuity", "findings": [] if empty else [_finding(source)],
        "summary": "交付动作明确，动机需要补充。",
        "truth_events": [{
            "chapter_id": "chapter", "event_type": "item_lost", "subject_id": "shen_yan",
            "object_id": "seal", "predicate": "交出", "value_before": "持有", "value_after": "不再持有",
            "confidence": 0.9, "source_span": {"start": _START, "end": len(_PROSE)},
        }],
    })


def _agent_adapter(
    kind: str, report: ReviewReport | None, *,
    status: AgentRunStatus = AgentRunStatus.OK, agent_id: str | None = None,
):
    actual_id = agent_id or ("reviewer_reader" if kind == "review" else "continuity_checker")
    node_name = "review_editorial" if kind == "review" else (
        "check_redline" if actual_id == "redline_checker" else "check_continuity"
    )
    envelope = AgentEnvelope[ReviewReport](
        job_id="job", node_name=node_name,
        capability_slot="quality_reasoning", agent_id=actual_id, prompt_version="test",
        model_id="stub/model", input_packet_hash="context-hash", status=status, output=report,
        error_detail=None if status is AgentRunStatus.OK else "模型调用失败，未完成本轮审校。",
    )
    agent = SimpleNamespace(run_review=Mock(return_value=envelope), run_check=Mock(return_value=envelope))
    audit = Mock()
    adapter_type = AgentReviewerAdapter if kind == "review" else AgentCheckerAdapter
    return adapter_type(lambda job_id: agent, audit, _bridge()), envelope, audit


@pytest.mark.parametrize(("kind", "agent_id", "claim"), [
    ("review", "reviewer_reader", "桩内容中的未注册来源"),
    ("review", "reviewer_professional", "reviewer_editor"),
    ("review", "reviewer_editor", "fact_validator"),
    ("check", "redline_checker", "桩内容中的未注册来源"),
    ("check_structured", "continuity_checker", "reviewer_editor"),
    ("check_structured", "redline_checker", "fact_validator"),
])
def test_single_agent_findings_use_envelope_identity_and_preserve_report(kind: str, agent_id: str, claim: str) -> None:
    report = _report(claim)
    before = report.model_dump(mode="json")
    adapter, envelope, audit = _agent_adapter(kind, report, agent_id=agent_id)
    actual = getattr(adapter, kind)(context=_CONTEXT, job_id="job", node_name=envelope.node_name)
    expected = {**before, "findings": [{**before["findings"][0], "source_agent": envelope.agent_id}]}
    assert actual == (expected if kind == "check_structured" else expected["findings"])
    assert report.model_dump(mode="json") == before
    assert report.findings[0].evidence == _EVIDENCE
    audit.record.assert_called_once_with(envelope)


@pytest.mark.parametrize("kind", ["review", "check", "check_structured"])
def test_single_agent_empty_success_is_preserved(kind: str) -> None:
    report = _report("unused", empty=True)
    adapter, envelope, audit = _agent_adapter(kind, report)
    actual = getattr(adapter, kind)(context=_CONTEXT, job_id="job", node_name=envelope.node_name)
    assert (actual["findings"] if kind == "check_structured" else actual) == []
    if kind == "check_structured":
        assert actual["truth_events"] == report.model_dump(mode="json")["truth_events"]
    audit.record.assert_called_once_with(envelope)


@pytest.mark.parametrize("kind", ["review", "check_structured"])
@pytest.mark.parametrize("status", [AgentRunStatus.BLOCKED, AgentRunStatus.MODEL_ERROR, AgentRunStatus.SCHEMA_ERROR])
def test_failed_agent_is_audited_and_aborts_instead_of_looking_like_zero_findings(kind: str, status: AgentRunStatus) -> None:
    adapter, envelope, audit = _agent_adapter(kind, None, status=status)
    with pytest.raises(WorkflowDomainError, match="未完成本轮审校"):
        getattr(adapter, kind)(context=_CONTEXT, job_id="job", node_name=envelope.node_name)
    audit.record.assert_called_once_with(envelope)


# ---------------------------------------------------------------------------
# 格式错误带着错误信息重跑（规格 17.5）
#
# 真实模型长跑里，编辑视角一次缺逗号的 JSON 就让整章在第二轮审校失败，前面写好的
# 正文与三分钟调用全部作废。BaseAgent 那侧按 17.5 重试，Crew 适配器此前一次都不试。
# ---------------------------------------------------------------------------


class _PromptRecorder:
    """记下每次 configure_prompt 收到的输出要求，证明重跑时附上了错误信息。"""

    def __init__(self) -> None:
        self.schemas: list[str] = []

    def configure_prompt(self, context: dict[str, Any], usage: str, node_name: str) -> str:
        self.schemas.append(context["output_schema"])
        return "prompt"


def _broken(index: int) -> TaskOutput:
    member = EDITORIAL_REVIEW_MEMBERS[index]
    return TaskOutput(name=member.agent_id, agent=member.role, description=member.goal,
                      raw='[{"category": "logic" "severity": "major"}]')


def _sequenced_adapter(results: list[Any], recorders: dict[str, _PromptRecorder]) -> tuple[EditorialReviewCrewAdapter, list[int]]:
    kicks: list[int] = []

    def build(**kwargs: Any) -> Any:
        def kickoff() -> Any:
            kicks.append(1)
            return results[min(len(kicks), len(results)) - 1]
        return SimpleNamespace(kickoff=kickoff)

    adapter = EditorialReviewCrewAdapter(
        lambda **kwargs: recorders.setdefault(kwargs["agent_id"], _PromptRecorder()),
        crew_builder=build, bridge=_bridge(),
    )
    return adapter, kicks


def test_malformed_json_is_retried_with_the_error_attached() -> None:
    good = _crew_result([_task(0, [_finding()]), _task(1, []), _task(2, [])])
    bad = _crew_result([_task(0, []), _task(1, []), _broken(2)])
    recorders: dict[str, _PromptRecorder] = {}
    adapter, kicks = _sequenced_adapter([bad, good], recorders)

    findings = _review(adapter)

    assert len(kicks) == 2
    assert len(findings) == 1
    schemas = recorders[EDITORIAL_REVIEW_MEMBERS[0].agent_id].schemas
    assert "上一次输出未通过校验" not in schemas[0]
    assert "上一次输出未通过校验" in schemas[1] and "不是合法 JSON" in schemas[1]


def test_gives_up_after_three_malformed_attempts() -> None:
    bad = _crew_result([_task(0, []), _task(1, []), _broken(2)])
    adapter, kicks = _sequenced_adapter([bad], {})

    with pytest.raises(WorkflowDomainError, match="连续 3 次输出格式不合规"):
        _review(adapter)
    assert len(kicks) == 3


def test_structural_mismatch_is_not_retried() -> None:
    """少了一个任务结果是结构问题，重跑不会变：只跑一次就报。"""
    short = _crew_result([_task(0, []), _task(1, [])])
    adapter, kicks = _sequenced_adapter([short], {})

    with pytest.raises(WorkflowDomainError, match="未返回完整的三个任务结果"):
        _review(adapter)
    assert len(kicks) == 1
