"""W25 人审中断、负索引与崩溃恢复实测。"""

from __future__ import annotations

import operator
from pathlib import Path
from typing import Annotated, Any

import pytest
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field

from database.connection import Database
from database.migrations.runner import init_database
from tests.conftest_db import make_chapter, make_job, make_project, make_volume
from workflows.checkpointer import NovelOSCheckpointer


class HumanReviewState(BaseModel):
    prose_draft: str = ""
    decision: str = ""
    revision_round: int = 0
    trace: Annotated[list[str], operator.add] = Field(default_factory=list)
    committed: bool = False
    abandoned: bool = False


def build_review_graph(checkpointer: NovelOSCheckpointer, calls: dict[str, int]):
    def write(state: HumanReviewState) -> dict[str, Any]:
        calls["write"] = calls.get("write", 0) + 1
        return {"prose_draft": "林烬推开了旧宅的门。", "trace": ["write"]}

    def review(state: HumanReviewState) -> dict[str, Any]:
        calls["review"] = calls.get("review", 0) + 1
        value = interrupt(
            {
                "prose_draft": state.prose_draft,
                "revision_round": state.revision_round,
                "allowed_decisions": ["approved", "revise", "abort"],
            }
        )
        decision = value.get("decision") if isinstance(value, dict) else value
        return {"decision": decision, "trace": [f"decision:{decision}"]}

    def route(state: HumanReviewState) -> str:
        if state.decision == "approved":
            return "commit"
        if state.decision == "revise":
            return "revise"
        return "abandon"

    def revise(state: HumanReviewState) -> dict[str, Any]:
        calls["revise"] = calls.get("revise", 0) + 1
        return {
            "prose_draft": state.prose_draft + "门后没有人。",
            "revision_round": state.revision_round + 1,
            "decision": "",
            "trace": ["revise"],
        }

    def commit(state: HumanReviewState) -> dict[str, Any]:
        calls["commit"] = calls.get("commit", 0) + 1
        return {"committed": True, "trace": ["commit"]}

    def abandon(state: HumanReviewState) -> dict[str, Any]:
        calls["abandon"] = calls.get("abandon", 0) + 1
        return {"abandoned": True, "trace": ["abandon"]}

    graph = StateGraph(HumanReviewState)
    graph.add_node("write", write)
    graph.add_node("review", review)
    graph.add_node("revise", revise)
    graph.add_node("commit", commit)
    graph.add_node("abandon", abandon)
    graph.add_edge(START, "write")
    graph.add_edge("write", "review")
    graph.add_conditional_edges(
        "review",
        route,
        {"commit": "commit", "revise": "revise", "abandon": "abandon"},
    )
    graph.add_edge("revise", "review")
    graph.add_edge("commit", END)
    graph.add_edge("abandon", END)
    return graph.compile(checkpointer=checkpointer)


@pytest.fixture
def persisted_job(tmp_path: Path):
    db_path = tmp_path / "w25-recovery.db"
    db = init_database(db_path)
    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id)
    job_id, thread_id = make_job(db, project_id, chapter_id=chapter_id)
    yield db_path, db, job_id, thread_id
    try:
        db.close()
    except Exception:
        pass


def test_approved_interrupt_resume_uses_negative_indices(persisted_job):
    _, db, job_id, thread_id = persisted_job
    calls: dict[str, int] = {}
    graph = build_review_graph(NovelOSCheckpointer(db, job_id=job_id), calls)
    config = {"configurable": {"thread_id": thread_id}}

    interrupted = graph.invoke({}, config)
    assert interrupted["__interrupt__"]
    assert interrupted["prose_draft"] == "林烬推开了旧宅的门。"

    resumed = graph.invoke(Command(resume="approved"), config)
    assert resumed["committed"] is True
    assert calls == {"write": 1, "review": 2, "commit": 1}

    rows = db.query_all(
        """
        SELECT channel, idx FROM workflow_checkpoint_writes
        WHERE thread_id = ? AND channel IN ('__interrupt__', '__resume__')
        """,
        (thread_id,),
    )
    assert {row["channel"]: row["idx"] for row in rows} == {
        "__interrupt__": -3,
        "__resume__": -4,
    }


@pytest.mark.parametrize(
    ("decision", "expected"),
    [("approved", "committed"), ("abort", "abandoned")],
)
def test_human_decision_terminal_paths(persisted_job, decision, expected):
    _, db, job_id, thread_id = persisted_job
    graph = build_review_graph(NovelOSCheckpointer(db, job_id=job_id), {})
    config = {"configurable": {"thread_id": thread_id}}
    graph.invoke({}, config)
    result = graph.invoke(Command(resume=decision), config)
    assert result[expected] is True


def test_revise_causes_a_second_interrupt_and_preserves_draft(persisted_job):
    _, db, job_id, thread_id = persisted_job
    calls: dict[str, int] = {}
    graph = build_review_graph(NovelOSCheckpointer(db, job_id=job_id), calls)
    config = {"configurable": {"thread_id": thread_id}}
    graph.invoke({}, config)

    second = graph.invoke(Command(resume="revise"), config)
    assert second["__interrupt__"]
    assert second["revision_round"] == 1
    assert second["prose_draft"].endswith("门后没有人。")

    final = graph.invoke(Command(resume="approved"), config)
    assert final["committed"] is True
    assert calls["write"] == 1
    assert calls["revise"] == 1
    assert calls["commit"] == 1


def test_interrupt_survives_database_close_and_reopen(persisted_job):
    db_path, db, job_id, thread_id = persisted_job
    before_calls: dict[str, int] = {}
    before = build_review_graph(NovelOSCheckpointer(db, job_id=job_id), before_calls)
    config = {"configurable": {"thread_id": thread_id}}
    before.invoke({}, config)
    assert before_calls["write"] == 1
    db.close()

    reopened = Database(db_path)
    try:
        after_calls: dict[str, int] = {}
        after = build_review_graph(
            NovelOSCheckpointer(reopened, job_id=job_id), after_calls
        )
        result = after.invoke(Command(resume="approved"), config)
        assert result["committed"] is True
        assert after_calls.get("write", 0) == 0
        assert after_calls["commit"] == 1
        linked = reopened.query_all(
            "SELECT DISTINCT job_id FROM workflow_checkpoints WHERE thread_id = ?",
            (thread_id,),
        )
        assert {row["job_id"] for row in linked} == {job_id}
    finally:
        reopened.close()
