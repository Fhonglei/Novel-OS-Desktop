"""大纲 API 层测试（规格 26.3、13 章、12.3 节、29.1 第 5/6 步、23.1）。

全部走 FastAPI TestClient 与临时运行目录，绝不连真实运行库、绝不发网络请求。
Provider 只从 `app.state.outline_director_provider` 注入，与生产路径一致。

## 状态码约定（与 test_bible_api.py 同一套）

| 码 | 含义 | 用户的下一步 |
| --- | --- | --- |
| 400 | 参数非法（层级、分层、章节范围） | 改参数重试 |
| 404 | 项目或确认单据不存在 | 确认 ID |
| 409 | 参数没问题，但当前状态不允许（未确认、已应用、投影不一致） | 先完成前置动作 |
| 503 | 能力槽位未绑定模型 | 去设置里绑定，不回退到内置模型 |
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from database.state_manager import StateManager
from main import create_app, generate_launch_token
from tests.conftest_outline import (
    ScriptedOutlineProvider,
    apply_now,
    create_outline_patch,
    make_outline_service,
    patch_payload,
)
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


@pytest.fixture
def token() -> str:
    return generate_launch_token()


@pytest.fixture
def client(token: str, temp_data_dir: Path):
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        yield test_client


@pytest.fixture
def project_id(client: TestClient) -> str:
    response = client.post("/api/projects", json={"title": "黑焰纪"})
    assert response.status_code == 201, response.text
    return response.json()["project_id"]


def db_of(client: TestClient):
    return client.app.state.db


def bind_provider(client: TestClient, payloads) -> ScriptedOutlineProvider:
    """把 Fake Provider 注入到唯一的注入点上。"""
    provider = ScriptedOutlineProvider(payloads)
    client.app.state.outline_director_provider = provider
    client.app.state.outline_director_model_id = "fake/test-model"
    return provider


def make_line(client: TestClient, project_id: str, *, name: str = "主线", **payload) -> str:
    body = {"line_type": "main", "state": "active", "stall_threshold": 10}
    body.update(payload)
    response = client.post(
        f"/api/projects/{project_id}/bible/narrative_line",
        json={"name": name, "payload": body, "status": "plan"},
    )
    assert response.status_code == 201, response.text
    return response.json()["asset_id"]


def detail_of(response) -> str:
    detail = response.json()["detail"]
    return detail if isinstance(detail, str) else detail["message"]


# ============================================================================
# 令牌校验
# ============================================================================


class TestOutlineEndpointsRequireToken:
    """规格 19.2：新增路由不得出现漏校验令牌的例外。"""

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", "/api/projects/x/outline"),
            ("GET", "/api/projects/x/outline/consistency"),
            ("GET", "/api/projects/x/narrative-lines/stalled"),
            ("POST", "/api/projects/x/narrative-lines/rebuild"),
            ("POST", "/api/projects/x/outline/coldstart/volume"),
            ("POST", "/api/projects/x/outline/coldstart/near-term"),
            ("POST", "/api/projects/x/outline/near-term/roll"),
            ("POST", "/api/outline/proposals/x/apply"),
        ],
    )
    def test_missing_token_is_rejected(
        self, token: str, temp_data_dir: Path, method: str, path: str
    ) -> None:
        paths = RuntimePaths.resolve(str(temp_data_dir))
        app = create_app(launch_token=token, paths=paths)
        with TestClient(app) as bare:
            response = bare.request(method, path, json={})
        assert response.status_code == 401
        assert response.json()["error"] == "missing_launch_token"


# ============================================================================
# 未绑定 Provider：503，且不回退到任何内置模型
# ============================================================================


class TestProviderNotBound:
    """规格最高原则 16、18.5：找不到模型就阻止运行，不静默回退。"""

    @pytest.mark.parametrize(
        "path",
        [
            "/api/projects/{pid}/outline/coldstart/volume",
            "/api/projects/{pid}/outline/coldstart/near-term",
            "/api/projects/{pid}/outline/near-term/roll",
        ],
    )
    def test_generation_returns_chinese_503(
        self, client: TestClient, project_id: str, path: str
    ) -> None:
        assert getattr(client.app.state, "outline_director_provider", None) is None

        response = client.post(path.format(pid=project_id))

        assert response.status_code == 503
        message = detail_of(response)
        assert "planning_reasoning" in message
        assert "绑定模型" in message
        # 没有任何提案被创建：503 时连 Agent 都没跑。
        assert db_of(client).query_scalar(
            "SELECT COUNT(*) FROM outline_patch_proposals WHERE project_id=?", (project_id,)
        ) == 0

    def test_no_builtin_model_fallback_in_router_source(self) -> None:
        """源码里不得出现内置模型名兜底（规格最高原则 15）。"""
        source = (Path(__file__).resolve().parent.parent / "api" / "outline_router.py").read_text(
            encoding="utf-8"
        )
        for forbidden in ("gpt-", "claude-", "deepseek", "qwen", "api_key", "sk-"):
            assert forbidden not in source.lower(), f"outline_router 出现了 {forbidden!r}"

    def test_readonly_endpoints_work_without_provider(
        self, client: TestClient, project_id: str
    ) -> None:
        """只读接口不依赖模型：未绑定时仍然可用，不能一并 503。"""
        assert client.get(f"/api/projects/{project_id}/outline").status_code == 200
        assert client.get(f"/api/projects/{project_id}/outline/consistency").status_code == 200
        assert client.get(f"/api/projects/{project_id}/narrative-lines/stalled").status_code == 200


# ============================================================================
# 冷启动第 5、6 步
# ============================================================================


class TestColdstartVolumeEndpoint:
    def test_only_volume_level_and_pending_proposal(
        self, client: TestClient, project_id: str
    ) -> None:
        bind_provider(client, patch_payload(project_id, level="volume", covers=None,
                                           volume_number=1, patch_id="p-vol"))

        response = client.post(f"/api/projects/{project_id}/outline/coldstart/volume")

        assert response.status_code == 201, response.text
        body = response.json()
        assert body["status"] == "pending"
        assert body["request_id"]
        levels = {item["draft"]["level"] for item in body["patch"]["items"]}
        assert levels == {"volume"}
        assert body["patch"]["items"][0]["draft"]["volume_number"] == 1
        assert "确认" in body["message"]
        db = db_of(client)
        assert db.query_scalar(
            "SELECT status FROM chat_action_requests WHERE request_id=?", (body["request_id"],)
        ) == "pending"
        # 提案阶段绝不写权威资产。
        assert db.query_scalar(
            "SELECT COUNT(*) FROM bible_assets WHERE project_id=? AND asset_type='outline'",
            (project_id,),
        ) == 0

    def test_near_term_from_model_is_rejected(self, client: TestClient, project_id: str) -> None:
        """层级由服务层钉死，Agent 返回错层级必须失败而不是写进去。"""
        bind_provider(client, patch_payload(project_id, level="near_term", covers=(1, 5)))

        response = client.post(f"/api/projects/{project_id}/outline/coldstart/volume")

        assert response.status_code == 502
        assert "只允许「volume」" in detail_of(response)


class TestColdstartNearTermEndpoint:
    def test_covers_first_five_chapters_only(self, client: TestClient, project_id: str) -> None:
        bind_provider(client, patch_payload(project_id, level="near_term", covers=(1, 5)))

        response = client.post(f"/api/projects/{project_id}/outline/coldstart/near-term")

        assert response.status_code == 201, response.text
        body = response.json()
        item = body["patch"]["items"][0]
        assert item["draft"]["level"] == "near_term"
        assert (item["draft"]["covers_from"], item["draft"]["covers_to"]) == (1, 5)
        assert item["target_status"] == "plan"
        assert body["status"] == "pending"

    @pytest.mark.parametrize("covers", [(1, 8), (2, 6)])
    def test_wrong_range_is_rejected(
        self, client: TestClient, project_id: str, covers
    ) -> None:
        bind_provider(client, patch_payload(project_id, level="near_term", covers=covers))

        response = client.post(f"/api/projects/{project_id}/outline/coldstart/near-term")

        assert response.status_code == 502
        assert "只允许第 1 到 5 章" in detail_of(response)
        assert db_of(client).query_scalar(
            "SELECT COUNT(*) FROM outline_patch_proposals WHERE project_id=?", (project_id,)
        ) == 0

    def test_unknown_project_is_409_before_the_model(self, client: TestClient) -> None:
        bind_provider(client, patch_payload("no-such", level="near_term", covers=(1, 5)))

        response = client.post("/api/projects/no-such/outline/coldstart/near-term")

        assert response.status_code == 409
        assert "不存在" in detail_of(response)

    def test_inconsistent_projection_returns_structured_report(
        self, client: TestClient, project_id: str
    ) -> None:
        """投影不一致时 409 并带结构化报告，供 UI 分类引导。"""
        make_line(client, project_id, name="缺投影主线")
        bind_provider(client, patch_payload(project_id, level="near_term", covers=(1, 5)))

        response = client.post(f"/api/projects/{project_id}/outline/coldstart/near-term")

        assert response.status_code == 409
        detail = response.json()["detail"]
        assert "不一致" in detail["message"]
        assert detail["report"]["consistent"] is False
        assert detail["report"]["mismatches"][0]["kind"] == "missing_projection"


# ============================================================================
# 应用已确认 Patch
# ============================================================================


class TestApplyProposalEndpoint:
    def _pending_request(self, client: TestClient, project_id: str) -> str:
        bind_provider(client, patch_payload(project_id, level="near_term", covers=(1, 5)))
        response = client.post(f"/api/projects/{project_id}/outline/coldstart/near-term")
        assert response.status_code == 201, response.text
        return response.json()["request_id"]

    def test_unconfirmed_apply_is_rejected_in_chinese(
        self, client: TestClient, project_id: str
    ) -> None:
        request_id = self._pending_request(client, project_id)

        response = client.post(f"/api/outline/proposals/{request_id}/apply")

        assert response.status_code == 409
        message = detail_of(response)
        assert "pending" in message and "确认" in message
        assert db_of(client).query_scalar(
            "SELECT COUNT(*) FROM bible_assets WHERE project_id=? AND asset_type='outline'",
            (project_id,),
        ) == 0

    def test_confirmed_apply_writes_through_state_manager_only(
        self, client: TestClient, project_id: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """写入必须且只能经 `StateManager.apply_confirmed_outline_patch()`。"""
        request_id = self._pending_request(client, project_id)
        db = db_of(client)
        StateManager(db).confirm_action_request(request_id)

        calls: list[str] = []
        original = StateManager.apply_confirmed_outline_patch

        def spy(self, rid: str):
            calls.append(rid)
            return original(self, rid)

        monkeypatch.setattr(StateManager, "apply_confirmed_outline_patch", spy)

        response = client.post(f"/api/outline/proposals/{request_id}/apply")

        assert response.status_code == 200, response.text
        assert calls == [request_id]
        body = response.json()
        assert len(body["asset_ids"]) == 1
        assert "写入 1 条" in body["message"]
        assert db.query_scalar(
            "SELECT status FROM bible_assets WHERE asset_id=?", (body["asset_ids"][0],)
        ) == "plan"
        assert db.query_scalar(
            "SELECT applied_at FROM outline_patch_proposals WHERE request_id=?", (request_id,)
        ) is not None

    def test_double_apply_is_rejected(self, client: TestClient, project_id: str) -> None:
        request_id = self._pending_request(client, project_id)
        StateManager(db_of(client)).confirm_action_request(request_id)
        assert client.post(f"/api/outline/proposals/{request_id}/apply").status_code == 200

        response = client.post(f"/api/outline/proposals/{request_id}/apply")

        assert response.status_code == 409
        assert "已应用" in detail_of(response)
        assert db_of(client).query_scalar(
            "SELECT COUNT(*) FROM bible_assets WHERE project_id=? AND asset_type='outline'",
            (project_id,),
        ) == 1

    def test_unknown_request_is_404(self, client: TestClient) -> None:
        response = client.post("/api/outline/proposals/no-such-request/apply")

        assert response.status_code == 404
        assert "不存在" in detail_of(response)


# ============================================================================
# 投影一致性与显式重建
# ============================================================================


class TestConsistencyAndRebuild:
    def test_consistency_returns_structured_report(
        self, client: TestClient, project_id: str
    ) -> None:
        response = client.get(f"/api/projects/{project_id}/outline/consistency")

        assert response.status_code == 200
        body = response.json()
        assert body["consistent"] is True
        assert body["outline"]["mismatches"] == []
        assert body["narrative_lines"]["mismatches"] == []
        assert "一致" in body["message"]

    def test_inconsistency_is_reported_but_not_fixed(
        self, client: TestClient, project_id: str
    ) -> None:
        line_id = make_line(client, project_id, name="缺投影线")

        body = client.get(f"/api/projects/{project_id}/outline/consistency").json()

        assert body["consistent"] is False
        assert body["narrative_lines"]["mismatches"][0]["asset_id"] == line_id
        assert "不会自动修改" in body["message"]
        # 只读校验不得顺手重建。
        assert db_of(client).query_scalar("SELECT COUNT(*) FROM narrative_lines") == 0

    def test_rebuild_only_on_explicit_call(self, client: TestClient, project_id: str) -> None:
        line_id = make_line(client, project_id, name="待重建线")
        db = db_of(client)
        assert db.query_scalar("SELECT COUNT(*) FROM narrative_lines") == 0

        response = client.post(f"/api/projects/{project_id}/narrative-lines/rebuild")

        assert response.status_code == 200, response.text
        assert response.json()["rebuilt"] == [line_id]
        assert "重建 1 条" in response.json()["message"]
        assert db.query_scalar("SELECT COUNT(*) FROM narrative_lines") == 1
        # 权威资产层不受影响。
        assert db.query_scalar("SELECT COUNT(*) FROM bible_asset_history WHERE asset_id=?",
                               (line_id,)) == 1  # 只有创建那一条

    def test_rebuild_unknown_project_is_404(self, client: TestClient) -> None:
        response = client.post("/api/projects/no-such/narrative-lines/rebuild")

        assert response.status_code == 404
        assert "不存在" in detail_of(response)


# ============================================================================
# 停滞告警接口
# ============================================================================


class TestStalledLinesEndpoint:
    def test_empty_result_has_chinese_message(self, client: TestClient, project_id: str) -> None:
        body = client.get(f"/api/projects/{project_id}/narrative-lines/stalled").json()

        assert body["alerts"] == []
        assert "没有停滞" in body["message"]

    def test_unknown_project_is_404(self, client: TestClient) -> None:
        response = client.get("/api/projects/no-such/narrative-lines/stalled")

        assert response.status_code == 404
        assert "不存在" in detail_of(response)


# ============================================================================
# 三级大纲查询：不泄漏 candidate
# ============================================================================


class TestOutlineQueryEndpoint:
    def test_returns_three_levels_and_hides_candidate(
        self, client: TestClient, project_id: str
    ) -> None:
        service, state = make_outline_service(db_of(client))
        apply_now(service, state, create_outline_patch(
            project_id, patch_id="p-vol", level="volume", covers=None, volume_number=1))
        apply_now(service, state, create_outline_patch(
            project_id, patch_id="p-near", level="near_term", covers=(1, 5)))
        apply_now(service, state, create_outline_patch(
            project_id, patch_id="p-ch", level="chapter", covers=(1, 1)))
        candidate_ids = apply_now(service, state, create_outline_patch(
            project_id, patch_id="p-cand", level="near_term", covers=(6, 10),
            status="candidate"))

        body = client.get(f"/api/projects/{project_id}/outline").json()

        assert set(body["by_level"]) == {"volume", "near_term", "chapter"}
        assert len(body["by_level"]["volume"]) == 1
        assert len(body["by_level"]["near_term"]) == 1
        assert len(body["by_level"]["chapter"]) == 1
        assert candidate_ids[0] not in {row["asset_id"] for row in body["outlines"]}
        assert {row["status"] for row in body["outlines"]} == {"plan"}
        assert body["message"] == "共 3 条大纲。"

    def test_empty_result_explains_instead_of_bare_array(
        self, client: TestClient, project_id: str
    ) -> None:
        body = client.get(f"/api/projects/{project_id}/outline").json()

        assert body["outlines"] == []
        assert "没有符合当前筛选条件" in body["message"]

    def test_unknown_project_is_404(self, client: TestClient) -> None:
        response = client.get("/api/projects/no-such/outline")

        assert response.status_code == 404
        assert "不存在" in detail_of(response)

    @pytest.mark.parametrize(
        ("params", "needle"),
        [
            ({"level": "whole_book"}, "大纲层级非法"),
            ({"status": "canon_ish"}, "大纲分层非法"),
            ({"chapter_from": 9, "chapter_to": 3}, "章节范围非法"),
            ({"chapter_from": 0}, None),
        ],
    )
    def test_invalid_params_are_rejected_in_chinese(
        self, client: TestClient, project_id: str, params: dict, needle: str | None
    ) -> None:
        response = client.get(f"/api/projects/{project_id}/outline", params=params)

        assert response.status_code in (400, 422)
        if needle is not None:
            assert needle in detail_of(response)
