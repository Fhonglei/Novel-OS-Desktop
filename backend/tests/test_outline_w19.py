"""W19：提案型 PUT、Agent 卷纲修订与共享异步桥的专项验收。

三组入口的共同性质：它们都只创建 pending 单据，实际写入仍只能由
StateManager.apply_confirmed_outline_patch() 在用户确认后的单事务中完成。
测试使用临时迁移库与 Fake Provider，绝不访问运行库或网络。
"""
from __future__ import annotations

import ast
import asyncio
import sqlite3
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from database.state_manager import StateManager
from main import create_app, generate_launch_token
from providers import crew_llm
from schemas.outline import VolumeOutlineRevisionRequest
from services.outline_director_service import OutlineGenerationBlocked
from tests.conftest_db import make_chapter, make_project, make_test_db, make_volume
from tests.conftest_outline import (
    ScriptedOutlineProvider,
    apply_now,
    create_outline_patch,
    make_director_service,
    make_outline_service,
    patch_payload,
    update_outline_patch,
)
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths

BACKEND_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def token() -> str:
    return generate_launch_token()


@pytest.fixture
def client(token: str, temp_data_dir: Path):
    app = create_app(launch_token=token, paths=RuntimePaths.resolve(str(temp_data_dir)))
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        yield test_client


def project(client: TestClient) -> str:
    response = client.post("/api/projects", json={"title": "W19 大纲"})
    assert response.status_code == 201, response.text
    return response.json()["project_id"]


def seed_plan(client: TestClient, project_id: str, *, level="near_term", covers=(1, 5),
              volume_number=None, content="旧大纲") -> tuple[str, str]:
    service, state = make_outline_service(client.app.state.db)
    asset_id = apply_now(service, state, create_outline_patch(
        project_id, patch_id=f"seed-{level}-{covers}", level=level, covers=covers,
        volume_number=volume_number, content=content,
    ))[0]
    projection = client.app.state.db.query_one(
        "SELECT outline_id FROM outline_asset_projections WHERE asset_id=?", (asset_id,)
    )
    return asset_id, projection["outline_id"]


def edit_body(*, content="手工编辑后的大纲", expected_revision=1, status="plan", covers=(1, 5)):
    return {
        "draft": {
            "level": "near_term", "name": "近纲（手工编辑）", "content": content,
            "covers_from": covers[0], "covers_to": covers[1], "beats": ["修订节拍"],
            "narrative_lines": [],
        },
        "expected_revision": expected_revision,
        "target_status": status,
        "reason": "用户手工修订大纲",
    }


