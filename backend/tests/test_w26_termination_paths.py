"""W26 质量门四条终止条件与 B4 正交性测试。"""

from __future__ import annotations

from schemas.workflow import ChapterWorkflowState
from schemas.writing import QualityAssessment
from workflows.nodes import quality_gate_revision


def _state(**updates):
    data = {
        "job_id": "job-termination",
        "project_id": "project-termination",
        "thread_id": "thread-termination",
        "chapter_id": "chapter-termination",
        "prose_draft": "正文",
        "revision_round": 1,
    }
    data.update(updates)
    return ChapterWorkflowState(**data)


def _assessment(result):
    assert "quality_assessment" in result
    assert result["quality_assessment"] is not None
    return QualityAssessment.model_validate(result["quality_assessment"])


def test_max_rounds_stops_with_quality_false_and_chinese_context():
    result = quality_gate_revision(_state(
        revision_round=3,
        findings=[{"severity": "blocker", "finding_kind": "defect"}],
        intent_request={"revision_max_rounds": 3},
    ))
    assessment = _assessment(result)
    assert assessment.quality_met is False
    assert assessment.termination_reason == "max_rounds"
    assert assessment.details["defect_blocker_count"] == 1


def test_blocker_not_decreasing_counts_only_defect_blockers():
    result = quality_gate_revision(_state(
        findings=[{"severity": "blocker", "finding_kind": "defect"}],
        defect_blocker_history=[1, 1],
    ))
    assessment = _assessment(result)
    assert assessment.quality_met is False
    assert assessment.termination_reason == "blocker_not_decreasing"


def test_flat_blocker_is_orthogonal_to_blocker_not_decreasing():
    result = quality_gate_revision(_state(
        findings=[{"severity": "blocker", "finding_kind": "flat"}],
        defect_blocker_history=[0, 0],
    ))
    assert "quality_assessment" not in result or result["quality_assessment"] is None
    assert result.get("termination_reason") is None


def test_flat_blocker_does_not_create_defect_history_when_progress_exists():
    result = quality_gate_revision(_state(
        findings=[{"severity": "blocker", "finding_kind": "flat"}],
        defect_blocker_history=[1],
    ))
    assert "quality_assessment" not in result or result["quality_assessment"] is None
    assert result.get("termination_reason") is None


def test_token_budget_stops_before_another_revision():
    result = quality_gate_revision(_state(
        findings=[{"severity": "blocker", "finding_kind": "defect"}],
        usage={"tokens_in": 60, "tokens_out": 40, "cached_tokens": 0, "cost": 0},
        intent_request={"chapter_token_budget": 100, "revision_max_rounds": 9},
    ))
    assessment = _assessment(result)
    assert assessment.quality_met is False
    assert assessment.termination_reason == "token_budget_exceeded"


def test_user_abort_is_not_quality_success():
    result = quality_gate_revision(_state(
        human_review_decision="abort",
        findings=[],
    ))
    assessment = _assessment(result)
    assert assessment.quality_met is False
    assert assessment.termination_reason == "user_aborted"


def test_quality_met_is_only_quality_met_reason_and_style_is_explicitly_skipped():
    result = quality_gate_revision(_state(findings=[]))
    assessment = _assessment(result)
    assert assessment.quality_met is True
    assert assessment.termination_reason == "quality_met"
    assert assessment.style_deviation_status == "skipped"
    assert assessment.ai_style_includes_model_layer is False
