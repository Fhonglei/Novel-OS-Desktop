"""真实短请求、共享后台执行器和原审批的闭环；模型决策使用确定性替身。"""

import json
import time
import pytest
from concurrent.futures import ThreadPoolExecutor

from agents.tool_conversation import RoundResult, ToolConversationAgent
from providers.base import ToolCall, TokenUsage
from providers.fake import FakeProvider
from tests.test_chat_router import client, db, project_id, token  # noqa: F401


def settled(client, session, task_id):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        value = client.get(f"/api/chat/sessions/{session}/tasks/{task_id}").json()
        if value["status"] not in {"running", "pending"}:
            return value
        time.sleep(0.03)
    raise AssertionError("后台助手没有到达可观察状态")


def install_agent(client, decisions):
    class Agent(ToolConversationAgent):
        def __init__(self):
            super().__init__(FakeProvider(), model_id="fake/runtime-test", price_input_per_1m=0, price_output_per_1m=0)

        def call_round(self, *, system_prompt, messages, allow_tools=True):
            index = sum(m["role"] == "assistant" for m in messages)
            item = decisions[index]
            if callable(item):
                return item(messages)
            if isinstance(item, str):
                return RoundResult(text=item, usage=TokenUsage(input_tokens=10, output_tokens=5))
            return RoundResult(text="", usage=TokenUsage(input_tokens=10, output_tokens=5), tool_calls=[ToolCall(call_id=f"call-{index}-{i}", tool_name=name,
                arguments=json.dumps(args, ensure_ascii=False)) for i, (name, args) in enumerate(item)])
    client.app.state.chat_agent_factory.build_tool_conversation = Agent


