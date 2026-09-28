"""助手 UI 的行为约束与审批对象一致性；仅使用临时库和脚本模型。"""

from __future__ import annotations

import json
import threading
from unittest.mock import Mock

import pytest

from agents.tool_conversation import RoundResult
from api.chat_router import AgenticMessageRequest
from database.repositories import ChatRepository
from database.state_manager import CanonWriteError, StateManager
from schemas.chat_tools import ToolLoopStop, ToolName
from services.chat_action_service import ChatActionService
from services.chat_service import ChatRequestError, ChatService, ChatServiceError
from services.chat_tool_loop import ChatToolLoop
from services.chat_turn_control import ChatTurnControl
from tests.conftest_db import make_asset, make_chapter, make_project, make_test_db, make_volume
from tests.test_chat_tool_loop import ScriptedAgent, call, make_executor


PROPOSE = {
    "items": [{
        "asset_type": "character", "name": "林舟",
        "content": "一位守着旧港口灯塔的青年，记得每一艘失踪的船。",
        "rationale": "作者指定主角守灯塔，失踪船只为讨论中的补充。",
    }],
}


@pytest.fixture
def records(tmp_path):
    db = make_test_db(tmp_path)
    state = StateManager(db)
    project = make_project(db)
    volume = make_volume(db, project)
    chapter = make_chapter(db, project, volume, content="已保存的段落。")
    session = state.create_chat_session(project_id=project, mode="chat")
    yield db, state, project, chapter, session
    db.close()


def test_agentic_request_keeps_focus_and_validates_span():
    request = AgenticMessageRequest(
        content="检查选区", tags=["港口"], requested_action="answer", chapter_id="chapter",
        span_start=0, span_end=5, selection_text="尚未保存的段落", turn_id="test-turn",
    )
    assert request.tags == ["港口"]
    assert request.requested_action == "answer"
    assert request.selection_text == "尚未保存的段落"
    with pytest.raises(ValueError, match="同时"):
        AgenticMessageRequest(content="检查选区", span_start=0)


def test_answer_only_never_executes_write_tool():
    executor = Mock(wraps=make_executor())
    agent = ScriptedAgent([
        RoundResult(text="", tool_calls=[call(ToolName.PROPOSE_SETTINGS, PROPOSE)]),
        RoundResult(text="只讨论这个人物的动机。"),
    ])
    result = ChatToolLoop(agent=agent, executor=executor, allow_write_tools=False).run(
        project_id="project", system_prompt="测试", messages=[],
    )
    assert result.stop == ToolLoopStop.ANSWERED
    assert result.cards == []
    assert result.tools_used == []
    executor.execute.assert_not_called()
    assert "只回答" in agent.calls[1]["messages"][-1]["content"]


def test_collaboration_can_still_propose_settings():
    agent = ScriptedAgent([RoundResult(text="", tool_calls=[call(ToolName.PROPOSE_SETTINGS, PROPOSE)])])
    result = ChatToolLoop(agent=agent, executor=make_executor(), allow_write_tools=True).run(
        project_id="project", system_prompt="测试", messages=[],
    )
    assert result.stop == ToolLoopStop.AWAITING_CONFIRMATION
    assert result.cards[0]["payload"]["items"][0]["name"] == "林舟"


def test_stop_after_model_call_prevents_tool_and_new_reply():
    cancelled = threading.Event()
    agent = ScriptedAgent([])

    def respond(**_kwargs):
        cancelled.set()
        return RoundResult(text="", tool_calls=[call(ToolName.PROPOSE_SETTINGS, PROPOSE)])

    agent.call_round = respond
    executor = Mock(wraps=make_executor())
    result = ChatToolLoop(agent=agent, executor=executor, is_cancelled=cancelled.is_set).run(
        project_id="project", system_prompt="测试", messages=[],
    )
    assert result.stop == ToolLoopStop.CANCELLED
    assert result.rounds == 1
    assert result.cards == []
    executor.execute.assert_not_called()


def test_cancel_can_arrive_before_request_and_is_scoped_to_session():
    control = ChatTurnControl()
    assert control.request_cancel("session-a", "turn-a") == "cancelling"
    turn = control.begin("session-a", "turn-a")
    assert turn.cancel.is_set()
    with pytest.raises(ValueError, match="不属于"):
        control.request_cancel("session-b", "turn-a")
    control.finish("turn-a")
    assert control.request_cancel("session-a", "turn-a") == "completed"


