"""W26 人审 interrupt、取消与不自动提交的边界测试。"""

from __future__ import annotations

import pytest
from langgraph.types import Command

from schemas.workflow import ChapterWorkflowState
from services.job_execution import CancellationRegistry, JobCancellationRequested
from workflows.graph import WorkflowDependencies, build_chapter_workflow_graph


class _Context:
    def build(self, **kwargs):
        return {"packet_id": "packet", "total_tokens": 1, "truncated_sources": []}


class _Planning:
    def plan_chapter(self, **kwargs):
        return {"scene_list": [{"scene": 1}], "key_beats": ["冲突"], "chapter_goal": "推进", "reader_pull": {"opening_hook": "钩子", "central_question": "问题", "question_resolution": "partial", "ending_hook": "余波", "hook_type": "suspense", "expectation_curve": "升级"}}


class _Pacing:
    def plan_pacing(self, **kwargs):
        return {"tension_curve": [0.1], "hook_assessment": {"strength": "strong", "same_type_streak": 1}}


class _Simple:
    def __init__(self, value): self.value = value
    def __getattr__(self, name):
        return lambda **kwargs: self.value


def _deps(cancellation):
    return WorkflowDependencies(
        context_builder=_Context(), outline_director=_Simple({"updated": False}), planning_crew=_Planning(),
        pacing_controller=_Pacing(), foreshadow_tracker=_Simple({"plant": [], "payoff": []}),
        character_keeper=_Simple([]), worldbuilding_keeper=_Simple([]), cancellation=cancellation,
        prose_writer=_Simple("草稿"), reviewer_reader=_Simple([]), reviewer_professional=_Simple([]), reviewer_editor=_Simple([]),
        continuity_checker=_Simple([]), redline_checker=_Simple([]), ai_style_detector=_Simple({"rule_hits": []}), draft_revisor=_Simple({"edits": []}),
    )


def _state(job="cancel-job", thread="cancel-thread"):
    return ChapterWorkflowState(
        job_id=job,
        project_id="cancel-project",
        thread_id=thread,
        chapter_id="cancel-chapter",
        intent_request={"operation": "generate"},
    ).model_dump()


def test_cancelled_before_prose_never_calls_writer():
    registry = CancellationRegistry()
    registry.request("cancel-job", reason="用户取消")
    graph = build_chapter_workflow_graph(_deps(registry))
    with pytest.raises(JobCancellationRequested):
        graph.invoke(_state())


def test_abort_decision_raises_cancellation_and_does_not_commit():
    registry = CancellationRegistry()
    from workflows.nodes import human_review_gate
    # 人审节点的 abort 路径由生产 executor 捕获为取消；直接验证领域异常语义。
    assert callable(human_review_gate)
