"""Lorebook 与 ContextPacket API。

规格依据：第 26.3 节（Lorebook 三个接口）、第 11.3 节（ContextPacket 溯源）、
第 18.1 节（右栏「上下文来源清单」）。

本阶段落地：

    GET    /api/projects/{id}/lorebook           条目列表
    POST   /api/projects/{id}/lorebook           新建条目
    GET    /api/lorebook/{entry_id}              条目详情
    PUT    /api/lorebook/{entry_id}              修改条目
    DELETE /api/lorebook/{entry_id}              删除条目
    GET    /api/projects/{id}/lorebook-tags      标签清单
    POST   /api/projects/{id}/lorebook-match     解释哪些条目会命中

    POST   /api/chapters/{id}/context             组装并预览上下文
    GET    /api/chapters/{id}/context-packets     该章历史 packet 列表
    GET    /api/context-packets/{packet_id}       packet 详情（含 sections）
    GET    /api/context-packets/{id}/breakdown    按来源类型的用量分解
    GET    /api/context-budget                    某 Agent 的预算及其来源

规格 26.5 的 `GET /api/jobs/{job_id}/context-packet` 依赖 `jobs` 表有数据，
属 Phase 7；`ContextPacketRepository.get_by_job()` 已就绪。

## 为什么预览接口会落库

规格 11.3 要求 packet 可溯源。「用户看过一份上下文但没存下来」会让事后
排查少一环——用户报告「这次生成怎么没参考我的红线」时，我们需要那份 packet。
`persist=false` 留给纯粹的 what-if 试算。
"""

from __future__ import annotations

import logging
from dataclasses import asdict

from fastapi import APIRouter, HTTPException, Request

from database.connection import Database
from database.repositories import ContextPacketRepository
from schemas.context import (
    ContextBuildRequest,
    ContextPacket,
    ContextPacketSummary,
    SourceTypeBreakdown,
    breakdown_by_source,
)
from schemas.lorebook import (
    LorebookCreateRequest,
    LorebookEntryView,
    LorebookMatchExplanation,
    LorebookUpdateRequest,
)
from services.context_builder import (
    ContextBuildError,
    ContextBuilder,
    UntrimmableBudgetError,
)
from services.lorebook_service import (
    LorebookNotFoundError,
    LorebookProjectMissingError,
    LorebookService,
    LorebookServiceError,
)

logger = logging.getLogger("novel_os.api.context")


def _db(request: Request) -> Database:
    database = getattr(request.app.state, "db", None)
    if database is None:
        raise HTTPException(
            status_code=503,
            detail={"error": "database_not_ready", "message": "数据库尚未初始化，请稍后重试。"},
        )
    return database


def _lorebook(request: Request) -> LorebookService:
    return LorebookService(_db(request))


def _builder(request: Request) -> ContextBuilder:
    return ContextBuilder(_db(request))


def _not_found(message: str) -> HTTPException:
    return HTTPException(status_code=404, detail={"error": "not_found", "message": message})


def _bad_request(message: str) -> HTTPException:
    return HTTPException(
        status_code=400, detail={"error": "invalid_request", "message": message}
    )


def _conflict(message: str) -> HTTPException:
    """409：参数没问题，但当前状态下这件事做不了。

    不可裁剪项超预算属于这一类：请求本身合法，是配置与数据的组合
    让它无法完成（规格 3.4）。
    """
    return HTTPException(status_code=409, detail={"error": "conflict", "message": message})


