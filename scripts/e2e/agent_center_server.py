"""Agent 中心隔离验收：固定场景存入临时数据库，不调用模型或改动真实作品。"""
from __future__ import annotations

import os
from pathlib import Path
import secrets
import sys
import threading
import time
from typing import TypedDict

ROOT = Path(__file__).resolve().parents[2]
DIRECTORY = ROOT / ".tmp" / f"agent-center-browser-{int(time.time())}"
DIRECTORY.mkdir(parents=True)
os.environ["NOVEL_OS_DATA_DIR"] = str(DIRECTORY)
os.environ["CREWAI_STORAGE_DIR"] = str(DIRECTORY / "crewai")
sys.path.insert(0, str(ROOT / "backend"))

import uvicorn
from langgraph.graph import StateGraph, END
from tests.conftest_db import make_project, make_volume, make_chapter, make_job
from tests.test_inspector_api import bind_slot, add_agent_run
from tests.test_agent_center import session, delegate
from services.workspace_agent import WorkspaceAgentStore
from utils.paths import RuntimePaths
from web_main import build_web_app
from workflows.checkpointer import NovelOSCheckpointer

PORT = int(os.environ.get("NOVEL_OS_AGENT_PORT", "8779"))
app = build_web_app(secrets.token_urlsafe(32), RuntimePaths.resolve(str(DIRECTORY)), PORT)
api = next(route.app for route in app.routes if getattr(route, "name", None) == "api")
server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning"))
worker = threading.Thread(target=server.run, daemon=True)
worker.start()
while not server.started:
    time.sleep(.1)
db = api.state.db
project = make_project(db, title="Agent 中心界面验收（模拟记录）")
volume = make_volume(db, project)
chapter = make_chapter(db, project, volume, title="雨夜抵达星港")
second = make_chapter(db, project, volume, number=2, title="失联的船队")
sid = session(db, project)
for slot in ("creative_longform", "structured_reasoning", "review_critical", "memory_extraction"):
    # 只提供配置展示；没有任何请求发送到该占位模型。
    if db.query_one("SELECT 1 FROM capability_bindings WHERE capability_slot=?", (slot,)):
        bind_slot(db, slot)
planner, _ = make_job(db, project, chapter_id=second, status="completed")
planner_step = delegate(db, sid, second, job_id=planner)
db.execute("UPDATE workspace_agent_steps SET arguments_json=json_remove(arguments_json,'$.delegation_parameters.blueprint_job_id') WHERE step_id=?", (planner_step,))
add_agent_run(db, job_id=planner, agent_id="plot_planner", node_name="plan_chapter")
writer, _ = make_job(db, project, chapter_id=second, status="running")
writer_step = delegate(db, sid, second, job_id=writer)
db.execute("UPDATE workspace_agent_steps SET arguments_json=json_set(arguments_json,'$.delegation.agent_id','prose_writer','$.delegation.instruction','根据已确认蓝图完成第二章正文','$.delegation_parameters.blueprint_job_id',?) WHERE step_id=?", (planner, writer_step))
db.execute("UPDATE jobs SET current_node='write_prose',progress_note='隔离验收：等待写手返回正文' WHERE job_id=?", (writer,))
store = WorkspaceAgentStore(db)
store.add(sid, "turn-a", "PLAN workspace", "计划", {"steps": [{"title": "核对第一章蓝图", "status": "completed"}, {"title": "推进第二章正文", "status": "in_progress"}], "explanation": "这是界面验收计划，不代表真实模型效果。"}, "succeeded")
summary, thread = make_job(db, project, chapter_id=chapter, job_type="chapter_summarize", status="completed")

class SummaryState(TypedDict):
    chapter_summary: dict

graph = StateGraph(SummaryState)
graph.add_node("fixture", lambda _: {"chapter_summary": {"summary": "验收摘要：主角雨夜抵达星港，发现船队失联。", "key_points": ["抵达星港", "船队失联"], "covered_chars": 2400}})
graph.add_edge("__start__", "fixture")
graph.add_edge("fixture", END)
graph.compile(checkpointer=NovelOSCheckpointer(db, job_id=summary)).invoke({}, {"configurable": {"thread_id": thread}})
print(f"隔离界面验收就绪：http://127.0.0.1:{PORT}，数据：{DIRECTORY}", flush=True)
try:
    worker.join()
finally:
    server.should_exit = True
