"""RevisionPatch 查询与用户确认网关。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, status

from database.connection import Database
from schemas.revision_patch import (
    RevisionPatchCreateRequest,
    RevisionPatchListResponse,
    RevisionPatchRejectRequest,
)
from schemas.writing import RevisionPatch
from services.revision_patch_service import (
    RevisionPatchConflictError,
    RevisionPatchError,
    RevisionPatchNotFoundError,
    RevisionPatchService,
)


def build_revision_patch_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["revision-patches"])

    def service(request: Request) -> RevisionPatchService:
        db = getattr(request.app.state, "db", None)
        if not isinstance(db, Database):
            raise HTTPException(status_code=503, detail={"error": "database_not_ready", "message": "数据库尚未初始化。"})
        return RevisionPatchService(db)

    def map_error(exc: Exception) -> HTTPException:
        if isinstance(exc, RevisionPatchNotFoundError):
            return HTTPException(status_code=404, detail={"error": "not_found", "message": str(exc)})
        if isinstance(exc, RevisionPatchConflictError):
            return HTTPException(status_code=409, detail={"error": "stale_patch", "message": str(exc)})
        if isinstance(exc, RevisionPatchError):
            return HTTPException(status_code=422, detail={"error": "invalid_patch", "message": str(exc)})
        return HTTPException(status_code=500, detail={"error": "revision_patch_failed", "message": "修订补丁操作失败。"})

    @router.get("/revision-patches/{patch_id}", response_model=RevisionPatch)
    def get_patch(patch_id: str, request: Request) -> RevisionPatch:
        try:
            return service(request).get(patch_id)
        except Exception as exc:
            raise map_error(exc) from exc

    @router.get("/chapters/{chapter_id}/revision-patches", response_model=RevisionPatchListResponse)
    def list_patches(chapter_id: str, request: Request) -> RevisionPatchListResponse:
        try:
            items = service(request).list_for_chapter(chapter_id)
            return RevisionPatchListResponse(items=items, message=None if items else "当前章节没有修订补丁。")
        except Exception as exc:
            raise map_error(exc) from exc

    @router.post("/chapters/{chapter_id}/revision-patches", response_model=RevisionPatch, status_code=status.HTTP_201_CREATED)
    def create_patch(chapter_id: str, payload: RevisionPatchCreateRequest, request: Request) -> RevisionPatch:
        try:
            return service(request).create(chapter_id=chapter_id, **payload.model_dump())
        except Exception as exc:
            raise map_error(exc) from exc

    @router.post("/revision-patches/{patch_id}/confirm", response_model=RevisionPatch)
    def confirm_patch(patch_id: str, request: Request) -> RevisionPatch:
        try:
            patch, _new_hash = service(request).confirm(patch_id)
            return patch
        except Exception as exc:
            raise map_error(exc) from exc

    @router.post("/revision-patches/{patch_id}/reject", response_model=RevisionPatch)
    def reject_patch(patch_id: str, payload: RevisionPatchRejectRequest, request: Request) -> RevisionPatch:
        try:
            return service(request).reject(patch_id, payload.reason)
        except Exception as exc:
            raise map_error(exc) from exc

    return router
