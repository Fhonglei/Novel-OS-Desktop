from __future__ import annotations

import asyncio
import time
from concurrent.futures import Future
from pathlib import Path
from typing import Any, TypedDict
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from langgraph.graph import END, StateGraph

from database.job_store import JobStore
from main import create_app, generate_launch_token
from schemas.jobs import JobStatus
from services.sse_bridge import stream_job_events
from tests.conftest_db import make_chapter, make_job, make_project, make_volume
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths
from workflows.checkpointer import NovelOSCheckpointer


class _CandidateState(TypedDict, total=False):
    draft_candidates: list[dict[str, Any]]
    selected_candidate_id: str
    selected_draft_index: int
    selected_draft_hash: str
    prose_draft: str
    findings: list[dict[str, Any]]
    revision_patch: dict[str, Any] | None
    revision_patch_base_hash: str | None
    quality_assessment: dict[str, Any] | None
    termination_reason: str | None
    human_review_decision: str | None
    awaiting_explicit_commit: bool
    canon_change_proposals: list[dict[str, Any]]
    completed_nodes: list[str]


class RecordingExecutor:
    def request_cancel(self, job_id: str, *, reason: str | None = None) -> bool:
        return True

    def check_cancelled(self, job_id: str) -> None:
        return None

    def pause(self, job_id: str) -> bool:
        return True

    def resume(self, job_id: str) -> bool:
        return True

    def request_rerun_node(self, job_id: str, node_name: str | None) -> None:
        return None

    def resolve_interrupt(self, job_id: str, decision: str, payload: dict[str, Any]) -> None:
        return None

    def resume_from_checkpoint(self, job_id: str, checkpoint_id: str | None) -> None:
        return None


@pytest.fixture
def client(tmp_path: Path):
    token = generate_launch_token()
    paths = RuntimePaths.resolve(str(tmp_path / "data"))
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as value:
        value.headers.update({TOKEN_HEADER: token})
        yield value


@pytest.fixture
def project_id(client: TestClient) -> str:
    return make_project(client.app.state.db)


def _create_job(client: TestClient, project_id: str, *, status: JobStatus = JobStatus.RUNNING) -> str:
    store = JobStore(client.app.state.db, event_publisher=client.app.state.job_event_bus)
    job = store.create(project_id=project_id, job_type="chapter_generate")
    if status != JobStatus.PENDING:
        store.transition(job["job_id"], JobStatus.RUNNING)
    if status not in (JobStatus.PENDING, JobStatus.RUNNING):
        store.transition(job["job_id"], status)
    return job["job_id"]


def test_jobs_list_filters_paginates_and_unfinished_is_not_captured_by_id(client: TestClient, project_id: str) -> None:
    running = _create_job(client, project_id)
    _create_job(client, project_id, status=JobStatus.COMPLETED)
    response = client.get("/api/jobs", params={"project_id": project_id, "status": "running", "limit": 1, "offset": 0})
    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["job_id"] == running
    unfinished = client.get("/api/jobs/unfinished")
    assert unfinished.status_code == 200
    assert isinstance(unfinished.json(), list)
    assert any(item["job_id"] == running for item in unfinished.json())


def test_jobs_list_includes_current_project_chapter_names_and_dismissal(client: TestClient, project_id: str) -> None:
    """展示名在列表一次读齐，已划掉的历史任务仍可排查。"""
    db = client.app.state.db
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=3, title="雨夜来客")
    job_id, _ = make_job(db, project_id, chapter_id=chapter_id, status="completed")
    JobStore(db).dismiss(job_id)

    response = client.get("/api/jobs", params={"project_id": project_id, "status": "completed"})
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["job_id"] == job_id
    assert item["project_title"] == "测试小说"
    assert item["chapter_title"] == "雨夜来客"
    assert item["chapter_number"] == 3
    assert item["dismissed_at"] is not None

    db.execute("UPDATE projects SET title = ? WHERE project_id = ?", ("星海来信", project_id))
    db.execute("UPDATE chapters SET title = ? WHERE chapter_id = ?", ("迟来的信", chapter_id))
    renamed = client.get("/api/jobs", params={"project_id": project_id}).json()["items"][0]
    assert renamed["project_title"] == "星海来信"
    assert renamed["chapter_title"] == "迟来的信"


