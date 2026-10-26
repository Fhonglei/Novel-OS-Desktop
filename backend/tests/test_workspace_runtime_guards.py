"""运行边界验收：持久化凭据、预算、旧授权和长结果回读。"""

import asyncio
import json
from types import SimpleNamespace

import pytest

from providers.base import CompletionRequest, CompletionResponse, TokenUsage
from providers.fake import FakeProvider
from services.job_execution import JobPauseRequested
from services.workspace_budget import WorkspaceBudgetProvider, task_usage
from services.workspace_context import compact_messages
from tests.test_chat_router import client, db, project_id, token  # noqa: F401
from tests.test_workspace_assistant_runtime import create, install_agent, settled


def test_rejected_proposal_wakes_original_task_and_blocks_renamed_copy(client, db, project_id):
    item = {"asset_type": "character", "name": "林舟", "content": "资料里的年轻领航员熟悉潮汐变化", "rationale": "原文"}
    install_agent(client, [[("propose_settings", {"items": [item]})],
        [("propose_settings", {"items": [{**item, "name": "林舟新名字"}]})], "已保留原内容。"])
    session, task_id, _ = create(client, project_id)
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    request_id = db.query_scalar("SELECT request_id FROM chat_action_requests WHERE session_id=?", (session,))
    assert client.post(f"/api/chat/actions/{request_id}/reject").status_code == 200
    result = settled(client, session, task_id)
    assert result["status"] == "paused", result
    assert db.query_scalar("SELECT COUNT(*) FROM chat_action_requests WHERE session_id=?", (session,)) == 1
    assert db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE project_id=?", (project_id,)) == 0


def test_dispatched_interface_receipt_survives_revision_but_new_dispatch_is_blocked(client, db, project_id):
    install_agent(client, [[("set_workspace_preferences", {"theme": "light", "reason": "调整阅读主题"})], "已收到追加要求。"])
    session, task_id, _ = create(client, project_id)
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    step = client.get(f"/api/chat/sessions/{session}/steps").json()[-1]
    endpoint = f"/api/chat/sessions/{session}/tasks/{task_id}/commands/{step['step_id']}"
    payload = {"command_hash": step["arguments"]["command_hash"], "device_id": "original-browser"}
    first = client.post(endpoint + "/claim", json=payload)
    assert first.status_code == 200, first.text
    assert client.post(endpoint + "/claim", json={**payload, "device_id": "another-browser"}).status_code == 409
    # 直接修订存储以固定竞态边界：命令先派发，作者随后修订，回执最后返回。
    client.app.state.workspace_assistant.store.revise(task_id, request_id="revision", content="后续先别改设置")
    assert client.post(endpoint + "/claim", json=payload).status_code == 409
    receipt = {"command_hash": payload["command_hash"], "claim_id": first.json()["claim_id"], "observed": {"theme": "light"}}
    assert client.post(endpoint + "/receipt", json=receipt).status_code == 200
    assert db.query_scalar("SELECT status FROM workspace_agent_steps WHERE step_id=?", (step["step_id"],)) == "succeeded"
    settled(client, session, task_id)


def test_navigation_requires_observed_target_before_completion(client, db, project_id):
    install_agent(client, [[("open_workspace_view", {"view": "bible", "reason": "查看提案"})], "已打开设定库。"])
    session, task_id, _ = create(client, project_id)
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    step = client.get(f"/api/chat/sessions/{session}/steps").json()[-1]
    endpoint = f"/api/chat/sessions/{session}/tasks/{task_id}/commands/{step['step_id']}"
    command_hash = step["arguments"]["command_hash"]
    claim = client.post(endpoint + "/claim", json={"command_hash": command_hash, "device_id": "browser"}).json()
    receipt = {"command_hash": command_hash, "claim_id": claim["claim_id"], "observed": {"view": "settings", "chapter_id": None}}
    assert client.post(endpoint + "/receipt", json=receipt).status_code == 409
    receipt["observed"] = step["arguments"]["navigation"]
    assert client.post(endpoint + "/receipt", json=receipt).status_code == 200
    assert settled(client, session, task_id)["status"] == "completed"