def build_context_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["context"])

    # ========================================================================
    # Lorebook（规格 26.3）
    # ========================================================================

    @router.get("/projects/{project_id}/lorebook", response_model=list[LorebookEntryView])
    def list_lorebook(
        request: Request, project_id: str, enabled_only: bool = False
    ) -> list[LorebookEntryView]:
        """条目列表，按 weight 降序（规格 11.2 的注入顺序）。

        默认包含已禁用的条目——管理界面要让用户找到自己停用过什么。
        """
        try:
            return _lorebook(request).list_entries(project_id, enabled_only=enabled_only)
        except LorebookProjectMissingError as exc:
            raise _not_found(str(exc)) from exc

    @router.post(
        "/projects/{project_id}/lorebook",
        response_model=LorebookEntryView,
        status_code=201,
    )
    def create_lorebook(
        request: Request, project_id: str, payload: LorebookCreateRequest
    ) -> LorebookEntryView:
        """新建条目（规格 26.3）。

        契约会拦下「既没有标签又不常驻」的条目——那种条目永远不会被注入，
        而用户几天后只会困惑「我明明加了设定为什么没体现」。
        """
        try:
            return _lorebook(request).create_entry(project_id, payload)
        except LorebookProjectMissingError as exc:
            raise _not_found(str(exc)) from exc
        except LorebookServiceError as exc:
            raise _bad_request(str(exc)) from exc

    @router.get("/lorebook/{entry_id}", response_model=LorebookEntryView)
    def get_lorebook(request: Request, entry_id: str) -> LorebookEntryView:
        try:
            return _lorebook(request).get_entry(entry_id)
        except LorebookNotFoundError as exc:
            raise _not_found(str(exc)) from exc

    @router.put("/lorebook/{entry_id}", response_model=LorebookEntryView)
    def update_lorebook(
        request: Request, entry_id: str, payload: LorebookUpdateRequest
    ) -> LorebookEntryView:
        """修改条目（规格 26.3）。

        可达性校验用**合并后**的值：只把 `always_on` 改成 false 时，
        也要看库里现有的标签是否为空。
        """
        try:
            return _lorebook(request).update_entry(entry_id, payload)
        except LorebookNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except LorebookServiceError as exc:
            raise _bad_request(str(exc)) from exc

    @router.delete("/lorebook/{entry_id}")
    def delete_lorebook(request: Request, entry_id: str) -> dict:
        """删除条目。

        **硬删除**，与 Story Bible 资产的软删除不同：Lorebook 是注入规则，
        没有下游外键引用它，也没有变更历史要保护。
        """
        try:
            _lorebook(request).delete_entry(entry_id)
        except LorebookNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except LorebookServiceError as exc:
            raise _bad_request(str(exc)) from exc

        return {
            "deleted": True,
            "message": "条目已删除。若只是想暂时不注入，下次可以把 enabled 设为 false"
            "——那样条目会保留，随时能重新启用。",
        }

    @router.get("/projects/{project_id}/lorebook-tags")
    def list_lorebook_tags(request: Request, project_id: str) -> list[dict]:
        """Lorebook 标签及使用次数。

        与 `/api/projects/{id}/bible-tags` 分开：资产标签与 Lorebook 标签
        是两套（虽然归一化规则相同，命中时也会互相带出）。
        """
        try:
            return _lorebook(request).list_tags(project_id)
        except LorebookProjectMissingError as exc:
            raise _not_found(str(exc)) from exc

    @router.post(
        "/projects/{project_id}/lorebook-match",
        response_model=list[LorebookMatchExplanation],
    )
    def explain_lorebook_match(
        request: Request, project_id: str, tags: list[str]
    ) -> list[LorebookMatchExplanation]:
        """给定标签，逐条解释哪些条目会命中、为什么。

        回答「我加的设定为什么没生效」——只给结果不给原因，用户只能靠猜
        （规格 23.1）。
        """
        try:
            return _lorebook(request).explain_matches(project_id, tags)
        except LorebookProjectMissingError as exc:
            raise _not_found(str(exc)) from exc

    # ========================================================================
    # ContextPacket（规格 11.3、18.1）
    # ========================================================================

    @router.post("/chapters/{chapter_id}/context", response_model=ContextPacket)
    def build_context(
        request: Request, chapter_id: str, payload: ContextBuildRequest | None = None
    ) -> ContextPacket:
        """组装并预览上下文（规格 18.1 右栏「上下文来源清单」）。

        正式生成路径由 Phase 7 的 LangGraph 节点直接调 Builder，不经 HTTP。
        这个接口让用户在生成前看到「这一章会注入什么、什么被裁掉了」。

        不可裁剪项超预算时返回 409 并给出可执行的处理办法（规格 3.4）。
        """
        body = payload or ContextBuildRequest(chapter_id=chapter_id)
        try:
            return _builder(request).build(
                chapter_id=chapter_id,
                agent_id=body.agent_id,
                budget_limit=body.budget_limit,
                tags=body.tags,
                recent_chapter_count=body.recent_chapter_count,
                foreshadow_lookahead=body.foreshadow_lookahead,
                persist=body.persist,
            )
        except UntrimmableBudgetError as exc:
            raise _conflict(str(exc)) from exc
        except ContextBuildError as exc:
            raise _not_found(str(exc)) from exc

    @router.get(
        "/chapters/{chapter_id}/context-packets",
        response_model=list[ContextPacketSummary],
    )
    def list_chapter_packets(
        request: Request, chapter_id: str, limit: int = 20
    ) -> list[ContextPacketSummary]:
        """某章历史上组装过的 packet，最新在前。

        不含 sections：一份 packet 可能有几万字，列出二十份就是几 MB。
        """
        from database.repositories import ChapterRepository

        database = _db(request)
        chapter = ChapterRepository(database).get(chapter_id)
        if chapter is None:
            raise _not_found(f"章节 {chapter_id} 不存在。")

        rows = ContextPacketRepository(database).list_by_chapter(
            chapter_id, limit=max(1, min(limit, 100))
        )
        return [
            ContextPacketSummary(
                packet_id=row["packet_id"],
                # context_packets 没有 project_id（迁移 002 的遗留），
                # 从章节取——同一章的 packet 必然属于同一项目。
                project_id=chapter["project_id"],
                chapter_id=row["chapter_id"],
                job_id=row["job_id"],
                total_tokens=row["total_tokens"],
                budget_limit=row["budget_limit"],
                section_count=int(row["section_count"] or 0),
                truncated_count=len(_safe_json_list(row["truncated_sources"])),
                content_hash=row["content_hash"],
                builder_version=row["builder_version"],
                built_at=row["built_at"],
            )
            for row in rows
        ]

    @router.get("/context-packets/{packet_id}", response_model=ContextPacket)
    def get_packet(request: Request, packet_id: str) -> ContextPacket:
        """packet 详情，含全部 sections（规格 11.3：用于溯源与复现）。"""
        try:
            return _builder(request).load(packet_id)
        except ContextBuildError as exc:
            raise _not_found(str(exc)) from exc

    @router.get(
        "/context-packets/{packet_id}/breakdown",
        response_model=list[SourceTypeBreakdown],
    )
    def get_breakdown(request: Request, packet_id: str) -> list[SourceTypeBreakdown]:
        """按来源类型的用量分解。

        返回全部 10 类，含数量为 0 的——UI 要显示完整的注入顺序，
        否则用户看不出「语义检索这次没启用」。
        """
        try:
            packet = _builder(request).load(packet_id)
        except ContextBuildError as exc:
            raise _not_found(str(exc)) from exc
        return breakdown_by_source(packet)

    @router.get("/context-budget")
    def get_budget(request: Request, agent_id: str | None = None) -> dict:
        """某 Agent 的上下文预算及其来源（规格 11.4）。

        回答「为什么这次上下文只有 8000 token」。
        """
        try:
            plan = _builder(request).resolve_budget(agent_id=agent_id)
        except ContextBuildError as exc:
            raise _not_found(str(exc)) from exc
        return plan.model_dump(mode="json")

    @router.get("/context-estimator-calibration")
    def get_calibration(
        request: Request, project_id: str | None = None, limit: int = 200
    ) -> dict:
        """估算器与上游真实 token 数的偏差（诊断用）。

        只读、纯统计，不改任何系数——系数是刻意的保守上界，
        往下调是人的决定（理由见 utils/tokens.py 的 `EstimatorCalibration`）。

        样本不足时也照实返回 0 样本，不编一个「看起来正常」的比值：
        新项目还没跑过任务，那时「没有数据」本身就是答案。
        """
        report = _builder(request).calibration_report(
            project_id=project_id, limit=limit
        )
        if report.sample_count == 0:
            message = (
                "还没有可对比的样本。需要至少跑过一次带上下文的生成任务，"
                "且上游返回了 token 用量。"
            )
        elif report.is_conservative:
            message = (
                f"{report.sample_count} 个样本，估算是真实值的 "
                f"{report.median_ratio:.2f} 倍（中位数），没有低估的样本。"
                "方向正确：宁可高估多裁一点，也不要溢出模型窗口。"
            )
        else:
            message = (
                f"{report.sample_count} 个样本里有 {report.underestimated_count} 个"
                f"低估，最严重的一例只估到真实值的 "
                f"{report.worst_underestimate_ratio:.2f} 倍。"
                "低估会让上下文溢出模型窗口、请求直接失败，"
                "建议调高 utils/tokens.py 的系数。"
            )
        return {**asdict(report), "message": message}

    return router


def _safe_json_list(raw: str | None) -> list:
    """解析 JSON 列表，失败时返回空列表。

    这里只用于算「裁剪了几项」这个展示用的数字。
    为一个计数让整个列表接口 500 不值得。
    """
    import json

    if not raw:
        return []
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning("packet 的 truncated_sources 不是合法 JSON，按空列表处理。")
        return []
    return value if isinstance(value, list) else []