def test_jobs_list_keeps_unlinked_jobs_without_exposing_other_projects_chapter_title(client: TestClient, project_id: str) -> None:
    """章节未关联或归属异常时，任务保留，但不借用别的作品的章节名称。"""
    db = client.app.state.db
    unlinked = _create_job(client, project_id)
    other_project = make_project(db, title="另一部作品")
    other_volume = make_volume(db, other_project)
    other_chapter = make_chapter(db, other_project, other_volume, title="不应出现在本作品的标题")
    mismatched, _ = make_job(db, project_id, chapter_id=other_chapter)
    make_job(db, other_project, chapter_id=other_chapter)

    response = client.get("/api/jobs", params={"project_id": project_id, "status": "running"})
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    items = {item["job_id"]: item for item in body["items"]}
    assert set(items) == {unlinked, mismatched}
    for item in items.values():
        assert item["project_title"] == "测试小说"
        assert item["chapter_title"] is None
        assert item["chapter_number"] is None
    assert items[unlinked]["chapter_id"] is None
    assert items[mismatched]["chapter_id"] == other_chapter


def test_all_jobs_success_paths_with_executor(client: TestClient, project_id: str) -> None:
    job_id = _create_job(client, project_id)
    client.app.state.job_executor = RecordingExecutor()
    assert client.get(f"/api/jobs/{job_id}").status_code == 200
    assert client.post(f"/api/jobs/{job_id}/pause", json={"reason": "稍后继续"}).status_code == 200
    assert client.post(f"/api/jobs/{job_id}/resume").status_code == 200
    assert client.post(f"/api/jobs/{job_id}/rerun-node", json={"node_name": "draft"}).status_code == 200
    assert client.post(f"/api/jobs/{job_id}/resolve-interrupt", json={"decision": "accept", "payload": {}}).status_code == 200
    assert client.get(f"/api/jobs/{job_id}/candidates").status_code == 200
    assert client.get(f"/api/jobs/{job_id}/findings").status_code == 200
    assert client.get(f"/api/jobs/{job_id}/context-packet").status_code == 200
    assert client.post(f"/api/jobs/{job_id}/resume-from-checkpoint", json={"checkpoint_id": "cp-1"}).status_code == 200


def test_pause_resume_work_without_executor_and_cancel_sets_registry(client: TestClient, project_id: str) -> None:
    job_id = _create_job(client, project_id)
    if hasattr(client.app.state, "job_executor"):
        del client.app.state.job_executor
    assert client.post(f"/api/jobs/{job_id}/pause", json={}).status_code == 200
    assert client.get(f"/api/jobs/{job_id}").json()["status"] == "paused"
    assert client.post(f"/api/jobs/{job_id}/resume").status_code == 200
    assert client.get(f"/api/jobs/{job_id}").json()["status"] == "running"
    response = client.post(f"/api/jobs/{job_id}/cancel", json={"reason": "停止"})
    assert response.status_code == 200
    assert client.app.state.cancellation_registry.is_cancelled(job_id)
    assert client.post(f"/api/jobs/{job_id}/cancel", json={}).status_code == 200


@pytest.mark.parametrize("path, payload", [
    ("rerun-node", {"node_name": "draft"}),
    ("resolve-interrupt", {"decision": "accept", "payload": {}}),
    ("resume-from-checkpoint", {"checkpoint_id": "cp-1"}),
])
def test_w23_executor_operations_return_chinese_503_without_executor(client: TestClient, project_id: str, path: str, payload: dict[str, Any]) -> None:
    job_id = _create_job(client, project_id)
    if hasattr(client.app.state, "job_executor"):
        del client.app.state.job_executor
    response = client.post(f"/api/jobs/{job_id}/{path}", json=payload)
    assert response.status_code == 503
    assert response.json()["detail"] == "工作流执行器尚未接入"


