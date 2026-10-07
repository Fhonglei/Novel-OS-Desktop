"""全库还原必须同步恢复配置字段、实际模型解析及操作级就绪状态。"""

from concurrent.futures import ThreadPoolExecutor
import threading

import pytest
from fastapi.testclient import TestClient

from database.model_config_store import ModelConfigStore
from main import create_app
from schemas.model_config import CapabilitySlot, ProviderType
from utils.paths import RuntimePaths


def test_restore_rebinds_all_model_configuration_views(temp_data_dir):
    app = create_app("restore-model-fixture", RuntimePaths.resolve(str(temp_data_dir)))
    with TestClient(app) as client:
        client.headers["X-Novel-OS-Token"] = "restore-model-fixture"
        store = ModelConfigStore(app.state.db)
        local = store.create_provider(display_name="还原前本机", provider_type=ProviderType.OPENAI_COMPATIBLE,
                                      base_url="http://127.0.0.1:18991")
        first = store.create_model_config(
            provider_id=local.provider_id, model_name="restore-primary", display_name="主模型",
            context_window=64000, max_output_tokens=4000, supports_structured=True,
            supports_streaming=True, supports_embedding=True, embedding_dimensions=8,
            price_input_per_1m=1.5, price_output_per_1m=2.5, extra_body={"thinking": {"type": "disabled"}},
        )
        second = store.create_model_config(provider_id=local.provider_id, model_name="restore-backup",
                                            context_window=32000, supports_structured=True)
        for slot in CapabilitySlot:
            store.bind_capability_slot(slot, model_config_id=first.model_config_id)
        store.bind_agent_model("conversation_responder", model_config_id=second.model_config_id)
        store.update_agent_limits("reviewer_editor", max_cost=0.75, max_retries=1)
        store.add_fallback(CapabilitySlot.REVIEW_REASONING, model_config_id=second.model_config_id, note="作者指定备用")
        project = client.post("/api/projects", json={"title": "模型还原验证"}).json()["project_id"]
        paths = ["/api/providers", "/api/models", "/api/capability-bindings", "/api/agents",
                 "/api/capability-bindings/review_reasoning/fallbacks",
                 "/api/agents/conversation_responder/resolution", "/api/agents/reviewer_editor/resolution",
                 "/api/readiness/operations/conversation", "/api/readiness/operations/chapter_review",
                 "/api/readiness/operations/summary", "/api/readiness/operations/style_diagnosis"]

        def views():
            result = {}
            for path in paths:
                response = client.get(path)
                assert response.status_code == 200, (path, response.text)
                result[path] = response.json()
            return result

        before = views()
        assert before["/api/readiness/operations/conversation"]["requires_cloud_consent"] is False
        point = client.post(f"/api/projects/{project}/backup", json={"label": "完整模型配置"})
        assert point.status_code == 200
        original_db = app.state.db
        # 只改隔离库：模拟地址、能力、价格、绑定和限制同时发生变化，绝不实际调用该地址。
        with original_db.transaction():
            original_db.execute("UPDATE model_providers SET display_name = '已改远程', base_url = 'https://example.invalid', api_key_ref = 'fixture-only'")
            original_db.execute("UPDATE model_configs SET display_name = '已修改', context_window = 12000, max_output_tokens = 800, supports_structured = 0, supports_streaming = 0, embedding_dimensions = 16, price_input_per_1m = 9, price_output_per_1m = 10")
            original_db.execute("UPDATE model_request_options SET extra_body = '{}' ")
        store.bind_agent_model("conversation_responder", model_config_id=first.model_config_id)
        store.bind_capability_slot(CapabilitySlot.REVIEW_REASONING, model_config_id=second.model_config_id)
        store.update_agent_limits("reviewer_editor", max_cost=9, max_retries=4)
        changed = client.get("/api/readiness/operations/chapter_review").json()
        assert changed["ready"] is False
        assert client.get("/api/models").json() != before["/api/models"]

        restored = client.post(f"/api/backups/{point.json()['backup_id']}/restore")
        assert restored.status_code == 200, restored.text
        assert app.state.db is not original_db
        after = views()
        assert after == before
        assert after["/api/readiness/operations/chapter_review"]["ready"] is True
        assert after["/api/agents/conversation_responder/resolution"]["resolved_model"]["is_local"] is True


