"""综合审稿证据定位与旧 Findings 合同兼容。"""

import pytest

from schemas.compact_workflow import ComprehensiveReviewReport
from schemas.writing import Finding
from workflows.compact_adapters import ComprehensiveReviewAdapter


def finding(**changes):
    return {"source_agent": "模型自报", "category": "fact", "severity": "blocker",
            "description": "两处对同一时刻的持有者陈述不同。", "evidence": "请核对交接。", **changes}


def test_located_pair_becomes_persistent_finding_evidence_without_new_writing_fields():
    prose = "林舟交出了钥匙。钥匙仍在林舟手中。"
    grounded = ComprehensiveReviewAdapter._ground_finding(finding(evidence_pair=[
        {"source": "prose", "source_quote": "林舟交出了钥匙。", "source_span": {"start": 1, "end": 2}},
        {"source": "prose", "source_quote": "钥匙仍在林舟手中。"},
    ]), prose=prose, context="", agent_id="reviewer_editor")
    result = Finding.model_validate(grounded)
    assert result.source_agent == "reviewer_editor" and result.severity.value == "blocker"
    assert result.span_start == prose.index("钥匙仍")
    assert "证据1：prose[0,8)" in result.evidence
    assert "只证明文字出处" in result.evidence
    assert "evidence_pair" not in grounded


def test_context_pair_quotes_the_actual_input_instead_of_trusting_source_labels():
    context, prose = "已确认：林舟尚不知道暗号。", "林舟说出了暗号。"
    result = ComprehensiveReviewAdapter._ground_finding(finding(evidence_pair=[
        {"source": "context", "source_quote": "林舟尚不知道暗号。"},
        {"source": "prose", "source_quote": prose},
    ]), prose=prose, context=context, agent_id="reviewer_editor")
    assert "context[4,13)" in result["evidence"]
    assert result["span_start"] == 0 and result["span_end"] == len(prose)


@pytest.mark.parametrize("pairs", [
    [{"source": "prose", "source_quote": "不存在的原文"}, {"source": "prose", "source_quote": "林舟站着。"}],
    [{"source": "prose", "source_quote": "林舟站着。"}] * 2,
    [{"source": "prose", "source_quote": "林舟站着。"}],
])
def test_invalid_or_identical_sides_are_kept_as_review_requests_not_proven_blockers(pairs):
    result = ComprehensiveReviewAdapter._ground_finding(finding(evidence_pair=pairs),
        prose="林舟站着。", context="", agent_id="reviewer_editor")
    assert result["description"] == finding()["description"]
    assert result["severity"] == "major"
    assert "核对失败" in result["evidence"] and "不能视为已证实矛盾" in result["evidence"]
    Finding.model_validate(result)


def test_legacy_report_has_no_new_required_fields_or_false_verification_claim():
    report = ComprehensiveReviewReport.model_validate({"perspective": "comprehensive", "findings": [finding()], "truth_events": []})
    result = ComprehensiveReviewAdapter._ground_finding(report.findings[0].model_dump(mode="json"),
        prose="旧稿", context="旧上下文", agent_id="reviewer_editor")
    assert result["severity"] == "blocker" and result["evidence"] == "请核对交接。"
    assert "evidence_pair" not in result


def test_quote_offset_past_end_is_repaired_instead_of_trusting_truncated_slice():
    prose, context = "林舟站在院子。", "林舟在城外。"
    result = ComprehensiveReviewAdapter._ground_finding(finding(evidence_pair=[
        {"source": "context", "source_quote": context, "source_span": {"start": 0, "end": 999}},
        {"source": "prose", "source_quote": prose, "source_span": {"start": 0, "end": 999}},
    ]), prose=prose, context=context, agent_id="reviewer_editor")
    assert result["span_end"] == len(prose)
    assert "999" not in result["evidence"]
