"""Jobs 生命周期、恢复与 SSE 控制面。"""

from __future__ import annotations
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from database.connection import Database
from database.job_store import (
    InvalidJobTransitionError,
    JobNotFoundError,
    JobStore,
    JobStoreError,
    JobTerminalError,
)
from database.repositories import ContextPacketRepository, JobRepository
from schemas.jobs import (
    BlueprintResponse,
    CandidateListResponse,
    CandidateSelectionRequest,
    ChapterSummaryResponse,
    ContextPacketResponse,
    FailedRunView,
    FallbackOfferResponse,
    FallbackOptionView,
    FallbackRetryRequest,
    FallbackRetryResponse,
    FindingListResponse,
    JobControlRequest,
    JobControlResponse,
    JobListResponse,
    JobStatus,
    JobView,
    JobWorkflowSnapshot,
    RerunNodeRequest,
    ResolveInterruptRequest,
    ResumeCheckpointRequest,
)
from services.fallback_gate_service import FallbackGateError, FallbackGateService
from services.job_event_bus import JobEventBus
from services.job_execution import CancellationRegistry
from services.jobs_service import (
    JobOperationNotAllowedError,
    JobsService,
    WorkflowExecutorUnavailableError,
)
from services.sse_bridge import stream_job_events
from workflows.ports import WorkflowDomainError


def _db(request: Request) -> Database:
    database = getattr(request.app.state, "db", None)
    if database is None:
        raise HTTPException(status_code=503, detail="数据库未就绪")
    return database


def _service(request: Request) -> JobsService:
    db = _db(request)
    bus = getattr(request.app.state, "job_event_bus", None)
    if bus is None:
        bus = JobEventBus()
        request.app.state.job_event_bus = bus
    store = getattr(request.app.state, "job_store", None)
    if store is None:
        store = JobStore(db, event_publisher=bus)
        request.app.state.job_store = store
    registry = getattr(request.app.state, "cancellation_registry", None)
    if registry is None:
        registry = CancellationRegistry()
        request.app.state.cancellation_registry = registry
    return JobsService(
        job_store=store,
        job_repo=JobRepository(db),
        context_repo=ContextPacketRepository(db),
        cancellation=registry,
        executor=getattr(request.app.state, "job_executor", None),
    )


def _map_error(exc: Exception) -> HTTPException:
    if isinstance(exc, JobNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, WorkflowExecutorUnavailableError):
        return HTTPException(status_code=503, detail=str(exc))
    if isinstance(exc, (InvalidJobTransitionError, JobTerminalError, JobOperationNotAllowedError, WorkflowDomainError)):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, JobStoreError):
        return HTTPException(status_code=409, detail=str(exc))
    return HTTPException(status_code=500, detail="任务控制失败")


def _control_response(job: JobView, message: str) -> JobControlResponse:
    return JobControlResponse(job=job, message=message)


