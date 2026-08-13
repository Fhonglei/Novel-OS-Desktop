"""Lorebook 业务服务。

规格依据：第 11.1 节（条目字段）、第 11.2 节（标签命中与 always_on 的注入）、
第 26.3 节（三个接口）。

## 与 BibleService 相同的纪律

**不写数据库。** 所有写入调 `StateManager`，本模块不构造 SQL。
架构守卫会检查这一点。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from database.repositories import (
    BibleRepository,
    ChapterRepository,
    LorebookRepository,
    ProjectRepository,
)
from database.state_manager import CanonWriteError, StateManager
from schemas.lorebook import (
    LorebookCreateRequest,
    LorebookEntryView,
    LorebookMatchExplanation,
    LorebookScope,
    LorebookUpdateRequest,
)
from utils.tokens import DEFAULT_ESTIMATOR, TokenEstimator

logger = logging.getLogger("novel_os.services.lorebook")


class LorebookServiceError(RuntimeError):
    """业务规则拒绝了这次操作。面向用户的信息必须是中文（规格 23.1）。"""


class LorebookNotFoundError(LorebookServiceError):
    pass


class LorebookProjectMissingError(LorebookServiceError):
    """引用的项目不存在。单独一个类型好让 API 层映射成 404 而非 400。"""


class LorebookService:
    """Lorebook 的读写门面。"""

    def __init__(self, db: Any, *, estimator: TokenEstimator | None = None) -> None:
        self._state = StateManager(db)
        self._lorebook = LorebookRepository(db)
        self._projects = ProjectRepository(db)
        self._bible = BibleRepository(db)
        self._chapters = ChapterRepository(db)
        self._estimator: TokenEstimator = estimator or DEFAULT_ESTIMATOR

    # ========================================================================
    # 读
    # ========================================================================

    def list_entries(
        self, project_id: str, *, enabled_only: bool = False
    ) -> list[LorebookEntryView]:
        """项目内条目，按 weight 降序（规格 26.3 `GET /api/projects/{id}/lorebook`）。

        管理界面默认要看到禁用的条目——否则用户找不到自己停用过什么。
        """
        self._require_project(project_id)
        return [
            self._to_view(row)
            for row in self._lorebook.list_by_project(project_id, enabled_only=enabled_only)
        ]

    def get_entry(self, entry_id: str) -> LorebookEntryView:
        row = self._lorebook.get(entry_id)
        if row is None:
            raise LorebookNotFoundError(f"Lorebook 条目 {entry_id} 不存在。")
        return self._to_view(row)

    def list_tags(self, project_id: str) -> list[dict[str, Any]]:
        self._require_project(project_id)
        return self._lorebook.list_tags(project_id)

    def get_stats(self, project_id: str) -> dict[str, int]:
        self._require_project(project_id)
        return self._lorebook.count_by_project(project_id)

    def explain_matches(
        self, project_id: str, tags: list[str]
    ) -> list[LorebookMatchExplanation]:
        """逐条解释「给定这些标签，哪些条目会被注入、为什么」。

        规格 18.1 右栏有「上下文来源清单」。只给最终结果不给原因，
        用户遇到「我加的设定为什么没生效」时只能靠猜。
        """
        self._require_project(project_id)
        wanted = {tag.strip() for tag in tags if tag and tag.strip()}

        explanations: list[LorebookMatchExplanation] = []
        for row in self._lorebook.list_by_project(project_id):
            entry_tags = set(row["tags"])
            hit = sorted(entry_tags & wanted)

            if not row["enabled"]:
                explanations.append(LorebookMatchExplanation(
                    entry_id=row["entry_id"], title=row["title"],
                    matched=False, match_kind="none",
                    reason="这条已被禁用。启用后才会参与匹配。",
                ))
            elif hit:
                explanations.append(LorebookMatchExplanation(
                    entry_id=row["entry_id"], title=row["title"],
                    matched=True, match_kind="tagged", matched_tags=hit,
                ))
            elif row["always_on"]:
                explanations.append(LorebookMatchExplanation(
                    entry_id=row["entry_id"], title=row["title"],
                    matched=True, match_kind="always_on",
                ))
            elif not entry_tags:
                explanations.append(LorebookMatchExplanation(
                    entry_id=row["entry_id"], title=row["title"],
                    matched=False, match_kind="none",
                    reason="这条既没有触发标签，也不是常驻注入，永远不会被匹配到。",
                ))
            else:
                explanations.append(LorebookMatchExplanation(
                    entry_id=row["entry_id"], title=row["title"],
                    matched=False, match_kind="none",
                    reason=(
                        f"本次标签（{'、'.join(sorted(wanted)) or '无'}）"
                        f"未命中这条的触发标签（{'、'.join(sorted(entry_tags))}）。"
                    ),
                ))

        return explanations

    # ========================================================================
    # 写：全部经 StateManager
    # ========================================================================

    def create_entry(
        self, project_id: str, request: LorebookCreateRequest
    ) -> LorebookEntryView:
        """新建条目（规格 26.3 `POST /api/projects/{id}/lorebook`）。"""
        self._require_project(project_id)
        self._validate_scope_ref(project_id, request.scope, request.scope_ref_id)

        if request.source_asset_id and self._bible.get(request.source_asset_id) is None:
            raise LorebookServiceError(
                f"来源设定 {request.source_asset_id} 不存在，或已被拒绝 / 删除。"
            )

        try:
            entry_id = self._state.create_lorebook_entry(
                project_id=project_id,
                title=request.title,
                content=request.content,
                tags=request.tags,
                weight=request.weight,
                scope=request.scope.value,
                scope_ref_id=request.scope_ref_id,
                always_on=request.always_on,
                max_tokens=request.max_tokens,
                enabled=request.enabled,
                source_asset_id=request.source_asset_id,
            )
        except CanonWriteError as exc:
            raise LorebookServiceError(str(exc)) from exc

        return self.get_entry(entry_id)

    def update_entry(
        self, entry_id: str, request: LorebookUpdateRequest
    ) -> LorebookEntryView:
        """修改条目（规格 26.3 `PUT /api/lorebook/{entry_id}`）。"""
        current = self.get_entry(entry_id)

        # 用合并后的值做可达性与范围校验：只改 always_on 为 false 时，
        # 必须看库里现有的 tags 是否为空，否则会留下一条永远不被注入的条目。
        merged_tags = current.tags if request.tags is None else request.tags
        merged_always_on = (
            current.always_on if request.always_on is None else request.always_on
        )
        if not [t for t in merged_tags if t.strip()] and not merged_always_on:
            raise LorebookServiceError(
                "改完之后这条设定既没有触发标签，也不是常驻注入，"
                "将永远不会进入上下文。请保留至少一个标签，或让它常驻注入。"
            )

        merged_scope = request.scope or current.scope
        merged_ref = (
            None if request.clear_scope_ref
            else (request.scope_ref_id or current.scope_ref_id)
        )
        self._validate_scope_ref(current.project_id, merged_scope, merged_ref)

        try:
            self._state.update_lorebook_entry(
                entry_id,
                title=request.title,
                content=request.content,
                tags=request.tags,
                weight=request.weight,
                scope=request.scope.value if request.scope else None,
                scope_ref_id=request.scope_ref_id,
                clear_scope_ref=request.clear_scope_ref,
                always_on=request.always_on,
                max_tokens=request.max_tokens,
                clear_max_tokens=request.clear_max_tokens,
                enabled=request.enabled,
            )
        except CanonWriteError as exc:
            raise LorebookServiceError(str(exc)) from exc

        return self.get_entry(entry_id)

    def delete_entry(self, entry_id: str) -> None:
        """删除条目（硬删除）。

        与 Story Bible 资产的软删除不同：Lorebook 是注入规则，没有下游外键
        引用它，也没有变更历史要保护。删掉一条注入规则不会丢失任何事实。

        只想临时停用应该用 `enabled=false`——这一点在接口返回的提示里说明。
        """
        self.get_entry(entry_id)
        try:
            self._state.delete_lorebook_entry(entry_id)
        except CanonWriteError as exc:
            raise LorebookServiceError(str(exc)) from exc

    # ========================================================================
    # 内部
    # ========================================================================

    def _require_project(self, project_id: str) -> None:
        if not self._projects.exists(project_id):
            raise LorebookProjectMissingError(f"项目 {project_id} 不存在。")

    def _validate_scope_ref(
        self, project_id: str, scope: LorebookScope, scope_ref_id: str | None
    ) -> None:
        """校验 scope_ref_id 真的指向一个存在的卷或章节。

        指向不存在的卷会让这条设定在任何章节都匹配不上，等于被静默禁用
        —— 而用户会以为它生效了（规格 23.1 不允许静默失败）。
        """
        if scope is LorebookScope.GLOBAL or not scope_ref_id:
            return

        if scope is LorebookScope.VOLUME:
            volume = self._projects.get_volume(scope_ref_id)
            if volume is None:
                raise LorebookServiceError(f"卷 {scope_ref_id} 不存在。")
            if volume["project_id"] != project_id:
                raise LorebookServiceError(
                    f"卷 {scope_ref_id} 属于另一个项目，不能作为本项目条目的注入范围。"
                )
        else:  # CHAPTER
            chapter = self._chapters.get(scope_ref_id)
            if chapter is None:
                raise LorebookServiceError(f"章节 {scope_ref_id} 不存在。")
            if chapter["project_id"] != project_id:
                raise LorebookServiceError(
                    f"章节 {scope_ref_id} 属于另一个项目，"
                    "不能作为本项目条目的注入范围。"
                )

    def _to_view(self, row: dict[str, Any]) -> LorebookEntryView:
        content = row["content"]
        return LorebookEntryView(
            entry_id=row["entry_id"],
            project_id=row["project_id"],
            title=row["title"],
            content=content,
            tags=row["tags"],
            weight=row["weight"],
            scope=LorebookScope(row["scope"]),
            scope_ref_id=row["scope_ref_id"],
            always_on=row["always_on"],
            max_tokens=row["max_tokens"],
            enabled=row["enabled"],
            source_asset_id=row["source_asset_id"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            # 让用户填写时就知道这条会占多少预算，而不是等生成后
            # 从 truncated_sources 里发现它被裁了。
            estimated_tokens=self._estimator.estimate(f"[{row['title']}] {content}"),
        )
