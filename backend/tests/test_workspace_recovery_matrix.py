"""补验暂停并发恢复、配置失效、错误分类及归档恢复的任务边界。"""

from concurrent.futures import ThreadPoolExecutor
import json
import threading

import pytest

from agents.tool_conversation import RoundResult
from database.agent_run_audit import AgentRunAuditStore
from database.state_manager import StateManager
from providers.base import ProviderError, ProviderErrorType, TokenUsage, ToolCall
from services.chat_agent_factory import ChatAgentFactory
from tests.test_chat_router import client, db, project_id, token  # noqa: F401
from tests.test_workspace_assistant_runtime import create, install_agent, settled
from tests.test_workspace_task_controls import stored_task


def test_two_pages_resume_a_paused_task_with_one_executor(client, db, project_id):
    entered, release = threading.Event(), threading.Event()
    calls = []
    def blocked(_):
        calls.append(True)
        entered.set()
        assert release.wait(10)
        return RoundResult(text="已核对作品。", usage=TokenUsage(input_tokens=10, output_tokens=5))
    install_agent(client, [blocked])
    session, task_id = stored_task(client, project_id)
    store = client.app.state.workspace_assistant.store
    budget = {**store.get(task_id)["budget"], "max_total_tokens": 200000}
    db.execute("UPDATE workspace_assistant_tasks SET budget_json=? WHERE job_id=?", (json.dumps(budget), task_id))
    lease = store.claim(task_id, epoch=client.app.state.workspace_assistant.epoch)
    store.release(task_id, lease, status="paused", reason="隔离恢复断点")
    prefix = f"/api/chat/sessions/{session}/tasks/{task_id}"
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: client.post(prefix + "/resume"), range(2)))
        assert entered.wait(5)
        assert all(response.status_code == 200 and response.json()["task_id"] == task_id for response in responses)
        assert len(calls) == 1
    finally:
        release.set()
    result = settled(client, session, task_id)
    assert result["status"] == "paused"
    assert "尚无目标产物" in result["message"]
    assert db.query_scalar("SELECT COUNT(*) FROM workspace_assistant_tasks") == 1
    assert len(calls) == 1


def test_incompatible_task_schema_never_loads_a_new_model(client, db, project_id):
    session, task_id = stored_task(client, project_id)
    db.execute("UPDATE workspace_assistant_tasks SET schema_version=99 WHERE job_id=?", (task_id,))
    client.post(f"/api/chat/sessions/{session}/tasks/{task_id}/resume").raise_for_status()
    result = settled(client, session, task_id)
    assert result["status"] == "paused" and "版本不兼容" in result["message"]
    assert result["usage"].get("calls", 0) == 0


def test_disabled_bound_model_preserves_task_and_explains_configuration(client, db, project_id, monkeypatch):
    account = client.post("/api/providers", json={"provider_type": "openai_compatible", "display_name": "隔离配置",
        "base_url": "http://127.0.0.1:19999"}).json()
    model = client.post("/api/models", json={"provider_id": account["provider_id"], "wire_model_id": "disabled-test-wire",
        "display_name": "已禁用模型", "context_window": 128000, "max_output_tokens": 4096}).json()
    client.put("/api/agents/conversation_responder/binding", json={"model_config_id": model["model_config_id"]}).raise_for_status()
    db.execute("UPDATE model_configs SET enabled=0 WHERE model_config_id=?", (model["model_config_id"],))
    import services.chat_agent_factory as factory_module
    monkeypatch.setattr(factory_module, "build_provider", lambda *_: pytest.fail("禁用配置不得构造 Provider 或读取密钥"))
    client.app.state.chat_agent_factory = ChatAgentFactory(db, client.app.state.secret_store)
    session, task_id, _ = create(client, project_id)
    result = settled(client, session, task_id)
    assert result["status"] == "paused" and "禁用" in result["message"], result
    assert result["usage"].get("calls", 0) == 0
    assert db.query_scalar("SELECT COUNT(*) FROM agent_runs WHERE job_id=?", (task_id,)) == 0


