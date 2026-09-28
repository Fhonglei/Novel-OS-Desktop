"""Story Bible API。

规格依据：第 26.3 节。本阶段落地其中的 Story Bible 部分：

    GET    /api/projects/{id}/bible/{asset_type}        列出某类资产
    POST   /api/projects/{id}/bible/{asset_type}        新建资产
    PUT    /api/bible/{asset_type}/{asset_id}           修改
    DELETE /api/bible/{asset_type}/{asset_id}           删除（软删除）
    GET    /api/bible/{asset_type}/{asset_id}/history   变更历史
    POST   /api/proposals/{id}/accept                   接受提案
    POST   /api/proposals/{id}/reject                   拒绝提案
    GET    /api/projects/{id}/proposals                 待确认提案列表

规格 26.3 里 Lorebook（Phase 4 Context Builder）、大纲写入（Phase 6）、
故事健康报告（Phase 9/10）属于后续阶段，本阶段不实现。

以下接口是纯 Story Bible 读取，数据已就绪，一并落地：

    GET    /api/projects/{id}/foreshadows        伏笔（asset_type=foreshadow）
    GET    /api/projects/{id}/narrative-lines    叙事线（asset_type=narrative_line）
    GET    /api/characters/{id}/knowledge        角色知识状态
    GET    /api/characters/{id}/facts            角色当前 FactAssertion

额外接口（规格未点名，但 16 类 CRUD 与标签检索需要）：

    GET    /api/projects/{id}/bible              16 类数量总览
    GET    /api/projects/{id}/bible-tags         标签清单
    POST   /api/projects/{id}/bible-search       跨类型标签检索
    GET    /api/projects/{id}/bible-archive      回收站
    POST   /api/bible/{asset_type}/{asset_id}/restore   恢复
    PUT    /api/bible/{asset_type}/{asset_id}/tags      整体替换标签

「从正文提取」的入口——规格 5.2 那条结构化链路，源文本换成章节正文：

    POST   /api/projects/{id}/chapters/{chapter_id}/extract-assets

这条不是规格 5.4。5.4 是章节确认后 Memory Agent 自动跑的提交后闭环，
产出 MemoryPatch，在 `services/postcommit_service.py`。别把两者当成一件事。

## URL 里的 asset_type 与资产实际类型必须一致

规格 26.3 的路径带 `{asset_type}`，但 `asset_id` 本身已经唯一。
若两者不一致（前端拼错路径、或用户改了收藏的链接），
接口报错而不是忽略路径里的类型——静默忽略会让
「用角色的 URL 改了一条世界规则」这种错误无从发现。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Query, Request

from database.connection import Database
from database.repositories import ChapterRepository
from models.resolver import ModelResolutionError
from schemas.bible import (
    AssetCreateRequest,
    AssetDeleteRequest,
    AssetHistoryEntry,
    AssetLifecycle,
    AssetRejectRequest,
    AssetStatus,
    AssetStatusChangeRequest,
    AssetType,
    AssetTypeSummary,
    AssetUpdateRequest,
    AssetView,
    TagSummary,
)
from schemas.extraction import ExtractionRequest, ExtractionResult
from services.asset_extraction_service import (
    AssetExtractionService,
    ChapterNotConfirmedError,
    ExtractionError,
    StructurerOutputError,
)
from services.bible_service import (
    AssetNotFoundError,
    BibleService,
    BibleServiceError,
    ProjectMissingError,
)
from services.chat_agent_factory import ChatAgentFactory

logger = logging.getLogger("novel_os.api.bible")


def _db(request: Request) -> Database:
    database = getattr(request.app.state, "db", None)
    if database is None:
        raise HTTPException(
            status_code=503,
            detail={"error": "database_not_ready", "message": "数据库尚未初始化，请稍后重试。"},
        )
    return database


def _service(request: Request) -> BibleService:
    return BibleService(_db(request))


def _extraction_service(request: Request) -> AssetExtractionService:
    """组装提取服务。

    `structurer_runner` 注入的是工厂方法本身而不是已构造的 Agent：模型解析
    要留在实际调用那一刻（惰性 composition root，与 `chat_router._chat_service`
    同一做法）。未绑定「设定整理」槽位时，错误发生在 run 的瞬间，
    这个接口才能如实回 503，而不是在装配阶段就整体不可用。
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
    return AssetExtractionService(
        chapters=ChapterRepository(db),
        bible=BibleService(db),
        structurer_runner=injected.run_structurer,
    )


def _not_found(message: str) -> HTTPException:
    return HTTPException(status_code=404, detail={"error": "not_found", "message": message})


