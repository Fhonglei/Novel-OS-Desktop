"""真实聊天 → 委派工具 → 章节服务 → 持久化 Job；模型决策和执行器使用测试替身。"""

import json
from uuid import uuid4

from agents.tool_conversation import RoundResult
from database.repositories import ChapterRepository, JobRepository, ProjectRepository
from providers.base import ToolCall
from services.chapter_operations_service import ChapterOperationsService
from tests.test_chat_router import client, db, project_id, token  # noqa: F401
from tests.test_chat_tool_loop import ScriptedAgent
from tests.test_chapters_api import RecordingExecutor, RecordingReadinessGate


def test_chat_delegates_real_planning_job_without_starting_writer(client, db, project_id):
    volume = client.post(f"/api/projects/{project_id}/volumes", json={"title": "第一卷"}).json()
    chapter = client.post(f"/api/volumes/{volume['volume_id']}/chapters", json={"title": "第一章"}).json()
    recorder = RecordingExecutor()
    gate = RecordingReadinessGate()
    client.app.state.chapter_operations_service = ChapterOperationsService(
        chapter_repo=ChapterRepository(db), project_repo=ProjectRepository(db), job_repo=JobRepository(db),
        job_store=client.app.state.job_store, executor=recorder, generation_readiness_gate=gate,
    )
    def call(name, args):
        return RoundResult(text="", tool_calls=[ToolCall(call_id=uuid4().hex, tool_name=name, arguments=json.dumps(args))])
    agent = ScriptedAgent([
        call("list_delegations", {}),
        call("update_plan", {"steps": [{"title": "规划本章冲突", "status": "in_progress"}]}),
        call("delegate_agent", {"agent_id": "plot_planner", "chapter_id": chapter["chapter_id"],
                                "instruction": "只规划冲突，不写正文", "task_key": "plan-first"}),
        call("inspect_delegation", {"task_key": "plan-first"}),
        RoundResult(text="剧情规划子任务已启动，尚未完成。"),
    ])
    agent.render_system_prompt = lambda variables: "按需委派。"
    client.app.state.chat_agent_factory.build_tool_conversation = lambda: agent
    session = client.post("/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}).json()["session_id"]
    response = client.post(f"/api/chat/sessions/{session}/agentic", json={
        "content": "只规划，不写正文", "requested_action": "execute", "turn_id": uuid4().hex,
    })
    assert response.status_code == 200, response.text
    assert response.json()["stop_reason"] == "answered"
    assert gate.agent_ids == ["plot_planner"]
    assert len(recorder.calls) == 1
    assert recorder.calls[0]["intent_request"]["operation"] == "blueprint_generate"
    assert "只规划冲突" in recorder.calls[0]["intent_request"]["payload"]["instruction"]
    steps = client.get(f"/api/chat/sessions/{session}/steps").json()
    task = next(step for step in steps if step["arguments"].get("delegation"))
    assert task["job"]["job_id"] == recorder.calls[0]["job_id"]
    assert task["job"]["status"] == "pending"
    assert any(step["operation"] == "GET /api/jobs/{job_id}" for step in steps)
    assert not client.get(f"/api/chapters/{chapter['chapter_id']}").json().get("draft_content")


def test_memory_delegation_cannot_extract_uncommitted_draft(client, project_id):
    volume = client.post(f"/api/projects/{project_id}/volumes", json={"title": "卷"}).json()
    chapter = client.post(f"/api/volumes/{volume['volume_id']}/chapters", json={"title": "章"}).json()
    response = client.post(f"/api/chapters/{chapter['chapter_id']}/extract-memory")
    assert response.status_code == 409
    assert "定稿" in response.text


def test_memory_role_runs_only_extraction_and_keeps_changes_as_proposals(client, db):
    from services.commit_service import CommitService
    from services.postcommit_service import PostcommitService
    from tests.test_phase9_commit_api import _seed, DRAFT
    from tests.test_phase9_postcommit import _extractor
    _, chapter_id = _seed(client)
    client.app.state.commit_service.commit_chapter(chapter_id, base_draft_hash=CommitService.draft_hash(DRAFT), selected_proposal_ids=[])
    client.app.state.postcommit_service = PostcommitService(db, memory_patch_extractor=_extractor)
    response = client.post(f"/api/chapters/{chapter_id}/extract-memory")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "completed", response.text
    assert db.query_scalar("SELECT COUNT(*) FROM memory_patches WHERE chapter_id=? AND applied=0", (chapter_id,)) == 1
    assert db.query_scalar("SELECT content FROM chapters WHERE chapter_id=?", (chapter_id,)) == DRAFT
    assert db.query_scalar("SELECT COUNT(*) FROM postcommit_tasks WHERE chapter_id=? AND status='completed'", (chapter_id,)) == 1
    repeated = client.post(f"/api/chapters/{chapter_id}/extract-memory")
    assert repeated.json()["status"] == "not_run"
