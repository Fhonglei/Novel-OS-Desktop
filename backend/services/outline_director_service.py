"""冷启动第 5、6 步的后端编排（规格 29.1 第 5、6 步）。

    第 5 步  大纲导演 Agent 生成第一卷卷纲，用户确认
    第 6 步  大纲导演 Agent 生成前 5 章近纲，用户确认

## 这一层负责什么

把「确定性的部分」从 Agent 手里拿走（规格 7.5）：

- 第 5 步只能产出 `volume` 层级，卷号恒为 1。
- 第 6 步只能产出 `near_term` 层级，且必须覆盖第 1 到 5 章。
- 两步都只创建 **pending** 提案，不写 Canon，也不写运行态事实。

Agent 只负责写内容。范围、层级、卷号由本服务算好塞进
`OutlineDirectorTask`，产出回来后再逐项复核一遍——不复核就等于相信
Agent 填对了，而它偶尔不会。

## 编排顺序

    校验叙事线投影一致性  →  组装 ContextPacket  →  算停滞告警
        →  跑大纲导演      →  确定性复核         →  创建 pending 提案

第一步不能省：投影不一致时 Agent 会基于错误的叙事线状态排布近纲，
而错误要到几十章之后才显现（见 `NarrativeLineService` 的说明）。

## 与确认闸门的关系

本服务只负责到「提案已创建、等用户确认」。用户确认走既有 Confirmation
Gate（`StateManager.confirm_action_request`），应用走
`StateManager.apply_confirmed_outline_patch()`。本服务不代替用户确认，
也不提供「生成并直接应用」的快捷路径。
"""
from __future__ import annotations

import logging
from typing import Any

from agents.envelope import AgentEnvelope, AgentRunStatus
from agents.outline_director import OutlineDirectorAgent
from database.repositories import BibleRepository, ChapterRepository, ProjectRepository
from database.state_manager import StateManager
from schemas.bible import OutlineLevel
from schemas.context import ContextPacket
from schemas.outline import (
    AffectedDownstreamOutline,
    NarrativeLineLinkInput,
    NarrativeLineStallAlert,
    OutlineDirectorTask,
    OutlinePatch,
    OutlinePatchOperation,
    OutlinePatchProposal,
    OutlineSnapshot,
    OutlineWriteStatus,
    VolumeOutlineRevisionRequest,
)
from services.narrative_line_service import NarrativeLineService
from services.outline_service import OutlineService, committed_chapter_numbers

logger = logging.getLogger("novel_os.services.outline_director")

#: 规格 29.1 第 6 步「生成前 5 章近纲」。与 ColdstartService 的
#: NEAR_TERM_CHAPTER_COUNT 是同一个数，从那里导入而不是再抄一遍。
from services.coldstart_service import NEAR_TERM_CHAPTER_COUNT  # noqa: E402

#: 冷启动阶段只可能有一卷（规格 29.1 第 5 步「第一卷」）。
FIRST_VOLUME_NUMBER = 1


class OutlineDirectorError(RuntimeError):
    """编排失败。面向用户的文案必须是中文并说明下一步（规格 23.1）。"""


class OutlineGenerationBlocked(OutlineDirectorError):
    """前置条件不满足，本次不生成。

    与 `OutlineDirectorError` 分开，是为了让路由层能把「你还没准备好」
    和「跑失败了」映射到不同的 HTTP 状态码。
    """


