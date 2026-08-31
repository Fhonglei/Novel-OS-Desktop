from pathlib import Path

import pytest

from database.connection import Database
from database.repositories import BibleRepository, ChapterRepository, FactRepository, LorebookRepository, ProjectRepository
from database.state_manager import StateManager
from services.chat_action_service import ChatActionService
from services.chat_query_service import ChatQueryService
from tests.conftest_db import make_chapter, make_project, make_test_db, make_volume


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def state(db: Database) -> StateManager:
    return StateManager(db)


@pytest.fixture
def project_id(db: Database) -> str:
    project_id = make_project(db, title="查询缺口测试")
    volume_id = make_volume(db, project_id, number=1, title="第一卷")
    make_chapter(
        db, project_id, volume_id, number=1, title="第一章",
        content="林烬推开青云峰的石门，黑焰印记再次发烫。",
        status="committed",
    )
    return project_id


@pytest.fixture
def query(db: Database) -> ChatQueryService:
    return ChatQueryService(
        ProjectRepository(db), BibleRepository(db), ChapterRepository(db),
        FactRepository(db), LorebookRepository(db),
    )


def test_fulltext_three_character_match_and_two_character_like(query, project_id):
    match = query.query_fulltext(project_id, "黑焰印")
    assert match["strategy"] == "match"
    assert match["hits"]
    like = query.query_fulltext(project_id, "黑焰")
    assert like["strategy"] == "like"
    assert like["hits"]


@pytest.mark.parametrize("keyword", ["", "   ", "！？！？"])
def test_invalid_fulltext_query_returns_structured_chinese_message(query, project_id, keyword):
    result = query.query_fulltext(project_id, keyword)
    assert result["available"] is False
    assert result["kind"] == "invalid_query"
    assert isinstance(result["reason"], str) and result["reason"]


def test_fulltext_no_result_is_explicit(query, project_id):
    result = query.query_fulltext(project_id, "不存在的三字词")
    assert result["available"] is False
    assert result["kind"] == "no_result"
    assert "没有找到" in result["reason"]


def test_foreshadow_isolated_from_narrative_line(query, state, project_id):
    state.create_asset(project_id=project_id, asset_type="foreshadow", name="黑焰伏笔", payload={"hint_description": "黑焰会揭示血脉"}, status="candidate")
    state.create_asset(project_id=project_id, asset_type="narrative_line", name="主线", payload={"line_type": "main"}, status="candidate")
    result = query.query_foreshadows(project_id)
    assert [item["name"] for item in result["foreshadows"]] == ["黑焰伏笔"]


def test_lorebook_query(query, state, project_id):
    state.create_lorebook_entry(project_id=project_id, title="青云峰规则", content="夜间不得入峰", tags=["规则"])
    result = query.query_lorebook(project_id, keyword="青云")
    assert result["lorebook_entries"][0]["title"] == "青云峰规则"


def _capture_responder(service):
    """把回复 Agent 换成记录器，返回 (调用参数列表, 假信封工厂)。

    这几条测试关心的是**路由**：哪个意图查了哪个服务、查到的东西有没有
    交到回复 Agent 手上。回复文本本身由模型生成，断言它等于某个字符串
    就等于把模型输出写死 —— 迁移 019 之前那些断言之所以成立，
    正是因为当时的回复是模板。
    """
    from unittest.mock import Mock

    calls: list[dict] = []

    def fake_run(**kwargs):
        calls.append(kwargs)
        envelope = Mock()
        output = Mock()
        output.reply = "（模型回复）"
        output.grounded_in = []
        output.answered_from_data = False
        envelope.output = output
        return envelope

    service._responder_agent.run = fake_run
    return calls


