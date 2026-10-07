"""从真实聊天路由进入，验证多轮工具能操作真实作品接口并留下记录。"""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from agents.tool_conversation import RoundResult
from providers.base import ToolCall
from tests.test_chat_router import client, db, project_id, token  # noqa: F401
from tests.test_chat_tool_loop import ScriptedAgent


class WorkspaceScenarioAgent(ScriptedAgent):
    def __init__(self, project_id):
        super().__init__([])
        self.project_id = project_id
        self.index = 0
        self.volume_id = None
        self.chapter_id = None

    def render_system_prompt(self, variables):
        return "执行工作台操作。"

    def call_round(self, *, system_prompt, messages, allow_tools=True):
        self.index += 1
        if self.index == 3:
            assert "result" in json.loads(messages[-1]["content"]), messages
            self.volume_id = json.loads(messages[-1]["content"])["result"]["data"]["volume_id"]
        if self.index == 5:
            self.chapter_id = json.loads(messages[-1]["content"])["result"]["data"]["chapter_id"]
        script = {
            1: ("discover_operations", {"operation": "POST /api/projects/{project_id}/volumes"}),
            2: ("execute_operation", {"operation": "POST /api/projects/{project_id}/volumes", "path": {"project_id": self.project_id}, "body": {"title": "助手新建卷"}, "reason": "新建第一卷"}),
            3: ("discover_operations", {"operation": "POST /api/volumes/{volume_id}/chapters"}),
            4: ("execute_operation", {"operation": "POST /api/volumes/{volume_id}/chapters", "path": {"volume_id": self.volume_id}, "body": {"title": "助手新建章"}, "reason": "新建第一章"}),
            5: ("discover_operations", {"operation": "GET /api/chapters/{chapter_id}"}),
            6: ("read_workspace", {"operation": "GET /api/chapters/{chapter_id}", "path": {"chapter_id": self.chapter_id}, "reason": "核实章节已保存"}),
            7: ("open_workspace_view", {"view": "chapter", "chapter_id": self.chapter_id, "reason": "打开新章节"}),
        }
        if self.index not in script:
            return RoundResult(text="已创建新卷和章节，并请求打开章节。")
        name, arguments = script[self.index]
        return RoundResult(text="", tool_calls=[ToolCall(call_id=f"call-{self.index}", tool_name=name,
                                                       arguments=json.dumps(arguments, ensure_ascii=False))])


def test_chat_creates_reads_and_opens_chapter(client, db, project_id):
    agent = WorkspaceScenarioAgent(project_id)
    client.app.state.chat_agent_factory.build_tool_conversation = lambda: agent
    session = client.post("/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}).json()["session_id"]
    response = client.post(f"/api/chat/sessions/{session}/agentic", json={
        "content": "新建一卷和第一章，完成后打开", "requested_action": "execute", "turn_id": uuid4().hex,
    })
    assert response.status_code == 200, response.text
    assert response.json()["stop_reason"] == "answered"
    assert response.json()["rounds"] == 8
    chapter = client.get(f"/api/chapters/{agent.chapter_id}").json()
    assert chapter["title"] == "助手新建章"
    steps = client.get(f"/api/chat/sessions/{session}/steps").json()
    assert len(steps) == 4
    assert all(step["status"] == "succeeded" for step in steps)
    assert steps[-1]["result"]["data"]["navigation"]["chapter_id"] == agent.chapter_id


def test_attachment_scoped_to_session_and_available_to_gateway(client, project_id):
    session = client.post("/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}).json()["session_id"]
    response = client.post(f"/api/chat/sessions/{session}/attachments", files={"file": ("角色.md", "角色资料".encode(), "text/markdown")})
    assert response.status_code == 200, response.text
    assert response.json()["filename"] == "角色.md"
    row = client.app.state.db.query_one("SELECT * FROM workspace_agent_attachments WHERE attachment_id=?", (response.json()["attachment_id"],))
    assert row["session_id"] == session
    assert client.post(f"/api/chat/sessions/{session}/attachments", files={"file": ("run.exe", b"invalid")}).status_code == 400


def test_stale_pending_steps_do_not_offer_dead_confirmation(client, project_id):
    from services.workspace_agent import WorkspaceAgentStore
    session = client.post("/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}).json()["session_id"]
    store = WorkspaceAgentStore(client.app.state.db)
    store.add(session, "old-process", "DELETE /api/chapters/{chapter_id}", "旧操作", {}, "pending")
    response = client.get(f"/api/chat/sessions/{session}/steps")
    assert response.json()[0]["status"] == "cancelled"


def test_edit_after_preview_is_not_overwritten_by_approval(client, project_id):
    volume = client.post(f"/api/projects/{project_id}/volumes", json={"title": "第一卷"}).json()
    chapter = client.post(f"/api/volumes/{volume['volume_id']}/chapters", json={"title": "原始标题"}).json()
    chapter_id = chapter["chapter_id"]
    operation = "PUT /api/chapters/{chapter_id}"
    rounds = [
        RoundResult(text="", tool_calls=[ToolCall(call_id="discover", tool_name="discover_operations", arguments=json.dumps({"operation": operation}))]),
        RoundResult(text="", tool_calls=[ToolCall(call_id="edit", tool_name="execute_operation", arguments=json.dumps({
            "operation": operation, "path": {"chapter_id": chapter_id}, "body": {"title": "助手准备的标题"}, "reason": "修改章节标题",
        }))]),
        RoundResult(text="已核对执行结果。"),
    ]
    agent = ScriptedAgent(rounds)
    agent.render_system_prompt = lambda variables: "修改章节。"
    client.app.state.chat_agent_factory.build_tool_conversation = lambda: agent
    session = client.post("/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}).json()["session_id"]
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(client.post, f"/api/chat/sessions/{session}/agentic", json={
            "content": "修改章节标题", "requested_action": "execute", "turn_id": uuid4().hex,
        })
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            steps = client.get(f"/api/chat/sessions/{session}/steps").json()
            if steps: break
            time.sleep(.02)
        assert steps and steps[0]["status"] == "pending"
        assert steps[0]["arguments"]["before"]["title"] == "原始标题"
        response = client.put(f"/api/chapters/{chapter_id}", json={"title": "作者刚修改的标题"})
        assert response.status_code == 200
        response = client.post(f"/api/chat/sessions/{session}/steps/{steps[0]['step_id']}/decision", json={"approved": True})
        assert response.status_code == 200
        assert future.result(timeout=10).status_code == 200
    assert client.get(f"/api/chapters/{chapter_id}").json()["title"] == "作者刚修改的标题"
    assert client.get(f"/api/chat/sessions/{session}/steps").json()[0]["result"]["status_code"] == 409
