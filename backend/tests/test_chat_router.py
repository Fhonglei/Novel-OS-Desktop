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
        def __init__(self) -> None:
            #: 流式路径写进来的审计信封。实例属性而不是类属性 ——
            #: 类属性会在同一个类的多个实例之间共享，那种串场在测试里
            #: 表现为「上一条用例的记录出现在这一条里」。
            self.recorded: list = []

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

        def run_responder(self, **kwargs):
            """对话回复 Agent（迁移 019）。

            只读意图的回复现在由它生成，不再是模板字符串 ——
            所以这个 Fake 工厂缺了它，凡是走只读意图的路由测试都会
            拿到 `AttributeError` 而不是回复。
            """
            from agents.conversation_responder import ConversationResponderAgent
            provider = FakeProvider(FakeProviderConfig(structured_response={
                "reply": "这是测试回复。",
                "grounded_in": [],
                "answered_from_data": False,
            }))
            return ConversationResponderAgent(provider, model_id="fake/test-model").run(**kwargs)

        def build_responder(self):
            """流式路径要的是「造好交给我自己驱动」（见 `ChatAgentFactory`）。

            `supports_streaming=True`：真实工厂这一位来自用户在模型配置里
            勾的选项。这里给 True 才能覆盖真正的流式分支；False 分支由
            `test_stream_falls_back_when_model_has_no_streaming` 单独覆盖。
            """
            from agents.conversation_responder import ConversationResponderAgent
            from services.chat_agent_factory import ResponderBuild
            provider = FakeProvider(FakeProviderConfig(structured_response={
                "reply": "这是流式测试回复。",
                "grounded_in": [],
                "answered_from_data": False,
            }))
            return ResponderBuild(
                agent=ConversationResponderAgent(provider, model_id="fake/test-model"),
                supports_streaming=True,
            )

        def record(self, envelope):
            """流式路径流完之后自己写审计。这里记下来供断言检查。"""
            self.recorded.append(envelope)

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
    # 顶层：见 `ChatService._contract_shaped_cards`。
    assert data["cards"][0]["suggested_name"] == "张三"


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


def _read_sse(resp) -> list[tuple[str, dict]]:
    """把 SSE 响应读成 (事件名, 数据) 列表。

    不能按 `line.split(":", 1)` 之后就完事 —— 数据里的 JSON 自带冒号，
    所以只取第一个冒号之后的全部内容。
    """
    events: list[tuple[str, dict]] = []
    event_type = ""
    for line in resp.iter_lines():
        if line.startswith("event:"):
            event_type = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            events.append((event_type, json.loads(line.split(":", 1)[1].strip())))
    return events


