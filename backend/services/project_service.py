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
    ChapterStatus,
    ChapterVersionView,
    ChapterView,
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

logger = logging.getLogger("novel_os.services.project")

#: 规格 29.3：「严重超短（低于目标 50%）判为 blocker，说明写手没写完」。
SEVERELY_SHORT_RATIO = 0.5


class ProjectServiceError(RuntimeError):
    """业务规则拒绝了这次操作。面向用户的信息必须是中文（规格 23.1）。"""


class ProjectNotFoundError(ProjectServiceError):
    pass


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
        self._state = StateManager(db)
        self._projects = ProjectRepository(db)
        self._chapters = ChapterRepository(db)

    # ========================================================================
    # 项目
    # ========================================================================

    def list_projects(self) -> list[ProjectView]:
        return [self._project_view(row) for row in self._projects.list_all()]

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

        changes = request.model_dump(exclude_none=True)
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
            report = build_word_count_report(
                word_count=row["word_count"],
                target_words=project["chapter_target_words"],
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
