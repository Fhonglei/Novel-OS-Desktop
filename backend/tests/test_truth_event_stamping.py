"""连续性检查器提取的事实：chapter_id 由编排层盖章，坏的逐条丢弃。

2026-09-29 真实整章实测：18 个 Agent 全部成功、正文已写出，却在收尾时抛
「TruthEvent 的 chapter_id 必须与当前草稿章节一致」，整章失败、正文随之丢失。
检查器的上下文里根本没有 chapter_id，模型只能编；桩上游造出一致的 id，
所以测试一直绿。
"""

from __future__ import annotations

from workflows.nodes import _usable_truth_events

PROSE = "林烬推开渡口的木门，雾气涌了进来。"


def _event(**overrides) -> dict:
    event = {
        "chapter_id": "模型编的章节id",
        "event_type": "state_change",
        "subject_id": "林烬",
        "predicate": "位置",
        "value_after": "渡口",
        "confidence": 0.8,
        "source_span": {"start": 0, "end": 6},
    }
    event.update(overrides)
    return event


def test_model_supplied_chapter_id_is_overwritten() -> None:
    events = _usable_truth_events([_event()], chapter_id="real-chapter", prose=PROSE, job_id="j")
    assert [event.chapter_id for event in events] == ["real-chapter"]


def test_missing_chapter_id_is_filled() -> None:
    raw = _event()
    del raw["chapter_id"]
    events = _usable_truth_events([raw], chapter_id="real-chapter", prose=PROSE, job_id="j")
    assert len(events) == 1


def test_bad_events_are_dropped_one_by_one() -> None:
    raw = [
        _event(),
        _event(source_span={"start": 0, "end": 9999}),  # 引用区间越出正文
        _event(event_type="不存在的类型"),
        "不是对象",
        _event(predicate="修为"),
    ]
    events = _usable_truth_events(raw, chapter_id="c", prose=PROSE, job_id="j")
    assert [event.predicate for event in events] == ["位置", "修为"]