def test_stream_response_emits_real_deltas(client: TestClient, project_id: str):
    """接口 6：POST /stream —— 真实流式，逐段推送模型的增量输出。

    这一条替代了原先的 `test_stream_response_fake_chunks`。原实现是
    `GET /stream` 重播**已经落库**的最后一条 assistant 消息，按空格切片；
    中文没有空格，所以它连「假装分段」都没做到，`content.split()` 只得到
    一整块。同时那个重播正是审计 P0-1（每条回复渲染两次）的根因。
    """
    create_resp = client.post(
        "/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}
    )
    session_id = create_resp.json()["session_id"]

    with client.stream(
        "POST",
        f"/api/chat/sessions/{session_id}/stream",
        json={"content": "你好", "tags": []},
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "text/event-stream; charset=utf-8"
        events = _read_sse(resp)

    kinds = [kind for kind, _ in events]
    assert "error" not in kinds, f"流式失败：{events}"

    deltas = [payload["text"] for kind, payload in events if kind == "delta"]
    #: 真分段的证据：Fake Provider 按 `stream_chunk_size` 切，
    #: 所以这里必须**多于一段**。只有一段说明退回了「整段推一次」。
    assert len(deltas) > 1, f"没有真正分段：{deltas}"
    assert "".join(deltas) == "这是流式测试回复。"

    assert kinds[-1] == "done"
    done = events[-1][1]
    assert done["content"] == "这是流式测试回复。"
    assert done["message_id"]

    #: 落库发生在流的末尾：done 之后历史里才有这条回复。
    messages = client.get(f"/api/chat/sessions/{session_id}/messages").json()
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[-1]["content"] == "这是流式测试回复。"


def test_stream_records_usage_for_the_streaming_call(
    client: TestClient, project_id: str
):
    """流式调用也要写 `agent_runs`，且 tokens 不能是 0（规格 3.6）。

    usage 只在最后一个 chunk 上，而那个 chunk 通常没有文本 —— 顺手只取文本
    就会把它丢掉，于是流式调用的成本恒为 0：用得越多，账面越便宜。
    """
    create_resp = client.post(
        "/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}
    )
    session_id = create_resp.json()["session_id"]

    with client.stream(
        "POST",
        f"/api/chat/sessions/{session_id}/stream",
        json={"content": "你好", "tags": []},
    ) as resp:
        events = _read_sse(resp)

    assert events[-1][0] == "done"
    recorded = client.app.state.chat_agent_factory.recorded
    assert len(recorded) == 1
    assert recorded[0].status.value == "ok"
    assert recorded[0].tokens_out > 0, "流式 usage 没被记下来"


def test_stream_response_unknown_session(client: TestClient, project_id: str):
    """会话不存在时返回 404，而不是开一条流再在里面报错。"""
    resp = client.post(
        "/api/chat/sessions/nonexistent/stream",
        json={"content": "你好", "tags": []},
    )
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
        payload={"suggested_name": "测试大纲", "content": "主角在渡口发现一封被退回的信。"},
    )

    # 确认
    confirm_resp = client.post(f"/api/chat/actions/{request_id}/confirm")
    assert confirm_resp.status_code == 200
    assert confirm_resp.json()["status"] == "confirmed"

    # 执行真实可落库的 Plan 提案，确认回执与保存内容一致。
    exec_resp = client.post(
        "/api/chat/actions/execute", json={"request_id": request_id}
    )
    assert exec_resp.status_code == 200
    data = exec_resp.json()
    assert data["status"] == "completed"
    saved = db.query_one("SELECT name, status, payload FROM bible_assets WHERE asset_id = ?", (data["result"]["result_ref"],))
    assert saved["name"] == "测试大纲"
    assert saved["status"] == "plan"
    assert json.loads(saved["payload"])["content"] == "主角在渡口发现一封被退回的信。"


def test_execute_invalid_plan_reports_failure(client: TestClient, project_id: str, db: Database):
    """已确认仍可能因内容不完整而执行失败，接口必须如实回报。"""
    from database.state_manager import StateManager

    sm = StateManager(db)
    request_id = sm.create_action_request(
        project_id=project_id, action_type="create_plan_proposal",
        summary="缺少正文的大纲", payload={"suggested_name": "空提案"},
    )
    assert client.post(f"/api/chat/actions/{request_id}/confirm").status_code == 200
    response = client.post("/api/chat/actions/execute", json={"request_id": request_id})
    assert response.status_code == 200
    assert response.json()["status"] == "failed"
    assert "内容不能为空" in response.json()["error"]
    assert db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE name = '空提案'") == 0
    assert db.query_scalar("SELECT status FROM chat_action_requests WHERE request_id = ?", (request_id,)) == "confirmed"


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


# ========================================================================
# 界面档位不得混进检索标签
# ========================================================================


