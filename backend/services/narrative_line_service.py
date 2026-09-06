"""Phase 6 叙事线停滞计算与投影一致性校验；只读 Repository，不调用 Agent。

两个职责：

1. **停滞告警**（规格 12.3）：任一进行中的线超过 `stall_threshold` 章未推进
   就要告警，并由大纲导演在近纲中安排推进。
2. **投影一致性校验**：`bible_assets` 是唯一权威资产层，`narrative_lines`
   是它的运行态投影。两边不一致时必须报错并阻止大纲导演的上下文编排，
   **不得静默修复**——不一致往往意味着有第二条写入路径在绕过 State Manager
   （规格最高原则 11），静默修复会让这个事实永远不被发现。

重建投影是显式动作，走 `rebuild_projection()`，它把写入委托给
State Manager 的事务路径。本模块自己一个字节都不写。
"""
from __future__ import annotations

import json
import logging
from typing import Any

from database.repositories import BibleRepository, ChapterRepository
from database.state_manager import StateManager
from schemas.outline import (
    NarrativeLineHealthReport,
    NarrativeLineStallAlert,
    ProjectionConsistencyReport,
    ProjectionMismatch,
    ProjectionMismatchKind,
)

logger = logging.getLogger("novel_os.services.narrative_line")

#: 权威 payload 字段 → 投影表列名。只比对这些字段：
#: 它们是 `_upsert_narrative_line_projection` 实际投影的字段，
#: 比对范围与投影范围必须一致，否则校验会报出投影根本不负责的差异。
_PROJECTED_FIELDS: dict[str, str] = {
    "line_type": "line_type",
    "state": "status",
    "description": "description",
    "current_stage": "current_stage",
    "target_stage": "target_stage",
    "last_active_chapter": "last_active_chapter",
    "stall_threshold": "stall_threshold",
}

#: 权威 payload 里缺省时的默认值，与 `_upsert_narrative_line_projection` 一致。
_PROJECTION_DEFAULTS: dict[str, Any] = {
    "line_type": "sub",
    "state": "not_started",
    "stall_threshold": 10,
}


class NarrativeLineProjectionError(RuntimeError):
    """投影与权威资产不一致。面向用户的文案必须是中文（规格 23.1）。

    带上结构化报告，让调用方既能直接展示中文说明，也能按 mismatch 分类
    引导用户去修哪一条。
    """

    def __init__(self, report: ProjectionConsistencyReport) -> None:
        super().__init__(report.message)
        self.report = report


