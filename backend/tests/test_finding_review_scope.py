"""候选版本、轮次和来源必须共同限定意见与检查覆盖，历史不能回流待办。"""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.inspector_router import build_inspector_router
from database.repositories import JobRepository
from database.state_manager import StateManager
from services.workflow_finding_writer import WorkflowFindingWriter
from tests.conftest_db import make_chapter, make_job, make_project, make_test_db, make_volume


@pytest.fixture
def scope_case(tmp_path):
    db = make_test_db(tmp_path)
    project_id = make_project(db)
    chapter_id = make_chapter(db, project_id, make_volume(db, project_id), content="作者保留的正文")
    job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
    app = FastAPI()
    app.state.db = db
    app.include_router(build_inspector_router())
    with TestClient(app) as client:
        yield SimpleNamespace(
            db=db, project_id=project_id, chapter_id=chapter_id, job_id=job_id, client=client,
            writer=WorkflowFindingWriter(StateManager(db)), repo=JobRepository(db),
        )
    db.close()


def record(case, *, candidate="候选 A", prose="稿件 A", revision=0, sources=None, findings=None, job_id=None):
    return case.writer.record_review(
        project_id=case.project_id, chapter_id=case.chapter_id, job_id=job_id or case.job_id,
        review_batch_id=f"检查 {candidate} {revision}", selected_candidate_id=candidate,
        prose_draft=prose, revision_round=revision, review_round=revision,
        findings=findings or [], checked_sources=sources or [],
    )


def finding(*, source="reviewer_professional", category="logic", severity="blocker"):
    return {
        "source_agent": source, "category": category, "severity": severity, "finding_kind": "defect",
        "description": "需要复核的因果", "evidence": "稿件", "suggestion": "补充依据",
        "auto_fixable": False, "revision_round": 0,
    }


def response(case, endpoint="finding-matrix", **params):
    result = case.client.get(f"/api/chapters/{case.chapter_id}/{endpoint}", params=params)
    assert result.status_code == 200, result.text
    return result.json()


def statuses(body):
    return {item["category"]: item for item in body["category_status"]}


def test_filtering_old_candidate_never_reintroduces_its_blocker_to_current_scope(scope_case):
    case = scope_case
    old = record(case, sources=["reviewer_professional"], findings=[finding()])[0]
    current = record(
        case, candidate="候选 B", prose="稿件 B", revision=1, sources=["redline_checker"],
        findings=[finding(source="redline_checker", category="redline", severity="minor")],
    )[0]
    body = response(case, "findings")
    assert [item["finding_id"] for item in body["items"]] == [current["finding_id"]]
    assert body["by_severity"]["blocker"] == 0
    assert body["items"][0]["source_candidate_id"] == "候选 B"
    assert body["items"][0]["source_draft_hash"] == hashlib.sha256("稿件 B".encode()).hexdigest()
    assert case.repo.count_blockers(case.job_id) == 0

    scope = {
        "source_agent": "reviewer_professional", "revision_round": 0,
        "source_candidate_id": "候选 A", "source_draft_hash": old["source_draft_hash"],
    }
    assert response(case, "findings", **scope)["items"] == []
    history = response(case, "findings", include_resolved=True, **scope)
    assert [item["finding_id"] for item in history["items"]] == [old["finding_id"]]
    assert history["items"][0]["superseded_at"]
    matrix = response(case, include_resolved=True, **scope)
    assert matrix["cells"][0]["finding_ids"] == [old["finding_id"]]
    assert statuses(matrix)["logic"]["checked"] is True
    assert statuses(matrix)["redline"]["checked"] is False
    assert "历史回看" in matrix["message"]
    assert all(not item["checked"] for item in response(case, **scope)["category_status"])
    assert case.db.query_scalar("SELECT content FROM chapters WHERE chapter_id = ?", (case.chapter_id,)) == "作者保留的正文"


