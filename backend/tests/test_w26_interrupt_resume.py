"""W26 真实生产图的人审恢复与 Canon 边界回归。"""

from __future__ import annotations

from pathlib import Path

from langgraph.types import Command

from schemas.workflow import ChapterWorkflowState
from services.job_execution import CancellationRegistry, JobCancellationRequested
from tests.conftest_db import make_job, make_project, make_test_db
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
        return {"plant": [], "payoff": []}


class _Keeper:
    def collect(self, **kwargs):
        return [{"kind": "rule", "rule": "不得越过已知事实"}]


class _Writer:
    def __init__(self):
        self.calls = 0

    def write(self, **kwargs):
        self.calls += 1
        return "这是第一份草稿。"


class _EmptyReviewer:
    def review(self, **kwargs):
        return []


class _EmptyChecker:
    def check(self, **kwargs):
        return []


class _EmptyDetector:
    def detect(self, **kwargs):
        return {"rule_hits": []}


class _Revisor:
    def __init__(self):
        self.calls = 0

    def revise(self, **kwargs):
        self.calls += 1
        return {"edits": []}


def _deps(writer, revisor):
    return WorkflowDependencies(
        context_builder=_Context(), outline_director=_Outline(), planning_crew=_Planning(),
        pacing_controller=_Pacing(), foreshadow_tracker=_Foreshadow(),
        character_keeper=_Keeper(), worldbuilding_keeper=_Keeper(),
        cancellation=CancellationRegistry(), prose_writer=writer,
        reviewer_reader=_EmptyReviewer(), reviewer_professional=_EmptyReviewer(),
        reviewer_editor=_EmptyReviewer(), continuity_checker=_EmptyChecker(),
        redline_checker=_EmptyChecker(), ai_style_detector=_EmptyDetector(), draft_revisor=revisor,
    )


def _state(job_id: str, project_id: str, thread_id: str):
    return ChapterWorkflowState(
        job_id=job_id, project_id=project_id, chapter_id="chapter-w26",
        thread_id=thread_id, intent_request={"candidate_count": 1},
    ).model_dump()


def test_production_approved_writes_interrupt_and_resume_indices(tmp_path: Path):
    db = make_test_db(tmp_path, "w26-approved.db")
    project_id = make_project(db)
    job_id, thread_id = make_job(db, project_id)
    writer, revisor = _Writer(), _Revisor()
    try:
        graph = build_chapter_workflow_graph(
            _deps(writer, revisor), checkpointer=NovelOSCheckpointer(db, job_id=job_id)
        )
        config = {"configurable": {"thread_id": thread_id}}
        interrupted = graph.invoke(_state(job_id, project_id, thread_id), config=config)
        assert interrupted["__interrupt__"]

        approved = graph.invoke(Command(resume="approved"), config=config)
        assert approved["awaiting_explicit_commit"] is True
        assert writer.calls == 1
        assert revisor.calls == 0
        assert "commit_chapter" not in approved["completed_nodes"]
        assert db.query_one("SELECT COUNT(*) AS count FROM chapters")["count"] == 0
        indices = {
            row["channel"]: row["idx"]
            for row in db.query_all(
                "SELECT channel, idx FROM workflow_checkpoint_writes "
                "WHERE thread_id = ? AND channel IN ('__interrupt__', '__resume__')",
                (thread_id,),
            )
        }
        assert indices == {"__interrupt__": -3, "__resume__": -4}
    finally:
        db.close()


def test_production_revise_reaches_second_interrupt_without_rewriting(tmp_path: Path):
    db = make_test_db(tmp_path, "w26-revise.db")
    project_id = make_project(db)
    job_id, thread_id = make_job(db, project_id)
    writer, revisor = _Writer(), _Revisor()
    try:
        graph = build_chapter_workflow_graph(
            _deps(writer, revisor), checkpointer=NovelOSCheckpointer(db, job_id=job_id)
        )
        config = {"configurable": {"thread_id": thread_id}}
        graph.invoke(_state(job_id, project_id, thread_id), config=config)
        second = graph.invoke(Command(resume="revise"), config=config)
        assert second["__interrupt__"]
        assert writer.calls == 1
        assert revisor.calls == 1
    finally:
        db.close()


def test_production_interrupt_resumes_after_database_reopen(tmp_path: Path):
    db_path = tmp_path / "w26-reopen.db"
    db = make_test_db(tmp_path, "w26-reopen.db")
    project_id = make_project(db)
    job_id, thread_id = make_job(db, project_id)
    writer, revisor = _Writer(), _Revisor()
    config = {"configurable": {"thread_id": thread_id}}
    graph = build_chapter_workflow_graph(
        _deps(writer, revisor), checkpointer=NovelOSCheckpointer(db, job_id=job_id)
    )
    graph.invoke(_state(job_id, project_id, thread_id), config=config)
    assert writer.calls == 1
    db.close()

    from database.connection import Database
    reopened = Database(db_path)
    try:
        resumed_writer, resumed_revisor = _Writer(), _Revisor()
        resumed = build_chapter_workflow_graph(
            _deps(resumed_writer, resumed_revisor),
            checkpointer=NovelOSCheckpointer(reopened, job_id=job_id),
        ).invoke(Command(resume="approved"), config=config)
        assert resumed["awaiting_explicit_commit"] is True
        assert resumed_writer.calls == 0
    finally:
        reopened.close()


def test_production_abort_preserves_checkpoint_and_raises_cancel(tmp_path: Path):
    db = make_test_db(tmp_path, "w26-abort.db")
    project_id = make_project(db)
    job_id, thread_id = make_job(db, project_id)
    try:
        graph = build_chapter_workflow_graph(
            _deps(_Writer(), _Revisor()), checkpointer=NovelOSCheckpointer(db, job_id=job_id)
        )
        config = {"configurable": {"thread_id": thread_id}}
        graph.invoke(_state(job_id, project_id, thread_id), config=config)
        try:
            graph.invoke(Command(resume="abort"), config=config)
        except JobCancellationRequested:
            pass
        else:
            raise AssertionError("abort 必须走协作取消控制流")
        assert NovelOSCheckpointer(db, job_id=job_id).get_tuple(config) is not None
        assert db.query_one("SELECT COUNT(*) AS count FROM chapters")["count"] == 0
    finally:
        db.close()
