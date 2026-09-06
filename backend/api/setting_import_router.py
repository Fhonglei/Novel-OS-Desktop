"""批量导入设定文档的端点。

    POST   /api/projects/{id}/setting-imports              建会话 + 出切块计划（不调模型）
    GET    /api/projects/{id}/setting-imports              这个项目的导入历史
    GET    /api/setting-imports/{session_id}               一次导入的全貌
    POST   /api/setting-imports/{session_id}/run           跑一块（可指定 chunk_id）
    GET    /api/setting-imports/{session_id}/chunks/{cid}/source  看某一块的原文
    POST   /api/setting-imports/{session_id}/cancel        停下
    POST   /api/setting-imports/{session_id}/retry-failed  把失败的块放回待办
    DELETE /api/setting-imports/{session_id}               删导入记录（不删已抽出的提案）

## 为什么 `run` 是一块一次，由前端循环

实测用户的四份设定文档切出 75 块，一块一次模型调用，全跑完约十二分钟。
做成一个同步请求会超时且没有进度；做成后台任务要为「任务失败了怎么重试」
再造一套 UI，而这里的重试粒度是**块**，与 `jobs` 表的语义不吻合。

一块一次的代价是 75 个 HTTP 往返。相对十二分钟的模型时间可以忽略，
换来的是进度天然可见、失败天然只影响一块、用户随时能停。

## 抽出来的一律是待确认提案

这个路由没有任何路径能把东西写成 Canon（最高原则 12、13、17）。
产物落 `bible_assets` 的 candidate 层，走设定库既有的确认通路。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request

from database.connection import Database
from database.repositories import ChapterRepository
from models.resolver import ModelResolutionError
from schemas.setting_import import (
    SettingImportChunkResult,
    SettingImportPlanRequest,
    SettingImportSessionView,
    SettingImportSummary,
)
from services.asset_extraction_service import AssetExtractionService
from services.bible_service import BibleService
from services.chat_agent_factory import ChatAgentFactory
from services.setting_import_service import (
    SessionNotFoundError,
    SettingImportError,
    SettingImportService,
)

logger = logging.getLogger("novel_os.api.setting_import")


def _db(request: Request) -> Database:
    # 属性名是 `db`，不是 `database`。写错的话每个端点都返回 503
    # 「数据库尚未初始化」——而数据库其实是好的，只是取的键不存在。
    database = getattr(request.app.state, "db", None)
    if database is None:
        raise HTTPException(
            status_code=503,
            detail={"error": "database_not_ready", "message": "数据库尚未初始化，请稍后重试。"},
        )
    return database


def _service(request: Request) -> SettingImportService:
    """组装导入服务。

    `structurer_runner` 注入的是工厂方法本身而不是已构造的 Agent：模型解析
    要留在实际调用那一刻（与 `bible_router._extraction_service` 同一做法）。
    未绑定「设定整理」槽位时，错误发生在 run 的瞬间，`run` 端点才能如实回
    503，而**建会话与出计划照样可用**——那两步不调模型，没有理由被拖着一起
    不可用。用户可以先看清要花多少次调用，再去绑模型。
    """
    db = _db(request)
    injected = getattr(request.app.state, "chat_agent_factory", None)
    if injected is None:
        secret_store = getattr(request.app.state, "secret_store", None)
        if secret_store is None:
            raise HTTPException(
                status_code=503,
                detail={
                    "error": "secret_store_not_ready",
                    "message": "密钥存储尚未就绪，无法调用模型。请稍后重试。",
                },
            )
        injected = ChatAgentFactory(db, secret_store)
    return SettingImportService(
        db,
        extraction=AssetExtractionService(
            chapters=ChapterRepository(db),
            bible=BibleService(db),
            structurer_runner=injected.run_structurer,
        ),
    )


def _not_found(message: str) -> HTTPException:
    return HTTPException(status_code=404, detail={"error": "not_found", "message": message})


def _bad_request(message: str) -> HTTPException:
    """400。面向用户的错误信息必须是中文（规格 23.1）。"""
    return HTTPException(status_code=400, detail={"error": "invalid_request", "message": message})


def build_setting_import_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["setting-import"])

    @router.post(
        "/projects/{project_id}/setting-imports",
        response_model=SettingImportSessionView,
        status_code=201,
    )
    def create_session(
        request: Request, project_id: str, payload: SettingImportPlanRequest
    ) -> SettingImportSessionView:
        """建一次导入会话并算好切块计划。**不调用任何模型。**

        返回里的 `message` 会报出「这次大约要多少次模型调用」——那是用户
        在点「开始」之前唯一需要知道的数字，对按量计费的模型是真金白银。

        ## 为什么源文本走 JSON 而不是 multipart

        这一层要的是**文本**。用户也可能从别处粘贴一段设定过来（根本没有
        文件），两种来源应当走同一条路。知识库那边是 multipart，因为它要把
        原始文件落盘留档（规格 25.2）——这条链路不留档。
        """
        try:
            return _service(request).create_session(
                project_id=project_id,
                source_text=payload.source_text,
                title=payload.title,
                source_format=payload.source_format,
                target_asset_type=payload.target_asset_type,
                target_chars=payload.target_chars,
            )
        except SettingImportError as exc:
            raise _bad_request(str(exc)) from exc

    @router.get(
        "/projects/{project_id}/setting-imports",
        response_model=list[SettingImportSummary],
    )
    def list_sessions(request: Request, project_id: str) -> list[SettingImportSummary]:
        """这个项目的导入历史。空列表不是错误。"""
        return _service(request).list_sessions(project_id)

    @router.get("/setting-imports/{session_id}", response_model=SettingImportSessionView)
    def get_session(request: Request, session_id: str) -> SettingImportSessionView:
        try:
            return _service(request).get_session(session_id)
        except SessionNotFoundError as exc:
            raise _not_found(str(exc)) from exc

    @router.post(
        "/setting-imports/{session_id}/run", response_model=SettingImportChunkResult
    )
    def run_chunk(
        request: Request, session_id: str, chunk_id: str | None = None
    ) -> SettingImportChunkResult:
        """跑一块。不给 `chunk_id` 时取序号最小的待办块。

        ## 单块抽取失败不是这个端点的错误

        它返回 200，块状态记成 `failed`，`message` 说清其余块不受影响。
        回 5xx 会让前端的循环停下，而正确的行为是继续跑下一块——
        75 块里有几块模型输出不合结构是常态，不是故障。

        真正的 5xx 只有一种：`setting_structuring` 槽位没绑模型。那时
        每一块都会失败，继续跑只是白耗时间。
        """
        try:
            return _service(request).run_chunk(session_id, chunk_id=chunk_id)
        except SessionNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except SettingImportError as exc:
            raise _bad_request(str(exc)) from exc
        except ModelResolutionError as exc:
            # 未绑定「设定整理」槽位。503 + 中文说明，前端据此把入口置灰
            # 并提示去配置，绝不回退到任何内置模型（规格 18.5、3.2）。
            raise HTTPException(
                status_code=503,
                detail={"error": "model_not_bound", "message": str(exc)},
            ) from exc

    @router.get("/setting-imports/{session_id}/chunks/{chunk_id}/source")
    def chunk_source(request: Request, session_id: str, chunk_id: str) -> dict[str, str]:
        """看某一块的原文。

        给「这块抽错了，我看看它到底写了什么」用。没有这个入口，用户只能
        回到原文件里数标题，而块边界与文件里的小节不总是一对一（硬切块）。
        """
        try:
            return {"source_text": _service(request).chunk_source(session_id, chunk_id)}
        except SessionNotFoundError as exc:
            raise _not_found(str(exc)) from exc

    @router.post("/setting-imports/{session_id}/cancel", response_model=SettingImportSessionView)
    def cancel(request: Request, session_id: str) -> SettingImportSessionView:
        """停下这次导入。已抽出的提案不动，剩下的块留着可以继续。"""
        try:
            return _service(request).cancel(session_id)
        except SessionNotFoundError as exc:
            raise _not_found(str(exc)) from exc

    @router.post(
        "/setting-imports/{session_id}/retry-failed",
        response_model=SettingImportSessionView,
    )
    def retry_failed(request: Request, session_id: str) -> SettingImportSessionView:
        """把失败的块放回待办。`skipped` 的块不动——那些确实没有设定。"""
        try:
            return _service(request).retry_failed(session_id)
        except SessionNotFoundError as exc:
            raise _not_found(str(exc)) from exc

    @router.delete("/setting-imports/{session_id}")
    def delete_session(request: Request, session_id: str) -> dict[str, str]:
        """删导入记录。**已抽出的提案不删**——那些是用户的东西。"""
        try:
            return {"message": _service(request).delete_session(session_id)}
        except SessionNotFoundError as exc:
            raise _not_found(str(exc)) from exc

    return router