@pytest.mark.parametrize("fail_rebuild", [False, True], ids=["还原成功", "装配失败回滚"])
def test_restore_recreates_executable_factories_and_fact_validation(temp_data_dir, monkeypatch, fail_rebuild):
    """替换数据库之后实际执行审稿与事实落库，包含重建失败后的保护副本回滚。"""
    from agents.envelope import AgentRunStatus
    from providers.fake import FakeProvider, FakeProviderConfig
    from tests.conftest_db import make_asset, make_chapter, make_project, make_volume
    import runtime.services as runtime_services

    provider = FakeProvider(FakeProviderConfig(structured_response={
        "perspective": "comprehensive", "findings": [], "truth_events": [], "summary": "审稿完成。",
    }))
    monkeypatch.setattr("workflows.agent_factory.build_provider", lambda *_: provider)
    # 旧流程的 Crew 工厂也必须拿到新数据库；不构造真实 Crew 或请求外部端点。
    monkeypatch.setattr("providers.crew_llm.build_crew_llm", lambda **kwargs: kwargs)
    app = create_app("restore-execution", RuntimePaths.resolve(str(temp_data_dir)))
    with TestClient(app) as client:
        client.headers["X-Novel-OS-Token"] = "restore-execution"
        db = app.state.db
        store = ModelConfigStore(db)
        local = store.create_provider(display_name="离线测试", provider_type=ProviderType.OPENAI_COMPATIBLE,
                                      base_url="http://127.0.0.1:18991")
        model = store.create_model_config(provider_id=local.provider_id, model_name="restored-model",
                                          context_window=64000, supports_structured=True, supports_streaming=True,
                                          supports_embedding=True, embedding_dimensions=8)
        for slot in CapabilitySlot:
            store.bind_capability_slot(slot, model_config_id=model.model_config_id)
        project = make_project(db, title="备份版本")
        chapter = make_chapter(db, project, make_volume(db, project))
        subject = make_asset(db, project, name="林舟", status="canon")
        point = client.post("/api/backups", json={"label": "可执行工厂回归"})
        assert point.status_code == 200, point.text
        db.execute("UPDATE projects SET title = '还原前版本' WHERE project_id = ?", (project,))

        if fail_rebuild:
            assemble = runtime_services._assemble_runtime
            attempts = 0

            def fail_first_assembly(*args):
                nonlocal attempts
                attempts += 1
                assemble(*args)
                if attempts == 1:
                    raise RuntimeError("模拟完整依赖构造后失败")

            monkeypatch.setattr(runtime_services, "_assemble_runtime", fail_first_assembly)

        restored = client.post(f"/api/backups/{point.json()['backup_id']}/restore")
        assert restored.status_code == (422 if fail_rebuild else 200), restored.text
        current_db = app.state.db
        assert current_db is not db
        assert current_db.query_scalar("SELECT title FROM projects WHERE project_id = ?", (project,)) == (
            "还原前版本" if fail_rebuild else "备份版本"
        )
        deps = app.state.job_executor._deps
        # 这些工厂原先通过绑定方法和闭包漏掉了数据库替换。
        for adapter in (deps.compact_planner, deps.comprehensive_reviewer, deps.prose_writer,
                        app.state.postcommit_service._summarizer,
                        app.state.postcommit_service._memory_patch_extractor,
                        app.state.postcommit_service._near_term_outline_updater):
            agent = adapter._factory(None)
            assert agent.model_id.endswith("/restored-model")
        crew = deps.planning_crew._llm_factory("plot_planner", None)
        assert crew["resolver"]._db is current_db
        assert crew["audit_callback"].__self__._db is current_db

        prose = "林舟到了码头。"
        provider.config.structured_response["truth_events"] = [{
            "chapter_id": chapter, "event_type": "location_move", "subject_id": subject,
            "predicate": "所在位置", "value_after": "码头", "confidence": 1,
            "source_span": {"start": 0, "end": len(prose)},
        }]
        reviewer = deps.comprehensive_reviewer._factory(None)
        envelope = reviewer.run_review(prose_draft=prose, context_packet="林舟是本书角色。",
                                       chapter_blueprint={}, chapter_id=chapter)
        assert envelope.status is AgentRunStatus.OK, envelope.error_detail
        run_id = deps.comprehensive_reviewer._audit.record(envelope)
        assert current_db.query_scalar("SELECT COUNT(*) FROM agent_runs WHERE run_id = ?", (run_id,)) == 1
        rows, _ = deps.fact_validation_factory().persist_and_check(
            project_id=project, chapter_id=chapter, chapter_number=1,
            prose_draft=prose, events=envelope.output.truth_events,
        )
        assert len(rows) == 1
        assert current_db.query_scalar("SELECT COUNT(*) FROM truth_events WHERE chapter_id = ?", (chapter,)) == 1
        assert len(provider.calls) == 1
        # 失败路径也必须释放还原租约，使路由可继续使用完整的新运行时。
        assert client.get("/api/projects").status_code == 200
        assert client.get("/api/readiness/operations/chapter_review").json()["ready"] is True


