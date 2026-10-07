"""开写预检与上下文预算必须只解析本轮实际使用的模型。"""

import pytest

from schemas.workflow_policy import required_agents_for_operation


@pytest.mark.parametrize(("operation", "expected"), [
    ("blueprint_generate", ("plot_planner",)),
    ("chapter_summarize", ("summarizer",)),
    ("chapter_review", ("reviewer_editor",)),
    ("chapter_revise", ("reviser", "reviewer_editor")),
    ("chapter_continue", ("prose_writer", "reviewer_editor")),
    ("selection_rewrite", ("reviser", "reviewer_editor")),
])
def test_operations_do_not_require_unused_roles(operation, expected):
    assert required_agents_for_operation(operation, {}) == expected


def test_confirmed_blueprint_and_disabled_revisions_need_only_writer_and_reviewer():
    payload = {key: {"value": "已确认"} for key in (
        "confirmed_blueprint", "confirmed_pacing_plan", "confirmed_foreshadow_plan",
    )}
    payload["revision_max_rounds"] = 0
    assert required_agents_for_operation("chapter_generate", payload) == ("prose_writer", "reviewer_editor")


def test_unvalidated_blueprint_reference_does_not_skip_planning_readiness():
    assert "plot_planner" in required_agents_for_operation("chapter_generate", {
        "blueprint_job_id": "job-1", "confirmed_blueprint": {"goal": "推进"},
    })


def test_specialists_are_required_only_when_selected_and_not_duplicated():
    assert required_agents_for_operation("chapter_review", {
        "specialist_checks": ["continuity", "redline", "continuity"],
    }) == ("reviewer_editor", "continuity_checker", "redline_checker")