def test_action_tag_does_not_reach_lorebook_search(
    client: TestClient, project_id: str, monkeypatch
):
    """旧前端发来的 `intent:prose` 要被识别成档位，不能当检索标签。

    `tags` 的去向是 `build_for_chat` → `find_by_tags`，那是按标签检索设定条目。
    界面控件的值混在里面，现在没造成错检索只是因为碰巧没有 Lorebook 条目叫
    `intent:prose` —— 「碰巧没撞上」不是设计，用户自己建一个同名标签就撞上了。
    """
    create_resp = client.post(
        "/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}
    )
    session_id = create_resp.json()["session_id"]

    #: `ChatService` 每次请求现构（见 `_chat_service`），所以 `app.state` 上
    #: 没有实例可打补丁 —— 打在类上，这一请求里造出来的那个实例才会被套住。
    from services.context_builder import ContextBuilder

    seen: list[list[str]] = []
    original = ContextBuilder.build_for_chat

    def spy(self, *, tags=None, **kwargs):
        seen.append(list(tags or []))
        return original(self, tags=tags, **kwargs)

    monkeypatch.setattr(ContextBuilder, "build_for_chat", spy)

    resp = client.post(
        f"/api/chat/sessions/{session_id}/messages",
        json={"content": "接着往下写", "tags": ["intent:prose", "势力甲"]},
    )

    assert resp.status_code == 200
    assert seen[0] == ["势力甲"]


def test_requested_action_field_is_accepted(client: TestClient, project_id: str):
    """新前端改发字段，两个合法值都要收。"""
    create_resp = client.post(
        "/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}
    )
    session_id = create_resp.json()["session_id"]

    for action in ("answer", "prose"):
        resp = client.post(
            f"/api/chat/sessions/{session_id}/messages",
            json={"content": "接着往下写", "tags": [], "requested_action": action},
        )
        assert resp.status_code == 200, action


def test_unknown_requested_action_is_rejected(client: TestClient, project_id: str):
    """档位只有两档。收下第三个值意味着后面某处要替它兜底，而那处不存在。"""
    create_resp = client.post(
        "/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}
    )
    session_id = create_resp.json()["session_id"]

    resp = client.post(
        f"/api/chat/sessions/{session_id}/messages",
        json={"content": "写", "tags": [], "requested_action": "写正文"},
    )
    assert resp.status_code == 422


# ========================================================================
# 把 AI 回复整理成设定（POST /messages/{id}/structure）
# ========================================================================


def _session_with_assistant_reply(client: TestClient, project_id: str) -> tuple[str, str]:
    """造一个会话并让它产出一条 assistant 回复。返回 `(会话 id, 回复 id)`。

    走真实的 POST messages 而不是直接往库里插行：这条链的价值就在于
    「AI 说的那段能不能存下来」，用手写行绕过发送路径就等于不验它。
    """
    create_resp = client.post(
        "/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}
    )
    session_id = create_resp.json()["session_id"]

    send_resp = client.post(
        f"/api/chat/sessions/{session_id}/messages",
        json={"content": "帮我想一个反派的来历", "tags": []},
    )
    assert send_resp.status_code == 200
    return session_id, send_resp.json()["message_id"]


def test_structure_message_turns_ai_reply_into_proposal_cards(
    client: TestClient, project_id: str
):
    """正常路径：AI 回复 → 待确认的整理卡。

    这条路径此前**根本到不了**：服务层写完了但没有任何 router 暴露它，
    前端也就无从调用。
    """
    _, message_id = _session_with_assistant_reply(client, project_id)

    resp = client.post(f"/api/chat/messages/{message_id}/structure")
    assert resp.status_code == 200
    data = resp.json()

    # 产物是一条新消息，不是就地改写原回复——原回复是历史，改它等于篡改记录
    assert data["message_id"] != message_id
    assert data["cards"], "整理出的设定必须落在卡片上，只给一段文字用户无法确认"
    assert "测试角色" in data["content"]

    card = data["cards"][0]
    assert card["requires_confirmation"] is True, "整理结果必须等用户拍板"
    assert isinstance(card.get("request_id"), str) and card["request_id"], (
        "没有 request_id 的卡在前端是死钮（点了没反应）"
    )


def test_structure_message_cards_are_contract_shaped(
    client: TestClient, project_id: str
):
    """卡片参数必须在顶层，且不带 `payload`。

    第四条出口。前三条（非流式发送、流式 done 帧、历史读取）的形状漂移
    已经由 `test_seam_guards.py` 与 `test_chat_service.py` 钉住；这条新加的
    路径同样返回卡片，漏掉展开就又是「刚整理出来的卡能点、刷新后变死钮」。
    """
    _, message_id = _session_with_assistant_reply(client, project_id)

    resp = client.post(f"/api/chat/messages/{message_id}/structure")
    assert resp.status_code == 200
    cards = resp.json()["cards"]
    assert cards

    for card in cards:
        assert "payload" not in card, (
            "契约里没有 payload 字段，参数一律顶层"
            "（见 ChatService._contract_shaped_cards）"
        )
        # 整理卡的三个参数在契约里都是顶层字段
        assert card["source_text"], "缺 source_text，确认后无从整理"
        assert card["target_asset_type"]
        assert card["suggested_name"]


