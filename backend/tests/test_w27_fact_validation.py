"""W27 事实级校验闭环测试。"""

from __future__ import annotations

import pytest

from database.repositories import FactRepository
from database.state_manager import new_id, utcnow_iso
from schemas.facts import SourceSpan, TruthEvent, TruthEventType
from services.fact_validation_service import FactValidationService
from tests.conftest_db import make_asset, make_chapter, make_project, make_test_db as _make_test_db, make_volume

_OPEN_DATABASES = []


def make_test_db(*args, **kwargs):
    db = _make_test_db(*args, **kwargs)
    _OPEN_DATABASES.append(db)
    return db


@pytest.fixture(autouse=True)
def _close_test_databases():
    yield
    while _OPEN_DATABASES:
        _OPEN_DATABASES.pop().close()


def _base(db):
    project = make_project(db)
    volume = make_volume(db, project)
    chapter = make_chapter(db, project, volume, number=2, content="林烬倒下。")
    character = make_asset(db, project, name="林烬", status="canon")
    item = make_asset(db, project, asset_type="item", name="玄印", status="canon")
    return project, chapter, character, item


def _assertion(db, project, entity, attribute, value, *, from_chapter=1, to_chapter=None):
    assertion_id = new_id()
    db.execute(
        """
        INSERT INTO fact_assertions
            (assertion_id, project_id, entity_id, attribute, value,
             valid_from_chapter, valid_to_chapter, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'canon', ?)
        """,
        (assertion_id, project, entity, attribute, value, from_chapter, to_chapter, utcnow_iso()),
    )
    return assertion_id


def _cause_event(db, project, chapter, subject):
    event_id = new_id()
    db.execute(
        """
        INSERT INTO truth_events
            (event_id, project_id, chapter_id, event_type, subject_id, predicate,
             confidence, status, created_at)
        VALUES (?, ?, ?, 'state_change', ?, '原因', 1.0, 'candidate', ?)
        """,
        (event_id, project, chapter, subject, utcnow_iso()),
    )
    return event_id


def _event(chapter, subject, kind, prose="林烬倒下。", **kwargs):
    return TruthEvent(
        chapter_id=chapter, event_type=kind, subject_id=subject,
        predicate=kwargs.pop("predicate", "变化"), confidence=0.9,
        value_after=kwargs.pop("value_after", None),
        source_span=SourceSpan(start=0, end=len(prose)), **kwargs,
    )


def test_truth_event_enum_exactly_covers_spec():
    assert {item.value for item in TruthEventType} == {
        "state_change", "relation_change", "item_gained", "item_lost", "info_learned",
        "death", "location_move", "power_up", "oath", "betrayal",
    }


def test_candidate_event_persisted_with_cause_and_never_canon(tmp_path):
    db = make_test_db(tmp_path)
    project, chapter, character, _ = _base(db)
    event = _event(chapter, character, TruthEventType.STATE_CHANGE)
    service = FactValidationService(FactRepository(db))
    service.persist_and_check(project_id=project, chapter_id=chapter, chapter_number=2,
                              prose_draft="林烬倒下。", events=[event])
    row = db.query_one("SELECT status, source_span_start, source_span_end FROM truth_events WHERE chapter_id=?", (chapter,))
    assert dict(row) == {"status": "candidate", "source_span_start": 0, "source_span_end": 5}
    assert db.query_scalar("SELECT COUNT(*) FROM truth_events WHERE status='canon'") == 0


@pytest.mark.parametrize(
    ("name", "attribute", "value", "event_type", "event_kwargs"),
    [
        ("dead_revived", "是否存活", "死亡", TruthEventType.STATE_CHANGE, {"value_after": "存活"}),
        ("item_lost_but_used", "持有状态", "已失去", TruthEventType.ITEM_GAINED, {}),
        ("two_places", "所在位置", "城东", TruthEventType.LOCATION_MOVE, {"value_after": "城西", "timeline_position": 1}),
        ("forbidden_info", "知识状态", "未知", TruthEventType.INFO_LEARNED, {"value_after": "真相"}),
        ("power_regression", "能力等级", "9", TruthEventType.STATE_CHANGE, {"value_after": "8"}),
        ("relation_without_cause", "关系", "盟友", TruthEventType.RELATION_CHANGE, {}),
        ("oath_violation", "誓约", "不可背叛", TruthEventType.BETRAYAL, {"value_after": "背叛"}),
        ("timeline", "时间线位置", "9", TruthEventType.STATE_CHANGE, {"timeline_position": 8}),
        ("foreshadow_paid", "伏笔状态", "已回收", TruthEventType.STATE_CHANGE, {"predicate": "黑匣子"}),
    ],
)
def test_nine_conflict_types_hit(tmp_path, name, attribute, value, event_type, event_kwargs):
    db = make_test_db(tmp_path, name + ".db")
    project, chapter, character, item = _base(db)
    entity = item if name == "item_lost_but_used" else character
    _assertion(db, project, entity, attribute, value)
    if name == "two_places":
        _assertion(db, project, entity, "位置时间点", "1")
    prose = "林烬倒下。"
    event = _event(chapter, entity, event_type, prose=prose, **event_kwargs)
    plan = {"plant": ["黑匣子"]} if name == "foreshadow_paid" else {}
    _, findings = FactValidationService(FactRepository(db)).persist_and_check(
        project_id=project, chapter_id=chapter, chapter_number=2,
        prose_draft=prose, events=[event], foreshadow_plan=plan,
    )
    assert findings
    assert findings[0]["category"] == "fact"
    assert findings[0]["span_start"] == 0
    assert findings[0]["span_end"] == len(prose)


