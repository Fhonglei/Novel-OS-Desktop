"""启动隔离浏览器验收环境：模拟模型决策，卷章和审批走真实接口。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
DIRECTORY = ROOT / ".tmp" / ("workspace-agent-browser-" + str(int(time.time())))
DIRECTORY.mkdir(parents=True)
os.environ["NOVEL_OS_DATA_DIR"] = str(DIRECTORY)
os.environ["CREWAI_STORAGE_DIR"] = str(DIRECTORY / "crewai")
sys.path.insert(0, str(ROOT / "backend"))

import httpx
import uvicorn
from agents.tool_conversation import RoundResult
from providers.base import ToolCall
from services.chat_agent_factory import ChatAgentFactory
from tests.test_workspace_agent_integration import WorkspaceScenarioAgent
from utils.paths import RuntimePaths
from web_main import build_web_app

PORT = int(os.environ.get("NOVEL_OS_AGENT_PORT", "8778"))
token = secrets.token_urlsafe(32)
app = build_web_app(token, RuntimePaths.resolve(str(DIRECTORY)), PORT)
api = next(route.app for route in app.routes if getattr(route, "name", None) == "api")
server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning"))
worker = threading.Thread(target=server.run, daemon=True)
worker.start()
while not server.started:
    time.sleep(.1)

with httpx.Client(base_url=f"http://127.0.0.1:{PORT}", headers={"X-Novel-OS-Token": token}) as client:
    def request(method, path, body):
        result = client.request(method, path, json=body)
        result.raise_for_status()
        return result.json()
    provider = request("POST", "/api/providers", {"provider_type": "openai_compatible", "display_name": "隔离验收", "base_url": "http://127.0.0.1:19999"})
    model = request("POST", "/api/models", {"provider_id": provider["provider_id"], "wire_model_id": "test-model", "display_name": "验收模拟模型", "context_window": 128000, "max_output_tokens": 4096, "supports_structured": True, "supports_streaming": True})
    for slot in client.get("/api/capability-bindings").json():
        if slot["capability_slot"] != "embedding":
            request("PUT", f"/api/capability-bindings/{slot['capability_slot']}", {"model_config_id": model["model_config_id"]})
    project = request("POST", "/api/projects", {"title": "Agent 功能隔离验收", "genre": "科幻"})
    if os.environ.get("NOVEL_OS_DELEGATION_DEMO") == "1":
        from database.repositories import ChapterRepository, JobRepository, ProjectRepository
        from services.chapter_operations_service import ChapterOperationsService
        from tests.test_chapters_api import RecordingExecutor, RecordingReadinessGate
        demo_volume = request("POST", f"/api/projects/{project['project_id']}/volumes", {"title": "委派验收卷"})
        demo_chapter = request("POST", f"/api/volumes/{demo_volume['volume_id']}/chapters", {"title": "待规划章节"})
        # 只验收任务创建、显示和取消；执行器不调用真实模型，也不伪造完成产物。
        api.state.chapter_operations_service = ChapterOperationsService(
            chapter_repo=ChapterRepository(api.state.db), project_repo=ProjectRepository(api.state.db),
            job_repo=JobRepository(api.state.db), job_store=api.state.job_store,
            executor=RecordingExecutor(), generation_readiness_gate=RecordingReadinessGate(),
        )

class BrowserAgent(WorkspaceScenarioAgent):
    def call_round(self, *, system_prompt, messages, allow_tools=True):
        if os.environ.get("NOVEL_OS_DELEGATION_DEMO") == "1" and "委派" in messages[0]["content"]:
            self.index += 1
            script = {
                1: ("list_delegations", {}),
                2: ("update_plan", {"steps": [{"title": "请剧情规划整理章节蓝图", "status": "in_progress"}]}),
                3: ("delegate_agent", {"agent_id": "plot_planner", "chapter_id": demo_chapter["chapter_id"], "instruction": "规划章节冲突，不写正文", "task_key": "demo-plan"}),
            }
            if self.index not in script:
                return RoundResult(text="剧情规划任务已登记。当前是界面验收环境，执行器不会调用模型；可验证子任务状态与停止按钮。")
            name, args = script[self.index]
            return RoundResult(text="", tool_calls=[ToolCall(call_id=f"delegate-{self.index}", tool_name=name, arguments=json.dumps(args))])
        if "修改" not in messages[0]["content"]:
            result = super().call_round(system_prompt=system_prompt, messages=messages, allow_tools=allow_tools)
            if self.chapter_id:
                api.state.browser_chapter_id = self.chapter_id
            return result
        self.index += 1
        if self.index == 1:
            name, args = "discover_operations", {"operation": "PUT /api/chapters/{chapter_id}"}
        elif self.index == 2:
            name, args = "execute_operation", {"operation": "PUT /api/chapters/{chapter_id}", "path": {"chapter_id": api.state.browser_chapter_id}, "body": {"title": "星港来信"}, "reason": "把刚创建的章节标题修改为《星港来信》"}
        else:
            return RoundResult(text="章节标题已修改为《星港来信》。")
        return RoundResult(text="", tool_calls=[ToolCall(call_id=f"edit-{self.index}", tool_name=name, arguments=json.dumps(args))])

class BrowserFactory(ChatAgentFactory):
    def build_tool_conversation(self):
        return BrowserAgent(project["project_id"])
    def record(self, envelope):
        pass

api.state.chat_agent_factory = BrowserFactory(api.state.db, api.state.secret_store)
print(f"隔离验收就绪：http://127.0.0.1:{PORT}；数据：{DIRECTORY}", flush=True)
try:
    worker.join()
finally:
    server.should_exit = True
