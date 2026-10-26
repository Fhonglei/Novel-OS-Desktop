"""提交与闭环接口（规格 26.6 的 5 个接口）。

路由只做参数校验、服务调用与错误映射，不写 Canon。
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from database.connection import Database
from database.state_manager import StateManager
from database.postcommit_store import (
    PostcommitStore,
    PostcommitTaskNotFoundError,
    PostcommitTaskStateError,
)
from database.postcommit_audit_store import PostcommitAuditStore
from schemas.commit import (
    ApplyMemoryUpdatesRequest,
    ApplyMemoryUpdatesResponse,
    CommitChapterRequest,
    CommitChapterResponse,
    ConflictView,
    MarkConflictIntentionalRequest,
    PostcommitRetryResponse,
    PostcommitRunRequest,
    PostcommitRunResponse,
    PostcommitRunResultView,
    PostcommitTaskAuditListResponse,
    PostcommitTaskAuditView,
    PostcommitTaskListResponse,
    PostcommitTaskView,
    PrepareCommitResponse,
    UnappliedMemoryUpdatesResponse,
)
from services.commit_service import (
    CommitBlockedError,
    CommitConflictError,
    CommitError,
    CommitNotFoundError,
    CommitService,
)
from services.postcommit_service import PostcommitService
from services.summary_repair_service import SummaryRepairService
from schemas.summary_repair import SummaryHealthResponse, SummaryRebuildResponse

logger = logging.getLogger("novel_os.api.commit")


def build_commit_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["commit"])

    def database(request: Request) -> Database:
        db = getattr(request.app.state, "db", None)
        if not isinstance(db, Database):
            raise HTTPException(
                status_code=503,
                detail={"error": "database_not_ready", "message": "数据库尚未初始化。"},
            )
        return db

    def service(request: Request) -> CommitService:
        existing = getattr(request.app.state, "commit_service", None)
        if isinstance(existing, CommitService):
            return existing
        return CommitService(database(request))

    def store(request: Request) -> PostcommitStore:
        existing = getattr(request.app.state, "postcommit_store", None)
        if isinstance(existing, PostcommitStore):
            return existing
        return PostcommitStore(database(request))

    def postcommit_service(request: Request) -> PostcommitService:
        existing = getattr(request.app.state, "postcommit_service", None)
        if isinstance(existing, PostcommitService):
            return existing
        return PostcommitService(
            database(request),
            store=store(request),
            audit_store=PostcommitAuditStore(database(request)),
        )

    def map_error(exc: Exception) -> HTTPException:
        if isinstance(exc, (CommitNotFoundError, PostcommitTaskNotFoundError)):
            return HTTPException(
                status_code=404, detail={"error": "not_found", "message": str(exc)}
            )
        if isinstance(exc, (CommitConflictError, PostcommitTaskStateError)):
            return HTTPException(
                status_code=409, detail={"error": "conflict", "message": str(exc)}
            )
        if isinstance(exc, CommitBlockedError):
            return HTTPException(
                status_code=422, detail={"error": "commit_blocked", "message": str(exc)}
            )
        if isinstance(exc, CommitError):
            return HTTPException(
                status_code=422, detail={"error": "invalid_commit", "message": str(exc)}
            )
        return HTTPException(
            status_code=500,
            detail={"error": "commit_failed", "message": "提交操作失败，请查看运行日志。"},
        )

    def to_run_response(result: Any) -> PostcommitRunResponse:
        """把 `PostcommitBatchResult` 投影成响应视图。

        提取成函数是因为有两个调用点：显式的 `/postcommit-tasks/run`，
        以及提交成功后的自动执行。两处必须给出完全一样的形状，
        否则前端要为「自动跑的结果」和「手动跑的结果」写两套解析。
        """
        return PostcommitRunResponse(
            executed=[
                PostcommitRunResultView(
                    task_id=item.task_id,
                    task_type=item.task_type,
                    status=item.status,
                    attempt_no=item.attempt_no,
                    audit_id=item.audit_id,
                    error=item.error,
                )
                for item in result.executed
            ],
            completed=result.completed,
            failed=result.failed,
            pending_remaining=result.pending_remaining,
            limit=result.limit,
            message=result.message,
        )

    def to_task_view(row: dict[str, object]) -> PostcommitTaskView:
        return PostcommitTaskView(
            task_id=str(row["task_id"]),
            chapter_id=str(row["chapter_id"]),
            project_id=str(row["project_id"]),
            task_type=str(row["task_type"]),
            status=str(row["status"]),  # type: ignore[arg-type]
            attempt_count=int(row["attempt_count"]),  # type: ignore[arg-type]
            last_error=None if row["last_error"] is None else str(row["last_error"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    @router.post("/chapters/{chapter_id}/extract-memory")
    def extract_chapter_memory(chapter_id: str, request: Request) -> dict:
        chapter = database(request).query_one("SELECT status FROM chapters WHERE chapter_id=?", (chapter_id,))
        if chapter is None:
            raise HTTPException(status_code=404, detail="章节不存在。")
        if chapter["status"] != "committed":
            raise HTTPException(status_code=409, detail="请先由作者确认定稿，再提取记忆提案。")
        result = postcommit_service(request).run_task_of_type(chapter_id=chapter_id, task_type="memory_patch")
        if result is None:
            return {"status": "not_run", "message": "没有待执行的记忆整理任务；请查看已有提案或提交后任务记录。"}
        return {"task_id": result.task_id, "status": result.status, "error": result.error,
                "message": "请核对执行状态，成功提取的记忆仍需作者确认后应用。"}

    @router.post("/chapters/{chapter_id}/prepare-commit", response_model=PrepareCommitResponse)
    def prepare_commit(chapter_id: str, request: Request) -> PrepareCommitResponse:
        try:
            return service(request).prepare_commit(chapter_id)
        except Exception as exc:
            raise map_error(exc) from exc

    @router.get("/projects/{project_id}/summary-health", response_model=SummaryHealthResponse)
    def summary_health(project_id: str, request: Request,
                       before_chapter_id: str | None = Query(default=None),
                       offset: int = Query(default=0, ge=0),
                       limit: int = Query(default=50, ge=1, le=50)) -> SummaryHealthResponse:
        try:
            return SummaryRepairService(database(request)).list_health(
                project_id, before_chapter_id=before_chapter_id, offset=offset, limit=limit,
            )
        except Exception as exc:
            raise map_error(exc) from exc

    @router.post("/chapters/{chapter_id}/summary/rebuild", response_model=SummaryRebuildResponse)
    def rebuild_summary(chapter_id: str, request: Request) -> SummaryRebuildResponse:
        try:
            return SummaryRepairService(database(request)).rebuild(chapter_id, postcommit_service(request))
        except Exception as exc:
            raise map_error(exc) from exc

    @router.post("/chapters/{chapter_id}/commit", response_model=CommitChapterResponse)
    def commit_chapter(
        chapter_id: str, payload: CommitChapterRequest, request: Request
    ) -> CommitChapterResponse:
        """提交 Canon，并默认在同一请求里跑完本章的提交后闭环。

        ## 为什么闭环放在路由层而不是 CommitService 里

        `CommitService` 不持有 `PostcommitService`，让它持有会形成
        service 层的互相引用（闭环里的 handler 反过来要读提交结果）。
        而路由层本来就同时拿得到两者，是唯一天然的汇合点。

        ## 闭环失败绝不影响提交结果

        Canon 已经在 `commit_chapter()` 的原子事务里落库了，提交这件事**已经成功**。
        闭环是派生数据的补齐，它失败只意味着摘要之类要重跑。所以这里把异常吞掉、
        只记日志：让一个摘要任务的失败把 200 变成 500，会让用户以为 Canon 没写进去，
        进而重复提交（然后撞上幂等分支或冲突检查），比缺一份摘要坏得多。

        单项失败本来就已经被 `run_task()` 隔离在该任务的 failed 状态里，
        这里的 try 兜的是更外层的意外（比如闭环服务自身构造失败）。
        """
        try:
            result = service(request).commit_chapter(
                chapter_id,
                base_draft_hash=payload.base_draft_hash,
                selected_proposal_ids=payload.selected_proposal_ids,
            )
        except Exception as exc:
            raise map_error(exc) from exc

        # 幂等重复提交不再跑闭环：那一次没有新排任何任务，跑一遍只会把上次
        # 失败的项重试一次——用户没要求重试，而重试要花模型调用的钱。
        if not payload.auto_run_postcommit or result.idempotent:
            return result

        try:
            batch = postcommit_service(request).run_pending(
                chapter_id=chapter_id,
                # 上限给足本章排的任务数（当前 10 项），让「提交即闭环」真的跑完
                # 一章。给小了会留下 pending，那就退回成需要用户记得点按钮。
                limit=len(StateManager.POSTCOMMIT_TASK_TYPES),
            )
        except Exception:
            logger.exception(
                "章节 %s 提交成功，但自动执行提交后闭环时出错；"
                "任务仍在队列里，可在确认面板手动重跑。", chapter_id,
            )
            return result

        return result.model_copy(update={"postcommit": to_run_response(batch)})

    @router.post(
        "/chapters/{chapter_id}/memory-updates/apply",
        response_model=ApplyMemoryUpdatesResponse,
    )
    def apply_memory_updates(
        chapter_id: str, payload: ApplyMemoryUpdatesRequest, request: Request
    ) -> ApplyMemoryUpdatesResponse:
        """已提交章节：把用户勾选的记忆更新写入 Canon。"""
        try:
            written, closed = service(request).apply_memory_updates(
                chapter_id, selected_proposal_ids=payload.selected_proposal_ids
            )
        except Exception as exc:
            raise map_error(exc) from exc
        return ApplyMemoryUpdatesResponse(
            chapter_id=chapter_id,
            fact_assertions_written=written,
            assertions_closed=closed,
            message=f"已写入 {written} 笔记忆更新。后续章节生成会按新值组装设定。",
        )

    @router.get(
        "/projects/{project_id}/unapplied-memory-updates",
        response_model=UnappliedMemoryUpdatesResponse,
    )
    def list_unapplied_memory_updates(
        project_id: str, request: Request
    ) -> UnappliedMemoryUpdatesResponse:
        """全项目未应用的 MemoryPatch 更新，按实体聚合。

        只读。应用走逐章的 `/chapters/{id}/memory-updates/apply`（见服务层同名方法的说明）。
        """
        try:
            items = service(request).list_unapplied_memory_updates(project_id)
        except Exception as exc:
            raise map_error(exc) from exc
        total = sum(len(entity.updates) for entity in items)
        if total:
            message = (
                f"有 {total} 笔记忆更新尚未应用，涉及 {len(items)} 个实体。"
                "到对应章节的确认面板里勾选并应用后才会写入 Canon。"
            )
        else:
            message = "没有未应用的记忆更新。"
        return UnappliedMemoryUpdatesResponse(
            items=items, total_updates=total, message=message
        )

    @router.post("/conflicts/{conflict_id}/mark-intentional", response_model=ConflictView)
    def mark_intentional(
        conflict_id: str, payload: MarkConflictIntentionalRequest, request: Request
    ) -> ConflictView:
        try:
            return service(request).mark_conflict_intentional(conflict_id, payload.reason)
        except Exception as exc:
            raise map_error(exc) from exc

    @router.get("/postcommit-tasks", response_model=PostcommitTaskListResponse)
    def list_postcommit_tasks(
        request: Request,
        chapter_id: str | None = Query(default=None),
        project_id: str | None = Query(default=None),
        status: str | None = Query(default=None),
    ) -> PostcommitTaskListResponse:
        allowed = {"pending", "running", "completed", "failed"}
        if status is not None and status not in allowed:
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "invalid_status",
                    "message": f"状态只能是：{'、'.join(sorted(allowed))}。",
                },
            )
        try:
            rows = store(request).list_tasks(
                chapter_id=chapter_id, project_id=project_id, status=status
            )
            # 未完成计数不受 status 过滤影响：界面必须能看到「还剩多少」，
            # 否则筛掉 pending 之后会误以为闭环已完成。
            pending = postcommit_service(request).pending_count(
                chapter_id=chapter_id, project_id=project_id
            )
        except Exception as exc:
            raise map_error(exc) from exc
        items = [to_task_view(row) for row in rows]
        if items:
            message = (
                f"仍有 {pending} 项后处理未完成（pending 或 failed），"
                "可触发批量执行或逐项重试。"
                if pending
                else "本范围内的后处理已全部成功完成。"
            )
        else:
            message = (
                "没有匹配的提交后闭环任务。任务在章节提交时入队，未提交的章节不会有记录。"
            )
        return PostcommitTaskListResponse(
            items=items, pending_count=pending, message=message
        )

    @router.post("/postcommit-tasks/run", response_model=PostcommitRunResponse)
    def run_postcommit_tasks(
        payload: PostcommitRunRequest, request: Request
    ) -> PostcommitRunResponse:
        """受控的前台批量执行入口（规格第 16 章）。

        桌面单机场景刻意不引入常驻 worker（见 docs/history/phase-9-report.md）。
        本接口同步执行有上限的一批待办任务，单项失败被隔离在该任务的 failed
        状态里，不启动任何后台线程或进程。可重复调用：已成功的任务不会重跑。

        注册在 `/postcommit-tasks/{task_id}/retry` 之前也不冲突——
        `run` 是字面量段，与 `{task_id}` 同段但方法+路径不同，
        Starlette 按注册顺序先匹配到字面量路由。
        """
        from services.workspace_operation_scope import postcommit_invocation_scope
        try:
            scoped = postcommit_invocation_scope(database(request), payload.model_dump())
        except ValueError as exc:
            raise HTTPException(409, detail={"error": "workspace_scope", "message": str(exc)}) from exc
        try:
            result = postcommit_service(request).run_pending(
                chapter_id=scoped["chapter_id"],
                project_id=scoped["project_id"],
                limit=payload.limit,
            )
        except Exception as exc:
            raise map_error(exc) from exc
        return to_run_response(result)

    @router.get("/postcommit-tasks/audits", response_model=PostcommitTaskAuditListResponse)
    def list_postcommit_audits(
        request: Request,
        task_id: str | None = Query(default=None),
        chapter_id: str | None = Query(default=None),
        project_id: str | None = Query(default=None),
        task_type: str | None = Query(default=None),
        outcome: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> PostcommitTaskAuditListResponse:
        """查询后处理执行审计（迁移 012）。

        审计是执行记录，不是事实源：它回答「这次后处理做了什么」，
        章节摘要、节奏指标与 Canon 变更的事实源仍在各自的业务表里。
        """
        if outcome is not None and outcome not in ("success", "failed"):
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "invalid_outcome",
                    "message": "审计结果只能是 success 或 failed。",
                },
            )
        try:
            rows = PostcommitAuditStore(database(request)).list_audits(
                task_id=task_id,
                chapter_id=chapter_id,
                project_id=project_id,
                task_type=task_type,
                outcome=outcome,
                limit=limit,
            )
        except Exception as exc:
            raise map_error(exc) from exc
        items = [
            PostcommitTaskAuditView(
                audit_id=str(row["audit_id"]),
                task_id=str(row["task_id"]),
                task_type=str(row["task_type"]),
                project_id=str(row["project_id"]),
                chapter_id=str(row["chapter_id"]),
                outcome=str(row["outcome"]),  # type: ignore[arg-type]
                attempt_no=int(row["attempt_no"]),
                summary=row["summary"],
                written=row["written"],
                error_message=None if row["error_message"] is None else str(row["error_message"]),
                started_at=str(row["started_at"]),
                finished_at=str(row["finished_at"]),
            )
            for row in rows
        ]
        return PostcommitTaskAuditListResponse(
            items=items,
            message=None
            if items
            else "没有匹配的执行审计。审计在任务实际执行时写入，未执行过的任务没有记录。",
        )

    @router.post("/postcommit-tasks/{task_id}/retry", response_model=PostcommitRetryResponse)
    def retry_postcommit_task(task_id: str, request: Request) -> PostcommitRetryResponse:
        from services.workspace_operation_scope import postcommit_invocation_scope
        try:
            postcommit_invocation_scope(database(request), {"task_id": task_id})
        except ValueError as exc:
            raise HTTPException(409, detail={"error": "workspace_scope", "message": str(exc)}) from exc
        try:
            row = store(request).request_retry(task_id)
        except Exception as exc:
            raise map_error(exc) from exc
        return PostcommitRetryResponse(
            task=to_task_view(row),
            message=f"任务「{row['task_type']}」已重新排入队列，等待执行。",
        )

    return router