def test_parent_and_child_share_call_budget_before_actual_request(client, db, project_id):
    install_agent(client, [[("ask_user", {"question": "需要作者确认的范围"})]])
    session, task_id, _ = create(client, project_id, budget={"max_calls": 2})
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    entered = []
    class Provider(FakeProvider):
        async def complete(self, request):
            entered.append(request.max_output_tokens)
            await asyncio.sleep(0)
            return CompletionResponse(text="真实返回形状", model_name="test", usage=TokenUsage(input_tokens=20, output_tokens=4))
    dependency = {"task_id": task_id, "child_job_id": task_id, "task_revision": 1}
    model = SimpleNamespace(price_input_per_1m=1, price_output_per_1m=2)
    wrapped = WorkspaceBudgetProvider(Provider(), db=db, dependency=dependency, model=model)
    request = CompletionRequest(model_name="test", system_prompt=None, messages=[], max_output_tokens=16000)
    async def race():
        return await asyncio.gather(wrapped.complete(request), wrapped.complete(request), return_exceptions=True)
    results = asyncio.run(race())
    assert sum(isinstance(item, JobPauseRequested) for item in results) == 1
    assert entered == [4096]
    current = client.app.state.workspace_assistant.store.get(task_id)
    assert task_usage(db, task_id, current["usage"])["calls"] == 2
    client.post(f"/api/chat/sessions/{session}/tasks/{task_id}/resume")
    assert settled(client, session, task_id)["usage"]["calls"] == 2


def test_knowledge_receipt_survives_tool_checkpoint_failure(client, db, project_id, monkeypatch):
    operation = "POST /api/knowledge/{project_id}/libraries"
    install_agent(client, [[("discover_operations", {"operation": operation}), ("execute_operation", {
        "operation": operation, "path": {"project_id": project_id}, "body": {"name": "航海资料"}, "reason": "建立资料库"})], "已查回航海资料库。"])
    store = client.app.state.workspace_assistant.store
    original, failed = store.save_action, []
    def fault(task, lease, action, result, **kwargs):
        if result.get("tool_name") == "execute_operation" and not failed:
            failed.append(True)
            raise RuntimeError("模拟 HTTP 写入完成后、工具检查点前退出")
        return original(task, lease, action, result, **kwargs)
    monkeypatch.setattr(store, "save_action", fault)
    session, task_id, _ = create(client, project_id)
    assert settled(client, session, task_id)["status"] == "paused"
    assert db.query_scalar("SELECT COUNT(*) FROM knowledge_libraries WHERE project_id=? AND name='航海资料'", (project_id,)) == 1
    client.post(f"/api/chat/sessions/{session}/tasks/{task_id}/resume")
    assert settled(client, session, task_id)["status"] == "completed"
    assert db.query_scalar("SELECT COUNT(*) FROM knowledge_libraries WHERE project_id=? AND name='航海资料'", (project_id,)) == 1


def test_context_compaction_preserves_pairs_revision_and_readback_reference():
    original = [{"role": "user", "content": "只查冲突，不改正文"}]
    records = []
    for i in range(1, 12):
        original.extend([{"role": "assistant", "content": "", "tool_calls": [{"id": f"c{i}", "type": "function", "function": {"name": "read_workspace", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": f"c{i}", "content": "长正文" * 5000}])
        records.append({"logical_action_id": f"round-{i}:tool-0", "operation_key": "read_workspace", "state": "succeeded"})
    original.append({"role": "user", "content": "第四章不要读取，保留原设定"})
    compacted = compact_messages(original, records=records, contract={"prohibitions": ["不改正文"]}, max_chars=16000)
    assert original[2]["content"] == "长正文" * 5000
    assert "第四章不要读取" in json.dumps(compacted, ensure_ascii=False)
    assert "read_task_record" in json.dumps(compacted, ensure_ascii=False)
    calls = {call["id"] for m in compacted for call in m.get("tool_calls", [])}
    results = {m["tool_call_id"] for m in compacted if m["role"] == "tool"}
    assert calls == results
    assert json.loads(next(m["content"] for m in compacted if m["role"] == "tool"))["action_id"] in {row["logical_action_id"] for row in records}


def test_failed_child_response_keeps_actual_usage_and_budget(client, db, project_id):
    from providers.base import ProviderError, ProviderErrorType
    install_agent(client, [[("ask_user", {"question": "核对范围"})]])
    session, task_id, _ = create(client, project_id)
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    class Provider(FakeProvider):
        async def complete(self, request):
            raise ProviderError(ProviderErrorType.INVALID_RESPONSE, "正文截断", usage=TokenUsage(32, 19))
    wrapped = WorkspaceBudgetProvider(Provider(), db=db,
        dependency={"task_id": task_id, "child_job_id": task_id, "task_revision": 1},
        model=SimpleNamespace(price_input_per_1m=None, price_output_per_1m=None))
    with pytest.raises(ProviderError):
        asyncio.run(wrapped.complete(CompletionRequest(model_name="test", system_prompt=None, messages=[], max_output_tokens=100)))
    usage = settled(client, session, task_id)["usage"]
    assert usage["tokens"] == 15 + 51
    assert usage["unknown_token_reservation"] == usage["unknown_calls"] == 0
    assert usage["cost_unknown"] is True
