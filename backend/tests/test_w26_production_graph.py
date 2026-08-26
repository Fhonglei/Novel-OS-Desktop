"""W26 生产章节图接线回归。"""

from __future__ import annotations

from langgraph.types import Command

from schemas.workflow import ChapterWorkflowState
from workflows.checkpointer import NovelOSCheckpointer
from workflows.graph import WorkflowDependencies, build_chapter_workflow_graph


class _Context:
    def build(self, **kwargs):
        return {"packet_id": "packet", "total_tokens": 1, "truncated_sources": []}


class _Outline:
    def update_outline(self, **kwargs):
        return {"updated": False, "summary": None}


class _Planning:
    def plan_chapter(self, **kwargs):
        return {
            "scene_list": [{"scene": 1}],
            "key_beats": ["冲突"],
            "chapter_goal": "推进剧情",
            "reader_pull": {
                "opening_hook": "门外传来急促脚步声。",
                "central_question": "来者是谁？",
                "question_resolution": "partial",
                "ending_hook": "门锁自己转动起来。",
                "hook_type": "suspense",
                "expectation_curve": "疑问逐步升级。",
            },
        }


class _Pacing:
    def plan_pacing(self, **kwargs):
        return {"tension_curve": [0.2, 0.8], "hook_assessment": {"strength": "strong", "same_type_streak": 1}}


class _Foreshadow:
    def plan_foreshadow(self, **kwargs):
        return {"plant": ["钥匙"], "payoff": []}


class _Keeper:
    def collect(self, **kwargs):
        return [{"kind": "rule", "rule": "不得越过已知事实"}]


class _Writer:
    def __init__(self):
        self.calls = 0

    def write(self, **kwargs):
        self.calls += 1
        return ["这是第一份草稿。", "这是第二份草稿。"]


class _Reviewer:
    def review(self, **kwargs):
        return []


class _Checker:
    def check(self, **kwargs):
        return []


class _Detector:
    def detect(self, **kwargs):
        return {"rule_hits": []}


class _Revisor:
    def revise(self, **kwargs):
        return {"edits": []}
def _deps(writer=None):
    from services.job_execution import CancellationRegistry

    return WorkflowDependencies(
        context_builder=_Context(),
        outline_director=_Outline(),
        planning_crew=_Planning(),
        pacing_controller=_Pacing(),
        foreshadow_tracker=_Foreshadow(),
        character_keeper=_Keeper(),
        worldbuilding_keeper=_Keeper(),
        cancellation=CancellationRegistry(),
        prose_writer=writer or _Writer(),
        reviewer_reader=_Reviewer(),
        reviewer_professional=_Reviewer(),
        reviewer_editor=_Reviewer(),
        continuity_checker=_Checker(),
        redline_checker=_Checker(),
        ai_style_detector=_Detector(),
        draft_revisor=_Revisor(),
    )


def _state():
    return ChapterWorkflowState(
        job_id="job-w26", project_id="project-w26", thread_id="thread-w26",
        chapter_id="chapter-w26", intent_request={"candidate_count": 2},
    ).model_dump()


def test_production_graph_reaches_human_review_without_canon_write():
    graph = build_chapter_workflow_graph(_deps())
    result = graph.invoke(_state(), config={"configurable": {"thread_id": "thread-w26"}})

    assert result["__interrupt__"]
    assert result["prose_draft"] == "这是第一份草稿。"
    assert len(result["draft_candidates"]) == 2
    assert result["selected_draft_index"] == 0
    assert "human_review_gate" not in result["completed_nodes"]
    assert result.get("awaiting_explicit_commit") is False


def test_approved_review_finishes_as_explicit_commit_preparation():
    from workflows.checkpointer import NovelOSCheckpointer
    from tests.conftest_db import make_job, make_project, make_test_db
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        db = make_test_db(Path(tmp), "w26.db")
        project_id = make_project(db)
        job_id, thread_id = make_job(db, project_id)
        try:
            graph = build_chapter_workflow_graph(_deps(), checkpointer=NovelOSCheckpointer(db, job_id=job_id))
            config = {"configurable": {"thread_id": thread_id}}
            initial = _state() | {"job_id": job_id, "project_id": project_id, "thread_id": thread_id}
            graph.invoke(initial, config=config)
            result = graph.invoke(Command(resume="approved"), config=config)
        finally:
            db.close()


    assert result["awaiting_explicit_commit"] is True
    assert "prepare_canon_proposals" in result["completed_nodes"]
    assert "modify_canon" not in result["completed_nodes"]
