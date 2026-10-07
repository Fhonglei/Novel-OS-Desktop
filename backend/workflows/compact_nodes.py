"""五类创作职责的节点：模型负责综合判断，代码负责事实校验和流程控制。"""

from __future__ import annotations

from typing import Any

from schemas.context import ContextSourceType
from schemas.workflow import ChapterWorkflowState
from schemas.workflow_policy import SPECIALIST_AGENT_IDS, required_agents_for_operation
from workflows.nodes import (
    _mark_done, _usable_truth_events, already_done, intent_params,
    meta_reference_findings, word_count_findings,
)
from workflows.ports import ContextPacketUnavailableError, WorkflowDomainError


def _context(state: ChapterWorkflowState) -> dict[str, Any]:
    return {
        "project_id": state.project_id, "chapter_id": state.chapter_id,
        "context_packet_id": state.context_packet_id,
        "intent_request": state.intent_request,
        "chapter_blueprint": state.chapter_blueprint,
        "pacing_plan": state.pacing_plan, "foreshadow_plan": state.foreshadow_plan,
        "character_constraints": state.character_constraints,
        "worldbuilding_constraints": state.worldbuilding_constraints,
        "prose_draft": state.prose_draft,
        "recent_hook_types": state.recent_hook_types,
        "max_same_hook_type_streak": state.max_same_hook_type_streak,
        "craft_reference": state.craft_reference,
        "author_preferences": state.author_preferences,
    }


def make_compact_context(builder, cancellation):
    def build_context(state: ChapterWorkflowState) -> dict[str, Any]:
        name = "build_context"
        if already_done(state, name):
            return {}
        cancellation.check(state.job_id)
        kwargs = dict(project_id=state.project_id, chapter_id=state.chapter_id, job_id=state.job_id)
        if hasattr(builder, "build_for_agents"):
            result = builder.build_for_agents(
                **kwargs, budget_agent_ids=required_agents_for_operation(
                    state.intent_request.get("operation", "chapter_generate"), intent_params(state),
                ),
            )
        else:
            # 纯图测试可以提供不解析模型的上下文替身。
            result = builder.build(**kwargs)
        return {
            "current_node": name, "context_packet_id": result["packet_id"],
            "context_total_tokens": result.get("total_tokens", 0),
            "context_truncated_sources": result.get("truncated_sources", []),
            "completed_nodes": _mark_done(state, name),
        }
    return build_context


def make_compact_plan(planner, bridge, cancellation):
    def plan_chapter(state: ChapterWorkflowState) -> dict[str, Any]:
        name = "plan_chapter"
        if already_done(state, name):
            return {}
        cancellation.check(state.job_id)
        if state.chapter_blueprint and state.pacing_plan and state.foreshadow_plan:
            # 使用作者确认的简明约束；当前正式设定已在上下文中，不能重复搬运整段原文。
            if bridge is None or not state.context_packet_id:
                raise ContextPacketUnavailableError("复用蓝图需要当前章节的设定上下文。")
            packet = bridge.get(packet_id=state.context_packet_id, project_id=state.project_id)
            characters, world = [], []
            for section in packet.sections:
                if section.status != "canon":
                    continue
                target = characters if section.source_type == ContextSourceType.CHARACTER_CANON else world
                if section.source_type not in {
                    ContextSourceType.CHARACTER_CANON, ContextSourceType.WORLD_RULE, ContextSourceType.REDLINE,
                }:
                    continue
                # 完整设定已随 packet 注入；约束只保留引用，不让另一个模型重新解释。
                target.append({
                    "kind": section.source_type.value,
                    "rule": f"遵守当前上下文中的{section.source_type.value}设定（{section.source_id or '本章相关设定'}）。",
                    "severity": "major",
                })
            params = intent_params(state)
            return {
                "current_node": name, "completed_nodes": _mark_done(state, name),
                "character_constraints": params.get("confirmed_character_constraints", characters),
                "worldbuilding_constraints": params.get("confirmed_worldbuilding_constraints", world),
            }
        context = _context(state)
        if state.chapter_blueprint:
            context["confirmed_blueprint"] = state.chapter_blueprint
        bundle = planner.plan_chapter(context=context, job_id=state.job_id, node_name=name)
        return {**bundle, "current_node": name, "completed_nodes": _mark_done(state, name)}
    return plan_chapter


