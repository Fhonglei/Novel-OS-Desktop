from __future__ import annotations

from schemas.writing import AiStyleReport
from agents.ai_style_detector import AiStyleDetectorAgent
from providers.fake import FakeProvider
from services.style_profile_distiller import distill_style_profile
from workflows.craft_reference_checks import check_foreshadow_span, check_pacing_payoff


def test_e3_is_unavailable_and_never_passed_or_finding_layer() -> None:
    report = AiStyleDetectorAgent(provider=FakeProvider(), model_id="fake/model").detect_ai_style(prose_draft="李明走进房间").output
    assert report is not None
    assert report.model_layer_status in {"unavailable", "skipped"}
    assert report.model_layer_status != "completed"
    assert report.model_layer == {}


def test_style_profile_stats_remain_separate_from_model_layer() -> None:
    sample = "林烬握紧剑柄，望着雨幕。" * 3
    profile = distill_style_profile(sample)
    report = AiStyleDetectorAgent(provider=FakeProvider(), model_id="fake/model").detect_ai_style(prose_draft=sample, style_profile=profile).output
    assert report is not None
    assert report.stats_skipped is False
    assert report.model_layer_status != "completed"


def test_payoff_interval_changes_pacing_behavior() -> None:
    prose = "字" * 20
    assert check_pacing_payoff(prose=prose, interval_words=10, source="craft_reference", reason="configured")
    assert not check_pacing_payoff(prose=prose, interval_words=100, source="craft_reference", reason="configured")


def test_typical_span_changes_foreshadow_behavior() -> None:
    plan = {"items": [{"description": "黑印", "span": 8}]}
    assert check_foreshadow_span(foreshadow_plan=plan, typical_span=5, source="craft_reference", reason="configured")
    assert not check_foreshadow_span(foreshadow_plan=plan, typical_span=10, source="craft_reference", reason="configured")