class OutlineDirectorService:
    """冷启动第 5、6 步的后端编排入口。"""

    def __init__(
        self,
        *,
        agent: OutlineDirectorAgent,
        outline_service: OutlineService,
        narrative_line_service: NarrativeLineService,
        project_repo: ProjectRepository,
        bible_repo: BibleRepository,
        chapter_repo: ChapterRepository,
        context_builder: Any,
        audit_store: Any = None,
    ) -> None:
        """
        Args:
            agent: 已注入 Provider 的大纲导演 Agent。
            outline_service: 提案创建与确认应用。
            narrative_line_service: 停滞告警与投影一致性校验。
            project_repo / bible_repo / chapter_repo: 只读取数。
            context_builder: ContextBuilder 实例。用 Any 标注是因为它在
                `services.context_builder` 里，双向 import 会成环。
            audit_store: `AgentRunAuditStore`。这个服务自己调 Agent（不经
                `workflows/adapters.py` 那一层），而记账全在适配器层，所以
                不传的话这两次调用的 token 与成本不会进 `agent_runs`——
                首页成本统计与估算器校准都看不到它们。可选是为了不改既有
                测试的构造，生产必须传。
        """
        self._agent = agent
        self._outlines = outline_service
        self._lines = narrative_line_service
        self._projects = project_repo
        self._bible = bible_repo
        self._chapters = chapter_repo
        self._context = context_builder
        self._audit = audit_store

    # ------------------------------------------------------------------
    # 第 5 步：第一卷卷纲
    # ------------------------------------------------------------------

    def propose_first_volume_outline(
        self, project_id: str, *, job_id: str | None = None
    ) -> OutlinePatchProposal:
        """生成第一卷卷纲提案（规格 29.1 第 5 步）。

        只产出 `volume` 层级，卷号恒为 1。创建 pending 提案后即返回，
        不写 Canon，也不写运行态事实。

        Raises:
            OutlineGenerationBlocked: 项目不存在，或叙事线投影不一致。
            OutlineDirectorError: Agent 未产出合契约的 OutlinePatch，
                或产出违反确定性约束。
        """
        task = self._build_task(
            project_id,
            required_level=OutlineLevel.VOLUME,
            objective=(
                "为本书生成第一卷卷纲。覆盖一卷的整体走向：起点处境、"
                "中段冲突升级、卷末的转折与新格局。不要写具体某一章的内容。"
            ),
            volume_number=FIRST_VOLUME_NUMBER,
        )
        return self._run_and_propose(task, job_id=job_id, step="第 5 步（第一卷卷纲）")

    # ------------------------------------------------------------------
    # 第 6 步：前 5 章近纲
    # ------------------------------------------------------------------

    def propose_first_near_term_outline(
        self, project_id: str, *, job_id: str | None = None
    ) -> OutlinePatchProposal:
        """生成前 5 章近纲提案（规格 29.1 第 6 步）。

        只产出 `near_term` 层级，且覆盖范围恒为第 1 到第 5 章。

        Raises:
            OutlineGenerationBlocked: 项目不存在，或叙事线投影不一致。
            OutlineDirectorError: Agent 产出不合契约或违反确定性约束。
        """
        task = self._build_task(
            project_id,
            required_level=OutlineLevel.NEAR_TERM,
            objective=(
                f"为第 1 到第 {NEAR_TERM_CHAPTER_COUNT} 章生成近纲。"
                "逐章给出关键节拍，第 1 章要立住主角处境与最迫近的威胁，"
                f"第 {NEAR_TERM_CHAPTER_COUNT} 章要落在一个明确的转折上。"
            ),
            covers_from=1,
            covers_to=NEAR_TERM_CHAPTER_COUNT,
        )
        return self._run_and_propose(task, job_id=job_id, step=f"第 6 步（前 {NEAR_TERM_CHAPTER_COUNT} 章近纲）")

    def propose_rolling_near_term_update(
        self, project_id: str, *, job_id: str | None = None
    ) -> OutlinePatchProposal:
        """根据已提交章节滚动更新未来五章近纲。

        范围完全由服务层计算：从最高已提交章节的下一章开始，覆盖未来五章。
        Agent 只接收范围与既有 revision，必须以 update Patch 返回；提交过的章节
        永远不在可更新范围内。
        """
        completed = self._completed_chapters(project_id)
        start = (max(completed) if completed else 0) + 1
        end = start + NEAR_TERM_CHAPTER_COUNT - 1
        # 范围内一条近纲都没有时允许 create。
        #
        # 只许 update 的理由是防覆盖：必须带 expected_revision，才不会盖掉较新的版本。
        # 范围内没有近纲就没有可覆盖的版本，而「更新一条不存在的近纲」是做不到的事——
        # 2026-09-29 真实整章实测：前端从未调用过「生成前 5 章近纲」，正常使用时
        # 近纲根本不存在，于是提交后闭环第 9 项每次提交都失败，模型老老实实给了
        # create 也被拒。已提交章节的保护不受这个开关影响。
        has_existing = any(
            OutlineLevel(item.level) is OutlineLevel.NEAR_TERM
            and item.covers_from is not None and item.covers_to is not None
            and item.covers_from <= end and item.covers_to >= start
            for item in self._existing_outlines(project_id)
        )
        verb = "滚动更新" if has_existing else "新建"
        task = self._build_task(
            project_id,
            required_level=OutlineLevel.NEAR_TERM,
            objective=(
                f"根据已提交内容{verb}第 {start} 到第 {end} 章的未写近纲。"
                "必须推进所有停滞叙事线；不得改写任何已提交章节对应的大纲。"
            ),
            covers_from=start,
            covers_to=end,
        )
        return self._run_and_propose(
            task, job_id=job_id, step=f"滚动近纲更新（第 {start} 到第 {end} 章）",
            require_update=True, protected_chapters=completed,
            allow_create=not has_existing,
        )

    def propose_volume_outline_revision(
        self,
        project_id: str,
        request: VolumeOutlineRevisionRequest,
        *,
        job_id: str | None = None,
    ) -> "VolumeRevisionProposal":
        """让大纲导演为一条既有 Plan 卷纲创建修订提案。

        卷纲变更必须经用户确认（规格第 13 章）。本方法只建 pending 提案，
        绝不把 Agent 输出直接写入权威资产或运行态投影。

        卷纲会影响已有近纲和单章纲；本轮**不自动级联修改**，只在返回值列出
        受影响下游大纲及其是否覆盖已提交章节。自动重排属于后续 Phase：现在
        自动改动会把「用户仅确认卷纲修订」扩大成用户没有逐项看过的多条改写。
        """
        from schemas.outline import VolumeRevisionProposal

        projection = self._find_revision_target(project_id, request)
        payload = _loads(projection.get("payload"))
        expected_revision = int(projection["revision"])
        task = self._build_task(
            project_id,
            required_level=OutlineLevel.VOLUME,
            objective=(
                f"修订第 {payload.get('volume_number') or request.volume_number} 卷卷纲：{request.reason}。"
                "必须保留本卷整体走向，并明确说明此次修订如何影响尚未写作的后续安排。"
            ),
            volume_number=payload.get("volume_number") or request.volume_number,
        )
        task = task.model_copy(update={
            "existing_outlines": [self._snapshot(projection)],
        })
        packet = self._build_context_packet(project_id, job_id=job_id)
        envelope = self._agent.run(
            task,
            context_packet=packet.render() if packet is not None else "",
            stall_alerts=self._stall_alerts(project_id),
            job_id=job_id,
            node_name="volume_outline_revision",
        )
        patch = self._require_ok(envelope, step="卷纲修订")
        self._enforce_volume_revision_patch(
            patch, task, projection, expected_revision=expected_revision
        )
        proposal = self._outlines.create_proposal(patch)
        affected = self._affected_downstream(project_id, projection["asset_id"])
        return VolumeRevisionProposal(
            proposal=proposal,
            volume_asset_id=projection["asset_id"],
            volume_outline_id=projection["outline_id"],
            volume_number=payload.get("volume_number"),
            expected_revision=expected_revision,
            affected_downstream_outlines=affected,
            downstream_notice=(
                "卷纲修订可能影响下游近纲与单章纲。本次只列出受影响范围，"
                "不会自动级联修改；请在确认卷纲后逐条检查并另行提交需要调整的下游大纲。"
            ),
        )

    def _find_revision_target(
        self, project_id: str, request: VolumeOutlineRevisionRequest
    ) -> dict[str, Any]:
        """定位一个可被 Agent 修订的 Plan 卷纲。"""
        if self._projects.get(project_id) is None:
            raise OutlineGenerationBlocked(
                f"项目 {project_id} 不存在，无法修订卷纲。请确认项目 ID 后重试。"
            )
        if request.asset_id is not None:
            projection = self._bible.get_outline_projection(request.asset_id)
            if projection is None or projection["project_id"] != project_id:
                raise OutlineGenerationBlocked(
                    f"卷纲资产 {request.asset_id} 不存在或不属于当前项目。"
                    "请从该项目的大纲列表重新选择卷纲。"
                )
        else:
            candidates = []
            for row in self._bible.list_outline_projections(project_id, level="volume"):
                if _loads(row.get("payload")).get("volume_number") == request.volume_number:
                    candidates.append(row)
            if not candidates:
                raise OutlineGenerationBlocked(
                    f"当前项目没有第 {request.volume_number} 卷卷纲。"
                    "请先生成并确认该卷卷纲，再请求修订。"
                )
            if len(candidates) > 1:
                raise OutlineGenerationBlocked(
                    f"当前项目有多条第 {request.volume_number} 卷卷纲，无法安全判断要修订哪一条。"
                    "请改用 asset_id 明确指定目标卷纲。"
                )
            projection = candidates[0]

        asset = self._bible.get(projection["asset_id"])
        if asset is None:
            raise OutlineGenerationBlocked(
                "指定卷纲的权威资产已失效或已进入回收站。"
                "请先恢复资产或从大纲列表重新选择目标卷纲。"
            )
        if asset.status == "canon":
            raise OutlineGenerationBlocked(
                "指定卷纲已经是 Canon，不能由大纲导演直接修订。"
                "请走 Canon 变更确认流程，逐项确认后再生效。"
            )
        if asset.status != "plan" or projection["status"] != "plan":
            raise OutlineGenerationBlocked(
                "指定卷纲当前不是已确认的 Plan。"
                "Candidate 仍在等待确认，请先确认或拒绝现有提案，再修订 Plan 卷纲。"
            )
        return projection

    def _enforce_volume_revision_patch(
        self,
        patch: OutlinePatch,
        task: OutlineDirectorTask,
        projection: dict[str, Any],
        *,
        expected_revision: int,
    ) -> None:
        """复核卷纲修订必须是针对选定资产的 Plan update。"""
        self._enforce_deterministic_scope(patch, task, step="卷纲修订", require_update=True)
        for index, item in enumerate(patch.items, start=1):
            if item.asset_id != projection["asset_id"]:
                raise OutlineDirectorError(
                    f"卷纲修订第 {index} 项指向了其他资产，已拒绝创建提案。"
                    "本入口一次只能修订用户选定的一条卷纲。"
                )
            if item.expected_revision != expected_revision:
                raise OutlineDirectorError(
                    "卷纲修订携带的 expected_revision 与当前投影不一致。"
                    "请刷新卷纲后重新生成修订建议。"
                )
            if item.target_status is not OutlineWriteStatus.PLAN:
                raise OutlineDirectorError("卷纲修订只能生成 Plan 提案，不能改为 Candidate 或 Canon。")

    def _snapshot(self, row: dict[str, Any]) -> OutlineSnapshot:
        payload = _loads(row.get("payload"))
        return OutlineSnapshot(
            asset_id=row["asset_id"], level=row["level"], name=payload.get("name") or "卷纲",
            status=row["status"], revision=int(row["revision"]),
            covers_from=row.get("covers_from"), covers_to=row.get("covers_to"),
            volume_number=payload.get("volume_number"), summary=(payload.get("content") or "")[:200],
        )

    def _affected_downstream(
        self, project_id: str, volume_asset_id: str
    ) -> list[AffectedDownstreamOutline]:
        """列出卷纲变更的下游告警；不执行任何级联写入。"""
        committed = set(committed_chapter_numbers(self._chapters, project_id))
        affected: list[AffectedDownstreamOutline] = []
        for row in self._bible.list_outline_projections(project_id):
            if row["asset_id"] == volume_asset_id or row["level"] not in ("near_term", "chapter"):
                continue
            covers_from, covers_to = row.get("covers_from"), row.get("covers_to")
            covered = (
                sorted(number for number in committed if covers_from is not None and covers_to is not None
                       and covers_from <= number <= covers_to)
            )
            affected.append(AffectedDownstreamOutline(
                asset_id=row["asset_id"], outline_id=row["outline_id"], level=row["level"],
                covers_from=covers_from, covers_to=covers_to, revision=int(row["revision"]),
                covers_committed_chapters=bool(covered), committed_chapters=covered,
                message=(
                    f"该下游大纲覆盖已提交章节（{'、'.join(f'第 {n} 章' for n in covered)}），"
                    "请谨慎核对与既成正文的一致性。"
                    if covered else "该下游大纲尚未覆盖已提交章节，可在卷纲确认后按需另行修订。"
                ),
            ))
        return affected

    # ------------------------------------------------------------------
    # 公共编排
    # ------------------------------------------------------------------

    def _run_and_propose(
        self,
        task: OutlineDirectorTask,
        *,
        job_id: str | None,
        step: str,
        require_update: bool = False,
        protected_chapters: list[int] | None = None,
        allow_create: bool = False,
    ) -> OutlinePatchProposal:
        packet = self._build_context_packet(task.project_id, job_id=job_id)
        alerts = self._stall_alerts(task.project_id)

        envelope = self._agent.run(
            task,
            context_packet=packet.render() if packet is not None else "",
            stall_alerts=alerts,
            job_id=job_id,
            node_name="coldstart_outline",
        )
        patch = self._require_ok(envelope, step=step)
        self._enforce_deterministic_scope(
            patch, task, step=step,
            require_update=require_update,
            protected_chapters=protected_chapters or [],
            allow_create=allow_create,
        )

        proposal = self._outlines.create_proposal(patch)
        logger.info(
            "项目 %s 的%s已创建 pending 提案 %s（%s 项）",
            task.project_id, step, proposal.patch.request_id, len(patch.items),
        )
        return proposal

    def _require_ok(self, envelope: AgentEnvelope[OutlinePatch], *, step: str) -> OutlinePatch:
        """信封必须是 ok 且带 output，顺手记一次运行审计。

        失败时把 Agent 的中文错误原样带出来——它已经区分了「调不通模型」
        与「输出不合契约」，再包一层只会盖掉归因（规格 23.1）。

        记账放在这里而不是两个调用点：这个方法是两条路径（卷纲初拟、滚动近纲）
        的共同收口，放这里就不会有下一条路径忘了记。写失败只 warning——审计是
        旁路，不该让用户等了半分钟的提案一起失败。
        """
        if self._audit is not None:
            try:
                self._audit.record(envelope)
            except Exception:
                logger.warning(
                    "大纲导演运行审计写入失败（%s），本次调用不计入成本统计。",
                    step, exc_info=True,
                )
        if envelope.status is AgentRunStatus.OK and envelope.output is not None:
            return envelope.output
        raise OutlineDirectorError(
            f"大纲导演在{step}未能产出合规的大纲提案"
            f"（状态 {envelope.status.value}，已尝试 {envelope.retry_count + 1} 次）。"
            f"详情：{envelope.error_detail or '无'}"
        )

    # ------------------------------------------------------------------
    # 确定性约束复核
    # ------------------------------------------------------------------

    def _enforce_deterministic_scope(
        self,
        patch: OutlinePatch,
        task: OutlineDirectorTask,
        *,
        step: str,
        require_update: bool = False,
        protected_chapters: list[int] | None = None,
        allow_create: bool = False,
    ) -> None:
        """逐项复核 Agent 是否守住了服务层给定的范围。

        契约层管不了这些：`OutlinePatch` 只知道「近纲要有范围」，
        不知道「本次的范围必须正好是 1 到 5」。差异必须在写库之前拦下，
        否则冷启动会产出一条覆盖第 1 到 8 章的「前 5 章近纲」。
        """
        if patch.project_id != task.project_id:
            raise OutlineDirectorError(
                f"大纲导演在{step}返回的项目归属不一致"
                f"（期望 {task.project_id}，实际 {patch.project_id}），已拒绝创建提案。"
            )

        for index, item in enumerate(patch.items, start=1):
            draft = item.draft
            position = f"{step}第 {index} 项"

            if draft.level is not task.required_level:
                raise OutlineDirectorError(
                    f"{position}的大纲层级是「{draft.level.value}」，"
                    f"但本步只允许「{task.required_level.value}」。"
                    "三级大纲只有 volume、near_term、chapter，层级由系统指定，不由 Agent 决定。"
                )

            # 滚动更新先判已提交章节保护。即使 Agent 同时给了错误范围，
            # 也应明确告诉用户最关键的安全约束：已提交内容不能被改写。
            if require_update:
                covered = set(range(draft.covers_from or 0, (draft.covers_to or 0) + 1))
                committed = sorted(covered & set(protected_chapters or []))
                if committed:
                    chapters = "、".join(f"第 {n} 章" for n in committed)
                    raise OutlineDirectorError(
                        f"{position}试图改写已提交章节（{chapters}）对应的近纲。"
                        "已提交章节是既成事实，滚动更新只能改尚未写作的章节。"
                        "请仅针对未写章节重新提交。"
                    )

            if item.target_status is not task.target_status:
                raise OutlineDirectorError(
                    f"{position}的目标分层是「{item.target_status.value}」，"
                    f"但本步只允许「{task.target_status.value}」。"
                )

            if task.required_level is OutlineLevel.VOLUME:
                if draft.volume_number != task.volume_number:
                    raise OutlineDirectorError(
                        f"{position}的卷号是 {draft.volume_number}，"
                        f"但本步只允许第 {task.volume_number} 卷。冷启动阶段只生成第一卷卷纲。"
                    )
            else:
                if draft.covers_from != task.covers_from or draft.covers_to != task.covers_to:
                    raise OutlineDirectorError(
                        f"{position}的覆盖范围是第 {draft.covers_from} 到 {draft.covers_to} 章，"
                        f"但本步只允许第 {task.covers_from} 到 {task.covers_to} 章。"
                        "覆盖范围是确定性约束，由系统给定。"
                    )

            if require_update:
                allowed = {OutlinePatchOperation.UPDATE}
                if allow_create:
                    allowed.add(OutlinePatchOperation.CREATE)
                if item.operation not in allowed:
                    raise OutlineDirectorError(
                        f"{position}是「{item.operation.value}」操作，"
                        "但滚动近纲更新只允许 update：它修改的是既有近纲，"
                        "必须携带 asset_id 与 expected_revision 才能防止覆盖较新的版本。"
                    )
            elif item.operation is not OutlinePatchOperation.CREATE:
                raise OutlineDirectorError(
                    f"{position}是「{item.operation.value}」操作，"
                    "但冷启动的这两步只新建大纲，不更新既有大纲。"
                )

    # ------------------------------------------------------------------
    # 输入组装
    # ------------------------------------------------------------------

    def _build_task(
        self,
        project_id: str,
        *,
        required_level: OutlineLevel,
        objective: str,
        volume_number: int | None = None,
        covers_from: int | None = None,
        covers_to: int | None = None,
    ) -> OutlineDirectorTask:
        """组装结构化任务。

        投影一致性校验放在这里而不是更靠后：它是编排的前置条件，
        不一致时后面每一步都建立在错误的叙事线状态上（规格 12.3）。
        """
        if self._projects.get(project_id) is None:
            raise OutlineGenerationBlocked(
                f"项目 {project_id} 不存在，无法生成大纲。"
                "请先确认项目 ID，或在项目列表中新建项目。"
            )

        # 两类投影都必须一致：叙事线状态影响安排哪些线推进，大纲 revision
        # 影响 Agent 填 expected_revision。任一不一致都阻止编排，不静默修复。
        self._outlines.require_consistent_projection(project_id)
        self._lines.require_consistent_projection(project_id)

        return OutlineDirectorTask(
            project_id=project_id,
            patch_id=f"outline-{required_level.value}-{new_patch_suffix()}",
            objective=objective,
            required_level=required_level,
            target_status=OutlineWriteStatus.PLAN,
            volume_number=volume_number,
            covers_from=covers_from,
            covers_to=covers_to,
            completed_chapters=self._completed_chapters(project_id),
            existing_outlines=self._existing_outlines(project_id),
            narrative_lines=self._active_line_links(project_id),
        )

    def _build_context_packet(self, project_id: str, *, job_id: str | None) -> ContextPacket | None:
        """组装对话模式的 ContextPacket（无 chapter_id）。

        冷启动阶段还没有章节，因此走 `build_for_chat`：它的 `chapter_id`
        是 None，红线按项目当前进度章号解析（规格 11.2）。

        candidate 层不会出现在里面——`ContextPacket` 的
        `check_no_candidate_content` 校验器与 Repository 的
        `status IN ('canon','plan')` 过滤共同保证这一点（规格最高原则 17）。
        """
        return self._context.build_for_chat(project_id=project_id, agent_id="outline_director", job_id=job_id)

    def _stall_alerts(self, project_id: str) -> list[NarrativeLineStallAlert]:
        """结构化停滞告警（规格 12.3）。"""
        return list(self._lines.stalled_lines(project_id).alerts)

    def _completed_chapters(self, project_id: str) -> list[int]:
        """已提交章节的章号。

        委托给 `outline_service.committed_chapter_numbers`：滚动窗口计算、
        PUT 入口的改写保护与卷纲修订的下游标注必须用同一个口径，
        否则其中一处会先漂移（详见该函数的说明）。
        """
        return committed_chapter_numbers(self._chapters, project_id)

    def _existing_outlines(self, project_id: str) -> list[OutlineSnapshot]:
        """现有大纲的只读快照，含 revision。

        取 `list_outline_projections`：revision 的权威来源是投影表，
        Agent 要靠它填 `expected_revision`。candidate 不进快照——
        Agent 不该看见还没被确认的大纲（规格最高原则 17）。
        """
        snapshots: list[OutlineSnapshot] = []
        for row in self._bible.list_outline_projections(project_id):
            if row.get("status") not in ("canon", "plan"):
                continue
            payload = _loads(row.get("payload"))
            snapshots.append(OutlineSnapshot(
                asset_id=row["asset_id"],
                level=row["level"],
                name=payload.get("name") or row["level"],
                status=row["status"],
                revision=int(row["revision"]),
                covers_from=row.get("covers_from"),
                covers_to=row.get("covers_to"),
                volume_number=payload.get("volume_number"),
                summary=(payload.get("content") or "")[:200],
            ))
        return snapshots

    def _active_line_links(self, project_id: str) -> list[NarrativeLineLinkInput]:
        """可供关联的叙事线。主线优先（Repository 已按 line_type 排序）。"""
        return [
            NarrativeLineLinkInput(line_asset_id=record.asset_id)
            for record in self._bible.list_active_narrative_lines(project_id)
        ]


def new_patch_suffix() -> str:
    """patch_id 的后缀。

    用 State Manager 的 id 生成器，全项目一套 id 形态；
    截断到 12 位是为了让 patch_id 在日志里可读。
    """
    from database.state_manager import new_id

    return new_id()[:12]


def _loads(raw: Any) -> dict[str, Any]:
    import json

    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}
