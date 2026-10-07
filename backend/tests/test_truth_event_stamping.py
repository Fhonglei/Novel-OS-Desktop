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


class TestReferenceResolution:
    """主语/宾语用名字写回来：换成 asset_id；库里没有的丢弃并留痕，不再外键失败。"""

    def _service(self, tmp_path):
        from database.repositories import FactRepository
        from services.fact_validation_service import FactValidationService
        from tests.conftest_db import make_asset, make_chapter, make_project, make_test_db, make_volume

        db = make_test_db(tmp_path, "fact_refs.db")
        project_id = make_project(db)
        chapter_id = make_chapter(db, project_id, make_volume(db, project_id), number=1)
        hero = make_asset(db, project_id, name="沈砚", status="canon")
        return db, FactValidationService(FactRepository(db)), project_id, chapter_id, hero

    def _events(self, chapter_id: str, *raw: dict):
        from schemas.facts import TruthEvent

        return [TruthEvent.model_validate({**_event(), "chapter_id": chapter_id, **item}) for item in raw]

    def test_names_become_ids_and_unknowns_are_dropped(self, tmp_path) -> None:
        db, service, project_id, chapter_id, hero = self._service(tmp_path)
        try:
            events = self._events(
                chapter_id,
                {"subject_id": "沈砚", "object_id": "铜印", "predicate": "取出铜印"},
                {"subject_id": "交货人", "predicate": "现身"},
                {"subject_id": hero, "predicate": "上岸", "caused_by": ["编出来的事件id"]},
            )
            rows, _ = service.persist_and_check(
                project_id=project_id, chapter_id=chapter_id, chapter_number=1,
                prose_draft=PROSE, events=events,
            )
            stored = db.query_all("SELECT subject_id, object_id, predicate FROM truth_events ORDER BY predicate")
            assert [(r["subject_id"], r["object_id"]) for r in stored] == [(hero, None), (hero, None)]
            assert db.query_scalar("SELECT COUNT(*) FROM truth_event_causes") == 0
            skips = service.get_last_skips()
            assert [s["conflict_type"] for s in skips] == ["unresolved_object", "unresolved_subject", "unresolved_cause"]
            assert "交货人" in skips[1]["reason"]
            assert "未作为解释依据" in skips[2]["reason"]
        finally:
            db.close()