class TestManualOutlinePut:
    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("PUT", "/api/outline/token-check"),
            ("POST", "/api/projects/token-check/outline/volume/revise"),
        ],
    )
    def test_new_write_endpoints_require_launch_token(
        self, token: str, temp_data_dir: Path, method: str, path: str
    ) -> None:
        app = create_app(launch_token=token, paths=RuntimePaths.resolve(str(temp_data_dir)))
        with TestClient(app) as bare:
            response = bare.request(method, path, json=edit_body() if method == "PUT" else {
                "asset_id": "outline", "reason": "测试令牌",
            })
        assert response.status_code == 401
        assert response.json()["error"] == "missing_launch_token"

    def test_asset_id_creates_traceable_pending_proposal_and_apply_syncs_revision(self, client: TestClient) -> None:
        project_id = project(client)
        asset_id, _ = seed_plan(client, project_id)

        response = client.put(f"/api/outline/{asset_id}", json=edit_body())

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "pending"
        assert body["request_id"]
        assert "待确认变更单据" in body["message"]
        assert client.app.state.db.query_scalar(
            "SELECT status FROM chat_action_requests WHERE request_id=?", (body["request_id"],)
        ) == "pending"
        assert client.app.state.db.query_scalar(
            "SELECT COUNT(*) FROM outline_patch_proposals WHERE request_id=?", (body["request_id"],)
        ) == 1
        assert client.app.state.db.query_scalar(
            "SELECT content FROM outlines WHERE project_id=?", (project_id,)
        ) == "旧大纲"

        StateManager(client.app.state.db).confirm_action_request(body["request_id"])
        applied = client.post(f"/api/outline/proposals/{body['request_id']}/apply")

        assert applied.status_code == 200, applied.text
        row = client.app.state.db.query_one(
            """SELECT json_extract(a.payload, '$.revision') AS asset_revision,
                      p.revision AS projection_revision, o.revision AS outline_revision, o.content
               FROM bible_assets a JOIN outline_asset_projections p ON p.asset_id=a.asset_id
               JOIN outlines o ON o.outline_id=p.outline_id WHERE a.asset_id=?""", (asset_id,)
        )
        assert (row["asset_revision"], row["projection_revision"], row["outline_revision"]) == (2, 2, 2)
        assert row["content"] == "手工编辑后的大纲"

    def test_outline_id_is_resolved_back_to_authoritative_asset(self, client: TestClient) -> None:
        project_id = project(client)
        asset_id, outline_id = seed_plan(client, project_id)

        response = client.put(f"/api/outline/{outline_id}", json=edit_body())

        assert response.status_code == 200, response.text
        item = response.json()["patch"]["items"][0]
        assert item["asset_id"] == asset_id
        assert item["expected_revision"] == 1

    def test_missing_outline_is_404_with_chinese_next_step(self, client: TestClient) -> None:
        response = client.put("/api/outline/no-such-outline", json=edit_body())

        assert response.status_code == 404
        assert "不存在" in response.json()["detail"]
        assert "确认" in response.json()["detail"]

    def test_stale_revision_is_409_before_a_proposal_is_created(self, client: TestClient) -> None:
        project_id = project(client)
        asset_id, _ = seed_plan(client, project_id)
        before_proposals = client.app.state.db.query_scalar(
            "SELECT COUNT(*) FROM outline_patch_proposals WHERE project_id=?", (project_id,)
        )

        response = client.put(f"/api/outline/{asset_id}", json=edit_body(expected_revision=2))

        assert response.status_code == 409
        assert response.json()["detail"] == "大纲版本已变化，请刷新后基于最新 revision 重新提交。"
        assert client.app.state.db.query_scalar(
            "SELECT COUNT(*) FROM outline_patch_proposals WHERE project_id=?", (project_id,)
        ) == before_proposals

    def test_canon_target_is_rejected_by_the_request_contract(self, client: TestClient) -> None:
        project_id = project(client)
        asset_id, _ = seed_plan(client, project_id)

        response = client.put(f"/api/outline/{asset_id}", json=edit_body(status="canon"))

        assert response.status_code == 422
        assert "Canon" in response.text

    def test_committed_chapter_is_rejected_by_service_before_confirmation(self, client: TestClient) -> None:
        project_id = project(client)
        asset_id, _ = seed_plan(client, project_id)
        before_proposals = client.app.state.db.query_scalar(
            "SELECT COUNT(*) FROM outline_patch_proposals WHERE project_id=?", (project_id,)
        )
        volume_id = make_volume(client.app.state.db, project_id)
        make_chapter(client.app.state.db, project_id, volume_id, number=1, content="正文", status="committed")

        response = client.put(f"/api/outline/{asset_id}", json=edit_body())

        assert response.status_code == 409
        assert "已提交章节" in response.json()["detail"]
        assert client.app.state.db.query_scalar(
            "SELECT COUNT(*) FROM outline_patch_proposals WHERE project_id=?", (project_id,)
        ) == before_proposals

    def test_apply_failure_rolls_back_and_keeps_applied_at_null(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        project_id = project(client)
        asset_id, _ = seed_plan(client, project_id)
        response = client.put(f"/api/outline/{asset_id}", json=edit_body())
        request_id = response.json()["request_id"]
        StateManager(client.app.state.db).confirm_action_request(request_id)
        db = client.app.state.db
        before = dict(db.query_one(
            """SELECT a.payload, o.content, o.revision AS outline_revision, p.revision AS projection_revision
               FROM bible_assets a JOIN outline_asset_projections p ON p.asset_id=a.asset_id
               JOIN outlines o ON o.outline_id=p.outline_id WHERE a.asset_id=?""", (asset_id,)
        ))
        original = db.execute

        def fail_projection(sql: str, params=()):
            if "update outline_asset_projections" in " ".join(sql.lower().split()):
                raise sqlite3.OperationalError("W19 注入故障")
            return original(sql, params)

        monkeypatch.setattr(db, "execute", fail_projection)
        with pytest.raises(sqlite3.OperationalError, match="W19 注入故障"):
            make_outline_service(db)[0].apply_confirmed_proposal(request_id)
        monkeypatch.undo()

        after = dict(db.query_one(
            """SELECT a.payload, o.content, o.revision AS outline_revision, p.revision AS projection_revision
               FROM bible_assets a JOIN outline_asset_projections p ON p.asset_id=a.asset_id
               JOIN outlines o ON o.outline_id=p.outline_id WHERE a.asset_id=?""", (asset_id,)
        ))
        assert after == before
        assert db.query_scalar("SELECT applied_at FROM outline_patch_proposals WHERE request_id=?", (request_id,)) is None
        assert db.query_scalar(
            """SELECT COUNT(*) FROM outline_asset_projections p LEFT JOIN outlines o ON o.outline_id=p.outline_id
               WHERE o.outline_id IS NULL"""
        ) == 0


class TestAgentVolumeRevision:
    def test_agent_revision_is_pending_and_reports_downstream_risk(self, client: TestClient) -> None:
        project_id = project(client)
        volume_asset, _ = seed_plan(client, project_id, level="volume", covers=(1, 20), volume_number=1)
        future_asset, _ = seed_plan(client, project_id, level="near_term", covers=(6, 10))
        committed_asset, _ = seed_plan(client, project_id, level="chapter", covers=(1, 1))
        volume_id = make_volume(client.app.state.db, project_id)
        make_chapter(client.app.state.db, project_id, volume_id, number=1, content="正文", status="committed")
        client.app.state.outline_director_provider = ScriptedOutlineProvider(patch_payload(
            project_id, patch_id="rev-volume", level="volume", covers=(1, 20), volume_number=1,
            operation="update", asset_id=volume_asset, expected_revision=1, reason="中期结构修订",
        ))
        client.app.state.outline_director_model_id = "fake/test-model"

        response = client.post(
            f"/api/projects/{project_id}/outline/volume/revise",
            json={"asset_id": volume_asset, "reason": "根据中段节奏修订"},
        )

        assert response.status_code == 201, response.text
        body = response.json()
        assert body["status"] == "pending"
        assert body["patch"]["requires_user_confirm"] is True
        assert body["patch"]["items"][0]["expected_revision"] == 1
        affected = {item["asset_id"]: item for item in body["affected_downstream_outlines"]}
        assert set(affected) == {future_asset, committed_asset}
        assert affected[committed_asset]["covers_committed_chapters"] is True
        assert affected[committed_asset]["committed_chapters"] == [1]
        assert affected[future_asset]["covers_committed_chapters"] is False
        assert "不会自动级联" in body["downstream_notice"]
        assert client.app.state.db.query_scalar(
            "SELECT revision FROM outline_asset_projections WHERE asset_id=?", (volume_asset,)
        ) == 1

        StateManager(client.app.state.db).confirm_action_request(body["request_id"])
        applied = client.post(f"/api/outline/proposals/{body['request_id']}/apply")
        assert applied.status_code == 200, applied.text
        assert client.app.state.db.query_scalar(
            "SELECT revision FROM outline_asset_projections WHERE asset_id=?", (volume_asset,)
        ) == 2
        # 下游只做告警，本轮绝不静默改动。
        assert client.app.state.db.query_scalar(
            "SELECT revision FROM outline_asset_projections WHERE asset_id=?", (future_asset,)
        ) == 1

    def test_provider_missing_returns_chinese_503(self, client: TestClient) -> None:
        project_id = project(client)
        volume_asset, _ = seed_plan(client, project_id, level="volume", covers=(1, 20), volume_number=1)

        response = client.post(
            f"/api/projects/{project_id}/outline/volume/revise",
            json={"asset_id": volume_asset, "reason": "需要修订"},
        )

        assert response.status_code == 503
        assert "planning_reasoning" in response.json()["detail"]
        assert "绑定模型" in response.json()["detail"]

    def test_volume_revision_apply_failure_rolls_back_and_keeps_pending(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        project_id = project(client)
        volume_asset, _ = seed_plan(
            client, project_id, level="volume", covers=(1, 20), volume_number=1, content="旧卷纲"
        )
        client.app.state.outline_director_provider = ScriptedOutlineProvider(patch_payload(
            project_id, patch_id="atomic-volume", level="volume", covers=(1, 20), volume_number=1,
            operation="update", asset_id=volume_asset, expected_revision=1,
        ))
        client.app.state.outline_director_model_id = "fake/test-model"
        proposal = client.post(
            f"/api/projects/{project_id}/outline/volume/revise",
            json={"asset_id": volume_asset, "reason": "原子性验证"},
        )
        assert proposal.status_code == 201, proposal.text
        request_id = proposal.json()["request_id"]
        db = client.app.state.db
        StateManager(db).confirm_action_request(request_id)
        before = dict(db.query_one(
            """SELECT a.payload, o.content, o.revision AS outline_revision, p.revision AS projection_revision
               FROM bible_assets a JOIN outline_asset_projections p ON p.asset_id=a.asset_id
               JOIN outlines o ON o.outline_id=p.outline_id WHERE a.asset_id=?""", (volume_asset,)
        ))
        original = db.execute

        def fail_history(sql: str, params=()):
            if "insert into bible_asset_history" in " ".join(sql.lower().split()):
                raise sqlite3.OperationalError("W19 卷纲故障注入")
            return original(sql, params)

        monkeypatch.setattr(db, "execute", fail_history)
        with pytest.raises(sqlite3.OperationalError, match="W19 卷纲故障注入"):
            make_outline_service(db)[0].apply_confirmed_proposal(request_id)
        monkeypatch.undo()

        after = dict(db.query_one(
            """SELECT a.payload, o.content, o.revision AS outline_revision, p.revision AS projection_revision
               FROM bible_assets a JOIN outline_asset_projections p ON p.asset_id=a.asset_id
               JOIN outlines o ON o.outline_id=p.outline_id WHERE a.asset_id=?""", (volume_asset,)
        ))
        assert after == before
        assert db.query_scalar("SELECT applied_at FROM outline_patch_proposals WHERE request_id=?", (request_id,)) is None
        assert db.query_scalar(
            """SELECT COUNT(*) FROM outline_asset_projections p LEFT JOIN bible_assets a ON a.asset_id=p.asset_id
               WHERE a.asset_id IS NULL"""
        ) == 0

    def test_candidate_and_canon_volume_targets_are_rejected(self, db) -> None:
        project_id = make_project(db)
        service, state = make_outline_service(db)
        candidate = apply_now(service, state, create_outline_patch(
            project_id, patch_id="candidate-volume", level="volume", covers=(1, 20), volume_number=1,
            status="candidate",
        ))[0]
        candidate_projection = db.query_one(
            "SELECT * FROM outline_asset_projections WHERE asset_id=?", (candidate,)
        )
        with pytest.raises(OutlineGenerationBlocked, match="Candidate"):
            make_director_service(db, object())._find_revision_target(
                project_id, VolumeOutlineRevisionRequest(asset_id=candidate, reason="测试")
            )
        assert candidate_projection is not None

        canon = apply_now(service, state, create_outline_patch(
            project_id, patch_id="plan-volume", level="volume", covers=(21, 40), volume_number=2,
        ))[0]
        StateManager(db).promote_asset_to_canon(canon, confirmed_by="user", reason="确认卷纲")
        with pytest.raises(OutlineGenerationBlocked, match="Canon"):
            make_director_service(db, object())._find_revision_target(
                project_id, VolumeOutlineRevisionRequest(asset_id=canon, reason="测试")
            )


class TestSharedAsyncBridge:
    @pytest.fixture(autouse=True)
    def reset_crew_bridge(self):
        crew_llm._BRIDGE_EXECUTOR = None
        yield
        executor = crew_llm._BRIDGE_EXECUTOR
        if executor is not None:
            executor.shutdown(wait=True)
        crew_llm._BRIDGE_EXECUTOR = None

    def test_repeated_calls_keep_one_thread_and_return_values(self) -> None:
        counts: list[int] = []

        async def value(number: int) -> int:
            return number * 2

        async def caller() -> list[int]:
            values = []
            for number in range(5):
                values.append(crew_llm._run_sync(value(number)))
                counts.append(len([t for t in threading.enumerate() if t.name.startswith("crew-llm-bridge")]))
            return values

        assert asyncio.run(caller()) == [0, 2, 4, 6, 8]
        assert counts == [1] * 5

    def test_exception_is_propagated_unchanged(self) -> None:
        class BridgeFailure(RuntimeError):
            pass

        async def fail() -> None:
            raise BridgeFailure("原始异常")

        async def caller() -> None:
            with pytest.raises(BridgeFailure, match="原始异常"):
                crew_llm._run_sync(fail())

        asyncio.run(caller())

    def test_async_bridge_imports_standard_library_only(self) -> None:
        path = BACKEND_ROOT / "utils" / "async_bridge.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        forbidden = {"providers", "agents", "services", "database", "schemas", "api", "models"}
        imports: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module.split(".")[0])
        assert not imports & forbidden, f"utils.async_bridge 不得依赖业务层：{imports & forbidden}"

    def test_both_callers_use_the_shared_implementation(self) -> None:
        for relative in ("agents/outline_director.py", "providers/crew_llm.py"):
            text = (BACKEND_ROOT / relative).read_text(encoding="utf-8")
            assert "from utils.async_bridge import" in text
            assert "run_coroutine_sync(coro, _bridge_executor)" in text
            assert "with ThreadPoolExecutor" not in text
