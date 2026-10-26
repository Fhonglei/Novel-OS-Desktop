"""真实 SQLite 检查点上的工具游标与持久化等待，不连接上游模型。"""

import json

import pytest
from langgraph.types import Command

from database.workspace_assistant_store import WorkspaceAssistantStore
from workflows.checkpointer import NovelOSCheckpointer
from workflows.workspace_assistant import build_workspace_assistant_graph
from tests.test_chat_router import client, db, project_id, token  # noqa: F401
from tests.test_workspace_assistant_store import setup_task


def test_resume_keeps_all_four_calls_and_does_not_replay_finished_items(client, db, project_id):
    store, args = setup_task(client, db, project_id)
    task = store.create(**args)
    token = store.claim(task["job_id"], epoch="process-one")
    config = {"configurable": {"thread_id": task["job"]["thread_id"]}}
    written = []
    fail = True
    def decide(state):
        if state.get("rounds", 0):
            assert next(m for m in state['messages'] if m['role']=='assistant')['reasoning_content']=='合成恢复依据'
            assert len([m for m in state["messages"] if m["role"] == "tool"]) == 4
            return {"text": "完成", "tool_calls": []}
        return {"text": "执行四项", "reasoning_content": "合成恢复依据", "tool_calls": [{"call_id": f"call-{i}", "tool_name": "create",
                "arguments": json.dumps({"index": i})} for i in range(4)]}
    def execute(call, action_id):
        nonlocal fail
        index = json.loads(call["arguments"])["index"]
        if index == 2 and fail:
            fail = False
            raise RuntimeError("模拟第三项开始前中断")
        return store.execute_local(task["job_id"], token, action_id=action_id, operation_key="test.create",
            arguments={"index": index}, revision=1, execute=lambda: written.append(index) or {"index": index})
    def compile_graph():
        return build_workspace_assistant_graph(checkpointer=NovelOSCheckpointer(db, job_id=task["job_id"]),
            decide=decide, execute=execute, resolve_wait=lambda _: None,
            verify=lambda state: {"complete": len(written) == 4}, boundary=lambda _: None)
    graph = compile_graph()
    with pytest.raises(RuntimeError, match="第三项"):
        graph.invoke({"task_id": task["job_id"], "rounds": 0, "messages": []}, config)
    snapshot = graph.get_state(config)
    assert snapshot.values["cursor"] == 2
    assert written == [0, 1]
    result = compile_graph().invoke(None, config)
    assert written == [0, 1, 2, 3]
    assert result["verification"]["complete"]


def test_resume_value_cannot_approve_a_waiting_action(client, db, project_id):
    store, args = setup_task(client, db, project_id)
    task = store.create(**args)
    config = {"configurable": {"thread_id": task["job"]["thread_id"]}}
    approved = False
    calls = []
    def decide(state):
        if state.get("rounds"):
            return {"text": "完成", "tool_calls": []}
        return {"text": "准备提案", "tool_calls": [{"call_id": "proposal", "tool_name": "propose_settings", "arguments": "{}"}]}
    def execute(call, action_id):
        calls.append(action_id)
        return {"waiting": {"kind": "approval", "request_id": "real-request"}}
    def compile_graph():
        return build_workspace_assistant_graph(checkpointer=NovelOSCheckpointer(db, job_id=task["job_id"]),
            decide=decide, execute=execute, resolve_wait=lambda _: {"verified": True} if approved else None,
            verify=lambda _: {"complete": approved}, boundary=lambda _: None)
    graph = compile_graph()
    result = graph.invoke({"task_id": task["job_id"], "messages": [], "rounds": 0}, config)
    assert result["__interrupt__"]
    result = compile_graph().invoke(Command(resume={"approved": True}), config)
    assert result["__interrupt__"]
    assert calls == ["round-1:tool-0"]
    approved = True
    result = compile_graph().invoke(Command(resume={}), config)
    assert result["verification"]["complete"]
    assert calls == ["round-1:tool-0"]
