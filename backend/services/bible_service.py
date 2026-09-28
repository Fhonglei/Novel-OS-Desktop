"""Story Bible 业务服务。

规格依据：
- 第 10 章：16 类资产与三层分层。
- 第 10.1 节：Canon 只能由 State Manager 在用户确认后写入。
- 第 26.3 节：Story Bible 接口。
- 最高原则 12：Agent 只能输出结构化结果或变更提案，不能直接改 Canon。
- 最高原则 17：对话、头脑风暴、自然语言设定输入都不能自动污染小说记忆。

## 这一层负责什么

1. **按 asset_type 分派契约校验**（`schemas/bible.py` 的 `PAYLOAD_MODELS`）。
   这是「单表 + 类型化 JSON」方案能站住的前提。
2. **分层迁移规则的业务侧闸门**。State Manager 里也有一道同样的校验，
   查的是同一份 `ALLOWED_TRANSITIONS`。两道不是冗余：这一层能在
   写事务开始前给出更完整的上下文（当前允许迁移到哪些层），
   State Manager 那道是最后防线，保证任何调用路径都绕不过。
3. **提案流程**：创建、接受、拒绝。
4. **组装对外视图**，包括「这条资产当前允许迁移到哪些层」——
   让 UI 不必复制一份迁移规则（复制就会与后端不同步）。

## 这一层不做什么

**不写数据库。** 所有写入都调 `StateManager`。本模块没有 `Database.execute`
的调用，也不构造任何 SQL——有一条架构守卫测试扫 `services/` 与 `api/`，
断言它们不出现对 `bible_assets` 的 INSERT / UPDATE（规格最高原则 11）。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from database.repositories import AssetRecord, BibleRepository, ProjectRepository
from database.state_manager import (
    AssetStatusTransitionError,
    CanonWriteError,
    ConfirmedBy,
    StateManager,
)
from schemas.bible import (
    ALLOWED_TRANSITIONS,
    ASSET_TYPE_LABELS,
    CANON_FORBIDDEN_TYPES,
    GENERATION_VISIBLE_STATUSES,
    AssetHistoryEntry,
    AssetLifecycle,
    AssetPayloadError,
    AssetStatus,
    AssetType,
    AssetTypeSummary,
    AssetView,
    TagSummary,
    validate_payload,
)

logger = logging.getLogger("novel_os.services.bible")


class BibleServiceError(RuntimeError):
    """业务规则拒绝了这次操作。面向用户的信息必须是中文（规格 23.1）。"""


class AssetNotFoundError(BibleServiceError):
    """资产不存在，或已被拒绝 / 删除而不可见。"""


class ProjectMissingError(BibleServiceError):
    """引用的项目不存在。

    单独一个类型，好让 API 层把它映射成 404 而不是 400：
    「项目不存在」不是参数格式问题，改参数格式也没用。
    与 `services.project_service.ProjectNotFoundError` 分开定义，
    避免 Story Bible 这一层反向依赖项目服务的异常层级。
    """


class BibleService:
    """Story Bible 的读写门面。

    写入一律经 `StateManager`，本类不碰 SQL。
    """

    def __init__(self, db: Any) -> None:
        self._state = StateManager(db)
        self._bible = BibleRepository(db)
        self._projects = ProjectRepository(db)

    # ========================================================================
    # 读
    # ========================================================================

    def list_assets(
        self,
        project_id: str,
        asset_type: AssetType,
        *,
        status: AssetStatus | None = None,
        name_contains: str | None = None,
        tags: list[str] | None = None,
        match_all_tags: bool = False,
    ) -> list[AssetView]:
        """列出某类资产（规格 26.3 `GET /api/projects/{id}/bible/{asset_type}`）。

        `status=None` 返回全部三层：设定库浏览器要让用户看到待确认提案，
        否则「有哪些提案等着我处理」就无从得知。注入上下文的路径走
        `list_for_generation()`，那里只取 canon + plan。
        """
        self._require_project(project_id)

        if tags:
            records = self._bible.find_by_tags(
                project_id,
                tags,
                status=status.value if status else None,
                match_all=match_all_tags,
                asset_type=asset_type.value,
            )
            if name_contains:
                needle = name_contains.strip()
                records = [r for r in records if needle in r.name]
        else:
            records = self._bible.list_by_type(
                project_id,
                asset_type.value,
                status=status.value if status else None,
                name_contains=name_contains,
            )

        return [self._to_view(record) for record in records]

    def list_for_generation(
        self, project_id: str, asset_type: AssetType
    ) -> list[AssetView]:
        """取会影响后续生成的资产：canon + plan（规格 10.1 表格第 4 列）。

        Phase 4 的 Context Builder 用这个入口。`candidate` 绝不出现在
        结果里——一次随口的头脑风暴不该影响后续所有生成
        （规格最高原则 17）。
        """
        records = self._bible.list_generation_visible(project_id, asset_type.value)
        return [self._to_view(record) for record in records]

    def search_assets(self, project_id: str, query: str = "") -> list[AssetView]:
        """检索整部作品的设定名称、摘要和标签，包括大纲与待确认项。"""
        self._require_project(project_id)
        needle = query.strip().casefold()
        matches = []
        for asset_type in AssetType:
            for record in self._bible.list_by_type(project_id, asset_type.value):
                searchable = " ".join(
                    [record.name, record.summary or "", *record.tags]
                ).casefold()
                if not needle or needle in searchable:
                    matches.append(self._to_view(record))
        return matches

    def get_asset(self, asset_id: str, *, include_archived: bool = False) -> AssetView:
        """取单个资产。不存在或已移除时抛 `AssetNotFoundError`。"""
        record = (
            self._bible.get_including_archived(asset_id)
            if include_archived
            else self._bible.get(asset_id)
        )
        if record is None:
            raise AssetNotFoundError(
                f"设定 {asset_id} 不存在，或已被拒绝 / 删除。"
                "被移除的设定可以在回收站里查看与恢复。"
            )
        return self._to_view(record)

    def list_pending_proposals(
        self, project_id: str, *, asset_type: AssetType | None = None
    ) -> list[AssetView]:
        """待确认提案（规格 26.3 `GET /api/projects/{id}/proposals`）。"""
        self._require_project(project_id)
        records = self._bible.list_pending_proposals(
            project_id, asset_type=asset_type.value if asset_type else None
        )
        return [self._to_view(record) for record in records]

    def list_archived(
        self, project_id: str, *, lifecycle: AssetLifecycle | None = None
    ) -> list[AssetView]:
        """回收站：已拒绝与已删除的资产。"""
        self._require_project(project_id)
        if lifecycle is AssetLifecycle.ACTIVE:
            raise BibleServiceError(
                "回收站只列出已拒绝或已删除的设定。要看正常设定请用设定列表接口。"
            )
        records = self._bible.list_archived(
            project_id, lifecycle=lifecycle.value if lifecycle else None
        )
        return [self._to_view(record) for record in records]

    def get_history(self, asset_id: str) -> list[AssetHistoryEntry]:
        """变更历史（规格 26.3 `GET /api/bible/{type}/{id}/history`）。

        用 `get_including_archived` 校验存在性：资产被删除后，
        「它当时为什么被删」正是用户最需要查的信息。
        """
        if self._bible.get_including_archived(asset_id) is None:
            raise AssetNotFoundError(f"设定 {asset_id} 不存在，无法查看变更历史。")

        return [
            AssetHistoryEntry(
                history_id=row["history_id"],
                change_type=row["change_type"],
                old_status=AssetStatus(row["old_status"]) if row["old_status"] else None,
                new_status=AssetStatus(row["new_status"]) if row["new_status"] else None,
                changed_by=row["changed_by"],
                reason=row["reason"],
                chapter_id=row["chapter_id"],
                changed_at=datetime.fromisoformat(row["changed_at"]),
                payload_changed=bool(row["payload_changed"]),
            )
            for row in self._bible.get_history(asset_id)
        ]

    def summarize_types(self, project_id: str) -> list[AssetTypeSummary]:
        """16 类各自的数量统计。UI 左栏的设定树用它显示计数。

        返回全部 16 类，包括数量为 0 的——设定树要显示所有分类入口，
        否则用户不知道还能建哪些类型的设定。
        """
        self._require_project(project_id)
        counts = self._bible.count_by_type_and_status(project_id)
        return [
            AssetTypeSummary(
                asset_type=kind,
                label=ASSET_TYPE_LABELS[kind],
                canon_count=counts.get(kind.value, {}).get("canon", 0),
                plan_count=counts.get(kind.value, {}).get("plan", 0),
                candidate_count=counts.get(kind.value, {}).get("candidate", 0),
            )
            for kind in AssetType
        ]

    def list_tags(self, project_id: str) -> list[TagSummary]:
        """项目内全部标签及使用次数（规格 11.2 标签命中检索的入口）。"""
        self._require_project(project_id)
        return [
            TagSummary(tag=row["tag"], asset_count=int(row["asset_count"]))
            for row in self._bible.list_tags(project_id)
        ]

    def search_by_tags(
        self,
        project_id: str,
        tags: list[str],
        *,
        status: AssetStatus | None = None,
        match_all: bool = False,
        asset_type: AssetType | None = None,
    ) -> list[AssetView]:
        """跨类型的标签检索（规格 11.2 的主检索路径）。"""
        self._require_project(project_id)
        records = self._bible.find_by_tags(
            project_id,
            tags,
            status=status.value if status else None,
            match_all=match_all,
            asset_type=asset_type.value if asset_type else None,
        )
        return [self._to_view(record) for record in records]

    # ========================================================================
    # 写：全部经 StateManager
    # ========================================================================

    def create_asset(
        self,
        *,
        project_id: str,
        asset_type: AssetType,
        name: str,
        payload: dict[str, Any],
        summary: str | None = None,
        status: AssetStatus = AssetStatus.CANDIDATE,
        tags: list[str] | None = None,
        proposed_by_agent: str | None = None,
        proposed_in_run: str | None = None,
        reason: str | None = None,
        canon_since_chapter: int | None = None,
        confirmed_by: ConfirmedBy | None = None,
    ) -> AssetView:
        """新建资产（规格 26.3 `POST /api/projects/{id}/bible/{asset_type}`）。

        默认 `status='candidate'`。要直接建 Canon（用户手动表单录入，
        规格 5.1），调用方必须给 `confirmed_by='user'`——
        State Manager 会拦下没有确认来源的 Canon 写入（规格最高原则 12）。
        """
        self._require_project(project_id)
        validated = self._validate(asset_type, payload)

        if status is AssetStatus.CANON:
            if confirmed_by is None:
                raise BibleServiceError(
                    f"要直接把「{ASSET_TYPE_LABELS[asset_type]}」建为 Canon，"
                    "必须是用户确认的动作。Agent 生成的内容只能建为待确认提案"
                    "（规格最高原则 12）。"
                )
            if asset_type in CANON_FORBIDDEN_TYPES:
                raise BibleServiceError(
                    f"「{ASSET_TYPE_LABELS[asset_type]}」不能成为 Canon。"
                    "它是外部素材与灵感，不是小说内已确认的事实，"
                    "也不会被注入正文生成的上下文。"
                )

        try:
            asset_id = self._state.create_asset(
                project_id=project_id,
                asset_type=asset_type.value,
                name=name,
                payload=validated.model_dump(mode="json"),
                summary=summary,
                status=status.value,
                proposed_by_agent=proposed_by_agent,
                proposed_in_run=proposed_in_run,
                tags=tags,
                confirmed_by=confirmed_by,
                reason=reason,
                canon_since_chapter=canon_since_chapter,
            )
        except CanonWriteError as exc:
            raise BibleServiceError(str(exc)) from exc

        return self.get_asset(asset_id)

    def update_asset(
        self,
        asset_id: str,
        *,
        name: str | None = None,
        summary: str | None = None,
        payload: dict[str, Any] | None = None,
        tags: list[str] | None = None,
        reason: str | None = None,
        confirmed_by: ConfirmedBy = "user",
        chapter_id: str | None = None,
    ) -> AssetView:
        """修改资产（规格 26.3 `PUT /api/bible/{asset_type}/{asset_id}`）。

        改 Canon 资产要求 `reason`（State Manager 强制），
        因为没有原因的 Canon 变更在几十章后无法回溯。
        """
        current = self.get_asset(asset_id)

        validated_payload: dict[str, Any] | None = None
        if payload is not None:
            validated_payload = self._validate(
                current.asset_type, payload
            ).model_dump(mode="json")

        try:
            self._state.update_asset(
                asset_id,
                name=name,
                summary=summary,
                payload=validated_payload,
                tags=tags,
                confirmed_by=confirmed_by,
                reason=reason,
                chapter_id=chapter_id,
            )
        except CanonWriteError as exc:
            raise BibleServiceError(str(exc)) from exc

        return self.get_asset(asset_id)

    def accept_proposal(
        self,
        asset_id: str,
        *,
        target_status: AssetStatus = AssetStatus.CANON,
        reason: str | None = None,
        chapter_id: str | None = None,
        canon_since_chapter: int | None = None,
        payload: dict[str, Any] | None = None,
        confirmed_by: ConfirmedBy = "user",
    ) -> AssetView:
        """接受提案（规格 26.3 `POST /api/proposals/{id}/accept`）。

        默认接受为 `canon`。接受为「计划」时传 `target_status='plan'`
        （规格 10.1 允许 candidate → plan）。

        `payload` 可选：用户在确认界面改几个字后直接确认是常见操作，
        不该迫使他先调一次修改接口再调一次接受接口。
        """
        current = self.get_asset(asset_id)

        validated_payload: dict[str, Any] | None = None
        if payload is not None:
            validated_payload = self._validate(
                current.asset_type, payload
            ).model_dump(mode="json")

        # 迁移合法性在这里先查一次，好处是错误信息能带上「当前允许迁移到
        # 哪些层」，且不必开一次事务再回滚。State Manager 里还有一道，
        # 保证其他调用路径也绕不过。
        self._require_legal_transition(current, target_status)
        if target_status is AssetStatus.CANON:
            self._require_canon_allowed_type(current)

        try:
            self._state.change_asset_status(
                asset_id,
                target_status.value,
                confirmed_by=confirmed_by,
                reason=reason,
                chapter_id=chapter_id,
                canon_since_chapter=canon_since_chapter,
                new_payload=validated_payload,
            )
        except AssetStatusTransitionError as exc:
            raise BibleServiceError(str(exc)) from exc
        except CanonWriteError as exc:
            raise BibleServiceError(str(exc)) from exc

        logger.info(
            "提案 %s 已接受为 %s（来源 %s）", asset_id, target_status.value, confirmed_by
        )
        return self.get_asset(asset_id)

    def reject_proposal(
        self, asset_id: str, *, reason: str, confirmed_by: ConfirmedBy = "user"
    ) -> AssetView:
        """拒绝提案（规格 26.3 `POST /api/proposals/{id}/reject`）。

        不物理删除：保留记录便于回溯「当时否掉了什么」。
        拒绝后资产从待确认列表与所有正常查询里消失，可在回收站恢复。
        """
        self.get_asset(asset_id)  # 存在性与可见性校验

        if not reason.strip():
            raise BibleServiceError(
                "拒绝提案必须填写原因。几个月后再看到类似提案时，"
                "没有原因就无法判断当初为何否掉。"
            )

        try:
            self._state.reject_asset(asset_id, reason=reason, confirmed_by=confirmed_by)
        except CanonWriteError as exc:
            raise BibleServiceError(str(exc)) from exc

        return self.get_asset(asset_id, include_archived=True)

    def delete_asset(
        self, asset_id: str, *, reason: str | None = None, confirmed_by: ConfirmedBy = "user"
    ) -> AssetView:
        """删除资产（规格 26.3 `DELETE /api/bible/{asset_type}/{asset_id}`）。

        软删除，可恢复。理由见 `StateManager.delete_asset()`：
        `bible_assets` 是 `truth_events` 与 `fact_assertions` 的上游，
        硬删会静默连带删掉关于这个实体的全部事实与审计历史。
        """
        self.get_asset(asset_id)

        try:
            self._state.delete_asset(asset_id, confirmed_by=confirmed_by, reason=reason)
        except CanonWriteError as exc:
            raise BibleServiceError(str(exc)) from exc

        return self.get_asset(asset_id, include_archived=True)

    def restore_asset(
        self, asset_id: str, *, reason: str | None = None, confirmed_by: ConfirmedBy = "user"
    ) -> AssetView:
        """恢复被拒绝或已删除的资产。"""
        record = self._bible.get_including_archived(asset_id)
        if record is None:
            raise AssetNotFoundError(f"设定 {asset_id} 不存在，无法恢复。")
        if record.lifecycle == AssetLifecycle.ACTIVE.value:
            raise BibleServiceError("这条设定未被拒绝或删除，无需恢复。")

        try:
            self._state.restore_asset(asset_id, confirmed_by=confirmed_by, reason=reason)
        except CanonWriteError as exc:
            raise BibleServiceError(str(exc)) from exc

        return self.get_asset(asset_id)

    def set_tags(
        self, asset_id: str, tags: list[str], *, confirmed_by: ConfirmedBy = "user"
    ) -> AssetView:
        """整体替换标签（规格 11.2 标签命中检索的数据来源）。"""
        self.get_asset(asset_id)
        try:
            self._state.set_asset_tags(asset_id, tags, confirmed_by=confirmed_by)
        except CanonWriteError as exc:
            raise BibleServiceError(str(exc)) from exc
        return self.get_asset(asset_id)

    # ========================================================================
    # 内部
    # ========================================================================

    def _validate(self, asset_type: AssetType, payload: dict[str, Any]):
        """按 asset_type 分派契约校验。"""
        try:
            return validate_payload(asset_type, payload)
        except AssetPayloadError as exc:
            raise BibleServiceError(str(exc)) from exc

    def _require_project(self, project_id: str) -> None:
        if not self._projects.exists(project_id):
            raise ProjectMissingError(f"项目 {project_id} 不存在。")

    @staticmethod
    def _require_legal_transition(current: AssetView, target: AssetStatus) -> None:
        """分层迁移的业务侧闸门。

        与 `StateManager._require_legal_transition()` 查同一份
        `ALLOWED_TRANSITIONS`。这一层的价值是错误信息里能带上
        「当前允许迁移到哪些层」——用户看到的不只是「不允许」，
        而是「可以做什么」。
        """
        if current.status is target:
            return
        if target in ALLOWED_TRANSITIONS[current.status]:
            return

        if current.status is AssetStatus.CANON:
            raise BibleServiceError(
                f"《{current.name}》已是 Canon（已确认的事实），不能降级。"
                "Canon 一旦确立就不可自动降级（规格最高原则 13）。"
                "如果内容需要更正，请直接修改它并填写变更原因；"
                "如果整条设定不该存在，请删除它——两种做法都会留下变更历史。"
            )

        allowed = "、".join(sorted(s.value for s in ALLOWED_TRANSITIONS[current.status]))
        raise BibleServiceError(
            f"《{current.name}》当前处于「{current.status.value}」层，"
            f"不能迁移到「{target.value}」。允许的迁移目标：{allowed or '(无)'}。"
        )

    @staticmethod
    def _require_canon_allowed_type(current: AssetView) -> None:
        """拦住不该成为 Canon 的类型。

        与 `StateManager._reject_canon_forbidden_type()` 查同一份
        `CANON_FORBIDDEN_TYPES`。在这一层先查，好处是不必开一次事务再回滚。
        """
        if current.asset_type in CANON_FORBIDDEN_TYPES:
            label = ASSET_TYPE_LABELS[current.asset_type]
            raise BibleServiceError(
                f"「{label}」不能成为 Canon。它是外部素材与灵感，"
                "不是小说内已确认的事实，也不会被注入正文生成的上下文。"
                "如果其中的内容确实要成为设定，请据它新建对应类型的资产。"
            )

    @staticmethod
    def _to_view(record: AssetRecord) -> AssetView:
        """组装对外视图。

        `allowed_transitions` 由后端算好给前端。让前端自己判断意味着
        迁移规则存在两份，一旦不同步就会出现「按钮能点但请求被拒」。
        """
        status = AssetStatus(record.status)
        lifecycle = AssetLifecycle(record.lifecycle)

        # 已移除的资产没有可用的迁移动作——先恢复才能继续操作。
        transitions = (
            sorted(ALLOWED_TRANSITIONS[status], key=lambda s: s.value)
            if lifecycle is AssetLifecycle.ACTIVE
            else []
        )

        return AssetView(
            asset_id=record.asset_id,
            project_id=record.project_id,
            asset_type=AssetType(record.asset_type),
            name=record.name,
            summary=record.summary,
            payload=record.payload,
            status=status,
            lifecycle=lifecycle,
            proposed_by_agent=record.proposed_by_agent,
            proposed_in_run=record.proposed_in_run,
            canon_since_chapter=record.canon_since_chapter,
            tags=list(record.tags),
            created_at=(
                datetime.fromisoformat(record.created_at) if record.created_at else None
            ),
            updated_at=(
                datetime.fromisoformat(record.updated_at) if record.updated_at else None
            ),
            allowed_transitions=transitions,
            affects_generation=(
                status in GENERATION_VISIBLE_STATUSES
                and lifecycle is AssetLifecycle.ACTIVE
            ),
        )
