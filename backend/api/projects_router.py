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
    GET    /api/chapters/{id}/versions      章节历史版本（不含正文）
    GET    /api/chapters/{id}/versions/{vid} 单条版本，含正文
    POST   /api/chapters/{id}/versions/{vid}/restore 回滚到该版本（只写草稿）
    POST   /api/chapters/{id}/versions/diff 两版正文比对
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
    ChapterMoveRequest,
    ProjectVisibilityRequest,
    ChapterCreateRequest,
    ChapterDiffRequest,
    ChapterDiffView,
    ChapterGoalView,
    ChapterRestoreView,
    ChapterTargetWordsRequest,
    ChapterTargetWordsView,
    ChapterUpdateRequest,
    ChapterVersionDetailView,
    ChapterVersionView,
    ChapterView,
    GoalItemCreateRequest,
    GoalItemUpdateRequest,
    ProjectCreateRequest,
    RecycleChapterRequest,
    ProjectUpdateRequest,
    ProjectView,
    SearchHitView,
    SearchRequest,
    VolumeCreateRequest,
    VolumeUpdateRequest,
    VolumeView,
)
from services.project_service import (
    ChapterConflictError,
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


def _chapter_conflict(message: str) -> HTTPException:
    """乐观锁的 409。错误码与通用 conflict 分开：前端要靠 `chapter_conflict`
    把「这一章被别处改过」路由到冲突横幅（提示重载），而不是普通的保存失败。
    """
    return HTTPException(
        status_code=409, detail={"error": "chapter_conflict", "message": message}
    )


def build_projects_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["projects"])

    # ========================================================================
    # 项目（规格 26.2、29.2）
    # ========================================================================

    @router.get("/projects", response_model=list[ProjectView])
    def list_projects(request: Request, include_hidden: bool = False) -> list[ProjectView]:
        """项目列表，含卷数、章节数与已提交字数概览。"""
        return _service(request).list_projects(include_hidden=include_hidden)

    @router.put("/projects/{project_id}/visibility", response_model=ProjectView)
    def set_project_visibility(request: Request, project_id: str, payload: ProjectVisibilityRequest) -> ProjectView:
        try:
            return _service(request).set_project_visibility(project_id, payload.is_hidden)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except ProjectServiceError as exc:
            raise _conflict(str(exc)) from exc

    @router.post("/chapters/{chapter_id}/move", response_model=ChapterView)
    def move_chapter(request: Request, chapter_id: str, payload: ChapterMoveRequest) -> ChapterView:
        try:
            return _service(request).move_chapter(chapter_id, payload.volume_id, payload.expected_volume_id)
        except ProjectServiceError as exc:
            raise _conflict(str(exc)) from exc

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

        `expected_updated_at`（可选）启用乐观锁：与当前 updated_at 不一致时
        整个请求被拒（409 `chapter_conflict`），防多标签页互踩。
        """
        try:
            return _service(request).update_chapter(chapter_id, payload)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        # 必须排在 ProjectServiceError 之前：它是后者的子类，
        # 顺序反了会被吞成 400，前端的冲突处理就永远走不到。
        except ChapterConflictError as exc:
            raise _chapter_conflict(str(exc)) from exc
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

    @router.post("/chapters/{chapter_id}/recycle")
    def recycle_chapter(
        request: Request, chapter_id: str, payload: RecycleChapterRequest | None = None
    ) -> dict:
        """把章节移进回收站（K-3，软删除）。

        与 `DELETE /api/chapters/{id}` 的区别不是「温和一点」，而是**可撤销**：
        正文与历史版本都还在，只是不再出现在卷章树、字数统计与全文检索里。

        只收未提交章节，已提交的返回 409。理由：已提交 = Canon，软删它意味着
        本章提取的事实仍在 Canon 里生效，而用户以为那一章已经删了——后续生成
        会引用一个「已删除」章节的事实，且不报错。
        """
        service = _service(request)
        try:
            service.soft_delete_chapter(
                chapter_id, reason=payload.reason if payload else None
            )
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except ProjectServiceError as exc:
            raise _conflict(str(exc)) from exc
        return {"chapter_id": chapter_id, "message": "已放进回收站，可以随时恢复。"}

    @router.post("/chapters/{chapter_id}/restore")
    def restore_chapter(request: Request, chapter_id: str) -> dict:
        """从回收站恢复章节（K-3）。"""
        service = _service(request)
        try:
            service.restore_chapter(chapter_id)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except ProjectServiceError as exc:
            raise _conflict(str(exc)) from exc
        return {"chapter_id": chapter_id, "message": "已恢复到原来的位置。"}

    @router.get("/projects/{project_id}/recycle-bin")
    def list_recycle_bin(request: Request, project_id: str) -> dict:
        """回收站列表（K-3）。按删除时间倒序——最近删的最可能是误删。"""
        service = _service(request)
        try:
            items = service.list_deleted_chapters(project_id)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        return {
            "project_id": project_id,
            "items": items,
            "message": (
                "回收站是空的。" if not items
                else f"回收站里有 {len(items)} 章，恢复后会回到原来的位置。"
            ),
        }

    # ========================================================================
    # 章节级目标字数（迁移 027）
    # ========================================================================

    @router.get(
        "/chapters/{chapter_id}/target-words", response_model=ChapterTargetWordsView
    )
    def get_chapter_target_words(request: Request, chapter_id: str) -> ChapterTargetWordsView:
        try:
            return _service(request).get_chapter_target_words(chapter_id)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc

    @router.put(
        "/chapters/{chapter_id}/target-words", response_model=ChapterTargetWordsView
    )
    def set_chapter_target_words(
        request: Request, chapter_id: str, payload: ChapterTargetWordsRequest
    ) -> ChapterTargetWordsView:
        """设定本章写多少字；`target_words: null` 回到跟随作品默认。

        单独一个端点而不并进 `PATCH /chapters/{id}`：那条走正文乐观锁
        （expected_updated_at），而目标字数与正文无关，不该因为编辑器里
        有未保存的正文就被 409 拒掉，也不该推进正文的锁基线。
        """
        try:
            return _service(request).set_chapter_target_words(
                chapter_id, payload.target_words
            )
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except ProjectServiceError as exc:
            raise _bad_request(str(exc)) from exc

    # ========================================================================
    # 章节目标清单（迁移 014）
    # ========================================================================

    @router.get("/chapters/{chapter_id}/goal", response_model=ChapterGoalView)
    def get_chapter_goal(request: Request, chapter_id: str) -> ChapterGoalView:
        """章节目标：自由文本 + 勾选清单。

        两者并存。勾选状态只由用户改，不做 AI 自动判定——
        「这条写到了没有」是判断而不是确定性计算，自动勾选等于把模型意见
        显示成事实（迁移 014 文件头）。
        """
        try:
            return _service(request).get_chapter_goal(chapter_id)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc

    @router.post(
        "/chapters/{chapter_id}/goal/items",
        response_model=ChapterGoalView,
        status_code=201,
    )
    def add_goal_item(
        request: Request, chapter_id: str, payload: GoalItemCreateRequest
    ) -> ChapterGoalView:
        """追加一条目标。返回整份清单，省掉前端再取一次。"""
        try:
            return _service(request).add_goal_item(chapter_id, payload)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except ProjectServiceError as exc:
            raise _bad_request(str(exc)) from exc

    @router.patch("/goal-items/{item_id}", response_model=ChapterGoalView)
    def update_goal_item(
        request: Request, item_id: str, payload: GoalItemUpdateRequest
    ) -> ChapterGoalView:
        """改一条目标：内容、勾选、位置。三者可单独改。

        路径不带 chapter_id：item_id 已经唯一确定了它属于哪一章，
        再要一个 chapter_id 就多了一处可能对不上的地方。
        """
        try:
            return _service(request).update_goal_item(item_id, payload)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except ProjectServiceError as exc:
            raise _bad_request(str(exc)) from exc

    @router.delete("/goal-items/{item_id}", response_model=ChapterGoalView)
    def delete_goal_item(request: Request, item_id: str) -> ChapterGoalView:
        try:
            return _service(request).delete_goal_item(item_id)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except ProjectServiceError as exc:
            raise _bad_request(str(exc)) from exc

    @router.post("/chapters/{chapter_id}/goal/split", response_model=ChapterGoalView)
    def split_goal_text(request: Request, chapter_id: str) -> ChapterGoalView:
        """把自由文本目标按行拆成清单项。由用户显式触发。

        不在读取时自动拆：把一段散文静默切成条目会产出一堆读不通的项。
        `chapter_goal` 原文保留，拆得不满意时删掉条目就回到原状。
        """
        try:
            return _service(request).split_goal_text_into_items(chapter_id)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except ProjectServiceError as exc:
            raise _conflict(str(exc)) from exc

    @router.get("/chapters/{chapter_id}/versions", response_model=list[ChapterVersionView])
    def list_versions(request: Request, chapter_id: str) -> list[ChapterVersionView]:
        """章节历史版本（规格 26.2）。不含正文，正文由详情接口单独取。"""
        try:
            return _service(request).list_chapter_versions(chapter_id)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc

    @router.post("/chapters/{chapter_id}/versions/diff", response_model=ChapterDiffView)
    def diff_versions(
        request: Request, chapter_id: str, payload: ChapterDiffRequest
    ) -> ChapterDiffView:
        """两版正文比对（规格 25.1「所有 AI 修改先显示 diff」）。

        必须注册在 `/versions/{version_id}` **之前**：两条路径都能匹配
        `/versions/diff`，FastAPI 按注册顺序取第一条命中的。虽然方法不同
        （POST vs GET）不会真撞上，但把顺序摆对能省掉后来人一次困惑。
        """
        try:
            return _service(request).diff_chapter_versions(chapter_id, payload)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc

    @router.get(
        "/chapters/{chapter_id}/versions/{version_id}",
        response_model=ChapterVersionDetailView,
    )
    def get_version(
        request: Request, chapter_id: str, version_id: str
    ) -> ChapterVersionDetailView:
        """单条历史版本，含完整正文。"""
        try:
            return _service(request).get_chapter_version(chapter_id, version_id)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc

    @router.post(
        "/chapters/{chapter_id}/versions/{version_id}/restore",
        response_model=ChapterRestoreView,
    )
    def restore_version(
        request: Request, chapter_id: str, version_id: str
    ) -> ChapterRestoreView:
        """回滚到某个历史版本（规格 30.5：重写正文前必须先确认）。

        只写 `draft_content`，不动正式正文——已提交章节的正文是 Canon，
        覆盖它等于绕过 Canon 变更确认流程（最高原则 11、12）。
        回滚前会把当前内容留成一条版本快照，见服务层说明。

        用户确认由前端负责（本接口一调用即执行）。
        """
        try:
            return _service(request).restore_chapter_version(chapter_id, version_id)
        except ProjectNotFoundError as exc:
            raise _not_found(str(exc)) from exc
        except ProjectServiceError as exc:
            raise _conflict(str(exc)) from exc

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
