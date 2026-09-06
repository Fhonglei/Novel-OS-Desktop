"""章节生成与选区操作 API（规格 26.5）。

改动这条链上的任何一环后，建议手动跑一次端到端实测：

    python scripts/e2e/write_chapter.py

它起真 uvicorn + 本机桩上游，把「建项目 → 生成 → 落草稿 → 可提交」整条走完。
单测覆盖不到的正是这一段：`httpx.MockTransport` 到不了生产调用路径，
而节点单测断言的是节点返回的 state，不问「state 之外的世界有没有变」。
已知有九个真缺陷是靠它发现的，其中包括「生成完成但正文没有任何地方存」。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request, status

from schemas.chapter_operations import (
    BlueprintUpdatedResponse,
    ContinueProseRequest,
    GenerateBlueprintRequest,
    GenerateChapterRequest,
    ReviewChapterRequest,
    ReviseChapterRequest,
    SelectionOperation,
    SelectionOperationRequest,
    SummarizeChapterRequest,
    UpdateBlueprintRequest,
)
from schemas.jobs import JobAcceptedResponse
from services.chapter_operations_service import (
    ChapterOperationConflictError,
    ChapterOperationError,
    ChapterOperationNotFoundError,
    ChapterOperationUnavailableError,
    ChapterOperationsService,
)

logger = logging.getLogger("novel_os.api.chapters")


def _service(request: Request) -> ChapterOperationsService:
    service = getattr(request.app.state, "chapter_operations_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="章节操作服务尚未就绪")
    return service


def _map_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ChapterOperationNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ChapterOperationConflictError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, ChapterOperationUnavailableError):
        return HTTPException(status_code=503, detail=str(exc))
    if isinstance(exc, ChapterOperationError):
        return HTTPException(status_code=422, detail=str(exc))
    logger.exception("章节操作失败", exc_info=exc)
    return HTTPException(status_code=500, detail="章节操作失败")


def build_chapters_router() -> APIRouter:
    router = APIRouter(prefix="/api/chapters", tags=["chapters"])

    @router.post(
        "/{chapter_id}/generate",
        response_model=JobAcceptedResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def generate_chapter(
        chapter_id: str,
        request: Request,
        payload: GenerateChapterRequest,
    ) -> JobAcceptedResponse:
        try:
            return _service(request).generate_chapter(chapter_id, payload)
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.post(
        "/{chapter_id}/blueprint",
        response_model=JobAcceptedResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def generate_blueprint(
        chapter_id: str,
        request: Request,
        payload: GenerateBlueprintRequest,
    ) -> JobAcceptedResponse:
        try:
            return _service(request).generate_blueprint(chapter_id, payload)
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.put(
        "/{chapter_id}/blueprint",
        response_model=BlueprintUpdatedResponse,
    )
    def update_blueprint(
        chapter_id: str,
        request: Request,
        payload: UpdateBlueprintRequest,
    ) -> BlueprintUpdatedResponse:
        try:
            return _service(request).update_blueprint(chapter_id, payload)
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.post(
        "/{chapter_id}/review",
        response_model=JobAcceptedResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def review_chapter(
        chapter_id: str,
        request: Request,
        payload: ReviewChapterRequest,
    ) -> JobAcceptedResponse:
        try:
            return _service(request).review_chapter(chapter_id, payload)
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.post(
        "/{chapter_id}/revise",
        response_model=JobAcceptedResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def revise_chapter(
        chapter_id: str,
        request: Request,
        payload: ReviseChapterRequest,
    ) -> JobAcceptedResponse:
        try:
            return _service(request).revise_chapter(chapter_id, payload)
        except Exception as exc:
            raise _map_error(exc) from exc

    return router


def build_selection_router() -> APIRouter:
    router = APIRouter(prefix="/api/selection", tags=["selection"])

    def _operate(
        operation: SelectionOperation,
        request: Request,
        payload: SelectionOperationRequest,
    ) -> JobAcceptedResponse:
        try:
            return _service(request).operate_selection(operation, payload)
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.post(
        "/polish",
        response_model=JobAcceptedResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def polish(
        request: Request, payload: SelectionOperationRequest
    ) -> JobAcceptedResponse:
        return _operate(SelectionOperation.POLISH, request, payload)

    @router.post(
        "/rewrite",
        response_model=JobAcceptedResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def rewrite(
        request: Request, payload: SelectionOperationRequest
    ) -> JobAcceptedResponse:
        return _operate(SelectionOperation.REWRITE, request, payload)

    @router.post(
        "/expand",
        response_model=JobAcceptedResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def expand(
        request: Request, payload: SelectionOperationRequest
    ) -> JobAcceptedResponse:
        return _operate(SelectionOperation.EXPAND, request, payload)

    @router.post(
        "/continue",
        response_model=JobAcceptedResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def continue_prose(
        request: Request, payload: ContinueProseRequest
    ) -> JobAcceptedResponse:
        """从光标处续写。

        自己的 DTO 而不是 `SelectionOperationRequest`：续写的对象是光标位置，
        而那个 DTO 硬要求 `selection_end > selection_start`（它描述的是选区）。
        """
        try:
            return _service(request).continue_prose(payload)
        except Exception as exc:
            raise _map_error(exc) from exc

    @router.post(
        "/summarize",
        response_model=JobAcceptedResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def summarize(
        request: Request, payload: SummarizeChapterRequest
    ) -> JobAcceptedResponse:
        """总结整章或一段选区。不给选区就总结整章。"""
        try:
            return _service(request).summarize_chapter(payload)
        except Exception as exc:
            raise _map_error(exc) from exc

    return router
