"""从助手入口创建资料库并导入、读回附件；无模型与索引付费调用。"""

import json
import time
from concurrent.futures import ThreadPoolExecutor

from agents.tool_conversation import RoundResult
from providers.base import ToolCall
from tests.test_chat_router import client, db, project_id, token  # noqa: F401
from tests.test_chat_tool_loop import ScriptedAgent


def test_assistant_creates_library_imports_attachment_and_reads_content(client, db, project_id):
    session = client.post("/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}).json()["session_id"]
    source = "这份测试资料说明：船舶吨位需要区分总吨与排水量。"
    upload = client.post(f"/api/chat/sessions/{session}/attachments", files={"file": ("航海资料.txt", source.encode(), "text/plain")}).json()
    library_op = "POST /api/knowledge/{project_id}/libraries"
    import_op = "POST /api/knowledge/{project_id}/documents"
    read_op = "GET /api/knowledge/{project_id}/documents/{document_id}/content"
    class KnowledgeAgent(ScriptedAgent):
        def __init__(self):
            super().__init__([])
            self.index = 0
            self.library_id = None
            self.document_id = None
        def render_system_prompt(self, variables):
            return "导入并读回作者资料，索引状态必须如实说明。"
        def call_round(self, *, system_prompt, messages, allow_tools=True):
            self.index += 1
            if self.index == 3:
                self.library_id = json.loads(messages[-1]["content"])["result"]["data"]["library_id"]
            if self.index == 5:
                self.document_id = json.loads(messages[-1]["content"])["result"]["data"]["document"]["document_id"]
            steps = {
                1: ("discover_operations", {"operation": library_op}),
                2: ("execute_operation", {"operation": library_op, "path": {"project_id": project_id}, "body": {"name": "航海资料库"}, "reason": "创建资料库"}),
                3: ("discover_operations", {"operation": import_op}),
                4: ("execute_operation", {"operation": import_op, "path": {"project_id": project_id}, "body": {"category": self.library_id}, "attachment_id": upload["attachment_id"], "reason": "导入本会话航海资料"}),
                5: ("discover_operations", {"operation": read_op}),
                6: ("read_workspace", {"operation": read_op, "path": {"project_id": project_id, "document_id": self.document_id}, "reason": "查回实际导入的原文"}),
            }
            if self.index not in steps:
                assert "总吨与排水量" in messages[-1]["content"]
                return RoundResult(text="资料已导入并读回。索引未配置，没有执行语义检索。")
            name, args = steps[self.index]
            return RoundResult(text="", tool_calls=[ToolCall(str(self.index), name, json.dumps(args, ensure_ascii=False))])
    agent = KnowledgeAgent()
    client.app.state.chat_agent_factory.build_tool_conversation = lambda: agent
    with ThreadPoolExecutor(max_workers=1) as pool:
        response = pool.submit(client.post, f"/api/chat/sessions/{session}/agentic", json={
            "content": "创建航海资料库，把附件放进去，再读回吨位段落。", "requested_action": "execute", "turn_id": "knowledge-path"})
        try:
            deadline = time.monotonic() + 15
            approved = False
            while not response.done() and time.monotonic() < deadline:
                for step in client.get(f"/api/chat/sessions/{session}/steps").json():
                    if step["status"] != "pending":
                        continue
                    # 仅批准这个隔离场景预先指定的附件、库和作品，不通配批准工具。
                    assert step["operation"] == import_op
                    assert step["arguments"]["path"] == {"project_id": project_id}
                    assert step["arguments"]["attachment_id"] == upload["attachment_id"]
                    assert step["arguments"]["body"] == {"category": agent.library_id}
                    assert client.post(f"/api/chat/sessions/{session}/steps/{step['step_id']}/decision", json={"approved": True}).status_code == 200
                    approved = True
                time.sleep(.02)
            result = response.result(timeout=5)
        finally:
            if not response.done():
                client.post(f"/api/chat/sessions/{session}/agentic/knowledge-path/cancel")
    assert approved
    assert result.status_code == 200, result.text
    assert result.json()["stop_reason"] == "answered"
    row = db.query_one("SELECT project_id,category,extracted_text FROM knowledge_documents WHERE document_id=?", (agent.document_id,))
    assert dict(row) == {"project_id": project_id, "category": agent.library_id, "extracted_text": source}
    assert db.query_scalar("SELECT COUNT(*) FROM knowledge_chunks WHERE document_id=? AND index_status='indexed'", (agent.document_id,)) == 0