@pytest.mark.parametrize("category,code,label", [(ProviderErrorType.TIMEOUT, None, "超时"), (ProviderErrorType.RATE_LIMITED, 429, "限流")])
def test_failed_model_attempt_is_classified_audited_and_not_retried_by_status_reads(client, db, project_id, category, code, label):
    calls = []
    def fail(_):
        calls.append(True)
        raise ProviderError(category, "Authorization: Bearer synthetic-secret", status_code=code)
    install_agent(client, [fail])
    client.app.state.chat_agent_factory.record = AgentRunAuditStore(db).record
    session, task_id, _ = create(client, project_id, budget={"max_calls": 5})
    result = settled(client, session, task_id)
    assert result["status"] == "paused" and label in result["message"]
    assert result["usage"]["calls"] == 1 and result["usage"]["cost_unknown"]
    reserved = result["usage"]["unknown_token_reservation"]
    assert reserved > 0
    action = db.query_one("SELECT state,result_json FROM workspace_assistant_actions WHERE task_id=? AND operation_key='$model'", (task_id,))
    assert action["state"] == "unknown"
    assert json.loads(action["result_json"])["error"]["category"] == category.value
    audit = db.query_one("SELECT status,error_type,error_detail FROM agent_runs WHERE job_id=?", (task_id,))
    assert audit["status"] == "model_error" and audit["error_type"] == "provider_" + category.value
    assert "未知" in audit["error_detail"] and "synthetic-secret" not in audit["error_detail"] + action["result_json"]
    prefix = f"/api/chat/sessions/{session}/tasks/{task_id}"
    for _ in range(3):
        client.get(prefix).raise_for_status()
    client.post(prefix + "/resume").raise_for_status()
    assert settled(client, session, task_id)["usage"]["unknown_token_reservation"] == reserved
    assert len(calls) == 1


def test_thirty_round_segment_resumes_same_task_and_keeps_all_completed_writes(client, db, project_id):
    sm = StateManager(db)
    volume = sm.create_volume(project_id=project_id, volume_number=1, title="长任务卷")
    calls = []
    operation = "volumes.create_chapter"

    def next_round(messages):
        calls.append(len(calls) + 1)
        number = calls[-1]
        if number == 32:
            return RoundResult(text="31章都已建立并核对。", usage=TokenUsage(input_tokens=10, output_tokens=5))
        tools = [("execute_operation", {"operation": operation, "path": {"volume_id": volume},
            "body": {"title": f"长任务章{number}"}, "reason": "建立约定章节"})]
        if number == 1:
            tools.insert(0, ("discover_operations", {"operation": operation}))
        return RoundResult(text="", usage=TokenUsage(input_tokens=10, output_tokens=5), tool_calls=[
            ToolCall(f"long-{number}-{index}", name, json.dumps(args, ensure_ascii=False))
            for index, (name, args) in enumerate(tools)])

    install_agent(client, [next_round] * 40)
    session, task_id, _ = create(client, project_id, "建立31个空章节，分片后继续，保留已完成部分。",
        budget={"max_calls": 40, "max_total_tokens": 1000000})
    first = settled(client, session, task_id)
    assert first["status"] == "paused" and "执行片段" in first["message"], first
    assert first["usage"]["calls"] == 30 and first["usage"]["tokens"] == 450
    assert db.query_scalar("SELECT COUNT(*) FROM chapters WHERE project_id=?", (project_id,)) == 30
    original = [tuple(row) for row in db.query_all("SELECT chapter_id,title FROM chapters WHERE project_id=? ORDER BY chapter_number", (project_id,))]
    client.post(f"/api/chat/sessions/{session}/tasks/{task_id}/resume").raise_for_status()
    final = settled(client, session, task_id)
    assert final["status"] == "completed" and final["usage"]["calls"] == 32, final
    assert final["usage"]["tokens"] == 480 and len(calls) == 32
    saved = [tuple(row) for row in db.query_all("SELECT chapter_id,title FROM chapters WHERE project_id=? ORDER BY chapter_number", (project_id,))]
    assert len(saved) == 31 and saved[:30] == original
    assert db.query_scalar("SELECT COUNT(*) FROM workspace_assistant_tasks WHERE session_id=?", (session,)) == 1
    assert db.query_scalar("SELECT COUNT(*) FROM chat_messages WHERE session_id=? AND role='user'", (session,)) == 1


