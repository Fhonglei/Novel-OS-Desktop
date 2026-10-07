"""新任务的精简编排；历史任务仍按原检查点拓扑恢复。"""

from langgraph.graph import END, StateGraph

from schemas.workflow import ChapterWorkflowState
from workflows.compact_nodes import (
    make_compact_context, make_compact_plan, make_comprehensive_review,
    make_specialist_review, make_validate_facts,
)
from workflows.graph import _blueprint_route, _entry_route, _review_decision_route, _revision_route, _selection_route
from workflows.nodes import (
    apply_revision, confirm_intent, confirm_selection_intent, human_review_gate,
    make_aggregate_findings, make_continue_prose, make_detect_ai_style,
    make_persist_selection_patch, make_prepare_canon_proposals, make_revise_draft,
    make_rewrite_selection, make_summarize_selection, make_write_prose,
    quality_gate_blueprint, quality_gate_revision, reset_review_cycle,
)
from workflows.ports import WorkflowDomainError


def _after_context(state):
    return "revise" if state.intent_request.get("operation") == "chapter_revise" else "plan"


def build_compact_workflow_graph(deps, checkpointer=None):
    if deps.compact_planner is None or deps.comprehensive_reviewer is None:
        raise WorkflowDomainError("精简创作的规划或综合审稿尚未接入，无法启动。")
    graph = StateGraph(ChapterWorkflowState)
    review_nodes = {"review_editorial", "validate_facts", "detect_ai_style", "review_specialists"}
    nodes = {
        "confirm_intent": confirm_intent,
        "build_context": make_compact_context(deps.context_builder, deps.cancellation),
        "plan_chapter": make_compact_plan(deps.compact_planner, deps.context_packet_bridge, deps.cancellation),
        "quality_gate_blueprint": quality_gate_blueprint,
        "write_prose": make_write_prose(deps.prose_writer, deps.cancellation, deps.usage_reader),
        "review_editorial": make_comprehensive_review(deps.comprehensive_reviewer, deps.cancellation),
        "validate_facts": make_validate_facts(deps.fact_validation, deps.cancellation),
        "detect_ai_style": make_detect_ai_style(deps.ai_style_detector, deps.cancellation),
        "review_specialists": make_specialist_review(deps.continuity_checker, deps.redline_checker, deps.cancellation),
        "aggregate_findings": make_aggregate_findings(deps.finding_writer, required_nodes=review_nodes),
        "quality_gate_revision": quality_gate_revision,
        "revise_draft": make_revise_draft(deps.draft_revisor, deps.cancellation),
        "apply_revision": apply_revision,
        "reset_review_cycle": reset_review_cycle,
        "human_review_gate": human_review_gate,
        "prepare_canon_proposals": make_prepare_canon_proposals(deps.draft_writer),
        "confirm_selection_intent": confirm_selection_intent,
        "build_selection_context": make_compact_context(deps.context_builder, deps.cancellation),
        "rewrite_selection": make_rewrite_selection(deps.selection_revisor, deps.context_packet_bridge, deps.cancellation),
        "continue_prose": make_continue_prose(deps.prose_continuer, deps.context_packet_bridge, deps.cancellation),
        "summarize_selection": make_summarize_selection(deps.summarizer, deps.cancellation),
        "review_selection": make_comprehensive_review(deps.comprehensive_reviewer, deps.cancellation, selection=True),
        "persist_selection_patch": make_persist_selection_patch(deps.selection_patch_writer, deps.cancellation),
    }
    for name, node in nodes.items():
        from workflows.usage import track_usage
        graph.add_node(name, track_usage(name, node, deps.usage_reader))
    graph.set_entry_point("confirm_intent")
    graph.add_conditional_edges("confirm_intent", _entry_route, {"chapter": "build_context", "selection": "confirm_selection_intent"})
    graph.add_conditional_edges("build_context", _after_context, {"revise": "revise_draft", "plan": "plan_chapter"})
    graph.add_edge("plan_chapter", "quality_gate_blueprint")
    graph.add_conditional_edges("quality_gate_blueprint", _blueprint_route, {"write": "write_prose", "end": END})
    graph.add_edge("write_prose", "review_editorial")
    graph.add_edge("review_editorial", "validate_facts")
    graph.add_edge("review_editorial", "detect_ai_style")
    graph.add_edge("review_editorial", "review_specialists")
    # 显式等待全部分支，避免快分支先汇总并把未完成复核记成通过。
    graph.add_edge(["validate_facts", "detect_ai_style", "review_specialists"], "aggregate_findings")
    graph.add_edge("aggregate_findings", "quality_gate_revision")
    graph.add_conditional_edges("quality_gate_revision", _revision_route, {
        "revise": "revise_draft", "human_review": "human_review_gate", "end": END,
    })
    graph.add_edge("revise_draft", "apply_revision")
    graph.add_edge("apply_revision", "reset_review_cycle")
    graph.add_edge("reset_review_cycle", "review_editorial")
    graph.add_conditional_edges("human_review_gate", _review_decision_route, {
        "prepare_canon": "prepare_canon_proposals", "revise": "revise_draft", "end": END,
    })
    graph.add_edge("prepare_canon_proposals", END)
    graph.add_edge("confirm_selection_intent", "build_selection_context")
    graph.add_conditional_edges("build_selection_context", _selection_route, {
        "rewrite": "rewrite_selection", "continue": "continue_prose", "summarize": "summarize_selection",
    })
    graph.add_edge("rewrite_selection", "review_selection")
    graph.add_edge("continue_prose", "review_selection")
    graph.add_edge("review_selection", "persist_selection_patch")
    graph.add_edge("persist_selection_patch", END)
    graph.add_edge("summarize_selection", END)
    return graph.compile(checkpointer=checkpointer)