def build_jobs_router() -> APIRouter:
    router = APIRouter(prefix="/api/jobs", tags=["jobs"])

    @router.get("", response_model=JobListResponse)
    def list_jobs(
        request: Request,
        project_id: str | None = None,
        status: str | None = None,
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> JobListResponse:
        try:
            items, total = _service(request).list(
                project_id=project_id, status=status, limit=limit, offset=offset
            )
            return JobListResponse(items=items, total=total, limit=limit, offset=offset)
        except Exception as exc:
            raise _map_error(exc) from exc

    # 必须早于 /{job_id}，否则 unfinished 会被当作 job_id。
    @router.get("/unfinished", response_model=list[JobView])
    def unfinished(request: Request) -> list[JobView]:
        return _service(request).unfinished()

    @router.get("/{job_id}", response_model=JobView)
    def get_job(job_id: str, request: Request) -> JobView:
        try:
            return _service(request).view(_service(request).get(job_id))
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.get("/{job_id}/stream")
    async def stream_job(job_id: str, request: Request) -> StreamingResponse:
        service = _service(request)
        try:
            row = service.get(job_id)
        except Exception as exc:
            raise _map_error(exc) from exc
        bus = request.app.state.job_event_bus
        return StreamingResponse(
            stream_job_events(
                request=request,
                job_id=job_id,
                snapshot=row,
                bus=bus,
                terminal=JobStatus(row["status"]).terminal,
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @router.get("/{job_id}/workflow-state", response_model=JobWorkflowSnapshot)
    def workflow_state(job_id: str, request: Request) -> JobWorkflowSnapshot:
        try:
            return JobWorkflowSnapshot.model_validate(_service(request).workflow_snapshot(job_id))
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.post("/{job_id}/pause", response_model=JobControlResponse)
    def pause(job_id: str, body: JobControlRequest, request: Request) -> JobControlResponse:
        try:
            return _control_response(_service(request).pause(job_id, body.reason), "任务已暂停")
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.post("/{job_id}/resume", response_model=JobControlResponse)
    def resume(job_id: str, request: Request) -> JobControlResponse:
        try:
            return _control_response(_service(request).resume(job_id), "任务已恢复")
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.post("/{job_id}/cancel", response_model=JobControlResponse)
    def cancel(job_id: str, body: JobControlRequest, request: Request) -> JobControlResponse:
        try:
            return _control_response(_service(request).cancel(job_id, body.reason), "任务已取消")
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.post("/{job_id}/dismiss", response_model=JobControlResponse)
    def dismiss(job_id: str, request: Request) -> JobControlResponse:
        """把一条已结束的任务从首页待办里划掉。

        没有请求体：这个动作没有参数，也不需要理由——用户说「不用管了」就够了。
        取消要 reason 是因为那会中断正在进行的工作，需要留痕给后来的人看。
        """
        try:
            return _control_response(_service(request).dismiss(job_id), "已从待办里划掉")
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.post("/{job_id}/rerun-node", response_model=JobControlResponse)
    def rerun_node(job_id: str, body: RerunNodeRequest, request: Request) -> JobControlResponse:
        try:
            return _control_response(
                _service(request).rerun_node(job_id, body.node_name), "已提交节点重跑请求"
            )
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.post("/{job_id}/resolve-interrupt", response_model=JobControlResponse)
    def resolve_interrupt(
        job_id: str, body: ResolveInterruptRequest, request: Request
    ) -> JobControlResponse:
        try:
            return _control_response(
                _service(request).resolve_interrupt(job_id, body.decision, body.payload),
                "已提交人审决定",
            )
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.get("/{job_id}/candidates", response_model=CandidateListResponse)
    def candidates(job_id: str, request: Request) -> CandidateListResponse:
        try:
            items = _service(request).candidates(job_id)
            message = None if items else "当前任务尚未生成可选草稿候选。"
            return CandidateListResponse(items=items, message=message)
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.post("/{job_id}/candidates/select", response_model=CandidateListResponse)
    def select_candidate(
        job_id: str, body: CandidateSelectionRequest, request: Request
    ) -> CandidateListResponse:
        try:
            items = _service(request).select_candidate(job_id, body.candidate_id)
            return CandidateListResponse(items=items, message="已切换候选，正在重新审校。")
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.get("/{job_id}/findings", response_model=FindingListResponse)
    def findings(
        job_id: str, request: Request, severity: str | None = None
    ) -> FindingListResponse:
        try:
            return FindingListResponse(items=_service(request).findings(job_id, severity))
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.get("/{job_id}/blueprint", response_model=BlueprintResponse)
    def blueprint(job_id: str, request: Request) -> BlueprintResponse:
        try:
            found, message = _service(request).blueprint(job_id)
            return BlueprintResponse(blueprint=found, message=message)
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.get("/{job_id}/context-packet", response_model=ContextPacketResponse)
    def context_packet(job_id: str, request: Request) -> ContextPacketResponse:
        try:
            return ContextPacketResponse(packet=_service(request).context_packet(job_id))
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.get("/{job_id}/summary", response_model=ChapterSummaryResponse)
    def chapter_summary(job_id: str, request: Request) -> ChapterSummaryResponse:
        """一次总结任务的结果。

        摘要不落库（它是草稿的派生物，不是 Canon 的），所以从工作流状态里读。
        `summary` 为 null 表示还没跑到出摘要那一步。
        """
        try:
            return ChapterSummaryResponse(
                summary=_service(request).chapter_summary(job_id)
            )
        except Exception as exc:
            raise _map_error(exc) from exc

    # ====================================================================
    # 备用模型确认闸门（迁移 015 的运行时那一半）
    # ====================================================================

    @router.get("/{job_id}/fallback-offer", response_model=FallbackOfferResponse)
    def fallback_offer(job_id: str, request: Request) -> FallbackOfferResponse:
        """这个任务失败了，可以换哪些模型重试。

        **不会自动换。** 这里只回答「有哪些候选」，换不换、换哪个由用户决定。
        自动降级会让不同章节被不同模型写而用户不知情，几十章后表现为文风漂移
        且极难追查（见 `services/fallback_gate_service.py` 的模块文档）。
        """
        service = _service(request)
        try:
            row = service.get(job_id)
        except Exception as exc:
            # JobNotFoundError → 404。不包的话会 500，调用方看不出是任务不存在。
            raise _map_error(exc) from exc
        offer = FallbackGateService(_db(request)).offer(job_id, str(row["status"]))
        return FallbackOfferResponse(
            job_id=offer["job_id"],
            can_retry=bool(offer["can_retry"]),
            failure=(
                FailedRunView.model_validate(offer["failure"])
                if offer["failure"] is not None else None
            ),
            candidates=[
                FallbackOptionView(
                    fallback_id=item["fallback_id"],
                    model_config_id=item["model_config_id"],
                    wire_model_id=item["wire_model_id"],
                    display_name=item.get("display_name"),
                    provider_display_name=item["provider_display_name"],
                    priority=int(item["priority"]),
                    note=item.get("note"),
                )
                for item in offer["candidates"]
            ],
            message=offer["message"],
        )

    @router.post("/{job_id}/retry-with-fallback", response_model=FallbackRetryResponse)
    def retry_with_fallback(
        job_id: str, body: FallbackRetryRequest, request: Request
    ) -> FallbackRetryResponse:
        """用户选定候选后，改用它重试失败的那个节点。

        两步走，顺序不能颠倒：先写任务级模型覆盖（规格 3.2 第 1 级），
        再从检查点续跑。续跑会跳过已完成节点，只重跑失败那一个。

        `ModelResolver` 一行不改——它按原本的规则解析，只是第 1 级现在有了
        一条用户刚写下的覆盖。重跑产生的新 `agent_runs` 行会记下实际用的模型，
        所以「这一段是哪个模型写的」事后可查。
        """
        service = _service(request)
        try:
            service.get(job_id)
        except Exception as exc:
            raise _map_error(exc) from exc
        gate = FallbackGateService(_db(request))
        prepared: dict[str, Any] = {}
        def prepare() -> None:
            prepared.update(gate.prepare_retry(job_id, body.fallback_id))
        try:
            gate.prepare_retry(job_id, body.fallback_id, validate_only=True)
            # 执行器内统一锁顺序，事务只包含覆盖与登记，不包住模型调用。
            job = service.resume_checkpoint(job_id, None, before_resume=prepare)
        except FallbackGateError as exc:
            raise HTTPException(status_code=400, detail={
                "error": "fallback_not_applicable", "message": str(exc),
            }) from exc
        except Exception as exc:
            raise _map_error(exc) from exc

        return FallbackRetryResponse(
            job=job,
            agent_id=prepared["agent_id"],
            node_name=prepared.get("node_name"),
            wire_model_id=prepared["wire_model_id"],
            message=prepared["message"],
        )

    @router.post("/{job_id}/resume-from-checkpoint", response_model=JobControlResponse)
    def resume_from_checkpoint(
        job_id: str, body: ResumeCheckpointRequest, request: Request
    ) -> JobControlResponse:
        try:
            return _control_response(
                _service(request).resume_checkpoint(job_id, body.checkpoint_id),
                "已提交检查点续跑请求",
            )
        except Exception as exc:
            raise _map_error(exc) from exc

    return router
