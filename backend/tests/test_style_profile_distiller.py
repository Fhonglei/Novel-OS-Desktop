from __future__ import annotations

import pytest

from agents.ai_style_detector import AiStyleDetectorAgent
from schemas.style_profile import StyleSourceType
from services.style_profile_distiller import distill_style_profile
from providers.fake import FakeProvider

SAMPLE = "“你来了？”林烬握紧剑柄，望着雨幕。\n\n他没有说话，只是向前走了一步。风声掠过耳边，心里发紧。"


def test_distillation_is_deterministic_and_records_chinese_dialogue() -> None:
    first = distill_style_profile(SAMPLE, source_note="本人样章")
    second = distill_style_profile(SAMPLE, source_note="本人样章")
    assert first.sample_word_count == second.sample_word_count > 20
    assert first.sentence_length.model_dump() == second.sentence_length.model_dump()
    assert first.paragraph_length.model_dump() == second.paragraph_length.model_dump()
    assert first.vocabulary.model_dump() == second.vocabulary.model_dump()
    assert first.syntax.model_dump() == second.syntax.model_dump()
    assert first.emotion.model_dump() == second.emotion.model_dump()
    assert first.syntax.dialogue_ratio > 0


@pytest.mark.parametrize("text", ["", "太短"])
def test_distillation_rejects_empty_or_short_sample(text: str) -> None:
    with pytest.raises(ValueError, match="不能为空|过短"):
        distill_style_profile(text)


def test_distillation_rejects_overlong_sample() -> None:
    with pytest.raises(ValueError, match="过长"):
        distill_style_profile("字" * 200_001)


def test_non_self_written_source_cannot_use_distillation_entry() -> None:
    with pytest.raises(ValueError, match="self_written"):
        distill_style_profile(SAMPLE, source_type=StyleSourceType.REVISED_FROM_AI)


def test_ai_style_stats_explicitly_skip_without_baseline_and_compare_with_baseline() -> None:
    agent = AiStyleDetectorAgent(provider=FakeProvider(), model_id="fake/model")
    skipped = agent.detect_ai_style(prose_draft=SAMPLE).output
    assert skipped is not None
    assert skipped.rules_skipped is False
    assert skipped.stats_skipped is True
    assert skipped.style_deviation_status == "skipped"
    assert "无 StyleProfile 基线，未运行统计层。" == skipped.stats_skip_reason
    assert skipped.style_deviation != "通过"

    profile = distill_style_profile(SAMPLE)
    checked = agent.detect_ai_style(prose_draft=SAMPLE, style_profile=profile).output
    assert checked is not None
    assert checked.stats_skipped is False
    assert checked.style_deviation_status == "checked"
    assert checked.stats_summary
    assert all(
        {"actual", "baseline", "tolerance", "deviation", "within_tolerance"}
        <= set(metric.model_dump())
        for metric in checked.stats_summary.values()
    )
    metric = next(iter(checked.stats_summary.values()))
    assert metric.actual == metric.baseline
    assert metric.within_tolerance is True
