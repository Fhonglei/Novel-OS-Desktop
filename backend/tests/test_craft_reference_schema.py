from __future__ import annotations

import pytest
from pydantic import ValidationError

from schemas.craft_reference import CraftReference


def test_empty_craft_reference_is_valid() -> None:
    assert CraftReference().model_dump()["hook"]["max_same_type_streak"] is None


def test_complete_craft_reference_is_valid() -> None:
    item = CraftReference.model_validate({
        "genre": "玄幻", "core_appeal": "逆袭", "golden_finger": {"what": "残卷", "first_failure_chapter": 10},
        "pacing": {"payoff_interval_words": 2400, "conflict_mix": {"character": .5}},
        "cast": {"female_lead_count": 2, "debut_chapters": [3, 10], "role_differentiation": ["盟友", "对手"]},
        "foreshadow": {"typical_span": 20, "max_open_count": 5},
        "hook": {"max_same_type_streak": 2}, "hard_constraints": ["拒绝后宫"], "version": 1,
    })
    assert item.hook.max_same_type_streak == 2


@pytest.mark.parametrize(
    "payload",
    [
        {"unknown": 1},
        {"hook": {"unknown": 1}},
        {"hook": {"max_same_type_streak": 0}},
        {"hook": {"max_same_type_streak": 101}},
        {"pacing": {"payoff_interval_words": 0}},
        {"foreshadow": {"typical_span": 0}},
    ],
)
def test_craft_reference_rejects_unknown_or_illegal_values(payload: dict) -> None:
    with pytest.raises(ValidationError):
        CraftReference.model_validate(payload)


def test_craft_reference_accepts_legal_boundaries() -> None:
    item = CraftReference.model_validate({
        "golden_finger": {"first_failure_chapter": 100_000},
        "pacing": {"payoff_interval_words": 1, "volume_length": 10_000},
        "foreshadow": {"typical_span": 1, "max_open_count": 0},
        "hook": {"max_same_type_streak": 1},
        "version": 1,
    })
    assert item.pacing.payoff_interval_words == 1
    assert item.hook.max_same_type_streak == 1


def test_craft_reference_keeps_structure_separate_from_style_statistics() -> None:
    fields = set(CraftReference.model_fields)
    assert "payoff_interval_words" not in fields
    assert "typical_span" not in fields
    assert "sentence_length" not in fields
