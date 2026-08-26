"""W27b 事实 blocker 的真实生产图门禁回归。"""

from __future__ import annotations

from dataclasses import replace

from langgraph.types import Command

from schemas.workflow import ChapterWorkflowState
from tests.conftest_db import make_chapter, make_job, make_project, make_test_db, make_volume
from workflows.checkpointer import NovelOSCheckpointer
from workflows.graph import build_chapter_workflow_graph
from tests.test_w26_production_graph import _deps


class _StructuredChecker:
    def check_structured(self, **kwargs):
        return {"findings": [], "truth_events": []}

    def check(self, **kwargs):
        return []


class _FactBlocker:
    def persist_and_check(self, **kwargs):
        return [], [{
            "source_agent": "fact_validator", "category": "fact", "severity": "blocker",
            "finding_kind": "defect", "span_start": 0, "span_end": 1,
            "description": "事实级 blocker：角色同时在两地。",
            "evidence": "测试事实冲突", "suggestion": "交给用户确认。", "auto_fixable": False,
        }]

    def get_last_conflicts(self):
        return [{
            "conflict_id": "conflict-blocker", "conflict_type": "character_in_two_places",
            "new_event_id": "event-blocker", "existing_assertion_id": "assertion-blocker",
            "severity": "blocker", "description": "事实级 blocker：角色同时在两地。",
        }]

    def get_last_skips(self):
        return []


def test_fact_blocker_real_graph_stops_before_canon_proposals_and_preserves_rows(tmp_path):
    db = make_test_db(tmp_path, "w27b-production.db")
    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=1)
    job_id, thread_id = make_job(db, project_id, chapter_id=chapter_id)
    deps = replace(_deps(), continuity_checker=_StructuredChecker(), fact_validation=_FactBlocker())
    graph = build_chapter_workflow_graph(
        deps,
        checkpointer=NovelOSCheckpointer(db, job_id=job_id),
    )
    state = ChapterWorkflowState(
        job_id=job_id, project_id=project_id, thread_id=thread_id, chapter_id=chapter_id,
        intent_request={"revision_max_rounds": 0},
    ).model_dump()
    tables = ("chapters", "truth_events", "fact_assertions", "fact_assertion_sources", "bible_assets", "fact_conflicts")
    before = {table: db.query_scalar(f"SELECT COUNT(*) FROM {table}") for table in tables}
    config = {"configurable": {"thread_id": thread_id}}
    graph.invoke(state, config=config)
    try:
        graph.invoke(Command(resume="approved"), config=config)
    except Exception as exc:
        assert "事实级 blocker" in str(exc)
    checkpoint = NovelOSCheckpointer(db, job_id=job_id).get_tuple(config)
    assert checkpoint is not None
    final_state = checkpoint.checkpoint["channel_values"]
    assert "prepare_canon_proposals" not in final_state["completed_nodes"]
    assert final_state["awaiting_explicit_commit"] is False
    assert final_state["canon_change_proposals"] == []
    after = {table: db.query_scalar(f"SELECT COUNT(*) FROM {table}") for table in tables}
    assert after == before
    db.close()
    db.close()
