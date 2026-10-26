"""Phase 6 大纲提案服务：只做确定性 DTO 校验、确认应用与只读一致性比对。

写入一律委托 State Manager（规格最高原则 11）。本模块不执行 SQL，
也不修复任何不一致——发现不一致就返回明确中文错误，修不修由用户决定
（规格 23.1：不允许静默失败，也不静默改动用户数据）。
"""
from __future__ import annotations

import json
import logging
from typing import Any

from database.repositories import BibleRepository, ChapterRepository
from database.state_manager import CanonWriteError, StateManager
from schemas.outline import (
    ManualOutlinePatchRequest,
    OutlineDraft,
    OutlinePatch,
    OutlinePatchItem,
    OutlinePatchOperation,
    OutlinePatchProposal,
    ProjectionConsistencyReport,
    ProjectionMismatch,
    ProjectionMismatchKind,
)

logger = logging.getLogger("novel_os.services.outline")

#: 乐观锁冲突的固定文案。W16 起就是这一句，PUT 入口沿用同一句而不是另写一版：
#: 同一个失败对用户是同一件事，两套措辞只会让人以为是两种问题。
STALE_REVISION_MESSAGE = "大纲版本已变化，请刷新后基于最新 revision 重新提交。"


class OutlineProjectionError(RuntimeError):
    """大纲权威资产与运行态投影不一致。"""

    def __init__(self, report: ProjectionConsistencyReport) -> None:
        super().__init__(report.message)
        self.report = report


class OutlineNotFoundError(LookupError):
    """按 asset_id 与 outline_id 都找不到这条大纲。对应 HTTP 404。"""


class OutlineEditRejected(RuntimeError):
    """大纲存在，但当前状态不允许这次编辑。对应 HTTP 409。"""


class OutlineEditInvalid(ValueError):
    """请求本身不合法（层级冲突、范围非法）。对应 HTTP 400。"""


def committed_chapter_numbers(chapter_repo: ChapterRepository, project_id: str) -> list[int]:
    """项目内已提交章节的章号。

    只认 `committed`：草稿不是事实（规格最高原则 13）。这是全项目唯一的
    「已提交章节」判定口径——`OutlineDirectorService` 的滚动窗口计算、
    PUT 入口的改写保护、卷纲修订的下游风险标注都调这一个函数。
    口径落成两份的后果是其中一处会先漂移，而漂移的表现是「某条路径允许
    改写已写成正文的章节」，那正是最不能出错的地方。

    走 `list_numbers_by_status` 而不是全取再筛：这个函数在写作过程中被
    反复调用（每次卷纲滚动、每次 PUT 校验），全取会顺带把几百段章节摘要
    读进内存，只为了得到几百个整数。
    """
    return chapter_repo.list_numbers_by_status(project_id, "committed")


