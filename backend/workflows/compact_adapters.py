"""精简创作流程的取包、审计与输出适配，Agent 本身不访问数据库。"""

from __future__ import annotations

import copy
import json
from typing import Any

from agents.envelope import AgentRunStatus
from database.agent_run_audit import AgentRunAuditStore
from schemas.facts import FactEvidenceCitation, locate_quote
from schemas.writing import ChapterBlueprint
from utils.creative_requirements import render_creative_requirements
from workflows.adapters import _render_hook_history
from workflows.ports import ContextPacketBridgePort, ContextPacketUnavailableError, WorkflowDomainError


class _CompactAdapter:
    def __init__(self, factory: Any, audit_store: AgentRunAuditStore, bridge: ContextPacketBridgePort) -> None:
        self._factory = factory
        self._audit = audit_store
        self._bridge = bridge

    def _packet_text(self, context: dict[str, Any]) -> str:
        packet_id, project_id = context.get("context_packet_id"), context.get("project_id")
        if not isinstance(packet_id, str) or not packet_id or not isinstance(project_id, str) or not project_id:
            raise ContextPacketUnavailableError("缺少章节上下文或项目标识，无法执行章节规划与审稿。")
        return self._bridge.get(packet_id=packet_id, project_id=project_id).render()

    def _accept(self, envelope: Any, label: str) -> Any:
        self._audit.record(envelope)
        if envelope.status is not AgentRunStatus.OK or envelope.output is None:
            raise WorkflowDomainError(f"{label}未能产出合规结果：{envelope.error_detail or '未提供失败详情。'}")
        return envelope.output


class CompactPlanningAdapter(_CompactAdapter):
    def plan_chapter(self, *, context: dict[str, Any], job_id: str, node_name: str) -> dict[str, Any]:
        packet_text = self._packet_text(context)
        intent = context.get("intent_request") or {}
        params = {**intent, **(intent.get("payload") or {})} if isinstance(intent, dict) else {}
        chapter_goal = json.dumps(context, ensure_ascii=False, sort_keys=True)
        chapter_goal += "\n\n本作品的创作要求（作者设定，必须遵守）：\n" + render_creative_requirements(params)
        chapter_goal += _render_hook_history(context)
        confirmed = context.get("confirmed_blueprint")
        if confirmed is not None:
            # 作者确认的是整份蓝图，补配套计划不能重新分配场景或改动目标。
            confirmed = ChapterBlueprint.model_validate(confirmed).model_dump(mode="json")
            chapter_goal += "\n\nconfirmed_blueprint 已经由作者确认；仅补配套计划，chapter_blueprint 必须逐字段原样返回。"
        envelope = self._factory(job_id).run_plan(
            context_packet=packet_text,
            chapter_goal=chapter_goal,
            job_id=job_id,
            node_name=node_name,
        )
        result = self._accept(envelope, "剧情规划").model_dump(mode="json")
        if confirmed is not None:
            if result["chapter_blueprint"] != confirmed:
                raise WorkflowDomainError("剧情规划改动了作者已确认的蓝图，已停止执行。请重新补全配套计划。")
            result["chapter_blueprint"] = copy.deepcopy(context["confirmed_blueprint"])
        return result


class ComprehensiveReviewAdapter(_CompactAdapter):
    @staticmethod
    def _ground_finding(item: dict[str, Any], *, prose: str, context: str, agent_id: str) -> dict[str, Any]:
        result = {**item, "source_agent": agent_id}
        pairs = result.pop("evidence_pair", [])
        if not pairs:
            # 旧报告无此字段，仍保留原 Findings 契约，不能把兼容数据称为已核验。
            return result
        located = []
        try:
            if len(pairs) != 2:
                raise ValueError("明确矛盾须提供两侧证据。")
            for raw in pairs:
                citation = FactEvidenceCitation.model_validate(raw)
                text = prose if citation.source == "prose" else context
                span = locate_quote(text, citation.source_quote, citation.source_span)
                located.append((citation, span))
            if (located[0][0].source, located[0][1].start, located[0][1].end) == (located[1][0].source, located[1][1].start, located[1][1].end):
                raise ValueError("两侧引用落在同一处，不能充当互相冲突的两个证据。")
        except ValueError as exc:
            result["evidence"] = f"{result.get('evidence') or ''}\n证据引用核对失败：{exc} 需要人工核对，不能视为已证实矛盾。".strip()
            if result["severity"] == "blocker":
                result["severity"] = "major"
            return result
        parts = [result.get("evidence") or ""]
        for number, (citation, span) in enumerate(located, 1):
            parts.append(f"证据{number}：{citation.source}[{span.start},{span.end}) {citation.source_quote!r}")
            if citation.source == "prose":
                result["span_start"], result["span_end"] = span.start, span.end
        parts.append("两处引文已精确定位；这只证明文字出处，矛盾的语义判断仍来自审稿模型，需作者核对。")
        result["evidence"] = "\n".join(part for part in parts if part)
        return result

    def review_structured(self, *, context: dict[str, Any], job_id: str, node_name: str) -> dict[str, Any]:
        packet_text = self._packet_text(context)
        chapter_id = context.get("chapter_id")
        if not isinstance(chapter_id, str) or not chapter_id:
            raise WorkflowDomainError("综合审稿缺少章节标识，无法归属候选事实。")
        envelope = self._factory(job_id).run_review(
            prose_draft=context["prose_draft"],
            context_packet=packet_text,
            chapter_blueprint=context.get("chapter_blueprint") or {},
            chapter_id=chapter_id,
            scope_note=context.get("scope_note"),
            pacing_plan=context.get("pacing_plan") or {},
            foreshadow_plan=context.get("foreshadow_plan") or {},
            character_constraints=context.get("character_constraints") or [],
            worldbuilding_constraints=context.get("worldbuilding_constraints") or [],
            job_id=job_id,
            node_name=node_name,
        )
        report = self._accept(envelope, "综合审稿").model_dump(mode="json")
        # 意见归属来自真实执行者，不能让模型自报一个未运行的专项角色。
        report["findings"] = [self._ground_finding(item, prose=context["prose_draft"], context=packet_text,
                                                  agent_id=envelope.agent_id) for item in report["findings"]]
        return report
