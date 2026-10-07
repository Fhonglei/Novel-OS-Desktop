"""工作流用量边界：从运行审计读取，不信任可能落后的检查点计数。"""

from workflows.nodes import intent_params
from workflows.ports import WorkflowDomainError


_MODEL_NODES = {
    "update_outline", "plan_chapter", "plan_pacing", "plan_foreshadow", "collect_constraints",
    "write_prose", "review_editorial", "check_continuity", "check_redline", "revise_draft",
    "rewrite_selection", "continue_prose", "summarize_selection", "review_selection", "review_specialists",
    "check_selection_continuity", "check_selection_redline",
}


def track_usage(name, node, reader):
    if reader is None:
        return node

    def tracked(state):
        usage = reader(state.job_id)
        current = state.model_copy(update={"usage": usage})
        params = intent_params(current)
        budget = params.get("chapter_token_budget")
        needs_call = name in _MODEL_NODES and name not in state.completed_nodes
        if name == "review_specialists" and not params.get("specialist_checks"):
            needs_call = False
        if name == "plan_chapter" and state.chapter_blueprint and state.pacing_plan and state.foreshadow_plan:
            needs_call = False
        if needs_call and budget is not None and usage["tokens_in"] + usage["tokens_out"] >= int(budget):
            raise WorkflowDomainError(
                "本章 token 预算已用尽，已停止后续模型调用。已完成的正文保留在检查点；"
                "请核对用量并调整预算后再继续。"
            )
        result = node(current)
        return {**result, "usage": {"__absolute__": 1, **reader(state.job_id)}}

    return tracked