def test_nine_conflict_types_no_hit_without_conflicting_assertion(tmp_path):
    db = make_test_db(tmp_path)
    project, chapter, character, _ = _base(db)
    event = _event(chapter, character, TruthEventType.STATE_CHANGE)
    _, findings = FactValidationService(FactRepository(db)).persist_and_check(
        project_id=project, chapter_id=chapter, chapter_number=2,
        prose_draft="林烬倒下。", events=[event],
    )
    assert findings == []


def test_intentional_conflict_is_not_repeated(tmp_path):
    db = make_test_db(tmp_path)
    project, chapter, character, _ = _base(db)
    assertion_id = _assertion(db, project, character, "是否存活", "死亡")
    service = FactValidationService(FactRepository(db))
    event = _event(chapter, character, TruthEventType.STATE_CHANGE, value_after="存活")
    _, findings = service.persist_and_check(project_id=project, chapter_id=chapter, chapter_number=2,
                                             prose_draft="林烬倒下。", events=[event])
    assert findings
    conflict = db.query_one("SELECT conflict_id FROM fact_conflicts WHERE existing_assertion_id=?", (assertion_id,))
    service.mark_intentional(conflict["conflict_id"], "用户确认这是复活伏笔")
    event2 = _event(chapter, character, TruthEventType.STATE_CHANGE, value_after="存活")
    _, findings2 = service.persist_and_check(project_id=project, chapter_id=chapter, chapter_number=2,
                                             prose_draft="林烬倒下。", events=[event2])
    assert findings2 == []
    assert db.query_scalar("SELECT resolution FROM fact_conflicts WHERE conflict_id=?", (conflict["conflict_id"],)) == "intentional"


def test_three_review_perspectives_have_distinct_finding_categories():
    from schemas.workflow import ChapterWorkflowState
    from workflows.nodes import make_review_editorial

    class Reviewer:
        def __init__(self, agent, category):
            self.agent = agent
            self.category = category

        def review(self, *, context, job_id, node_name):
            return [{
                "source_agent": self.agent,
                "category": self.category,
                "severity": "major",
                "finding_kind": "flat",
                "span_start": 0,
                "span_end": 2,
                "description": f"{self.agent} 的视角问题",
                "evidence": "正文",
                "suggestion": "按该视角进行定点修改。",
                "auto_fixable": False,
            }]

    class Cancellation:
        def check(self, job_id):
            return None

    result = make_review_editorial(
        Reviewer("reviewer_reader", "character"),
        Reviewer("reviewer_professional", "logic"),
        Reviewer("reviewer_editor", "style"),
        Cancellation(),
    )(ChapterWorkflowState(
        job_id="job-review", project_id="project-review", thread_id="thread-review",
        prose_draft="正文", chapter_blueprint={}, context_packet_id="packet-review",
    ))
    categories = {item["source_agent"]: item["category"] for item in result["findings"]}
    assert categories == {
        "reviewer_reader": "character",
        "reviewer_professional": "logic",
        "reviewer_editor": "style",
    }


def test_dead_revived_alive_state_change_does_not_find_conflict(tmp_path):
    db = make_test_db(tmp_path, "dead_no_hit.db")
    project, chapter, character, _ = _base(db)
    _assertion(db, project, character, "是否存活", "存活")
    _, findings = FactValidationService(FactRepository(db)).persist_and_check(
        project_id=project, chapter_id=chapter, chapter_number=2, prose_draft="林烬倒下。",
        events=[_event(chapter, character, TruthEventType.STATE_CHANGE, value_after="受伤")])
    assert findings == []


def test_item_lost_but_used_after_retrieval_does_not_find_conflict(tmp_path):
    db = make_test_db(tmp_path, "item_no_hit.db")
    project, chapter, _, item = _base(db)
    _assertion(db, project, item, "持有状态", "已失去")
    _, findings = FactValidationService(FactRepository(db)).persist_and_check(
        project_id=project, chapter_id=chapter, chapter_number=2, prose_draft="林烬倒下。",
        events=[_event(chapter, item, TruthEventType.ITEM_GAINED, predicate="找回玄印")])
    assert findings == []