def test_selection_and_references_reach_actual_model_context(records):
    db, state, project, chapter, session = records
    asset = make_asset(db, project, name="林舟", payload={"identity": "守灯人"}, status="canon")
    agent = ScriptedAgent([RoundResult(text="按选区讨论。")])
    agent.render_system_prompt = Mock(return_value="角色规则")
    factory = Mock()
    factory.build_tool_conversation.return_value = agent
    service = ChatService(db, state, agent_factory=factory)
    real_call = agent.call_round
    agent.call_round = Mock(side_effect=real_call)

    service.handle_user_message_with_tools(
        session_id=session, project_id=project, user_input="检查选区",
        tags=[f"asset_id:{asset}", "灯塔"], requested_action="answer",
        chapter_id=chapter, span=(0, 4), selection_text="这是尚未保存的选区。",
    )
    prompt = agent.call_round.call_args.kwargs["system_prompt"]
    assert "这是尚未保存的选区。" in prompt
    assert "守灯人" in prompt
    assert "只回答" in prompt
    assert chapter in prompt
    assert db.query_scalar("SELECT COUNT(*) FROM chat_action_requests") == 0


def test_cross_project_selection_is_rejected_before_model_call(records):
    db, state, project, chapter, session = records
    other = make_project(db, title="另一作品")
    factory = Mock()
    service = ChatService(db, state, agent_factory=factory)
    with pytest.raises(ChatRequestError, match="不属于"):
        service.handle_user_message_with_tools(
            session_id=session, project_id=other, user_input="检查选区", chapter_id=chapter,
        )
    factory.build_tool_conversation.assert_not_called()


def test_service_cancel_does_not_persist_new_proposals(records):
    db, state, project, chapter, session = records
    cancelled = threading.Event()
    agent = ScriptedAgent([])
    agent.render_system_prompt = Mock(return_value="测试")

    def respond(**_kwargs):
        cancelled.set()
        return RoundResult(text="", tool_calls=[call(ToolName.PROPOSE_SETTINGS, PROPOSE)])

    agent.call_round = respond
    factory = Mock()
    factory.build_tool_conversation.return_value = agent
    result = ChatService(db, state, agent_factory=factory).handle_user_message_with_tools(
        session_id=session, project_id=project, user_input="准备人物设定", requested_action="prose",
        is_cancelled=cancelled.is_set,
    )
    assert result["stop_reason"] == "cancelled"
    assert db.query_scalar("SELECT COUNT(*) FROM chat_action_requests") == 0
    assert db.query_scalar("SELECT COUNT(*) FROM chat_messages WHERE role='assistant'") == 0


def test_edit_is_pending_only_and_updates_card_and_execution_payload(records):
    db, state, project, chapter, session = records
    cards = [{
        "card_type": "save_as_candidate", "title": "创建林舟设定", "requires_confirmation": True,
        "payload": PROPOSE,
    }]
    message = state.append_chat_message(session_id=session, role="assistant", content="请核对", cards=cards)
    request_id = cards[0]["request_id"]
    service = ChatService(db, state)
    updated = [{**PROPOSE["items"][0], "content": "守灯人林舟一直在寻找十年前失踪的妹妹。"}]
    service.edit_pending_action(request_id, {"items": updated})
    repo = ChatRepository(db)
    assert repo.list_cards(message)[0]["items"] == updated
    assert json.loads(repo.get_action_request(request_id)["payload"])["items"] == updated
    assert db.query_scalar("SELECT COUNT(*) FROM bible_assets") == 0
    state.confirm_action_request(request_id)
    with pytest.raises(ChatServiceError, match="已经批准"):
        service.edit_pending_action(request_id, {"items": updated})
    with pytest.raises(CanonWriteError, match="已被处理"):
        state.update_pending_chat_action(request_id, payload={"items": updated})


def test_structured_proposal_fields_survive_approval(records):
    db, state, project, chapter, session = records
    cards = [{
        "card_type": "structure_as_character", "title": "人物设定：林舟", "requires_confirmation": True,
        "payload": {"asset_type": "character", "name": "林舟", "source_text": "作者原话",
                    "proposed_fields": {"identity": "守灯人"}},
    }]
    state.append_chat_message(session_id=session, role="assistant", content="请核对", cards=cards)
    state.confirm_action_request(cards[0]["request_id"])
    result = ChatActionService(db, state).execute_action(cards[0]["request_id"])
    row = db.query_one("SELECT asset_type, name, payload, status FROM bible_assets WHERE asset_id=?", (result["result_ref"],))
    assert row["asset_type"] == "character"
    assert row["name"] == "林舟"
    assert json.loads(row["payload"])["identity"] == "守灯人"
    assert row["status"] == "candidate"