class OutlineService:
    def __init__(
        self,
        repository: BibleRepository,
        state_manager: StateManager,
        chapter_repo: ChapterRepository | None = None,
    ) -> None:
        """
        Args:
            repository: 只读取数。
            state_manager: 唯一写入口。
            chapter_repo: 只有手工编辑入口（`create_manual_patch_proposal`）
                需要它来判定已提交章节。只读路径不注入也能用——
                拿不到章节表就不可能自己放宽改写保护。
        """
        self._repository = repository
        self._state_manager = state_manager
        self._chapters = chapter_repo

    def create_proposal(self, patch: OutlinePatch) -> OutlinePatchProposal:
        from services.workspace_invocation import workspace_invocation, record_operation_receipt
        invocation = workspace_invocation.get()
        def record(request_id):
            if invocation:
                record_operation_receipt(invocation["db"], {"project_id": patch.project_id, "request_id": request_id,
                    "status": "pending", "patch": patch.model_copy(update={"request_id": request_id}).model_dump(mode="json")}, status_code=201)
        request_id = self._state_manager.create_outline_patch_proposal(patch, on_created=record if invocation else None)
        return OutlinePatchProposal(
            patch=patch.model_copy(update={"request_id": request_id}),
            summary=f"大纲 Patch 已创建，等待用户确认：{patch.reason}",
        )

    def apply_confirmed_proposal(self, request_id: str) -> list[str]:
        return self._state_manager.apply_confirmed_outline_patch(request_id)

    # ------------------------------------------------------------------
    # 手工编辑（规格 26.3 `PUT /api/outline/{id}`）
    # ------------------------------------------------------------------

    def resolve_outline_reference(self, reference: str) -> dict[str, Any]:
        """把用户给的 id 解析成投影行。

        先按 `bible_assets.asset_id` 找，找不到再按运行态 `outline_id` 反查
        （权威层主键优先）。两者都找不到就报 404 —— 不能退化成「返回空结果」，
        那会让用户以为这条大纲已被删除，而实际只是 id 抄错了（规格 23.1）。

        Raises:
            OutlineNotFoundError: 两种 id 都对不上。
        """
        projection = self._repository.get_outline_projection(reference)
        if projection is None:
            projection = self._repository.get_outline_projection_by_outline_id(reference)
        if projection is None:
            raise OutlineNotFoundError(
                f"大纲 {reference} 不存在。该参数可以是权威资产 id，也可以是运行态大纲 id；"
                "请确认 id 是否正确，或先在大纲列表里确认这条大纲还在。"
            )
        return projection

    def create_manual_patch_proposal(
        self, reference: str, request: ManualOutlinePatchRequest
    ) -> OutlinePatchProposal:
        """把用户的手工编辑变成一条待确认提案。**不立即生效。**

        这是 `PUT /api/outline/{id}` 的服务层实现。它复用与 Agent 完全相同的
        提案通路（`create_proposal` → 确认闸门 → `apply_confirmed_outline_patch`），
        因此手工编辑不构成第二条 Canon 写入路径：本方法一个字节都不写权威资产，
        也不写 `outlines` 投影表。

        四道前置判定，顺序即用户下一步动作的优先级：

        1. 大纲不存在 → 404（`OutlineNotFoundError`）。
        2. 是 Canon 大纲 → 409：Canon 只能走 Canon 变更确认流程。
        3. revision 与投影不一致 → 409，文案沿用 `STALE_REVISION_MESSAGE`。
        4. 覆盖范围含已提交章节 → 409：已提交章节是既成事实。

        第 3、4 条在 `StateManager.apply_confirmed_outline_patch()` 里还会再判
        一次。这里的早判不是重复：提案创建之后要经过用户确认，若把冲突留到
        apply 才发现，用户会先确认一条注定失败的单据。两层都保留，因为服务层
        这一层可以被绕过（直接构造 Patch），而 StateManager 那一层不能。

        Raises:
            OutlineNotFoundError: 大纲不存在。
            OutlineEditRejected: 当前状态不允许编辑。
            OutlineEditInvalid: 请求内容与既有大纲冲突。
            RuntimeError: 构造时没有注入 ChapterRepository。
        """
        projection = self.resolve_outline_reference(reference)
        asset_id = projection["asset_id"]
        project_id = projection["project_id"]

        record = self._repository.get(asset_id)
        if record is None:
            raise OutlineNotFoundError(
                f"大纲 {reference} 的权威资产已失效或已进入回收站，无法编辑。"
                "请先在回收站中恢复它，再重新提交编辑。"
            )
        if record.asset_type != "outline":
            raise OutlineEditInvalid(
                f"资产 {asset_id} 的类型是「{record.asset_type}」，不是大纲。"
                "本接口只能编辑大纲，请检查 id 是否正确。"
            )
        if record.status == "canon":
            raise OutlineEditRejected(
                "这条大纲已经是 Canon，不能用手工编辑直接改写。"
                "Canon 变更必须走 Canon 变更确认流程，逐项确认后才会生效。"
            )

        current_revision = int(projection["revision"])
        if current_revision != request.expected_revision:
            raise OutlineEditRejected(STALE_REVISION_MESSAGE)

        draft = self._merge_draft(projection, record.name, request.draft)

        if self._chapters is None:
            raise RuntimeError(
                "手工编辑大纲需要 ChapterRepository 才能判定已提交章节。"
                "只读入口不注入它，是为了保证读路径无法放宽改写保护。"
            )
        committed = self._committed_within(project_id, draft.covers_from, draft.covers_to)
        if committed:
            chapters = "、".join(f"第 {n} 章" for n in committed)
            raise OutlineEditRejected(
                f"这条大纲覆盖了已提交章节（{chapters}），不能手工改写。"
                "已提交章节是既成事实，请只编辑尚未写作的章节范围。"
            )

        patch = OutlinePatch(
            patch_id=f"outline-manual-{_new_patch_suffix()}",
            project_id=project_id,
            items=[OutlinePatchItem(
                operation=OutlinePatchOperation.UPDATE,
                draft=draft,
                asset_id=asset_id,
                expected_revision=current_revision,
                target_status=request.target_status,
            )],
            reason=request.reason,
        )
        proposal = self.create_proposal(patch)
        logger.info(
            "项目 %s 的大纲 %s 手工编辑已创建 pending 提案 %s（revision %s）",
            project_id, asset_id, proposal.patch.request_id, current_revision,
        )
        return proposal

    def _merge_draft(
        self, projection: dict[str, Any], name: str, draft: OutlineDraft
    ) -> OutlineDraft:
        """校验手工草稿与既有大纲的层级一致，并补齐未提交的字段。

        层级不允许改：把一条近纲改成单章纲等于换了另一个对象，覆盖范围、
        滚动语义、上下文注入规则全都跟着变，而 revision 还接着原来那条算。
        真要换层级，应当拒绝这条并新建一条大纲。

        Raises:
            OutlineEditInvalid: 层级与既有大纲不一致。
        """
        if draft.level.value != projection["level"]:
            raise OutlineEditInvalid(
                f"这条大纲的层级是「{projection['level']}」，"
                f"提交的却是「{draft.level.value}」。"
                "大纲层级不能通过编辑改变——换层级请新建一条大纲，"
                "让原来那条保持自己的版本历史。"
            )
        payload = _loads(projection.get("payload"))
        # 未提交的字段沿用既有值：手工编辑常常只改一句话，逼用户重传
        # 全部字段会让「漏传等于清空」变成一个随时可能踩的坑。
        return draft.model_copy(update={
            "name": draft.name or name,
            "volume_id": draft.volume_id if draft.volume_id is not None else projection.get("volume_id"),
            "volume_number": (
                draft.volume_number if draft.volume_number is not None
                else payload.get("volume_number")
            ),
        })

    def _committed_within(
        self, project_id: str, covers_from: int | None, covers_to: int | None
    ) -> list[int]:
        """范围内的已提交章号。

        两端有一个为空就不判定，与 `StateManager._reject_committed_chapter_rewrite`
        同一口径：把空值当无界会把整本书都算成受保护范围，卷纲将永远无法编辑。
        """
        if covers_from is None or covers_to is None or self._chapters is None:
            return []
        return [
            number
            for number in committed_chapter_numbers(self._chapters, project_id)
            if covers_from <= number <= covers_to
        ]

    def list_projections(
        self,
        project_id: str,
        *,
        level: str | None = None,
        status: str | None = None,
        chapter_from: int | None = None,
        chapter_to: int | None = None,
    ) -> list[dict]:
        return self._repository.list_outline_projections(
            project_id,
            level=level,
            status=status,
            chapter_from=chapter_from,
            chapter_to=chapter_to,
        )

    # ------------------------------------------------------------------
    # 只读一致性比对
    # ------------------------------------------------------------------

    def validate_projection_consistency(self, project_id: str) -> ProjectionConsistencyReport:
        """比对大纲权威资产、运行态投影、叙事线关联与 revision。

        四类差异都报出来，且都以 `bible_assets` 为准：

        - `MISSING_PROJECTION`：权威大纲资产没有对应投影。更新它会被
          State Manager 拒绝（「大纲运行态投影缺失」），提前报出来能让
          用户在生成之前就看到问题。
        - `ORPHAN_PROJECTION`：投影存在但权威资产已失效。
        - `REVISION_DIVERGED`：权威 payload 的 revision 与投影表不等。
          这两个数在同一个事务里写，不等意味着有第二条写入路径。
        - `FIELD_DIVERGED`：层级、覆盖范围、分层或叙事线关联不一致。

        **不修复。** 返回值的 `consistent` 为 False 时，调用方要么阻止
        本次操作，要么把报告展示给用户。
        """
        # 只校验会影响后续生成的 canon / plan 大纲。candidate 是提案层，
        # 不进 ContextPacket，也不应以缺投影的形式阻断已确认内容的编排。
        assets = {
            record.asset_id: record
            for record in self._repository.list_generation_visible(project_id, "outline")
        }
        projections = {
            row["asset_id"]: row
            for row in self._repository.list_outline_projections(project_id)
        }

        mismatches: list[ProjectionMismatch] = []

        for asset_id, record in assets.items():
            projected = projections.get(asset_id)
            if projected is None:
                mismatches.append(ProjectionMismatch(
                    kind=ProjectionMismatchKind.MISSING_PROJECTION,
                    asset_id=asset_id,
                    message=(
                        f"大纲《{record.name}》有权威资产但缺少运行态投影，"
                        "无法安全更新。请先修复投影一致性，不要直接改动大纲。"
                    ),
                ))
                continue
            mismatches.extend(self._compare(asset_id, record.name, record.payload, projected))

        # 同理：投影对应一条 candidate 大纲资产是合法的（确认过的
        # candidate Patch 会写出投影），只有完全没有权威资产才是孤儿。
        known_asset_ids = {
            record.asset_id
            for record in self._repository.list_by_type(project_id, "outline")
        }
        for asset_id, projected in projections.items():
            if asset_id in assets or asset_id in known_asset_ids:
                continue
            mismatches.append(ProjectionMismatch(
                kind=ProjectionMismatchKind.ORPHAN_PROJECTION,
                asset_id=asset_id,
                message=(
                    f"运行态大纲 {projected.get('outline_id')} 对应的权威资产已不存在或已失效。"
                    "请确认该大纲是否被拒绝或删除。"
                ),
            ))

        consistent = not mismatches
        message = (
            f"大纲投影与权威资产一致，共校验 {len(assets)} 条。"
            if consistent else
            f"大纲运行态投影与权威资产不一致，共 {len(mismatches)} 处差异。"
            "为避免基于错误的大纲状态继续生成，本次操作已被阻止。"
            "请核对权威设定后再处理。"
        )

        return ProjectionConsistencyReport(
            project_id=project_id,
            consistent=consistent,
            checked_lines=len(assets),
            mismatches=mismatches,
            message=message,
        )

    def require_consistent_projection(self, project_id: str) -> ProjectionConsistencyReport:
        """校验并在不一致时抛错。

        Raises:
            OutlineProjectionError: 存在不一致。
        """
        report = self.validate_projection_consistency(project_id)
        if not report.consistent:
            logger.warning(
                "项目 %s 大纲投影不一致，%s 处差异", project_id, len(report.mismatches)
            )
            raise OutlineProjectionError(report)
        return report

    def _compare(
        self, asset_id: str, name: str, payload: dict[str, Any], projected: dict[str, Any]
    ) -> list[ProjectionMismatch]:
        mismatches: list[ProjectionMismatch] = []

        expected_revision = payload.get("revision")
        actual_revision = projected.get("revision")
        if expected_revision is not None and int(expected_revision) != int(actual_revision):
            mismatches.append(ProjectionMismatch(
                kind=ProjectionMismatchKind.REVISION_DIVERGED,
                asset_id=asset_id, field="revision",
                authoritative=str(expected_revision), projected=str(actual_revision),
                message=(
                    f"大纲《{name}》的 revision 不一致"
                    f"（权威 {expected_revision}，投影 {actual_revision}）。"
                    "两者在同一事务里写入，不一致说明有写入路径绕过了 State Manager。"
                ),
            ))

        for field, column in (("level", "level"), ("covers_from", "covers_from"),
                              ("covers_to", "covers_to"), ("content", "content")):
            expected = payload.get(field)
            actual = projected.get(column)
            if _same(expected, actual):
                continue
            mismatches.append(ProjectionMismatch(
                kind=ProjectionMismatchKind.FIELD_DIVERGED,
                asset_id=asset_id, field=field,
                authoritative=_text(expected), projected=_text(actual),
                message=(
                    f"大纲《{name}》的 {field} 与运行态投影不一致"
                    f"（权威「{_text(expected)}」，投影「{_text(actual)}」）。以权威资产为准。"
                ),
            ))

        # 叙事线关联：权威 payload 的 target_line_asset_ids 是写入时算出来的
        # 快照，运行态关联表是同一事务写的。两边不等同样意味着旁路写入。
        expected_lines = sorted(payload.get("target_line_asset_ids") or [])
        actual_lines = sorted(
            row["line_asset_id"] for row in self._repository.list_outline_line_links(asset_id)
        )
        if expected_lines != actual_lines:
            mismatches.append(ProjectionMismatch(
                kind=ProjectionMismatchKind.FIELD_DIVERGED,
                asset_id=asset_id, field="narrative_lines",
                authoritative=_text(expected_lines), projected=_text(actual_lines),
                message=(
                    f"大纲《{name}》的叙事线关联与运行态不一致"
                    f"（权威 {expected_lines or '无'}，运行态 {actual_lines or '无'}）。"
                    "请核对后重新提交大纲 Patch，不要直接改运行态关联表。"
                ),
            ))

        return mismatches


def _new_patch_suffix() -> str:
    """patch_id 后缀。用 State Manager 的 id 生成器，全项目一套 id 形态。"""
    from database.state_manager import new_id

    return new_id()[:12]


def _loads(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _same(expected: Any, actual: Any) -> bool:
    """比对前归一化，理由同 narrative_line_service._normalize。"""
    if expected is None and actual is None:
        return True
    if expected is None or actual is None:
        return False
    if isinstance(expected, (int, float)) or isinstance(actual, (int, float)):
        return str(expected) == str(actual)
    return expected == actual


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)
