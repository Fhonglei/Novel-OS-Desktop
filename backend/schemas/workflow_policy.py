"""精简创作流程的调用范围，供启动预检与上下文预算共用。"""

from __future__ import annotations

from typing import Any


SPECIALIST_AGENT_IDS = {"continuity": "continuity_checker", "redline": "redline_checker"}
REQUIRED_GENERATION_AGENT_IDS = ("plot_planner", "prose_writer", "reviewer_editor", "reviser")
REVIEW_AGENT_IDS = ("reviewer_editor",)
# 旧任务仍会调用这些角色；默认适配器预算专为恢复旧图保留。
LEGACY_GENERATION_AGENT_IDS = (
    "outline_director", "plot_planner", "character_keeper", "worldbuilding_keeper",
    "pacing_controller", "foreshadow_tracker", "narrative_line_keeper", "prose_writer",
    "reviewer_reader", "reviewer_professional", "reviewer_editor", "continuity_checker",
    "redline_checker", "reviser",
)


def required_agents_for_operation(operation: str, payload: dict[str, Any]) -> tuple[str, ...]:
    """只要求本次实际调用的模型；已验证的计划齐全才算可复用蓝图。"""
    if operation == "blueprint_generate":
        return ("plot_planner",)
    if operation == "chapter_summarize":
        return ("summarizer",)
    if operation == "chapter_continue":
        return ("prose_writer", "reviewer_editor")
    if operation.startswith("selection_"):
        return ("reviser", "reviewer_editor")
    if operation == "chapter_review":
        required = list(REVIEW_AGENT_IDS)
    elif operation == "chapter_revise":
        required = ["reviser", "reviewer_editor"]
    else:
        required = ["prose_writer", "reviewer_editor"]
        reusable = all(isinstance(payload.get(key), dict) and payload[key] for key in (
            "confirmed_blueprint", "confirmed_pacing_plan", "confirmed_foreshadow_plan",
        ))
        if not reusable:
            required.insert(0, "plot_planner")
        if payload.get("revision_max_rounds", 3) > 0:
            required.append("reviser")
    required.extend(
        SPECIALIST_AGENT_IDS[check]
        for check in payload.get("specialist_checks", [])
        if check in SPECIALIST_AGENT_IDS
    )
    return tuple(dict.fromkeys(required))
