"""C1 StyleProfile 蒸馏 API。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from database.connection import Database
from schemas.style_profile import StyleProfile
from services.bible_service import ProjectMissingError
from services.style_profile_service import StyleProfileService, StyleProfileServiceError


class StyleProfileDistillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source_type: str = Field(pattern="^self_written$")
    sample_text: str = Field(min_length=1, max_length=2_000_000)
    tolerance: dict[str, float] | None = None
    source_note: str | None = Field(default=None, max_length=500)


class StyleProfileResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: StyleProfile | None
    message: str | None = None


class StyleProfileVersionResponse(BaseModel):
    asset_id: str
    profile: StyleProfile


class StyleProfileVersionsResponse(BaseModel):
    items: list[StyleProfileVersionResponse]
    current_asset_id: str | None


def build_style_profile_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["style-profile"])

    def service(request: Request) -> StyleProfileService:
        db = getattr(request.app.state, "db", None)
        if not isinstance(db, Database):
            raise HTTPException(status_code=503, detail={"error": "database_not_ready", "message": "数据库尚未初始化。"})
        return StyleProfileService(db)

    @router.get("/projects/{project_id}/style-profile", response_model=StyleProfileResponse)
    def current(project_id: str, request: Request) -> StyleProfileResponse:
        try:
            profile = service(request).current(project_id)
            return StyleProfileResponse(profile=profile, message=None if profile else "当前项目尚未配置 StyleProfile。")
        except ProjectMissingError as exc:
            raise HTTPException(status_code=404, detail={"error": "not_found", "message": str(exc)}) from exc

    @router.post("/projects/{project_id}/style-profile/distill", response_model=StyleProfileResponse, status_code=201)
    def distill(project_id: str, payload: StyleProfileDistillRequest, request: Request) -> StyleProfileResponse:
        try:
            profile = service(request).distill_and_save(
                project_id, payload.sample_text, tolerance=payload.tolerance, source_note=payload.source_note
            )
            return StyleProfileResponse(profile=profile)
        except ProjectMissingError as exc:
            raise HTTPException(status_code=404, detail={"error": "not_found", "message": str(exc)}) from exc
        except (ValueError, StyleProfileServiceError) as exc:
            message = str(exc)
            if "过长" in message or "过短" in message or "不能为空" in message:
                raise HTTPException(status_code=422, detail={"error": "invalid_sample", "message": message}) from exc
            raise HTTPException(status_code=422, detail={"error": "invalid_request", "message": message}) from exc

    @router.post("/projects/{project_id}/style-profile/preview", response_model=StyleProfileResponse)
    def preview(project_id: str, payload: StyleProfileDistillRequest, request: Request) -> StyleProfileResponse:
        try:
            profile = service(request).preview(
                project_id, payload.sample_text,
                tolerance=payload.tolerance, source_note=payload.source_note,
            )
            return StyleProfileResponse(profile=profile, message="预览尚未保存，请确认后保存为新版本。")
        except ProjectMissingError as exc:
            raise HTTPException(status_code=404, detail={"error": "not_found", "message": str(exc)}) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail={"error": "invalid_sample", "message": str(exc)}) from exc

    @router.get("/projects/{project_id}/style-profile/versions", response_model=StyleProfileVersionsResponse)
    def versions(project_id: str, request: Request) -> StyleProfileVersionsResponse:
        try:
            records = service(request).versions(project_id)
            return StyleProfileVersionsResponse(
                items=[StyleProfileVersionResponse(asset_id=asset_id, profile=profile) for asset_id, profile in records],
                current_asset_id=records[0][0] if records else None,
            )
        except ProjectMissingError as exc:
            raise HTTPException(status_code=404, detail={"error": "not_found", "message": str(exc)}) from exc

    return router
