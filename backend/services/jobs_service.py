"""jobs 控制面的业务适配层。"""

from __future__ import annotations

from typing import Any, Callable

import hashlib

from database.job_store import (
    InvalidJobTransitionError,
    JobNotFoundError,
    JobStore,
    JobTerminalError,
)
from database.repositories import ContextPacketRepository, JobRepository
from schemas.jobs import JobStatus, JobView
from services.job_execution import CancellationRegistry, CancellableExecutor
from services.workflow_artifacts import blueprint_fingerprint
from workflows.checkpointer import NovelOSCheckpointer


class WorkflowExecutorUnavailableError(RuntimeError):
    def __init__(self) -> None:
        super().__init__("工作流执行器尚未接入")


class JobOperationNotAllowedError(RuntimeError):
    pass


class JobsService:
    def __init__(
        self,
        *,
        job_store: JobStore,
        job_repo: JobRepository,
        context_repo: ContextPacketRepository,
        cancellation: CancellationRegistry,
        executor: CancellableExecutor | None = None,
    ) -> None:
        self.job_store = job_store
        self.job_repo = job_repo
        self.context_repo = context_repo
        self.cancellation = cancellation
        self.executor = executor

    def get(self, job_id: str) -> dict[str, Any]:
        row = self.job_repo.get(job_id)
        if row is None:
            raise JobNotFoundError(job_id)
        return row

    def view(self, row: dict[str, Any]) -> JobView:
        return JobView.model_validate(row)

    def list(
        self,
        *,
        project_id: str | None,
        status: str | None,
        limit: int,
        offset: int,
    ) -> tuple[list[JobView], int]:
        rows, total = self.job_repo.list(
            project_id=project_id, status=status, limit=limit, offset=offset
        )
        return [self.view(row) for row in rows], total

    def unfinished(self) -> list[JobView]:
        return [self.view(row) for row in self.job_repo.list_unfinished()]

    def pause(self, job_id: str, reason: str | None = None) -> JobView:
        self.get(job_id)
        assistant = getattr(self.executor, "workspace_assistant", None)
        if assistant is not None and assistant.owns(job_id):
            assistant.pause(job_id)
            return self.view(self.job_store.get_required(job_id))
        result = self.job_store.transition(job_id, JobStatus.PAUSED, progress_note=reason)
        self.cancellation.request_pause(job_id)
        if self.executor is not None:
            self.executor.pause(job_id)
        return self.view(result)

    def resume(self, job_id: str) -> JobView:
        self.get(job_id)
        submit = getattr(self.executor, 'submit_resume_from_checkpoint', None)
        if callable(submit):
            submit(job_id, None)
            return self.view(self.job_store.get_required(job_id))
        result = self.job_store.transition(job_id, JobStatus.RUNNING)
        self.cancellation.clear_pause(job_id)
        if self.executor is not None:
            self.executor.resume(job_id)
            self.executor.resume_from_checkpoint(job_id, checkpoint_id=None)
        return self.view(result)

    def cancel(self, job_id: str, reason: str | None = None) -> JobView:
        self.get(job_id)
        self.cancellation.request(job_id, reason=reason)
        result = self.job_store.cancel(job_id, reason=reason)
        if self.executor is not None:
            self.executor.request_cancel(job_id, reason=reason)
        return self.view(result)

    def require_executor(self) -> CancellableExecutor:
        if self.executor is None:
            raise WorkflowExecutorUnavailableError()
        return self.executor

    def dismiss(self, job_id: str) -> JobView:
        """把一条已结束的任务从首页待办里划掉。

        不碰 executor 也不碰 cancellation：任务已经结束了，没有什么要停的。
        与 ``cancel`` 的分工见 ``JobStore.dismiss``。
        """
        self.get(job_id)
        return self.view(self.job_store.dismiss(job_id))

    def rerun_node(self, job_id: str, node_name: str | None) -> JobView:
        self.get(job_id)
        self.require_executor().request_rerun_node(job_id, node_name)
        return self.view(self.job_store.get_required(job_id))

    def resolve_interrupt(self, job_id: str, decision: str, payload: dict[str, Any]) -> JobView:
        self.get(job_id)
        self.require_executor().resolve_interrupt(job_id, decision, payload)
        return self.view(self.job_store.get_required(job_id))

    def resume_checkpoint(
        self, job_id: str, checkpoint_id: str | None,
        *, before_resume: Callable[[], None] | None = None,
    ) -> JobView:
        self.get(job_id)
        executor = self.require_executor()
        submit = getattr(executor, 'submit_resume_from_checkpoint', None)
        if callable(submit):
            submit(job_id, checkpoint_id, before_resume=before_resume)
        elif before_resume is None:
            # 兼容旧执行器端口；带备用覆盖的路径必须支持事务内异步登记。
            executor.resume_from_checkpoint(job_id, checkpoint_id)
        else:
            raise WorkflowExecutorUnavailableError()
        return self.view(self.job_store.get_required(job_id))

    def chapter_summary(self, job_id: str) -> dict[str, Any] | None:
        """读一次总结任务的结果。

        ## 为什么走检查点而不是数据库

        摘要**不落库**：`chapters.summary` 那个字段的语义是「已提交正文的派生
        物」（`StateManager.save_chapter_summary`），而总结跑的是草稿。草稿摘要
        写进那个字段会被下游当成 Canon 派生事实读（最高原则 13：草稿不是事实）。

        所以它只活在工作流状态里，由前端取一次显示完就算了。返回 None 表示这个
        任务还没跑到出摘要那一步，或者它不是总结任务。
        """
        row = self.get(job_id)
        values = self._checkpoint_values(row)
        summary = values.get("chapter_summary")
        return summary if isinstance(summary, dict) else None

    def candidates(self, job_id: str) -> list[dict[str, Any]]:
        row = self.get(job_id)
        values = self._checkpoint_values(row)
        candidates = values.get("draft_candidates", [])
        selected_id = values.get("selected_candidate_id")
        selected_index = values.get("selected_draft_index")
        result: list[dict[str, Any]] = []
        for candidate in candidates:
            content = candidate.get("content", "")
            candidate_id = candidate.get("candidate_id") or hashlib.sha256(
                content.encode("utf-8")
            ).hexdigest()[:24]
            result.append({
                "candidate_id": candidate_id,
                "ordinal": int(candidate.get("ordinal", len(result) + 1)),
                "source_node": candidate.get("source_node", "write_prose"),
                "content": content,
                "content_hash": candidate.get("content_hash") or hashlib.sha256(content.encode("utf-8")).hexdigest(),
                "revision_round": int(candidate.get("revision_round", 0)),
                "status": candidate.get("status", "available"),
                "selected": candidate_id == selected_id or (
                    selected_id is None
                    and int(candidate.get("ordinal", len(result) + 1)) == int(selected_index or 0) + 1
                ),
            })
        return result

    def select_candidate(self, job_id: str, candidate_id: str) -> list[dict[str, Any]]:
        row = self.get(job_id)
        if row["status"] not in {JobStatus.RUNNING.value, JobStatus.AWAITING_USER.value, JobStatus.PAUSED.value}:
            raise JobOperationNotAllowedError("当前任务状态不允许选择草稿候选。")
        values = self._checkpoint_values(row)
        candidates = values.get("draft_candidates", [])
        selected_index = next(
            (index for index, item in enumerate(candidates) if item.get("candidate_id") == candidate_id),
            None,
        )
        if selected_index is None:
            raise JobOperationNotAllowedError("该候选不存在，或不属于当前任务。")
        candidate = candidates[selected_index]
        if candidate.get("status") == "stale":
            raise JobOperationNotAllowedError("该候选已失效，不能选择。")
        if values.get("selected_candidate_id") == candidate_id:
            return self.candidates(job_id)

        updated_candidates = []
        for index, item in enumerate(candidates):
            updated = dict(item)
            updated["status"] = "selected" if index == selected_index else "available"
            updated_candidates.append(updated)
        updates = {
            "draft_candidates": updated_candidates,
            "selected_draft_index": selected_index,
            "selected_candidate_id": candidate_id,
            "selected_draft_hash": candidate.get("content_hash"),
            "prose_draft": candidate.get("content"),
            "findings": [{"__replace_findings__": True}],
            "revision_patch": None,
            "revision_patch_base_hash": None,
            "quality_assessment": None,
            "termination_reason": None,
            "human_review_decision": None,
            "human_review_feedback": None,
            "awaiting_explicit_commit": False,
            "canon_change_proposals": [],
            "fact_conflicts": [],
            "fact_validation_skips": [],
            "truth_events": [],
            "review_truth_events": [],
            "reviewed_sources": ["__replace_completed__"],
            "revision_round": int(candidate.get("revision_round", 0)),
            "defect_blocker_history": [],
            "completed_nodes": [
                "__replace_completed__",
                *[
                    node for node in values.get("completed_nodes", [])
                    if node not in {
                        "review_editorial", "check_continuity", "check_redline", "detect_ai_style",
                        "validate_facts", "review_specialists",
                        "aggregate_findings", "quality_gate_revision", "revise_draft", "apply_revision",
                        "reset_review_cycle", "human_review_gate", "prepare_canon_proposals",
                    }
                ],
            ],
        }
        # 旧接口只更新进度，实际没有任何节点运行；调度与状态失效必须一起完成。
        self.require_executor().restart_review(job_id, updates)
        return self.candidates(job_id)

    def workflow_snapshot(self, job_id: str) -> dict[str, Any]:
        row = self.get(job_id)
        values = self._checkpoint_values(row)
        intent = values.get("intent_request") or {}
        params = {key: value for key, value in intent.items() if key != "payload"}
        if isinstance(intent.get("payload"), dict):
            params.update(intent["payload"])
        blueprint = values.get("chapter_blueprint")
        prose = values.get("prose_draft")
        draft_hash = hashlib.sha256(prose.encode("utf-8")).hexdigest() if prose else None
        prose_committed = self._prose_is_committed(row, draft_hash)
        return {
            "job_id": job_id,
            "operation": intent.get("operation"),
            "instruction": params.get("instruction"),
            "blueprint": blueprint,
            "blueprint_hash": blueprint_fingerprint(blueprint) if blueprint else None,
            "blueprint_source_job_id": params.get("blueprint_job_id"),
            "specialist_checks": params.get("specialist_checks", []),
            "pacing_plan": values.get("pacing_plan"),
            "foreshadow_plan": values.get("foreshadow_plan"),
            "generation_params": {key: params[key] for key in (
                "candidate_count", "revision_max_rounds", "chapter_target_words",
                "chapter_word_tolerance", "chapter_token_budget",
            ) if key in params},
            "completed_nodes": values.get("completed_nodes", []),
            "prose_draft": prose,
            "draft_hash": draft_hash,
            "prose_committed": prose_committed,
            "selected_candidate_id": values.get("selected_candidate_id"),
            "revision_round": values.get("revision_round", 0),
            "human_review_decision": values.get("human_review_decision"),
            "awaiting_explicit_commit": bool(values.get("awaiting_explicit_commit")) and not prose_committed,
        }

    def _prose_is_committed(self, job: dict[str, Any], draft_hash: str | None) -> bool:
        """以本任务稿件与已保存正文核对确认结果，不改后续设定确认使用的闸门。"""
        if not draft_hash or not job.get("chapter_id"):
            return False
        chapter = self.job_store._db.query_one(
            """SELECT status, content, draft_content FROM chapters
               WHERE chapter_id = ? AND project_id = ?""",
            (job["chapter_id"], job["project_id"]),
        )
        if chapter is None or chapter["status"] != "committed":
            return False
        saved = chapter["content"] or ""
        if hashlib.sha256(saved.encode("utf-8")).hexdigest() != draft_hash:
            return False
        # 已确认章节仍可保存新草稿，不能让保留的章节状态掩盖未确认的修改。
        pending = chapter["draft_content"]
        return pending is None or pending == saved

    def _checkpoint_values(self, row: dict[str, Any]) -> dict[str, Any]:
        checkpointer = NovelOSCheckpointer(self.job_store._db, job_id=row["job_id"])
        tuple_ = checkpointer.get_tuple({"configurable": {"thread_id": row["thread_id"]}})
        if tuple_ is None:
            return {}
        return dict(tuple_.checkpoint.get("channel_values", {}))

    def blueprint(self, job_id: str) -> tuple[dict[str, Any] | None, str | None]:
        """取检查点里的章节蓝图，返回 `(蓝图, 没有蓝图时的说明)`。

        ## 为什么需要它

        `JobView` 只有状态与计量字段（status / current_node / tokens_used…），
        产物一个都没有。而向导第 3 步标题写着「查看任务产物」、说明写着
        「原样显示后端返回的任务对象」，实际显示的是任务**状态**——用户在那步
        核对不了任何产物，却必须点完它才能开始生成（`canGenerate` 要求前四步
        全完成）。缺的就是这个读口。

        说明文案在这里给而不是留给前端：为什么没有取决于检查点内容，
        前端拿到的只是一个 null，分不出「任务刚建还没检查点」和
        「跑到一半还没进规划节点」。
        """
        row = self.get(job_id)
        values = self._checkpoint_values(row)
        if not values:
            return None, "任务还没有检查点，等 Blueprint 生成任务跑起来再回来看。"
        blueprint = values.get("chapter_blueprint")
        if not isinstance(blueprint, dict) or not blueprint:
            node = row.get("current_node") or "未知节点"
            return None, f"检查点里还没有章节蓝图（当前节点：{node}）。"
        return blueprint, None

    def findings(self, job_id: str, severity: str | None = None) -> list[dict[str, Any]]:
        row = self.get(job_id)
        values = self._checkpoint_values(row)
        persisted = self.job_repo.list_findings(job_id, severity=severity)
        if "findings" not in values:
            return persisted
        # 当前候选页只取检查点中的本轮标识；作者处理决定和失效状态以数据库为准。
        by_id = {item.get("finding_id"): item for item in persisted if item.get("finding_id")}
        return [
            {**item, **by_id.get(item.get("finding_id"), {})}
            for item in values["findings"]
            if not item.get("__replace_findings__") and (severity is None or item.get("severity") == severity)
        ]

    def context_packet(self, job_id: str) -> dict[str, Any] | None:
        self.get(job_id)
        return self.context_repo.get_by_job(job_id)
