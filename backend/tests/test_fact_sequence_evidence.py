"""本章状态链与证据边界：只用隔离数据库，不调用模型。"""

from __future__ import annotations

import pytest

from database.repositories import FactRepository
from database.state_manager import new_id, utcnow_iso
from schemas.facts import TruthEvent
from services.fact_validation_service import FactValidationService
from tests.conftest_db import make_asset, make_chapter, make_project, make_test_db, make_volume
from workflows.nodes import _usable_truth_events


@pytest.fixture
def novel(tmp_path):
    db = make_test_db(tmp_path, "sequence-evidence.db")
    project = make_project(db)
    chapter = make_chapter(db, project, make_volume(db, project), number=2)
    entities = {
        "hero": make_asset(db, project, name="林舟", status="canon"),
        "other": make_asset(db, project, name="周宁", status="canon"),
        "key": make_asset(db, project, name="钥匙", asset_type="item", status="canon"),
        "map": make_asset(db, project, name="地图", asset_type="item", status="canon"),
    }
    try:
        yield db, project, chapter, entities, FactValidationService(FactRepository(db))
    finally:
        db.close()


def event(chapter, subject, quote, prose, **overrides):
    start = prose.index(quote)
    return TruthEvent.model_validate({
        "chapter_id": chapter, "event_type": "location_move", "subject_id": subject,
        "predicate": "移动", "state_attribute": "所在位置", "confidence": 0.9,
        "source_quote": quote, "source_span": {"start": start, "end": start + len(quote)},
        **overrides,
    })


def check(novel, prose, events):
    _, project, chapter, _, service = novel
    return service.persist_and_check(project_id=project, chapter_id=chapter, chapter_number=2,
                                     prose_draft=prose, events=events)


def assertion(db, project, entity, attribute, value):
    key = new_id()
    db.execute("INSERT INTO fact_assertions (assertion_id,project_id,entity_id,attribute,value,valid_from_chapter,status,created_at) "
               "VALUES (?,?,?,?,?,1,'canon',?)", (key, project, entity, attribute, value, utcnow_iso()))
    return key


def test_unique_quote_repairs_offset_and_bad_quote_is_reported():
    prose = "雨停了。林舟走进院子。"
    raw = event("model-chapter", "林舟", "林舟走进院子。", prose).model_dump(mode="json")
    raw["source_span"] = {"start": 0, "end": 2}
    skips = []
    usable = _usable_truth_events([raw, {**raw, "source_quote": "不存在的句子"}], chapter_id="real-chapter", prose=prose, job_id="j", skips=skips)
    assert len(usable) == 1 and usable[0].chapter_id == "real-chapter"
    assert prose[usable[0].source_span.start:usable[0].source_span.end] == "林舟走进院子。"
    assert len(skips) == 1 and skips[0]["conflict_type"] == "invalid_event_evidence"


def test_repeated_quote_requires_exact_span():
    prose = "林舟站着。林舟站着。"
    raw = event("c", "林舟", "林舟站着。", prose).model_dump(mode="json")
    raw["source_span"] = {"start": 1, "end": 2}
    skips = []
    assert _usable_truth_events([raw], chapter_id="c", prose=prose, job_id="j", skips=skips) == []
    assert "多次" in skips[0]["reason"]
    raw["source_span"] = {"start": 5, "end": 10}
    assert _usable_truth_events([raw], chapter_id="c", prose=prose, job_id="j")[0].source_span.start == 5


def test_same_chapter_before_after_mismatch_has_two_evidence_spans(novel):
    db, _, chapter, entities, _ = novel
    prose = "林舟从东门进入院子。林舟仍从东门走进书房。"
    first = event(chapter, entities["hero"], "林舟从东门进入院子。", prose, value_before="东门", value_after="院子")
    second = event(chapter, entities["hero"], "林舟仍从东门走进书房。", prose, value_before="东门", value_after="书房")
    rows, findings = check(novel, prose, [second, first])  # 模型数组顺序不作为正文顺序。
    assert len(rows) == 2 and len(findings) == 1
    assert findings[0]["severity"] == "major"
    assert first.source_quote in findings[0]["evidence"] and second.source_quote in findings[0]["evidence"]
    assert findings[0]["span_start"] == second.source_span.start
    assert "结构化字段" in findings[0]["evidence"]
    assert db.query_scalar("SELECT COUNT(*) FROM truth_events WHERE status='canon'") == 0
    assert db.query_scalar("SELECT COUNT(*) FROM fact_assertions") == 0


def test_valid_changes_shadow_old_canon_without_mutating_it(novel):
    db, project, chapter, entities, _ = novel
    original = assertion(db, project, entities["hero"], "所在位置", "东门")
    prose = "林舟从东门进入院子。林舟从院子走进书房。"
    rows, findings = check(novel, prose, [
        event(chapter, entities["hero"], "林舟从东门进入院子。", prose, value_before="东门", value_after="院子"),
        event(chapter, entities["hero"], "林舟从院子走进书房。", prose, value_before="院子", value_after="书房"),
    ])
    assert len(rows) == 2 and findings == []
    assert db.query_scalar("SELECT value FROM fact_assertions WHERE assertion_id=?", (original,)) == "东门"


