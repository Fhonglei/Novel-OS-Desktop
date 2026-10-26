"""共享技能必须进入实际请求，且禁用后不影响下一次调用。"""
import json
from types import SimpleNamespace
import pytest
import agent_customizations as custom
from agents.intent_dispatcher import IntentDispatcherAgent
from providers.base import CompletionResponse, TokenUsage


@pytest.fixture(autouse=True)
def isolated_configuration(tmp_path, monkeypatch):
    monkeypatch.setattr(custom, "PROMPTS_ROOT", tmp_path)


def test_actual_agent_request_and_audit_use_configuration():
    skill = custom.save_skill(custom.Skill(name="核对目标", content="先核对目标，再判断意图。", keywords=["救援"]))
    custom.set_configuration("intent_dispatcher", custom.Instructions(
        instructions="特别注意救援任务。", skills=[custom.Binding(skill_id=skill["skill_id"], mode="auto")]))
    requests = []
    async def complete(request):
        requests.append(request)
        return CompletionResponse(model_name="test-wire", text=json.dumps({"intent": "casual_chat", "confidence": 1}), usage=TokenUsage(30, 5))
    agent = IntentDispatcherAgent(SimpleNamespace(complete=complete), model_id="fake/test-wire")
    result = agent.run("救援情节如何安排")
    assert result.status.value == "ok"
    prompt = requests[0].messages[0]["content"]
    assert "特别注意救援任务" in prompt
    assert "先核对目标，再判断意图" in prompt
    assert "+cfg:" in result.prompt_version
    version = result.prompt_version
    custom.set_configuration("intent_dispatcher", custom.Instructions())
    next_result = agent.run("救援情节如何安排")
    assert "先核对目标，再判断意图" not in requests[-1].messages[0]["content"]
    assert "+cfg:" not in next_result.prompt_version
    assert result.prompt_version == version


@pytest.mark.parametrize("mode,query,expected", [("always", "天气", True), ("auto", "救援", True), ("auto", "天气", False), ("disabled", "救援", False)])
def test_skill_binding_modes(mode, query, expected):
    skill = custom.save_skill(custom.Skill(name="资料核对", content="检查资料出处。", keywords=["救援"]))
    custom.set_configuration("conversation_responder", custom.Instructions(skills=[custom.Binding(skill_id=skill["skill_id"], mode=mode)]))
    rendered = custom.render_customization("conversation_responder", {"user_message": query})
    assert ("检查资料出处" in rendered) is expected


def test_unknown_skill_cannot_be_bound():
    with pytest.raises(ValueError, match="不存在"):
        custom.set_configuration("prose_writer", custom.Instructions(skills=[custom.Binding(skill_id="0" * 32)]))


def test_shared_skill_is_reused_by_two_roles():
    skill = custom.save_skill(custom.Skill(name="核对", content="检查原文出处。"))
    for role in ("prose_writer", "conversation_responder"):
        custom.set_configuration(role, custom.Instructions(skills=[custom.Binding(skill_id=skill["skill_id"], mode="always")]))
        assert "检查原文出处" in custom.render_customization(role, {})
    assert len(custom.read_config()["skills"]) == 1


def test_edit_shared_skill_preserves_bindings_and_updates_execution():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.agent_customizations_router import build_agent_customizations_router
    skill = custom.save_skill(custom.Skill(name="核对", content="旧内容"))
    roles = ("prose_writer", "conversation_responder")
    for role in roles:
        custom.set_configuration(role, custom.Instructions(skills=[custom.Binding(skill_id=skill["skill_id"], mode="always")]))
    old = custom.render_customization(roles[0], {})
    app = FastAPI()
    app.include_router(build_agent_customizations_router())
    client = TestClient(app)
    response = client.put(f'/api/agent-customizations/skills/{skill["skill_id"]}', json={"name": "核对", "content": "新内容", "keywords": []})
    assert response.status_code == 200
    for role in roles:
        updated = custom.render_customization(role, {})
        assert "新内容" in updated and "旧内容" not in updated
        assert updated != old
    assert len(custom.read_config()["skills"]) == 1
    assert client.put('/api/agent-customizations/skills/missing', json={"name": "无", "content": "无"}).status_code == 404