class NarrativeLineService:
    def __init__(
        self,
        bible_repo: BibleRepository,
        chapter_repo: ChapterRepository,
        state_manager: StateManager | None = None,
    ) -> None:
        self._bible = bible_repo
        self._chapters = chapter_repo
        #: 只有 `rebuild_projection()` 用得到。停滞计算与一致性校验是纯读路径，
        #: 不传也能用——读路径拿不到写入口，就不可能顺手静默修复。
        self._state = state_manager

    def stalled_lines(self, project_id: str, *, current_chapter: int | None = None) -> NarrativeLineHealthReport:
        if current_chapter is None:
            # 只要一个最大章号，交给 SQL 的 MAX() ——全取再算 max 会把
            # 几百段章节摘要读进来，而这里一个字都用不上。
            current_chapter = self._chapters.max_chapter_number(project_id)
        alerts: list[NarrativeLineStallAlert] = []
        for line in self._bible.list_active_narrative_lines(project_id):
            payload = line.payload
            last_active = payload.get("last_active_chapter")
            threshold = int(payload.get("stall_threshold", 10))
            state = payload.get("state", "active")
            inactive = current_chapter if last_active is None else max(0, current_chapter - int(last_active))
            if state == "active" and inactive > threshold:
                alerts.append(NarrativeLineStallAlert(
                    line_asset_id=line.asset_id, title=line.name, last_active_chapter=last_active,
                    current_chapter=current_chapter, stall_threshold=threshold, inactive_chapters=inactive,
                    state=payload.get("state", "active"),
                    message=(f"叙事线《{line.name}》已连续 {inactive} 章未推进，"
                             f"超过停滞阈值 {threshold} 章。请在后续近纲中安排推进。"),
                ))
        message = "当前没有停滞的进行中叙事线。" if not alerts else f"发现 {len(alerts)} 条停滞叙事线，请在近纲中安排推进。"
        return NarrativeLineHealthReport(project_id=project_id, current_chapter=current_chapter, alerts=alerts, message=message)

    # ------------------------------------------------------------------
    # 投影一致性
    # ------------------------------------------------------------------

    def validate_projection_consistency(self, project_id: str) -> ProjectionConsistencyReport:
        """只读比对权威 `bible_assets` payload 与 `narrative_lines` 投影。

        三类不一致都会被报出来：

        - `MISSING_PROJECTION`：权威资产存在，投影缺失。大纲关联这条线时
          会因为外键约束或空投影而失败。
        - `ORPHAN_PROJECTION`：投影存在，权威资产已不在有效集合里
          （被拒绝、被删除，或压根没有对应资产）。这类投影会让运行态
          看见一条设定库里已经不存在的线。
        - `FIELD_DIVERGED`：两边字段值不同。以权威 payload 为准。

        **不修复任何东西。** 返回值的 `consistent` 为 False 时，调用方
        必须阻止大纲导演的上下文编排（见 `require_consistent_projection`）。
        """
        # 只校验会进入大纲导演上下文的 canon / plan 叙事线。
        # candidate 是待确认提案，既不进 ContextPacket 也不该因缺少运行态
        # 投影而阻断已确认故事的编排（规格最高原则 17）。
        assets = self._bible.list_generation_visible(project_id, "narrative_line")
        # 全部有效资产（含 candidate）。用来区分两件事：
        # 「投影没有任何权威资产」是真孤儿，而「投影对应一条 candidate 资产」
        # 是合法状态——确认过的 candidate Patch 会顺带写出投影。
        known_asset_ids = {
            record.asset_id
            for record in self._bible.list_by_type(project_id, "narrative_line")
        }
        projections = {
            row["line_id"]: row
            for row in self._bible.list_narrative_line_projections(project_id)
        }

        mismatches: list[ProjectionMismatch] = []

        for asset in assets:
            projected = projections.pop(asset.asset_id, None)
            if projected is None:
                mismatches.append(ProjectionMismatch(
                    kind=ProjectionMismatchKind.MISSING_PROJECTION,
                    asset_id=asset.asset_id,
                    message=(
                        f"叙事线《{asset.name}》有权威资产但缺少运行态投影。"
                        "请显式重建叙事线投影后再生成大纲。"
                    ),
                ))
                continue
            mismatches.extend(self._compare_fields(asset.asset_id, asset.name, asset.payload, projected))

        # 剩下的投影没有对应的有效权威资产。
        for line_id, projected in projections.items():
            if line_id in known_asset_ids:
                continue  # 对应一条 candidate 资产，合法。
            mismatches.append(ProjectionMismatch(
                kind=ProjectionMismatchKind.ORPHAN_PROJECTION,
                asset_id=line_id,
                message=(
                    f"运行态投影里的叙事线《{projected.get('title') or line_id}》"
                    "在权威设定库里已不存在或已失效。"
                    "请检查该叙事线是否被拒绝或删除，再决定是否重建投影。"
                ),
            ))

        consistent = not mismatches
        if consistent:
            message = f"叙事线投影与权威设定一致，共校验 {len(assets)} 条。"
        else:
            message = (
                f"叙事线运行态投影与权威设定不一致，共 {len(mismatches)} 处差异。"
                "为避免大纲基于错误的叙事线状态生成，已阻止本次大纲编排。"
                "请先核对权威设定，再显式重建投影。"
            )

        return ProjectionConsistencyReport(
            project_id=project_id,
            consistent=consistent,
            checked_lines=len(assets),
            mismatches=mismatches,
            message=message,
        )

    def require_consistent_projection(self, project_id: str) -> ProjectionConsistencyReport:
        """校验并在不一致时抛错。上下文编排前必须调它。

        Raises:
            NarrativeLineProjectionError: 投影与权威资产不一致。
        """
        report = self.validate_projection_consistency(project_id)
        if not report.consistent:
            logger.warning(
                "项目 %s 叙事线投影不一致，%s 处差异，已阻止大纲编排",
                project_id, len(report.mismatches),
            )
            raise NarrativeLineProjectionError(report)
        return report

    def rebuild_projection(self, project_id: str) -> list[str]:
        """按权威资产重建投影。**只能由显式调用触发。**

        写入委托给 `StateManager.rebuild_narrative_line_projections()`，
        它在事务里执行。本服务不新增第二条写入路径，也不写 Canon——
        重建只动运行态投影表，`bible_assets` 一个字节都不改。

        Raises:
            RuntimeError: 构造时没有注入 State Manager。
        """
        if self._state is None:
            raise RuntimeError(
                "重建叙事线投影需要 State Manager。"
                "只读入口（停滞告警、一致性校验）不注入写入口，是为了保证读路径无法静默修复。"
            )
        rebuilt = self._state.rebuild_narrative_line_projections(project_id)
        logger.info("项目 %s 已显式重建 %s 条叙事线投影", project_id, len(rebuilt))
        return rebuilt

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    @staticmethod
    def _compare_fields(
        asset_id: str, name: str, payload: dict[str, Any], projected: dict[str, Any]
    ) -> list[ProjectionMismatch]:
        """逐字段比对。标题单独比，因为它在权威侧是 `name` 而不是 payload 字段。"""
        mismatches: list[ProjectionMismatch] = []

        if (projected.get("title") or "") != (name or ""):
            mismatches.append(ProjectionMismatch(
                kind=ProjectionMismatchKind.FIELD_DIVERGED,
                asset_id=asset_id, field="title",
                authoritative=name, projected=str(projected.get("title")),
                message=(
                    f"叙事线《{name}》的标题与运行态投影不一致"
                    f"（权威「{name}」，投影「{projected.get('title')}」）。"
                    "以权威设定为准，请显式重建投影。"
                ),
            ))

        for payload_key, column in _PROJECTED_FIELDS.items():
            expected = payload.get(payload_key, _PROJECTION_DEFAULTS.get(payload_key))
            actual = projected.get(column)
            if _normalize(expected) == _normalize(actual):
                continue
            mismatches.append(ProjectionMismatch(
                kind=ProjectionMismatchKind.FIELD_DIVERGED,
                asset_id=asset_id, field=payload_key,
                authoritative=_as_text(expected), projected=_as_text(actual),
                message=(
                    f"叙事线《{name}》的 {payload_key} 与运行态投影不一致"
                    f"（权威「{_as_text(expected)}」，投影「{_as_text(actual)}」）。"
                    "以权威设定为准，请显式重建投影。"
                ),
            ))

        return mismatches


def _normalize(value: Any) -> Any:
    """比对前归一化。

    SQLite 取回来的整数列是 int，而权威 payload 来自 JSON，同一个值可能是
    `10` 也可能是 `"10"`。不归一化会把「存进去又读出来」报成不一致，
    那种误报会让这条校验很快被当成噪音关掉。
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _as_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)
