"""验证真实接口派发、审批继续、只读边界和停止；不调用外部模型。"""

import asyncio
import json
import threading
from pathlib import Path

import pytest
from fastapi import FastAPI
from pydantic import BaseModel

from database.connection import Database
from services.workspace_agent import WorkspaceAgentGateway, WorkspaceAgentStore


class ChapterInput(BaseModel):
    title: str


@pytest.fixture
def environment(tmp_path):
    db = Database(tmp_path / "agent.db")
    db.execute_script("CREATE TABLE chat_sessions(session_id TEXT PRIMARY KEY); INSERT INTO chat_sessions VALUES('session');")
    db.execute_script("CREATE TABLE chapters(chapter_id TEXT PRIMARY KEY,project_id TEXT); CREATE TABLE volumes(volume_id TEXT PRIMARY KEY,project_id TEXT);")
    db.execute_script((Path(__file__).parents[1] / "database/migrations/064_workspace_agent.sql").read_text(encoding="utf-8"))
    app = FastAPI()
    saved = []

    @app.get("/api/volumes/{volume_id}/chapters", tags=["章节"])
    def chapters(volume_id: str):
        project_id = "book"
        return {"project_id": project_id, "chapters": saved, "api_key": "must-not-leak"}

    @app.post("/api/volumes/{volume_id}/chapters", tags=["章节"])
    def create_chapter(volume_id: str, body: ChapterInput):
        project_id = "book"
        db.execute("INSERT INTO chapters VALUES(?,?)", ("chapter-1", project_id))
        saved.append({"project_id": project_id, "title": body.title})
        return {"chapter_id": "chapter-1", "title": body.title}

    @app.delete("/api/chapters/{chapter_id}")
    def delete_chapter(chapter_id: str):
        saved.clear()
        return {"deleted": chapter_id}

    @app.post("/api/chat/sessions/{session_id}/steps/{step_id}/decision")
    def forbidden():
        raise AssertionError("助手不能批准自己的操作")

    yield app, WorkspaceAgentStore(db), saved
    db.close()


def gateway(env, *, execute=True, cancelled=lambda: False, timeout=2):
    app, store, _ = env
    return WorkspaceAgentGateway(app=app, token="test", loop=asyncio.get_running_loop(), store=store,
                                 session_id="session", turn_id="turn", project_id="book", cancelled=cancelled,
                                 allow_execute=execute, approval_timeout=timeout)


def args(operation, path, body=None):
    return dict(operation=operation, path=path, query={}, body=body, reason="操作测试作品")


def test_discover_then_execute_real_interface(environment):
    async def run():
        g = gateway(environment)
        catalog = g.discover(query="章节")
        assert catalog["total"] == 3
        op = "POST /api/volumes/{volume_id}/chapters"
        with pytest.raises(ValueError, match="参数要求"):
            await asyncio.to_thread(g.call, **args(op, {"volume_id": "book"}, {"title": "第一章"}))
        schema = g.discover(operation=op)
        assert "ChapterInput" in schema["components"]["schemas"]
        result = await asyncio.to_thread(g.call, **args(op, {"volume_id": "book"}, {"title": "第一章"}))
        assert result["data"]["title"] == "第一章"
        read = "GET /api/volumes/{volume_id}/chapters"
        g.discover(operation=read)
        result = await asyncio.to_thread(g.call, **args(read, {"volume_id": "book"}), read_only=True)
        assert result["data"]["chapters"][0]["title"] == "第一章"
        assert "must-not-leak" not in json.dumps(result)
        assert [r["status"] for r in environment[1].list("session")] == ["succeeded", "succeeded"]
    asyncio.run(run())


@pytest.mark.parametrize("approved", [True, False])
def test_approval_continues_same_operation(environment, approved):
    async def run():
        g = gateway(environment)
        environment[2].append({"title": "保留原稿"})
        op = "DELETE /api/chapters/{chapter_id}"
        g.discover(operation=op)
        task = asyncio.create_task(asyncio.to_thread(g.call, **args(op, {"chapter_id": "chapter-1"})))
        for _ in range(100):
            rows = environment[1].list("session")
            if rows: break
            await asyncio.sleep(.01)
        assert environment[2]
        assert rows[0]["status"] == "pending"
        with pytest.raises(ValueError):
            environment[1].decide("other-session", rows[0]["step_id"], True)
        environment[1].decide("session", rows[0]["step_id"], approved)
        with pytest.raises(ValueError):
            environment[1].decide("session", rows[0]["step_id"], approved)
        result = await task
        assert bool(environment[2]) is not approved
        assert (result.get("status_code") == 200) is approved
    asyncio.run(run())


def test_readonly_and_recursive_approval_are_blocked(environment):
    async def run():
        g = gateway(environment, execute=False)
        assert all("/api/chat/" not in item["operation"] for item in g.discover()["operations"])
        op = "POST /api/volumes/{volume_id}/chapters"
        g.discover(operation=op)
        with pytest.raises(ValueError, match="讨论模式"):
            await asyncio.to_thread(g.call, **args(op, {"volume_id": "book"}, {"title": "不该保存"}))
        assert not environment[2]
    asyncio.run(run())


def test_stop_cancels_pending_operation(environment):
    async def run():
        stop = threading.Event()
        g = gateway(environment, cancelled=stop.is_set)
        environment[2].append({"title": "保留"})
        op = "DELETE /api/chapters/{chapter_id}"
        g.discover(operation=op)
        task = asyncio.create_task(asyncio.to_thread(g.call, **args(op, {"chapter_id": "chapter-1"})))
        await asyncio.sleep(.05)
        stop.set()
        assert (await task)["status"] == "cancelled"
        assert environment[2]
        assert environment[1].list("session")[0]["status"] == "cancelled"
    asyncio.run(run())


def test_invalid_arguments_return_real_failure_and_path_escape_blocked(environment):
    async def run():
        g = gateway(environment)
        op = "POST /api/volumes/{volume_id}/chapters"
        g.discover(operation=op)
        result = await asyncio.to_thread(g.call, **args(op, {"volume_id": "book"}, {}))
        assert result["status_code"] == 422
        assert environment[1].list("session")[0]["status"] == "failed"
        with pytest.raises(ValueError, match="非法字符"):
            await asyncio.to_thread(g.call, **args(op, {"volume_id": "../models"}, {}))
        with pytest.raises(ValueError, match="密钥"):
            await asyncio.to_thread(g.call, **args(op, {"volume_id": "book"}, {"api_key": "secret"}))
    asyncio.run(run())
