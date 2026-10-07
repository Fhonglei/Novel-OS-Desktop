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

import copy
import json
import logging
from collections.abc import Sequence
from typing import Any

from pydantic import ValidationError

from agents.envelope import AgentRunStatus
from agents.ai_style_detector import AiStyleDetectorAgent
from agents.checkers import ContinuityCheckerAgent, RedlineCheckerAgent
from agents.draft_revisor import DraftRevisorAgent
from agents.prose_writer import ProseWriterAgent
from agents.reviewers import ReviewerEditorAgent, ReviewerProfessionalAgent, ReviewerReaderAgent
from agents.outline_director import OutlineDirectorAgent
from workflows.crew_prompts import prepare_prompt, flush_audits
from agents.workflow_planners import _WorkflowPlannerAgent
from database.agent_run_audit import AgentRunAuditStore
from schemas.bible import AssetType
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
from utils.creative_requirements import render_creative_requirements
from utils.json_text import strip_json_fence

logger = logging.getLogger("novel_os.workflows.adapters")


def _drop_extra_fields(payload: dict[str, Any], error: ValidationError) -> dict[str, Any] | None:
    """全部错误都是「多了契约外字段」时，返回删掉这些字段后的副本；否则 None。

    2026-09-29 真实整章实测：规划 Crew 在 `reader_pull` 里多写了一个
    `expectation_management_note`，`extra="forbid"` 让整章失败——而那个字段契约里
    没有任何含义，下游也不读。缺必填、类型不对仍然拒绝：那是真正的契约违例，
    本函数只放过「多说了一句」这一种。删掉的路径记进日志，不静默。
    """
    errors = error.errors()
    if not errors or any(item.get("type") != "extra_forbidden" for item in errors):
        return None
    pruned = copy.deepcopy(payload)
    dropped: list[str] = []
    for item in errors:
        *parents, leaf = item["loc"]
        node: Any = pruned
        for key in parents:
            node = node[key]
        if isinstance(node, dict) and leaf in node:
            del node[leaf]
            dropped.append(".".join(str(part) for part in item["loc"]))
    logger.warning("章节蓝图含契约外字段，已丢弃后校验：%s", "、".join(dropped))
    return pruned


