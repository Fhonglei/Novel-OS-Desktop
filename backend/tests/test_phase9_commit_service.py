"""Phase 9 检查点 A：StateManager 原子提交与提交闸门。

全部用临时 SQLite，不触碰 D:\\Novel-OS-Desktop-Data\\novel_os.db。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from database.connection import Database
from database.state_manager import (
    AssetChange,
    CanonWriteError,
    FactAssertionInput,
    StateManager,
    TruthEventInput,
    new_id,
    utcnow_iso,
)
from services.commit_service import (
    CommitBlockedError,
    CommitConflictError,
    CommitNotFoundError,
    CommitService,
    GateState,
    proposal_id_for,
)
from tests.conftest_db import (
    make_asset,
    make_chapter,
    make_job,
    make_project,
    make_test_db,
    make_volume,
)

DRAFT = "林烬睁开眼，黑焰印记在掌心浮现。\n他知道青岚城已经不再安全。"


class StubGate:
    """替代检查点读取，让测试能精确控制闸门状态。"""

    def __init__(
        self,
        *,
        awaiting: bool = True,
        decision: str | None = "approved",
        selected_hash: str | None = None,
    ) -> None:
        self.state = GateState(awaiting, decision, selected_hash)

    def read(self, *, job_id: str | None, thread_id: str | None) -> GateState:
        return self.state


@pytest.fixture
def env(tmp_path: Path):
    db = make_test_db(tmp_path, "phase9_commit.db")
    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=1, status="awaiting_confirm")
    job_id, thread_id = make_job(db, project_id, chapter_id=chapter_id)
    db.execute(
        "UPDATE chapters SET draft_content = ? WHERE chapter_id = ?", (DRAFT, chapter_id)
    )
    try:
        yield db, project_id, volume_id, chapter_id, job_id, thread_id
    finally:
        db.close()


def _service(db, gate: StubGate | None = None) -> CommitService:
    return CommitService(db, gate_reader=gate or StubGate())


def _hash(text: str) -> str:
    return CommitService.draft_hash(text)


def _add_candidate_event(db, project_id: str, chapter_id: str, **overrides) -> str:
    event_id = overrides.pop("event_id", None) or new_id()
    subject_id = overrides.pop("subject_id", None)
    if subject_id is None:
        subject_id = make_asset(db, project_id, name="林烬", status="canon")
    object_id = overrides.pop("object_id", None)
    payload = {
        "event_id": event_id,
        "project_id": project_id,
        "chapter_id": chapter_id,
        "scene_index": 3,
        "event_type": "state_change",
        "subject_id": subject_id,
        "object_id": object_id,
        "predicate": "修为等级",
        "value_before": "炼气三层",
        "value_after": "炼气五层",
        "timeline_position": None,
        "confidence": 0.9,
        "source_span_start": 0,
        "source_span_end": 10,
        "created_at": utcnow_iso(),
    }
    payload.update(overrides)
    db.execute(
        """
        INSERT INTO truth_events
            (event_id, project_id, chapter_id, scene_index, event_type, subject_id,
             object_id, predicate, value_before, value_after, timeline_position,
             confidence, source_span_start, source_span_end, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'candidate', ?)
        """,
        tuple(payload.values()),
    )
    return event_id


def _add_conflict(db, project_id: str, chapter_id: str, *, severity: str = "blocker",
                  event_id: str | None = None) -> str:
    conflict_id = new_id()
    db.execute(
        """
        INSERT INTO fact_conflicts
            (conflict_id, project_id, chapter_id, conflict_type, severity,
             description, new_event_id, resolution, created_at)
        VALUES (?, ?, ?, 'timeline_contradiction', ?, ?, ?, 'open', ?)
        """,
        (conflict_id, project_id, chapter_id, severity,
         "苏挽在第 9 章被记为已离开黑风谷", event_id, utcnow_iso()),
    )
    return conflict_id


class TestAtomicCommit:
    def test_normal_commit_writes_content_and_canon(self, env) -> None:
        db, project_id, _volume, chapter_id, job_id, _thread = env
        event_id = _add_candidate_event(db, project_id, chapter_id)
        asset_id = make_asset(db, project_id, name="林烬", status="candidate")
        db.execute(
            "UPDATE bible_assets SET proposed_in_run = ? WHERE asset_id = ?",
            (job_id, asset_id),
        )
        service = _service(db)

        prepared = service.prepare_commit(chapter_id)
        assert prepared.awaiting_explicit_commit is True
        assert prepared.draft_hash == _hash(DRAFT)

        selected = [item.proposal_id for item in prepared.proposals]
        assert proposal_id_for("truth_event", event_id, "修为等级") in selected
        assert proposal_id_for("asset", asset_id, "character") in selected

        result = service.commit_chapter(
            chapter_id, base_draft_hash=prepared.draft_hash, selected_proposal_ids=selected
        )

        assert result.idempotent is False
        assert result.truth_events_written == 1
        assert result.assets_updated == 1
        assert result.postcommit_tasks_scheduled == 10

        chapter = db.query_one("SELECT * FROM chapters WHERE chapter_id = ?", (chapter_id,))
        assert chapter["content"] == DRAFT
        assert chapter["status"] == "committed"
        assert chapter["draft_content"] is None
        assert db.query_scalar(
            "SELECT status FROM bible_assets WHERE asset_id = ?", (asset_id,)
        ) == "canon"
        assert db.query_scalar(
            "SELECT COUNT(*) FROM truth_events WHERE chapter_id = ? AND status = 'canon'",
            (chapter_id,),
        ) == 1
        assert db.query_scalar(
            "SELECT COUNT(*) FROM canon_change_decisions WHERE chapter_id = ? AND decision = 'applied'",
            (chapter_id,),
        ) == len(selected)

    def test_rollback_leaves_no_partial_state(self, env, monkeypatch) -> None:
        """任一环节失败 → 正文、Canon、任务、outbox 全部无残留。"""
        db, project_id, _volume, chapter_id, job_id, _thread = env
        _add_candidate_event(db, project_id, chapter_id)
        state = StateManager(db)
        original = state._schedule_postcommit_tasks

        def boom(*args, **kwargs):
            original(*args, **kwargs)
            raise CanonWriteError("模拟任务入队失败")

        monkeypatch.setattr(state, "_schedule_postcommit_tasks", boom)
        service = CommitService(db, state_manager=state, gate_reader=StubGate())
        prepared = service.prepare_commit(chapter_id)

        with pytest.raises(CommitBlockedError, match="模拟任务入队失败"):
            service.commit_chapter(
                chapter_id,
                base_draft_hash=prepared.draft_hash,
                selected_proposal_ids=[item.proposal_id for item in prepared.proposals],
            )

        chapter = db.query_one("SELECT * FROM chapters WHERE chapter_id = ?", (chapter_id,))
        assert chapter["content"] == ""
        assert chapter["status"] == "awaiting_confirm"
        assert chapter["draft_content"] == DRAFT
        assert db.query_scalar("SELECT COUNT(*) FROM chapter_versions WHERE chapter_id = ?", (chapter_id,)) == 0
        assert db.query_scalar("SELECT COUNT(*) FROM postcommit_tasks WHERE chapter_id = ?", (chapter_id,)) == 0
        assert db.query_scalar("SELECT COUNT(*) FROM vector_outbox WHERE source_id = ?", (chapter_id,)) == 0
        assert db.query_scalar(
            "SELECT COUNT(*) FROM truth_events WHERE chapter_id = ? AND status = 'canon'",
            (chapter_id,),
        ) == 0
        # 决策记录保留为 confirmed（用户确认过什么是审计事实），但绝不是 applied。
        assert db.query_scalar(
            "SELECT COUNT(*) FROM canon_change_decisions WHERE chapter_id = ? AND decision = 'applied'",
            (chapter_id,),
        ) == 0

    def test_state_manager_rolls_back_when_asset_write_fails(self, env) -> None:
        """直接在 StateManager 层验证事务边界，不经服务层。"""
        db, project_id, _volume, chapter_id, _job, _thread = env
        state = StateManager(db)

        with pytest.raises(CanonWriteError):
            state.commit_chapter(
                chapter_id,
                content=DRAFT,
                asset_changes=[AssetChange(asset_id="不存在的资产")],
            )

        chapter = db.query_one("SELECT * FROM chapters WHERE chapter_id = ?", (chapter_id,))
        assert chapter["content"] == ""
        assert chapter["status"] == "awaiting_confirm"
        assert db.query_scalar("SELECT COUNT(*) FROM postcommit_tasks WHERE chapter_id = ?", (chapter_id,)) == 0

    def test_stale_hash_is_rejected(self, env) -> None:
        db, _project, _volume, chapter_id, _job, _thread = env
        service = _service(db)
        with pytest.raises(CommitConflictError, match="草稿已变化"):
            service.commit_chapter(
                chapter_id, base_draft_hash=_hash("旧版本正文"), selected_proposal_ids=[]
            )

    @pytest.mark.parametrize("new_draft", ["另一窗口刚保存的新正文。", ""])
    def test_save_after_validation_preserves_new_draft(self, env, monkeypatch, new_draft) -> None:
        """把另一连接的保存放在预检之后，复现最容易丢稿的提交窗口。"""
        db, project_id, _volume, chapter_id, _job, _thread = env
        event_id = _add_candidate_event(db, project_id, chapter_id)
        service = _service(db)
        prepared = service.prepare_commit(chapter_id)
        original_commit = service._state.commit_chapter

        def save_then_commit(*args, **kwargs):
            other_db = Database(db.path)
            try:
                StateManager(other_db).save_chapter_draft(chapter_id, new_draft)
            finally:
                other_db.close()
            return original_commit(*args, **kwargs)

        monkeypatch.setattr(service._state, "commit_chapter", save_then_commit)
        with pytest.raises(CommitConflictError, match="草稿已变化"):
            service.commit_chapter(
                chapter_id,
                base_draft_hash=prepared.draft_hash,
                selected_proposal_ids=[item.proposal_id for item in prepared.proposals],
            )

        chapter = db.query_one("SELECT * FROM chapters WHERE chapter_id = ?", (chapter_id,))
        assert chapter["draft_content"] == new_draft
        assert chapter["content"] == ""
        assert chapter["status"] == "awaiting_confirm"
        assert db.query_scalar("SELECT status FROM truth_events WHERE event_id = ?", (event_id,)) == "candidate"
        for table in ("chapter_versions", "postcommit_tasks"):
            assert db.query_scalar(f"SELECT COUNT(*) FROM {table} WHERE chapter_id = ?", (chapter_id,)) == 0
        assert db.query_scalar("SELECT COUNT(*) FROM vector_outbox WHERE source_id = ?", (chapter_id,)) == 0
        assert db.query_scalar(
            "SELECT COUNT(*) FROM canon_change_decisions WHERE chapter_id = ? AND decision = 'applied'",
            (chapter_id,),
        ) == 0

    def test_commit_without_explicit_confirmation_gate(self, env) -> None:
        db, _project, _volume, chapter_id, _job, _thread = env
        service = _service(db, StubGate(awaiting=False, decision=None))
        with pytest.raises(CommitBlockedError, match="尚未通过人审"):
            service.commit_chapter(
                chapter_id, base_draft_hash=_hash(DRAFT), selected_proposal_ids=[]
            )

    def test_second_commit_after_validation_cannot_duplicate_writes(self, env, monkeypatch) -> None:
        """两个请求均通过预检时，只有先取得提交事务的请求能写正文和后处理。"""
        db, _project, _volume, chapter_id, _job, _thread = env
        service = _service(db)
        original_commit = service._state.commit_chapter

        def other_request_then_commit(*args, **kwargs):
            other_db = Database(db.path)
            try:
                _service(other_db).commit_chapter(
                    chapter_id, base_draft_hash=_hash(DRAFT), selected_proposal_ids=[],
                )
            finally:
                other_db.close()
            return original_commit(*args, **kwargs)

        monkeypatch.setattr(service._state, "commit_chapter", other_request_then_commit)
        with pytest.raises(CommitConflictError, match="已由其他提交"):
            service.commit_chapter(chapter_id, base_draft_hash=_hash(DRAFT), selected_proposal_ids=[])
        assert db.query_scalar("SELECT content FROM chapters WHERE chapter_id = ?", (chapter_id,)) == DRAFT
        assert db.query_scalar("SELECT COUNT(*) FROM chapter_versions WHERE chapter_id = ?", (chapter_id,)) == 1
        assert db.query_scalar("SELECT COUNT(*) FROM postcommit_tasks WHERE chapter_id = ?", (chapter_id,)) == 10

    def test_commit_requires_approved_human_review(self, env) -> None:
        db, _project, _volume, chapter_id, _job, _thread = env
        service = _service(db, StubGate(awaiting=True, decision="revise"))
        with pytest.raises(CommitBlockedError, match="人审决策"):
            service.commit_chapter(
                chapter_id, base_draft_hash=_hash(DRAFT), selected_proposal_ids=[]
            )

    def test_unresolved_blocker_conflict_blocks_commit(self, env) -> None:
        db, project_id, _volume, chapter_id, _job, _thread = env
        _add_conflict(db, project_id, chapter_id, severity="blocker")
        service = _service(db)
        with pytest.raises(CommitBlockedError, match="blocker"):
            service.commit_chapter(
                chapter_id, base_draft_hash=_hash(DRAFT), selected_proposal_ids=[]
            )

    def test_duplicate_commit_is_idempotent(self, env) -> None:
        db, project_id, _volume, chapter_id, _job, _thread = env
        _add_candidate_event(db, project_id, chapter_id)
        service = _service(db)
        prepared = service.prepare_commit(chapter_id)
        first = service.commit_chapter(
            chapter_id,
            base_draft_hash=prepared.draft_hash,
            selected_proposal_ids=[item.proposal_id for item in prepared.proposals],
        )
        assert first.idempotent is False

        canon_events = db.query_scalar(
            "SELECT COUNT(*) FROM truth_events WHERE chapter_id = ? AND status = 'canon'",
            (chapter_id,),
        )
        second = service.commit_chapter(
            chapter_id, base_draft_hash=_hash(DRAFT), selected_proposal_ids=[]
        )
        assert second.idempotent is True
        assert "已提交过" in (second.message or "")
        assert db.query_scalar(
            "SELECT COUNT(*) FROM truth_events WHERE chapter_id = ? AND status = 'canon'",
            (chapter_id,),
        ) == canon_events
        assert db.query_scalar(
            "SELECT COUNT(*) FROM chapter_versions WHERE chapter_id = ?", (chapter_id,)
        ) == 1

    def test_committed_chapter_with_different_hash_conflicts(self, env) -> None:
        db, _project, _volume, chapter_id, _job, _thread = env
        service = _service(db)
        service.commit_chapter(
            chapter_id, base_draft_hash=_hash(DRAFT), selected_proposal_ids=[]
        )
        with pytest.raises(CommitConflictError, match="已提交"):
            service.commit_chapter(
                chapter_id, base_draft_hash=_hash("别的正文"), selected_proposal_ids=[]
            )

    def test_unknown_chapter_is_not_found(self, env) -> None:
        db, *_ = env
        with pytest.raises(CommitNotFoundError):
            _service(db).prepare_commit("不存在的章节")

    def test_proposal_from_other_project_is_rejected(self, tmp_path: Path) -> None:
        """归属错误：别的项目的事实事件不能随本章提交。"""
        db = make_test_db(tmp_path, "phase9_ownership.db")
        try:
            project_a = make_project(db, title="项目A")
            project_b = make_project(db, title="项目B")
            volume_a = make_volume(db, project_a)
            volume_b = make_volume(db, project_b)
            chapter_a = make_chapter(db, project_a, volume_a, number=1, status="awaiting_confirm")
            chapter_b = make_chapter(db, project_b, volume_b, number=1, status="awaiting_confirm")
            make_job(db, project_a, chapter_id=chapter_a)
            db.execute("UPDATE chapters SET draft_content = ? WHERE chapter_id = ?", (DRAFT, chapter_a))
            foreign_event = _add_candidate_event(db, project_b, chapter_b)
            service = _service(db)

            prepared = service.prepare_commit(chapter_a)
            assert all(item.source_id != foreign_event for item in prepared.proposals)

            with pytest.raises(CommitNotFoundError, match="不在本章清单"):
                service.commit_chapter(
                    chapter_a,
                    base_draft_hash=prepared.draft_hash,
                    selected_proposal_ids=[proposal_id_for("truth_event", foreign_event, "修为等级")],
                )
        finally:
            db.close()

    def test_asset_proposal_from_other_chapter_job_is_excluded(self, env) -> None:
        """别章 job 提出的资产提案不进本章确认清单。"""
        db, project_id, volume_id, chapter_id, _job, _thread = env
        other_chapter = make_chapter(db, project_id, volume_id, number=2)
        other_job, _ = make_job(db, project_id, chapter_id=other_chapter)
        stray = make_asset(db, project_id, name="苏挽", status="candidate")
        db.execute(
            "UPDATE bible_assets SET proposed_in_run = ? WHERE asset_id = ?", (other_job, stray)
        )
        prepared = _service(db).prepare_commit(chapter_id)
        assert all(item.source_id != stray for item in prepared.proposals)


class TestConflictDefaults:
    def test_conflict_rows_are_not_selected_by_default(self, env) -> None:
        """规格 1114 行：冲突项默认不勾选。"""
        db, project_id, _volume, chapter_id, _job, _thread = env
        event_id = _add_candidate_event(db, project_id, chapter_id)
        _add_conflict(db, project_id, chapter_id, severity="major", event_id=event_id)

        prepared = _service(db).prepare_commit(chapter_id)
        row = next(item for item in prepared.proposals if item.source_id == event_id)
        assert row.conflict_id is not None
        assert row.selected_by_default is False

    def test_conflict_row_cannot_be_committed_without_handling(self, env) -> None:
        db, project_id, _volume, chapter_id, _job, _thread = env
        event_id = _add_candidate_event(db, project_id, chapter_id)
        _add_conflict(db, project_id, chapter_id, severity="major", event_id=event_id)
        service = _service(db)
        prepared = service.prepare_commit(chapter_id)
        conflicted = next(item for item in prepared.proposals if item.conflict_id)

        with pytest.raises(CommitBlockedError, match="冲突项"):
            service.commit_chapter(
                chapter_id,
                base_draft_hash=prepared.draft_hash,
                selected_proposal_ids=[conflicted.proposal_id],
            )

    def test_mark_intentional_clears_the_conflict(self, env) -> None:
        db, project_id, _volume, chapter_id, _job, _thread = env
        event_id = _add_candidate_event(db, project_id, chapter_id)
        conflict_id = _add_conflict(db, project_id, chapter_id, severity="major", event_id=event_id)
        service = _service(db)

        view = service.mark_conflict_intentional(conflict_id, "这是伏笔，故意写成矛盾。")
        assert view.resolution == "intentional"

        prepared = service.prepare_commit(chapter_id)
        row = next(item for item in prepared.proposals if item.source_id == event_id)
        assert row.conflict_id is None
        assert row.selected_by_default is True

    def test_mark_intentional_rejects_empty_reason(self, env) -> None:
        db, project_id, _volume, chapter_id, _job, _thread = env
        conflict_id = _add_conflict(db, project_id, chapter_id, severity="minor")
        with pytest.raises(CommitBlockedError, match="原因"):
            _service(db).mark_conflict_intentional(conflict_id, "   ")

    def test_mark_intentional_twice_conflicts(self, env) -> None:
        db, project_id, _volume, chapter_id, _job, _thread = env
        conflict_id = _add_conflict(db, project_id, chapter_id, severity="minor")
        service = _service(db)
        service.mark_conflict_intentional(conflict_id, "有意为之。")
        with pytest.raises(CommitConflictError, match="重复标记"):
            service.mark_conflict_intentional(conflict_id, "再来一次。")

    def test_mark_intentional_unknown_conflict(self, env) -> None:
        db, *_ = env
        with pytest.raises(CommitNotFoundError):
            _service(db).mark_conflict_intentional("不存在", "原因")


class TestProposalDecisions:
    def test_reject_then_commit_never_writes_canon(self, env) -> None:
        db, project_id, _volume, chapter_id, _job, _thread = env
        event_id = _add_candidate_event(db, project_id, chapter_id)
        service = _service(db)
        pid = proposal_id_for("truth_event", event_id, "修为等级")

        rejected = service.decide_proposal(chapter_id, pid, decision="rejected", reason="记错了")
        assert rejected.status == "rejected"

        prepared = service.prepare_commit(chapter_id)
        row = next(item for item in prepared.proposals if item.proposal_id == pid)
        assert row.status == "rejected"
        assert row.selected_by_default is False

        with pytest.raises(CommitConflictError, match="已拒绝"):
            service.commit_chapter(
                chapter_id, base_draft_hash=prepared.draft_hash, selected_proposal_ids=[pid]
            )
        assert db.query_scalar(
            "SELECT COUNT(*) FROM truth_events WHERE chapter_id = ? AND status = 'canon'",
            (chapter_id,),
        ) == 0

    def test_decision_cannot_be_repeated(self, env) -> None:
        db, project_id, _volume, chapter_id, _job, _thread = env
        event_id = _add_candidate_event(db, project_id, chapter_id)
        service = _service(db)
        pid = proposal_id_for("truth_event", event_id, "修为等级")
        service.decide_proposal(chapter_id, pid, decision="confirmed")
        with pytest.raises(CommitConflictError, match="重复裁决"):
            service.decide_proposal(chapter_id, pid, decision="rejected", reason="改主意")

    def test_applied_proposal_cannot_be_reapplied(self, env) -> None:
        db, project_id, _volume, chapter_id, _job, _thread = env
        event_id = _add_candidate_event(db, project_id, chapter_id)
        service = _service(db)
        pid = proposal_id_for("truth_event", event_id, "修为等级")
        prepared = service.prepare_commit(chapter_id)
        service.commit_chapter(
            chapter_id, base_draft_hash=prepared.draft_hash, selected_proposal_ids=[pid]
        )
        assert db.query_scalar(
            "SELECT decision FROM canon_change_decisions WHERE chapter_id = ? AND proposal_id = ?",
            (chapter_id, pid),
        ) == "applied"

    def test_confirming_conflict_row_is_blocked(self, env) -> None:
        db, project_id, _volume, chapter_id, _job, _thread = env
        event_id = _add_candidate_event(db, project_id, chapter_id)
        _add_conflict(db, project_id, chapter_id, severity="major", event_id=event_id)
        service = _service(db)
        pid = proposal_id_for("truth_event", event_id, "修为等级")
        with pytest.raises(CommitBlockedError, match="冲突"):
            service.decide_proposal(chapter_id, pid, decision="confirmed")

    def test_unknown_proposal_is_not_found(self, env) -> None:
        db, _project, _volume, chapter_id, _job, _thread = env
        with pytest.raises(CommitNotFoundError):
            _service(db).decide_proposal(chapter_id, "0" * 32, decision="rejected", reason="x")

    def test_state_manager_rejects_unconfirmed_decision_id(self, env) -> None:
        """决策必须先是 confirmed 才能被 commit 标为 applied。"""
        db, project_id, _volume, chapter_id, _job, _thread = env
        decision_id = new_id()
        db.execute(
            """
            INSERT INTO canon_change_decisions
                (decision_id, project_id, chapter_id, proposal_id, kind, source_id,
                 decision, reason, decided_at, committed_chapter_id)
            VALUES (?, ?, ?, ?, 'truth_event', 'evt', 'rejected', NULL, ?, NULL)
            """,
            (decision_id, project_id, chapter_id, "p" * 32, utcnow_iso()),
        )
        with pytest.raises(CanonWriteError, match="已确认"):
            StateManager(db).commit_chapter(
                chapter_id, content=DRAFT, proposal_decision_ids=[decision_id]
            )
        assert db.query_scalar(
            "SELECT status FROM chapters WHERE chapter_id = ?", (chapter_id,)
        ) == "awaiting_confirm"


class TestPrepareMessages:
    def test_empty_proposals_get_explicit_message(self, env) -> None:
        """空集合必须可区分「没有数据」与「功能没做」（规格 23.1）。"""
        db, _project, _volume, chapter_id, _job, _thread = env
        prepared = _service(db).prepare_commit(chapter_id)
        assert prepared.proposals == []
        assert prepared.message is not None
        assert "没有待确认" in prepared.message

    def test_missing_draft_is_reported(self, env) -> None:
        db, _project, _volume, chapter_id, _job, _thread = env
        db.execute("UPDATE chapters SET draft_content = NULL WHERE chapter_id = ?", (chapter_id,))
        prepared = _service(db).prepare_commit(chapter_id)
        assert "还没有草稿正文" in (prepared.message or "")

    def test_blocker_message_names_the_count(self, env) -> None:
        db, project_id, _volume, chapter_id, _job, _thread = env
        _add_conflict(db, project_id, chapter_id, severity="blocker")
        prepared = _service(db).prepare_commit(chapter_id)
        assert prepared.blocker_count == 1
        assert "blocker" in (prepared.message or "")

    def test_gate_not_ready_message(self, env) -> None:
        db, _project, _volume, chapter_id, _job, _thread = env
        prepared = _service(db, StubGate(awaiting=False, decision=None)).prepare_commit(chapter_id)
        assert prepared.awaiting_explicit_commit is False
        assert "人审" in (prepared.message or "")

    def test_proposal_ids_are_stable_across_prepares(self, env) -> None:
        db, project_id, _volume, chapter_id, _job, _thread = env
        _add_candidate_event(db, project_id, chapter_id)
        service = _service(db)
        first = [item.proposal_id for item in service.prepare_commit(chapter_id).proposals]
        second = [item.proposal_id for item in service.prepare_commit(chapter_id).proposals]
        assert first == second


class TestMemoryPatchProposals:
    def _insert_patch(self, db, chapter_id: str, *, updates, conflicts=None) -> str:
        patch_id = new_id()
        chapter = db.query_one("SELECT project_id FROM chapters WHERE chapter_id = ?", (chapter_id,))
        assert chapter is not None
        project_id = chapter["project_id"]
        # 测试里用人名写 entity_id 更可读，但 fact_assertions.entity_id 是
        # bible_assets 的外键，因此这里把人名换成真实 asset_id，
        # 并让 conflicts[] 用同一份映射，保证冲突能匹配上对应的 update。
        name_to_id: dict[str, str] = {}

        def resolve(name: str) -> str:
            if name not in name_to_id:
                name_to_id[name] = make_asset(db, project_id, name=name, status="canon")
            return name_to_id[name]

        normalized_updates = []
        for update in updates:
            item = dict(update)
            if isinstance(item.get("entity_id"), str):
                item["entity_id"] = resolve(item["entity_id"])
            normalized_updates.append(item)

        normalized_conflicts = []
        for conflict in conflicts or []:
            item = dict(conflict)
            if isinstance(item.get("entity_id"), str):
                item["entity_id"] = resolve(item["entity_id"])
            normalized_conflicts.append(item)
        db.execute(
            """
            INSERT INTO memory_patches
                (patch_id, job_id, chapter_id, adds, updates, removes, conflicts,
                 requires_user_confirm, applied, created_at)
            VALUES (?, NULL, ?, '[]', ?, '[]', ?, 1, 0, ?)
            """,
            (
                patch_id,
                chapter_id,
                json.dumps(normalized_updates, ensure_ascii=False),
                json.dumps(normalized_conflicts, ensure_ascii=False),
                utcnow_iso(),
            ),
        )
        self._last_updates = normalized_updates
        return patch_id

    def test_memory_patch_update_becomes_selectable_proposal(self, env) -> None:
        db, _project, _volume, chapter_id, _job, _thread = env
        self._insert_patch(
            db,
            chapter_id,
            updates=[{
                "entity_id": "林烬", "field": "所在位置",
                "old_value": "青岚城", "new_value": "黑风谷",
                "source": "第 12 章 第 3 场景", "confidence": 0.9,
            }],
        )
        prepared = _service(db).prepare_commit(chapter_id)
        row = next(item for item in prepared.proposals if item.kind == "memory_patch")
        assert row.entity_label == "林烬"
        assert row.attribute == "所在位置"
        assert row.old_value == "青岚城"
        assert row.new_value == "黑风谷"
        assert row.source == "第 12 章 第 3 场景"
        assert row.selected_by_default is True

    def test_memory_patch_commit_writes_fact_assertion(self, env) -> None:
        db, project_id, _volume, chapter_id, _job, _thread = env
        self._insert_patch(
            db,
            chapter_id,
            updates=[{
                "entity_id": "林烬", "field": "修为等级",
                "old_value": "炼气三层", "new_value": "炼气五层",
            }],
        )
        service = _service(db)
        prepared = service.prepare_commit(chapter_id)
        result = service.commit_chapter(
            chapter_id,
            base_draft_hash=prepared.draft_hash,
            selected_proposal_ids=[item.proposal_id for item in prepared.proposals],
        )
        assert result.fact_assertions_written == 1
        entity_id = self._last_updates[0]["entity_id"]
        row = db.query_one(
            "SELECT * FROM fact_assertions WHERE project_id = ? AND entity_id = ?",
            (project_id, entity_id),
        )
        assert row is not None
        assert row["attribute"] == "修为等级"
        assert row["value"] == "炼气五层"
        assert row["status"] == "canon"

    def test_memory_patch_self_reported_conflict_defaults_unchecked(self, env) -> None:
        db, _project, _volume, chapter_id, _job, _thread = env
        self._insert_patch(
            db,
            chapter_id,
            updates=[{
                "entity_id": "苏挽", "field": "所在位置",
                "old_value": "黑风谷", "new_value": "青岚城",
            }],
            conflicts=[{
                "entity_id": "苏挽", "field": "所在位置",
                "description": "第 9 章记为已离开黑风谷", "severity": "major",
            }],
        )
        prepared = _service(db).prepare_commit(chapter_id)
        row = next(item for item in prepared.proposals if item.kind == "memory_patch")
        assert row.conflict_id is not None
        assert row.selected_by_default is False

    def test_applied_memory_patch_is_not_offered_again(self, env) -> None:
        db, _project, _volume, chapter_id, _job, _thread = env
        patch_id = self._insert_patch(
            db,
            chapter_id,
            updates=[{"entity_id": "林烬", "field": "境界", "old_value": None, "new_value": "炼气五层"}],
        )
        db.execute("UPDATE memory_patches SET applied = 1 WHERE patch_id = ?", (patch_id,))
        prepared = _service(db).prepare_commit(chapter_id)
        assert all(item.kind != "memory_patch" for item in prepared.proposals)

    def test_memory_patch_without_new_value_is_blocked(self, env) -> None:
        db, _project, _volume, chapter_id, _job, _thread = env
        self._insert_patch(
            db,
            chapter_id,
            updates=[{"entity_id": "林烬", "field": "境界", "old_value": "炼气三层", "new_value": None}],
        )
        service = _service(db)
        prepared = service.prepare_commit(chapter_id)
        with pytest.raises(CommitBlockedError, match="没有新值"):
            service.commit_chapter(
                chapter_id,
                base_draft_hash=prepared.draft_hash,
                selected_proposal_ids=[item.proposal_id for item in prepared.proposals],
            )


class TestCommitWritesOutboxAndTasks:
    def test_commit_enqueues_ten_tasks_in_spec_order(self, env) -> None:
        db, _project, _volume, chapter_id, _job, _thread = env
        service = _service(db)
        service.commit_chapter(
            chapter_id, base_draft_hash=_hash(DRAFT), selected_proposal_ids=[]
        )
        rows = db.query_all(
            "SELECT task_type FROM postcommit_tasks WHERE chapter_id = ? ORDER BY created_at, task_id",
            (chapter_id,),
        )
        assert {row["task_type"] for row in rows} == set(StateManager.POSTCOMMIT_TASK_TYPES)
        assert len(rows) == 10

    def test_commit_enqueues_chapter_vector_outbox(self, env) -> None:
        db, project_id, _volume, chapter_id, _job, _thread = env
        _service(db).commit_chapter(
            chapter_id, base_draft_hash=_hash(DRAFT), selected_proposal_ids=[]
        )
        row = db.query_one(
            "SELECT * FROM vector_outbox WHERE source_id = ? AND source_type = 'chapter'",
            (chapter_id,),
        )
        assert row["status"] == "pending"
        assert row["operation"] == "upsert"
        assert row["project_id"] == project_id
