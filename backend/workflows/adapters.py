"""端口适配器：把既有实现桥接到 workflows/ports.py 的端口形状。

## 为什么需要这一层

`workflows/ports.py` 的端口是按「节点需要什么」定义的；既有实现
（`ContextBuilder`、各 Agent）是按自己的领域定义的。两者签名不一致：

| 端口 | 既有实现（context_builder.py:1063） | 差异 |
| --- | --- | --- |
| `ContextBuilderPort.build` | `ContextBuilder.build` | `chapter_id` 必填、无 `project_id` |

适配器把差异收在一个地方，而不是让节点去迁就实现、或让端口定义假装
和实现一致。后者会让「端口」失去意义——端口存在的价值就是节点不必知道
下游是 ContextBuilder 还是别的东西。

适配器**不**吞异常、**不**补默认值。缺 chapter_id 就抛中文领域异常
（规格 16：找不到就阻止运行，不静默回退）。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from typing import Any

from agents.envelope import AgentRunStatus
from agents.envelope import AgentRunStatus
from agents.ai_style_detector import AiStyleDetectorAgent
from agents.checkers import ContinuityCheckerAgent, RedlineCheckerAgent
from agents.draft_revisor import DraftRevisorAgent
from agents.prose_writer import ProseWriterAgent
from agents.reviewers import ReviewerEditorAgent, ReviewerProfessionalAgent, ReviewerReaderAgent
from agents.outline_director import OutlineDirectorAgent
from agents.workflow_planners import _WorkflowPlannerAgent
from database.agent_run_audit import AgentRunAuditStore
from schemas.context import ContextPacket
from schemas.outline import OutlineDirectorInput
from schemas.writing import ChapterBlueprint
from services.context_builder import ContextBuildError, ContextBuilder
from workflows.crews.planning_crew import (
    PLANNING_CREW_MEMBERS,
    build_planning_crew,
)
from workflows.ports import (
    ContextPacketBridgePort,
    ContextPacketUnavailableError,
    WorkflowDomainError,
)

logger = logging.getLogger("novel_os.workflows.adapters")


class OutlineDirectorAdapter:
    """把 OutlineDirectorAgent 接入 workflow 端口并追加运行审计。"""

    def __init__(self, agent_factory: Any, audit_store: AgentRunAuditStore) -> None:
        self._agent_factory = agent_factory
        self._audit = audit_store

    def update_outline(
        self, *, input: OutlineDirectorInput, job_id: str, node_name: str
    ) -> dict[str, Any]:
        agent: OutlineDirectorAgent = self._agent_factory(job_id)
        envelope = agent.run(
            input.task,
            context_packet=input.context_packet,
            stall_alerts=input.stall_alerts,
            job_id=job_id,
            node_name=node_name,
        )
        self._audit.record(envelope)
        if envelope.status is not AgentRunStatus.OK or envelope.output is None:
            raise WorkflowDomainError(
                "大纲导演未能产出合规的大纲提案："
                f"{envelope.error_detail or '未提供失败详情。'}"
            )
        return {
            "updated": bool(envelope.output.items),
            "summary": envelope.output.reason,
            "patch": envelope.output.model_dump(mode="json"),
        }


class WorkflowPlannerAdapter:
    """将一个无数据库 Agent 适配为节奏、伏笔或约束端口。"""

    def __init__(
        self,
        agent_factory: Any,
        audit_store: AgentRunAuditStore,
        context_packet_bridge: ContextPacketBridgePort,
    ) -> None:
        self._agent_factory = agent_factory
        self._audit = audit_store
        self._context_packet_bridge = context_packet_bridge

    def run(
        self,
        *,
        context: dict[str, Any],
        job_id: str,
        node_name: str,
    ) -> Any:
        packet_id = context.get("context_packet_id")
        project_id = context.get("project_id")
        if not isinstance(packet_id, str) or not isinstance(project_id, str):
            raise ContextPacketUnavailableError("规划 Agent 缺少 ContextPacket 或项目标识。")
        packet = self._context_packet_bridge.get(
            packet_id=packet_id, project_id=project_id
        )
        chapter_blueprint = context.get("chapter_blueprint")
        if not isinstance(chapter_blueprint, dict):
            raise WorkflowDomainError("规划 Agent 缺少已校验的章节蓝图。")
        agent: _WorkflowPlannerAgent[Any] = self._agent_factory(job_id)
        envelope = agent.run_for_chapter(
            context_packet=packet.render(),
            chapter_blueprint=ChapterBlueprint.model_validate(chapter_blueprint),
            job_id=job_id,
            node_name=node_name,
        )
        self._audit.record(envelope)
        if envelope.status is not AgentRunStatus.OK or envelope.output is None:
            raise WorkflowDomainError(
                f"{agent.agent_id} 未能产出合规结果："
                f"{envelope.error_detail or '未提供失败详情。'}"
            )
        return envelope.output


class PacingControllerAdapter(WorkflowPlannerAdapter):
    def plan_pacing(self, *, context: dict[str, Any], job_id: str, node_name: str) -> dict[str, Any]:
        return self.run(context=context, job_id=job_id, node_name=node_name).model_dump(mode="json")


class ForeshadowTrackerAdapter(WorkflowPlannerAdapter):
    def plan_foreshadow(self, *, context: dict[str, Any], job_id: str, node_name: str) -> dict[str, Any]:
        return self.run(context=context, job_id=job_id, node_name=node_name).model_dump(mode="json")


class ConstraintKeeperAdapter(WorkflowPlannerAdapter):
    def collect(self, *, context: dict[str, Any], job_id: str, node_name: str) -> list[dict[str, Any]]:
        return [item.model_dump(mode="json") for item in self.run(context=context, job_id=job_id, node_name=node_name).items]


class ContextPacketBridgeAdapter:
    """把 ContextBuilder 的只读加载能力暴露给 workflow。"""

    def __init__(self, builder: ContextBuilder) -> None:
        self._builder = builder

    def get(self, *, packet_id: str, project_id: str) -> ContextPacket:
        try:
            return self._builder.get_packet(packet_id=packet_id, project_id=project_id)
        except ContextBuildError as exc:
            raise ContextPacketUnavailableError(str(exc)) from exc


class ContextBuilderAdapter:
    """把 `ContextBuilder` 适配成 `ContextBuilderPort`。

    真实 `ContextBuilder.build` 返回 `ContextPacket` 对象，
    节点只需要 packet_id / total_tokens / truncated_sources 三项
    （见 `ChapterWorkflowState.context_packet_id` 的注释：不搬运正文）。
    """

    def __init__(
        self,
        builder: ContextBuilder,
        *,
        budget_agent_ids: Sequence[str] = (),
    ) -> None:
        """
        Args:
            budget_agent_ids: 共用这份 packet 的 Agent，用于按能力槽位解析预算。
                留空则退回 `ContextBuilder` 的兜底预算（8000 token）——
                W23 时代的测试替身与旧装配就是这个形态，保持可用。

                **「用哪些 Agent 的预算」是装配期决策，不是运行时决策**，
                所以从构造参数进来而不是扩 `ContextBuilderPort` 协议：
                协议是 workflow 与实现之间的契约，为一个预算参数扩协议
                会让所有实现该 Protocol 的测试替身跟着改，
                而它们对预算这件事一无所知也不需要知道。
        """
        self._builder = builder
        self._budget_agent_ids = tuple(budget_agent_ids)

    def build(
        self, *, project_id: str, chapter_id: str | None, job_id: str
    ) -> dict[str, Any]:
        """组装 ContextPacket，返回节点需要的三项摘要。

        Raises:
            ContextPacketUnavailableError: chapter_id 缺失时。真实
                `ContextBuilder.build` 的 `chapter_id` 是必填关键字参数
                （context_builder.py:1066），没有章节就无法组装上下文；
                这里显式阻止而不是传 None 让下游报出难定位的错误。
        """
        if not chapter_id:
            raise ContextPacketUnavailableError(
                "缺少 chapter_id。ContextPacket 必须绑定具体章节才能组装"
                "（规格 11.3），规划阶段请先建章再进入 build_context 节点。"
            )

        packet = self._builder.build(
            chapter_id=chapter_id,
            job_id=job_id,
            budget_agent_ids=self._budget_agent_ids,
        )

        # project_id 只用于日志核对：ContextBuilder 从 chapter 反查项目，
        # 若与执行器带入的 project_id 不一致，说明 job 与章节对不上。
        if packet.project_id != project_id:
            raise ContextPacketUnavailableError(
                f"章节 {chapter_id} 属于项目 {packet.project_id}，"
                f"但任务声明的项目是 {project_id}，拒绝继续。"
            )

        return {
            "packet_id": packet.packet_id,
            "total_tokens": packet.total_tokens,
            "truncated_sources": [
                source.value if hasattr(source, "value") else str(source)
                for source in packet.truncated_sources
            ],
        }


class AgentReviewerAdapter:
    def __init__(self, factory: Any, audit_store: AgentRunAuditStore, bridge: ContextPacketBridgePort) -> None:
        self._factory = factory
        self._audit = audit_store
        self._bridge = bridge

    def review(self, *, context: dict[str, Any], job_id: str, node_name: str) -> list[dict[str, Any]]:
        packet = self._bridge.get(packet_id=context["context_packet_id"], project_id=context["project_id"])
        agent = self._factory(job_id)
        envelope = agent.run_review(
            prose_draft=context["prose_draft"],
            context_packet=packet.render(),
            chapter_blueprint=context.get("chapter_blueprint") or {},
            job_id=job_id,
            node_name=node_name,
        )
        self._audit.record(envelope)
        if envelope.status is not AgentRunStatus.OK or envelope.output is None:
            raise WorkflowDomainError(f"审校 Agent 未能产出合规结果：{envelope.error_detail or '未提供失败详情。'}")
        return [item.model_dump(mode="json") for item in envelope.output.findings]


class AgentCheckerAdapter:
    def __init__(self, factory: Any, audit_store: AgentRunAuditStore, bridge: ContextPacketBridgePort) -> None:
        self._factory = factory
        self._audit = audit_store
        self._bridge = bridge

    def check_structured(self, *, context: dict[str, Any], job_id: str, node_name: str) -> dict[str, Any]:
        packet = self._bridge.get(packet_id=context["context_packet_id"], project_id=context["project_id"])
        agent = self._factory(job_id)
        envelope = agent.run_check(
            prose_draft=context["prose_draft"],
            context_packet=packet.render(),
            chapter_blueprint=context.get("chapter_blueprint") or {},
            job_id=job_id,
            node_name=node_name,
        )
        self._audit.record(envelope)
        if envelope.status is not AgentRunStatus.OK or envelope.output is None:
            raise WorkflowDomainError(f"检测 Agent 未能产出合规结果：{envelope.error_detail or '未提供失败详情。'}")
        return envelope.output.model_dump(mode="json")

    def check(self, *, context: dict[str, Any], job_id: str, node_name: str) -> list[dict[str, Any]]:
        return self.check_structured(context=context, job_id=job_id, node_name=node_name)["findings"]


class ProseWriterAdapter:
    def __init__(self, factory: Any, bridge: ContextPacketBridgePort) -> None:
        self._factory = factory
        self._bridge = bridge

    def write(self, *, context: dict[str, Any], job_id: str, node_name: str) -> str:
        packet = self._bridge.get(packet_id=context["context_packet_id"], project_id=context["project_id"])
        envelope = self._factory(job_id).write_prose(
            context_packet=packet.render(),
            chapter_blueprint=context["chapter_blueprint"],
            pacing_plan=context.get("pacing_plan") or {},
            foreshadow_plan=context.get("foreshadow_plan") or {},
            character_constraints=context.get("character_constraints") or [],
            worldbuilding_constraints=context.get("worldbuilding_constraints") or [],
            job_id=job_id,
            node_name=node_name,
        )
        if envelope.status is not AgentRunStatus.OK or envelope.output is None:
            raise WorkflowDomainError(f"正文写手未能产出合规正文：{envelope.error_detail or '未提供失败详情。'}")
        return envelope.output.content


class AiStyleDetectorAdapter:
    def __init__(self, factory: Any) -> None:
        self._factory = factory

    def detect(self, *, prose_draft: str, job_id: str, node_name: str, style_profile: dict[str, Any] | None = None) -> dict[str, Any]:
        from schemas.style_profile import StyleProfile
        profile = StyleProfile.model_validate(style_profile) if style_profile else None
        envelope = self._factory(job_id).detect_ai_style(
            prose_draft=prose_draft, style_profile=profile, job_id=job_id, node_name=node_name
        )
        if envelope.status is not AgentRunStatus.OK or envelope.output is None:
            raise WorkflowDomainError(f"AI 味规则检测失败：{envelope.error_detail or '未提供失败详情。'}")
        return envelope.output.model_dump(mode="json")


class DraftRevisorAdapter:
    def __init__(self, factory: Any) -> None:
        self._factory = factory

    def revise(self, *, context: dict[str, Any], job_id: str, node_name: str) -> dict[str, Any]:
        envelope = self._factory(job_id).revise_draft(
            prose_draft=context["prose_draft"],
            findings=context.get("findings") or [],
            chapter_blueprint=context.get("chapter_blueprint") or {},
            job_id=job_id,
            node_name=node_name,
        )
        if envelope.status is not AgentRunStatus.OK or envelope.output is None:
            raise WorkflowDomainError(f"修订 Agent 未能产出合规补丁：{envelope.error_detail or '未提供失败详情。'}")
        output = envelope.output
        payload = output.model_dump(mode="json")
        payload["edits"] = [item.model_dump(mode="json") for item in output.edits]
        return payload


class SelectionRevisorAdapter:
    """选区改写 / 扩写 / 润色。

    与 `DraftRevisorAdapter` 分开：那个吃 `prose_draft + findings`（按审校意见
    修整章），这里吃 `selected_text + instruction`（按用户要求改一段），
    两者给 reviser 的 context 形状不同。

    返回 `{"revised_text": ...}`：节点只要新文那一段，不需要补丁包装——
    补丁由 `persist_selection_patch` 用选区坐标自己拼。
    """

    def __init__(self, factory: Any) -> None:
        self._factory = factory

    def revise(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> dict[str, Any]:
        agent = self._factory(job_id)
        # 复用 reviser 的 revise_draft：把选区当成待修订的「正文」，
        # 把操作要求当成一条 finding。这样不必给 reviser 另写一份 prompt。
        findings = [{
            "finding_id": f"selection_{context.get('operation') or 'rewrite'}",
            "severity": "major",
            "description": context.get("instruction") or "",
            "suggestion": context.get("user_instruction") or "",
        }]
        envelope = agent.revise_draft(
            prose_draft=context["selected_text"],
            findings=findings,
            chapter_blueprint={"context_packet": context.get("context_packet") or ""},
            job_id=job_id,
            node_name=node_name,
        )
        if envelope.status is not AgentRunStatus.OK or envelope.output is None:
            raise WorkflowDomainError(
                "改写 Agent 未能产出结果："
                f"{envelope.error_detail or '未提供失败详情。'}"
            )
        edits = envelope.output.edits
        if not edits:
            raise WorkflowDomainError("改写 Agent 没有给出任何改动。")
        # 选区改写只要一处结果：整段选区换成新文。多个 edit 时取拼接，
        # 因为它们描述的都是这一段之内的改动。
        return {"revised_text": "".join(item.revised_text for item in edits)}


class ProseContinuerAdapter:
    """续写：光标前文 → 一段新文。"""

    def __init__(self, factory: Any) -> None:
        self._factory = factory

    def continue_prose(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> dict[str, Any]:
        envelope = self._factory(job_id).continue_prose(
            preceding_text=context["preceding_text"],
            context_packet=context.get("context_packet") or "",
            chapter_goal=context.get("chapter_goal") or "",
            instruction=context.get("instruction") or "",
            job_id=job_id,
            node_name=node_name,
        )
        if envelope.status is not AgentRunStatus.OK or envelope.output is None:
            raise WorkflowDomainError(
                f"续写未能产出结果：{envelope.error_detail or '未提供失败详情。'}"
            )
        return envelope.output.model_dump(mode="json")


class SummarizerAdapter:
    """整章或选区摘要（规格 7.4）。"""

    def __init__(self, factory: Any) -> None:
        self._factory = factory

    def summarize(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> dict[str, Any]:
        envelope = self._factory(job_id).summarize(
            source_text=context["source_text"],
            scope_note=context.get("scope_note") or "",
            job_id=job_id,
            node_name=node_name,
        )
        if envelope.status is not AgentRunStatus.OK or envelope.output is None:
            raise WorkflowDomainError(
                f"总结未能产出结果：{envelope.error_detail or '未提供失败详情。'}"
            )
        return envelope.output.model_dump(mode="json")


class SelectionPatchWriterAdapter:
    """把选区改写结果落成待确认补丁。

    补丁**不是 Canon**——它是变更提案，正文要等用户逐条确认才改
    （最高原则 12、13；规格 25.1 不放宽项）。所以走 `RevisionPatchService`，
    不经 State Manager。
    """

    def __init__(self, patch_service: Any) -> None:
        self._service = patch_service

    def create_selection_patch(
        self,
        *,
        chapter_id: str,
        job_id: str,
        original_text: str,
        replacement_text: str,
        start_offset: int,
        end_offset: int,
        operation: str,
        base_draft_hash: str,
        blocker_findings: list[dict[str, Any]],
    ) -> str:
        labels = {
            "selection_polish": "润色",
            "selection_rewrite": "改写",
            "selection_expand": "扩写",
            "chapter_continue": "续写",
        }
        reason = f"{labels.get(operation, operation)}（由你在正文里发起）"
        if blocker_findings:
            # 撞了红线也照样落库，但把它写进理由里让用户在确认前看见。
            # 选区分支没有自动修订循环，系统丢掉补丁的话用户只能再点一次，
            # 而结果大概率一样——逐条确认本来就是用户的职责。
            reason += (
                f"。注意：这次改写有 {len(blocker_findings)} 处触发了红线或连续性"
                "阻断项，确认前请先看审阅意见。"
            )
        patch = self._service.create(
            chapter_id=chapter_id,
            target_finding_id=f"selection_{operation}",
            original_text=original_text,
            replacement_text=replacement_text,
            start_offset=start_offset,
            end_offset=end_offset,
            reason=reason,
            base_draft_hash=base_draft_hash,
            job_id=job_id,
        )
        return patch.patch_id


class PlanningCrewBlueprintError(WorkflowDomainError):
    """Planning Crew 的输出不是合法的 ChapterBlueprint。"""

    def __init__(self, detail: str) -> None:
        super().__init__(f"章节蓝图不合契约：{detail}")


#: ChapterBlueprint 的必填字段。W23 先钉住这三项——它们是
#: quality_gate_blueprint 与后续 write_prose 都要读的最小集合。
BLUEPRINT_REQUIRED_FIELDS = ("scene_list", "key_beats", "chapter_goal")


class PlanningCrewAdapter:
    """把 `workflows.crews.planning_crew` 适配成 `PlanningCrewPort`。

    职责分工：
    - `build_planning_crew`（crews 层）：只管按 8 条约束装配 Crew。
    - 本适配器（workflows 层）：解析 LLM、渲染 Task、校验输出。

    解析 LLM 要用 ModelResolver / SecretStore / build_provider，
    那三个名字在 crews 层被架构守卫禁止——所以这一步必须留在这一层。

    Args:
        llm_factory: 形如 `build_crew_llm` 的可调用对象，
            签名 `(agent_id: str, job_id: str | None) -> NovelOSCrewLLM`。
            测试注入返回 Fake Provider 包装的假实现。
    """

    def __init__(self, llm_factory: Any) -> None:
        self._llm_factory = llm_factory

    def plan_chapter(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> dict[str, Any]:
        """跑一轮 Planning Crew，返回已校验的 ChapterBlueprint dict。"""
        llms = {
            member.agent_id: self._llm_factory(
                agent_id=member.agent_id, job_id=job_id
            )
            for member in PLANNING_CREW_MEMBERS
        }

        rendered = json.dumps(context, ensure_ascii=False, sort_keys=True)
        task_descriptions = {
            member.agent_id: (
                f"你是{member.role}。请基于以下上下文完成你的部分：\n{rendered}"
            )
            for member in PLANNING_CREW_MEMBERS
        }

        crew = build_planning_crew(
            llms=llms,
            task_descriptions=task_descriptions,
            expected_output=(
                "一个 JSON 对象，至少包含 scene_list（场景数组）、"
                "key_beats（关键情节点数组）、chapter_goal（本章目标）。"
            ),
        )

        result = crew.kickoff()
        return self._validate_blueprint(result)

    @staticmethod
    def _validate_blueprint(result: Any) -> dict[str, Any]:
        """把 Crew 的收敛输出解析并校验成 ChapterBlueprint dict。

        规格 9.7 第 8 条要求过 Schema 校验。这里不做「尽力解析」：
        解析不出 JSON、或缺必填字段，都抛异常交给节点按规格 17.5 处理。
        """
        raw = getattr(result, "raw", None)
        if raw is None:
            raw = str(result)

        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise PlanningCrewBlueprintError(
                f"Crew 输出不是合法 JSON：{exc}"
            ) from exc

        if not isinstance(parsed, dict):
            raise PlanningCrewBlueprintError(
                f"Crew 输出的顶层结构是 {type(parsed).__name__}，应为对象。"
            )

        missing = [f for f in BLUEPRINT_REQUIRED_FIELDS if f not in parsed]
        if missing:
            raise PlanningCrewBlueprintError(
                f"缺少必填字段：{', '.join(missing)}"
            )

        return parsed