def test_job_errors_404_409_and_terminal_cancel_http(client: TestClient, project_id: str) -> None:
    missing = "missing-job"
    for method, path, kwargs in [
        (client.get, f"/api/jobs/{missing}", {}),
        (client.get, f"/api/jobs/{missing}/candidates", {}),
        (client.get, f"/api/jobs/{missing}/findings", {}),
        (client.get, f"/api/jobs/{missing}/context-packet", {}),
        (client.post, f"/api/jobs/{missing}/pause", {"json": {}}),
        (client.post, f"/api/jobs/{missing}/resume", {}),
        (client.post, f"/api/jobs/{missing}/cancel", {"json": {}}),
    ]:
        assert method(path, **kwargs).status_code == 404
    job_id = _create_job(client, project_id)
    assert client.post(f"/api/jobs/{job_id}/pause", json={}).status_code == 200
    assert client.post(f"/api/jobs/{job_id}/pause", json={}).status_code == 409
    assert client.post(f"/api/jobs/{job_id}/cancel", json={}).status_code == 200
    assert client.post(f"/api/jobs/{job_id}/cancel", json={}).status_code == 200
    completed = _create_job(client, project_id, status=JobStatus.COMPLETED)
    response = client.post(f"/api/jobs/{completed}/cancel", json={})
    assert response.status_code == 409
    assert "终态" in response.json()["detail"]


async def _collect(generator) -> list[str]:
    return [item async for item in generator]


def test_stream_snapshot_terminal_and_heartbeat(client: TestClient, project_id: str) -> None:
    job_id = _create_job(client, project_id, status=JobStatus.COMPLETED)
    response = client.get(f"/api/jobs/{job_id}/stream")
    assert response.status_code == 200
    assert "event: snapshot" in response.text
    assert "event: done" in response.text

    async def run() -> None:
        bus = client.app.state.job_event_bus
        class Request:
            calls = 0
            async def is_disconnected(self) -> bool:
                self.calls += 1
                return self.calls > 3
        events = await _collect(stream_job_events(request=Request(), job_id="live", snapshot={"status": "running"}, bus=bus, heartbeat_seconds=0.01))
        assert events[0].startswith("event: snapshot")
        assert ": heartbeat" in events[1]
        assert not bus.has_job_resources("live")
    asyncio.run(run())


def test_stream_disconnect_releases_subscription_promptly(client: TestClient, project_id: str) -> None:
    async def run() -> None:
        bus = client.app.state.job_event_bus
        started = time.perf_counter()
        class Request:
            async def is_disconnected(self) -> bool:
                return True
        assert await _collect(stream_job_events(request=Request(), job_id="disconnect", snapshot={"status": "running"}, bus=bus, heartbeat_seconds=1.0)) == ["event: snapshot\ndata: {\"status\": \"running\"}\n\n"]
        assert time.perf_counter() - started < 0.1
        assert not bus.has_job_resources("disconnect")
    asyncio.run(run())