def test_chat_setting_query_uses_story_bible_lorebook(db, state, project_id):
    from schemas.chat import IntentType
    from services.chat_service import ChatService

    state.create_lorebook_entry(project_id=project_id, title="门规", content="弟子须先报备")
    service = ChatService(db, state)
    calls = _capture_responder(service)
    intent = type("Intent", (), {"intent": IntentType.ASK_SETTING})()
    response = service._handle_query(project_id, intent, "门规")

    assert response["content"] == "（模型回复）"
    # 关键断言：查到的那条 Lorebook 真的喂给了回复 Agent。
    # 喂不进去，模型就只能凭空作答——那正是「不许编」要防的情况。
    assert len(calls) == 1
    assert "门规" in calls[0]["retrieved_data"]
    assert "弟子须先报备" in calls[0]["retrieved_data"]


def test_chat_routes_foreshadow_and_timeline_to_correct_services(db, state, project_id):
    from schemas.chat import IntentType
    from services.chat_service import ChatService

    service = ChatService(db, state)
    calls = _capture_responder(service)
    service._query_service.query_foreshadows = lambda _: {"summary": "伏笔路由正确"}
    service._query_service.query_timeline = lambda _: {"summary": "时间线路由正确"}
    foreshadow = type("Intent", (), {"intent": IntentType.QUERY_FORESHADOW})()
    timeline = type("Intent", (), {"intent": IntentType.QUERY_TIMELINE})()

    service._handle_query(project_id, foreshadow, "伏笔")
    service._handle_query(project_id, timeline, "时间线")

    # 路由正确的证据是各自的查询结果进了对应那一次调用的 retrieved_data。
    assert len(calls) == 2
    assert "伏笔路由正确" in calls[0]["retrieved_data"]
    assert "时间线路由正确" in calls[1]["retrieved_data"]

def test_timeline_uses_timeline_event_not_truth_events(query, state, project_id):
    state.create_asset(project_id=project_id, asset_type="timeline_event", name="宗门大比", payload={"description": "宗门大比开始", "timeline_position": 2}, status="candidate")
    result = query.query_timeline(project_id)
    assert result["timeline_events"][0]["name"] == "宗门大比"


def _request(state, project_id, action_type, payload):
    request_id = state.create_action_request(project_id=project_id, action_type=action_type, summary="测试提案", payload=payload)
    return request_id


def test_confirmed_plan_and_candidate_write_with_layers(db, state, project_id):
    service = ChatActionService(db, state)
    plan_id = _request(state, project_id, "create_plan_proposal", {"content": "下一章安排", "suggested_name": "下一章计划"})
    candidate_id = _request(state, project_id, "create_candidate_proposal", {"asset_type": "character", "name": "角色A", "payload": {"identity": "待确认角色"}})
    state.confirm_action_request(plan_id)
    state.confirm_action_request(candidate_id)
    assert service.execute_action(plan_id)["success"] is True
    assert service.execute_action(candidate_id)["success"] is True
    rows = db.query_all("SELECT asset_id, status FROM bible_assets WHERE asset_id IN (?, ?)", (plan_id, candidate_id))
    # result_ref 是由执行器生成的新资产 ID，不是 action request ID。
    assert {row["status"] for row in rows} == set()
    refs = [db.query_one("SELECT result_ref FROM chat_action_requests WHERE request_id = ?", (rid,))["result_ref"] for rid in (plan_id, candidate_id)]
    assert db.query_one("SELECT status FROM bible_assets WHERE asset_id = ?", (refs[0],))["status"] == "plan"
    assert db.query_one("SELECT status FROM bible_assets WHERE asset_id = ?", (refs[1],))["status"] == "candidate"


def test_pending_and_canon_target_are_rejected(db, state, project_id):
    service = ChatActionService(db, state)
    pending = _request(state, project_id, "create_plan_proposal", {"content": "未确认"})
    with pytest.raises(Exception, match="尚未确认"):
        service.execute_action(pending)
    canon_request = _request(state, project_id, "create_candidate_proposal", {"asset_type": "term", "name": "术语", "payload": {"definition": "定义"}, "status": "canon"})
    state.confirm_action_request(canon_request)
    result = service.execute_action(canon_request)
    assert result["success"] is True
    ref = db.query_one("SELECT result_ref FROM chat_action_requests WHERE request_id = ?", (canon_request,))["result_ref"]
    assert db.query_one("SELECT status FROM bible_assets WHERE asset_id = ?", (ref,))["status"] == "candidate"