@pytest.mark.parametrize("separation", ["character", "item", "knowledge", "timeline_scope"])
def test_unrelated_entities_objects_and_time_domains_do_not_share_state(novel, separation):
    _, _, chapter, entities, _ = novel
    prose = "林舟确认了一处状态。周宁确认了另一处状态。"
    base = {"event_type": "state_change", "state_attribute": "门窗状态", "value_after": "关闭"}
    other = {"event_type": "state_change", "state_attribute": "门窗状态", "value_before": "开启", "value_after": "关闭"}
    second_subject = entities["other"] if separation == "character" else entities["hero"]
    if separation in {"item", "knowledge"}:
        attr = "持有状态" if separation == "item" else "知识状态"
        base.update(state_attribute=attr, object_id=entities["key"])
        other.update(state_attribute=attr, object_id=entities["map"])
    if separation == "timeline_scope":
        base["timeline_scope"], other["timeline_scope"] = "现实", "另一个世界"
    _, findings = check(novel, prose, [
        event(chapter, entities["hero"], "林舟确认了一处状态。", prose, **base),
        event(chapter, second_subject, "周宁确认了另一处状态。", prose, **other),
    ])
    assert findings == []


def test_lost_item_observation_is_checked_and_legitimate_retrieval_is_allowed(novel):
    _, _, chapter, entities, _ = novel
    prose = "林舟交出了钥匙。林舟仍握着钥匙。"
    lost = event(chapter, entities["hero"], "林舟交出了钥匙。", prose,
                 event_type="item_lost", state_attribute="持有状态", object_id=entities["key"], value_before="持有", value_after="未持有")
    held = event(chapter, entities["hero"], "林舟仍握着钥匙。", prose,
                 event_type="state_change", state_attribute="持有状态", object_id=entities["key"], state_operation="observation", value_after="持有")
    _, findings = check(novel, prose, [lost, held])
    assert len(findings) == 1 and "前后状态不衔接" in findings[0]["description"]

    prose2 = "林舟交出了钥匙。守卫把钥匙还给林舟。林舟仍握着钥匙。"
    regained = event(chapter, entities["hero"], "守卫把钥匙还给林舟。", prose2,
                     event_type="item_gained", state_attribute="持有状态", object_id=entities["key"], value_before="未持有", value_after="持有")
    _, findings = check(novel, prose2, [lost, regained, held])
    assert findings == []


@pytest.mark.parametrize("flags", [{"narrative_mode": "flashback"}, {"modality": "belief"}, {"modality": "hypothetical"},
                                   {"modality": "reported"}, {"modality": "negated"}, {"narrative_mode": "future"}])
def test_non_current_or_uncertain_events_do_not_rewrite_present_state(novel, flags):
    _, _, chapter, entities, service = novel
    prose = "林舟到了院子。林舟想起往事。林舟从院子走进书房。"
    rows, findings = check(novel, prose, [
        event(chapter, entities["hero"], "林舟到了院子。", prose, value_after="院子", timeline_position=10),
        event(chapter, entities["hero"], "林舟想起往事。", prose, value_after="旧城", timeline_position=1, **flags),
        event(chapter, entities["hero"], "林舟从院子走进书房。", prose, value_before="院子", value_after="书房", timeline_position=11),
    ])
    assert len(rows) == 2 and findings == []
    assert service.get_last_skips()[0]["conflict_type"] == "non_current_fact"


@pytest.mark.parametrize("times, expected", [((10, 10), "character_in_two_places"), ((10, 9), "timeline_contradiction")])
def test_same_chapter_time_conflicts_use_real_evidence_and_existing_conflict_types(novel, times, expected):
    _, _, chapter, entities, service = novel
    prose = "林舟在城东。林舟在城西。"
    _, findings = check(novel, prose, [
        event(chapter, entities["hero"], "林舟在城东。", prose, value_after="城东", timeline_position=times[0]),
        event(chapter, entities["hero"], "林舟在城西。", prose, value_after="城西", timeline_position=times[1]),
    ])
    assert len(findings) == 1 and findings[0]["severity"] == "major"
    assert service.get_last_conflicts()[0]["conflict_type"] == expected
    assert "林舟在城东。" in findings[0]["evidence"] and "林舟在城西。" in findings[0]["evidence"]


@pytest.mark.parametrize("bad", ["mention", "object", "type", "attribute"])
def test_entity_and_item_bindings_are_not_silently_reassigned(novel, bad):
    _, _, chapter, entities, service = novel
    prose = "周宁拿走了钥匙。"
    data = {"event_type": "item_gained", "state_attribute": "持有状态", "object_id": entities["key"]}
    if bad == "mention":
        data["subject_mention"] = "周宁"
    elif bad == "object":
        data["object_id"] = "不存在的物品"
    elif bad == "type":
        data["object_id"] = entities["other"]
    else:
        data["state_attribute"] = "所在位置"
    rows, findings = check(novel, prose, [event(chapter, entities["hero"], prose, prose, **data)])
    assert rows == [] and findings == [] and service.get_last_skips()


