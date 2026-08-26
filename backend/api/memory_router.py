"""记忆系统接口（模型中心的「记忆系统」页）。

    GET  /api/memory/status           记忆系统状态
    PUT  /api/memory/embedding        绑定 / 解绑 embedding 槽位
    POST /api/memory/embedding/test   实测一次 embedding 调用

## 为什么绑定不走既有的 `PUT /api/capability-bindings/{slot}`

那个接口是通用的槽位绑定，不校验「这个模型是不是 embedding 模型」。
把聊天模型绑到 embedding 槽位在那条路径上会成功，然后在几十章之后表现为
「语义检索什么都查不到」。本路由的 `PUT` 多一层硬校验（见
`MemoryService.bind`）。通用接口保留不动，两者都能用，但 UI 走这条。
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request

from database.connection import Database
from providers.base import ProviderError
from schemas.memory import (
    EmbeddingBindRequest,
    EmbeddingTestResult,
    MemorySystemStatus,
)
from services.memory_service import MemoryConfigError, MemoryService

logger = logging.getLogger("novel_os.api.memory")


def _db(request: Request) -> Database:
    database = getattr(request.app.state, "db", None)
    if database is None:
        raise HTTPException(
            status_code=503,
            detail={"error": "database_not_ready", "message": "数据库尚未初始化，请稍后重试。"},
        )
    return database


def _service(request: Request) -> MemoryService:
    paths = getattr(request.app.state, "runtime_paths", None)
    if paths is None:
        raise HTTPException(
            status_code=503,
            detail={"error": "paths_not_ready", "message": "运行目录尚未初始化，请稍后重试。"},
        )
    return MemoryService(_db(request), indexes_dir=paths.indexes_dir)


def build_memory_router() -> APIRouter:
    router = APIRouter(prefix="/api/memory", tags=["memory"])

    @router.get("/status", response_model=MemorySystemStatus)
    def get_status(request: Request) -> MemorySystemStatus:
        """记忆系统状态。

        未绑定 embedding 时不返回错误：这是可选槽位的**预期状态**，
        响应里的 `degraded_reason` 会说明语义检索不可用但写作不受阻塞。
        """
        return _service(request).status()

    @router.put("/embedding", response_model=MemorySystemStatus)
    def bind_embedding(
        request: Request, payload: EmbeddingBindRequest
    ) -> MemorySystemStatus:
        """绑定或解绑 embedding 槽位。`model_config_id` 为 null 表示解绑。"""
        service = _service(request)
        try:
            service.bind(payload.model_config_id)
        except MemoryConfigError as exc:
            raise HTTPException(
                status_code=409, detail={"error": "invalid_binding", "message": str(exc)}
            ) from exc
        return service.status()

    @router.post("/embedding/test", response_model=EmbeddingTestResult)
    async def test_embedding(request: Request) -> EmbeddingTestResult:
        """实测一次 embedding 调用。

        规格 25.1.1 第 4 条：不能只探测主机可达，必须真发一次最小请求并断言
        响应有内容。所以这里发一段短中文，并把**实测到的维度**返回——
        它与用户在配置里填的维度不一致时，界面要提示改配置，否则一致性校验
        永远是错的。

        失败时返回 200 + success=false，与连接测试同一套呈现方式：
        前端要展示失败原因，而不是拿到一个 500。
        """
        service = _service(request)
        status = service.status()
        tested_at = datetime.now(timezone.utc).isoformat()

        if status.embedding_model is None:
            return EmbeddingTestResult(
                success=False,
                message="还没有绑定 embedding 模型，无法测试。请先选一个模型。",
                tested_at=tested_at,
            )

        model = status.embedding_model
        secret_store = getattr(request.app.state, "secret_store", None)

        from services.embedding_provider import ResolvedEmbedding

        embedding = ResolvedEmbedding(_db(request), secret_store=secret_store)
        resolution = embedding.resolution()
        if resolution is None:
            return EmbeddingTestResult(
                success=False,
                model_config_id=model.model_config_id,
                wire_model_id=model.wire_model_id,
                message="向量检索能力未绑定模型，无法测试。",
                tested_at=tested_at,
            )

        from providers.registry import build_provider

        started = time.perf_counter()
        try:
            provider = build_provider(resolution.resolved_model, secret_store)
            # 一段短中文。用中文而不是 "hello"：本项目的实际输入是中文正文，
            # 有些上游对 CJK 的分词上限与英文不同，用英文测通了不代表中文能用。
            vectors = await provider.embed(
                ["测试向量生成。"], model_name=model.wire_model_id
            )
        except ProviderError as exc:
            return EmbeddingTestResult(
                success=False,
                model_config_id=model.model_config_id,
                wire_model_id=model.wire_model_id,
                configured_dimensions=model.embedding_dimensions,
                latency_ms=int((time.perf_counter() - started) * 1000),
                request_url=exc.request_url,
                error_type=exc.error_type.value if exc.error_type else None,
                message=str(exc),
                tested_at=tested_at,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("embedding 测试失败：%s", exc)
            return EmbeddingTestResult(
                success=False,
                model_config_id=model.model_config_id,
                wire_model_id=model.wire_model_id,
                configured_dimensions=model.embedding_dimensions,
                latency_ms=int((time.perf_counter() - started) * 1000),
                message=f"embedding 测试失败：{exc}",
                tested_at=tested_at,
            )

        latency_ms = int((time.perf_counter() - started) * 1000)

        if not vectors or not vectors[0]:
            return EmbeddingTestResult(
                success=False,
                model_config_id=model.model_config_id,
                wire_model_id=model.wire_model_id,
                configured_dimensions=model.embedding_dimensions,
                latency_ms=latency_ms,
                message="上游返回了空向量。这个模型可能不是 embedding 模型，"
                        "或者渠道配置有误。",
                tested_at=tested_at,
            )

        actual = len(vectors[0])
        configured = model.embedding_dimensions
        matches = None if configured is None else actual == configured

        if matches is False:
            message = (
                f"调用成功，实测 {actual} 维，但模型配置里填的是 {configured} 维。"
                "请把配置改成实测值，否则索引一致性校验会一直报需要重建。"
            )
        elif configured is None:
            message = (
                f"调用成功，实测 {actual} 维。"
                "模型配置里还没填维度，建议填上实测值。"
            )
        else:
            message = f"调用成功，{actual} 维，与配置一致。"

        return EmbeddingTestResult(
            success=True,
            model_config_id=model.model_config_id,
            wire_model_id=model.wire_model_id,
            actual_dimensions=actual,
            configured_dimensions=configured,
            dimensions_match=matches,
            latency_ms=latency_ms,
            request_url=resolution.resolved_model.base_url,
            message=message,
            tested_at=tested_at,
        )

    return router
