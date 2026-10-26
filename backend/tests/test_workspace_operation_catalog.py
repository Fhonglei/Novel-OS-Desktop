"""操作权限、结果证据与目录漂移的确定性验证。"""

import asyncio
import json

import pytest

from services.workspace_operation_catalog import WorkspaceOperationCatalog
from services.workspace_operation_scope import validate_scope
from services.workspace_operation_verification import verify_operation
from tests.test_chat_router import client, db, project_id, token  # noqa: F401
from tests.test_workspace_agent import environment, gateway  # noqa: F401


def test_all_production_routes_have_explicit_classification(client):
    catalog = WorkspaceOperationCatalog(client.app.openapi())
    report = catalog.inventory()
    assert report["business_routes"] > 200
    assert report["classified_routes"] == report["business_routes"]
    assert not report["unknown_routes"]
    assert not report["stale_routes"]


def test_new_get_and_post_do_not_gain_permission(environment):
    app, _, _ = environment
    @app.get("/api/new-feature")
    def create_chapter():
        raise AssertionError("未知 GET 不得自动获权")
    @app.post("/api/new-feature")
    def create_volume():
        raise AssertionError("同名函数不得继承自动执行权限")
    app.openapi_schema = None
    async def run():
        g = gateway(environment)
        assert "GET /api/new-feature" in g.catalog.inventory()["unknown_routes"]
        for route in ("GET /api/new-feature", "POST /api/new-feature"):
            with pytest.raises(ValueError, match="未注册"):
                g.discover(operation=route)
    asyncio.run(run())


def test_stable_keys_and_chinese_aliases(environment):
    async def run():
        g = gateway(environment)
        matches = g.discover(query="建章")["operations"]
        assert matches[0]["operation_key"] == "volumes.create_chapter"
        assert g.discover(operation="volumes.create_chapter")["contract"]["effect"] == "create"
    asyncio.run(run())


def test_side_effecting_get_and_canon_bypass_are_blocked(client, project_id):
    from services.workspace_agent import WorkspaceAgentGateway, WorkspaceAgentStore
    session = client.post("/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}).json()["session_id"]
    async def run():
        g = WorkspaceAgentGateway(app=client.app, token="test", loop=asyncio.get_running_loop(),
                                  store=WorkspaceAgentStore(client.app.state.db), session_id=session,
                                  turn_id="policy", project_id=project_id, cancelled=lambda: False, allow_execute=False)
        operation = "GET /api/knowledge/{project_id}/libraries"
        g.discover(operation=operation)
        with pytest.raises(ValueError, match="讨论模式"):
            g.call(operation=operation, path={"project_id": project_id}, query={}, body=None, reason="读取库")
        g.allow_execute = True
        with pytest.raises(ValueError, match="execute_operation"):
            g.call(operation=operation, path={"project_id": project_id}, query={}, body=None,
                   reason="读取库", read_only=True)
        operation = "POST /api/projects/{project_id}/bible/{asset_type}"
        g.discover(operation=operation)
        with pytest.raises(ValueError, match="通用工具"):
            g.call(operation=operation, path={"project_id": project_id, "asset_type": "character"},
                   query={}, body={"name": "不应创建"}, reason="尝试绕过提案")
    asyncio.run(run())


def test_nested_foreign_references_are_rejected(db, project_id):
    from database.state_manager import StateManager
    state = StateManager(db)
    # 先由真实服务创建对象，嵌套参数也必须经过归属核验。
    other = state.create_project(title="其他作品")
    with pytest.raises(ValueError, match="当前作品"):
        validate_scope(db, {"items": [{"project_id": other}]}, project_id=project_id)
    volume = state.create_volume(project_id=other, volume_number=1, title="其他卷")
    chapter = state.create_chapter(volume_id=volume, chapter_number=1, title="其他章")
    with pytest.raises(ValueError, match="当前作品"):
        validate_scope(db, {"references": {"chapter_ids": [chapter]}}, project_id=project_id)


@pytest.mark.parametrize("nested", [False, True])
def test_202_and_missing_created_object_cannot_claim_completion(client, db, project_id, nested):
    from database.job_store import JobStore
    catalog = WorkspaceOperationCatalog(client.app.openapi())
    job = JobStore(db).create(project_id=project_id, job_type="chapter_generate")
    data = {"job": {"job_id": job["job_id"]}} if nested else {"job_id": job["job_id"]}
    result = verify_operation(db, catalog.resolve("chapters.generate_chapter"),
                              {"status_code": 202, "data": data}, project_id=project_id)
    assert result["outcome"] == "started"
    assert not result["business_complete"]
    result = verify_operation(db, catalog.resolve("volumes.create_chapter"),
                              {"status_code": 201, "data": {"chapter_id": "missing"}}, project_id=project_id)
    assert result["outcome"] == "verification_failed"
    assert not result["business_complete"]


def test_server_failure_cannot_blindly_replay_a_possible_write(environment):
    async def run():
        g = gateway(environment)
        operation = "POST /api/volumes/{volume_id}/chapters"
        g.discover(operation=operation)
        calls = []
        async def ambiguous_response(*args):
            calls.append(args)
            return {"status_code": 500, "data": {"detail": "响应阶段发生错误"}}
        g._request = ambiguous_response
        arguments = dict(operation=operation, path={"volume_id": "book"}, query={}, body={"title": "第一章"}, reason="创建章节")
        first = await asyncio.to_thread(g.call, **arguments)
        second = await asyncio.to_thread(g.call, **arguments)
        assert first["outcome"] == "unknown"
        assert second["already_processed"]
        assert second["status"] == "interrupted"
        assert len(calls) == 1
    asyncio.run(run())
