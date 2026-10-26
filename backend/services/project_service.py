"""项目、卷、章节业务服务。

规格依据：
- 第 26.2 节：项目与章节接口。
- 第 29.2 节：项目级创作参数。
- 第 29.3 节：字数控制。字数是确定性任务，用代码统计，不做成 Agent。
- 第 22 章 Phase 3 完成标准：「项目创建与创作参数」。

## 与 BibleService 相同的纪律

**不写数据库。** 所有写入调 `StateManager`。本模块不构造 SQL，
架构守卫会检查这一点。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from database.repositories import ChapterRepository, ProjectRepository
from database.state_manager import CanonWriteError, StateManager, count_chinese_words
from schemas.project import (
    ChapterDiffView,
    ChapterGoalView,
    ChapterRestoreView,
    ChapterStatus,
    ChapterTargetWordsView,
    ChapterVersionDetailView,
    ChapterVersionView,
    ChapterView,
    DiffLineView,
    DiffSideKind,
    DiffSideRef,
    GoalItemView,
    PovMode,
    ProjectCreateRequest,
    ProjectUpdateRequest,
    ProjectView,
    VolumeCreateRequest,
    VolumeStatus,
    VolumeUpdateRequest,
    VolumeView,
    WordCountReport,
)
from services.text_diff import diff_text

logger = logging.getLogger("novel_os.services.project")

#: 规格 29.3：「严重超短（低于目标 50%）判为 blocker，说明写手没写完」。
SEVERELY_SHORT_RATIO = 0.5


class ProjectServiceError(RuntimeError):
    """业务规则拒绝了这次操作。面向用户的信息必须是中文（规格 23.1）。"""


class ProjectNotFoundError(ProjectServiceError):
    pass


class ChapterConflictError(ProjectServiceError):
    """乐观锁拒绝：章节在调用方读取之后被别处改过。

    单独成类是为了让路由层映射成 409 + 专属错误码——前端要靠错误码
    把它与普通保存失败区分开（走冲突处理而不是重试）。
    """


def build_word_count_report(
    *, word_count: int, target_words: int, tolerance: float
) -> WordCountReport:
    """字数与目标的对照（规格 29.3）。

    三档判定：
    - 在容差内 → ok
    - 低于目标 50% → severely_short（规格 29.3 判为 blocker，写手没写完）
    - 其余超出容差 → too_short / too_long（规格 29.3 判为 minor Finding）

    本函数只算并给结论，不生成 Finding——Finding 属于审校流程（Phase 8）。
    """
    min_acceptable = int(target_words * (1 - tolerance))
    max_acceptable = int(target_words * (1 + tolerance))
    within = min_acceptable <= word_count <= max_acceptable

    if within:
        verdict = "ok"
        message = f"实际 {word_count} 字，目标 {target_words} 字，在允许偏差范围内。"
    elif word_count < target_words * SEVERELY_SHORT_RATIO:
        verdict = "severely_short"
        message = (
            f"实际 {word_count} 字，不到目标 {target_words} 字的一半。"
            "这通常意味着正文没写完，需要检查而不是直接提交。"
        )
    elif word_count < min_acceptable:
        verdict = "too_short"
        message = (
            f"实际 {word_count} 字，低于允许下限 {min_acceptable} 字"
            f"（目标 {target_words} 字，容差 ±{tolerance:.0%}）。"
        )
    else:
        verdict = "too_long"
        message = (
            f"实际 {word_count} 字，高于允许上限 {max_acceptable} 字"
            f"（目标 {target_words} 字，容差 ±{tolerance:.0%}）。"
        )

    return WordCountReport(
        word_count=word_count,
        target_words=target_words,
        tolerance=tolerance,
        min_acceptable=min_acceptable,
        max_acceptable=max_acceptable,
        within_tolerance=within,
        verdict=verdict,
        message=message,
    )


class ProjectService:
    """项目、卷、章节的读写门面。"""

    def __init__(self, db: Any) -> None:
        self._db = db
        self._state = StateManager(db)
        self._projects = ProjectRepository(db)
        self._chapters = ChapterRepository(db)

    # ========================================================================
    # 项目
    # ========================================================================

    def list_projects(self, *, include_hidden: bool = False) -> list[ProjectView]:
        return [self._project_view(row) for row in self._projects.list_all(include_hidden=include_hidden)]

    def set_project_visibility(self, project_id: str, is_hidden: bool) -> ProjectView:
        self._require_project(project_id)
        try:
            from services.workspace_invocation import require_invocation, record_operation_receipt
            with self._db.transaction():
                invocation = require_invocation(self._db)
                # 隐藏入口由当前助手发起时只排除它本身；创作子任务与其他任务仍须结束。
                self._state.set_project_visibility(project_id, is_hidden, control_job_id=invocation["task_id"] if invocation else None)
                result = self.get_project(project_id)
                record_operation_receipt(self._db, result.model_dump(mode="json"))
        except CanonWriteError as exc:
            raise ProjectServiceError(str(exc)) from exc
        return result

    def move_chapter(self, chapter_id: str, volume_id: str, expected_volume_id: str) -> ChapterView:
        try:
            self._state.move_uncommitted_chapter(chapter_id, volume_id, expected_volume_id)
        except CanonWriteError as exc:
            raise ProjectServiceError(str(exc)) from exc
        return self.get_chapter(chapter_id)

    def get_project(self, project_id: str) -> ProjectView:
        row = self._projects.get(project_id)
        if row is None:
            raise ProjectNotFoundError(f"项目 {project_id} 不存在。")
        stats = self._projects.get_stats(project_id)
        return self._project_view({**row, **stats})

    def create_project(self, request: ProjectCreateRequest) -> ProjectView:
        """新建项目（规格 26.2 `POST /api/projects`、29.2 创作参数）。

        创作参数的范围校验已在 DTO 完成。未提供的字段用数据库默认值。
        """
        params = request.model_dump(exclude={"title"}, exclude_none=True)
        params = self._serialize_params(params)
        try:
            project_id = self._state.create_project(title=request.title, **params)
        except CanonWriteError as exc:
            raise ProjectServiceError(str(exc)) from exc
        return self.get_project(project_id)

    def update_project(self, project_id: str, request: ProjectUpdateRequest) -> ProjectView:
        """修改项目与创作参数（规格 26.2 `PUT /api/projects/{id}`）。

        跨字段校验要拿合并后的值来做：只传 `scenes_per_chapter_min` 时，
        必须和库里现有的 `max` 比，否则「下限不得大于上限」这条规则
        在单字段更新时形同虚设。
        """
        current = self._projects.get(project_id)
        if current is None:
            raise ProjectNotFoundError(f"项目 {project_id} 不存在。")

        # 省略字段维持原值；两个可空上限允许用显式 null 清空。
        # 其余字段延续旧接口的 null = 不修改语义，避免写入非空数据库列。
        nullable_fields = {"target_total_words", "chapter_token_budget"}
        changes = {
            key: value
            for key, value in request.model_dump(exclude_unset=True).items()
            if value is not None or key in nullable_fields
        }
        if not changes:
            return self.get_project(project_id)

        merged_min = changes.get(
            "scenes_per_chapter_min", current["scenes_per_chapter_min"]
        )
        merged_max = changes.get(
            "scenes_per_chapter_max", current["scenes_per_chapter_max"]
        )
        if merged_min > merged_max:
            raise ProjectServiceError(
                f"每章场景数下限（{merged_min}）会大于上限（{merged_max}）。"
                "请同时调整两者，或只把下限设为不超过上限的值。"
            )

        try:
            self._state.update_project(project_id, **self._serialize_params(changes))
        except CanonWriteError as exc:
            raise ProjectServiceError(str(exc)) from exc

        return self.get_project(project_id)

    # ========================================================================
    # 卷
    # ========================================================================

    def list_volumes(self, project_id: str) -> list[VolumeView]:
        self._require_project(project_id)
        return [self._volume_view(row) for row in self._projects.list_volumes(project_id)]

    def create_volume(self, project_id: str, request: VolumeCreateRequest) -> VolumeView:
        """新建卷（规格 26.2 `POST /api/projects/{id}/volumes`）。

        `volume_number` 留空时自动取下一个可用卷号。
        """
        self._require_project(project_id)
        number = request.volume_number or self._projects.get_next_volume_number(project_id)

        try:
            volume_id = self._state.create_volume(
                project_id=project_id,
                volume_number=number,
                title=request.title,
                summary=request.summary,
            )
        except CanonWriteError as exc:
            raise ProjectServiceError(str(exc)) from exc

        return self.get_volume(volume_id)

    def get_volume(self, volume_id: str) -> VolumeView:
        row = self._projects.get_volume(volume_id)
        if row is None:
            raise ProjectNotFoundError(f"卷 {volume_id} 不存在。")
        chapters = self._chapters.list_by_volume(volume_id)
        return self._volume_view(
            {
                **row,
                "chapter_count": len(chapters),
                "committed_word_count": sum(
                    c["word_count"] for c in chapters if c["status"] == "committed"
                ),
            }
        )

    def update_volume(self, volume_id: str, request: VolumeUpdateRequest) -> VolumeView:
        if self._projects.get_volume(volume_id) is None:
            raise ProjectNotFoundError(f"卷 {volume_id} 不存在。")
        try:
            self._state.update_volume(
                volume_id,
                title=request.title,
                summary=request.summary,
                status=request.status.value if request.status else None,
            )
        except CanonWriteError as exc:
            raise ProjectServiceError(str(exc)) from exc
        return self.get_volume(volume_id)

    # ========================================================================
    # 章节
    # ========================================================================

    def list_chapters(self, volume_id: str) -> list[ChapterView]:
        """列出某卷章节（规格 26.2 `GET /api/volumes/{id}/chapters`）。

        不含正文：几百章 × 几千字会让响应体到几 MB。
        """
        if self._projects.get_volume(volume_id) is None:
            raise ProjectNotFoundError(f"卷 {volume_id} 不存在。")
        return [
            self._chapter_view(row, include_content=False)
            for row in self._chapters.list_by_volume(volume_id)
        ]

    def get_chapter(self, chapter_id: str, *, include_content: bool = True) -> ChapterView:
        """取章节详情（规格 26.2 `GET /api/chapters/{id}`）。

        含字数对照（规格 29.3）：目标字数取自所属项目的创作参数。
        """
        row = self._chapters.get(chapter_id)
        if row is None:
            raise ProjectNotFoundError(f"章节 {chapter_id} 不存在。")

        project = self._projects.get(row["project_id"])
        report: WordCountReport | None = None
        if project is not None and row["word_count"] > 0:
            # 与写手收到的是同一个数：本章设过就用本章的（迁移 027）。
            # 此前一律拿作品默认比，本章设成 5000、写出 4800 会被判「超长」。
            target, _source = self._chapters.effective_target_words(chapter_id, project)
            report = build_word_count_report(
                word_count=row["word_count"],
                target_words=target or project["chapter_target_words"],
                tolerance=project["chapter_word_tolerance"],
            )

        return self._chapter_view(
            row, include_content=include_content, word_count_report=report
        )

    def create_chapter(self, volume_id: str, request: Any) -> ChapterView:
        """新建章节（规格 26.2 `POST /api/volumes/{id}/chapters`）。

        `chapter_number` 留空时自动取项目内下一个可用章节号。
        章节号在整个项目内连续唯一，跨卷也不重复。
        """
        volume = self._projects.get_volume(volume_id)
        if volume is None:
            raise ProjectNotFoundError(f"卷 {volume_id} 不存在。")

        number = request.chapter_number or self._chapters.get_next_chapter_number(
            volume["project_id"]
        )

        try:
            chapter_id = self._state.create_chapter(
                volume_id=volume_id,
                chapter_number=number,
                title=request.title,
                chapter_goal=request.chapter_goal,
            )
        except CanonWriteError as exc:
            raise ProjectServiceError(str(exc)) from exc

        return self.get_chapter(chapter_id)

    def update_chapter(self, chapter_id: str, request: Any) -> ChapterView:
        """修改章节（规格 26.2 `PUT /api/chapters/{id}`）。

        三条写入路径分开走：
        - `content` → `save_chapter_content()`，生成历史版本，更新字数与 FTS5
        - `draft_content` → `save_chapter_draft()`，不生成版本，不进检索
        - 其余字段 → `update_chapter_meta()`

        分开是因为改标题不该在版本列表里留一条记录，而写正文必须留。
        """
        if self._chapters.get(chapter_id) is None:
            raise ProjectNotFoundError(f"章节 {chapter_id} 不存在。")

        # 乐观锁：调用方带了 base 就必须对上，对不上一个字段都不写。
        #
        # 比对用详情视图的 updated_at 而不是行里的原始字符串：请求里的值经
        # Pydantic 解析成 datetime，DB 行里是 utcnow_iso() 的文本，只有两边
        # 走同一条解析路径（ChapterView）才落在同一编码域；字符串直比会因
        # 格式差异（T/空格分隔、时区后缀写法）永远不等，闸就成了永远关着的门。
        #
        # 防的是浏览器模式的互踩：两个标签页开同一章、修订确认或 AI 生成
        # 改了草稿，此后「最后写入赢」会静默吃掉正文。前端的在场警告是预防，
        # 这里是兜底——预防靠广播，广播可以错过，落库前的这道必须过。
        #
        # 比对与三路写入包在同一个事务里：事务持有连接锁（`Database._lock`，
        # 且 BEGIN IMMEDIATE 立刻取写锁），比对通过到写完之间别的写入进不来。
        # 此前比对在事务外、三路写入各自一个事务——两个带同一 base 的请求
        # （FastAPI 同步路由跑在线程池里，是真并发）能同时通过比对再先后写入，
        # 后写者静默覆盖前写者；写到一半失败还会留下「标题改了、正文没改」。
        with self._db.transaction():
            if request.expected_updated_at is not None:
                current = self.get_chapter(chapter_id)
                if current.updated_at != request.expected_updated_at:
                    raise ChapterConflictError(
                        "这一章在你读取之后已被改动（另一个标签页、修订确认或 AI 生成"
                        "都会改它）。为避免互相覆盖，本次保存没有写入：请重新载入最新"
                        "内容；若当前编辑器里有要保留的文字，先复制一份再重新载入。"
                    )

            try:
                if (
                    request.title is not None
                    or request.chapter_goal is not None
                    or request.summary is not None
                    or request.status is not None
                ):
                    self._state.update_chapter_meta(
                        chapter_id,
                        title=request.title,
                        chapter_goal=request.chapter_goal,
                        summary=request.summary,
                        status=request.status.value if request.status else None,
                    )

                if request.draft_content is not None:
                    self._state.save_chapter_draft(chapter_id, request.draft_content)

                if request.content is not None:
                    self._state.save_chapter_content(
                        chapter_id,
                        request.content,
                        source="user",
                        source_detail="用户在编辑器中手动保存",
                    )
            except CanonWriteError as exc:
                raise ProjectServiceError(str(exc)) from exc

        return self.get_chapter(chapter_id)

    def delete_chapter(self, chapter_id: str, *, force: bool = False) -> None:
        """删除章节（规格 26.2 `DELETE /api/chapters/{id}`）。

        已提交章节默认拒绝：它的正文是 Canon，且事实事件、事实断言、
        历史版本都以 CASCADE 挂在它下面。要真删必须显式 `force=True`
        （规格 30.5：删除数据前必须先确认）。
        """
        if self._chapters.get(chapter_id) is None:
            raise ProjectNotFoundError(f"章节 {chapter_id} 不存在。")
        try:
            self._state.delete_chapter(chapter_id, force=force)
        except CanonWriteError as exc:
            raise ProjectServiceError(str(exc)) from exc

    def soft_delete_chapter(
        self, chapter_id: str, *, reason: str | None = None
    ) -> None:
        """把章节移进回收站（K-3）。

        与 `delete_chapter` 的区别不是「温和一点」，而是**可撤销**：
        正文与历史版本都还在，只是不再出现在卷章树、字数统计与全文检索里。

        只收未提交章节。已提交章节走 `delete_chapter(force=True)`——
        理由见 `StateManager` 回收站那段分节注释。
        """
        if self._chapters.get(chapter_id) is None:
            raise ProjectNotFoundError(f"章节 {chapter_id} 不存在。")
        try:
            self._state.soft_delete_chapter(chapter_id, reason=reason)
        except CanonWriteError as exc:
            raise ProjectServiceError(str(exc)) from exc

    def restore_chapter(self, chapter_id: str) -> None:
        """从回收站恢复章节（K-3）。"""
        if self._chapters.get(chapter_id) is None:
            raise ProjectNotFoundError(f"章节 {chapter_id} 不存在。")
        try:
            self._state.restore_chapter(chapter_id)
        except CanonWriteError as exc:
            raise ProjectServiceError(str(exc)) from exc

    def list_deleted_chapters(self, project_id: str) -> list[dict[str, Any]]:
        """回收站列表（K-3）。按删除时间倒序。"""
        if self._projects.get(project_id) is None:
            raise ProjectNotFoundError(f"项目 {project_id} 不存在。")
        return self._state.list_deleted_chapters(project_id)

    def list_chapter_versions(self, chapter_id: str) -> list[ChapterVersionView]:
        """章节历史版本（规格 26.2 `GET /api/chapters/{id}/versions`）。"""
        if self._chapters.get(chapter_id) is None:
            raise ProjectNotFoundError(f"章节 {chapter_id} 不存在。")
        return [
            ChapterVersionView(
                version_id=row["version_id"],
                version_number=row["version_number"],
                word_count=row["word_count"],
                source=row["source"],
                source_detail=row["source_detail"],
                created_at=datetime.fromisoformat(row["created_at"]),
            )
            for row in self._chapters.list_versions(chapter_id)
        ]

    # ========================================================================
    # 章节目标清单（迁移 014）
    # ========================================================================

    def get_chapter_goal(self, chapter_id: str) -> ChapterGoalView:
        """章节目标全貌：自由文本 + 勾选清单。"""
        chapter = self._chapters.get(chapter_id)
        if chapter is None:
            raise ProjectNotFoundError(f"章节 {chapter_id} 不存在。")

        goal_text = chapter["chapter_goal"] or None
        items = [self._to_goal_item(row) for row in self._chapters.list_goal_items(chapter_id)]
        done = sum(1 for item in items if item.done)

        # 空态要说清是哪一种空：没填过，与填了自由文本但还没拆成条目，
        # 对用户是两个不同的下一步。
        if not items and goal_text is None:
            message = "这一章还没有目标。写下要发生什么、要推进哪条线、要留下什么钩子。"
        elif not items:
            message = "这一章的目标是一段文字，还没有可勾选的条目。"
        elif done == len(items):
            message = f"{len(items)} 条目标全部勾完。"
        else:
            message = f"{len(items)} 条目标，已勾 {done} 条。"

        return ChapterGoalView(
            chapter_id=chapter_id,
            goal_text=goal_text,
            items=items,
            done_count=done,
            total_count=len(items),
            can_split_text=goal_text is not None and not items,
            message=message,
        )

    # ------------------------------------------------------------------
    # 章节级目标字数（迁移 027）
    # ------------------------------------------------------------------

    def get_chapter_target_words(self, chapter_id: str) -> ChapterTargetWordsView:
        row = self._chapters.get(chapter_id)
        if row is None:
            raise ProjectNotFoundError(f"章节 {chapter_id} 不存在。")
        project = self._projects.get(row["project_id"]) or {}
        default = int(project.get("chapter_target_words") or 0)
        own = self._chapters.get_target_words(chapter_id)
        if own is not None:
            message = (
                f"本章目标 {own} 字（单独设定）。写手按这个数写，字数判定也按它比；"
                f"作品默认是 {default} 字。"
            )
        else:
            message = f"本章跟随作品默认：{default} 字。作品默认改了，本章跟着变。"
        return ChapterTargetWordsView(
            chapter_id=chapter_id,
            target_words=own,
            default_target_words=default,
            effective_target_words=own if own is not None else default,
            source="chapter" if own is not None else "project",
            message=message,
        )

    def set_chapter_target_words(
        self, chapter_id: str, target_words: int | None
    ) -> ChapterTargetWordsView:
        if self._chapters.get(chapter_id) is None:
            raise ProjectNotFoundError(f"章节 {chapter_id} 不存在。")
        try:
            self._state.set_chapter_target_words(chapter_id, target_words)
        except CanonWriteError as exc:
            raise ProjectServiceError(str(exc)) from exc
        return self.get_chapter_target_words(chapter_id)

    def add_goal_item(self, chapter_id: str, request: Any) -> ChapterGoalView:
        if self._chapters.get(chapter_id) is None:
            raise ProjectNotFoundError(f"章节 {chapter_id} 不存在。")
        try:
            self._state.add_goal_item(chapter_id, request.text)
        except CanonWriteError as exc:
            raise ProjectServiceError(str(exc)) from exc
        return self.get_chapter_goal(chapter_id)

    def update_goal_item(self, item_id: str, request: Any) -> ChapterGoalView:
        row = self._chapters.get_goal_item(item_id)
        if row is None:
            raise ProjectNotFoundError(f"目标 {item_id} 不存在。")
        try:
            self._state.update_goal_item(
                item_id, text=request.text, done=request.done, position=request.position,
            )
        except CanonWriteError as exc:
            raise ProjectServiceError(str(exc)) from exc
        return self.get_chapter_goal(str(row["chapter_id"]))

    def delete_goal_item(self, item_id: str) -> ChapterGoalView:
        row = self._chapters.get_goal_item(item_id)
        if row is None:
            raise ProjectNotFoundError(f"目标 {item_id} 不存在。")
        chapter_id = str(row["chapter_id"])
        try:
            self._state.delete_goal_item(item_id)
        except CanonWriteError as exc:
            raise ProjectServiceError(str(exc)) from exc
        return self.get_chapter_goal(chapter_id)

    def split_goal_text_into_items(self, chapter_id: str) -> ChapterGoalView:
        """把自由文本目标按行拆成清单项。**由用户显式触发**。

        不在读取时自动做：把一段散文静默切成条目会产出一堆读不通的项，
        用户看到的是「系统把我写的东西弄乱了」（迁移 014 文件头）。

        已有条目时拒绝：那说明用户已经在用清单了，再拆一次会产生重复项。

        `chapter_goal` 保留不动。拆得不满意时删掉条目即可回到原状——
        如果顺手清掉原文，用户就没有退路了。
        """
        chapter = self._chapters.get(chapter_id)
        if chapter is None:
            raise ProjectNotFoundError(f"章节 {chapter_id} 不存在。")
        if self._chapters.list_goal_items(chapter_id):
            raise ProjectServiceError(
                "这一章已经有目标条目了。拆分只在还没有条目时可用，"
                "否则会产生重复项。"
            )

        text = chapter["chapter_goal"] or ""
        # 逐行拆，顺带剥掉常见的列表符号：用户手写清单时多半会带上它们，
        # 留着会让每一条前面多一个「- 」。
        lines = [
            stripped.lstrip("-*•·").lstrip("0123456789.、) ").strip()
            for line in text.split("\n")
            if (stripped := line.strip())
        ]
        lines = [line for line in lines if line]
        if not lines:
            raise ProjectServiceError("这一章的目标文本是空的，没有可拆的内容。")

        try:
            for line in lines:
                self._state.add_goal_item(chapter_id, line)
        except CanonWriteError as exc:
            raise ProjectServiceError(str(exc)) from exc
        return self.get_chapter_goal(chapter_id)

    @staticmethod
    def _to_goal_item(row: dict[str, Any]) -> GoalItemView:
        return GoalItemView(
            item_id=row["item_id"],
            chapter_id=row["chapter_id"],
            position=int(row["position"]),
            text=row["text"],
            done=bool(row["done"]),
            done_at=(
                datetime.fromisoformat(row["done_at"]) if row["done_at"] else None
            ),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def get_chapter_version(
        self, chapter_id: str, version_id: str
    ) -> ChapterVersionDetailView:
        """单条历史版本，含完整正文。

        必须校验这条版本确实属于该章节：只按 version_id 查会让任意章节的
        URL 都能取到任意版本的正文，而版本号在章节内才唯一——
        用户看到「第 3 版」却拿到别章的内容，比报错难查得多。
        """
        if self._chapters.get(chapter_id) is None:
            raise ProjectNotFoundError(f"章节 {chapter_id} 不存在。")
        row = self._chapters.get_version(version_id)
        if row is None or row["chapter_id"] != chapter_id:
            raise ProjectNotFoundError(
                f"版本 {version_id} 不存在，或不属于章节 {chapter_id}。"
            )
        return ChapterVersionDetailView(
            version_id=row["version_id"],
            chapter_id=row["chapter_id"],
            version_number=row["version_number"],
            word_count=row["word_count"],
            source=row["source"],
            source_detail=row["source_detail"],
            created_at=datetime.fromisoformat(row["created_at"]),
            content=row["content"] or "",
        )

    def restore_chapter_version(
        self, chapter_id: str, version_id: str
    ) -> ChapterRestoreView:
        """回滚到某个历史版本（规格 30.5：重写正文前必须先确认）。

        两步，顺序不能颠倒：

        1. 把当前编辑器内容留成一条版本快照。正常写作时内容全在
           `draft_content`，而草稿不产生版本，所以不留快照就会把用户尚未
           成为版本的全部草稿抹掉且无从恢复。
        2. 把目标版本内容写进 `draft_content`。

        **不动 `content`**：已提交章节的正文是 Canon，覆盖它等于绕过 Canon
        变更确认流程（最高原则 11、12）。回滚后的内容在草稿里，用户继续改，
        定稿仍走正常的正文保存与提交。
        """
        # 读取、保护快照与写回共用事务，避免自动保存插进两步之间而丢稿。
        with self._db.transaction():
            chapter = self._chapters.get(chapter_id)
            if chapter is None:
                raise ProjectNotFoundError(f"章节 {chapter_id} 不存在。")
            target = self.get_chapter_version(chapter_id, version_id)

            # 编辑器显示的是草稿优先，回滚要覆盖的也是它。
            #
            # 必须用 `is None` 而不是 `or`：草稿是**空串**与草稿**不存在**是两件事。
            # 前端读章节用的是 `draft_content ?? content`（空串保留），这里若用 `or`
            # 就会在用户清空全章后回退到正文，于是判成「与目标版本完全相同」，
            # 而编辑器里明明是空的——两边口径必须一致。
            current = (
                chapter["draft_content"]
                if chapter["draft_content"] is not None
                else (chapter["content"] or "")
            )

            if current == target.content:
                return ChapterRestoreView(
                    chapter_id=chapter_id,
                    restored_from_version_number=target.version_number,
                    snapshot_version_number=None,
                    snapshot_skipped_reason="当前内容与该版本完全相同，没有可回滚的差异。",
                    content=target.content,
                    word_count=count_chinese_words(target.content),
                    message=f"当前内容与第 {target.version_number} 版完全相同，未做改动。",
                )

            snapshot_number: int | None = None
            skipped_reason: str | None = None
            if current == "":
                skipped_reason = "回滚前没有内容，无需留存快照。"
            else:
                existing = self._chapters.find_version_number_by_content(chapter_id, current)
                if existing is not None:
                    # 连续回滚两次时，「当前内容」正是上一次取回的那一版，
                    # 再留一条就是纯重复记录。
                    skipped_reason = f"回滚前的内容已存为第 {existing} 版，未重复留存。"
                else:
                    snapshot_number = self._state.snapshot_chapter_text_as_version(
                        chapter_id, current,
                        source_detail=f"回滚到第 {target.version_number} 版之前的内容",
                    )

            try:
                self._state.save_chapter_draft(chapter_id, target.content)
            except CanonWriteError as exc:
                raise ProjectServiceError(str(exc)) from exc

            kept = (
                f"回滚前的内容已存为第 {snapshot_number} 版，可以再回滚回去。"
                if snapshot_number is not None
                else skipped_reason or ""
            )
            return ChapterRestoreView(
                chapter_id=chapter_id,
                restored_from_version_number=target.version_number,
                snapshot_version_number=snapshot_number,
                snapshot_skipped_reason=skipped_reason,
                content=target.content,
                word_count=count_chinese_words(target.content),
                # 说清「取回了什么」与「原来的东西去哪了」。只说前一半，
                # 用户会以为自己刚写的几千字没了。
                message=(
                    f"已把第 {target.version_number} 版的内容放进草稿。{kept}"
                    "正式正文未改动，定稿仍需保存正文或走提交流程。"
                ),
            )

    def diff_chapter_versions(
        self, chapter_id: str, request: Any
    ) -> ChapterDiffView:
        """两版正文比对（规格 25.1「所有 AI 修改先显示 diff」）。

        diff 是确定性任务，用普通代码算，不做成 Agent（规格 7.5）。
        算法与取舍见 `services/text_diff.py`。
        """
        chapter = self._chapters.get(chapter_id)
        if chapter is None:
            raise ProjectNotFoundError(f"章节 {chapter_id} 不存在。")

        left_text = self._diff_side_text(chapter_id, chapter, request.left)
        right_text = self._diff_side_text(chapter_id, chapter, request.right)
        result = diff_text(left_text, right_text)

        return ChapterDiffView(
            chapter_id=chapter_id,
            left=request.left,
            right=request.right,
            left_word_count=count_chinese_words(left_text),
            right_word_count=count_chinese_words(right_text),
            lines=[DiffLineView.model_validate(line.as_dict()) for line in result.lines],
            lines_added=result.lines_added,
            lines_removed=result.lines_removed,
            lines_changed=result.lines_changed,
            chars_inserted=result.chars_inserted,
            chars_deleted=result.chars_deleted,
            identical=result.identical,
        )

    def _diff_side_text(
        self, chapter_id: str, chapter: dict[str, Any], side: DiffSideRef
    ) -> str:
        """取比对一侧的正文。

        草稿为空时**不回退到正式正文**。回退会让「草稿还没写」显示成
        「草稿与正文完全相同」——那是两件完全不同的事，而后者会让用户
        以为自己已经把改动同步过去了（规格最高原则 13：草稿不是事实）。
        """
        if side.kind is DiffSideKind.VERSION:
            assert side.version_id is not None  # DiffSideRef 的校验器已保证
            return self.get_chapter_version(chapter_id, side.version_id).content
        if side.kind is DiffSideKind.DRAFT:
            return chapter["draft_content"] or ""
        return chapter["content"] or ""

    def count_words(self, text: str) -> int:
        """中文字数统计（规格 29.3）。

        直接暴露 State Manager 里的实现，供前端在保存前预览字数。
        确定性任务用代码实现，不做成 Agent（规格 7.5）。
        """
        return count_chinese_words(text)

    # ========================================================================
    # 内部
    # ========================================================================

    def _require_project(self, project_id: str) -> None:
        if not self._projects.exists(project_id):
            raise ProjectNotFoundError(f"项目 {project_id} 不存在。")

    @staticmethod
    def _serialize_params(params: dict[str, Any]) -> dict[str, Any]:
        """把枚举与布尔转成 SQLite 能存的形态。

        SQLite 没有布尔类型，schema 用 `INTEGER CHECK (col IN (0,1))`。
        Python 的 True 会被 sqlite3 存成 1，但显式转换让意图清楚，
        也避免枚举对象被当成字符串以外的东西写进去。
        """
        result: dict[str, Any] = {}
        for key, value in params.items():
            if isinstance(value, PovMode):
                result[key] = value.value
            elif isinstance(value, bool):
                result[key] = int(value)
            else:
                result[key] = value
        return result

    @staticmethod
    def _project_view(row: dict[str, Any]) -> ProjectView:
        return ProjectView(
            project_id=row["project_id"],
            is_hidden=bool(row.get("is_hidden", False)),
            title=row["title"],
            genre=row["genre"],
            target_total_words=row["target_total_words"],
            chapter_target_words=row["chapter_target_words"],
            chapter_word_tolerance=row["chapter_word_tolerance"],
            scenes_per_chapter_min=row["scenes_per_chapter_min"],
            scenes_per_chapter_max=row["scenes_per_chapter_max"],
            hook_required=bool(row["hook_required"]),
            pov_mode=PovMode(row["pov_mode"]),
            revision_max_rounds=row["revision_max_rounds"],
            candidate_count=row["candidate_count"],
            chapter_token_budget=row["chapter_token_budget"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            volume_count=int(row.get("volume_count", 0) or 0),
            chapter_count=int(row.get("chapter_count", 0) or 0),
            committed_chapter_count=int(row.get("committed_chapter_count", 0) or 0),
            committed_word_count=int(row.get("committed_word_count", 0) or 0),
        )

    @staticmethod
    def _volume_view(row: dict[str, Any]) -> VolumeView:
        return VolumeView(
            volume_id=row["volume_id"],
            project_id=row["project_id"],
            volume_number=row["volume_number"],
            title=row["title"],
            summary=row["summary"],
            status=VolumeStatus(row["status"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            chapter_count=int(row.get("chapter_count", 0) or 0),
            committed_word_count=int(row.get("committed_word_count", 0) or 0),
        )

    @staticmethod
    def _chapter_view(
        row: dict[str, Any],
        *,
        include_content: bool,
        word_count_report: WordCountReport | None = None,
    ) -> ChapterView:
        draft = row.get("draft_content")
        return ChapterView(
            chapter_id=row["chapter_id"],
            volume_id=row["volume_id"],
            project_id=row["project_id"],
            chapter_number=row["chapter_number"],
            title=row["title"],
            chapter_goal=row.get("chapter_goal"),
            word_count=row["word_count"],
            status=ChapterStatus(row["status"]),
            summary=row.get("summary"),
            committed_at=(
                datetime.fromisoformat(row["committed_at"])
                if row.get("committed_at")
                else None
            ),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            has_draft=(
                bool(row["has_draft"]) if "has_draft" in row else bool(draft)
            ),
            content=row.get("content") if include_content else None,
            draft_content=draft if include_content else None,
            word_count_report=word_count_report,
        )
