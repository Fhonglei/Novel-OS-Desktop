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
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Query, Request

from database.connection import Database
from database.model_config_store import ModelConfigError, ModelConfigStore
from models.resolver import ModelResolutionError, ModelResolver
from providers.base import (
    LOCAL_PLACEHOLDER_KEY,
    ProviderError,
    is_loopback_base_url,
)
from providers.model_discovery import fetch_model_list
from providers.registry import (
    MissingApiKeyError,
    UnsupportedProbeError,
    UnsupportedProviderTypeError,
    build_provider_for_test,
    run_connection_test,
)
from schemas.model_config import (
    AgentBindingRequest,
    AgentLimitsRequest,
    AgentLimitsView,
    AgentModelStatus,
    CapabilityBindingRequest,
    CapabilitySlot,
    ConnectionTestRequest,
    ConnectionTestResult,
    DiscoveredModel,
    FallbackCandidateView,
    FallbackCreateRequest,
    FallbackMoveRequest,
    ModelConfig,
    ModelConfigCreateRequest,
    ModelConfigUpdateRequest,
    ModelDiscoveryResult,
    ModelResolution,
    OperationReadiness,
    ProviderCreateRequest,
    ProviderUpdateRequest,
    ProviderView,
    ReadinessReport,
    SlotFallbackView,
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


def _safe_request_path(request_url: str | None) -> str | None:
    """只返回协议路径，不向前端或审计记录暴露主机、查询参数或凭据。"""
    if not request_url:
        return None
    return urlsplit(request_url).path or None


def _provider_protocol(provider_type: str, probe: str = "chat") -> str:
    """这次测试实际走的协议。

    `probe` 要参与判断，否则 embedding 探针会报出
    `protocol="chat/completions"` 而 `request_url="/v1/embeddings"` ——
    同一个响应里两个字段互相打脸。排错时这种自相矛盾比缺字段更费时间：
    它会让人以为探针发错了，转头去查一个并不存在的问题。
    """
    if probe == "embed":
        return "embeddings"
    if provider_type == "anthropic":
        return "messages"
    return "chat/completions"


def _infer_probe(model: ModelConfig | None) -> str:
    """按模型配置推断该发哪种探测请求。

    判据是用户自己勾的 `supports_embedding`。

    ## 为什么用这个 flag 而不是能力绑定

    两者都能表达「这是个 embedding 模型」，但 flag **更早可得**：绑到
    embedding 槽位本身就要求 `supports_embedding = True`（见
    `ModelConfigStore.bind_capability_slot`），所以 flag 涵盖了已绑定的情况，
    还多覆盖一段空窗 —— 用户新加一条 embedding 模型配置、还没绑槽位就点
    「测试」。那一刻按绑定推断只能得出 `chat`，然后报一个与真实原因无关的错。

    ## 为什么要推断而不是让前端传

    前端可以传（`ConnectionTestRequest.probe`），但不能**只**靠它：
    「测试」按钮在模型设置页有好几个入口，任何一个忘了带这个参数，
    embedding 模型就会被拿聊天请求去测。默认值放服务端，前端只在要覆盖时传。

    没有已保存配置可查时（`wire_model_id` 那条路径）回落到 `chat`：
    那时确实无从判断，而绝大多数模型是对话模型。这不是静默降级 ——
    用户可以显式传 `probe`。
    """
    if model is None:
        return "chat"
    return "embed" if model.supports_embedding else "chat"


def _success_message(result: dict) -> str:
    """连接测试成功的文案。

    embedding 结果里带 `dimensions`，要摆出来：换 embedding 模型时维度变了
    必须重建索引，用户在这里当场看到维度，就知道这次换模型要不要重建，
    而不是等到检索命不中才发现。
    """
    latency = result.get("latency_ms")
    dimensions = result.get("dimensions")
    if dimensions:
        return (
            f"连接成功，延迟 {latency} 毫秒，返回 {dimensions} 维向量。"
            "更换 embedding 模型后需要重建向量索引。"
        )
    return f"连接成功，延迟 {latency} 毫秒。"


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

    model_count = store.count_model_configs(provider_id)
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
        payload: ConnectionTestRequest | None = None,
        model_config_id: str | None = None,
        api_key: str | None = None,
    ) -> ConnectionTestResult:
        """连接测试（规格 26.1、25.1.1 第 4 条）。

        必须真发一次最小请求并断言返回体里有内容，不能只探测主机可达。

        ## 两种指定被测模型的方式

        - `model_config_id`：测一条已保存的模型配置。
        - `wire_model_id`：直接测一个模型 ID，**不要求先保存配置**。
          用户刚从「获取模型列表」里选中一个想立刻验证时走这条路——
          先保存再测意味着他必须先把一个还没验证的配置写进库里。

        两者都可以放在 JSON body 里，也可以用查询参数（保留兼容）。
        body 优先。

        `api_key` 是可选的临时 Key：用户填了但还没保存就想测。
        """
        store = _store(request)
        secrets = _secret_store(request)

        config = store.get_provider(provider_id)
        if config is None:
            raise _not_found(f"Provider {provider_id} 不存在。")

        # body 优先于查询参数。
        body_model_config_id = payload.model_config_id if payload else None
        body_wire_model_id = payload.wire_model_id if payload else None
        body_api_key = payload.api_key if payload else None
        effective_config_id = body_model_config_id or model_config_id
        wire_model_id = body_wire_model_id
        api_key = body_api_key or api_key
        probe = payload.probe if payload else None

        # 必须明确测哪个模型。
        #
        # 原先缺省时会「取该 Provider 下第一个启用的模型配置」，那是本项目
        # 503 误诊链条的一环：前端从不传这个参数，于是用户根本不知道测的是
        # 哪个模型 —— 测试通过不代表他要用的那个模型能用，
        # 而一个 Key 下配了多个模型时更是如此。
        if effective_config_id is None and not wire_model_id:
            enabled = store.list_enabled_model_configs(provider_id)
            if not enabled:
                raise _bad_request(
                    "请指定要测试的模型：给出 wire_model_id，"
                    "或先添加一条模型配置再用 model_config_id 指定。",
                    "no_model_config",
                )
            raise _bad_request(
                "请指定要测试的模型。该 Provider 下有 "
                f"{len(enabled)} 个启用的模型，连接测试必须明确测哪一个 —— "
                "否则「测试通过」不代表你要用的那个模型可用。",
                "model_config_id_required",
            )

        model: ModelConfig | None = None
        if effective_config_id is not None:
            model = store.get_model_config(effective_config_id)
            if model is None:
                raise _not_found(f"模型配置 {effective_config_id} 不存在。")
            if model.provider_id != provider_id:
                raise _bad_request(
                    f"模型配置 {effective_config_id} 不属于 Provider {provider_id}，"
                    "无法用它做连接测试。",
                    "model_config_provider_mismatch",
                )
            # 用 wire_model_id，与实际生成走的是同一个值（迁移 013）。
            # 连接测试与生成必须共用同一条模型解析路径，否则会出现
            # 「测试通过但生成用了另一个模型」。
            wire_model_id = model.wire_model_id

        model_config_id = effective_config_id

        if probe is None:
            probe = _infer_probe(model)

        # 取 Key：临时 Key 优先，其次解密已存的。
        effective_key = api_key
        if not effective_key:
            if config.api_key_ref:
                try:
                    effective_key = secrets.load_key(config.api_key_ref)
                except SecretStoreError as exc:
                    raise _bad_request(str(exc), "secret_store_error") from exc
            elif is_loopback_base_url(config.base_url):
                # 本机无鉴权端点（Ollama / llama.cpp / LM Studio 之类）。
                # 与 `build_provider()` 同一条判据：看**地址需不需要凭据**，
                # 而不是看用户填没填。原先这里无条件拦，用户只能编一个假 Key
                # 才能过 —— 那既是个得靠谣传才知道的偏方，也会在 UI 上留下一个
                # 看起来像真凭据的 `has_api_key: true`。
                effective_key = LOCAL_PLACEHOLDER_KEY
            else:
                raise _bad_request(
                    "该 Provider 尚未配置 API Key，无法做连接测试。"
                    "本机地址（127.0.0.1 / localhost）的无鉴权服务可以留空。",
                    "missing_api_key",
                )

        request_url: str | None = None
        try:
            provider = build_provider_for_test(
                provider_type=config.provider_type,
                base_url=config.base_url,
                api_key=effective_key,
                transport=_http_transport(request),
                extra_body=model.extra_body if model else None,
                probe_model=model,
            )
            result = await run_connection_test(provider, wire_model_id, probe=probe)
            request_url = result.get("request_url")
            request_path = _safe_request_path(request_url)

            test_id = store.record_test_result(
                provider_id=provider_id,
                model_config_id=model_config_id,
                success=True,
                latency_ms=result.get("latency_ms"),
                request_url=request_url,
            )
            return ConnectionTestResult(
                success=True,
                test_id=test_id,
                provider_id=provider_id,
                model_config_id=model_config_id,
                latency_ms=result.get("latency_ms"),
                request_url=request_path,
                protocol=_provider_protocol(config.provider_type.value, probe),
                message=_success_message(result),
                tested_at=datetime.now(timezone.utc),
            )

        except (
            ProviderError,
            UnsupportedProviderTypeError,
            MissingApiKeyError,
            UnsupportedProbeError,
        ) as exc:
            # 测试失败不抛 HTTP 错误：前端要展示失败原因，
            # 而不是拿到一个 500。
            error_type = getattr(exc, "error_type", None)
            request_url = getattr(exc, "request_url", None) or request_url
            request_path = _safe_request_path(request_url)
            http_status = getattr(exc, "status_code", None)
            message = getattr(exc, "message", str(exc))

            test_id = store.record_test_result(
                provider_id=provider_id,
                model_config_id=model_config_id,
                success=False,
                request_url=request_path,
                http_status=http_status,
                error_type=error_type.value if error_type is not None else type(exc).__name__,
                error_detail=message,
            )
            return ConnectionTestResult(
                success=False,
                test_id=test_id,
                provider_id=provider_id,
                model_config_id=model_config_id,
                request_url=request_path,
                http_status=http_status,
                error_type=error_type.value if error_type is not None else type(exc).__name__,
                protocol=_provider_protocol(config.provider_type.value, probe),
                message=message,
                tested_at=datetime.now(timezone.utc),
            )

    # ---------- 模型发现 ----------

    def _discovered_view(
        store: ModelConfigStore, provider_id: str, entries: list[tuple[str, str | None]]
    ) -> list[DiscoveredModel]:
        """把 (wire_id, owned_by) 列表转成对外视图，标出哪些已配置过。"""
        configured = store.configured_wire_ids(provider_id)
        return [
            DiscoveredModel(
                wire_model_id=wire,
                owned_by=owned_by,
                raw_index=index,
                already_configured=wire in configured,
            )
            for index, (wire, owned_by) in enumerate(entries)
        ]

    @router.post(
        "/providers/{provider_id}/models/discover",
        response_model=ModelDiscoveryResult,
    )
    async def discover_models(
        request: Request, provider_id: str, api_key: str | None = None
    ) -> ModelDiscoveryResult:
        """拉取该 Provider 上游真实可用的模型 ID 列表。

        这是本轮重构的核心新能力：用户不必再手输 wire ID。手输是本项目
        503 故障的直接原因 —— 用户填了人类可读的显示名，中转站按字面值
        找不到渠道。

        `api_key` 是可选的临时 Key：用户填了但还没保存就想拉列表。

        **失败返回 200 + success=false**，与连接测试同一套呈现方式：
        前端要展示失败原因并保留手动输入通道，而不是拿到一个 500。
        """
        store = _store(request)
        secrets = _secret_store(request)

        config = store.get_provider(provider_id)
        if config is None:
            raise _not_found(f"Provider {provider_id} 不存在。")

        # 本地配置缺失仍返回 400（规格 23.1：给出具体的中文原因）。
        effective_key = api_key
        if not effective_key:
            if config.api_key_ref:
                try:
                    effective_key = secrets.load_key(config.api_key_ref)
                except SecretStoreError as exc:
                    raise _bad_request(str(exc), "secret_store_error") from exc
            elif is_loopback_base_url(config.base_url):
                # 与连接测试同一条判据。这里也必须放宽，否则本机端点只剩
                # 手输 wire ID 一条路 —— 而手输是本项目 503 故障的直接原因，
                # 恰恰是「获取模型列表」要消掉的那个风险。
                effective_key = LOCAL_PLACEHOLDER_KEY
            else:
                raise _bad_request(
                    "该 Provider 尚未配置 API Key，无法拉取模型列表。"
                    "请先填写 API Key，或手动输入模型 ID。"
                    "本机地址（127.0.0.1 / localhost）的无鉴权服务可以留空。",
                    "missing_api_key",
                )

        protocol = _provider_protocol(config.provider_type.value)
        try:
            entries, request_url = await fetch_model_list(
                provider_type=config.provider_type.value,
                base_url=config.base_url,
                api_key=effective_key,
                transport=_http_transport(request),
            )
        except ProviderError as exc:
            # 拉取失败不阻断手动输入通道，但必须给出中文原因。
            return ModelDiscoveryResult(
                success=False,
                provider_id=provider_id,
                request_url=_safe_request_path(exc.request_url),
                http_status=exc.status_code,
                error_type=exc.error_type.value,
                protocol=protocol,
                message=exc.message,
                fetched_at=datetime.now(timezone.utc),
            )

        store.replace_model_listings(provider_id, entries)

        return ModelDiscoveryResult(
            success=True,
            provider_id=provider_id,
            models=_discovered_view(store, provider_id, entries),
            request_url=_safe_request_path(request_url),
            protocol=protocol,
            message=f"已拉取到 {len(entries)} 个可用模型。请从列表中选择要使用的模型。",
            fetched_at=datetime.now(timezone.utc),
        )

    @router.get(
        "/providers/{provider_id}/models/discovered",
        response_model=list[DiscoveredModel],
    )
    def list_discovered_models(request: Request, provider_id: str) -> list[DiscoveredModel]:
        """读上次拉取的模型列表缓存。纯读库，不发网络请求。

        UI 重开设置面板时用它，避免每次都真发一次上游请求（可能计费或限流）。
        """
        store = _store(request)
        if store.get_provider(provider_id) is None:
            raise _not_found(f"Provider {provider_id} 不存在。")

        cached = store.list_model_listings(provider_id)
        return _discovered_view(
            store, provider_id, [(row["wire_model_id"], row["owned_by"]) for row in cached]
        )

    # ---------- 模型配置 ----------

    @router.get("/models", response_model=list[ModelConfig])
    def list_models(request: Request, provider_id: str | None = None) -> list[ModelConfig]:
        return _store(request).list_model_configs(provider_id=provider_id)

    @router.post("/models", response_model=ModelConfig, status_code=201)
    def create_model(request: Request, payload: ModelConfigCreateRequest) -> ModelConfig:
        # wire_model_id 是唯一真相；model_name 只是它的历史副本，
        # display_name 缺省也回落到 wire ID（迁移 013）。
        try:
            wire, model_name, display_name = payload.resolved_names()
        except ValueError as exc:
            raise _bad_request(str(exc)) from exc

        try:
            return _store(request).create_model_config(
                provider_id=payload.provider_id,
                model_name=model_name,
                wire_model_id=wire,
                discovered_from=payload.discovered_from,
                display_name=display_name,
                context_window=payload.context_window,
                max_output_tokens=payload.max_output_tokens,
                supports_structured=payload.supports_structured,
                supports_streaming=payload.supports_streaming,
                supports_embedding=payload.supports_embedding,
                embedding_dimensions=payload.embedding_dimensions,
                price_input_per_1m=payload.price_input_per_1m,
                price_output_per_1m=payload.price_output_per_1m,
                enabled=payload.enabled,
                extra_body=payload.extra_body,
                structured_output_mode=payload.structured_output_mode,
                completion_transport=payload.completion_transport,
            )
        except ModelConfigError as exc:
            raise _bad_request(str(exc)) from exc

    @router.patch("/models/{model_config_id}", response_model=ModelConfig)
    def update_model(
        request: Request, model_config_id: str, payload: ModelConfigUpdateRequest
    ) -> ModelConfig:
        """改模型配置。

        「一个 Key 下多个模型独立启停」靠这里的 `enabled` 实现——
        013 之前没有任何改/删模型配置的路由，用户加错了只能删掉整个 Provider。
        """
        # 只把用户显式给的字段传下去：全字段可选，None 表示不改。
        changes = payload.model_dump(exclude_unset=True)
        if not changes:
            raise _bad_request("请求体里没有任何要修改的字段。")

        try:
            updated, dimension_change = _store(request).update_model_config(
                model_config_id, **changes
            )
        except ModelConfigError as exc:
            raise _bad_request(str(exc)) from exc

        if dimension_change is not None:
            # embedding 维度变了必须重建向量索引（规格 3.4），已排队，
            # 这里只记日志，不阻断响应。
            logger.warning(
                "模型配置 %s 的 embedding 维度由 %s 变为 %s，已排入 %s 个索引重建任务",
                model_config_id,
                dimension_change.old_dimensions,
                dimension_change.new_dimensions,
                dimension_change.rebuild_tasks_enqueued,
            )

        return updated

    @router.delete("/models/{model_config_id}", status_code=200)
    def delete_model(request: Request, model_config_id: str) -> dict:
        """删模型配置。

        级联影响由 001 的外键定义：`capability_bindings.model_config_id`
        置 NULL（槽位变未绑定并阻断相关功能，不静默回退），
        `agent_model_bindings` 随之删除，历史运行记录保留。
        """
        try:
            _store(request).delete_model_config(model_config_id)
        except ModelConfigError as exc:
            raise _not_found(str(exc)) from exc

        return {
            "deleted": True,
            "message": "模型配置已删除。绑定到它的能力槽位已变为未绑定状态，"
            "相关功能会被阻断直到重新绑定。",
        }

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

    # ---------- 备用候选（迁移 015） ----------

    def _slot_fallbacks(request: Request, slot: CapabilitySlot) -> SlotFallbackView:
        """组装一个槽位的备用配置全貌。

        空结果分三种，各说各的话：主模型没绑、没登记候选、候选全被停用。
        三者的下一步动作完全不同，混成一句「没有可用备用」等于没说。
        """
        store = _store(request)
        rows = store.list_fallbacks(slot)
        primary_id = _db(request).query_scalar(
            "SELECT model_config_id FROM capability_bindings WHERE capability_slot = ?",
            (slot.value,),
        )
        primary_wire: str | None = None
        if primary_id:
            primary = store.get_model_config(str(primary_id))
            primary_wire = primary.wire_model_id if primary is not None else None

        candidates = [
            FallbackCandidateView(
                fallback_id=row["fallback_id"],
                capability_slot=slot,
                model_config_id=row["model_config_id"],
                wire_model_id=row["wire_model_id"],
                display_name=row.get("display_name"),
                provider_id=row["provider_id"],
                provider_display_name=row["provider_display_name"],
                priority=int(row["priority"]),
                enabled=bool(row["enabled"]),
                note=row.get("note"),
            )
            for row in rows
        ]
        usable = sum(1 for item in candidates if item.enabled)

        if primary_id is None:
            message = (
                f"槽位 {slot.value} 还没有绑定主模型。"
                "先在「任务分配」里绑定主模型，再登记备用候选。"
            )
        elif not candidates:
            message = (
                "还没有登记备用候选。登记之后，主模型调用失败时会问你要不要"
                "改用其中一个重试本节点——不会自动切换。"
            )
        elif usable == 0:
            message = (
                f"登记了 {len(candidates)} 个候选，但全都被停用了。"
                "调用失败时没有可选的候选。"
            )
        else:
            message = (
                f"{usable} 个候选可用。主模型调用失败时会问你要不要改用它们重试，"
                "不会自动切换。"
            )

        return SlotFallbackView(
            capability_slot=slot,
            primary_model_config_id=str(primary_id) if primary_id else None,
            primary_wire_model_id=primary_wire,
            candidates=candidates,
            usable_count=usable,
            message=message,
        )

    @router.get("/capability-bindings/{slot}/fallbacks", response_model=SlotFallbackView)
    def list_slot_fallbacks(request: Request, slot: CapabilitySlot) -> SlotFallbackView:
        """某槽位的备用候选。

        **不是自动降级链。** 候选不参与模型解析（`ModelResolver` 一行不改），
        只在主模型调用失败时由界面弹确认，用户点了才换，并在 `agent_runs`
        记下实际用的模型。理由见迁移 015 的文件头。
        """
        return _slot_fallbacks(request, slot)

    @router.post(
        "/capability-bindings/{slot}/fallbacks",
        response_model=SlotFallbackView,
        status_code=201,
    )
    def add_slot_fallback(
        request: Request, slot: CapabilitySlot, payload: FallbackCreateRequest
    ) -> SlotFallbackView:
        try:
            _store(request).add_fallback(
                slot, model_config_id=payload.model_config_id, note=payload.note,
            )
        except ModelConfigError as exc:
            raise _bad_request(str(exc)) from exc
        return _slot_fallbacks(request, slot)

    @router.patch("/fallbacks/{fallback_id}", response_model=SlotFallbackView)
    def move_slot_fallback(
        request: Request, fallback_id: str, payload: FallbackMoveRequest
    ) -> SlotFallbackView:
        """改优先级。路径不带 slot：fallback_id 已唯一确定它属于哪个槽位。"""
        try:
            slot = _store(request).move_fallback(fallback_id, payload.priority)
        except ModelConfigError as exc:
            raise _not_found(str(exc)) from exc
        return _slot_fallbacks(request, slot)

    @router.delete("/fallbacks/{fallback_id}", response_model=SlotFallbackView)
    def remove_slot_fallback(request: Request, fallback_id: str) -> SlotFallbackView:
        try:
            slot = _store(request).remove_fallback(fallback_id)
        except ModelConfigError as exc:
            raise _not_found(str(exc)) from exc
        return _slot_fallbacks(request, slot)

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

    @router.patch("/agents/{agent_id}/limits", response_model=AgentLimitsView)
    def update_agent_limits(
        request: Request, agent_id: str, payload: AgentLimitsRequest
    ) -> AgentLimitsView:
        """改单个 Agent 的成本上限与总尝试次数（规格 3.3）。

        这两列此前有列无接口：`max_cost` 对全部 Agent 恒为 NULL，成本闸门
        永远不可能触发。加这条路径不是为了多一个开关，是为了让那道闸门
        真的能被用上。
        """
        try:
            current = _store(request).update_agent_limits(
                agent_id,
                max_cost=payload.max_cost,
                max_retries=payload.max_retries,
                clear_max_cost=payload.clear_max_cost,
            )
        except ModelConfigError as exc:
            raise _bad_request(str(exc)) from exc

        cost = current["max_cost"]
        if cost is None:
            cost_text = "未设成本上限"
        else:
            cost_text = f"单次成本上限 {cost}"
        return AgentLimitsView(
            agent_id=agent_id,
            max_cost=cost,  # type: ignore[arg-type]
            max_retries=int(current["max_retries"] or 3),
            message=(
                f"Agent {agent_id} 已更新：{cost_text}，"
                f"总尝试次数 {current['max_retries']}。"
                "成本上限需要模型配置里填了输入与输出单价才会生效。"
            ),
        )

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

    @router.get("/readiness/operations/{operation}", response_model=OperationReadiness)
    def operation_readiness(
        request: Request, operation: str, specialist_checks: str = "",
        revision_max_rounds: int = Query(default=3, ge=0, le=10),
        job_id: str | None = None,
    ) -> OperationReadiness:
        try:
            return _resolver(request).operation_readiness(
                operation, specialist_checks=[x for x in specialist_checks.split(",") if x],
                revision_max_rounds=revision_max_rounds, job_id=job_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail={
                "error": "invalid_operation", "message": str(exc),
            }) from exc

    @router.get("/readiness", response_model=ReadinessReport)
    def readiness(request: Request) -> ReadinessReport:
        """哪些功能因未绑定模型而不可用（规格 26.1、18.5）。

        UI 用它决定按钮置灰。
        """
        return _resolver(request).get_readiness()

    return router