@pytest.mark.parametrize("cause_kind", ["valid", "unrelated", "future"])
def test_local_cause_requires_related_entities_and_preceding_source(novel, cause_kind):
    db, _, chapter, entities, service = novel
    prose = "周宁打开了信件。林舟得知约定。"
    cause = event(chapter, entities["other"] if cause_kind == "unrelated" else entities["hero"], "周宁打开了信件。", prose,
                  event_type="state_change", state_attribute="阅读状态", value_after="已读", local_id="e1")
    learned = event(chapter, entities["hero"], "林舟得知约定。", prose,
                    event_type="info_learned", state_attribute="知识状态", value_after="知道约定", caused_by=["e1"])
    if cause_kind == "future":
        prose = "林舟得知约定。周宁打开了信件。"
    check(novel, prose, [cause, learned])
    assert db.query_scalar("SELECT COUNT(*) FROM truth_event_causes") == (1 if cause_kind == "valid" else 0)
    assert any(item["conflict_type"] == "unresolved_cause" for item in service.get_last_skips()) == (cause_kind != "valid")


def test_matching_a_quote_does_not_claim_its_interpretation_is_true(novel):
    _, _, chapter, entities, _ = novel
    prose = "林舟站在院子里。"
    # 字面定位成立，但自由字段对原句的解释是否正确不是字符串匹配器能证明的。
    rows, _ = check(novel, prose, [event(chapter, entities["hero"], prose, prose, value_after="书房")])
    assert rows[0]["status"] == "candidate" and rows[0]["source_quote"] == prose


def test_cause_and_effect_may_share_a_sentence_without_being_self_reference(novel):
    db, _, chapter, entities, _ = novel
    prose = "林舟读完来信，得知明晚的约定。"
    check(novel, prose, [
        event(chapter, entities["hero"], prose, prose, event_type="state_change", state_attribute="阅读状态", value_after="已读", local_id="read"),
        event(chapter, entities["hero"], prose, prose, event_type="info_learned", state_attribute="知识状态", value_after="知道约定", caused_by=["read"]),
    ])
    assert db.query_scalar("SELECT COUNT(*) FROM truth_event_causes") == 1


def test_first_explicit_observation_is_compared_with_canon(novel):
    db, project, chapter, entities, _ = novel
    old = assertion(db, project, entities["hero"], "所在位置", "城外")
    prose = "林舟还在院子里。"
    _, findings = check(novel, prose, [event(chapter, entities["hero"], prose, prose,
        state_operation="observation", value_after="院子")])
    assert len(findings) == 1 and findings[0]["severity"] == "major"
    assert old in findings[0]["evidence"] and prose in findings[0]["evidence"]


def test_named_time_domain_is_not_compared_with_unscoped_canon_timestamp(novel):
    db, project, chapter, entities, service = novel
    assertion(db, project, entities["hero"], "所在位置", "城外")
    assertion(db, project, entities["hero"], "位置时间点", "10")
    assertion(db, project, entities["hero"], "时间线位置", "20")
    prose = "林舟到了院子里。"
    _, findings = check(novel, prose, [event(chapter, entities["hero"], prose, prose,
        timeline_scope="异界纪年", timeline_position=10, value_after="院子")])
    assert findings == []
    assert any("时间域" in item["reason"] for item in service.get_last_skips())


@pytest.mark.parametrize("kind", ["item", "knowledge"])
@pytest.mark.parametrize("same_object", [False, True])
def test_canon_baseline_requires_the_same_object_in_its_source(novel, kind, same_object):
    db, project, chapter, entities, service = novel
    attribute = "持有状态" if kind == "item" else "知识状态"
    target = entities["key"] if kind == "item" else entities["hero"]
    old = assertion(db, project, target, attribute, "未确认")
    source = new_id()
    db.execute("INSERT INTO truth_events (event_id, project_id, chapter_id, event_type, subject_id, object_id, "
               "predicate, confidence, status, created_at) VALUES (?, ?, ?, 'state_change', ?, ?, '记录状态', 1, 'canon', ?)",
               (source, project, chapter, entities["hero"], entities["key"] if same_object else entities["map"], utcnow_iso()))
    db.execute("INSERT INTO fact_assertion_sources (assertion_id, event_id) VALUES (?, ?)", (old, source))
    prose = "林舟确认钥匙的状态。"
    _, findings = check(novel, prose, [event(chapter, entities["hero"], prose, prose,
        event_type="state_change", state_attribute=attribute, object_id=entities["key"],
        state_operation="observation", value_after="已确认")])
    assert len(findings) == (1 if same_object else 0)
    assert any(item["conflict_type"] == "unscoped_assertion" for item in service.get_last_skips()) != same_object
