"""完整审校意见在向导、章节审阅与首页之间的一致性回归。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.inspector_router import build_inspector_router
from api.jobs_router import build_jobs_router
from database.job_store import JobStore
from database.repositories import ContextPacketRepository, JobRepository
from database.state_manager import StateManager
from schemas.workflow import ChapterWorkflowState, _merge_completed_nodes
from services.dashboard_service import DashboardService
from services.job_event_bus import JobEventBus
from services.jobs_service import JobsService
from services.workflow_finding_writer import WorkflowFindingWriter
from tests.conftest_db import make_chapter, make_job, make_project, make_test_db, make_volume
from tests.test_w26_interrupt_resume import _Revisor, _Writer, _deps
from workflows.executor import ChapterWorkflowExecutor
from workflows.nodes import make_aggregate_findings, reset_review_cycle
from workflows.ports import WorkflowDomainError


_REVIEW_NODES = ["review_editorial", "check_continuity", "check_redline", "detect_ai_style"]


def _finding(**overrides):
    return {
        "source_agent": "reviewer_editor", "category": "logic", "severity": "major",
        "finding_kind": "defect", "description": "人物尚未获得线索，需要补充因果。",
        "evidence": "第一份", "span_start": 2, "span_end": 5,
        "suggestion": "补充发现线索的过程。", "auto_fixable": False,
        "revision_round": 0, **overrides,
    }


class _Reviewer:
    def __init__(self, rounds, *, fail_on=None):
        self.rounds = rounds
        self.fail_on = fail_on
        self.calls = 0

    def review(self, **kwargs):
        self.calls += 1
        if self.calls == self.fail_on:
            raise RuntimeError("模拟审校未完整返回")
        return self.rounds[min(self.calls - 1, len(self.rounds) - 1)]


class _ReplacingRevisor:
    def revise(self, **kwargs):
        prose = kwargs["context"]["prose_draft"]
        return {"edits": [{
            "edit_id": "补充线索", "span_start": 0, "span_end": len(prose),
            "original_text": prose, "revised_text": "这是修订后的草稿。",
        }]}


class _CountingChecker:
    def __init__(self, *, fail_on=None):
        self.fail_on = fail_on
        self.calls = 0

    def check(self, **kwargs):
        self.calls += 1
        if self.calls == self.fail_on:
            raise RuntimeError("模拟连续性检查失败")
        return []


@pytest.fixture
def case(tmp_path: Path):
    db = make_test_db(tmp_path, "workflow-findings.db")
    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, content="作者原有正文。")
    job_id, thread_id = make_job(db, project_id, chapter_id=chapter_id)
    bus = JobEventBus()
    value = SimpleNamespace(
        db=db, project_id=project_id, volume_id=volume_id, chapter_id=chapter_id,
        job_id=job_id, thread_id=thread_id, bus=bus, executors=[],
        writer=WorkflowFindingWriter(StateManager(db)), repo=JobRepository(db),
    )
    try:
        yield value
    finally:
        for executor in value.executors:
            executor.shutdown()
        bus.close()
        db.close()


def _start(case, reviewer, *, revisor=None, candidate_count=1, checker=None):
    base = _deps(_Writer(), revisor or _Revisor())
    deps = replace(
        base, editorial_reviewer=reviewer,
        continuity_checker=checker or base.continuity_checker,
    )
    store = JobStore(case.db, event_publisher=case.bus)
    executor = ChapterWorkflowExecutor(
        db=case.db, job_store=store, job_event_bus=case.bus,
        cancellation=deps.cancellation, deps=deps,
    )
    case.executors.append(executor)
    executor.start_chapter_workflow(
        job_id=case.job_id, project_id=case.project_id, chapter_id=case.chapter_id,
        thread_id=case.thread_id, intent_request={"candidate_count": candidate_count},
    )
    service = JobsService(
        job_store=store, job_repo=case.repo, context_repo=ContextPacketRepository(case.db),
        cancellation=deps.cancellation, executor=executor,
    )
    return executor, service


def _args(case, **overrides):
    return {
        "project_id": case.project_id, "chapter_id": case.chapter_id, "job_id": case.job_id,
        "review_batch_id": "初次审校", "selected_candidate_id": "候选 A",
        "prose_draft": "这是第一份草稿。", "revision_round": 0, "review_round": 0,
        "findings": [_finding()], **overrides,
    }


def _snapshot(case, executor):
    return executor._compile(case.job_id).get_state(
        {"configurable": {"thread_id": case.thread_id}},
    ).values


def _jobs_app(case, executor, service):
    app = FastAPI()
    app.state.db = case.db
    app.state.job_event_bus = case.bus
    app.state.job_store = service.job_store
    app.state.cancellation_registry = service.cancellation
    app.state.job_executor = executor
    app.include_router(build_jobs_router())
    return app


def test_real_workflow_projects_nonempty_findings_to_inspector_dashboard_and_wizard(case):
    executor, service = _start(case, _Reviewer([[_finding()]]))
    state = _snapshot(case, executor)
    assert case.repo.get(case.job_id)["status"] == "awaiting_user"
    assert state["review_batch_id"]
    rows = case.repo.list_findings_by_chapter(case.chapter_id)
    assert len(rows) == 1
    assert state["findings"][0]["finding_id"] == rows[0]["finding_id"]
    assert state["findings_history"][-1] == state["findings"]
    assert rows[0]["revision_round"] == 0
    provenance = dict(case.db.query_one("SELECT * FROM finding_review_provenance"))
    assert provenance["source_candidate_id"] == state["selected_candidate_id"]
    assert provenance["source_draft_hash"] == hashlib.sha256(state["prose_draft"].encode()).hexdigest()
    assert provenance["revision_round"] == 0
    # _deps 保留三个旧端口；空意见成员也真实执行，不能从完成来源中删掉。
    assert set(json.loads(provenance["checked_sources"])) == {
        "reviewer_reader", "reviewer_professional", "reviewer_editor",
        "continuity_checker", "redline_checker", "ai_style_detector",
    }

    app = FastAPI()
    app.state.db = case.db
    app.include_router(build_inspector_router())
    with TestClient(app) as client:
        response = client.get(f"/api/chapters/{case.chapter_id}/findings")
        assert response.status_code == 200
        assert response.json()["items"][0]["finding_id"] == rows[0]["finding_id"]
        report = client.get(f"/api/chapters/{case.chapter_id}/review-report")
        assert report.status_code == 200
        assert report.json()["majors"][0]["finding_id"] == rows[0]["finding_id"]
    card = DashboardService(case.db).build().projects[0]
    assert card.unresolved_findings == {"blocker": 0, "major": 1, "minor": 0}

    case.db.execute("UPDATE findings SET resolved = 1 WHERE finding_id = ?", (rows[0]["finding_id"],))
    assert service.findings(case.job_id)[0]["resolved"] == 1
    assert "resolved" not in state["findings"][0]
    chapter = case.db.query_one("SELECT content, draft_content FROM chapters WHERE chapter_id = ?", (case.chapter_id,))
    assert dict(chapter) == {"content": "作者原有正文。", "draft_content": None}
    assert case.db.query_scalar("SELECT COUNT(*) FROM bible_assets") == 0
    assert case.db.query_scalar("SELECT COUNT(*) FROM truth_events") == 0


@pytest.mark.parametrize("second_round", [[], [_finding(severity="minor")]])
def test_complete_revision_round_replaces_old_blockers_even_when_empty(case, second_round):
    executor, _ = _start(
        case, _Reviewer([[_finding(severity="blocker")], second_round]),
        revisor=_ReplacingRevisor(),
    )
    state = _snapshot(case, executor)
    assert case.repo.get(case.job_id)["status"] == "awaiting_user"
    assert state["revision_round"] == 1
    assert len(state["findings_history"]) == 2
    assert len(state["findings"]) == len(second_round)
    assert len(case.repo.list_findings_by_chapter(case.chapter_id)) == len(second_round)
    assert case.repo.count_blockers(case.job_id) == 0
    history = case.repo.list_findings(case.job_id)
    old = next(item for item in history if item["revision_round"] == 0)
    assert old["superseded_at"] is not None and old["resolved"] == 0
    assert case.db.query_scalar("SELECT COUNT(*) FROM finding_review_rounds") == 2
    assert DashboardService(case.db).build().projects[0].unresolved_findings["blocker"] == 0
    if second_round:
        current = state["findings"][0]
        assert current["revision_round"] == 1
        assert current["source_draft_hash"] == hashlib.sha256(state["prose_draft"].encode()).hexdigest()
        assert current["source_draft_hash"] != state["selected_draft_hash"]


def test_replay_preserves_resolved_timestamp_and_does_not_revive_history(case):
    args = _args(case)
    first = case.writer.record_review(**args)
    finding_id = first[0]["finding_id"]
    case.db.execute("UPDATE findings SET resolved = 1 WHERE finding_id = ?", (finding_id,))
    original = dict(case.db.query_one("SELECT * FROM findings WHERE finding_id = ?", (finding_id,)))
    assert case.writer.record_review(**args) == first
    assert dict(case.db.query_one("SELECT * FROM findings WHERE finding_id = ?", (finding_id,))) == original
    latest = case.writer.record_review(**_args(case, review_batch_id="明确重审"))
    assert latest[0]["finding_id"] != finding_id
    case.writer.record_review(**args)
    active = case.repo.list_findings_by_chapter(case.chapter_id)
    assert [item["finding_id"] for item in active] == [latest[0]["finding_id"]]
    assert next(item for item in case.repo.list_findings(case.job_id) if item["finding_id"] == finding_id)["resolved"] == 1


def test_empty_round_has_replay_identity_and_cannot_invalidate_a_newer_round(case):
    case.writer.record_review(**_args(case))
    empty = _args(case, findings=[], review_round=1)
    case.writer.record_review(**empty)
    assert case.repo.list_findings_by_chapter(case.chapter_id) == []
    latest = case.writer.record_review(**_args(case, review_batch_id="新批次"))
    case.writer.record_review(**empty)
    active = case.repo.list_findings_by_chapter(case.chapter_id)
    assert [item["finding_id"] for item in active] == [latest[0]["finding_id"]]
    assert case.db.query_scalar("SELECT COUNT(*) FROM finding_review_rounds") == 3


def test_new_complete_round_does_not_supersede_another_job_in_the_same_chapter(case):
    case.writer.record_review(**_args(case))
    other_job, _ = make_job(case.db, case.project_id, chapter_id=case.chapter_id)
    other = case.writer.record_review(**_args(case, job_id=other_job))
    case.writer.record_review(**_args(case, findings=[], review_round=1))
    active = case.repo.list_findings_by_chapter(case.chapter_id)
    assert [item["finding_id"] for item in active] == [other[0]["finding_id"]]


def test_completed_aggregate_replay_does_not_append_history_or_write_again(case):
    records = case.writer.record_review(**_args(case))
    state = ChapterWorkflowState(
        job_id=case.job_id, project_id=case.project_id, chapter_id=case.chapter_id,
        thread_id=case.thread_id, prose_draft="这是第一份草稿。",
        completed_nodes=[*_REVIEW_NODES, "aggregate_findings"],
        findings=records, findings_history=[records],
    )
    assert make_aggregate_findings(case.writer)(state) == {}
    assert state.findings_history == [records]
    assert case.db.query_scalar("SELECT COUNT(*) FROM finding_review_rounds") == 1


@pytest.mark.parametrize("switch_candidate", [False, True])
def test_explicit_restart_allocates_new_batch_even_for_same_draft_and_round(case, switch_candidate):
    executor, service = _start(case, _Reviewer([[_finding()]]), candidate_count=2)
    before = _snapshot(case, executor)
    old_id = before["findings"][0]["finding_id"]
    if switch_candidate:
        candidate = next(item for item in service.candidates(case.job_id) if not item["selected"])
        service.select_candidate(case.job_id, candidate["candidate_id"])
    else:
        updates = reset_review_cycle(ChapterWorkflowState.model_validate(before))
        updates.update({"findings_history": [], "defect_blocker_history": []})
        executor.restart_review(case.job_id, updates)
    executor._futures[case.job_id].result(timeout=10)
    after = _snapshot(case, executor)
    assert case.repo.get(case.job_id)["status"] == "awaiting_user"
    assert after["review_batch_id"] != before["review_batch_id"]
    assert after["revision_round"] == before["revision_round"] == 0
    assert after["prose_draft"] == before["prose_draft"]
    assert after["findings"][0]["finding_id"] != old_id
    assert case.repo.list_findings_by_chapter(case.chapter_id)[0]["finding_id"] == after["findings"][0]["finding_id"]
    old = next(item for item in case.repo.list_findings(case.job_id) if item["finding_id"] == old_id)
    assert old["superseded_at"] is not None and old["resolved"] == 0


@pytest.mark.parametrize("node_name", [*_REVIEW_NODES, "aggregate_findings"])
def test_rerunning_completed_review_node_starts_and_persists_a_complete_new_round(case, node_name):
    reviewer = _Reviewer([[_finding()], [_finding(severity="minor", description="重审发现新的衔接问题。")]])
    checker = _CountingChecker()
    executor, service = _start(case, reviewer, checker=checker)
    before = _snapshot(case, executor)
    assert node_name in before["completed_nodes"]
    old_id = before["findings"][0]["finding_id"]

    with TestClient(_jobs_app(case, executor, service)) as client:
        response = client.post(f"/api/jobs/{case.job_id}/rerun-node", json={"node_name": node_name})
        assert response.status_code == 200, response.text
    executor._futures[case.job_id].result(timeout=10)

    after = _snapshot(case, executor)
    assert case.repo.get(case.job_id)["status"] == "awaiting_user"
    assert after["review_batch_id"] != before["review_batch_id"]
    assert after["prose_draft"] == before["prose_draft"]
    assert after["selected_candidate_id"] == before["selected_candidate_id"]
    assert after["revision_round"] == before["revision_round"]
    assert reviewer.calls == 2 and checker.calls == 2
    assert executor._deps.prose_writer.calls == 1
    assert len(after["findings_history"]) == 2
    current_ids = {item["finding_id"] for item in after["findings"]}
    assert old_id not in current_ids
    assert current_ids == {item["finding_id"] for item in case.repo.list_findings_by_chapter(case.chapter_id)}
    assert len(current_ids) == 1
    assert case.db.query_scalar("SELECT COUNT(*) FROM finding_review_rounds") == 2


@pytest.mark.parametrize("node_name", ["review_editorial", "check_continuity"])
def test_rerunning_a_failed_review_node_keeps_its_batch_and_completed_siblings(case, node_name):
    reviewer = _Reviewer([[_finding()]], fail_on=1 if node_name == "review_editorial" else None)
    checker = _CountingChecker(fail_on=1 if node_name == "check_continuity" else None)
    executor, service = _start(case, reviewer, checker=checker)
    before = _snapshot(case, executor)
    assert case.repo.get(case.job_id)["status"] == "failed"
    assert node_name not in before["completed_nodes"]
    failed_source = "reviewer_reader" if node_name == "review_editorial" else "continuity_checker"
    assert failed_source not in before.get("reviewed_sources", [])
    assert case.db.query_scalar("SELECT COUNT(*) FROM finding_review_provenance") == 0

    with TestClient(_jobs_app(case, executor, service)) as client:
        response = client.post(f"/api/jobs/{case.job_id}/rerun-node", json={"node_name": node_name})
        assert response.status_code == 200, response.text

    after = _snapshot(case, executor)
    assert case.repo.get(case.job_id)["status"] == "awaiting_user"
    assert after["review_batch_id"] == before["review_batch_id"]
    assert reviewer.calls == (2 if node_name == "review_editorial" else 1)
    assert checker.calls == (2 if node_name == "check_continuity" else 1)
    assert executor._deps.prose_writer.calls == 1
    assert len(after["findings"]) == 1
    assert after["findings"][0]["finding_id"] == case.repo.list_findings_by_chapter(case.chapter_id)[0]["finding_id"]
    assert case.db.query_scalar("SELECT COUNT(*) FROM finding_review_rounds") == 1


def test_explicit_same_draft_review_failure_keeps_the_previous_complete_findings(case):
    executor, service = _start(case, _Reviewer([[_finding()]], fail_on=2))
    before = case.repo.list_findings_by_chapter(case.chapter_id)
    service.rerun_node(case.job_id, "review_editorial")
    executor._futures[case.job_id].result(timeout=10)
    assert case.repo.get(case.job_id)["status"] == "failed"
    assert case.repo.list_findings_by_chapter(case.chapter_id) == before
    assert case.db.query_scalar("SELECT COUNT(*) FROM finding_review_rounds") == 1


def test_review_sources_reset_between_rounds_and_empty_round_keeps_actual_coverage(case):
    reviewer = _Reviewer([[]])
    executor, service = _start(case, reviewer)
    first = _snapshot(case, executor)
    expected_sources = {
        "reviewer_reader", "reviewer_professional", "reviewer_editor",
        "continuity_checker", "redline_checker", "ai_style_detector",
    }
    assert set(first["reviewed_sources"]) == expected_sources
    # 先验证重置边界确实清空旧轮；重审后同样的六个端口会再次真实完成。
    updates = reset_review_cycle(ChapterWorkflowState.model_validate(first))
    assert _merge_completed_nodes(first["reviewed_sources"], updates["reviewed_sources"]) == []
    service.rerun_node(case.job_id, "review_editorial")
    executor._futures[case.job_id].result(timeout=10)
    second = _snapshot(case, executor)
    assert reviewer.calls == 2
    assert second["review_batch_id"] != first["review_batch_id"]
    assert set(second["reviewed_sources"]) == expected_sources
    rounds = case.repo.list_finding_review_rounds(case.chapter_id)
    assert len(rounds) == 1
    assert set(rounds[0]["checked_sources"]) == expected_sources
    history = case.repo.list_finding_review_rounds(case.chapter_id, include_history=True)
    assert len(history) == 2
    assert sum(row["superseded_at"] is not None for row in history) == 1
    assert case.repo.list_findings_by_chapter(case.chapter_id) == []


@pytest.mark.parametrize("resolved,superseded", [(1, True), (0, False)])
def test_findings_api_takes_lifecycle_from_database_even_with_stale_checkpoint_fields(case, resolved, superseded):
    executor, service = _start(case, _Reviewer([[_finding()]]))
    state = _snapshot(case, executor)
    record = state["findings"][0]
    case.db.execute("UPDATE findings SET resolved = ? WHERE finding_id = ?", (resolved, record["finding_id"]))
    if superseded:
        case.db.execute(
            "INSERT INTO finding_supersessions (finding_id, superseded_at, superseded_reason) VALUES (?, ?, ?)",
            (record["finding_id"], "2026-09-11T00:00:00+00:00", "已由新稿审校替代。"),
        )
    stale = {
        **record, "resolved": not bool(resolved),
        "superseded_at": None if superseded else "陈旧的失效时间",
        "superseded_reason": None if superseded else "陈旧的失效理由",
    }
    executor._compile(case.job_id).update_state(
        {"configurable": {"thread_id": case.thread_id}},
        {"findings": [{"__replace_findings__": True}, stale]}, as_node="aggregate_findings",
    )
    with TestClient(_jobs_app(case, executor, service)) as client:
        response = client.get(f"/api/jobs/{case.job_id}/findings")
        assert response.status_code == 200
        item = response.json()["items"][0]
    assert item["resolved"] == resolved
    assert item["superseded_at"] == ("2026-09-11T00:00:00+00:00" if superseded else None)
    assert item["superseded_reason"] == ("已由新稿审校替代。" if superseded else None)
    assert item["source_draft_hash"] == record["source_draft_hash"]


def test_database_failure_rolls_back_new_rows_supersession_and_complete_marker(case, monkeypatch):
    case.writer.record_review(**_args(case))
    before = case.repo.list_findings(case.job_id)
    execute = case.db.execute

    def fail_at_complete_marker(sql, parameters=()):
        if sql.startswith("INSERT INTO finding_review_rounds"):
            raise RuntimeError("模拟完整轮次记录失败")
        return execute(sql, parameters)

    monkeypatch.setattr(case.db, "execute", fail_at_complete_marker)
    state = ChapterWorkflowState(
        job_id=case.job_id, project_id=case.project_id, chapter_id=case.chapter_id,
        thread_id=case.thread_id, review_batch_id="重审失败", prose_draft="新稿。",
        completed_nodes=_REVIEW_NODES, findings=[_finding(severity="minor")],
    )
    with pytest.raises(RuntimeError, match="记录失败"):
        make_aggregate_findings(case.writer)(state)
    assert case.repo.list_findings(case.job_id) == before
    assert case.db.query_scalar("SELECT COUNT(*) FROM finding_review_rounds") == 1
    assert "aggregate_findings" not in state.completed_nodes
    assert state.findings_history == []


def test_partial_review_failure_preserves_previous_complete_round(case):
    executor, _ = _start(
        case, _Reviewer([[_finding(severity="blocker")]], fail_on=2),
        revisor=_ReplacingRevisor(),
    )
    assert case.repo.get(case.job_id)["status"] == "failed"
    assert case.db.query_scalar("SELECT COUNT(*) FROM finding_review_rounds") == 1
    assert case.repo.count_blockers(case.job_id) == 1
    assert len(_snapshot(case, executor)["findings_history"]) == 1
    assert case.repo.list_findings(case.job_id)[0]["superseded_at"] is None


def test_partial_aggregate_cannot_mark_empty_result_complete(case):
    case.writer.record_review(**_args(case))
    state = ChapterWorkflowState(
        job_id=case.job_id, project_id=case.project_id, chapter_id=case.chapter_id,
        thread_id=case.thread_id, review_batch_id="不完整", prose_draft="新稿。",
        completed_nodes=_REVIEW_NODES[:-1], findings=[],
    )
    with pytest.raises(WorkflowDomainError, match="未完整"):
        make_aggregate_findings(case.writer)(state)
    assert len(case.repo.list_findings_by_chapter(case.chapter_id)) == 1
    assert case.db.query_scalar("SELECT COUNT(*) FROM finding_review_rounds") == 1


@pytest.mark.parametrize("mismatch", ["project", "chapter", "job_chapter", "empty_chapter"])
def test_persistence_rejects_wrong_project_or_chapter_without_touching_history(case, mismatch):
    case.writer.record_review(**_args(case))
    other_project = make_project(case.db)
    other_chapter = make_chapter(case.db, case.project_id, case.volume_id, number=2)
    args = _args(case, review_batch_id="错误归属")
    if mismatch == "project":
        args["project_id"] = other_project
    elif mismatch == "job_chapter":
        wrong_job, _ = make_job(case.db, other_project, chapter_id=case.chapter_id)
        args.update(job_id=wrong_job, project_id=other_project)
    else:
        args["chapter_id"] = other_chapter
        if mismatch == "empty_chapter":
            args["findings"] = []
    before = case.repo.list_findings(case.job_id)
    with pytest.raises(ValueError, match="不匹配|不属于"):
        case.writer.record_review(**args)
    assert case.repo.list_findings(case.job_id) == before
    assert case.db.query_scalar("SELECT COUNT(*) FROM finding_review_rounds") == 1


@pytest.mark.parametrize("checker,owner,label", [
    ("fact_validator", "continuity_checker", "事实规则检查"),
    ("pacing_threshold_checker", "pacing_controller", "节奏规则检查"),
    ("foreshadow_threshold_checker", "foreshadow_tracker", "伏笔规则检查"),
])
def test_deterministic_sources_keep_provenance_evidence_kind_and_actual_round(case, checker, owner, label):
    records = case.writer.record_review(**_args(
        case, revision_round=4,
        findings=[_finding(source_agent=checker, finding_kind="flat", threshold=2400)],
    ))
    row = case.repo.list_findings_by_chapter(case.chapter_id)[0]
    assert row["source_agent"] == owner
    assert row["description"].startswith(label)
    assert row["evidence"] == "第一份"
    assert row["finding_kind"] == "flat" and row["revision_round"] == 4
    assert records[0]["source_checker"] == checker
    assert records[0]["threshold"] == 2400


def test_unknown_source_fails_without_partial_rows_or_invalidating_previous_round(case):
    case.writer.record_review(**_args(case))
    before = case.repo.list_findings(case.job_id)
    with pytest.raises(ValueError, match="未注册"):
        case.writer.record_review(**_args(
            case, review_batch_id="未知来源",
            findings=[_finding(), _finding(source_agent="unknown_reviewer")],
        ))
    assert case.repo.list_findings(case.job_id) == before
    assert case.db.query_scalar("SELECT COUNT(*) FROM finding_review_rounds") == 1