def create(client, project_id, content="整理人物为候选设定", budget=None):
    session = client.post("/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}).json()["session_id"]
    body = {"request_id": "stable-request", "content": content, "requested_action": "execute"}
    if budget:
        body["budget"] = budget
    response = client.post(f"/api/chat/sessions/{session}/tasks", json=body)
    assert response.status_code == 202, response.text
    return session, response.json()["task_id"], body


def test_c03_original_approval_resumes_same_task_once(client, db, project_id):
    def final(messages):
        result = json.loads(messages[-1]["content"])
        assert len(result["results"][0]["result_refs"]) == 2
        return RoundResult(text="已核对两条候选，正式设定未改变。")
    install_agent(client, [[("propose_settings", {"items": [
        {"asset_type": "character", "name": "林舟", "content": "资料第一段的领航员", "rationale": "附件第一段"},
        {"asset_type": "location", "name": "北港", "content": "资料第二段的港口", "rationale": "附件第二段"}]
    })], final])
    session, task_id, body = create(client, project_id)
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    replay = client.post(f"/api/chat/sessions/{session}/tasks", json=body).json()
    assert replay["task_id"] == task_id
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    assert db.query_scalar("SELECT COUNT(*) FROM chat_messages WHERE role='user' AND session_id=?", (session,)) == 1
    request_id = db.query_scalar("SELECT request_id FROM chat_action_requests WHERE session_id=?", (session,))
    assert db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE project_id=?", (project_id,)) == 0
    assert client.post(f"/api/chat/actions/{request_id}/confirm").status_code == 200
    response = client.post("/api/chat/actions/execute", json={"request_id": request_id})
    assert response.json()["status"] == "completed", response.text
    result = settled(client, session, task_id)
    assert result["status"] == "completed", result
    assert result["usage"]["calls"] == 2
    with ThreadPoolExecutor(max_workers=2) as pool:
        values = list(pool.map(lambda _: client.post(f"/api/chat/sessions/{session}/tasks/{task_id}/resume").json(), range(2)))
    assert all(v["task_id"] == task_id for v in values)
    assert db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE project_id=? AND status='candidate'", (project_id,)) == 2
    assert db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE project_id=? AND status='canon'", (project_id,)) == 0


def test_pending_operation_survives_status_reads_and_reject(client, db, project_id):
    operation = "PUT /api/projects/{project_id}"
    install_agent(client, [[("discover_operations", {"operation": operation})], [
        ("execute_operation", {"operation": operation, "path": {"project_id": project_id}, "body": {"title": "新书名"}, "reason": "修改书名"})], "已保留原书名。"])
    session, task_id, _ = create(client, project_id, "修改作品名称")
    result = settled(client, session, task_id)
    assert result["status"] == "awaiting_user", result
    steps = client.get(f"/api/chat/sessions/{session}/steps").json()
    assert steps[-1]["status"] == "pending"
    client.post(f"/api/chat/sessions/{session}/steps/{steps[-1]['step_id']}/decision", json={"approved": False})
    assert settled(client, session, task_id)["status"] == "completed"
    assert db.query_scalar("SELECT title FROM projects WHERE project_id=?", (project_id,)) != "新书名"


def test_budget_survives_resume_and_reads_never_run_model(client, db, project_id):
    install_agent(client, [[("read_project_info", {})], "不应调用这轮"])
    session, task_id, _ = create(client, project_id, budget={"max_calls": 1})
    result = settled(client, session, task_id)
    assert result["status"] == "paused", result
    assert "预算" in result["message"]
    for _ in range(3):
        client.get(f"/api/chat/sessions/{session}/tasks")
    client.post(f"/api/chat/sessions/{session}/tasks/{task_id}/resume")
    result = settled(client, session, task_id)
    assert result["usage"]["calls"] == 1
    assert result["status"] == "paused"


def test_local_write_receipt_survives_failure_before_graph_checkpoint(client, db, project_id, monkeypatch):
    operation = "POST /api/projects/{project_id}/volumes"
    install_agent(client, [[("discover_operations", {"operation": operation}),
        ("execute_operation", {"operation": operation, "path": {"project_id": project_id}, "body": {"title": "唯一卷"}, "reason": "创建卷"})], "已查回唯一卷。"])
    store = client.app.state.workspace_assistant.store
    original = store.save_action
    interrupted = False
    def fault(task_id, lease, action_id, result, **kwargs):
        nonlocal interrupted
        if result.get("tool_name") == "execute_operation" and not interrupted:
            interrupted = True
            raise RuntimeError("模拟业务提交后、图检查点前中断")
        return original(task_id, lease, action_id, result, **kwargs)
    monkeypatch.setattr(store, "save_action", fault)
    session, task_id, _ = create(client, project_id, "创建唯一卷")
    assert settled(client, session, task_id)["status"] == "paused"
    assert db.query_scalar("SELECT COUNT(*) FROM volumes WHERE project_id=?", (project_id,)) == 1
    client.post(f"/api/chat/sessions/{session}/tasks/{task_id}/resume")
    result = settled(client, session, task_id)
    assert result["status"] == "completed", result
    assert db.query_scalar("SELECT COUNT(*) FROM volumes WHERE project_id=?", (project_id,)) == 1


def test_goal_verifier_rejects_missing_chapter_even_when_model_says_done(client, db, project_id):
    from database.state_manager import StateManager
    sm = StateManager(db)
    volume = sm.create_volume(project_id=project_id, volume_number=1, title="验收卷")
    chapter = sm.create_chapter(volume_id=volume, chapter_number=1, title="旧标题")
    install_agent(client, [[("update_plan", {"steps": [{"title": "改标题", "status": "in_progress"}],
        "goals": ["修改标题"], "prohibitions": ["正文不动"], "acceptance": [
            {"item_id": "title", "chapter_id": chapter, "field": "title", "kind": "equals", "expected": "新标题"},
            {"item_id": "body", "chapter_id": chapter, "field": "content", "kind": "unchanged"}]})], "已经完成全部修改。"])
    session, task_id, _ = create(client, project_id, "改标题并保留正文")
    result = settled(client, session, task_id)
    assert result["status"] == "paused", result
    assert "title" in result["message"]
    messages = client.get(f"/api/chat/sessions/{session}/messages").json()
    assert "尚未全部验证" in messages[-1]["content"]
    assert "已经完成全部修改" not in messages[-1]["content"]


def test_revision_invalidates_original_proposal_and_replans_same_task(client, db, project_id):
    def revised(messages):
        assert "不要导入" in messages[-1]["content"]
        return RoundResult(text="已取消尚未执行的导入。")
    install_agent(client, [[("propose_settings", {"items": [{"asset_type": "character", "name": "林舟", "content": "资料里的年轻领航员", "rationale": "附件"}]})], revised])
    session, task_id, _ = create(client, project_id)
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    request_id = db.query_scalar("SELECT request_id FROM chat_action_requests WHERE session_id=?", (session,))
    response = client.post(f"/api/chat/sessions/{session}/tasks/{task_id}/revisions", json={"request_id": "new-rule", "content": "不要导入，保留已有内容"})
    assert response.status_code == 200
    result = settled(client, session, task_id)
    assert result["revision"] == 2
    assert result["status"] == "completed", result
    assert db.query_scalar("SELECT status FROM chat_action_requests WHERE request_id=?", (request_id,)) == "rejected"
    assert db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE project_id=?", (project_id,)) == 0
    assert client.post(f"/api/chat/actions/{request_id}/confirm").status_code == 409


def test_preferences_require_exact_current_session_receipt(client, db, project_id):
    install_agent(client, [[("set_workspace_preferences", {"theme": "light", "font_size_delta": 1, "reason": "调整阅读设置"})], "设置已保存并读回。"])
    session, task_id, _ = create(client, project_id, "切浅色并调大一级")
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    step = client.get(f"/api/chat/sessions/{session}/steps").json()[-1]
    assert step["status"] == "waiting_interface"
    url = f"/api/chat/sessions/{session}/tasks/{task_id}/commands/{step['step_id']}/receipt"
    claim = client.post(url.replace('/receipt', '/claim'), json={"command_hash": step["arguments"]["command_hash"], "device_id": "test-browser"})
    assert claim.status_code == 200, claim.text
    receipt = {"command_hash": step["arguments"]["command_hash"], "claim_id": claim.json()["claim_id"], "observed": {"theme": "light", "previous_font_size": 15, "font_size": 16}}
    assert client.post(url, json={**receipt, "command_hash": "wrong"}).status_code == 409
    assert client.post(url.replace(session, "another-session"), json=receipt).status_code == 404
    assert client.post(url, json=receipt).status_code == 200
    assert settled(client, session, task_id)["status"] == "completed"
    assert client.post(url, json=receipt).status_code == 200
    assert client.post(url, json={**receipt, "observed": {"theme": "dark"}}).status_code == 409


def test_version_change_after_preview_blocks_local_write(client, db, project_id):
    operation = "PUT /api/projects/{project_id}"
    install_agent(client, [[("discover_operations", {"operation": operation})], [("execute_operation", {
        "operation": operation, "path": {"project_id": project_id}, "body": {"title": "旧预览标题"}, "reason": "改名"})], "修改被版本冲突阻止。"])
    session, task_id, _ = create(client, project_id, "修改书名")
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    assert client.put(f"/api/projects/{project_id}", json={"title": "作者刚改的新标题"}).status_code == 200
    step = client.get(f"/api/chat/sessions/{session}/steps").json()[-1]
    client.post(f"/api/chat/sessions/{session}/steps/{step['step_id']}/decision", json={"approved": True})
    settled(client, session, task_id)
    assert db.query_scalar("SELECT title FROM projects WHERE project_id=?", (project_id,)) == "作者刚改的新标题"
    assert client.get(f"/api/chat/sessions/{session}/steps").json()[-1]["status"] == "failed"


def test_evidence_pagination_refuses_mixed_versions(client, db, project_id):
    from database.state_manager import StateManager
    sm = StateManager(db)
    volume = sm.create_volume(project_id=project_id, volume_number=1, title="证据卷")
    chapter = sm.create_chapter(volume_id=volume, chapter_number=1, title="证据章")
    client.put(f"/api/chapters/{chapter}", json={"draft_content": "这是草稿中的冲突线索"})
    url = f"/api/projects/{project_id}/evidence"
    first = client.get(url, params={"kind": "chapter", "object_id": chapter, "limit": 4}).json()
    assert first["source_layer"] == "draft"
    assert first["next_offset"] == 4
    client.put(f"/api/chapters/{chapter}", json={"draft_content": "作者已更新草稿内容"})
    assert client.get(url, params={"kind": "chapter", "object_id": chapter, "offset": 4, "expected_hash": first["content_hash"]}).status_code == 409


def test_child_launch_receipt_and_event_resume_parent_without_second_job(client, db, project_id):
    from database.repositories import ChapterRepository, JobRepository, ProjectRepository
    from services.chapter_operations_service import ChapterOperationsService
    from tests.test_chapters_api import RecordingExecutor, RecordingReadinessGate
    volume = client.post(f"/api/projects/{project_id}/volumes", json={"title": "卷"}).json()
    chapter = client.post(f"/api/volumes/{volume['volume_id']}/chapters", json={"title": "章"}).json()
    recorder = RecordingExecutor()
    client.app.state.chapter_operations_service = ChapterOperationsService(chapter_repo=ChapterRepository(db),
        project_repo=ProjectRepository(db), job_repo=JobRepository(db), job_store=client.app.state.job_store,
        executor=recorder, generation_readiness_gate=RecordingReadinessGate())
    install_agent(client, [[("delegate_agent", {"agent_id": "plot_planner", "chapter_id": chapter["chapter_id"], "instruction": "只规划", "task_key": "one-child"})],
        [("inspect_delegation", {"task_key": "one-child"})], "子任务已失败，规划尚未完成。"])
    session, task_id, _ = create(client, project_id, "只规划不要写正文")
    result = settled(client, session, task_id)
    assert result["status"] == "awaiting_user", result
    assert len(recorder.calls) == 1
    child_id = recorder.calls[0]["job_id"]
    saved = db.query_one("SELECT result_json FROM workspace_agent_steps WHERE turn_id=? AND json_extract(arguments_json,'$.delegation.task_key')='one-child'", (task_id,))
    assert json.loads(saved["result_json"])["data"]["job"]["job_id"] == child_id
    client.app.state.job_store.transition(child_id, "running")
    client.app.state.job_store.transition(child_id, "failed", progress_note="模拟专业模型失败")
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        result = client.get(f"/api/chat/sessions/{session}/tasks/{task_id}").json()
        if result["status"] == "paused":
            break
        time.sleep(0.05)
    assert result["status"] == "paused", result
    assert "尚未全部验证" in result["message"]
    assert len(recorder.calls) == 1


def test_restore_is_rejected_while_background_model_in_flight(client, db, project_id):
    import threading
    entered, release = threading.Event(), threading.Event()
    def blocked(messages):
        entered.set()
        assert release.wait(10)
        return RoundResult(text="调用已结束。")
    install_agent(client, [blocked])
    backup = client.post("/api/backups", json={"label": "隔离恢复点"}).json()
    session, task_id, _ = create(client, project_id)
    try:
        assert entered.wait(5)
        response = client.post(f"/api/backups/{backup['backup_id']}/restore")
        assert response.status_code == 409, response.text
        assert "后台任务" in response.text
        assert db is client.app.state.db
    finally:
        release.set()
    result = settled(client, session, task_id)
    assert result["status"] == "paused"
    assert "尚无目标产物" in result["message"]
