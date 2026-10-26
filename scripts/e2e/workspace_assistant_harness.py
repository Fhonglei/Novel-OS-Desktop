"""隔离的浏览器与进程恢复验收服务；只使用确定性模型替身。"""

import argparse
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--web", action="store_true")
    parser.add_argument("--scenario", choices=("approval", "writes", "delegation"), default="approval")
    parser.add_argument("--fault", choices=("after-business", "after-receipt", "after-child", "block-model"))
    parser.add_argument("--fault-after", type=int, default=1)
    args = parser.parse_args()
    from main import create_app
    from utils.paths import RuntimePaths
    from agents.tool_conversation import ToolConversationAgent, RoundResult
    from providers.fake import FakeProvider
    from providers.base import ToolCall, TokenUsage
    from database.agent_run_audit import AgentRunAuditStore
    from database.state_manager import StateManager
    import uvicorn

    class Agent(ToolConversationAgent):
        def __init__(self):
            super().__init__(FakeProvider(), model_id="fake/recovery-harness", price_input_per_1m=0, price_output_per_1m=0)

        def call_round(self, *, system_prompt, messages, allow_tools=True):
            if args.fault == "block-model" and not (args.directory / "model-release").exists():
                (args.directory / "model-entered").write_text("调用在途", encoding="utf-8")
                deadline = time.monotonic() + 30
                while not (args.directory / "model-release").exists() and time.monotonic() < deadline:
                    time.sleep(0.03)
            round_number = sum(message["role"] == "assistant" for message in messages)
            if args.scenario == "writes":
                operation = "POST /api/volumes/{volume_id}/chapters"
                if round_number == 0:
                    calls = [("discover_operations", {"operation": operation})]
                elif round_number == 1:
                    calls = [("execute_operation", {"operation": operation, "path": {"volume_id": volume},
                        "body": {"title": "隔离章" + str(number)}, "reason": "创建隔离验收章节"}) for number in range(1, 5)]
                else:
                    return RoundResult(text="四章已查回。", usage=TokenUsage(input_tokens=10, output_tokens=5))
                return RoundResult(text="", usage=TokenUsage(input_tokens=10, output_tokens=5), tool_calls=[
                    ToolCall(call_id=f"round-{round_number}-{i}", tool_name=name, arguments=json.dumps(payload, ensure_ascii=False))
                    for i, (name, payload) in enumerate(calls)])
            if args.scenario == "delegation":
                if round_number == 0:
                    name, payload = "delegate_agent", {"agent_id": "plot_planner", "chapter_id": chapter,
                        "instruction": "只规划，不写正文", "task_key": "recover-child"}
                elif round_number == 1:
                    name, payload = "inspect_delegation", {"task_key": "recover-child"}
                else:
                    return RoundResult(text="保留原子任务，专业模型尚未配置，不能宣称规划完成。", usage=TokenUsage(input_tokens=10, output_tokens=5))
                return RoundResult(text="", tool_calls=[ToolCall(call_id=f"delegate-{round_number}", tool_name=name, arguments=json.dumps(payload))],
                    usage=TokenUsage(input_tokens=10, output_tokens=5))
            if any(message["role"] == "tool" for message in messages):
                return RoundResult(text="已读取原操作结果，任务处理结束。")
            if "浅色" in messages[0]["content"]:
                name, payload = "set_workspace_preferences", {"theme": "light", "font_size_delta": 1, "reason": "调整主题和字号"}
            else:
                name, payload = "propose_settings", {"items": [{"asset_type": "character", "name": "林舟", "content": "林舟是北港的领航员，熟悉潮汐变化。", "rationale": "合成资料第一段"}]}
            return RoundResult(text="", tool_calls=[ToolCall(call_id="first-tool", tool_name=name, arguments=json.dumps(payload, ensure_ascii=False))])

    paths = RuntimePaths.resolve(str(args.directory))
    if args.web:
        from web_main import build_web_app
        outer = build_web_app("isolated-workspace-assistant", paths, args.port)
        app = next(route.app for route in outer.routes if getattr(route, "name", None) == "api")
    else:
        app = create_app(launch_token="isolated-workspace-assistant", paths=paths)
        outer = app
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with original(application):
            db = app.state.db
            sm = StateManager(db)
            project = db.query_scalar("SELECT project_id FROM projects LIMIT 1")
            if project is None:
                project = sm.create_project(title="助手恢复隔离验收", genre="科幻")
            session = db.query_scalar("SELECT session_id FROM chat_sessions WHERE project_id=? LIMIT 1", (project,))
            if session is None:
                session = sm.create_chat_session(project_id=project, mode="chat")
            nonlocal volume, chapter
            if args.scenario in {"writes", "delegation"}:
                volume = db.query_scalar("SELECT volume_id FROM volumes WHERE project_id=? LIMIT 1", (project,))
                if volume is None:
                    volume = sm.create_volume(project_id=project, volume_number=1, title="故障验收卷")
            if args.scenario == "delegation":
                chapter = db.query_scalar("SELECT chapter_id FROM chapters WHERE project_id=? LIMIT 1", (project,))
                if chapter is None:
                    chapter = sm.create_chapter(volume_id=volume, chapter_number=1, title="待规划章")
                from database.repositories import ChapterRepository, JobRepository, ProjectRepository
                from services.chapter_operations_service import ChapterOperationsService
                from tests.test_chapters_api import RecordingExecutor, RecordingReadinessGate
                class LaunchRecorder(RecordingExecutor):
                    def start_operation(self, **kwargs):
                        super().start_operation(**kwargs)
                        if args.fault == "after-child" and not (args.directory / "fault-fired").exists():
                            (args.directory / "fault-fired").write_text(kwargs["job_id"], encoding="utf-8")
                            os._exit(86)
                app.state.chapter_operations_service = ChapterOperationsService(chapter_repo=ChapterRepository(db),
                    project_repo=ProjectRepository(db), job_repo=JobRepository(db), job_store=app.state.job_store,
                    executor=LaunchRecorder(), generation_readiness_gate=RecordingReadinessGate())
            def unused(**kwargs):
                raise RuntimeError("隔离服务只验证工具任务入口。")
            app.state.chat_agent_factory = SimpleNamespace(build_tool_conversation=Agent, record=AgentRunAuditStore(db).record,
                run_intent=unused, run_structurer=unused, run_responder=unused)
            if args.fault in {"after-business", "after-receipt"}:
                store = app.state.workspace_assistant.store
                original_save = store.save_action
                def save_action(task_id, lease, action_id, result, **kwargs):
                    eligible = (result.get("data") or {}).get("operation_key") == "volumes.create_chapter"
                    fire = eligible and db.query_scalar("SELECT COUNT(*) FROM chapters WHERE project_id=?", (project,)) >= args.fault_after
                    fire = fire and not (args.directory / "fault-fired").exists()
                    if fire and args.fault == "after-business":
                        (args.directory / "fault-fired").write_text(action_id, encoding="utf-8")
                        os._exit(86)
                    value = original_save(task_id, lease, action_id, result, **kwargs)
                    if fire:
                        (args.directory / "fault-fired").write_text(action_id, encoding="utf-8")
                        os._exit(86)
                    return value
                store.save_action = save_action
            (args.directory / "harness.json").write_text(json.dumps({"project_id": project, "session_id": session}), encoding="utf-8")
            yield
    app.router.lifespan_context = lifespan
    volume, chapter = None, None
    uvicorn.run(outer, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