def test_chat_agent_not_configured_maps_to_chinese_503(client: TestClient, project_id: str) -> None:
    from services.chat_service import AgentNotConfiguredError
    class BrokenFactory:
        def run_intent(self, **kwargs):
            raise AgentNotConfiguredError("对话 Agent 工厂未配置，无法执行模型调用。")
        def run_structurer(self, **kwargs):
            raise AgentNotConfiguredError("对话 Agent 工厂未配置，无法执行模型调用。")
        def run_responder(self, **kwargs):
            # 迁移 019 起只读意图的回复也过模型。缺这个方法时拿到的是
            # AttributeError（500），而不是这条测试要验的中文 503。
            raise AgentNotConfiguredError("对话 Agent 工厂未配置，无法执行模型调用。")
    client.app.state.chat_agent_factory = BrokenFactory()
    session = client.post("/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}).json()["session_id"]
    response = client.post(f"/api/chat/sessions/{session}/messages", json={"content": "测试", "tags": []})
    assert response.status_code == 503
    assert "Agent" in response.json()["detail"]


def _seed_candidate_checkpoint(client: TestClient, project_id: str) -> tuple[str, str]:
    job_id = _create_job(client, project_id)
    row = JobStore(client.app.state.db).get_required(job_id)
    graph = StateGraph(_CandidateState)
    graph.add_node("seed", lambda _state: {
        "draft_candidates": [
            {"candidate_id": "candidate-a", "ordinal": 1, "source_node": "write_prose", "content": "候选甲", "content_hash": "hash-a", "revision_round": 0, "status": "selected"},
            {"candidate_id": "candidate-b", "ordinal": 2, "source_node": "write_prose", "content": "候选乙", "content_hash": "hash-b", "revision_round": 0, "status": "available"},
        ],
        "selected_candidate_id": "candidate-a", "selected_draft_index": 0, "selected_draft_hash": "hash-a", "prose_draft": "候选甲",
        "findings": [{"description": "旧问题"}], "revision_patch": {"edits": []}, "revision_patch_base_hash": "hash-a",
        "quality_assessment": {"quality_met": True}, "termination_reason": "quality_met", "human_review_decision": "approved",
        "awaiting_explicit_commit": True, "canon_change_proposals": [{"kind": "asset"}],
        "completed_nodes": ["write_prose", "review_editorial", "aggregate_findings", "quality_gate_revision", "human_review_gate", "prepare_canon_proposals"],
    })
    graph.add_edge("__start__", "seed")
    graph.add_edge("seed", END)
    graph.compile(checkpointer=NovelOSCheckpointer(client.app.state.db, job_id=job_id)).invoke({}, {"configurable": {"thread_id": row["thread_id"]}})
    # 此组只验 HTTP 投影与立即失效，后台真实重审由 test_ui_workflow_repair 覆盖。
    # 不让不带模型依赖的种子状态误启动应用的真实审校端口。
    scheduled = Future()
    scheduled.set_result(None)
    client.app.state.job_executor._pool.submit = Mock(return_value=scheduled)
    return job_id, row["thread_id"]


def test_candidate_selection_endpoint_switches_selected_candidate(client: TestClient, project_id: str) -> None:
    job_id, _ = _seed_candidate_checkpoint(client, project_id)
    response = client.post(f"/api/jobs/{job_id}/candidates/select", json={"candidate_id": "candidate-b"})
    assert response.status_code == 200
    assert response.json()["message"] == "已切换候选，正在重新审校。"
    selected = {item["candidate_id"]: item["selected"] for item in response.json()["items"]}
    assert selected == {"candidate-a": False, "candidate-b": True}
    assert client.app.state.job_executor._pool.submit.call_args.kwargs["resume_pending"] is True


def test_candidate_selection_invalidates_all_derived_state_and_never_writes_canon(client: TestClient, project_id: str) -> None:
    job_id, thread_id = _seed_candidate_checkpoint(client, project_id)
    before_chapters = client.app.state.db.query_scalar("SELECT COUNT(*) FROM chapters")
    response = client.post(f"/api/jobs/{job_id}/candidates/select", json={"candidate_id": "candidate-b"})
    assert response.status_code == 200
    checkpoint = NovelOSCheckpointer(client.app.state.db, job_id=job_id).get_tuple({"configurable": {"thread_id": thread_id}})
    assert checkpoint is not None
    values = checkpoint.checkpoint["channel_values"]
    assert values["selected_candidate_id"] == "candidate-b"
    assert values["prose_draft"] == "候选乙"
    assert values["findings"] == []
    assert values["revision_patch"] is None
    assert values["revision_patch_base_hash"] is None
    assert values["quality_assessment"] is None
    assert values["termination_reason"] is None
    assert values["human_review_decision"] is None
    assert values["awaiting_explicit_commit"] is False
    assert values["canon_change_proposals"] == []
    assert "review_editorial" not in values["completed_nodes"]
    assert client.app.state.db.query_scalar("SELECT COUNT(*) FROM chapters") == before_chapters


def test_candidate_selection_unknown_candidate_returns_chinese_error(client: TestClient, project_id: str) -> None:
    job_id, _ = _seed_candidate_checkpoint(client, project_id)
    response = client.post(f"/api/jobs/{job_id}/candidates/select", json={"candidate_id": "missing-candidate"})
    assert response.status_code == 409
    assert "候选不存在" in response.json()["detail"]


def test_candidate_selection_unknown_job_returns_404(client: TestClient) -> None:
    response = client.post("/api/jobs/missing-job/candidates/select", json={"candidate_id": "candidate-a"})
    assert response.status_code == 404
    assert "任务不存在" in response.json()["detail"]


def test_candidate_selection_route_is_registered() -> None:
    from api.jobs_router import build_jobs_router

    routes = [
        route for route in build_jobs_router().routes
        if getattr(route, "path_format", None) == "/api/jobs/{job_id}/candidates/select"
    ]
    assert len(routes) == 1
    assert routes[0].methods == {"POST"}


class _BlueprintState(TypedDict, total=False):
    chapter_blueprint: dict[str, Any]
    # 真实工作流在进规划节点之前，检查点里早就有这些字段了。
    # 只塞 chapter_blueprint 一个键的话，「蓝图还没到」会连带把整个
    # channel_values 变成空——那是「压根没检查点」，验不到要验的那条分支。
    current_node: str


def _seed_blueprint_checkpoint(
    client: TestClient, project_id: str, blueprint: dict[str, Any] | None
) -> str:
    """建一个带（或不带）章节蓝图的检查点。

    `blueprint=None` 用来造「检查点有了但蓝图还没到」——它和「压根没检查点」
    在前端看到的都是一个 null，而两者该说的话不同。
    """
    job_id = _create_job(client, project_id)
    row = JobStore(client.app.state.db).get_required(job_id)
    graph = StateGraph(_BlueprintState)
    graph.add_node("seed", lambda _state: (
        {"current_node": "plan_chapter", "chapter_blueprint": blueprint} if blueprint
        else {"current_node": "build_context"}
    ))
    graph.add_edge("__start__", "seed")
    graph.add_edge("seed", END)
    graph.compile(
        checkpointer=NovelOSCheckpointer(client.app.state.db, job_id=job_id)
    ).invoke({}, {"configurable": {"thread_id": row["thread_id"]}})
    return job_id


def test_blueprint_endpoint_returns_checkpoint_blueprint(
    client: TestClient, project_id: str
) -> None:
    """第 3 步要核对的是产物本身，不是任务状态。"""
    blueprint = {
        "chapter_goal": "主角进城",
        "key_beats": ["盘查", "脱身"],
        "scene_list": [{"summary": "城门"}],
        "reader_pull": {"hook_type": "cliffhanger"},
    }
    job_id = _seed_blueprint_checkpoint(client, project_id, blueprint)
    response = client.get(f"/api/jobs/{job_id}/blueprint")
    assert response.status_code == 200
    body = response.json()
    assert body["blueprint"] == blueprint
    assert body["message"] is None


def test_blueprint_endpoint_explains_why_it_is_empty(
    client: TestClient, project_id: str
) -> None:
    """没有蓝图时必须说清原因，且要区分两种「没有」（规格 23.1）。"""
    no_checkpoint = _create_job(client, project_id)
    first = client.get(f"/api/jobs/{no_checkpoint}/blueprint").json()
    assert first["blueprint"] is None
    assert "还没有检查点" in first["message"]

    empty_checkpoint = _seed_blueprint_checkpoint(client, project_id, None)
    second = client.get(f"/api/jobs/{empty_checkpoint}/blueprint").json()
    assert second["blueprint"] is None
    assert "还没有章节蓝图" in second["message"]
    # 两条说明必须不同，否则区分它们的那段代码等于没写。
    assert first["message"] != second["message"]


def test_blueprint_endpoint_rejects_unknown_job(client: TestClient) -> None:
    response = client.get("/api/jobs/does-not-exist/blueprint")
    assert response.status_code == 404
    assert "任务不存在" in response.json()["detail"]
