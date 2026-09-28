"""正文确认状态来自真实提交与稿件匹配，不能借用旧检查点或旧章节状态。"""

from __future__ import annotations

import json

import pytest

from database.job_store import JobStore
from database.repositories import ContextPacketRepository, JobRepository
from database.state_manager import StateManager, new_id, utcnow_iso
from schemas.jobs import JobWorkflowSnapshot
from services.commit_service import CheckpointGateReader, CommitService
from services.job_execution import CancellationRegistry
from services.jobs_service import JobsService
from tests.conftest_db import (
    make_asset, make_chapter, make_job, make_project, make_test_db, make_volume,
)
from workflows.checkpointer import NovelOSCheckpointer


_DRAFT = "渡船停在雾中，陆遥终于认出了持灯的人。"
_REVISED = "渡船停在雨中，持灯的人先一步叫出了陆遥的名字。"


def _seed_job(db, project_id, chapter_id, *, prose=_DRAFT, selected_hash=None):
    job_id, thread_id = make_job(
        db, project_id, chapter_id=chapter_id, status="completed",
    )
    NovelOSCheckpointer(db, job_id=job_id).put(
        {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
        {
            "v": 1, "id": "00000000-0000-6000-8000-000000000001",
            "ts": utcnow_iso(),
            "channel_values": {
                "intent_request": {"operation": "chapter_generate"},
                "prose_draft": prose,
                "selected_draft_hash": selected_hash or CommitService.draft_hash(prose or ""),
                "selected_candidate_id": "candidate-1",
                "human_review_decision": "approved",
                "awaiting_explicit_commit": True,
                "completed_nodes": ["human_review_gate", "prepare_canon_proposals"],
            },
            "channel_versions": {}, "versions_seen": {},
        },
        {"source": "loop", "step": 1},
        {},
    )
    return job_id, thread_id


@pytest.fixture
def snapshot_env(tmp_path):
    db = make_test_db(tmp_path, "workflow-commit-snapshot.db")
    project_id = make_project(db)
    chapter_id = make_chapter(
        db, project_id, make_volume(db, project_id), status="awaiting_confirm",
    )
    StateManager(db).save_chapter_draft(chapter_id, _DRAFT)
    job_id, thread_id = _seed_job(db, project_id, chapter_id)
    jobs = JobsService(
        job_store=JobStore(db), job_repo=JobRepository(db),
        context_repo=ContextPacketRepository(db), cancellation=CancellationRegistry(),
    )
    try:
        yield db, jobs, CommitService(db), project_id, chapter_id, job_id, thread_id
    finally:
        db.close()


def _commit(service, chapter_id, text=_DRAFT):
    return service.commit_chapter(
        chapter_id, base_draft_hash=CommitService.draft_hash(text),
        selected_proposal_ids=[],
    )


def test_real_commit_updates_snapshot_without_clearing_postcommit_gate(snapshot_env):
    db, jobs, service, _, chapter_id, job_id, thread_id = snapshot_env
    before = jobs.workflow_snapshot(job_id)
    assert before["prose_committed"] is False
    assert before["awaiting_explicit_commit"] is True
    checkpoint_before = db.query_scalar(
        "SELECT checkpoint_blob FROM workflow_checkpoints WHERE thread_id = ?", (thread_id,),
    )

    result = _commit(service, chapter_id)
    assert result.idempotent is False
    assert result.postcommit_tasks_scheduled > 0
    after = JobWorkflowSnapshot.model_validate(jobs.workflow_snapshot(job_id))
    assert after.prose_committed is True
    assert after.awaiting_explicit_commit is False
    assert after.prose_draft == _DRAFT
    assert after.draft_hash == CommitService.draft_hash(_DRAFT)
    assert db.query_scalar(
        "SELECT content FROM chapters WHERE chapter_id = ?", (chapter_id,),
    ) == _DRAFT

    # 只派生展示状态；原闸门仍服务于正文提交后的记忆和设定确认。
    gate = CheckpointGateReader(db).read(job_id=job_id, thread_id=thread_id)
    assert gate.awaiting_explicit_commit is True
    assert gate.human_review_decision == "approved"
    assert db.query_scalar(
        "SELECT checkpoint_blob FROM workflow_checkpoints WHERE thread_id = ?", (thread_id,),
    ) == checkpoint_before
    prepared = service.prepare_commit(chapter_id)
    assert prepared.chapter_status == "committed"
    assert prepared.awaiting_explicit_commit is True


def test_matching_saved_text_without_explicit_commit_is_not_confirmed(snapshot_env):
    db, jobs, _, _, chapter_id, job_id, _ = snapshot_env
    # 历史正文与任务稿件恰好一致，也不能把待确认章节当作已提交。
    db.execute("UPDATE chapters SET content = ? WHERE chapter_id = ?", (_DRAFT, chapter_id))
    snapshot = jobs.workflow_snapshot(job_id)
    assert snapshot["prose_committed"] is False
    assert snapshot["awaiting_explicit_commit"] is True


@pytest.mark.parametrize("draft, confirmed", [(_DRAFT, True), (_REVISED, False), ("", False)])
def test_saved_edits_cannot_inherit_the_old_committed_status(snapshot_env, draft, confirmed):
    db, jobs, service, _, chapter_id, job_id, _ = snapshot_env
    _commit(service, chapter_id)
    StateManager(db).save_chapter_draft(chapter_id, draft)
    assert db.query_scalar(
        "SELECT status FROM chapters WHERE chapter_id = ?", (chapter_id,),
    ) == "committed"
    snapshot = jobs.workflow_snapshot(job_id)
    assert snapshot["prose_committed"] is confirmed
    assert snapshot["awaiting_explicit_commit"] is not confirmed


def test_new_task_draft_does_not_inherit_a_previous_drafts_confirmation(snapshot_env):
    db, jobs, service, project_id, chapter_id, old_job_id, _ = snapshot_env
    _commit(service, chapter_id)
    new_job_id, _ = _seed_job(
        db, project_id, chapter_id, prose=_REVISED,
        selected_hash=CommitService.draft_hash(_DRAFT),
    )
    snapshot = jobs.workflow_snapshot(new_job_id)
    assert snapshot["draft_hash"] == CommitService.draft_hash(_REVISED)
    assert snapshot["prose_committed"] is False
    assert snapshot["awaiting_explicit_commit"] is True
    assert jobs.workflow_snapshot(old_job_id)["prose_committed"] is True


def test_revision_is_matched_by_final_prose_not_the_original_candidate_hash(snapshot_env):
    db, jobs, service, project_id, chapter_id, _, _ = snapshot_env
    StateManager(db).save_chapter_draft(chapter_id, _REVISED)
    revision_job_id, _ = _seed_job(
        db, project_id, chapter_id, prose=_REVISED,
        selected_hash=CommitService.draft_hash(_DRAFT),
    )
    _commit(service, chapter_id, _REVISED)
    snapshot = jobs.workflow_snapshot(revision_job_id)
    assert snapshot["prose_committed"] is True
    assert snapshot["awaiting_explicit_commit"] is False


@pytest.mark.parametrize("prose", [None, ""])
def test_missing_task_prose_never_borrows_a_chapters_confirmation(snapshot_env, prose):
    db, jobs, service, project_id, chapter_id, _, _ = snapshot_env
    _commit(service, chapter_id)
    job_id, _ = _seed_job(db, project_id, chapter_id, prose=prose)
    snapshot = jobs.workflow_snapshot(job_id)
    assert snapshot["draft_hash"] is None
    assert snapshot["prose_committed"] is False


@pytest.mark.parametrize("association", ["missing", "foreign_project"])
def test_confirmation_requires_the_jobs_own_chapter(snapshot_env, association):
    db, jobs, service, project_id, chapter_id, _, _ = snapshot_env
    _commit(service, chapter_id)
    if association == "foreign_project":
        project_id = make_project(db, title="另一部作品")
    else:
        chapter_id = None
    job_id, _ = _seed_job(db, project_id, chapter_id)
    assert jobs.workflow_snapshot(job_id)["prose_committed"] is False


def test_memory_updates_remain_available_for_confirmation_after_prose_commit(snapshot_env):
    db, jobs, service, project_id, chapter_id, job_id, _ = snapshot_env
    _commit(service, chapter_id)
    entity_id = make_asset(db, project_id, name="陆遥", status="canon")
    patch_id = new_id()
    db.execute(
        """INSERT INTO memory_patches
           (patch_id, job_id, chapter_id, adds, updates, removes, conflicts,
            requires_user_confirm, applied, created_at)
           VALUES (?, ?, ?, '[]', ?, '[]', '[]', 1, 0, ?)""",
        (
            patch_id, job_id, chapter_id,
            json.dumps([{
                "entity_id": entity_id, "field": "下落", "old_value": None,
                "new_value": "渡口", "source": "提交后记忆提案",
            }], ensure_ascii=False),
            utcnow_iso(),
        ),
    )
    assert jobs.workflow_snapshot(job_id)["prose_committed"] is True
    prepared = service.prepare_commit(chapter_id)
    proposal = next(item for item in prepared.proposals if item.kind == "memory_patch")
    assert proposal.status == "candidate"
    assert prepared.awaiting_explicit_commit is True
    decision = service.decide_proposal(
        chapter_id, proposal.proposal_id, decision="confirmed", reason="作者逐项核对通过",
    )
    assert decision.status == "confirmed"
    assert db.query_scalar(
        "SELECT applied FROM memory_patches WHERE patch_id = ?", (patch_id,),
    ) == 0
    assert jobs.workflow_snapshot(job_id)["prose_committed"] is True
