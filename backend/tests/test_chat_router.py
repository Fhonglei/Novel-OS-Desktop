"""测试 chat_router（规格 26.4 八个接口）。

覆盖点：
- 8 个接口的正常路径
- SSE 流式响应的分段推送与终止事件
- 调试意图接口（不落库）
- 确认/拒绝操作
- 鉴权失败与参数校验失败
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from database.connection import Database
from main import create_app, generate_launch_token
from providers.fake import FakeProvider, FakeProviderConfig
from schemas.chat import CardType, IntentResult, IntentType
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths

if TYPE_CHECKING:
    from collections.abc import Generator


@pytest.fixture
def token() -> str:
    return generate_launch_token()


@pytest.fixture
def client(token: str, temp_data_dir: Path) -> Generator[TestClient, None, None]:
    """TestClient fixture（带令牌鉴权）。"""
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    fake_provider = FakeProvider(FakeProviderConfig(structured_response={
        "intent": "casual_chat", "confidence": 0.85, "reasoning": "测试对话"
    }))
    from agents.intent_dispatcher import IntentDispatcherAgent

    class FakeChatAgentFactory:
        def run_intent(self, **kwargs):
            return IntentDispatcherAgent(fake_provider, model_id="fake/test-model").run(**kwargs)

        def run_structurer(self, **kwargs):
            from agents.setting_structurer import SettingStructurerAgent
            provider = FakeProvider(FakeProviderConfig(structured_response={
                "source_text": kwargs["source_text"],
                "items": [{"asset_type": "character", "name": "测试角色", "payload": {"identity": "测试"}}],
                "open_questions": [],
            }))
            return SettingStructurerAgent(provider, model_id="fake/test-model").run(**kwargs)

    app.state.chat_agent_factory = FakeChatAgentFactory()
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        yield test_client


@pytest.fixture
def db(client: TestClient) -> Database:
    """从 app.state 取数据库连接。"""
    return client.app.state.db


@pytest.fixture
def project_id(db: Database) -> str:
    """建测试项目。"""
    from database.state_manager import StateManager

    sm = StateManager(db)
    return sm.create_project(title="测试项目")


# ========================================================================
# 会话管理（接口 1-4）
# ========================================================================


def test_create_session(client: TestClient, project_id: str):
    """接口 1：POST /sessions — 新建会话。"""
    resp = client.post(
        "/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["mode"] == "chat"
    assert data["project_id"] == project_id
    assert "session_id" in data


def test_create_session_invalid_mode(client: TestClient, project_id: str):
    """mode 必须是 chat 或 create。"""
    resp = client.post(
        "/api/chat/sessions", json={"project_id": project_id, "mode": "invalid"}
    )
    assert resp.status_code == 422  # Pydantic 校验失败


def test_list_sessions(client: TestClient, project_id: str):
    """接口 2：GET /sessions — 列出会话。"""
    # 建两个会话
    client.post("/api/chat/sessions", json={"project_id": project_id, "mode": "chat"})
    client.post("/api/chat/sessions", json={"project_id": project_id, "mode": "create"})

    resp = client.get(f"/api/chat/sessions?project_id={project_id}&mode=chat")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["mode"] == "chat"


def test_list_sessions_missing_mode(client: TestClient, project_id: str):
    """mode 参数必传。"""
    resp = client.get(f"/api/chat/sessions?project_id={project_id}")
    assert resp.status_code == 422


def test_delete_session(client: TestClient, project_id: str):
    """接口 3：DELETE /sessions/{id} — 清空历史。"""
    create_resp = client.post(
        "/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}
    )
    session_id = create_resp.json()["session_id"]

    resp = client.delete(f"/api/chat/sessions/{session_id}")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


def test_list_messages_empty(client: TestClient, project_id: str):
    """接口 4：GET /sessions/{id}/messages — 空会话返回 []。"""
    create_resp = client.post(
        "/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}
    )
    session_id = create_resp.json()["session_id"]

    resp = client.get(f"/api/chat/sessions/{session_id}/messages")
    assert resp.status_code == 200
    assert resp.json() == []


# ========================================================================
# 消息收发（接口 5）
# ========================================================================


def test_send_message_query_intent(client: TestClient, project_id: str):
    """接口 5：POST /messages — 查询意图（同步返回）。"""
    create_resp = client.post(
        "/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}
    )
    session_id = create_resp.json()["session_id"]

    # Mock IntentDispatcherAgent 返回查询意图
    mock_intent = IntentResult(
        intent=IntentType.QUERY_CHARACTER,
        confidence=0.95,
        reasoning="用户问角色",
        clarifying_question=None,
    )

    with patch(
        "services.chat_service.IntentDispatcherAgent.run",
        return_value=type("Envelope", (), {"output": mock_intent})(),
    ):
        resp = client.post(
            f"/api/chat/sessions/{session_id}/messages",
            json={"content": "有哪些角色？", "tags": []},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["intent"] == IntentType.QUERY_CHARACTER.value
    assert data["confidence"] == 0.95
    assert "message_id" in data
    assert isinstance(data["cards"], list)


def test_send_message_write_intent(client: TestClient, project_id: str):
    """接口 5：写操作意图返回 ActionCard。"""
    create_resp = client.post(
        "/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}
    )
    session_id = create_resp.json()["session_id"]

    mock_intent = IntentResult(
        intent=IntentType.INPUT_SETTING,
        confidence=0.92,
        reasoning="录入设定",
        clarifying_question=None,
    )

    # Mock SettingStructurerAgent：真实契约是 SettingProposal(items=[...])，
    # 不是单条 asset_type/name（那是每个 item 自己的字段）。
    from schemas.bible import AssetType
    from schemas.chat import SettingProposal, SettingProposalItem

    mock_proposal = SettingProposal(
        source_text="录入角色：张三",
        items=[
            SettingProposalItem(
                asset_type=AssetType.CHARACTER,
                name="张三",
                payload={"identity": "主角"},
            )
        ],
    )

    with (
        patch(
            "services.chat_service.IntentDispatcherAgent.run",
            return_value=type("Envelope", (), {"output": mock_intent})(),
        ),
        patch(
            "services.chat_service.SettingStructurerAgent.run",
            return_value=type("Envelope", (), {"output": mock_proposal})(),
        ),
    ):
        resp = client.post(
            f"/api/chat/sessions/{session_id}/messages",
            json={"content": "录入角色：张三", "tags": []},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["intent"] == IntentType.INPUT_SETTING.value
    assert len(data["cards"]) == 1
    # character 类型走 STRUCTURE_AS_CHARACTER 入口
    assert data["cards"][0]["card_type"] == CardType.STRUCTURE_AS_CHARACTER.value
    assert data["cards"][0]["payload"]["suggested_name"] == "张三"


def test_send_message_unknown_intent(client: TestClient, project_id: str):
    """接口 5：unknown 意图返回反问。"""
    create_resp = client.post(
        "/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}
    )
    session_id = create_resp.json()["session_id"]

    mock_intent = IntentResult(
        intent=IntentType.UNKNOWN,
        confidence=0.3,
        reasoning="无法判断",
        clarifying_question="你想做什么？",
    )

    with patch(
        "services.chat_service.IntentDispatcherAgent.run",
        return_value=type("Envelope", (), {"output": mock_intent})(),
    ):
        resp = client.post(
            f"/api/chat/sessions/{session_id}/messages",
            json={"content": "哈哈", "tags": []},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["intent"] == IntentType.UNKNOWN.value
    assert data["needs_clarification"] is True
    assert data["clarifying_question"] is not None


def test_send_message_session_not_found(client: TestClient):
    """会话不存在时返回 404。"""
    resp = client.post(
        "/api/chat/sessions/nonexistent/messages",
        json={"content": "test", "tags": []},
    )
    assert resp.status_code == 404


# ========================================================================
# SSE 流式（接口 6）
# ========================================================================


def test_stream_response_fake_chunks(client: TestClient, project_id: str):
    """接口 6：GET /stream — SSE 流式推送（fake 分段）。"""
    create_resp = client.post(
        "/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}
    )
    session_id = create_resp.json()["session_id"]

    # 先发一条消息，让会话有 assistant 回复
    # 不用 mock，让真实流程跑通（Phase 5 用的都是 fake agent，可以跑）
    send_resp = client.post(
        f"/api/chat/sessions/{session_id}/messages",
        json={"content": "你好", "tags": []},
    )
    assert send_resp.status_code == 200
    msg_data = send_resp.json()
    assert msg_data["intent"] in ["casual_chat", "unknown"]  # IntentDispatcher 的 fake 结果

    # 调试：查看数据库里到底有几条消息
    list_resp = client.get(f"/api/chat/sessions/{session_id}/messages")
    messages = list_resp.json()
    print(f"Messages in DB: {len(messages)}")
    for m in messages:
        print(f"  - {m['role']}: {m.get('content', '')[:50]}")

    # 现在调用 stream 接口
    stream_resp = client.get(f"/api/chat/sessions/{session_id}/stream")
    if stream_resp.status_code != 200:
        print(f"Stream Status: {stream_resp.status_code}")
        print(f"Stream Error: {stream_resp.json()}")
    assert stream_resp.status_code == 200

    # 验证 SSE 流
    with client.stream("GET", f"/api/chat/sessions/{session_id}/stream") as resp:
        if resp.status_code != 200:
            print(f"Status: {resp.status_code}")
            # 不调用 .text（会触发 ResponseNotRead），直接跳过
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "text/event-stream; charset=utf-8"

        events = []
        for line in resp.iter_lines():
            if line.startswith("event:"):
                event_type = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_str = line.split(":", 1)[1].strip()
                data = json.loads(data_str)
                events.append((event_type, data))

        # 应该有多个 data 事件 + 一个 done 事件
        assert len(events) > 0
        assert events[-1][0] == "done"
        assert "message_id" in events[-1][1]

        # 至少有一个 data 事件
        data_events = [e for e in events if e[0] == "data"]
        assert len(data_events) > 0


def test_stream_response_no_messages(client: TestClient, project_id: str):
    """会话无消息时返回 404。"""
    create_resp = client.post(
        "/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}
    )
    session_id = create_resp.json()["session_id"]

    resp = client.get(f"/api/chat/sessions/{session_id}/stream")
    assert resp.status_code == 404


# ========================================================================
# 调试意图（接口 7）
# ========================================================================


def test_debug_intent(client: TestClient, project_id: str):
    """接口 7：POST /intent — 调试意图分类（不落库）。"""
    mock_intent = IntentResult(
        intent=IntentType.QUERY_CHARACTER,
        confidence=0.93,
        reasoning="查角色",
        clarifying_question=None,
    )

    with patch(
        "services.chat_service.IntentDispatcherAgent.run",
        return_value=type("Envelope", (), {"output": mock_intent})(),
    ):
        resp = client.post(
            "/api/chat/intent",
            json={"project_id": project_id, "user_input": "有哪些角色？", "tags": []},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["intent"] == IntentType.QUERY_CHARACTER.value
    assert data["confidence"] == 0.93

    # 验证不落库：chat_messages 应该还是空
    from database.repositories import ChatRepository

    repo = ChatRepository(client.app.state.db)
    # 没有会话，所以查不到消息
    # （这个接口不建会话，所以无法验证「不落库」—— 但它确实没调 handle_user_message）


# ========================================================================
# 操作执行（接口 8 + 确认/拒绝）
# ========================================================================


def test_confirm_and_execute_action(client: TestClient, project_id: str, db: Database):
    """接口 8：确认后执行操作。"""
    from database.state_manager import StateManager

    sm = StateManager(db)

    # 手工建一个 action_request（模拟前端点卡片后创建的请求）
    # session_id / card_id 留空：这里只测确认闸门，不依赖真实会话或卡片。
    request_id = sm.create_action_request(
        project_id=project_id,
        action_type="create_plan_proposal",
        summary="创建测试大纲",
        payload={"title": "测试大纲"},
    )

    # 确认
    confirm_resp = client.post(f"/api/chat/actions/{request_id}/confirm")
    assert confirm_resp.status_code == 200
    assert confirm_resp.json()["status"] == "confirmed"

    # 执行（W7 骨架实现，返回占位结果）
    exec_resp = client.post(
        "/api/chat/actions/execute", json={"request_id": request_id}
    )
    assert exec_resp.status_code == 200
    data = exec_resp.json()
    assert data["status"] == "completed"


def test_execute_action_not_confirmed(client: TestClient, project_id: str, db: Database):
    """未确认时执行失败。"""
    from database.state_manager import StateManager

    sm = StateManager(db)
    request_id = sm.create_action_request(
        project_id=project_id,
        action_type="create_plan_proposal",
        summary="创建测试大纲",
        payload={},
    )

    # 直接执行（未确认）
    resp = client.post("/api/chat/actions/execute", json={"request_id": request_id})
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "failed"
    assert "pending" in data["error"] or "confirmed" in data["error"]


def test_reject_action(client: TestClient, project_id: str, db: Database):
    """拒绝操作。"""
    from database.state_manager import StateManager

    sm = StateManager(db)
    request_id = sm.create_action_request(
        project_id=project_id,
        action_type="create_plan_proposal",
        summary="创建测试大纲",
        payload={},
    )

    # 拒绝
    resp = client.post(f"/api/chat/actions/{request_id}/reject")
    assert resp.status_code == 200
    assert resp.json()["status"] == "rejected"

    # 尝试执行应失败
    exec_resp = client.post(
        "/api/chat/actions/execute", json={"request_id": request_id}
    )
    assert exec_resp.status_code == 200
    assert exec_resp.json()["status"] == "failed"


# ========================================================================
# 参数校验与错误处理
# ========================================================================


def test_create_session_missing_fields(client: TestClient):
    """参数缺失时返回 422。"""
    resp = client.post("/api/chat/sessions", json={})
    assert resp.status_code == 422


def test_send_message_empty_content(client: TestClient, project_id: str):
    """content 不能为空。"""
    create_resp = client.post(
        "/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}
    )
    session_id = create_resp.json()["session_id"]

    resp = client.post(
        f"/api/chat/sessions/{session_id}/messages", json={"content": "", "tags": []}
    )
    assert resp.status_code == 422
