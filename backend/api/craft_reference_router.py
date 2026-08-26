"""CraftReference E1 用户手填基线 API。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from database.connection import Database
from schemas.craft_reference import CraftReferenceResponse, CraftReferenceSaveRequest
from services.craft_reference_service import CraftReferenceService, CraftReferenceServiceError
from services.bible_service import ProjectMissingError


def build_craft_reference_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["craft-reference"])

    def service(request: Request) -> CraftReferenceService:
        db = getattr(request.app.state, "db", None)
        if not isinstance(db, Database):
            raise HTTPException(status_code=503, detail={"error": "database_not_ready", "message": "数据库尚未初始化。"})
        return CraftReferenceService(db)

    @router.get("/projects/{project_id}/craft-reference", response_model=CraftReferenceResponse | None)
    def get_craft_reference(request: Request, project_id: str):
        try:
            return service(request).get_current(project_id)
        except ProjectMissingError as exc:
            raise HTTPException(status_code=404, detail={"error": "not_found", "message": str(exc)}) from exc

    @router.put("/projects/{project_id}/craft-reference", response_model=CraftReferenceResponse)
    def save_craft_reference(request: Request, project_id: str, payload: CraftReferenceSaveRequest):
        try:
            return service(request).save(project_id, payload.craft_reference, reason=payload.reason)
        except ProjectMissingError as exc:
            raise HTTPException(status_code=404, detail={"error": "not_found", "message": str(exc)}) from exc
        except CraftReferenceServiceError as exc:
            raise HTTPException(status_code=400, detail={"error": "invalid_request", "message": str(exc)}) from exc

    return router
