"""模型配置 API。

规格依据：第 26.1 节的 12 个接口、第 19.1 节（前端不得持有明文 Key）、
第 18.5 节（未绑定必需槽位时功能置灰）、第 23.1 节（错误处理）。

## 明文 Key 只出现在两处

1. `POST /api/providers` 与 `PUT /api/providers/{id}` 的请求体 —— 收到后
   立即 DPAPI 加密落盘，不写库、不写日志、不回传。
2. `POST /api/providers/{id}/test` 的可选临时 Key —— 用户填了但还没保存
   就想测连接。测完即弃。

**所有响应都不含明文 Key**，只有 `has_api_key` 与 `api_key_last4`
（规格第 3 章：UI 中只显示 Key 是否已配置，不显示明文）。
有一条测试扫全部响应体断言这一点。
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request

from database.connection import Database
from database.model_config_store import ModelConfigError, ModelConfigStore
from models.resolver import ModelResolutionError, ModelResolver
from providers.base import ProviderError
from providers.registry import (
    MissingApiKeyError,
    UnsupportedProviderTypeError,
    build_provider_for_test,
    run_connection_test,
)
from schemas.model_config import (
    AgentBindingRequest,
    AgentModelStatus,
    CapabilityBindingRequest,
    CapabilitySlot,
    ConnectionTestResult,
    ModelConfig,
    ModelConfigCreateRequest,
    ModelResolution,
    ProviderCreateRequest,
    ProviderUpdateRequest,
    ProviderView,
    ReadinessReport,
)
from services.secret_store import SecretStore, SecretStoreError, key_last4

logger = logging.getLogger("novel_os.api.models")


# ============================================================================
# 依赖
# ============================================================================


def _db(request: Request) -> Database:
    database = getattr(request.app.state, "db", None)
    if database is None:
        raise HTTPException(
            status_code=503,
            detail={"error": "database_not_ready", "message": "数据库尚未初始化，请稍后重试。"},
        )
    return database


def _secret_store(request: Request) -> SecretStore:
    store = getattr(request.app.state, "secret_store", None)
    if store is None:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "secret_store_not_ready",
                "message": "密钥存储尚未初始化，请稍后重试。",
            },
        )
    return store


def _store(request: Request) -> ModelConfigStore:
    return ModelConfigStore(_db(request))


def _resolver(request: Request) -> ModelResolver:
    return ModelResolver(_db(request))


def _http_transport(request: Request):
    """HTTP 传输层。

    生产环境返回 None，走真实网络。测试把 `httpx.MockTransport` 挂到
    `app.state.http_transport`，让连接测试端点也完全离线
    （规格 24.1：CI 与本地测试不得依赖真实 API Key，
    这里进一步要求不依赖网络连通性）。
    """
    return getattr(request.app.state, "http_transport", None)


def _bad_request(message: str, error: str = "invalid_request") -> HTTPException:
    """400。面向用户的错误信息必须是中文（规格 23.1）。"""
    return HTTPException(status_code=400, detail={"error": error, "message": message})


def _not_found(message: str) -> HTTPException:
    return HTTPException(status_code=404, detail={"error": "not_found", "message": message})


# ============================================================================
# 视图组装
# ============================================================================


def _provider_view(store: ModelConfigStore, db: Database, provider_id: str) -> ProviderView:
    """组装 Provider 的对外视图。绝不含明文 Key。"""
    config = store.get_provider(provider_id)
    if config is None:
        raise _not_found(f"Provider {provider_id} 不存在。")

    model_count = int(
        db.query_scalar(
            "SELECT COUNT(*) FROM model_configs WHERE provider_id = ?", (provider_id,)
        )
        or 0
    )
    latest = db.query_one(
        """
        SELECT success, tested_at FROM model_test_results
        WHERE provider_id = ? ORDER BY tested_at DESC LIMIT 1
        """,
        (provider_id,),
    )

    return ProviderView.from_config(
        config,
        model_count=model_count,
        last_test_success=bool(latest["success"]) if latest else None,
        last_tested_at=datetime.fromisoformat(latest["tested_at"]) if latest else None,
    )


# ============================================================================
# 路由
# ============================================================================


def build_models_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["models"])

    # ---------- Provider ----------

    @router.get("/providers", response_model=list[ProviderView])
    def list_providers(request: Request) -> list[ProviderView]:
        store = _store(request)
        db = _db(request)
        return [
            _provider_view(store, db, config.provider_id)
            for config in store.list_providers()
        ]

    @router.post("/providers", response_model=ProviderView, status_code=201)
    def create_provider(request: Request, payload: ProviderCreateRequest) -> ProviderView:
        store = _store(request)
        db = _db(request)
        secrets = _secret_store(request)

        api_key_ref: str | None = None
        api_key_tail: str | None = None

        # 明文 Key 在这里加密，之后本函数不再持有它。
        if payload.api_key:
            try:
                info = secrets.store_key(payload.api_key)
            except SecretStoreError as exc:
                raise _bad_request(str(exc), "secret_store_error") from exc
            api_key_ref = info.api_key_ref
            api_key_tail = info.api_key_last4

        try:
            config = store.create_provider(
                display_name=payload.display_name,
                provider_type=payload.provider_type,
                base_url=payload.base_url,
                api_key_ref=api_key_ref,
                api_key_last4=api_key_tail,
                enabled=payload.enabled,
            )
        except ModelConfigError as exc:
            # 建库失败要把刚写的密文删掉，避免留下孤儿文件。
            if api_key_ref:
                secrets.delete_key(api_key_ref)
            raise _bad_request(str(exc)) from exc

        return _provider_view(store, db, config.provider_id)

    @router.put("/providers/{provider_id}", response_model=ProviderView)
    def update_provider(
        request: Request, provider_id: str, payload: ProviderUpdateRequest
    ) -> ProviderView:
        store = _store(request)
        db = _db(request)
        secrets = _secret_store(request)

        existing = store.get_provider(provider_id)
        if existing is None:
            raise _not_found(f"Provider {provider_id} 不存在。")

        api_key_ref: str | None = None
        api_key_tail: str | None = None

        if payload.api_key:
            try:
                # 复用已有 ref，避免每次改 Key 都产生新密文文件。
                info = secrets.store_key(payload.api_key, existing_ref=existing.api_key_ref)
            except SecretStoreError as exc:
                raise _bad_request(str(exc), "secret_store_error") from exc
            api_key_ref = info.api_key_ref
            api_key_tail = info.api_key_last4

        try:
            store.update_provider(
                provider_id,
                display_name=payload.display_name,
                base_url=payload.base_url,
                api_key_ref=api_key_ref,
                api_key_last4=api_key_tail,
                clear_api_key=payload.clear_api_key,
                enabled=payload.enabled,
            )
        except ModelConfigError as exc:
            raise _bad_request(str(exc)) from exc

        # 清除 Key 时把密文文件一并删掉。
        if payload.clear_api_key and existing.api_key_ref:
            secrets.delete_key(existing.api_key_ref)

        return _provider_view(store, db, provider_id)

    @router.delete("/providers/{provider_id}", status_code=200)
    def delete_provider(request: Request, provider_id: str) -> dict:
        store = _store(request)
        secrets = _secret_store(request)

        try:
            removed_ref = store.delete_provider(provider_id)
        except ModelConfigError as exc:
            raise _not_found(str(exc)) from exc

        if removed_ref:
            secrets.delete_key(removed_ref)

        return {
            "deleted": True,
            "message": "Provider 已删除，其下的模型配置也已一并移除。"
            "受影响的能力槽位已变为未绑定状态，相关功能会被阻断直到重新配置。",
        }

    @router.post("/providers/{provider_id}/test", response_model=ConnectionTestResult)
    async def test_provider(
        request: Request,
        provider_id: str,
        model_config_id: str | None = None,
        api_key: str | None = None,
    ) -> ConnectionTestResult:
        """连接测试（规格 26.1、25.1.1 第 4 条）。

        必须真发一次 `POST /v1/messages` 并断言返回体里有 content，
        不能只探测主机可达。

        `api_key` 是可选的临时 Key：用户填了但还没保存就想测。
        """
        store = _store(request)
        db = _db(request)
        secrets = _secret_store(request)

        config = store.get_provider(provider_id)
        if config is None:
            raise _not_found(f"Provider {provider_id} 不存在。")

        # 选一个模型来测。没指定就取该 Provider 下第一个启用的。
        if model_config_id is None:
            row = db.query_one(
                """
                SELECT model_config_id FROM model_configs
                WHERE provider_id = ? AND enabled = 1 ORDER BY created_at LIMIT 1
                """,
                (provider_id,),
            )
            if row is None:
                raise _bad_request(
                    "该 Provider 下没有启用的模型配置，无法做连接测试。"
                    "请先添加至少一个模型配置。",
                    "no_model_config",
                )
            model_config_id = row["model_config_id"]

        model = store.get_model_config(model_config_id)
        if model is None:
            raise _not_found(f"模型配置 {model_config_id} 不存在。")

        # 取 Key：临时 Key 优先，其次解密已存的。
        effective_key = api_key
        if not effective_key:
            if not config.api_key_ref:
                raise _bad_request(
                    "该 Provider 尚未配置 API Key，无法做连接测试。", "missing_api_key"
                )
            try:
                effective_key = secrets.load_key(config.api_key_ref)
            except SecretStoreError as exc:
                raise _bad_request(str(exc), "secret_store_error") from exc

        request_url: str | None = None
        try:
            provider = build_provider_for_test(
                provider_type=config.provider_type,
                base_url=config.base_url,
                api_key=effective_key,
                transport=_http_transport(request),
            )
            result = await run_connection_test(provider, model.model_name)
            request_url = result.get("request_url")

            store.record_test_result(
                provider_id=provider_id,
                model_config_id=model_config_id,
                success=True,
                latency_ms=result.get("latency_ms"),
                request_url=request_url,
            )
            return ConnectionTestResult(
                success=True,
                provider_id=provider_id,
                model_config_id=model_config_id,
                latency_ms=result.get("latency_ms"),
                request_url=request_url,
                message=f"连接成功，延迟 {result.get('latency_ms')} 毫秒。",
                tested_at=datetime.now(timezone.utc),
            )

        except (ProviderError, UnsupportedProviderTypeError, MissingApiKeyError) as exc:
            # 测试失败不抛 HTTP 错误：前端要展示失败原因，
            # 而不是拿到一个 500。
            error_type = getattr(exc, "error_type", None)
            request_url = getattr(exc, "request_url", None) or request_url
            http_status = getattr(exc, "status_code", None)
            message = str(exc)

            store.record_test_result(
                provider_id=provider_id,
                model_config_id=model_config_id,
                success=False,
                request_url=request_url,
                http_status=http_status,
                error_type=error_type.value if error_type is not None else type(exc).__name__,
                error_detail=message,
            )
            return ConnectionTestResult(
                success=False,
                provider_id=provider_id,
                model_config_id=model_config_id,
                request_url=request_url,
                http_status=http_status,
                error_type=error_type.value if error_type is not None else type(exc).__name__,
                message=message,
                tested_at=datetime.now(timezone.utc),
            )

    # ---------- 模型配置 ----------

    @router.get("/models", response_model=list[ModelConfig])
    def list_models(request: Request, provider_id: str | None = None) -> list[ModelConfig]:
        return _store(request).list_model_configs(provider_id=provider_id)

    @router.post("/models", response_model=ModelConfig, status_code=201)
    def create_model(request: Request, payload: ModelConfigCreateRequest) -> ModelConfig:
        try:
            return _store(request).create_model_config(
                provider_id=payload.provider_id,
                model_name=payload.model_name,
                display_name=payload.display_name,
                context_window=payload.context_window,
                max_output_tokens=payload.max_output_tokens,
                supports_structured=payload.supports_structured,
                supports_streaming=payload.supports_streaming,
                supports_embedding=payload.supports_embedding,
                embedding_dimensions=payload.embedding_dimensions,
                price_input_per_1m=payload.price_input_per_1m,
                price_output_per_1m=payload.price_output_per_1m,
                enabled=payload.enabled,
            )
        except ModelConfigError as exc:
            raise _bad_request(str(exc)) from exc

    # ---------- 能力槽位绑定 ----------

    @router.get("/capability-bindings")
    def list_capability_bindings(request: Request) -> list[dict]:
        from database.repositories import AgentRepository

        return AgentRepository(_db(request)).list_capability_bindings()

    @router.put("/capability-bindings/{slot}")
    def bind_capability(
        request: Request, slot: CapabilitySlot, payload: CapabilityBindingRequest
    ) -> dict:
        try:
            _store(request).bind_capability_slot(
                slot,
                model_config_id=payload.model_config_id,
                context_budget=payload.context_budget,
            )
        except ModelConfigError as exc:
            raise _bad_request(str(exc)) from exc

        if payload.model_config_id is None:
            message = (
                f"能力槽位 {slot.value} 已解除绑定。"
                "依赖该槽位的功能会被阻断，直到重新绑定模型。"
            )
        else:
            message = f"能力槽位 {slot.value} 已绑定到指定模型。"

        return {"slot": slot.value, "bound": payload.model_config_id is not None, "message": message}

    # ---------- Agent ----------

    @router.get("/agents", response_model=list[AgentModelStatus])
    def list_agents(request: Request) -> list[AgentModelStatus]:
        """列出全部 Agent 及其模型解析结果（规格 26.1）。

        单个 Agent 未绑定不会让整个接口失败——错误放在各自的 `error` 字段里。
        这个接口的用途正是让用户看到「哪些没配好」。
        """
        return _resolver(request).list_agent_status()

    @router.put("/agents/{agent_id}/binding")
    def bind_agent(request: Request, agent_id: str, payload: AgentBindingRequest) -> dict:
        try:
            _store(request).bind_agent_model(
                agent_id, model_config_id=payload.model_config_id
            )
        except ModelConfigError as exc:
            raise _bad_request(str(exc)) from exc

        if payload.model_config_id is None:
            message = f"Agent {agent_id} 的模型覆盖已清除，将回落到所属能力槽位的绑定。"
        else:
            message = f"Agent {agent_id} 已绑定到指定模型，优先于能力槽位。"

        return {
            "agent_id": agent_id,
            "bound": payload.model_config_id is not None,
            "message": message,
        }

    @router.get("/agents/{agent_id}/resolution", response_model=ModelResolution)
    def resolve_agent(request: Request, agent_id: str, job_id: str | None = None) -> ModelResolution:
        """解析单个 Agent 实际会用的模型，以及是哪一级定的。

        UI 用它回答「为什么这个 Agent 用了这个模型」。
        """
        try:
            return _resolver(request).resolve(agent_id, job_id=job_id)
        except ModelResolutionError as exc:
            raise HTTPException(
                status_code=409,
                detail={"error": "model_not_resolvable", "message": exc.message},
            ) from exc

    # ---------- 就绪状态 ----------

    @router.get("/readiness", response_model=ReadinessReport)
    def readiness(request: Request) -> ReadinessReport:
        """哪些功能因未绑定模型而不可用（规格 26.1、18.5）。

        UI 用它决定按钮置灰。
        """
        return _resolver(request).get_readiness()

    return router