def make_comprehensive_review(reviewer, cancellation, *, selection: bool = False):
    def review(state: ChapterWorkflowState) -> dict[str, Any]:
        name = "review_selection" if selection else "review_editorial"
        if already_done(state, name):
            return {}
        cancellation.check(state.job_id)
        if not state.prose_draft or not state.prose_draft.strip():
            raise WorkflowDomainError("缺少待审稿正文，不能把空结果记为审稿完成。")
        context = _context(state)
        if selection:
            context.update({
                "scope_note": "这里只是改写或续写的局部片段。仅检查局部表达、与设定的连续性及创作红线；不要评价整章节奏、情节推进或章末钩子，truth_events 必须为空数组。",
                "selection_operation": state.selection_operation,
                "selection_start": state.selection_start, "selection_end": state.selection_end,
            })
        instruction = intent_params(state).get("instruction")
        if instruction:
            context["scope_note"] = (context.get("scope_note") or "") + "\n作者本次审阅要求：" + str(instruction)
        report = reviewer.review_structured(context=context, job_id=state.job_id, node_name=name)
        findings = report["findings"]
        if not selection:
            findings = findings + word_count_findings(state) + meta_reference_findings(state)
        return {
            "current_node": name, "findings": findings,
            "review_truth_events": report["truth_events"],
            # 独立能力标记防止把旧版编辑视角历史冒充综合审稿。
            "reviewed_sources": ["reviewer_editor", "comprehensive_review"],
            "completed_nodes": _mark_done(state, name),
        }
    return review


def make_validate_facts(validator, cancellation):
    def validate_facts(state: ChapterWorkflowState) -> dict[str, Any]:
        name = "validate_facts"
        if already_done(state, name):
            return {}
        cancellation.check(state.job_id)
        if validator is None:
            raise WorkflowDomainError("确定性事实校验没有接入，不能将本轮标记为已审校。")
        prose = state.prose_draft or ""
        event_skips: list[dict[str, Any]] = []
        events = _usable_truth_events(
            state.review_truth_events, chapter_id=state.chapter_id or "", prose=prose, job_id=state.job_id,
            skips=event_skips,
        )
        stored, findings = validator.persist_and_check(
            project_id=state.project_id, chapter_id=state.chapter_id or "",
            chapter_number=int((state.chapter_blueprint or {}).get("chapter_number") or intent_params(state).get("chapter_number") or 1),
            prose_draft=prose, events=events, foreshadow_plan=state.foreshadow_plan,
        )
        from workflows.craft_reference_checks import check_foreshadow_span, check_pacing_payoff
        findings = list(findings)
        findings.extend(check_pacing_payoff(
            prose=prose, interval_words=state.payoff_interval_words,
            source=state.payoff_threshold_source, reason=state.payoff_threshold_reason,
        ))
        findings.extend(check_foreshadow_span(
            foreshadow_plan=state.foreshadow_plan, typical_span=state.foreshadow_typical_span,
            source=state.foreshadow_threshold_source, reason=state.foreshadow_threshold_reason,
        ))
        return {
            "current_node": name, "findings": findings, "truth_events": stored,
            "fact_conflicts": validator.get_last_conflicts(),
            "fact_validation_skips": event_skips + validator.get_last_skips(),
            "reviewed_sources": ["fact_validation"],
            "completed_nodes": _mark_done(state, name),
        }
    return validate_facts


def make_specialist_review(continuity, redline, cancellation):
    def review_specialists(state: ChapterWorkflowState) -> dict[str, Any]:
        name = "review_specialists"
        if already_done(state, name):
            return {}
        checks = intent_params(state).get("specialist_checks", [])
        if any(check not in SPECIALIST_AGENT_IDS for check in checks):
            raise WorkflowDomainError("专项复核类型不可识别，请重新选择复核项目。")
        findings, sources = [], []
        for check in dict.fromkeys(checks):
            cancellation.check(state.job_id)
            checker = continuity if check == "continuity" else redline
            if checker is None:
                raise WorkflowDomainError("所选专项复核尚未接入，不能跳过并报告完成。")
            findings.extend(checker.check(context=_context(state), job_id=state.job_id, node_name=name))
            sources.append(SPECIALIST_AGENT_IDS[check])
        return {
            "current_node": name, "findings": findings, "reviewed_sources": sources,
            "completed_nodes": _mark_done(state, name),
        }
    return review_specialists
