"""项目、卷、章节 API。

规格依据：第 26.2 节。本阶段落地的接口：

    GET    /api/projects                    项目列表
    POST   /api/projects                    新建项目（含 29.2 创作参数）
    GET    /api/projects/{id}               项目详情
    PUT    /api/projects/{id}               修改项目与创作参数
    GET    /api/projects/{id}/volumes       卷列表
    POST   /api/projects/{id}/volumes       新建卷
    PUT    /api/volumes/{id}                修改卷
    GET    /api/volumes/{id}/chapters       章节列表
    POST   /api/volumes/{id}/chapters       新建章节
    GET    /api/chapters/{id}               章节详情（含字数对照）
    PUT    /api/chapters/{id}               保存正文，用户手动编辑
    DELETE /api/chapters/{id}               删除章节
    GET    /api/chapters/{id}/versions      章节历史版本
    POST   /api/search                      FTS5 全文检索

规格 26.2 里的导出、导入、备份属 Phase 11（规格第 22 章把导出导入
列在「稳定性与压测」阶段），本阶段不实现。

## 为什么项目 CRUD 在 Phase 3

规格第 22 章 Phase 3 的完成标准是「16 类资产 CRUD、Canon/Plan/Candidate
分层、**项目创建与创作参数**」。卷与章节是项目的容器层级，且
`bible_assets.project_id`、`bible_asset_history.chapter_id`、
`canon_since_chapter` 都依赖它们存在——没有项目与章节，
Story Bible 的分层与留痕都无法真正测通。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request

from database.connection import Database
from database.search import search_chapters
from schemas.project import (
    ChapterCreateRequest,
    ChapterUpdateRequest,
    ChapterVersionView,
    ChapterView,
    ProjectCreateRequest,
    ProjectUpdateRequest,
    ProjectView,
    SearchHitView,
    SearchRequest,
    VolumeCreateRequest,
    VolumeUpdateRequest,
    VolumeView,
)
from services.project_service import (
    ProjectNotFoundError,
    ProjectService,
    ProjectServiceError,
)

logger = logging.getLogger("novel_os.api.projects")


def _db(request: Request) -> Database:
    database = getattr(request.app.state, "db", None)
    if database is None:
        raise HTTPException(
            status_code=503,
            detail={"error": "database_not_ready", "message": "数据库尚未初始化，请稍后重试。"},
        )
    return database


def _service(request: Request) -> ProjectService:
    return ProjectService(_db(request))


def _not_found(message: str) -> HTTPException:
    return HTTPException(status_code=404, detail={"error": "not_found", "message": message})


def _bad_request(message: str) -> HTTPException:
    return HTTPException(
        status_code=400, detail={"error": "invalid_request", "message": message}
    )


def _conflict(message: str) -> HTTPException:
    return HTTPException(status_code=409, detail={"error": "conflict", "message": message})


def build_projects_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["projects"])

    # ========================================================================
    # 项目（规格 26.2、29.2）
    # ========================================================================

    @router.get("/projects", response_model=list[ProjectView])
    def list_projects(request: Request) -> list[ProjectView]:
        """项目列表，含卷数、章节数与已提交字数概览。"""
        return _service(request).list_projects()

    @router.post("/projects", response_model=ProjectView, status_code=201)
    def create_project(request: Request, payload: ProjectCreateRequest) -> ProjectView:
        """新建项目（规格 26.2、29.2 创作参数）。

        创作参数未提供时用数据库默认值。范围校验在 DTO 完成，
        因此这里的 400 只会出现在跨字段规则（如场景数下限大于上限）上。
        """
        try:
            return _service(request).create_project(payload)
        except ProjectServiceError as exc:
            raise _bad_request(str(exc)) from exc

    @router.get("/projects/{project_id}", response_model=ProjectView)
    def get_project(request: Request, project_id: str) -> ProjectView:
        try:
            return _service(request).get_project(project_id)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc

    @router.put("/projects/{project_id}", response_model=ProjectView)
    def update_project(
        request: Request, project_id: str, payload: ProjectUpdateRequest
    ) -> ProjectView:
        """修改项目与创作参数（规格 26.2）。

        跨字段校验用合并后的值：只传 `scenes_per_chapter_min` 时也会
        和库里现有的 `max` 比较。
        """
        try:
            return _service(request).update_project(project_id, payload)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except ProjectServiceError as exc:
            raise _bad_request(str(exc)) from exc

    # ========================================================================
    # 卷
    # ========================================================================

    @router.get("/projects/{project_id}/volumes", response_model=list[VolumeView])
    def list_volumes(request: Request, project_id: str) -> list[VolumeView]:
        try:
            return _service(request).list_volumes(project_id)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc

    @router.post(
        "/projects/{project_id}/volumes", response_model=VolumeView, status_code=201
    )
    def create_volume(
        request: Request, project_id: str, payload: VolumeCreateRequest
    ) -> VolumeView:
        """新建卷。`volume_number` 留空时自动取下一个可用卷号。"""
        try:
            return _service(request).create_volume(project_id, payload)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except ProjectServiceError as exc:
            raise _conflict(str(exc)) from exc

    @router.get("/volumes/{volume_id}", response_model=VolumeView)
    def get_volume(request: Request, volume_id: str) -> VolumeView:
        try:
            return _service(request).get_volume(volume_id)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc

    @router.put("/volumes/{volume_id}", response_model=VolumeView)
    def update_volume(
        request: Request, volume_id: str, payload: VolumeUpdateRequest
    ) -> VolumeView:
        try:
            return _service(request).update_volume(volume_id, payload)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except ProjectServiceError as exc:
            raise _bad_request(str(exc)) from exc

    # ========================================================================
    # 章节
    # ========================================================================

    @router.get("/volumes/{volume_id}/chapters", response_model=list[ChapterView])
    def list_chapters(request: Request, volume_id: str) -> list[ChapterView]:
        """章节列表。不含正文——几百章 × 几千字会让响应体到几 MB。"""
        try:
            return _service(request).list_chapters(volume_id)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc

    @router.post(
        "/volumes/{volume_id}/chapters", response_model=ChapterView, status_code=201
    )
    def create_chapter(
        request: Request, volume_id: str, payload: ChapterCreateRequest
    ) -> ChapterView:
        """新建章节。

        不接受正文：新章节 content 一律为空。正文只能经草稿保存、
        正文写入或提交流程进入（规格最高原则 13）。

        `chapter_number` 留空时自动取项目内下一个可用章节号。
        """
        try:
            return _service(request).create_chapter(volume_id, payload)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except ProjectServiceError as exc:
            raise _conflict(str(exc)) from exc

    @router.get("/chapters/{chapter_id}", response_model=ChapterView)
    def get_chapter(request: Request, chapter_id: str) -> ChapterView:
        """章节详情，含正文、草稿与字数对照（规格 29.3）。"""
        try:
            return _service(request).get_chapter(chapter_id)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc

    @router.put("/chapters/{chapter_id}", response_model=ChapterView)
    def update_chapter(
        request: Request, chapter_id: str, payload: ChapterUpdateRequest
    ) -> ChapterView:
        """保存章节，用户手动编辑（规格 26.2）。

        传 `content` 会生成一条历史版本并更新 FTS5 索引；
        传 `draft_content` 只存草稿，不产生版本、不进检索
        （规格最高原则 13：草稿不是事实）。

        `status` 不接受 `committed`——提交必须走 Canon 变更确认流程。
        """
        try:
            return _service(request).update_chapter(chapter_id, payload)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except ProjectServiceError as exc:
            raise _bad_request(str(exc)) from exc

    @router.delete("/chapters/{chapter_id}")
    def delete_chapter(request: Request, chapter_id: str, force: bool = False) -> dict:
        """删除章节（规格 26.2）。

        已提交章节默认拒绝删除并返回 409：它的正文是 Canon，且事实事件、
        事实断言、历史版本都以 CASCADE 挂在它下面，删一章会连带删掉
        本章产生的全部事实与审计记录。

        要真删必须显式传 `force=true`，由前端确保用户已明确确认
        （规格 30.5：涉及删除数据、重写正文、修改 Canon 都要先确认）。
        """
        service = _service(request)
        try:
            service.delete_chapter(chapter_id, force=force)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except ProjectServiceError as exc:
            raise _conflict(str(exc)) from exc

        return {
            "deleted": True,
            "message": "章节已删除。本章的历史版本、事实事件与审计记录已一并移除。"
            if force
            else "章节已删除。",
        }

    @router.get("/chapters/{chapter_id}/versions", response_model=list[ChapterVersionView])
    def list_versions(request: Request, chapter_id: str) -> list[ChapterVersionView]:
        """章节历史版本（规格 26.2）。"""
        try:
            return _service(request).list_chapter_versions(chapter_id)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc

    # ========================================================================
    # 全文检索（规格 26.2 `POST /api/search`）
    # ========================================================================

    @router.post("/search", response_model=list[SearchHitView])
    def search(request: Request, payload: SearchRequest) -> list[SearchHitView]:
        """FTS5 全文检索（规格 26.2、21.1 第 4 项）。

        检索层按查询长度分派：≥3 字走 MATCH（有 rank 与 snippet），
        ≤2 字走 LIKE（trigram 仍加速，但无 rank）。
        理由见 `database/search.py`——trigram 索引 3 字符片段，
        而中文人名大量是 2 字。

        默认不搜草稿：草稿不是事实（规格最高原则 13）。
        """
        hits = search_chapters(
            _db(request),
            payload.query,
            project_id=payload.project_id,
            limit=payload.limit,
            include_drafts=payload.include_drafts,
        )
        return [
            SearchHitView(
                chapter_id=hit.chapter_id,
                project_id=hit.project_id,
                chapter_number=hit.chapter_number,
                title=hit.title,
                snippet=hit.snippet,
                rank=hit.rank,
                strategy=hit.strategy,
            )
            for hit in hits
        ]

    return router