def test_empty_successful_round_has_version_coverage_but_does_not_borrow_other_sources(scope_case):
    case = scope_case
    record(case, sources=["reviewer_professional"], findings=[finding()])
    record(case, candidate="候选 B", prose="稿件 B", revision=2, sources=["redline_checker", "ai_style_detector"])
    body = response(case)
    assert body["cells"] == [] and body["has_any_run"] is True
    state = statuses(body)
    assert state["redline"]["checked"] is True
    assert state["logic"]["checked"] is False
    assert state["ai_style"]["checked"] is True
    assert "未执行模型层" in state["ai_style"]["scope_note"]
    rounds = response(case, "findings")["review_rounds"]
    assert len(rounds) == 1 and rounds[0]["revision_round"] == 2
    assert rounds[0]["source_candidate_id"] == "候选 B"
    assert rounds[0]["checked_sources"] == ["ai_style_detector", "redline_checker"]

    filtered = response(case, source_agent="reviewer_professional", source_candidate_id="候选 B")
    assert filtered["has_any_run"] is False
    assert not any(item["checked"] for item in filtered["category_status"])
    # 同时看 A 与 B 时，不能把 A 的逻辑通过沿用给 B，反向也一样。
    all_versions = statuses(response(case, include_resolved=True))
    assert not all_versions["logic"]["checked"]
    assert not all_versions["redline"]["checked"]


def test_legacy_finding_keeps_unknown_coverage_and_can_be_filtered_explicitly(scope_case):
    case = scope_case
    old_job, _ = make_job(case.db, case.project_id, chapter_id=case.chapter_id)
    case.db.execute(
        "INSERT INTO findings (finding_id, job_id, chapter_id, source_agent, category, severity, description, created_at) "
        "VALUES ('legacy', ?, ?, 'reviewer_professional', 'logic', 'minor', '旧版意见', '2026-09-10')",
        (old_job, case.chapter_id),
    )
    record(case, sources=["reviewer_professional"])
    assert statuses(response(case))["logic"]["checked"] is False
    selected = response(case, unrecorded_version=True)
    assert selected["cells"][0]["finding_ids"] == ["legacy"]
    assert "来源未记录" in statuses(selected)["logic"]["reason"]
    assert not any(item["checked"] for item in selected["category_status"])
    assert statuses(response(case, source_candidate_id="候选 A"))["logic"]["checked"] is True


def test_same_text_without_candidate_stays_separate_from_candidate_version(scope_case):
    case = scope_case
    record(case, candidate=None, prose="相同正文", sources=["reviewer_professional"])
    other_job, _ = make_job(case.db, case.project_id, chapter_id=case.chapter_id)
    record(case, candidate="候选 B", prose="相同正文", sources=["redline_checker"], job_id=other_job)
    draft_hash = hashlib.sha256("相同正文".encode()).hexdigest()
    plain = statuses(response(case, source_candidate_id="", source_draft_hash=draft_hash))
    assert plain["logic"]["checked"] is True
    assert plain["redline"]["checked"] is False
    candidate = statuses(response(case, source_candidate_id="候选 B", source_draft_hash=draft_hash))
    assert candidate["logic"]["checked"] is False
    assert candidate["redline"]["checked"] is True


def test_resolved_items_only_appear_in_explicit_history(scope_case):
    case = scope_case
    item = record(case, sources=["reviewer_professional"], findings=[finding()])[0]
    case.db.execute("UPDATE findings SET resolved = 1 WHERE finding_id = ?", (item["finding_id"],))
    assert response(case, "findings")["items"] == []
    assert response(case)["cells"] == []
    assert response(case, "findings", include_resolved=True)["items"][0]["resolved"] is True
    assert response(case, include_resolved=True)["cells"][0]["count"] == 1


def test_three_perspectives_use_successful_current_members_even_for_empty_rounds(scope_case):
    case = scope_case
    sources = ["reviewer_reader", "reviewer_professional", "reviewer_editor"]
    record(case, sources=sources)
    before = response(case, "review")
    assert all(item["has_run"] and item["items"] == [] for item in before["perspectives"])
    assert "已跑过 3 个视角" in before["message"]
    record(case, candidate="候选 B", prose="第二份稿件", sources=["reviewer_reader"])
    after = {item["agent_id"]: item for item in response(case, "review")["perspectives"]}
    assert after["reviewer_reader"]["has_run"] is True
    assert after["reviewer_professional"]["has_run"] is False
    assert after["reviewer_editor"]["has_run"] is False