def _record(audit_store: AgentRunAuditStore | None, envelope: Any) -> None:
    """记一次 Agent 运行，写失败不影响业务。

    ## 为什么允许 audit_store 为 None

    这些适配器原本不收审计入口，改成必填会让每个既有测试替身都要多传一个参数。
    留成可选 + 集中在这里判空，让「漏传」只丢审计、不改行为。生产装配是否真的
    传了，由 `test_agent_run_accounting.py` 扫 `main.py` 钉住。

    ## 为什么写失败只记日志

    审计是旁路：因为记不上一行运行记录而让用户已经等了半分钟的正文失败，代价
    比少一行统计大得多。但必须 warning 到日志里，否则「统计为什么少了」无从查。
    """
    if audit_store is None:
        return
    try:
        audit_store.record(envelope)
    except Exception:
        logger.warning(
            "Agent 运行审计写入失败：agent=%s node=%s job=%s，"
            "本次调用的 token 与成本不会计入统计。",
            getattr(envelope, "agent_id", "?"),
            getattr(envelope, "node_name", "?"),
            getattr(envelope, "job_id", "?"),
            exc_info=True,
        )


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
        return self.build_for_agents(
            project_id=project_id, chapter_id=chapter_id, job_id=job_id,
            budget_agent_ids=self._budget_agent_ids,
        )

    def build_for_agents(
        self, *, project_id: str, chapter_id: str | None, job_id: str,
        budget_agent_ids: Sequence[str],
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
            budget_agent_ids=budget_agent_ids,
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
        # 来源取执行信封中的固定 Agent 标识，模型自报名称不能决定意见归属。
        return [
            {**item.model_dump(mode="json"), "source_agent": envelope.agent_id}
            for item in envelope.output.findings
        ]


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
        report = envelope.output.model_dump(mode="json")
        # 只纠正来源身份，正文证据、事实事件和其他报告字段保持原样。
        report["findings"] = [
            {**item, "source_agent": envelope.agent_id} for item in report["findings"]
        ]
        return report

    def check(self, *, context: dict[str, Any], job_id: str, node_name: str) -> list[dict[str, Any]]:
        return self.check_structured(context=context, job_id=job_id, node_name=node_name)["findings"]


class ProseWriterAdapter:
    """正文写手。

    ## 为什么这里必须记账

    实测一次整章生成：上游收到 23 次请求，`agent_runs` 只有 9 行——写正文、
    AI 味检测、修订这三个 Agent 的运行**完全没进账**。而正文写手是全链里
    prompt 最大、输出最长的一个（那次实测 12315 字 prompt / 4096 上限），
    也就是说漏掉的恰好是最贵的一次调用。

    后果不是少一行审计：首页的成本与 token 统计、估算器校准
    （`test_estimator_calibration`）、失败后的降级建议（`FallbackGateService`）
    读的都是 `agent_runs`。少记 = 用户看到的花费系统性偏低，而这类偏差不会
    报错，只会在账单上出现。

    记账放在**状态判断之前**：失败的调用照样烧了 token，不记等于让失败免费。
    """

    def __init__(
        self,
        factory: Any,
        bridge: ContextPacketBridgePort,
        audit_store: AgentRunAuditStore | None = None,
    ) -> None:
        self._factory = factory
        self._bridge = bridge
        self._audit = audit_store

    def write(self, *, context: dict[str, Any], job_id: str, node_name: str) -> str:
        packet = self._bridge.get(packet_id=context["context_packet_id"], project_id=context["project_id"])
        envelope = self._factory(job_id).write_prose(
            context_packet=packet.render(),
            chapter_blueprint=context["chapter_blueprint"],
            pacing_plan=context.get("pacing_plan") or {},
            foreshadow_plan=context.get("foreshadow_plan") or {},
            character_constraints=context.get("character_constraints") or [],
            worldbuilding_constraints=context.get("worldbuilding_constraints") or [],
            chapter_target_words=context.get("chapter_target_words"),
            chapter_word_tolerance=context.get("chapter_word_tolerance"),
            creative_requirements=context.get("creative_requirements"),
            # 文笔控制的两个输入。缺省 None 而不是 {}：写手要区分
            # 「未配置」与「配置了但字段为空」，前者按通用文风写，
            # 后者说明用户建过档案但没填，措辞不同（见 _render_* 两个函数）。
            style_profile=context.get("style_profile"),
            craft_reference=context.get("craft_reference"),
            author_preferences=context.get("author_preferences") or [],
            recurring_phrases=context.get("recurring_phrases") or [],
            job_id=job_id,
            node_name=node_name,
        )
        _record(self._audit, envelope)
        if envelope.status is not AgentRunStatus.OK or envelope.output is None:
            raise WorkflowDomainError(f"正文写手未能产出合规正文：{envelope.error_detail or '未提供失败详情。'}")
        return envelope.output.content


class AiStyleDetectorAdapter:
    """AI 味规则检测。记账理由见 `ProseWriterAdapter`。"""

    def __init__(self, factory: Any, audit_store: AgentRunAuditStore | None = None) -> None:
        self._factory = factory
        self._audit = audit_store

    def detect(self, *, prose_draft: str, job_id: str, node_name: str, style_profile: dict[str, Any] | None = None) -> dict[str, Any]:
        from schemas.style_profile import StyleProfile
        profile = StyleProfile.model_validate(style_profile) if style_profile else None
        envelope = self._factory(job_id).detect_ai_style(
            prose_draft=prose_draft, style_profile=profile, job_id=job_id, node_name=node_name
        )
        _record(self._audit, envelope)
        if envelope.status is not AgentRunStatus.OK or envelope.output is None:
            raise WorkflowDomainError(f"AI 味规则检测失败：{envelope.error_detail or '未提供失败详情。'}")
        return envelope.output.model_dump(mode="json")


class DraftRevisorAdapter:
    """按审校意见修整章。记账理由见 `ProseWriterAdapter`。"""

    def __init__(self, factory: Any, audit_store: AgentRunAuditStore | None = None) -> None:
        self._factory = factory
        self._audit = audit_store

    def revise(self, *, context: dict[str, Any], job_id: str, node_name: str) -> dict[str, Any]:
        findings = list(context.get("findings") or [])
        if context.get("user_instruction"):
            # 现有修订 Prompt 以 Findings 为输入，作者意见必须进入同一条真实调用链。
            findings.append({
                "finding_id": "author-feedback", "severity": "major", "source": "author",
                "description": context["user_instruction"], "suggestion": context["user_instruction"],
            })
        envelope = self._factory(job_id).revise_draft(
            prose_draft=context["prose_draft"],
            findings=findings,
            chapter_blueprint=context.get("chapter_blueprint") or {},
            job_id=job_id,
            node_name=node_name,
        )
        _record(self._audit, envelope)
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

    记账理由见 `ProseWriterAdapter`：选区润色是写作时点得最频繁的操作，
    一次不记就等于一整天的零散改写全部不计成本。
    """

    def __init__(self, factory: Any, audit_store: AgentRunAuditStore | None = None) -> None:
        self._factory = factory
        self._audit = audit_store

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
            chapter_blueprint={
                "context_packet": context.get("context_packet") or "",
                "full_chapter_reference": context.get("full_text") or "",
                "revision_boundary": "整章仅作上下文参考；只修改选区，不新增或改变人物、事实、设定与事件结果。",
            },
            job_id=job_id,
            node_name=node_name,
        )
        _record(self._audit, envelope)
        if envelope.status is not AgentRunStatus.OK or envelope.output is None:
            raise WorkflowDomainError(
                "改写 Agent 未能产出结果："
                f"{envelope.error_detail or '未提供失败详情。'}"
            )
        patch = envelope.output
        selected_text = context["selected_text"]
        # 模型补丁只覆盖选区内的一处；必须保留该处前后未修改的原文。
        import hashlib
        if (patch.base_draft_hash != hashlib.sha256(selected_text.encode("utf-8")).hexdigest()
                or patch.end_offset > len(selected_text)
                or selected_text[patch.start_offset:patch.end_offset] != patch.original_text):
            raise WorkflowDomainError("改写补丁与当前选区不一致，请重新选择文本后重试。")
        revised = (
            selected_text[:patch.start_offset]
            + patch.replacement_text
            + selected_text[patch.end_offset:]
        )
        return {"revised_text": revised}


class ProseContinuerAdapter:
    """续写：光标前文 → 一段新文。记账理由见 `ProseWriterAdapter`。"""

    def __init__(self, factory: Any, audit_store: AgentRunAuditStore | None = None) -> None:
        self._factory = factory
        self._audit = audit_store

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
        _record(self._audit, envelope)
        if envelope.status is not AgentRunStatus.OK or envelope.output is None:
            raise WorkflowDomainError(
                f"续写未能产出结果：{envelope.error_detail or '未提供失败详情。'}"
            )
        return envelope.output.model_dump(mode="json")


class SummarizerAdapter:
    """整章或选区摘要（规格 7.4）。记账理由见 `ProseWriterAdapter`。"""

    def __init__(self, factory: Any, audit_store: AgentRunAuditStore | None = None) -> None:
        self._factory = factory
        self._audit = audit_store

    def summarize(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> dict[str, Any]:
        envelope = self._factory(job_id).summarize(
            source_text=context["source_text"],
            scope_note=context.get("scope_note") or "",
            job_id=job_id,
            node_name=node_name,
        )
        _record(self._audit, envelope)
        if envelope.status is not AgentRunStatus.OK or envelope.output is None:
            raise WorkflowDomainError(
                f"总结未能产出结果：{envelope.error_detail or '未提供失败详情。'}"
            )
        return envelope.output.model_dump(mode="json")


class ChapterSummarizerAdapter:
    """把摘要 Agent 接到提交后闭环的第 1 项（规格第 16 章第 1 项、7.4）。

    ## 为什么这一项需要真摘要

    `chapters.summary` 有消费端：`ContextBuilder` 的第 9b 档把它渲染成
    「### 第 N 章 标题（摘要）」喂给后续章节（context_builder.py:623）。

    在此之前这一项写的是**正文前 500 字**（`deterministic_truncation`）。于是
    模型读到的每一条「第 N 章摘要」其实都是那一章的**开头**——它永远不知道
    任何一章是怎么收尾的。写到几十章之后表现为「设定莫名其妙变了」，而真正
    的原因在这里：模型手上那份「前情」系统性地缺了每一章的后半段。

    审计里那句 `is_model_generated=False` 拦不住这件事：它记在审计行里，
    而进 prompt 的是 `chapters.summary` 的**文本**，标题上只写着「（摘要）」。

    ## 与 summarize 节点共用同一个 Agent

    工具栏那个「总结」跑的是草稿（结果只回界面，不落库，见 `ChapterSummary`
    的说明）；这一项跑的是已提交正文。同一个 Agent、同一个 prompt，区别只在
    `scope_note` 与调用时机。
    """

    #: 摘要的目标长度提示。写进 `scope_note` 而不是截断产出：截断会把最后一句
    #: 砍掉一半，而摘要的最后一句往往正是「这一章收在哪里」。
    TARGET_CHARS = 400

    def __init__(self, factory: Any, audit_store: AgentRunAuditStore | None = None) -> None:
        self._factory = factory
        self._audit = audit_store

    def __call__(self, chapter: dict[str, Any]) -> dict[str, Any]:
        """`PostcommitService` 的 `ChapterSummarizer` 契约：章节 → 摘要字典。"""
        text = str(chapter.get("content") or "")
        if not text.strip():
            raise WorkflowDomainError(
                "本章正文为空，无法生成摘要。已提交的章节不应为空，"
                "请检查这一章的内容是否正常。"
            )

        envelope = self._factory(None).summarize(
            source_text=text,
            scope_note=(
                "这是一章**已提交**的完整正文。请写一段供后续章节参考的前情摘要，"
                f"目标 {self.TARGET_CHARS} 字左右。"
                "必须交代这一章**结束时**的状态：谁在哪里、发生了什么变化、"
                "留下了什么未解决的事。只写这一章里确实写到的内容，不要推测后续。"
                "同一次输出 evidence，逐字摘录关键事件和结尾状态所在的完整原文段落。"
                "后续记忆只使用核对过的原文证据，自由摘要不会作为已验证事实。"
            ),
            node_name="postcommit_summary",
        )
        # 提交后闭环没有 job，`agent_runs.job_id` 因此为 NULL（那一列可空）。
        # 不记的话「提交一章之后自动跑的那些调用」在成本统计里完全不存在，
        # 而用户看到的是提交后花费凭空多了一截却查不到来源。
        _record(self._audit, envelope)
        if envelope.status is not AgentRunStatus.OK or envelope.output is None:
            raise WorkflowDomainError(
                f"章节摘要未能产出结果：{envelope.error_detail or '未提供失败详情。'}"
            )
        return envelope.output.model_dump(mode="json")


class MemoryPatchExtractorAdapter:
    """把记忆 Agent 接到提交后闭环的第 2 项（规格 5.4、16 章第 2 项、17.3）。

    ## 为什么由适配器组装实体清单

    Agent 不查库（架构守卫钉住 `agents/` 不得导入 `database.*`）。而 Agent 必须
    知道本项目已登记了哪些实体、它们当前的字段值是什么——否则它只能凭名字编
    `entity_id`，编出来的那条更新在应用时会被 `commit_service` 以「不是已登记的
    设定」拒绝，可用户已经在确认界面上把它勾中了。

    所以「读库 → 拼清单 → 调 Agent」这三步收在这一层，与其它适配器同一分工。

    ## 只喂 Canon

    清单来自 `list_canon`，不含 candidate 与 plan。理由是最高原则 17：
    未确认的设定不能影响后续产出。一条随口的头脑风暴若能成为 Agent 眼里的
    「现有事实」，它就会围着那条去比对本章、产出一堆基于假设的变更候选。
    """

    #: 喂进 prompt 的资产类型。不是全部 16 类。
    #:
    #: 取的是「有可能发生字段级事实变更」的那几类：人物的状态、地点的归属、
    #: 势力的强弱、物品的下落、关系的亲疏。世界规则、写作风格、红线这些是
    #: **约束**而不是事实——它们不会因为某一章写了什么就变，把它们喂进去只会
    #: 让模型试图给「力量体系」提一条 old → new。
    #: 用枚举成员而不是字符串字面量：`list_canon` 拿到一个不存在的类型名不会
    #: 报错，只会返回空列表，于是清单少一整类实体而没有任何迹象。
    ENTITY_TYPES: tuple[AssetType, ...] = (
        AssetType.CHARACTER,
        AssetType.CHARACTER_RELATION,
        AssetType.CHARACTER_KNOWLEDGE,
        AssetType.LOCATION,
        AssetType.FACTION,
        AssetType.ITEM,
    )

    #: 清单里每个实体最多列几个字段。有界是必要的：一个主角的 payload 可能有
    #: 几十个字段，几十个角色乘起来会把 prompt 顶到上下文上限，而被顶掉的往往
    #: 是后面的正文——那时模型看到的是完整清单加半章正文。
    MAX_FIELDS_PER_ENTITY = 12
    #: 单个字段值的截断长度。长背景故事对「这一章之后变了什么」没有帮助。
    MAX_FIELD_CHARS = 200

    def __init__(
        self, factory: Any, bible_repo: Any, audit_store: AgentRunAuditStore | None = None
    ) -> None:
        self._factory = factory
        self._bible = bible_repo
        self._audit = audit_store

    def __call__(self, chapter: dict[str, Any]) -> dict[str, Any]:
        """`PostcommitService` 的 `MemoryPatchExtractor` 契约：章节 → patch 字典。

        做成 `__call__` 而不是命名方法：那个参数的类型就是
        `Callable[[dict], dict]`，包一层同名方法只是多一次转发。
        """
        text = str(chapter.get("content") or "").strip()
        if not text:
            #: 正文为空时不调模型。调了也只会得到四个空数组，白付一次 token，
            #: 而且审计里会留下一条「提取成功、无变更」，掩盖了「这一章没内容」。
            raise WorkflowDomainError(
                "本章正文为空，无法提取事实变更。已提交的章节不应为空，"
                "请检查这一章的内容是否正常。"
            )

        chapter_number = chapter.get("chapter_number")
        label = f"第 {chapter_number} 章" if chapter_number is not None else "本章"
        title = str(chapter.get("title") or "").strip()
        if title:
            label = f"{label}「{title}」"

        envelope = self._factory(None).extract(
            chapter_text=text,
            chapter_label=label,
            known_entities=self._known_entities(str(chapter["project_id"])),
            node_name="postcommit_memory_patch",
        )
        _record(self._audit, envelope)
        if envelope.status is not AgentRunStatus.OK or envelope.output is None:
            raise WorkflowDomainError(
                f"事实变更提取未能产出结果：{envelope.error_detail or '未提供失败详情。'}"
            )
        return envelope.output.model_dump(mode="json")

    def _known_entities(self, project_id: str) -> str:
        """已登记 Canon 实体清单，每行 `id | 名字 | 字段: 值`。

        清单为空时返回一句说明而不是空串：空串会让 prompt 里那一节变成
        「已登记实体：」后面什么都没有，模型容易理解成「这项输入缺失」而开始
        自行编造 id。明说「一个都没有」才能让它把所有实体都归到 `adds`。
        """
        lines: list[str] = []
        for asset_type in self.ENTITY_TYPES:
            for asset in self._bible.list_canon(project_id, asset_type.value):
                fields = self._describe_fields(asset)
                lines.append(
                    f"{asset.asset_id} | {asset.name}"
                    + (f" | {fields}" if fields else " | （暂无字段）")
                )
        if not lines:
            return "（本项目还没有任何已确认的设定实体，因此不存在可更新的对象。）"
        return "\n".join(lines)

    def _describe_fields(self, asset: Any) -> str:
        """把资产 payload 压成 `字段: 值；字段: 值`。

        只取标量与短列表。嵌套对象展开后没法让模型对上 `field` 该填什么——
        它要填的是一个能被 `fact_assertions.attribute` 收下的平面字段名。
        """
        parts: list[str] = []
        for key, value in (asset.payload or {}).items():
            if len(parts) >= self.MAX_FIELDS_PER_ENTITY:
                break
            if value is None or isinstance(value, (dict, bool)):
                continue
            if isinstance(value, (list, tuple)):
                if not all(isinstance(item, (str, int, float)) for item in value):
                    continue
                text = "、".join(str(item) for item in value)
            else:
                text = str(value)
            text = " ".join(text.split())
            if not text:
                continue
            if len(text) > self.MAX_FIELD_CHARS:
                text = text[: self.MAX_FIELD_CHARS] + "…"
            parts.append(f"{key}: {text}")
        return "；".join(parts)


class NearTermOutlineUpdaterAdapter:
    """把大纲导演接到提交后闭环的第 9 项（规格第 16 章第 9 项、13 章）。

    ## 这里只是装配，编排早就写好了

    滚动更新的全部逻辑在 `OutlineDirectorService.propose_rolling_near_term_update`：
    范围由服务层算（最高已提交章号的下一章起，往后五章）、必须以 update 返回、
    已提交章节被列为受保护不得改写。这一层不重算任何一条，只负责在提交后闭环
    这条路径上把那个方法**叫起来**。

    在此之前 `near_term_outline_updater` 一直是 `None`，于是十项闭环的第 9 项与
    第 2 项同病：编排、Agent、prompt、契约全都在，只差一次装配，而用户看到的是
    「未配置更新器」。

    ## 为什么每次调用都重建服务

    Agent 的模型在 `agent_factory.outline_director(job_id)` 那一刻才解析（W24）。
    放到启动时构造，`planning_reasoning` 未绑定就会在 sidecar 启动阶段炸开，
    把「一个槽位没配」升级成「后端起不来」。留在调用时，未绑定只让这一项任务
    failed 并给出可读原因，其余九项照跑。

    ## 返回值只作审计

    返回的是提案摘要，不是「大纲已更新」。近纲改动一律经既有提案通路等用户
    确认（最高原则 11、12），本适配器一个字节都不写大纲 Canon。
    """

    def __init__(self, factory: Any, db: Any) -> None:
        """
        Args:
            factory: `agent_factory.outline_director`，签名 `(job_id) -> Agent`。
            db: `Database`。适配器层允许取数（架构守卫只约束 `agents/` 与
                `workflows/crews/`），下游那几个 repo 都要它。
        """
        self._factory = factory
        self._db = db

    def __call__(self, chapter: dict[str, Any]) -> dict[str, Any]:
        """`PostcommitService` 的 `NearTermOutlineUpdater` 契约：章节 → 审计字典。"""
        project_id = str(chapter.get("project_id") or "").strip()
        if not project_id:
            raise WorkflowDomainError(
                "这一章没有关联项目，无法滚动更新近纲。请检查章节数据是否完整。"
            )

        from services.outline_director_service import OutlineDirectorError

        service = self._build_service()
        try:
            proposal = service.propose_rolling_near_term_update(project_id)
        except OutlineDirectorError as error:
            #: 转成领域异常，让 PostcommitService 把原因写进审计。
            #: 直接放过去也能被捕获，但那样审计里留下的是异常类名而不是
            #: 服务层精心写好的中文说明。
            raise WorkflowDomainError(f"滚动近纲更新未完成：{error}") from error

        return {
            #: 提案的 request_id 是用户后续确认时的凭据，必须落进审计——
            #: 否则用户只知道「生成了一条提案」，找不到是哪一条。
            "request_id": proposal.patch.request_id,
            "patch_id": proposal.patch.patch_id,
            "item_count": len(proposal.patch.items),
            "summary": proposal.summary,
            "requires_user_confirm": True,
        }

    def _build_service(self) -> Any:
        """组装 `OutlineDirectorService`。

        在方法内 import 而不是模块级：依赖方向上 services → workflows 这条边
        已经存在（`services/jobs_service.py` 模块级导入 `workflows.checkpointer`），
        所以在 workflows 里模块级反向导入 services 是在给一个已有单向边加环的
        可能。这条具体路径实测不成环，但它随时会因为下游多一个 import 而成环，
        而那时报错出现在完全无关的模块加载处。
        """
        from database.repositories import (
            BibleRepository,
            ChapterRepository,
            ProjectRepository,
        )
        from database.state_manager import StateManager
        from services.narrative_line_service import NarrativeLineService
        from services.outline_director_service import OutlineDirectorService
        from services.outline_service import OutlineService

        bible = BibleRepository(self._db)
        chapters = ChapterRepository(self._db)
        state = StateManager(self._db)
        return OutlineDirectorService(
            agent=self._factory(None),
            outline_service=OutlineService(bible, state, chapters),
            narrative_line_service=NarrativeLineService(bible, chapters, state),
            project_repo=ProjectRepository(self._db),
            bible_repo=bible,
            chapter_repo=chapters,
            context_builder=ContextBuilder(self._db),
            # 提交后闭环第 9 项也真调一次模型。这个服务不经本模块的适配器，
            # 所以审计入口要在这里补上，否则它的花费不进 `agent_runs`。
            audit_store=AgentRunAuditStore(self._db),
        )


class DraftWriterAdapter:
    """把人审批准的整章草稿写进 `chapters.draft_content`。

    经 State Manager 而不是直接 UPDATE：写章节行只有一个入口（最高原则 11）。
    `save_chapter_draft()` 明确只动草稿列，不写 `content`、不产生
    `chapter_versions`、不碰 FTS 索引，所以这一步不越过原则 13。

    状态推到 `awaiting_confirm` 而不是留在 `planned`：仪表盘的「等你确认提交」
    那一档筛的就是这个状态（`dashboard_service._CHAPTER_NEEDS_USER`）。留在
    `planned` 的话，一章明明写完了、正等着用户确认，首页却完全不提它。

    状态写失败不连带丢正文：稿子已经落库是主要目的，状态只是提醒用途。
    """

    def __init__(self, state_manager: Any) -> None:
        self._state = state_manager

    def save_approved_draft(self, *, chapter_id: str, draft_content: str) -> None:
        self._state.save_chapter_draft(chapter_id, draft_content)
        try:
            self._state.update_chapter_meta(chapter_id, status="awaiting_confirm")
        except Exception:
            logger.warning(
                "章节 %s 草稿已保存，但状态未能推到 awaiting_confirm，"
                "首页「等你确认提交」可能不显示这一章。",
                chapter_id,
                exc_info=True,
            )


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


def _hook_label(value: str) -> str:
    """hook_type 的中文名，取 schemas.writing 那一份（中文名不在各处各抄一份）。"""
    from schemas.writing import HOOK_TYPE_LABELS, HookType

    try:
        return HOOK_TYPE_LABELS[HookType(value)]
    except ValueError:
        return value


def _render_hook_history(context: dict[str, Any]) -> str:
    """把前几章的章末钩子类型告诉规划，让它主动避开连续重复。

    蓝图网关 B1.e 按同一份历史拒绝「连续 N 章同类」。规划看不到历史就只能碰运气，
    被拒一次整章就失败——真实模型长跑第 3 章就这样停了。没有历史时不写：第 1 章、
    或前一章是手写审校提交的（没有蓝图），不编一条出来。
    """
    hooks = [str(item) for item in (context.get("recent_hook_types") or []) if str(item).strip()]
    if not hooks:
        return ""
    threshold = int(context.get("max_same_hook_type_streak") or 3)
    labels = "、".join(f"{_hook_label(h)}（{h}）" for h in hooks)
    line = f"\n\n前几章的章末钩子类型（从近到远）：{labels}。"
    streak = 1
    for item in hooks[1:]:
        if item != hooks[0]:
            break
        streak += 1
    if streak >= threshold - 1:
        line += (
            f"已经连续 {streak} 章是「{_hook_label(hooks[0])}」，"
            f"本章再用同一类会达到作者设定的上限（{threshold} 章），必须换一种 hook_type。"
        )
    return line


#: 蓝图格式不合规时整组重跑的总次数（含第一次）。与审校 Crew、BaseAgent 同为 3。
#: 每个成员 LLM 的调用上限默认也是 3（`agents.max_retries`），恰好容得下三轮。
MAX_CREW_FORMAT_ATTEMPTS = 3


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

    成员 LLM 每次调用记录真实用量与模板版本；成员输出通过契约后独立记账。
    不使用 Crew 聚合用量分摊，也不把后续成员失败归到已完成的成员。

    ## 为什么这里要解析 ContextPacket

    节点传下来的 `context` 里只有 `context_packet_id`，而这里对整个 context 做
    `json.dumps` 塞进任务描述——于是六个成员收到的是那串 id，一个它们没有任何
    办法解开的字符串（Agent 不得访问数据库，最高原则 12 的同源约束）。

    这对本 Crew 尤其要紧：成员里「世界观」的职责写着「守护世界规则的一致性」、
    「人物」写着「熟记每个角色的性格与已知信息，反对任何越过其认知的行为」。
    要它们守约束，却不给约束。产出的蓝图是正文写手的执行依据，所以一份违规的
    蓝图会直接变成违规的正文——写手自己拿到了红线，但它被要求执行的是这份计划。

    解析放在这一层而不是 crews 层：取包要碰数据库，那在 crews 层被架构守卫
    禁止。`AgentReviewerAdapter` 已经是这个形状，照它对齐。

    Args:
        llm_factory: 形如 `build_crew_llm` 的可调用对象，
            签名 `(agent_id: str, job_id: str | None) -> NovelOSCrewLLM`。
            测试注入返回 Fake Provider 包装的假实现。
        bridge: ContextPacket 取包端口。生产必须传；留 None 时降级为不注入
            设定，并在任务描述里明说缺依据（不静默降级——静默会让成员继续
            以为手里有 Canon，产出看似有据的假判断）。
    """

    def __init__(
        self, llm_factory: Any, bridge: ContextPacketBridgePort | None = None
    ) -> None:
        self._llm_factory = llm_factory
        self._bridge = bridge

    #: 取不到包时给成员看的说明。措辞要让模型知道「别猜」。
    _NO_PACKET_NOTE = (
        "（本次未能注入 ContextPacket。没有设定依据时，"
        "不要臆测角色设定、世界规则或红线，只依据上面的意图与指令作业。）"
    )

    def _render_packet(self, context: dict[str, Any]) -> str:
        """取包并渲染成文本块；失败时返回明确的缺依据说明。

        取包失败不抛：策划失败会让整章生成失败，而缺一轮设定注入只是质量下降。
        但必须留日志、且让模型看见缺口。
        """
        packet_id = context.get("context_packet_id")
        if self._bridge is None or not packet_id:
            logger.warning(
                "策划 Crew 未注入 ContextPacket（bridge=%s packet_id=%s）。",
                "无" if self._bridge is None else "有",
                packet_id or "无",
            )
            return self._NO_PACKET_NOTE
        try:
            packet = self._bridge.get(
                packet_id=packet_id, project_id=context.get("project_id")
            )
            return packet.render()
        except Exception:
            logger.warning(
                "策划 Crew 取 ContextPacket 失败（packet=%s）。",
                str(packet_id)[:12],
                exc_info=True,
            )
            return self._NO_PACKET_NOTE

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
        # 创作参数单独渲染成中文要求附在后面（规格 29.2）：原始 JSON 里它们只是
        # `"hook_required": true` 这类枚举，模型得猜含义。场景数与章末钩子正是
        # 蓝图要决定的东西，规划不知道就排不对，写手再照着错的蓝图写。
        intent = context.get("intent_request") or {}
        params = {**intent, **(intent.get("payload") or {})} if isinstance(intent, dict) else {}
        rendered += "\n\n本作品的创作要求（作者设定，必须遵守）：\n" + render_creative_requirements(params)
        rendered += _render_hook_history(context)
        # 包单独作文本块，不进 JSON：`render()` 已按规格 11.2 的固定顺序加好
        # 中文小标题，`json.dumps` 会把换行压成 `\n` 转义、把那层结构抹掉。
        packet_text = self._render_packet(context)
        task_descriptions = {
            member.agent_id: (
                f"你是{member.role}。请基于以下上下文完成你的部分：\n{rendered}"
                f"\n\n以下是本章的设定依据（ContextPacket）：\n{packet_text}"
            )
            for member in PLANNING_CREW_MEMBERS
        }

        base_expected_output = (
            "只输出一个符合以下 Schema 的 ChapterBlueprint JSON 对象，包含完整 reader_pull；"
            "不要输出 Markdown 围栏或额外说明：\n"
            + json.dumps(ChapterBlueprint.model_json_schema(), ensure_ascii=False)
        )

        accepted = False
        error = None
        try:
            # 蓝图格式不合规时带着错误信息整组重跑（规格 17.5），与审校 Crew 同口径，
            # 见 `editorial_adapter.MAX_FORMAT_ATTEMPTS` 的说明。只重试格式错误。
            last_format_error: PlanningCrewBlueprintError | None = None
            for attempt in range(1, MAX_CREW_FORMAT_ATTEMPTS + 1):
                expected_output = base_expected_output if last_format_error is None else (
                    f"{base_expected_output}\n\n【上一次输出未通过校验】{last_format_error}\n"
                    "请只输出一个合法的 JSON 对象，字段名与类型严格按上面的 Schema。"
                )
                descriptions = dict(task_descriptions)
                for member in PLANNING_CREW_MEMBERS:
                    usage = 'default' if member.agent_id in {'plot_planner', 'narrative_line_keeper'} else 'planning'
                    prompt = prepare_prompt(llms[member.agent_id], {
                        'chapter_goal': rendered, 'context_packet': packet_text, 'output_schema': expected_output,
                    }, usage, node_name)
                    if isinstance(prompt, str) and prompt:
                        descriptions[member.agent_id] = prompt

                crew = build_planning_crew(
                    llms=llms,
                    task_descriptions=descriptions,
                    expected_output=expected_output,
                )
                try:
                    parsed = self._validate_blueprint(crew.kickoff())
                except PlanningCrewBlueprintError as exc:
                    last_format_error = exc
                    logger.warning("策划 Crew 第 %d 次蓝图格式不合规：%s", attempt, exc)
                    continue
                final_llm = llms[PLANNING_CREW_MEMBERS[-1].agent_id]
                accept = getattr(final_llm, 'accept_task_output', None)
                if callable(accept):
                    accept(ChapterBlueprint.model_validate(parsed))
                accepted = True
                return parsed
            assert last_format_error is not None
            raise last_format_error
        except Exception as caught:
            error = str(caught)
            raise
        finally:
            flush_audits(llms, accepted=accepted, error=error)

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
            parsed = json.loads(strip_json_fence(raw) if isinstance(raw, str) else raw)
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

        try:
            return ChapterBlueprint.model_validate(parsed).model_dump(mode="json")
        except ValidationError as exc:
            pruned = _drop_extra_fields(parsed, exc)
            if pruned is None:
                raise PlanningCrewBlueprintError(f"Crew 蓝图不符合契约：{exc}") from exc
            try:
                return ChapterBlueprint.model_validate(pruned).model_dump(mode="json")
            except ValidationError as again:
                raise PlanningCrewBlueprintError(f"Crew 蓝图不符合契约：{again}") from again