def test_repeated_invalid_operation_stops_with_evidence_before_the_next_attempt(client, db, project_id):
    failed = [("discover_operations", {"operation": "此操作不存在"})]
    install_agent(client, [failed] * 6)
    session, task_id, _ = create(client, project_id, budget={"max_calls": 10})
    result = settled(client, session, task_id)
    assert result["status"] == "paused" and "连续失败" in result["message"], result
    assert result["usage"]["calls"] == 4
    assert db.query_scalar("SELECT COUNT(*) FROM workspace_assistant_actions WHERE task_id=? AND state='failed'", (task_id,)) == 3
    assert db.query_scalar("SELECT COUNT(*) FROM volumes WHERE project_id=?", (project_id,)) == 0
    client.post(f"/api/chat/sessions/{session}/tasks/{task_id}/resume").raise_for_status()
    assert settled(client, session, task_id)["usage"]["calls"] == 4


def test_project_import_and_full_restore_keep_history_without_replaying_assistant_work(client, db, project_id):
    install_agent(client, [[("propose_settings", {"items": [{"asset_type": "character", "name": "林舟", "content": "林舟是北港的领航员，正在寻找妹妹。", "rationale": "合成附件第一段"}]})]])
    session, task_id, _ = create(client, project_id)
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    StateManager(db).append_chat_message(session_id=session, role="assistant", content="旧版助手对话仍可查看。")
    request_id = db.query_scalar("SELECT request_id FROM chat_action_requests WHERE session_id=?", (session,))
    exported = client.post(f"/api/projects/{project_id}/export")
    exported.raise_for_status()
    imported = client.post("/api/projects/import", json={"archive_path": exported.json()["path"], "title": "历史对话副本"})
    imported.raise_for_status()
    copy_id = imported.json()["project_id"]
    assert db.query_scalar("SELECT COUNT(*) FROM workspace_assistant_tasks t JOIN jobs j ON j.job_id=t.job_id WHERE j.project_id=?", (copy_id,)) == 0
    assert db.query_scalar("SELECT COUNT(*) FROM chat_action_requests WHERE project_id=? AND status IN ('pending','confirmed')", (copy_id,)) == 0
    assert db.query_scalar("SELECT COUNT(*) FROM chat_messages m JOIN chat_sessions s ON s.session_id=m.session_id WHERE s.project_id=? AND m.content='旧版助手对话仍可查看。'", (copy_id,)) == 1
    backup = client.post("/api/backups", json={"label": "助手审批等待还原点"})
    backup.raise_for_status()
    client.post(f"/api/chat/sessions/{session}/tasks/{task_id}/cancel", json={"include_children": True}).raise_for_status()
    restored = client.post(f"/api/backups/{backup.json()['backup_id']}/restore")
    restored.raise_for_status()
    restored_db = client.app.state.db
    for _ in range(3):
        task = client.get(f"/api/chat/sessions/{session}/tasks/{task_id}").json()
        assert task["status"] == "awaiting_user" and task["usage"]["calls"] == 1
    assert restored_db.query_scalar("SELECT status FROM chat_action_requests WHERE request_id=?", (request_id,)) == "pending"
    assert restored_db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE project_id=?", (project_id,)) == 0
    assert not client.app.state.job_executor.has_active_work()
