"""Phase 9 检查点 D、E：提交后 10 项闭环、retry 与 vector_outbox。

不启动常驻 worker、不联网、不用真实 Provider；索引用内存 fake adapter。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from database.postcommit_store import (
    PostcommitStore,
    PostcommitTaskNotFoundError,
    PostcommitTaskStateError,
)
from database.state_manager import StateManager, new_id, utcnow_iso
from services.commit_service import CommitService
from services.postcommit_service import (
    InMemoryVectorIndex,
    PostcommitService,
)
from tests.conftest_db import (
    make_asset,
    make_chapter,
    make_job,
    make_project,
    make_test_db,
    make_volume,
)
from tests.test_phase9_commit_service import StubGate

DRAFT = "第一段正文。\n\n第二段正文，交代黑风谷的来历。\n\n第三段推进冲突。"


def _outline_updater(chapter):
    return {"proposal": "local fake near-term outline patch", "chapter_id": chapter["chapter_id"]}


def _fake_summarizer(chapter):
    """摘要器替身。第 1 项走模型，未注入时按规格失败（见 test_chapter_summary.py）。"""
    return {
        "summary": f"第 {chapter['chapter_number']} 章摘要：冲突推进到黑风谷。",
        "evidence": [{"quote": chapter["content"]}],
    }


@pytest.fixture
def committed(tmp_path: Path):
    """一个已提交的章节，10 项任务与 outbox 已入队。"""
    db = make_test_db(tmp_path, "phase9_postcommit.db")
    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=1, status="awaiting_confirm")
    make_job(db, project_id, chapter_id=chapter_id)
    db.execute("UPDATE chapters SET draft_content = ? WHERE chapter_id = ?", (DRAFT, chapter_id))
    service = CommitService(db, gate_reader=StubGate())
    service.commit_chapter(
        chapter_id,
        base_draft_hash=CommitService.draft_hash(DRAFT),
        selected_proposal_ids=[],
    )
    try:
        yield db, project_id, chapter_id
    finally:
        db.close()


def _extractor(chapter):
    return {
        "adds": [],
        "updates": [
            {
                "entity_id": "unused",
                "field": "所在位置",
                "old_value": "青岚城",
                "new_value": "黑风谷",
            }
        ],
        "removes": [],
        "conflicts": [],
    }


class TestTenTasks:
    def test_all_ten_task_types_are_enqueued(self, committed) -> None:
        db, _project, chapter_id = committed
        rows = PostcommitStore(db).list_tasks(chapter_id=chapter_id)
        assert [row["task_type"] for row in rows] and len(rows) == 10
        assert set(row["task_type"] for row in rows) == set(StateManager.POSTCOMMIT_TASK_TYPES)
        assert all(row["status"] == "pending" for row in rows)
        assert all(row["project_id"] for row in rows)

    def test_spec_order_is_preserved(self) -> None:
        """规格第 16 章的 10 项顺序，逐项对照原文。"""
        assert StateManager.POSTCOMMIT_TASK_TYPES == (
            "summary",
            "memory_patch",
            "foreshadow_status",
            "narrative_line_status",
            "truth_events",
            "pacing_data",
            "vector_outbox",
            "health_report",
            "near_term_outline",
            "author_preference",
        )

    def test_run_once_executes_in_spec_order(self, committed) -> None:
        db, _project, _chapter = committed
        service = PostcommitService(db, summarizer=_fake_summarizer, memory_patch_extractor=_extractor, near_term_outline_updater=_outline_updater)
        results = service.run_once()
        assert [item.task_type for item in results] == list(StateManager.POSTCOMMIT_TASK_TYPES)

    def test_deterministic_tasks_succeed(self, committed) -> None:
        db, _project, chapter_id = committed
        service = PostcommitService(db, summarizer=_fake_summarizer, memory_patch_extractor=_extractor, near_term_outline_updater=_outline_updater)
        results = {item.task_type: item for item in service.run_once()}
        for task_type in StateManager.POSTCOMMIT_TASK_TYPES:
            assert results[task_type].status == "completed", (
                f"{task_type} 失败：{results[task_type].error}"
            )
        assert db.query_scalar(
            "SELECT summary FROM chapters WHERE chapter_id = ?", (chapter_id,)
        )
        assert db.query_scalar(
            "SELECT COUNT(*) FROM chapter_metrics WHERE chapter_id = ?", (chapter_id,)
        ) == 1

    def test_missing_extractor_fails_visibly_and_is_retryable(self, committed) -> None:
        """没有配置提取器时必须失败并可重试，不能伪装成功（规格 23.1）。"""
        db, _project, chapter_id = committed
        #: 注入摘要器但**不**注入提取器：这一条要证明的是「一项失败不影响别项」，
        #: 所以别的项得有成功的机会。第 1 项也走模型，不注入它会一起失败，
        #: 那就分不清失败是不是被这一条的目标缺陷带出来的。
        service = PostcommitService(db, summarizer=_fake_summarizer)
        results = {item.task_type: item for item in service.run_once()}
        assert results["memory_patch"].status == "failed"
        assert "未配置" in (results["memory_patch"].error or "")
        # 其他确定性项不受影响
        assert results["summary"].status == "completed"
        assert results["pacing_data"].status == "completed"

        task = next(
            row for row in PostcommitStore(db).list_tasks(chapter_id=chapter_id)
            if row["task_type"] == "memory_patch"
        )
        assert task["status"] == "failed"
        assert task["attempt_count"] == 1
        assert task["last_error"]

    def test_near_term_outline_requires_agent_and_never_fakes_success(self, committed) -> None:
        """第 9 项需要大纲导演 Agent，未配置时必须失败而不是假装完成。"""
        db, _project, chapter_id = committed
        results = {item.task_type: item for item in PostcommitService(db).run_once()}
        assert results["near_term_outline"].status == "failed"
        assert "大纲导演" in (results["near_term_outline"].error or "")

        task = next(
            row for row in PostcommitStore(db).list_tasks(chapter_id=chapter_id)
            if row["task_type"] == "near_term_outline"
        )
        store = PostcommitStore(db)
        store.request_retry(task["task_id"])
        fixed = PostcommitService(
            db, memory_patch_extractor=_extractor, near_term_outline_updater=_outline_updater
        )
        assert fixed.run_task(task["task_id"]).status == "completed"

        task = next(
            row for row in PostcommitStore(db).list_tasks(chapter_id=chapter_id)
            if row["task_type"] == "memory_patch"
        )
        assert task["status"] == "failed"
        assert task["attempt_count"] == 1
        assert task["last_error"]

    def test_one_failure_does_not_affect_other_tasks_or_chapter(self, committed) -> None:
        db, _project, chapter_id = committed

        def boom(task):
            raise RuntimeError("模拟节奏统计失败")

        service = PostcommitService(
            db,
            memory_patch_extractor=_extractor,
            near_term_outline_updater=_outline_updater,
            handlers={"pacing_data": boom},
        )
        results = {item.task_type: item for item in service.run_once()}
        assert results["pacing_data"].status == "failed"
        assert results["health_report"].status == "completed"
        assert results["author_preference"].status == "completed"
        # 已提交章节不受单项失败影响（规格 946 行）
        chapter = db.query_one("SELECT * FROM chapters WHERE chapter_id = ?", (chapter_id,))
        assert chapter["status"] == "committed"
        assert chapter["content"] == DRAFT

    def test_failure_reason_is_kept(self, committed) -> None:
        db, _project, chapter_id = committed

        def boom(task):
            raise RuntimeError("外部依赖不可用")

        PostcommitService(
            db,
            memory_patch_extractor=_extractor,
            near_term_outline_updater=_outline_updater,
            handlers={"health_report": boom},
        ).run_once()
        row = next(
            item for item in PostcommitStore(db).list_tasks(chapter_id=chapter_id)
            if item["task_type"] == "health_report"
        )
        assert row["status"] == "failed"
        assert "外部依赖不可用" in row["last_error"]

    def test_retry_after_fix_succeeds(self, committed) -> None:
        db, _project, chapter_id = committed
        store = PostcommitStore(db)
        PostcommitService(db).run_once()  # memory_patch 失败
        failed = next(
            item for item in store.list_tasks(chapter_id=chapter_id)
            if item["task_type"] == "memory_patch"
        )
        assert failed["status"] == "failed"

        store.request_retry(failed["task_id"])
        assert store.get(failed["task_id"])["status"] == "pending"

        fixed = PostcommitService(db, summarizer=_fake_summarizer, memory_patch_extractor=_extractor, near_term_outline_updater=_outline_updater)
        result = fixed.run_task(failed["task_id"])
        assert result.status == "completed"
        after = store.get(failed["task_id"])
        assert after["status"] == "completed"
        assert after["last_error"] is None
        assert after["attempt_count"] == 2

    def test_tasks_are_safely_repeatable(self, committed) -> None:
        """重复执行不产生重复 Canon 或重复 MemoryPatch。"""
        db, _project, chapter_id = committed
        service = PostcommitService(db, summarizer=_fake_summarizer, memory_patch_extractor=_extractor, near_term_outline_updater=_outline_updater)
        service.run_once()
        patches_first = db.query_scalar(
            "SELECT COUNT(*) FROM memory_patches WHERE chapter_id = ?", (chapter_id,)
        )
        canon_first = db.query_scalar(
            "SELECT COUNT(*) FROM truth_events WHERE chapter_id = ? AND status = 'canon'",
            (chapter_id,),
        )

        store = PostcommitStore(db)
        for row in store.list_tasks(chapter_id=chapter_id):
            db.execute(
                "UPDATE postcommit_tasks SET status = 'pending' WHERE task_id = ?",
                (row["task_id"],),
            )
        service.run_once()

        assert db.query_scalar(
            "SELECT COUNT(*) FROM memory_patches WHERE chapter_id = ?", (chapter_id,)
        ) == patches_first
        assert db.query_scalar(
            "SELECT COUNT(*) FROM truth_events WHERE chapter_id = ? AND status = 'canon'",
            (chapter_id,),
        ) == canon_first

    def test_repeated_commit_does_not_duplicate_tasks(self, committed) -> None:
        db, _project, chapter_id = committed
        before = len(PostcommitStore(db).list_tasks(chapter_id=chapter_id))
        StateManager(db)._schedule_postcommit_tasks(chapter_id, utcnow_iso())
        assert len(PostcommitStore(db).list_tasks(chapter_id=chapter_id)) == before


class TestStructuredTaskAudits:
    """W30：第 1、8、10 项的结构化审计，及其状态/重试语义。"""

    @staticmethod
    def _task_id(db, chapter_id: str, task_type: str) -> str:
        row = next(
            item
            for item in PostcommitStore(db).list_tasks(chapter_id=chapter_id)
            if item["task_type"] == task_type
        )
        return str(row["task_id"])

    def test_summary_success_writes_structured_audit_matching_chapter_update(self, committed) -> None:
        db, project_id, chapter_id = committed
        #: 必须注入摘要器：这一项走模型，未注入时按规格失败而不是写节选顶替
        #: （见 `_handle_summary` 与 test_chapter_summary.py）。
        service = PostcommitService(db, summarizer=_fake_summarizer)
        task_id = self._task_id(db, chapter_id, "summary")

        result = service.run_task(task_id)

        assert result.status == "completed"
        assert result.audit_id
        audit = service.list_audits(task_id=task_id)[0]
        chapter_summary = db.query_scalar(
            "SELECT summary FROM chapters WHERE chapter_id = ?", (chapter_id,)
        )
        volume_summary = db.query_scalar(
            """SELECT v.summary FROM volumes AS v
               JOIN chapters AS c ON c.volume_id = v.volume_id
               WHERE c.chapter_id = ?""",
            (chapter_id,),
        )
        assert audit["outcome"] == "success"
        assert audit["task_type"] == "summary"
        assert audit["project_id"] == project_id
        assert audit["chapter_id"] == chapter_id
        assert audit["attempt_no"] == 1
        assert audit["summary"]["computed_by"] == "summarizer_agent"
        assert audit["summary"]["is_model_generated"] is True
        assert audit["written"]["chapters.summary"]["chapter_id"] == chapter_id
        assert audit["written"]["chapters.summary"]["chars"] == len(chapter_summary)
        assert audit["written"]["volumes.summary"]["chars"] == len(volume_summary)
        assert audit["error_message"] is None

    @pytest.mark.parametrize(
        ("task_type", "expected_key"),
        [("health_report", "open_conflicts"), ("author_preference", "applied_changes")],
    )
    def test_health_and_author_preference_write_deterministic_structured_audits(
        self, committed, task_type: str, expected_key: str
    ) -> None:
        db, project_id, chapter_id = committed
        service = PostcommitService(db)
        task_id = self._task_id(db, chapter_id, task_type)

        assert service.run_task(task_id).status == "completed"

        audit = service.list_audits(task_id=task_id)[0]
        assert audit["outcome"] == "success"
        assert audit["project_id"] == project_id
        assert audit["chapter_id"] == chapter_id
        assert audit["summary"]["computed_by"] == "phase9_deterministic"
        assert audit["summary"][expected_key] >= 0
        assert audit["written"] == {}
        assert audit["error_message"] is None
        if task_type == "health_report":
            assert audit["summary"]["is_model_generated"] is False
        else:
            assert audit["summary"]["is_inferred_preference"] is False

    def test_failure_writes_reason_and_no_fake_writes(self, committed) -> None:
        db, _project_id, chapter_id = committed

        def boom(_task):
            raise RuntimeError("健康数据源不可用")

        service = PostcommitService(db, handlers={"health_report": boom})
        task_id = self._task_id(db, chapter_id, "health_report")
        result = service.run_task(task_id)

        assert result.status == "failed"
        audit = service.list_audits(task_id=task_id)[0]
        assert audit["outcome"] == "failed"
        assert "健康数据源不可用" in audit["error_message"]
        assert audit["written"] == {}
        assert PostcommitStore(db).get(task_id)["status"] == "failed"
        assert "健康数据源不可用" in PostcommitStore(db).get(task_id)["last_error"]

    def test_retry_writes_a_distinct_second_audit(self, committed) -> None:
        db, _project_id, chapter_id = committed

        def boom(_task):
            raise RuntimeError("第一次失败")

        task_id = self._task_id(db, chapter_id, "health_report")
        first = PostcommitService(db, handlers={"health_report": boom}).run_task(task_id)
        assert first.status == "failed"

        PostcommitStore(db).request_retry(task_id)
        second = PostcommitService(db).run_task(task_id)
        assert second.status == "completed"

        audits = PostcommitService(db).list_audits(task_id=task_id)
        assert [item["attempt_no"] for item in audits] == [2, 1]
        assert audits[0]["outcome"] == "success"
        assert audits[1]["outcome"] == "failed"
        assert audits[0]["audit_id"] != audits[1]["audit_id"]

    def test_audit_insert_and_status_transition_roll_back_together(self, committed, monkeypatch) -> None:
        """审计写失败时 completed 也必须回滚，不能留下半个成功状态。"""
        db, _project_id, chapter_id = committed
        service = PostcommitService(db)
        task_id = self._task_id(db, chapter_id, "summary")

        def fail_audit(**_kwargs):
            raise RuntimeError("模拟审计存储失败")

        monkeypatch.setattr(service._audits, "record", fail_audit)
        with pytest.raises(RuntimeError, match="模拟审计存储失败"):
            service.run_task(task_id)
        assert PostcommitStore(db).get(task_id)["status"] == "running"
        assert service.list_audits(task_id=task_id) == []


class TestVectorOutboxQueueDeduplication:
    """W30：未消费 pending 队列只保留最后一次意图。"""

    def _enqueue(self, store, *, project_id, source_type="chapter", source_id="source", operation="upsert"):
        return store.enqueue_vector_op(
            project_id=project_id,
            source_type=source_type,
            source_id=source_id,
            operation=operation,
        )

    def test_repeated_upsert_keeps_one_pending_row(self, committed) -> None:
        db, project_id, _chapter_id = committed
        store = PostcommitStore(db)
        self._enqueue(store, project_id=project_id, source_id="custom")
        self._enqueue(store, project_id=project_id, source_id="custom")
        rows = [
            row for row in store.list_vector_ops(project_id=project_id)
            if row["source_id"] == "custom" and row["status"] == "pending"
        ]
        assert len(rows) == 1
        assert rows[0]["operation"] == "upsert"

    @pytest.mark.parametrize(
        ("first", "last"),
        [("upsert", "delete"), ("delete", "upsert")],
    )
    def test_last_operation_wins_for_same_pending_source(self, committed, first: str, last: str) -> None:
        db, project_id, _chapter_id = committed
        store = PostcommitStore(db)
        self._enqueue(store, project_id=project_id, source_id="order", operation=first)
        self._enqueue(store, project_id=project_id, source_id="order", operation=last)
        rows = [
            row for row in store.list_vector_ops(project_id=project_id)
            if row["source_id"] == "order" and row["status"] == "pending"
        ]
        assert len(rows) == 1
        assert rows[0]["operation"] == last

    def test_dedup_does_not_merge_projects_or_source_ids(self, tmp_path: Path) -> None:
        db = make_test_db(tmp_path, "phase9_outbox_scopes.db")
        try:
            first_project = make_project(db, title="第一本")
            second_project = make_project(db, title="第二本")
            store = PostcommitStore(db)
            self._enqueue(store, project_id=first_project, source_id="same")
            self._enqueue(store, project_id=second_project, source_id="same")
            self._enqueue(store, project_id=first_project, source_id="other")

            assert len(store.list_vector_ops(project_id=first_project, status="pending")) == 2
            assert len(store.list_vector_ops(project_id=second_project, status="pending")) == 1
        finally:
            db.close()

    def test_done_and_failed_records_survive_new_pending_intent(self, committed) -> None:
        db, project_id, _chapter_id = committed
        store = PostcommitStore(db)
        done_id = self._enqueue(store, project_id=project_id, source_id="history")
        assert store.claim_vector_op(done_id)
        store.complete_vector_op(done_id)

        failed_id = self._enqueue(store, project_id=project_id, source_id="retry")
        assert store.claim_vector_op(failed_id)
        store.fail_vector_op(failed_id, "索引不可用")

        self._enqueue(store, project_id=project_id, source_id="history", operation="delete")
        self._enqueue(store, project_id=project_id, source_id="retry", operation="upsert")

        history_rows = [row for row in store.list_vector_ops(project_id=project_id) if row["source_id"] == "history"]
        retry_rows = [row for row in store.list_vector_ops(project_id=project_id) if row["source_id"] == "retry"]
        assert {row["status"] for row in history_rows} == {"done", "pending"}
        assert {row["status"] for row in retry_rows} == {"failed", "pending"}
        assert next(row for row in retry_rows if row["status"] == "failed")["outbox_id"] == failed_id

    def test_commit_rollback_leaves_no_deduplicated_outbox_residue(self, tmp_path: Path, monkeypatch) -> None:
        db = make_test_db(tmp_path, "phase9_dedup_rollback.db")
        try:
            project_id = make_project(db)
            volume_id = make_volume(db, project_id)
            chapter_id = make_chapter(db, project_id, volume_id, status="awaiting_confirm")
            StateManager(db)._schedule_postcommit_tasks(chapter_id, utcnow_iso())
            before = [dict(row) for row in db.query_all("SELECT * FROM vector_outbox")]
            state = StateManager(db)
            monkeypatch.setattr(
                state,
                "_schedule_postcommit_tasks",
                lambda *a, **k: (_ for _ in ()).throw(RuntimeError("模拟失败")),
            )
            with pytest.raises(RuntimeError):
                state.commit_chapter(chapter_id, content=DRAFT)
            after = [dict(row) for row in db.query_all("SELECT * FROM vector_outbox")]
            assert after == before
        finally:
            db.close()


class TestExplicitPostcommitBatchTrigger:
    """W30：前台受控批量触发有上限、隔离失败、可重复查询。"""

    def test_batch_execution_is_bounded_and_exposes_remaining_count(self, committed) -> None:
        db, project_id, chapter_id = committed
        #: `completed >= 1` 要有一项真能成，所以注入摘要器（第 1 项走模型）。
        service = PostcommitService(db, summarizer=_fake_summarizer)

        result = service.run_pending(project_id=project_id, limit=2)

        assert len(result.executed) == 2
        assert result.limit == 2
        assert result.pending_remaining == 9
        assert result.completed >= 1
        assert result.failed >= 0
        assert service.pending_count(project_id=project_id) == 9
        assert "仍有 9 项未完成" in result.message

    def test_batch_failure_does_not_stop_later_tasks(self, committed) -> None:
        db, _project_id, chapter_id = committed

        def boom(_task):
            raise RuntimeError("节奏计算失败")

        result = PostcommitService(
            db,
            handlers={"pacing_data": boom},
        ).run_pending(chapter_id=chapter_id, limit=10)
        by_type = {item.task_type: item for item in result.executed}
        assert by_type["pacing_data"].status == "failed"
        assert by_type["health_report"].status == "completed"
        assert by_type["author_preference"].status == "completed"
        assert by_type["pacing_data"].audit_id
        assert by_type["health_report"].audit_id

    def test_batch_trigger_is_repeatable_and_skips_completed_tasks(self, committed) -> None:
        db, _project_id, chapter_id = committed
        #: 第一批那一项必须真的成功，否则它会留在 pending 里被第二批再取一次，
        #: 测不到「跳过已完成」这件事。
        service = PostcommitService(db, summarizer=_fake_summarizer)
        first = service.run_pending(chapter_id=chapter_id, limit=1)
        assert len(first.executed) == 1
        assert first.executed[0].task_type == "summary"

        second = service.run_pending(chapter_id=chapter_id, limit=1)
        assert len(second.executed) == 1
        assert second.executed[0].task_type == "memory_patch"
        assert second.executed[0].attempt_no == 1
        assert PostcommitStore(db).get(first.executed[0].task_id)["status"] == "completed"

    def test_completed_task_cannot_be_retried(self, committed) -> None:
        db, _project, chapter_id = committed
        store = PostcommitStore(db)
        PostcommitService(db, summarizer=_fake_summarizer, memory_patch_extractor=_extractor, near_term_outline_updater=_outline_updater).run_once()
        done = next(
            item for item in store.list_tasks(chapter_id=chapter_id)
            if item["task_type"] == "summary"
        )
        assert done["status"] == "completed"
        with pytest.raises(PostcommitTaskStateError, match="已经执行成功"):
            store.request_retry(done["task_id"])
        assert store.get(done["task_id"])["status"] == "completed"

    def test_running_task_cannot_be_retried(self, committed) -> None:
        db, _project, chapter_id = committed
        store = PostcommitStore(db)
        task = store.list_tasks(chapter_id=chapter_id)[0]
        store.claim(task["task_id"])
        with pytest.raises(PostcommitTaskStateError, match="正在执行"):
            store.request_retry(task["task_id"])

    def test_claim_is_exclusive(self, committed) -> None:
        db, _project, chapter_id = committed
        store = PostcommitStore(db)
        task = store.list_tasks(chapter_id=chapter_id)[0]
        assert store.claim(task["task_id"]) is True
        assert store.claim(task["task_id"]) is False

    def test_claim_increments_attempt_count(self, committed) -> None:
        db, _project, chapter_id = committed
        store = PostcommitStore(db)
        task = store.list_tasks(chapter_id=chapter_id)[0]
        store.claim(task["task_id"])
        assert store.get(task["task_id"])["attempt_count"] == 1
        store.fail(task["task_id"], "第一次失败")
        store.claim(task["task_id"])
        assert store.get(task["task_id"])["attempt_count"] == 2

    def test_complete_requires_running(self, committed) -> None:
        db, _project, chapter_id = committed
        store = PostcommitStore(db)
        task = store.list_tasks(chapter_id=chapter_id)[0]
        with pytest.raises(PostcommitTaskStateError, match="只有正在执行"):
            store.complete(task["task_id"])

    def test_unknown_task_raises_not_found(self, committed) -> None:
        db, *_ = committed
        store = PostcommitStore(db)
        with pytest.raises(PostcommitTaskNotFoundError):
            store.get("不存在")
        with pytest.raises(PostcommitTaskNotFoundError):
            store.claim("不存在")

    def test_task_ownership_is_queryable(self, committed) -> None:
        db, project_id, chapter_id = committed
        store = PostcommitStore(db)
        assert len(store.list_tasks(project_id=project_id)) == 10
        assert len(store.list_tasks(chapter_id=chapter_id, status="pending")) == 10
        assert store.list_tasks(project_id="别的项目") == []


class TestVectorOutbox:
    def test_canon_commit_produces_outbox(self, committed) -> None:
        db, project_id, chapter_id = committed
        rows = PostcommitStore(db).list_vector_ops(project_id=project_id)
        assert [row["source_id"] for row in rows] == [chapter_id]
        assert rows[0]["status"] == "pending"

    def test_rolled_back_commit_leaves_no_outbox(self, tmp_path: Path, monkeypatch) -> None:
        db = make_test_db(tmp_path, "phase9_outbox_rollback.db")
        try:
            project_id = make_project(db)
            volume_id = make_volume(db, project_id)
            chapter_id = make_chapter(db, project_id, volume_id, status="awaiting_confirm")
            state = StateManager(db)
            monkeypatch.setattr(
                state,
                "_schedule_postcommit_tasks",
                lambda *a, **k: (_ for _ in ()).throw(RuntimeError("模拟失败")),
            )
            with pytest.raises(RuntimeError):
                state.commit_chapter(chapter_id, content=DRAFT)
            assert db.query_scalar("SELECT COUNT(*) FROM vector_outbox") == 0
        finally:
            db.close()

    def test_consume_success_indexes_chapter_text(self, committed) -> None:
        db, project_id, chapter_id = committed
        index = InMemoryVectorIndex()
        service = PostcommitService(db, vector_index=index, memory_patch_extractor=_extractor)
        outbox = PostcommitStore(db).list_vector_ops(project_id=project_id)[0]

        service.consume_vector_op(outbox["outbox_id"])

        assert index.records[(project_id, "chapter", chapter_id)] == DRAFT
        assert PostcommitStore(db).list_vector_ops(project_id=project_id)[0]["status"] == "done"

    def test_consume_failure_is_recorded_and_retryable(self, committed) -> None:
        db, project_id, chapter_id = committed

        class Broken(InMemoryVectorIndex):
            def upsert(self, **kwargs):
                raise RuntimeError("索引后端不可用")

        store = PostcommitStore(db)
        outbox = store.list_vector_ops(project_id=project_id)[0]
        broken = PostcommitService(db, vector_index=Broken())
        with pytest.raises(RuntimeError):
            broken.consume_vector_op(outbox["outbox_id"])

        after = store.list_vector_ops(project_id=project_id)[0]
        assert after["status"] == "failed"
        assert "索引后端不可用" in after["last_error"]
        assert after["attempt_count"] == 1

        store.retry_vector_op(outbox["outbox_id"])
        assert store.list_vector_ops(project_id=project_id)[0]["status"] == "pending"

        index = InMemoryVectorIndex()
        PostcommitService(db, vector_index=index).consume_vector_op(outbox["outbox_id"])
        assert index.records[(project_id, "chapter", chapter_id)] == DRAFT
        assert store.list_vector_ops(project_id=project_id)[0]["attempt_count"] == 2

    def test_delete_index_keeps_canon_intact(self, committed) -> None:
        db, project_id, chapter_id = committed
        index = InMemoryVectorIndex()
        service = PostcommitService(db, vector_index=index)
        outbox = PostcommitStore(db).list_vector_ops(project_id=project_id)[0]
        service.consume_vector_op(outbox["outbox_id"])
        assert index.records

        service.delete_project_index(project_id)

        assert index.records == {}
        chapter = db.query_one("SELECT * FROM chapters WHERE chapter_id = ?", (chapter_id,))
        assert chapter["content"] == DRAFT
        assert chapter["status"] == "committed"

    def test_rebuild_index_from_canon(self, committed) -> None:
        db, project_id, chapter_id = committed
        canon_asset = make_asset(db, project_id, name="黑风谷", status="canon")
        index = InMemoryVectorIndex()
        service = PostcommitService(db, vector_index=index)
        service.delete_project_index(project_id)

        queued = service.rebuild_project_index(project_id)
        assert queued == 2

        for op in PostcommitStore(db).list_vector_ops(project_id=project_id, status="pending"):
            service.consume_vector_op(op["outbox_id"])

        assert index.records[(project_id, "chapter", chapter_id)] == DRAFT
        assert (project_id, "bible_asset", canon_asset) in index.records
        chapter = db.query_one("SELECT * FROM chapters WHERE chapter_id = ?", (chapter_id,))
        assert chapter["content"] == DRAFT

    def test_rebuild_includes_chapter_summaries(self, committed) -> None:
        """重建要把摘要一并排上。

        不排的话重建会让索引**倒退**：增量通道已经把摘要送进去了，而重建
        只排正文与资产，此后新增的摘要在下一次重建时又被漏掉——「重建一次」
        于是变成一个让索引时新时旧的操作。与 Lorebook 当初那条同一个形状。
        """
        db, project_id, chapter_id = committed
        from utils.summary_evidence import text_hash, verify_evidence, render_memory
        StateManager(db).save_chapter_summary(
            chapter_id, "林烬在黑风谷第一次拔剑。",
            evidence=[{"quote": DRAFT}], source_content_hash=text_hash(DRAFT),
        )
        index = InMemoryVectorIndex()
        service = PostcommitService(db, vector_index=index)
        service.delete_project_index(project_id)

        service.rebuild_project_index(project_id)
        for op in PostcommitStore(db).list_vector_ops(project_id=project_id, status="pending"):
            service.consume_vector_op(op["outbox_id"])

        assert index.records[(project_id, "summary", chapter_id)] == render_memory(verify_evidence(DRAFT, [{"quote": DRAFT}]))
        # 正文那条仍在：两者 source_type 不同，各自独立。
        assert index.records[(project_id, "chapter", chapter_id)] == DRAFT

    def test_rebuild_skips_chapters_without_summary(self, committed) -> None:
        """没写摘要的章节不排 summary 那一条。

        `upsert()` 遇空文本会转成 delete，所以排一条空摘要等于排一次删除：
        白跑一趟，而且让 `queued` 这个数字对不上用户能看到的东西。
        """
        db, project_id, _chapter_id = committed
        index = InMemoryVectorIndex()
        service = PostcommitService(db, vector_index=index)
        service.delete_project_index(project_id)

        service.rebuild_project_index(project_id)

        kinds = [
            op["source_type"]
            for op in PostcommitStore(db).list_vector_ops(project_id=project_id, status="pending")
        ]
        assert "summary" not in kinds

    def test_delete_op_removes_from_index(self, committed) -> None:
        db, project_id, chapter_id = committed
        index = InMemoryVectorIndex()
        service = PostcommitService(db, vector_index=index)
        store = PostcommitStore(db)
        service.consume_vector_op(store.list_vector_ops(project_id=project_id)[0]["outbox_id"])
        assert index.records

        now = utcnow_iso()
        delete_id = new_id()
        db.execute(
            """
            INSERT INTO vector_outbox
                (outbox_id, project_id, source_type, source_id, operation, status, created_at, updated_at)
            VALUES (?, ?, 'chapter', ?, 'delete', 'pending', ?, ?)
            """,
            (delete_id, project_id, chapter_id, now, now),
        )
        service.consume_vector_op(delete_id)
        assert index.records == {}

    def test_vector_index_is_not_a_source_of_truth(self, committed) -> None:
        """索引被清空后，Canon 仍能完整重建索引内容。"""
        db, project_id, chapter_id = committed
        index = InMemoryVectorIndex()
        service = PostcommitService(db, vector_index=index)
        service.delete_project_index(project_id)
        service.rebuild_project_index(project_id)
        for op in PostcommitStore(db).list_vector_ops(project_id=project_id, status="pending"):
            service.consume_vector_op(op["outbox_id"])
        assert index.records[(project_id, "chapter", chapter_id)] == db.query_scalar(
            "SELECT content FROM chapters WHERE chapter_id = ?", (chapter_id,)
        )


class TestMemoryPatchExtraction:
    def test_extractor_output_is_validated(self, committed) -> None:
        db, _project, chapter_id = committed
        service = PostcommitService(db, memory_patch_extractor=lambda c: {"updates": "bad"})
        task = next(
            item for item in PostcommitStore(db).list_tasks(chapter_id=chapter_id)
            if item["task_type"] == "memory_patch"
        )
        result = service.run_task(task["task_id"])
        assert result.status == "failed"
        assert "必须是列表" in (result.error or "")

    def test_update_missing_fields_is_rejected(self, committed) -> None:
        db, _project, chapter_id = committed
        service = PostcommitService(
            db, memory_patch_extractor=lambda c: {"updates": [{"entity_id": "x"}]}
        )
        task = next(
            item for item in PostcommitStore(db).list_tasks(chapter_id=chapter_id)
            if item["task_type"] == "memory_patch"
        )
        result = service.run_task(task["task_id"])
        assert result.status == "failed"
        assert "缺少" in (result.error or "")

    def test_extraction_writes_candidate_only_and_never_canon(self, committed) -> None:
        db, project_id, chapter_id = committed
        canon_before = db.query_scalar(
            "SELECT COUNT(*) FROM fact_assertions WHERE project_id = ? AND status = 'canon'",
            (project_id,),
        )
        service = PostcommitService(db, summarizer=_fake_summarizer, memory_patch_extractor=_extractor, near_term_outline_updater=_outline_updater)
        task = next(
            item for item in PostcommitStore(db).list_tasks(chapter_id=chapter_id)
            if item["task_type"] == "memory_patch"
        )
        assert service.run_task(task["task_id"]).status == "completed"

        patch = db.query_one(
            "SELECT * FROM memory_patches WHERE chapter_id = ?", (chapter_id,)
        )
        assert patch["requires_user_confirm"] == 1
        assert patch["applied"] == 0
        assert db.query_scalar(
            "SELECT COUNT(*) FROM fact_assertions WHERE project_id = ? AND status = 'canon'",
            (project_id,),
        ) == canon_before

    def test_duplicate_extraction_is_deduplicated(self, committed) -> None:
        db, _project, chapter_id = committed
        service = PostcommitService(db, summarizer=_fake_summarizer, memory_patch_extractor=_extractor, near_term_outline_updater=_outline_updater)
        task = next(
            item for item in PostcommitStore(db).list_tasks(chapter_id=chapter_id)
            if item["task_type"] == "memory_patch"
        )
        service.run_task(task["task_id"])
        db.execute(
            "UPDATE postcommit_tasks SET status = 'pending' WHERE task_id = ?", (task["task_id"],)
        )
        service.run_task(task["task_id"])
        assert db.query_scalar(
            "SELECT COUNT(*) FROM memory_patches WHERE chapter_id = ?", (chapter_id,)
        ) == 1

    def test_empty_patch_is_recorded_without_proposals(self, committed) -> None:
        db, _project, chapter_id = committed
        service = PostcommitService(
            db,
            memory_patch_extractor=lambda c: {
                "adds": [], "updates": [], "removes": [], "conflicts": []
            },
        )
        task = next(
            item for item in PostcommitStore(db).list_tasks(chapter_id=chapter_id)
            if item["task_type"] == "memory_patch"
        )
        assert service.run_task(task["task_id"]).status == "completed"
        assert db.query_scalar(
            "SELECT COUNT(*) FROM memory_patches WHERE chapter_id = ?", (chapter_id,)
        ) == 1
        patches = CommitService(db, gate_reader=StubGate()).list_memory_patches(chapter_id)
        assert patches[0].updates == []
