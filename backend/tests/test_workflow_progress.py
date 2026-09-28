"""真实节点进度、失败定位与工作流恢复入口的回归。"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langchain_core.runnables import RunnableLambda
from langgraph.graph import END, START, StateGraph

from database.job_store import JobStore
from schemas.jobs import JobEventType, JobStatus
from schemas.workflow import ChapterWorkflowState
from services.job_event_bus import JobEventBus
from services.job_execution import JobCancellationRequested, JobPauseRequested
from tests.conftest_db import make_chapter, make_job, make_project, make_test_db, make_volume
from tests.test_w26_interrupt_resume import _Revisor, _Writer, _deps
from workflows.executor import ChapterWorkflowExecutor, W23_NODE_SEQUENCE
from workflows.nodes import (
    make_build_context,
    make_check_continuity,
    make_check_redline,
    reset_review_cycle,
)
from workflows.progress import WorkflowProgress


class _RecordingBus(JobEventBus):
    def __init__(self):
        super().__init__()
        self.events = []
        self.on_publish = None

    def publish(self, event):
        self.events.append(event)
        super().publish(event)
        if self.on_publish is not None:
            self.on_publish(event)


@pytest.fixture
def case(tmp_path: Path):
    db = make_test_db(tmp_path, "workflow-progress.db")
    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, content="作者原有正文。")
    job_id, thread_id = make_job(db, project_id, chapter_id=chapter_id)
    bus = _RecordingBus()
    writer, revisor = _Writer(), _Revisor()
    value = SimpleNamespace(
        db=db, project_id=project_id, chapter_id=chapter_id, job_id=job_id,
        thread_id=thread_id, bus=bus, store=JobStore(db, event_publisher=bus),
        writer=writer, revisor=revisor, deps=_deps(writer, revisor), executors=[],
    )
    try:
        yield value
    finally:
        for executor in value.executors:
            executor.shutdown()
        bus.close()
        db.close()


def _executor(case, **overrides):
    deps = replace(case.deps, **overrides)
    executor = ChapterWorkflowExecutor(
        db=case.db, job_store=case.store, job_event_bus=case.bus,
        cancellation=deps.cancellation, deps=deps,
    )
    case.executors.append(executor)
    return executor


def _start(case, executor, *, operation="chapter_generate", payload=None):
    executor.start_chapter_workflow(
        job_id=case.job_id, project_id=case.project_id, chapter_id=case.chapter_id,
        thread_id=case.thread_id,
        intent_request={"operation": operation, "payload": payload or {"candidate_count": 1}},
    )


def _entered(case):
    return [
        event.node_name for event in case.bus.events
        if event.job_id == case.job_id and event.event_type == JobEventType.NODE_ENTERED
    ]


def _initial(case, **updates):
    return ChapterWorkflowState(
        job_id=case.job_id, project_id=case.project_id, chapter_id=case.chapter_id,
        thread_id=case.thread_id, intent_request={"operation": "chapter_generate"},
        **updates,
    )


def _assert_no_failed_event(case):
    assert not any(
        event.event_type == JobEventType.FAILED or event.payload.get("outcome") == "failed"
        for event in case.bus.events
    )


@pytest.mark.asyncio
async def test_real_blueprint_nodes_update_jobs_before_agent_call_and_reach_sse(case):
    class _Planning:
        def plan_chapter(self, **kwargs):
            row = case.store.get_required(case.job_id)
            assert row["current_node"] == "plan_chapter"
            assert row["progress_note"] == "正在执行：规划章节蓝图"
            # 同名嵌套 Runnable 也继承 langgraph_node，不能多记一次节点执行。
            return RunnableLambda(
                lambda value: case.deps.planning_crew.plan_chapter(**kwargs),
                name="plan_chapter",
            ).invoke({"job_id": case.job_id, "completed_nodes": []})

    executor = _executor(case, planning_crew=_Planning())
    token, queue = case.bus.subscribe(case.job_id)
    try:
        await asyncio.to_thread(_start, case, executor, operation="blueprint_generate")
        events = []
        while not events or not events[-1].event_type.terminal:
            events.append(await asyncio.wait_for(queue.get(), timeout=3))
    finally:
        case.bus.unsubscribe(case.job_id, token)

    entered = [event.node_name for event in events if event.event_type == JobEventType.NODE_ENTERED]
    left = [event.node_name for event in events if event.event_type == JobEventType.NODE_LEFT]
    assert entered == left == list(W23_NODE_SEQUENCE)
    assert [event.sequence for event in events] == sorted({event.sequence for event in events})
    assert events[-1].event_type == JobEventType.COMPLETED
    row = case.store.get_required(case.job_id)
    assert row["status"] == "completed"
    assert row["current_node"] == "quality_gate_blueprint"
    assert row["progress_note"] == "已完成：检查章节蓝图"
    assert case.writer.calls == 0


def test_frozen_blueprint_replay_does_not_claim_planning_is_running(case):
    executor = _executor(case)
    _start(case, executor, operation="blueprint_generate")
    blueprint = executor._load_state(case.job_id)
    case.job_id, case.thread_id = make_job(case.db, case.project_id, chapter_id=case.chapter_id)
    case.bus.events.clear()

    _start(case, executor, payload={
        "candidate_count": 1,
        "confirmed_blueprint": blueprint["chapter_blueprint"],
        "confirmed_pacing_plan": blueprint["pacing_plan"],
        "confirmed_foreshadow_plan": blueprint["foreshadow_plan"],
    })

    entered = _entered(case)
    assert {"update_outline", "plan_chapter", "plan_pacing", "plan_foreshadow"}.isdisjoint(entered)
    assert entered[:2] == ["confirm_intent", "build_context"]
    assert "write_prose" in entered
    assert entered[-1] == "human_review_gate"
    assert case.writer.calls == 1
    assert case.store.get_required(case.job_id)["status"] == "awaiting_user"
    assert executor._load_state(case.job_id)["chapter_blueprint"] == blueprint["chapter_blueprint"]
    _assert_no_failed_event(case)


class _FailingFindingWriter:
    def __init__(self):
        self.error = RuntimeError("模拟审校汇总落库失败")
        self.calls = 0

    def record_review(self, **kwargs):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return kwargs["findings"]


@pytest.mark.parametrize("resume", ["rerun", "checkpoint"])
def test_failed_aggregate_is_located_and_resumed_without_replaying_completed_agents(case, resume):
    finding_writer = _FailingFindingWriter()
    executor = _executor(case, finding_writer=finding_writer)
    _start(case, executor)
    failed = case.store.get_required(case.job_id)
    assert failed["status"] == "failed"
    assert failed["current_node"] == "aggregate_findings"
    assert failed["progress_note"] == "执行失败：汇总审校意见"
    assert failed["error_type"] == "workflow_exception"
    snapshot = executor._load_state(case.job_id)
    assert snapshot["prose_draft"] == "这是第一份草稿。"
    assert "aggregate_findings" not in snapshot["completed_nodes"]
    failures = [event for event in case.bus.events if event.payload.get("outcome") == "failed"]
    assert [event.node_name for event in failures] == ["aggregate_findings"]
    assert case.bus.events[-1].event_type == JobEventType.FAILED
    assert failures[0].sequence < case.bus.events[-1].sequence

    finding_writer.error = None
    case.bus.events.clear()
    if resume == "rerun":
        executor.request_rerun_node(case.job_id, failed["current_node"])
    else:
        executor.resume_from_checkpoint(case.job_id, None)

    assert _entered(case) == ["aggregate_findings", "quality_gate_revision", "human_review_gate"]
    assert finding_writer.calls == 2
    assert case.writer.calls == 1
    assert case.store.get_required(case.job_id)["status"] == "awaiting_user"
    assert executor._load_state(case.job_id)["prose_draft"] == snapshot["prose_draft"]
    _assert_no_failed_event(case)


def test_pending_review_resume_reports_review_nodes_without_rewriting(case):
    executor = _executor(case)
    _start(case, executor)
    state = executor._load_state(case.job_id)
    chapter_state = ChapterWorkflowState.model_validate({
        key: value for key, value in state.items() if key in ChapterWorkflowState.model_fields
    })
    case.bus.events.clear()

    executor.restart_review(case.job_id, reset_review_cycle(chapter_state), supersede_previous=False)
    executor._futures[case.job_id].result(timeout=10)

    entered = _entered(case)
    assert {"review_editorial", "check_continuity", "check_redline", "detect_ai_style"}.issubset(entered)
    assert set(W23_NODE_SEQUENCE).isdisjoint(entered)
    assert "write_prose" not in entered
    assert entered[-1] == "human_review_gate"
    assert case.writer.calls == 1
    assert case.store.get_required(case.job_id)["status"] == "awaiting_user"


@pytest.mark.parametrize("decision, expected_status", [
    ("approved", "completed"), ("revise", "awaiting_user"), ("abort", "cancelled"),
])
def test_human_review_is_control_flow_and_resumed_nodes_are_observed(case, decision, expected_status):
    executor = _executor(case)
    _start(case, executor)
    assert case.store.get_required(case.job_id)["current_node"] == "human_review_gate"
    _assert_no_failed_event(case)
    case.bus.events.clear()

    executor.resolve_interrupt(case.job_id, decision, {})

    row = case.store.get_required(case.job_id)
    assert row["status"] == expected_status
    entered = _entered(case)
    assert entered[0] == "human_review_gate"
    if decision == "approved":
        assert entered == ["human_review_gate", "prepare_canon_proposals"]
        assert row["current_node"] == "prepare_canon_proposals"
    elif decision == "revise":
        assert "revise_draft" in entered
        assert entered[-1] == "human_review_gate"
        assert case.revisor.calls == 1
    else:
        assert entered == ["human_review_gate"]
        assert row["error_type"] == "cancelled_by_user"
    assert case.writer.calls == 1
    assert case.db.query_one(
        "SELECT content FROM chapters WHERE chapter_id = ?", (case.chapter_id,),
    )["content"] == "作者原有正文。"
    _assert_no_failed_event(case)


def test_human_resume_failure_points_to_the_new_failing_node(case):
    class _FailingRevisor:
        def revise(self, **kwargs):
            raise RuntimeError("模拟修订节点失败")

    executor = _executor(case, draft_revisor=_FailingRevisor())
    _start(case, executor)
    case.bus.events.clear()
    with pytest.raises(RuntimeError, match="模拟修订节点失败"):
        executor.resolve_interrupt(case.job_id, "revise", {})

    row = case.store.get_required(case.job_id)
    assert row["status"] == "failed"
    assert row["current_node"] == "revise_draft"
    assert row["error_type"] == "interrupt_resume_failed"
    assert row["progress_note"] == "执行失败：生成修订方案"
    assert _entered(case) == ["human_review_gate", "revise_draft"]


@pytest.mark.parametrize("entry", ["start", "rerun", "human"])
@pytest.mark.parametrize("error_type, expected_status", [
    (JobPauseRequested, "paused"), (JobCancellationRequested, "cancelled"),
])
def test_pause_and_cancel_remain_control_flow_in_every_entry(case, entry, error_type, expected_status):
    class _StopPort:
        def plan_chapter(self, **kwargs):
            raise error_type("模拟安全边界停止")

        def revise(self, **kwargs):
            raise error_type("模拟安全边界停止")

    if entry == "start":
        executor = _executor(case, planning_crew=_StopPort())
        _start(case, executor)
        expected_node = "plan_chapter"
    elif entry == "rerun":
        finding_writer = _FailingFindingWriter()
        executor = _executor(case, finding_writer=finding_writer)
        _start(case, executor)
        finding_writer.error = error_type("模拟安全边界停止")
        case.bus.events.clear()
        executor.request_rerun_node(case.job_id, "aggregate_findings")
        expected_node = "aggregate_findings"
    else:
        executor = _executor(case, draft_revisor=_StopPort())
        _start(case, executor)
        case.bus.events.clear()
        executor.resolve_interrupt(case.job_id, "revise", {})
        expected_node = "revise_draft"

    row = case.store.get_required(case.job_id)
    assert row["status"] == expected_status
    assert row["current_node"] == expected_node
    assert row["error_type"] == ("cancelled_by_user" if expected_status == "cancelled" else None)
    _assert_no_failed_event(case)


def test_parallel_success_after_failure_cannot_replace_the_failed_node(case, monkeypatch):
    success_started = threading.Event()
    failure_reported = threading.Event()
    success_finished = threading.Event()

    def on_publish(event):
        if event.node_name == "review_editorial" and event.payload.get("outcome") == "failed":
            failure_reported.set()

    case.bus.on_publish = on_publish

    def fail_review(state):
        assert success_started.wait(timeout=3)
        raise RuntimeError("模拟并行编辑审校失败")

    def succeed_later(state):
        success_started.set()
        assert failure_reported.wait(timeout=3)
        success_finished.set()
        return {"completed_nodes": ["check_continuity"]}

    graph = StateGraph(ChapterWorkflowState)
    graph.add_node("review_editorial", fail_review)
    graph.add_node("check_continuity", succeed_later)
    for node in ("review_editorial", "check_continuity"):
        graph.add_edge(START, node)
        graph.add_edge(node, END)
    compiled = graph.compile()
    executor = _executor(case)
    monkeypatch.setattr(executor, "_compile", lambda job_id: compiled)

    executor._invoke(job_id=case.job_id, state=_initial(case).model_dump(), note="并行审校")

    assert success_finished.wait(timeout=3)
    row = case.store.get_required(case.job_id)
    assert row["status"] == "failed"
    assert row["current_node"] == "review_editorial"
    assert row["progress_note"] == "执行失败：编辑审校"
    failed_index = next(
        index for index, event in enumerate(case.bus.events)
        if event.payload.get("outcome") == "failed"
    )
    assert all(
        event.node_name in {None, "review_editorial"}
        for event in case.bus.events[failed_index:]
    )


def test_parallel_progress_returns_to_the_branch_still_running(case, monkeypatch):
    review_started = threading.Event()
    continuity_finished = threading.Event()

    def on_publish(event):
        if event.event_type == JobEventType.PROGRESS and event.node_name == "review_editorial":
            continuity_finished.set()

    case.bus.on_publish = on_publish

    def review(state):
        review_started.set()
        assert continuity_finished.wait(timeout=3)
        row = case.store.get_required(case.job_id)
        assert row["current_node"] == "review_editorial"
        assert row["progress_note"] == "正在执行：编辑审校"
        return {"completed_nodes": ["review_editorial"]}

    def continuity(state):
        assert review_started.wait(timeout=3)
        return {"completed_nodes": ["check_continuity"]}

    graph = StateGraph(ChapterWorkflowState)
    graph.add_node("review_editorial", review)
    graph.add_node("check_continuity", continuity)
    for node in ("review_editorial", "check_continuity"):
        graph.add_edge(START, node)
        graph.add_edge(node, END)
    compiled = graph.compile()
    executor = _executor(case)
    monkeypatch.setattr(executor, "_compile", lambda job_id: compiled)

    executor._invoke(job_id=case.job_id, state=_initial(case).model_dump(), note="并行审校")

    assert case.store.get_required(case.job_id)["status"] == "completed"
    assert any(len(event.payload.get("active_nodes", [])) == 2 for event in case.bus.events)
    _assert_no_failed_event(case)


@pytest.mark.parametrize("status", [JobStatus.PAUSED, JobStatus.CANCELLED])
def test_stop_request_at_last_node_cannot_be_overwritten_by_success(case, status):
    class _StopWhenSaving:
        def save_approved_draft(self, **kwargs):
            if status == JobStatus.PAUSED:
                case.deps.cancellation.request_pause(case.job_id)
                case.store.transition(case.job_id, status, progress_note="用户请求暂停")
            else:
                case.deps.cancellation.request(case.job_id)
                case.store.cancel(case.job_id)

    executor = _executor(case, draft_writer=_StopWhenSaving())
    _start(case, executor)
    case.bus.events.clear()

    executor.resolve_interrupt(case.job_id, "approved", {})

    row = case.store.get_required(case.job_id)
    assert row["status"] == status.value
    assert row["current_node"] == "prepare_canon_proposals"
    assert not any(event.event_type == JobEventType.COMPLETED for event in case.bus.events)
    _assert_no_failed_event(case)


def _enter(progress, case, node_name, *, run_id=None):
    node_run_id = run_id or uuid4()
    progress.on_chain_start(
        None, _initial(case), run_id=node_run_id,
        parent_run_id=progress.config(case.thread_id)["run_id"],
        metadata={"langgraph_node": node_name, "langgraph_step": 1}, name=node_name,
    )
    return node_run_id


@pytest.mark.parametrize("status", [
    JobStatus.PAUSED, JobStatus.AWAITING_USER, JobStatus.COMPLETED,
    JobStatus.FAILED, JobStatus.CANCELLED,
])
def test_late_callbacks_cannot_modify_a_stopped_job_or_publish_progress(case, status):
    progress = WorkflowProgress(case.store, case.job_id)
    node_run = _enter(progress, case, "review_editorial")
    case.store.transition(case.job_id, status, progress_note="保留最终状态说明")
    before = case.store.get_required(case.job_id)
    count = len(case.bus.events)

    progress.on_chain_end({}, run_id=node_run)
    late_run = _enter(progress, case, "check_continuity")
    progress.on_chain_error(RuntimeError("晚到的节点异常"), run_id=late_run)
    progress.close()

    assert case.store.get_required(case.job_id) == before
    assert len(case.bus.events) == count


def test_closed_observer_cannot_overwrite_the_next_running_invocation(case):
    previous = WorkflowProgress(case.store, case.job_id)
    old_run = _enter(previous, case, "review_editorial")
    previous.close()
    current = WorkflowProgress(case.store, case.job_id)
    _enter(current, case, "aggregate_findings")
    before = case.store.get_required(case.job_id)
    count = len(case.bus.events)

    previous.on_chain_error(RuntimeError("上一轮晚到的失败"), run_id=old_run)
    _enter(previous, case, "check_continuity")
    current.close()

    assert case.store.get_required(case.job_id) == before
    assert len(case.bus.events) == count


@pytest.mark.parametrize("node_name, completed_key", [
    ("build_selection_context", "build_context"),
    ("check_selection_redline", "check_redline"),
    ("check_selection_continuity", "check_continuity"),
])
def test_selection_aliases_replay_without_false_running_events(case, node_name, completed_key):
    nodes = {
        "build_selection_context": make_build_context(case.deps.context_builder, case.deps.cancellation),
        "check_selection_redline": make_check_redline(case.deps.redline_checker, case.deps.cancellation),
        "check_selection_continuity": make_check_continuity(
            case.deps.continuity_checker, case.deps.cancellation,
        ),
    }
    graph = StateGraph(ChapterWorkflowState)
    graph.add_node(node_name, nodes[node_name])
    graph.add_edge(START, node_name)
    graph.add_edge(node_name, END)
    progress = WorkflowProgress(case.store, case.job_id)
    try:
        graph.compile().invoke(
            _initial(case, completed_nodes=[completed_key]).model_dump(),
            config=progress.config(case.thread_id),
        )
    finally:
        progress.close()

    assert case.bus.events == []
    assert case.store.get_required(case.job_id)["current_node"] is None