def test_restore_refuses_inflight_request_and_releases_failed_request_lease(temp_data_dir):
    """请求尚未结束时不关库；请求异常结束后可以立即重试还原。"""
    app = create_app("restore-request-lease", RuntimePaths.resolve(str(temp_data_dir)))
    entered, release = threading.Event(), threading.Event()

    @app.post("/api/test-blocking-operation")
    def blocking_operation():
        entered.set()
        assert release.wait(10), "测试请求未获得释放信号"
        raise RuntimeError("模拟正在执行的业务请求失败")

    with TestClient(app, raise_server_exceptions=False) as client:
        client.headers["X-Novel-OS-Token"] = "restore-request-lease"
        point = client.post("/api/backups", json={"label": "在途请求保护"})
        assert point.status_code == 200
        path = f"/api/backups/{point.json()['backup_id']}/restore"
        original_db = app.state.db
        with ThreadPoolExecutor(max_workers=1) as pool:
            running = pool.submit(client.post, "/api/test-blocking-operation")
            try:
                assert entered.wait(10), "业务请求未开始"
                for variant in (path, path + "/", path.replace("restore", "%72estore")):
                    refused = client.post(variant)
                    assert refused.status_code == 409, (variant, refused.text)
                # 内部双斜线不能匹配还原路由，也不能关闭活动数据库。
                assert client.post(path.replace("/api/backups/", "/api//backups/")).status_code == 404
                assert app.state.db is original_db
                assert original_db.query_scalar("SELECT 1") == 1
            finally:
                release.set()
            assert running.result(timeout=10).status_code == 500
        restored = client.post(path)
        assert restored.status_code == 200, restored.text
        assert app.state.db is not original_db
        assert client.get("/api/projects").status_code == 200


def test_restore_blocks_new_requests_with_mount_prefix(temp_data_dir, monkeypatch):
    """挂载前缀与路由解析一致；还原期间的变体路径同样不能进入旧运行时。"""
    import runtime.services as runtime_services

    app = create_app("restore-mounted", RuntimePaths.resolve(str(temp_data_dir)))
    entered, release = threading.Event(), threading.Event()
    with TestClient(app, root_path="/mounted") as client:
        client.headers["X-Novel-OS-Token"] = "restore-mounted"
        point = client.post("/mounted/api/backups", json={"label": "挂载路径恢复"})
        assert point.status_code == 200, point.text
        assemble = runtime_services._assemble_runtime

        def blocking_assembly(*args):
            entered.set()
            assert release.wait(10), "还原未获得释放信号"
            assemble(*args)

        monkeypatch.setattr(runtime_services, "_assemble_runtime", blocking_assembly)
        path = f"/mounted/api/backups/{point.json()['backup_id']}/restore"
        with ThreadPoolExecutor(max_workers=1) as pool:
            running = pool.submit(client.post, path)
            try:
                assert entered.wait(10), "还原未进入运行时重建"
                for variant in ("/mounted/api/projects", "/mounted/api/projects/", "/mounted/api//projects"):
                    response = client.get(variant)
                    assert response.status_code == 503, (variant, response.text)
                assert client.post(path + "/").status_code == 503
            finally:
                release.set()
            restored = running.result(timeout=10)
            assert restored.status_code == 200, restored.text
        assert client.get("/mounted/api/projects").status_code == 200


@pytest.mark.asyncio
async def test_runtime_lease_is_released_after_request_cancellation():
    """ASGI 取消异常不留下活动计数，也不让后续还原永久冲突。"""
    import asyncio
    from runtime.request_lease import RuntimeLeaseMiddleware

    calls = []

    async def application(scope, receive, send):
        calls.append(scope["path"])
        if scope["path"] == "/api/cancelled":
            raise asyncio.CancelledError()

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        pytest.fail(f"租约没有释放，收到拒绝响应：{message}")

    middleware = RuntimeLeaseMiddleware(application)
    with pytest.raises(asyncio.CancelledError):
        await middleware({"type": "http", "method": "POST", "path": "/api/cancelled"}, receive, send)
    await middleware({"type": "http", "method": "POST", "path": "/api/backups/fixture/restore"}, receive, send)
    assert calls == ["/api/cancelled", "/api/backups/fixture/restore"]
