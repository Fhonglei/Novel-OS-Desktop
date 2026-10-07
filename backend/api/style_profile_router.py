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


class StyleDiagnosisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    expected_text: str = Field(min_length=1, max_length=200000)
    cloud_consented: bool = False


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

    @router.get("/style-diagnosis/readiness")
    def diagnosis_readiness(request: Request):
        from models.resolver import ModelResolver, ModelResolutionError
        try:
            readiness = ModelResolver(request.app.state.db).operation_readiness("style_diagnosis")
            return {**readiness.model_dump(mode="json"), "message": "；".join(readiness.issues) or "手动调用已配置的文风模型。"}
        except ModelResolutionError as exc:
            return {"ready": False, "message": str(exc), "model_name": None}

    @router.post("/chapters/{chapter_id}/style-diagnosis")
    async def diagnosis(chapter_id: str, payload: StyleDiagnosisRequest, request: Request):
        from models.resolver import ModelResolver, ModelResolutionError
        from providers.registry import build_provider
        from providers.base import ProviderError, CompletionResponse
        from services.style_diagnosis import diagnose_style
        db = request.app.state.db
        row = db.query_one("SELECT project_id, draft_content, content FROM chapters WHERE chapter_id = ?", (chapter_id,))
        if row is None or row["project_id"] != payload.project_id:
            raise HTTPException(status_code=404, detail="章节不存在或不属于当前作品。")
        text = row["draft_content"] or row["content"] or ""
        if text != payload.expected_text:
            raise HTTPException(status_code=409, detail="当前稿件已变化，请保存后重新发起文风诊断。")
        if not text.strip():
            raise HTTPException(status_code=422, detail="正文为空，请先写入正文。")
        try:
            resolver = ModelResolver(db)
            readiness = resolver.operation_readiness("style_diagnosis")
            if not readiness.ready:
                raise ModelResolutionError("；".join(readiness.issues))
            if readiness.requires_cloud_consent and not payload.cloud_consented:
                raise HTTPException(status_code=409, detail="本次诊断使用云端模型，请先确认云端传输告知。")
            resolution = resolver.resolve("ai_style_detector", required_context_tokens=len(text) * 2 + 3500)
            model = resolution.resolved_model
            if not model.is_local and not payload.cloud_consented:
                raise HTTPException(status_code=409, detail="当前文风模型配置使用云端服务，请先确认云端传输告知。")
            def audit(response, output, provider_error=None):
                import hashlib
                from agents.envelope import AgentEnvelope, AgentRunStatus, Evidence
                from database.agent_run_audit import AgentRunAuditStore
                usage = response.usage
                AgentRunAuditStore(db).record(AgentEnvelope(
                    agent_id="ai_style_detector", capability_slot="ai_style_detection", node_name="manual_style_diagnosis",
                    prompt_version="style-diagnosis-v1", model_id=f"{model.provider_type.value}/{model.wire_model_id}",
                    model_config_id=model.model_config_id, input_packet_hash=hashlib.sha256(text.encode()).hexdigest(),
                    output=output, status=(AgentRunStatus.MODEL_ERROR if provider_error else
                                           AgentRunStatus.OK if output is not None else AgentRunStatus.SCHEMA_ERROR),
                    error_type=provider_error.error_type.value if provider_error else None,
                    error_detail=("文风模型调用失败；未收到用量，记录值为 0，不代表未产生费用。" if provider_error else
                                  None if output is not None else "文风诊断结构或原文依据校验失败。"),
                    evidence=[Evidence(source_type="chapter", source_id=chapter_id)],
                    tokens_in=usage.input_tokens, tokens_out=usage.output_tokens, cached_tokens=usage.cached_tokens,
                    cost=((model.price_input_per_1m or 0) * usage.input_tokens + (model.price_output_per_1m or 0) * usage.output_tokens) / 1_000_000,
                ))
            result = await diagnose_style(build_provider(model, request.app.state.secret_store),
                model_name=model.wire_model_id, text=text, max_output_tokens=min(model.max_output_tokens or 3000, 3000), audit=audit)
        except ModelResolutionError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ProviderError as exc:
            # 上游未返回响应时无法推算真实 token；仍保留失败记录，不把正文或凭据回显入库。
            audit(CompletionResponse(text="", model_name=model.wire_model_id), None, exc)
            raise HTTPException(status_code=502, detail="文风模型调用失败，请检查模型配置或稍后重试。") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        current = db.query_one("SELECT draft_content, content FROM chapters WHERE chapter_id = ?", (chapter_id,))
        result.update({"chapter_id": chapter_id, "model_name": model.wire_model_id,
                       "stale": current is None or (current["draft_content"] or current["content"] or "") != text})
        return result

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