def _conflict(message: str) -> HTTPException:
    """409。业务规则在当前状态下不允许这次操作。

    与 400 区分：400 是「参数有问题，改参数再试」，
    409 是「参数没问题，但当前状态不允许」——对用户是完全不同的下一步。
    """
    return HTTPException(status_code=409, detail={"error": "conflict", "message": message})


def _bad_request(message: str) -> HTTPException:
    return HTTPException(
        status_code=400, detail={"error": "invalid_request", "message": message}
    )


def _require_type_match(asset: AssetView, asset_type: AssetType) -> None:
    """URL 里的类型必须与资产实际类型一致。见模块文档。"""
    if asset.asset_type is not asset_type:
        raise _bad_request(
            f"设定 {asset.asset_id} 的类型是「{asset.asset_type.value}」，"
            f"但请求路径里写的是「{asset_type.value}」。"
            "请检查路径是否正确。"
        )


def build_bible_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["bible"])

    # ========================================================================
    # 总览与检索
    # ========================================================================

    @router.get("/projects/{project_id}/bible", response_model=list[AssetTypeSummary])
    def summarize_bible(request: Request, project_id: str) -> list[AssetTypeSummary]:
        """16 类资产的数量总览。UI 左栏的设定树用它显示计数。

        返回全部 16 类，含数量为 0 的——设定树要显示所有分类入口。
        """
        try:
            return _service(request).summarize_types(project_id)
        except BibleServiceError as exc:
            raise _not_found(str(exc)) from exc

    @router.get("/projects/{project_id}/bible-search", response_model=list[AssetView])
    def search_bible(
        request: Request, project_id: str, query: str = Query(default="", max_length=200)
    ) -> list[AssetView]:
        """在当前作品全部类型中检索，保留正式、计划、待确认的原始状态。"""
        try:
            return _service(request).search_assets(project_id, query)
        except BibleServiceError as exc:
            raise _not_found(str(exc)) from exc

    @router.get("/projects/{project_id}/bible-tags", response_model=list[TagSummary])
    def list_tags(request: Request, project_id: str) -> list[TagSummary]:
        """项目内全部标签及使用次数（规格 11.2 标签命中检索的入口）。"""
        try:
            return _service(request).list_tags(project_id)
        except BibleServiceError as exc:
            raise _not_found(str(exc)) from exc

    @router.post("/projects/{project_id}/bible-search", response_model=list[AssetView])
    def search_by_tags(
        request: Request,
        project_id: str,
        tags: list[str],
        status: AssetStatus | None = None,
        match_all: bool = False,
        asset_type: AssetType | None = None,
    ) -> list[AssetView]:
        """跨类型的标签检索（规格 11.2 的主检索路径）。

        `match_all=False` 命中任一标签；`True` 要求全部命中。
        `status=None` 不限分层。
        """
        try:
            return _service(request).search_by_tags(
                project_id,
                tags,
                status=status,
                match_all=match_all,
                asset_type=asset_type,
            )
        except BibleServiceError as exc:
            raise _not_found(str(exc)) from exc

    @router.get("/projects/{project_id}/bible-archive", response_model=list[AssetView])
    def list_archive(
        request: Request, project_id: str, lifecycle: AssetLifecycle | None = None
    ) -> list[AssetView]:
        """回收站：已拒绝与已删除的设定。

        软删除只有在能看到、能恢复时才算「可逆」。
        """
        try:
            return _service(request).list_archived(project_id, lifecycle=lifecycle)
        except AssetNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except BibleServiceError as exc:
            raise _bad_request(str(exc)) from exc

    # ========================================================================
    # 提案（规格 26.3）
    # ========================================================================

    @router.get("/projects/{project_id}/proposals", response_model=list[AssetView])
    def list_proposals(
        request: Request, project_id: str, asset_type: AssetType | None = None
    ) -> list[AssetView]:
        """待确认提案列表（规格 26.3）。

        已拒绝的提案不会出现在这里。
        """
        try:
            return _service(request).list_pending_proposals(
                project_id, asset_type=asset_type
            )
        except BibleServiceError as exc:
            raise _not_found(str(exc)) from exc

    @router.post("/proposals/{asset_id}/accept", response_model=AssetView)
    def accept_proposal(
        request: Request, asset_id: str, payload: AssetStatusChangeRequest
    ) -> AssetView:
        """接受提案，转为 Canon 或 Plan（规格 26.3）。

        这是 candidate → canon 的用户确认入口。写入由 State Manager
        执行，并在同一事务内写变更历史（规格 10.1）。
        """
        try:
            return _service(request).accept_proposal(
                asset_id,
                target_status=payload.target_status,
                reason=payload.reason,
                chapter_id=payload.chapter_id,
                canon_since_chapter=payload.canon_since_chapter,
                payload=payload.payload,
                confirmed_by="user",
            )
        except AssetNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except BibleServiceError as exc:
            raise _conflict(str(exc)) from exc

    @router.post("/proposals/{asset_id}/reject", response_model=AssetView)
    def reject_proposal(
        request: Request, asset_id: str, payload: AssetRejectRequest
    ) -> AssetView:
        """拒绝提案（规格 26.3）。

        不物理删除，保留记录便于回溯。拒绝后从待确认列表消失，
        可在回收站恢复。
        """
        try:
            return _service(request).reject_proposal(
                asset_id, reason=payload.reason, confirmed_by="user"
            )
        except AssetNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except BibleServiceError as exc:
            raise _conflict(str(exc)) from exc

    # ========================================================================
    # 16 类资产 CRUD（规格 26.3）
    # ========================================================================

    @router.get(
        "/projects/{project_id}/bible/{asset_type}", response_model=list[AssetView]
    )
    def list_assets(
        request: Request,
        project_id: str,
        asset_type: AssetType,
        status: AssetStatus | None = None,
        name_contains: str | None = None,
        tags: list[str] | None = Query(default=None),
        match_all_tags: bool = False,
        for_generation: bool = False,
    ) -> list[AssetView]:
        """列出某类资产（规格 26.3）。

        `status=None` 返回全部三层——设定库浏览器要让用户看到待确认提案。

        `for_generation=True` 只返回 canon + plan（规格 10.1 表格第 4 列），
        这是 Phase 4 的 Context Builder 会用的形态：candidate 绝不自动
        进上下文（规格最高原则 17）。
        """
        service = _service(request)
        try:
            if for_generation:
                return service.list_for_generation(project_id, asset_type)
            return service.list_assets(
                project_id,
                asset_type,
                status=status,
                name_contains=name_contains,
                tags=tags,
                match_all_tags=match_all_tags,
            )
        except BibleServiceError as exc:
            raise _not_found(str(exc)) from exc

    @router.post(
        "/projects/{project_id}/bible/{asset_type}",
        response_model=AssetView,
        status_code=201,
    )
    def create_asset(
        request: Request,
        project_id: str,
        asset_type: AssetType,
        payload: AssetCreateRequest,
    ) -> AssetView:
        """新建资产（规格 26.3）。

        默认建为 `candidate`。传 `status='canon'` 时按用户手动表单录入
        处理（规格 5.1），`confirmed_by` 记为 `user`——
        这个接口只能被用户触发，Agent 走不到这里。
        """
        try:
            return _service(request).create_asset(
                project_id=project_id,
                asset_type=asset_type,
                name=payload.name,
                payload=payload.payload,
                summary=payload.summary,
                status=payload.status,
                tags=payload.tags,
                proposed_by_agent=payload.proposed_by_agent,
                proposed_in_run=payload.proposed_in_run,
                reason=payload.reason,
                canon_since_chapter=payload.canon_since_chapter,
                # 这个接口的调用者是用户（前端表单）。Agent 产出的提案
                # 由工作流节点直接调 Service，不经 HTTP。
                confirmed_by="user" if payload.status is AssetStatus.CANON else None,
            )
        except ProjectMissingError as exc:
            raise _not_found(str(exc)) from exc
        except BibleServiceError as exc:
            raise _bad_request(str(exc)) from exc

    @router.post(
        "/projects/{project_id}/chapters/{chapter_id}/extract-assets",
        response_model=ExtractionResult,
    )
    def extract_assets(
        request: Request,
        project_id: str,
        chapter_id: str,
        payload: ExtractionRequest,
    ) -> ExtractionResult:
        """从一章的已确认正文提取设定提案。

        ## 为什么是同步的，不像生成那样返回 202

        章节生成动辄几分钟，必须进任务队列。提取只调一次「设定整理」，
        与对话里的自然语言录入（规格 5.2，`chat_router` 那条路径同样是同步的）
        量级相同。为它单开一个 job 类型，用户得多点一次「查看结果」，
        而且要为「提取任务失败了怎么重试」再造一套 UI——收益不抵成本。

        ## 结果永远是 candidate

        提取出的每一条都落待确认层，用户在待确认列表里逐条拍板。
        Agent 抽出来的东西不是事实（最高原则 12、13、17）。

        ## 部分成功是正常结果，不是错误

        `created` 与 `skipped` 一起返回，HTTP 仍是 200。提案阶段不校验 payload，
        落库时才校验（见 `SettingProposalItem.payload` 的说明），所以「抽出 5 条、
        存下 3 条」是常态。把它当失败整体回滚，用户会连那 3 条都拿不到。
        """
        try:
            return _extraction_service(request).extract(
                project_id=project_id,
                chapter_id=chapter_id,
                target_asset_type=payload.target_asset_type,
            )
        except ChapterNotConfirmedError as exc:
            # 409 而不是 400：参数没问题，是这一章当前的状态不允许。
            raise _conflict(str(exc)) from exc
        except StructurerOutputError as exc:
            # 502：请求本身没问题，是上游模型没给出可用输出。用 4xx 会让用户
            # 以为是自己填错了，去反复改参数——而这条只能重试或换模型。
            raise HTTPException(
                status_code=502,
                detail={"error": "structurer_output_invalid", "message": str(exc)},
            ) from exc
        except ExtractionError as exc:
            # 剩下的都是「章节找不到 / 不属于这个项目」，都是 404。
            raise _not_found(str(exc)) from exc
        except ModelResolutionError as exc:
            # 未绑定「设定整理」槽位。503 + 中文说明，前端据此把入口置灰
            # 并提示去配置，绝不回退到任何内置模型（规格 18.5、3.2）。
            raise HTTPException(
                status_code=503,
                detail={"error": "model_not_bound", "message": str(exc)},
            ) from exc

    @router.get("/bible/{asset_type}/{asset_id}", response_model=AssetView)
    def get_asset(request: Request, asset_type: AssetType, asset_id: str) -> AssetView:
        """取单个资产详情。"""
        try:
            asset = _service(request).get_asset(asset_id)
        except AssetNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        _require_type_match(asset, asset_type)
        return asset

    @router.put("/bible/{asset_type}/{asset_id}", response_model=AssetView)
    def update_asset(
        request: Request,
        asset_type: AssetType,
        asset_id: str,
        payload: AssetUpdateRequest,
    ) -> AssetView:
        """修改资产（规格 26.3）。

        改 Canon 资产必须填 `reason`：没有原因的 Canon 变更在几十章后
        无法回溯，等于没有留痕。
        """
        service = _service(request)
        try:
            current = service.get_asset(asset_id)
        except AssetNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        _require_type_match(current, asset_type)

        try:
            return service.update_asset(
                asset_id,
                name=payload.name,
                summary=payload.summary,
                payload=payload.payload,
                tags=payload.tags,
                reason=payload.reason,
                confirmed_by="user",
            )
        except BibleServiceError as exc:
            # Canon 缺 reason 属于「参数不足」，是 400；
            # 契约校验失败同样是 400。
            raise _bad_request(str(exc)) from exc

    @router.delete("/bible/{asset_type}/{asset_id}", response_model=AssetView)
    def delete_asset(
        request: Request,
        asset_type: AssetType,
        asset_id: str,
        reason: str | None = None,
    ) -> AssetView:
        """删除资产（规格 26.3）。

        **软删除。** `bible_assets` 是 `truth_events.subject_id` 与
        `fact_assertions.entity_id` 的上游（都是 ON DELETE CASCADE），
        硬删一个角色会静默删掉关于他的全部事实与审计历史。
        软删除后资产从所有正常查询里消失，可在回收站恢复。
        """
        service = _service(request)
        try:
            current = service.get_asset(asset_id)
        except AssetNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        _require_type_match(current, asset_type)

        try:
            return service.delete_asset(asset_id, reason=reason, confirmed_by="user")
        except BibleServiceError as exc:
            raise _conflict(str(exc)) from exc

    @router.post("/bible/{asset_type}/{asset_id}/restore", response_model=AssetView)
    def restore_asset(
        request: Request,
        asset_type: AssetType,
        asset_id: str,
        reason: str | None = None,
    ) -> AssetView:
        """恢复被拒绝或已删除的资产。"""
        try:
            return _service(request).restore_asset(
                asset_id, reason=reason, confirmed_by="user"
            )
        except AssetNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except BibleServiceError as exc:
            raise _conflict(str(exc)) from exc

    @router.put("/bible/{asset_type}/{asset_id}/tags", response_model=AssetView)
    def set_tags(
        request: Request, asset_type: AssetType, asset_id: str, tags: list[str]
    ) -> AssetView:
        """整体替换标签（规格 11.2 标签命中检索的数据来源）。

        标签决定这条设定是否被注入上下文，因此改标签也会写变更历史。
        """
        service = _service(request)
        try:
            current = service.get_asset(asset_id)
        except AssetNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        _require_type_match(current, asset_type)

        try:
            return service.set_tags(asset_id, tags, confirmed_by="user")
        except BibleServiceError as exc:
            raise _bad_request(str(exc)) from exc

    @router.get(
        "/bible/{asset_type}/{asset_id}/history", response_model=list[AssetHistoryEntry]
    )
    def get_history(
        request: Request, asset_type: AssetType, asset_id: str
    ) -> list[AssetHistoryEntry]:
        """变更历史（规格 26.3）。

        已删除的资产也能查——「它当时为什么被删」正是用户最需要的信息。
        因此这里不做类型一致性校验（资产可能已不可见）。
        """
        try:
            return _service(request).get_history(asset_id)
        except AssetNotFoundError as exc:
            raise _not_found(str(exc)) from exc

    # ========================================================================
    # 按类型的便捷读取接口（规格 26.3 点名的几个）
    # ========================================================================

    @router.get("/projects/{project_id}/foreshadows", response_model=list[AssetView])
    def list_foreshadows(
        request: Request, project_id: str, status: AssetStatus | None = None
    ) -> list[AssetView]:
        """伏笔清单（规格 26.3 `GET /api/projects/{id}/foreshadows`）。

        到期提醒与回收校验（规格 7.1 伏笔 Agent）属 Phase 8，
        本阶段只提供数据读取。
        """
        try:
            return _service(request).list_assets(
                project_id, AssetType.FORESHADOW, status=status
            )
        except BibleServiceError as exc:
            raise _not_found(str(exc)) from exc

    @router.get("/projects/{project_id}/narrative-lines", response_model=list[AssetView])
    def list_narrative_lines(
        request: Request, project_id: str, status: AssetStatus | None = None
    ) -> list[AssetView]:
        """叙事线清单（规格 26.3 `GET /api/projects/{id}/narrative-lines`）。

        停滞告警（规格 12.3）属 Phase 6，本阶段只提供数据读取。
        """
        try:
            return _service(request).list_assets(
                project_id, AssetType.NARRATIVE_LINE, status=status
            )
        except BibleServiceError as exc:
            raise _not_found(str(exc)) from exc

    @router.get("/characters/{asset_id}/knowledge", response_model=list[AssetView])
    def get_character_knowledge(request: Request, asset_id: str) -> list[AssetView]:
        """角色知识状态（规格 26.3 `GET /api/characters/{id}/knowledge`）。

        规格第 20 章第 7 项：显式建模每个角色知道什么，防止越权知情。
        按 `character_asset_id` 过滤知识状态资产。
        """
        service = _service(request)
        try:
            character = service.get_asset(asset_id)
        except AssetNotFoundError as exc:
            raise _not_found(str(exc)) from exc

        if character.asset_type is not AssetType.CHARACTER:
            raise _bad_request(
                f"设定 {asset_id} 不是角色（实际类型「{character.asset_type.value}」），"
                "无法查询知识状态。"
            )

        entries = service.list_assets(
            character.project_id, AssetType.CHARACTER_KNOWLEDGE
        )
        return [
            entry
            for entry in entries
            if entry.payload.get("character_asset_id") == asset_id
        ]

    @router.get("/characters/{asset_id}/facts")
    def get_character_facts(
        request: Request, asset_id: str, as_of_chapter: int | None = None
    ) -> dict:
        """角色当前 FactAssertion（规格 26.3 `GET /api/characters/{id}/facts`）。

        `as_of_chapter` 做时间旅行查询：「第 N 章时这个角色在哪」。
        数据来自 Phase 1 已建好的 `fact_assertions` 表；写入这张表
        属于提交后闭环（Phase 9），本阶段只提供读取。
        """
        from database.repositories import FactRepository

        service = _service(request)
        try:
            character = service.get_asset(asset_id)
        except AssetNotFoundError as exc:
            raise _not_found(str(exc)) from exc

        facts = FactRepository(_db(request)).get_active_facts(
            character.project_id, asset_id, as_of_chapter=as_of_chapter
        )
        return {
            "asset_id": asset_id,
            "name": character.name,
            "as_of_chapter": as_of_chapter,
            "facts": facts,
            "note": (
                "事实断言由提交后闭环写入（规格第 16 章第 5 项，Phase 9 落地）。"
                "当前为空是正常的——本阶段只提供读取接口。"
                if not facts
                else None
            ),
        }

    return router
