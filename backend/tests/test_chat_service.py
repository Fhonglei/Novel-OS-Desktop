"""测试 ChatService 主控流程。

规格覆盖：
- 4.1：两种模式的隔离与切换
- 4.5：意图分发 → 路由
- 4.6：卡片装配
- 18.2：对话消息流
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from database.connection import Database
from database.state_manager import StateManager
from schemas.chat import IntentType
from services.chat_service import ChatService
from tests.conftest_db import make_project, make_test_db


@pytest.fixture
def db(tmp_path: Path) -> Database:
    """临时数据库。"""
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def state_mgr(db: Database) -> StateManager:
    """StateManager 实例。"""
    return StateManager(db)


@pytest.fixture
def chat_service(db: Database, state_mgr: StateManager) -> ChatService:
    """ChatService 实例。Agent 调用在各测试里 patch 掉。"""
    return ChatService(db, state_mgr)


@pytest.fixture
def project_with_session(
    db: Database, state_mgr: StateManager
) -> tuple[str, str, str]:
    """创建项目 + chat 会话 + create 会话。

    返回：(project_id, chat_session_id, create_session_id)
    """
    project_id = make_project(db, title="测试项目")

    chat_session_id = state_mgr.create_chat_session(
        project_id=project_id, mode="chat", title="对话模式测试"
    )
    create_session_id = state_mgr.create_chat_session(
        project_id=project_id, mode="create", title="创作模式测试"
    )

    return project_id, chat_session_id, create_session_id


def _mock_intent(
    intent: IntentType,
    *,
    confidence: float = 0.9,
    clarifying_question: str | None = None,
) -> Mock:
    """构造一个 mock 的 AgentEnvelope，output 是 IntentResult 形状。"""
    envelope = Mock()
    result = Mock()
    result.intent = intent
    result.confidence = confidence
    result.needs_clarification = intent is IntentType.UNKNOWN
    result.clarifying_question = clarifying_question
    envelope.output = result
    return envelope


# ============================================================================
# 会话管理
# ============================================================================


def test_create_session(chat_service: ChatService, db: Database) -> None:
    """测试创建会话。"""
    project_id = make_project(db, title="测试项目")

    session_id = chat_service.create_session(
        project_id=project_id, mode="chat", title="测试会话"
    )

    assert session_id is not None

    row = db.query_one(
        "SELECT mode, title FROM chat_sessions WHERE session_id = ?",
        (session_id,),
    )
    assert row is not None
    assert row["mode"] == "chat"
    assert row["title"] == "测试会话"


def test_mode_isolation(
    chat_service: ChatService, project_with_session: tuple[str, str, str]
) -> None:
    """测试两种模式的历史隔离（规格 4.1）。"""
    _, chat_session_id, create_session_id = project_with_session

    chat_service._state.append_chat_message(
        session_id=chat_session_id, role="user", content="chat 模式消息"
    )
    chat_service._state.append_chat_message(
        session_id=create_session_id, role="user", content="create 模式消息"
    )

    chat_messages = chat_service._db.query_all(
        "SELECT content FROM chat_messages WHERE session_id = ? ORDER BY seq",
        (chat_session_id,),
    )
    assert len(chat_messages) == 1
    assert chat_messages[0]["content"] == "chat 模式消息"

    create_messages = chat_service._db.query_all(
        "SELECT content FROM chat_messages WHERE session_id = ? ORDER BY seq",
        (create_session_id,),
    )
    assert len(create_messages) == 1
    assert create_messages[0]["content"] == "create 模式消息"


def test_clear_history_separate(
    chat_service: ChatService, project_with_session: tuple[str, str, str]
) -> None:
    """测试两种模式可分别清空（规格 4.1）。"""
    project_id, chat_session_id, create_session_id = project_with_session

    chat_service._state.append_chat_message(
        session_id=chat_session_id, role="user", content="chat 消息"
    )
    chat_service._state.append_chat_message(
        session_id=create_session_id, role="user", content="create 消息"
    )

    deleted_count = chat_service.clear_history(project_id=project_id, mode="chat")
    assert deleted_count == 1

    chat_messages = chat_service._db.query_all(
        "SELECT * FROM chat_messages WHERE session_id = ?",
        (chat_session_id,),
    )
    assert len(chat_messages) == 0

    create_messages = chat_service._db.query_all(
        "SELECT content FROM chat_messages WHERE session_id = ?",
        (create_session_id,),
    )
    assert len(create_messages) == 1
    assert create_messages[0]["content"] == "create 消息"


# ============================================================================
# 主控流程
# ============================================================================


def test_handle_user_message_saves_to_db(
    chat_service: ChatService, project_with_session: tuple[str, str, str]
) -> None:
    """测试 handle_user_message 保存 user 与 assistant 两条消息。"""
    project_id, chat_session_id, _ = project_with_session

    envelope = _mock_intent(IntentType.CASUAL_CHAT, confidence=0.95)

    with patch.object(chat_service._intent_agent, "run", return_value=envelope):
        response = chat_service.handle_user_message(
            session_id=chat_session_id,
            project_id=project_id,
            user_input="你好",
        )

    assert response["message_id"] is not None
    assert response["intent"] == "casual_chat"
    assert response["confidence"] == 0.95
    assert response["content"]
    assert isinstance(response["cards"], list)
    assert response["needs_clarification"] is False

    messages = chat_service._db.query_all(
        "SELECT role, content, intent FROM chat_messages WHERE session_id = ? ORDER BY seq",
        (chat_session_id,),
    )
    assert len(messages) == 2
    assert messages[0]["role"] == "user"
    assert messages[0]["content"] == "你好"
    assert messages[1]["role"] == "assistant"
    assert messages[1]["intent"] == "casual_chat"


def test_handle_unknown_intent_returns_clarification(
    chat_service: ChatService, project_with_session: tuple[str, str, str]
) -> None:
    """测试 unknown 意图返回反问（规格 4.5）。"""
    project_id, chat_session_id, _ = project_with_session

    question = "您是想查询角色信息，还是要录入新设定？"
    envelope = _mock_intent(
        IntentType.UNKNOWN, confidence=0.3, clarifying_question=question
    )

    with patch.object(chat_service._intent_agent, "run", return_value=envelope):
        response = chat_service.handle_user_message(
            session_id=chat_session_id,
            project_id=project_id,
            user_input="那个谁",
        )

    assert response["needs_clarification"] is True
    assert response["clarifying_question"] == question
    assert question in response["content"]
    assert response["cards"] == []


def test_handle_query_intent_returns_info(
    chat_service: ChatService, project_with_session: tuple[str, str, str]
) -> None:
    """测试只读查询意图走 ChatQueryService。"""
    project_id, chat_session_id, _ = project_with_session

    envelope = _mock_intent(IntentType.QUERY_CHARACTER, confidence=0.92)

    with patch.object(chat_service._intent_agent, "run", return_value=envelope):
        response = chat_service.handle_user_message(
            session_id=chat_session_id,
            project_id=project_id,
            user_input="主角是谁？",
        )

    assert response["needs_clarification"] is False
    assert response["intent"] == "query_character"
    assert response["content"]
    assert isinstance(response["cards"], list)


def test_handle_write_intent_returns_action_card(
    chat_service: ChatService, project_with_session: tuple[str, str, str]
) -> None:
    """测试设定录入意图返回整理卡。"""
    project_id, chat_session_id, _ = project_with_session

    intent_envelope = _mock_intent(IntentType.INPUT_SETTING, confidence=0.88)

    structurer_envelope = Mock()
    proposal = Mock()
    proposal.source_text = "张三是主角，性格刚毅。"
    # 修复：.items 必须是可迭代的列表，包含可序列化的属性
    item_mock = Mock()
    item_mock.name = "张三"
    item_mock.asset_type = Mock()
    item_mock.asset_type.value = "character"
    proposal.items = [item_mock]
    structurer_envelope.output = proposal

    with patch.object(
        chat_service._intent_agent, "run", return_value=intent_envelope
    ), patch.object(
        chat_service._structurer_agent, "run", return_value=structurer_envelope
    ):
        response = chat_service.handle_user_message(
            session_id=chat_session_id,
            project_id=project_id,
            user_input="张三是主角，性格刚毅。",
        )

    assert response["needs_clarification"] is False
    assert len(response["cards"]) == 1

    card = response["cards"][0]
    assert card["card_type"] == "structure_as_character"
    assert card["requires_confirmation"] is True
    assert card["payload"]["suggested_name"] == "张三"


def test_handle_create_plan_proposal(
    chat_service: ChatService, project_with_session: tuple[str, str, str]
) -> None:
    """测试创建 Plan 提案意图。"""
    project_id, chat_session_id, _ = project_with_session

    envelope = _mock_intent(IntentType.CREATE_PLAN_PROPOSAL)

    with patch.object(chat_service._intent_agent, "run", return_value=envelope):
        response = chat_service.handle_user_message(
            session_id=chat_session_id,
            project_id=project_id,
            user_input="把这个讨论结论记下来。",
        )

    assert len(response["cards"]) == 1
    card = response["cards"][0]
    assert card["card_type"] == "save_as_plan"
    assert card["requires_confirmation"] is True


def test_handle_brainstorm_plot(
    chat_service: ChatService, project_with_session: tuple[str, str, str]
) -> None:
    """测试讨论剧情意图。"""
    project_id, chat_session_id, _ = project_with_session

    envelope = _mock_intent(IntentType.BRAINSTORM_PLOT, confidence=0.87)

    with patch.object(chat_service._intent_agent, "run", return_value=envelope):
        response = chat_service.handle_user_message(
            session_id=chat_session_id,
            project_id=project_id,
            user_input="接下来剧情怎么走？",
        )

    assert len(response["cards"]) == 1
    card = response["cards"][0]
    assert card["card_type"] == "generate_plot_options"
    assert card["requires_confirmation"] is True


def test_handle_review_chapter(
    chat_service: ChatService, project_with_session: tuple[str, str, str]
) -> None:
    """测试审校章节意图。"""
    project_id, chat_session_id, _ = project_with_session

    envelope = _mock_intent(IntentType.REVIEW_CHAPTER, confidence=0.91)

    with patch.object(chat_service._intent_agent, "run", return_value=envelope):
        response = chat_service.handle_user_message(
            session_id=chat_session_id,
            project_id=project_id,
            user_input="审校当前章节。",
        )

    assert len(response["cards"]) == 1
    card = response["cards"][0]
    assert card["card_type"] == "review_chapter"
    assert card["requires_confirmation"] is True


def test_handle_polish_selection(
    chat_service: ChatService, project_with_session: tuple[str, str, str]
) -> None:
    """测试润色段落意图。"""
    project_id, chat_session_id, _ = project_with_session

    envelope = _mock_intent(IntentType.POLISH_SELECTION, confidence=0.93)

    with patch.object(chat_service._intent_agent, "run", return_value=envelope):
        response = chat_service.handle_user_message(
            session_id=chat_session_id,
            project_id=project_id,
            user_input="润色这段话。",
        )

    assert len(response["cards"]) == 1
    card = response["cards"][0]
    assert card["card_type"] == "polish_selection"
    assert card["requires_confirmation"] is True


def test_open_chapter_wizard_needs_no_confirmation(
    chat_service: ChatService, project_with_session: tuple[str, str, str]
) -> None:
    """进入章节向导的卡片不触发需确认操作（CARD_TO_ACTION 为 None）。"""
    project_id, chat_session_id, _ = project_with_session

    envelope = _mock_intent(IntentType.START_CHAPTER_CREATION)

    with patch.object(chat_service._intent_agent, "run", return_value=envelope):
        response = chat_service.handle_user_message(
            session_id=chat_session_id,
            project_id=project_id,
            user_input="开始写下一章。",
        )

    assert len(response["cards"]) == 1
    card = response["cards"][0]
    assert card["card_type"] == "open_chapter_wizard"
    assert card["requires_confirmation"] is False


def test_cards_persisted_with_message(
    chat_service: ChatService, project_with_session: tuple[str, str, str]
) -> None:
    """卡片与 assistant 消息同事务落库（规格 4.6）。"""
    project_id, chat_session_id, _ = project_with_session

    envelope = _mock_intent(IntentType.REVIEW_CHAPTER)

    with patch.object(chat_service._intent_agent, "run", return_value=envelope):
        response = chat_service.handle_user_message(
            session_id=chat_session_id,
            project_id=project_id,
            user_input="审校一下。",
        )

    rows = chat_service._db.query_all(
        """
        SELECT card_type, requires_confirmation
        FROM chat_action_cards
        WHERE message_id = ?
        ORDER BY position
        """,
        (response["message_id"],),
    )
    assert len(rows) == 1
    assert rows[0]["card_type"] == "review_chapter"
    assert rows[0]["requires_confirmation"] == 1


def test_message_seq_increments(
    chat_service: ChatService, project_with_session: tuple[str, str, str]
) -> None:
    """测试消息序号正确递增。"""
    project_id, chat_session_id, _ = project_with_session

    envelope = _mock_intent(IntentType.CASUAL_CHAT)

    with patch.object(chat_service._intent_agent, "run", return_value=envelope):
        for i in range(3):
            chat_service.handle_user_message(
                session_id=chat_session_id,
                project_id=project_id,
                user_input=f"消息 {i + 1}",
            )

    messages = chat_service._db.query_all(
        "SELECT seq, role FROM chat_messages WHERE session_id = ? ORDER BY seq",
        (chat_session_id,),
    )
    assert len(messages) == 6
    assert [m["seq"] for m in messages] == [1, 2, 3, 4, 5, 6]
    assert messages[0]["role"] == "user"
    assert messages[1]["role"] == "assistant"