def test_character_move_at_different_timeline_position_does_not_find_conflict(tmp_path):
    db = make_test_db(tmp_path, "location_no_hit.db")
    project, chapter, character, _ = _base(db)
    _assertion(db, project, character, "所在位置", "城东")
    _assertion(db, project, character, "位置时间点", "1")
    _, findings = FactValidationService(FactRepository(db)).persist_and_check(
        project_id=project, chapter_id=chapter, chapter_number=2, prose_draft="林烬倒下。",
        events=[_event(chapter, character, TruthEventType.LOCATION_MOVE, value_after="城西", timeline_position=2)])
    assert findings == []


def test_forbidden_info_with_cause_does_not_find_conflict(tmp_path):
    db = make_test_db(tmp_path, "info_no_hit.db")
    project, chapter, character, _ = _base(db)
    _assertion(db, project, character, "知识状态", "未知")
    _, findings = FactValidationService(FactRepository(db)).persist_and_check(
        project_id=project, chapter_id=chapter, chapter_number=2, prose_draft="林烬倒下。",
        events=[_event(chapter, character, TruthEventType.INFO_LEARNED, value_after="真相", caused_by=[_cause_event(db, project, chapter, character)])])
    assert findings == []


def test_power_regression_with_explanation_does_not_find_conflict(tmp_path):
    db = make_test_db(tmp_path, "power_no_hit.db")
    project, chapter, character, _ = _base(db)
    _assertion(db, project, character, "能力等级", "9")
    _, findings = FactValidationService(FactRepository(db)).persist_and_check(
        project_id=project, chapter_id=chapter, chapter_number=2, prose_draft="林烬倒下。",
        events=[_event(chapter, character, TruthEventType.STATE_CHANGE, value_after="8", caused_by=[_cause_event(db, project, chapter, character)])])
    assert findings == []


def test_relation_change_with_cause_does_not_find_conflict(tmp_path):
    db = make_test_db(tmp_path, "relation_no_hit.db")
    project, chapter, character, _ = _base(db)
    _assertion(db, project, character, "关系", "陌生")
    _, findings = FactValidationService(FactRepository(db)).persist_and_check(
        project_id=project, chapter_id=chapter, chapter_number=2, prose_draft="林烬倒下。",
        events=[_event(chapter, character, TruthEventType.RELATION_CHANGE, caused_by=[_cause_event(db, project, chapter, character)])])
    assert findings == []


def test_oath_matching_existing_oath_does_not_find_conflict(tmp_path):
    db = make_test_db(tmp_path, "oath_no_hit.db")
    project, chapter, character, _ = _base(db)
    _assertion(db, project, character, "誓约", "守约")
    _, findings = FactValidationService(FactRepository(db)).persist_and_check(
        project_id=project, chapter_id=chapter, chapter_number=2, prose_draft="林烬倒下。",
        events=[_event(chapter, character, TruthEventType.OATH, value_after="守约")])
    assert findings == []


def test_timeline_position_ten_after_baseline_nine_does_not_find_conflict(tmp_path):
    db = make_test_db(tmp_path, "timeline_no_hit.db")
    project, chapter, character, _ = _base(db)
    _assertion(db, project, character, "时间线位置", "9")
    _, findings = FactValidationService(FactRepository(db)).persist_and_check(
        project_id=project, chapter_id=chapter, chapter_number=2, prose_draft="林烬倒下。",
        events=[_event(chapter, character, TruthEventType.STATE_CHANGE, timeline_position=10)])
    assert findings == []


def test_unlisted_foreshadow_does_not_find_conflict(tmp_path):
    db = make_test_db(tmp_path, "foreshadow_no_hit.db")
    project, chapter, character, _ = _base(db)
    _assertion(db, project, character, "伏笔状态", "已回收")
    _, findings = FactValidationService(FactRepository(db)).persist_and_check(
        project_id=project, chapter_id=chapter, chapter_number=2, prose_draft="林烬倒下。",
        events=[_event(chapter, character, TruthEventType.STATE_CHANGE, predicate="白玉簪")],
        foreshadow_plan={"plant": ["黑匣子"], "payoff": []})
    assert findings == []


def test_relation_without_cause_intentional_is_stable_across_retry(tmp_path):
    db = make_test_db(tmp_path, "relation_intentional.db")
    project, chapter, character, _ = _base(db)
    service = FactValidationService(FactRepository(db))
    event = _event(chapter, character, TruthEventType.RELATION_CHANGE, predicate="结盟")
    _, findings = service.persist_and_check(project_id=project, chapter_id=chapter, chapter_number=2,
                                             prose_draft="林烬倒下。", events=[event])
    assert findings
    conflict = db.query_one("SELECT conflict_id, new_event_id FROM fact_conflicts WHERE conflict_type='relation_without_cause'")
    service.mark_intentional(conflict["conflict_id"], "用户明确这是故意省略因果")
    _, findings2 = service.persist_and_check(project_id=project, chapter_id=chapter, chapter_number=2,
                                              prose_draft="林烬倒下。", events=[event])
    assert findings2 == []
    assert db.query_scalar("SELECT COUNT(*) FROM fact_conflicts WHERE conflict_type='relation_without_cause'") == 1