def test_structure_message_rejects_user_message(client: TestClient, project_id: str):
    """只能整理 AI 的回复。

    用户自己的话已经有通路（说出来就会被判成 `input_setting`），
    给它再开一条等价路径只会多一处要维护的语义。
    """
    create_resp = client.post(
        "/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}
    )
    session_id = create_resp.json()["session_id"]
    client.post(
        f"/api/chat/sessions/{session_id}/messages",
        json={"content": "这是我自己说的话", "tags": []},
    )

    messages = client.get(f"/api/chat/sessions/{session_id}/messages").json()
    user_msg = next(m for m in messages if m["role"] == "user")

    resp = client.post(f"/api/chat/messages/{user_msg['message_id']}/structure")
    assert resp.status_code == 400
    # 文案要告诉用户「可以怎么做」，不能只说不行（规格 23.1）
    assert "发出来" in resp.json()["detail"]


def test_structure_message_unknown_id_is_400_not_500(client: TestClient):
    """消息不存在时给 4xx 与中文说明。

    这条曾经会抛 `NameError: ChatServiceError`——异常类只有 raise 没有定义，
    于是四条错误分支全部炸成 500，用户看到的是「内部错误」而不是原因。
    """
    resp = client.post("/api/chat/messages/msg-does-not-exist/structure")
    assert resp.status_code == 400
    assert "不存在" in resp.json()["detail"]


def test_structure_message_result_survives_reload(client: TestClient, project_id: str):
    """整理产物必须能从历史里原样读回来。

    这一条是形状缝隙的真正判据：只断言响应体的话，「刷新后变死钮」照样
    能溜过去——历史读取是另一条出口（`ChatRepository.list_cards`）。
    """
    session_id, message_id = _session_with_assistant_reply(client, project_id)
    posted = client.post(f"/api/chat/messages/{message_id}/structure").json()

    messages = client.get(f"/api/chat/sessions/{session_id}/messages").json()
    reloaded = next(m for m in messages if m["message_id"] == posted["message_id"])

    assert len(reloaded["cards"]) == len(posted["cards"])
    for from_history, from_post in zip(reloaded["cards"], posted["cards"], strict=True):
        assert "payload" not in from_history
        assert from_history["source_text"] == from_post["source_text"]
        assert from_history["target_asset_type"] == from_post["target_asset_type"]
        assert from_history["request_id"] == from_post["request_id"]


def test_send_message_reports_the_real_failure_when_the_intent_call_fails(client: TestClient, project_id: str):
    """模型这次调用失败：给 502 与中文原因，不是英文 500。

    此前信封里写着真实原因（超时、限流、上游 5xx），服务层却只抛
    `ValueError("Intent Agent 返回了空结果")`，路由不认识，用户看到
    `Internal Server Error`（真实模型长跑里撞到的）。
    """
    session_id = client.post(
        "/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}
    ).json()["session_id"]
    failed = type("Envelope", (), {
        "output": None, "error_type": "timeout", "error_detail": "上游 60 秒内没有响应。",
    })()

    with patch("services.chat_service.IntentDispatcherAgent.run", return_value=failed), \
            patch.object(client.app.state.chat_agent_factory, "run_intent", return_value=failed):
        response = client.post(
            f"/api/chat/sessions/{session_id}/messages", json={"content": "你好"}
        )

    assert response.status_code == 502
    detail = response.json()["detail"]
    detail = detail.get("message", detail) if isinstance(detail, dict) else detail
    assert "意图识别" in detail and "上游 60 秒内没有响应" in detail
    assert "重发" in detail
