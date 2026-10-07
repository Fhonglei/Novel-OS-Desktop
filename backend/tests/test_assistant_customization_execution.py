"""执行模式重组提示词之后，作者配置仍必须抵达真实工具轮次。"""
from uuid import uuid4
import agent_customizations as custom
from agents.tool_conversation import RoundResult
from tests.test_chat_router import client, db, project_id, token  # noqa: F401
from tests.test_chat_tool_loop import ScriptedAgent


def test_execute_mode_keeps_instructions_and_shared_skill(client, project_id, tmp_path, monkeypatch):
    monkeypatch.setattr(custom, "PROMPTS_ROOT", tmp_path / "prompts")
    skill = custom.save_skill(custom.Skill(name="核对执行", content="执行后核对真实结果。"))
    custom.set_configuration("conversation_responder", custom.Instructions(
        instructions="每次完成后简短说明依据。",
        skills=[custom.Binding(skill_id=skill["skill_id"], mode="always")],
    ))
    agent = ScriptedAgent([RoundResult(text="这次仅核对要求，没有修改作品。")])
    prompts = []
    original = agent.call_round
    def capture(**kwargs):
        prompts.append(kwargs["system_prompt"])
        return original(**kwargs)
    agent.call_round = capture
    agent.render_system_prompt = lambda variables: "默认对话模板"
    client.app.state.chat_agent_factory.build_tool_conversation = lambda: agent
    session = client.post("/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}).json()["session_id"]
    result = client.post(f"/api/chat/sessions/{session}/agentic", json={
        "content": "检查当前工作要求", "requested_action": "execute", "turn_id": uuid4().hex,
    })
    assert result.status_code == 200, result.text
    prompt = prompts[0]
    assert "每次完成后简短说明依据" in prompt
    assert "执行后核对真实结果" in prompt
    assert "不得绕过工具确认" in prompt
    assert "+cfg:" in agent._effective_prompt_version
