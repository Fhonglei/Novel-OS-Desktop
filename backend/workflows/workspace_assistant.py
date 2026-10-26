"""助手图：一次决策、一个工具、一次等待分别保存检查点。

图只编排注入的业务能力，不另建线程池、任务状态或模型供应商。
"""

from collections.abc import Callable
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt


class WorkspaceAssistantState(TypedDict, total=False):
    schema_version: int
    task_id: str
    revision: int
    messages: list[dict[str, Any]]
    rounds: int
    calls: list[dict[str, Any]]
    cursor: int
    response: str
    waiting: dict[str, Any] | None
    next_step: str
    verification: dict[str, Any]


def build_workspace_assistant_graph(
    *, checkpointer: Any,
    decide: Callable[[WorkspaceAssistantState], dict[str, Any]],
    execute: Callable[[dict[str, Any], str], dict[str, Any]],
    resolve_wait: Callable[[dict[str, Any]], dict[str, Any] | None],
    verify: Callable[[WorkspaceAssistantState], dict[str, Any]],
    boundary: Callable[[WorkspaceAssistantState], None],
) -> Any:
    """回调必须通过执行凭据处理重放；检查点本身不能保证业务写入恰好一次。"""
    def decision_node(state: WorkspaceAssistantState) -> dict:
        boundary(state)
        result = decide(state)
        calls = result.get("tool_calls", [])
        message: dict[str, Any] = {"role": "assistant", "content": result.get("text", "")}
        if result.get('reasoning_content') is not None:
            # 供应商可能要求后续工具轮次回传，重启后也必须保留同一响应。
            message['reasoning_content'] = result['reasoning_content']
        if calls:
            message["tool_calls"] = [{"id": c["call_id"], "type": "function", "function": {
                "name": c["tool_name"], "arguments": c["arguments"]}} for c in calls]
        return {"messages": [*state.get("messages", []), message], "calls": calls, "cursor": 0,
                "rounds": state.get("rounds", 0) + 1, "response": result.get("text", ""),
                "waiting": None, "next_step": "tool" if calls else "verify"}

    def record_result(state: WorkspaceAssistantState, result: dict) -> dict:
        import json
        call = state["calls"][state["cursor"]]
        cursor = state["cursor"] + 1
        return {"messages": [*state["messages"], {"role": "tool", "tool_call_id": call["call_id"],
                    "content": json.dumps(result, ensure_ascii=False)}],
                "cursor": cursor, "waiting": None,
                "next_step": "tool" if cursor < len(state["calls"]) else "decide"}

    def tool_node(state: WorkspaceAssistantState) -> dict:
        boundary(state)
        call = state["calls"][state["cursor"]]
        # 使用图内持久化轮次和游标，不依赖上游每次生成的 tool_call_id。
        action_id = f"round-{state['rounds']}:tool-{state['cursor']}"
        result = execute(call, action_id)
        if result.get("waiting"):
            return {"waiting": result["waiting"], "next_step": "wait"}
        return record_result(state, result)

    def wait_node(state: WorkspaceAssistantState) -> dict:
        boundary(state)
        waiting = state["waiting"]
        result = resolve_wait(waiting)
        while result is None:
            # interrupt 释放执行者；恢复值不能充当批准事实，必须读回持久化决定。
            interrupt(waiting)
            boundary(state)
            result = resolve_wait(waiting)
        if result.get("retry_original"):
            return {"waiting": None, "next_step": "tool"}
        return record_result(state, result)

    def verification_node(state: WorkspaceAssistantState) -> dict:
        boundary(state)
        result = verify(state)
        return {"verification": result}

    graph = StateGraph(WorkspaceAssistantState)
    graph.add_node("decide", decision_node)
    graph.add_node("tool", tool_node)
    graph.add_node("wait", wait_node)
    graph.add_node("verify", verification_node)
    graph.add_edge(START, "decide")
    destinations = {"tool": "tool", "decide": "decide", "wait": "wait", "verify": "verify"}
    for node in ("decide", "tool", "wait"):
        graph.add_conditional_edges(node, lambda state: state["next_step"], destinations)
    graph.add_edge("verify", END)
    return graph.compile(checkpointer=checkpointer)
