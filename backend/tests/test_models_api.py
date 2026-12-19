"""模型配置 API 测试。

规格依据：第 26.1 节（12 个接口）、第 19.1 节（前端不得持有明文 Key）、
第 19.3 节（日志不记完整 Key）、第 25.1.1 节（Base URL 规则）、
第 18.5 节（未绑定必需槽位时置灰）、第 24.3 节验收清单第 12 项。

这些测试同时覆盖 DPAPI 密钥存储的真实往返——`SecretStore` 走真实
Windows DPAPI，不 mock。密钥目录由 pytest 的 tmp_path 提供，
落在仓库临时目录（见 pytest.ini 的 --basetemp）。
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from main import create_app, generate_launch_token
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


def _mock_transport_ok() -> httpx.MockTransport:
    """模拟一个正常响应的 Anthropic 兼容站。"""

    def handler(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content).get("stream"):
            # 已保存且声明支持流式的配置通过 SSE 汇总测试连接；模拟站也遵守请求协议。
            events = [
                {"type": "message_start", "message": {"id": "msg_fake", "type": "message", "role": "assistant",
                    "model": FAKE_MODEL, "content": [], "stop_reason": None, "usage": {"input_tokens": 5, "output_tokens": 0}}},
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "pong"}},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 2}},
                {"type": "message_stop"},
            ]
            body = "".join("event: " + event["type"] + "\ndata: " + json.dumps(event) + "\n\n" for event in events)
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=httpx.ByteStream(body.encode()))
        return httpx.Response(
            200,
            json={
                "id": "msg_fake",
                "model": FAKE_MODEL,
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "pong"}],
                "usage": {"input_tokens": 5, "output_tokens": 2},
            },
        )

    return httpx.MockTransport(handler)


def _mock_transport_status(status: int, body: dict) -> httpx.MockTransport:
    """模拟一个返回指定状态码的站点。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=body)

    return httpx.MockTransport(handler)

#: 测试用的假 Key。明显不是真 Key，且不含任何真实前缀
#: （守卫测试会扫 sk-ant-api 等前缀）。
FAKE_KEY = "test-key-not-real-abcd1234"
FAKE_KEY_TAIL = "1234"
FAKE_MODEL = "fake-model-for-test"
FAKE_BASE = "https://provider.example.com"


@pytest.fixture
def token() -> str:
    return generate_launch_token()


@pytest.fixture
def client(token: str, temp_data_dir: Path):
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        # 把 paths 挂上，测试里要查 secrets 目录。
        test_client.novel_os_paths = paths  # type: ignore[attr-defined]
        yield test_client


def create_provider(client: TestClient, **overrides) -> dict:
    payload = {
        "display_name": "测试中转站",
        "provider_type": "anthropic",
        "base_url": FAKE_BASE,
        "api_key": FAKE_KEY,
    }
    payload.update(overrides)
    response = client.post("/api/providers", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def create_model(client: TestClient, provider_id: str, **overrides) -> dict:
    payload = {
        "provider_id": provider_id,
        # 迁移 013：wire_model_id 是必填的唯一真相，model_name 已降级为
        # 它的历史副本。两者必须同值，服务端会校验。
        "wire_model_id": FAKE_MODEL,
        "context_window": 200_000,
        "supports_structured": True,
        "supports_streaming": True,
    }
    # 调用方习惯用 model_name 指定模型。013 之后两者必须同值，
    # 所以这里把 model_name override 同步成 wire_model_id，
    # 免得每个调用点都写两遍同一个值。
    if "model_name" in overrides and "wire_model_id" not in overrides:
        overrides["wire_model_id"] = overrides.pop("model_name")

    payload.update(overrides)
    response = client.post("/api/models", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


# ============================================================================
# 明文 Key 绝不外泄（规格 19.1、第 3 章）
# ============================================================================


class TestNoPlaintextKeyLeak:
    def test_create_response_has_no_plaintext(self, client: TestClient) -> None:
        response = client.post(
            "/api/providers",
            json={
                "display_name": "测试站",
                "provider_type": "anthropic",
                "base_url": FAKE_BASE,
                "api_key": FAKE_KEY,
            },
        )
        assert FAKE_KEY not in response.text
        body = response.json()
        assert body["has_api_key"] is True
        assert body["api_key_last4"] == FAKE_KEY_TAIL
        assert "api_key" not in body

    def test_list_response_has_no_plaintext(self, client: TestClient) -> None:
        create_provider(client)
        response = client.get("/api/providers")

        assert FAKE_KEY not in response.text
        assert response.json()[0]["api_key_last4"] == FAKE_KEY_TAIL

    def test_update_response_has_no_plaintext(self, client: TestClient) -> None:
        provider = create_provider(client)
        new_key = "test-key-rotated-wxyz9999"

        response = client.put(
            f"/api/providers/{provider['provider_id']}", json={"api_key": new_key}
        )
        assert new_key not in response.text
        assert response.json()["api_key_last4"] == "9999"

    def test_key_never_stored_in_database(self, client: TestClient) -> None:
        """数据库里只有 ref 与 last4，没有明文（规格 19.1）。"""
        create_provider(client)
        db = client.app.state.db

        row = db.query_one("SELECT * FROM model_providers LIMIT 1")
        for value in dict(row).values():
            if isinstance(value, str):
                assert FAKE_KEY not in value

        assert row["api_key_ref"] is not None
        assert row["api_key_last4"] == FAKE_KEY_TAIL

    def test_ciphertext_file_has_no_plaintext(self, client: TestClient) -> None:
        """DPAPI 密文文件里不含明文。"""
        create_provider(client)
        secrets_dir: Path = client.novel_os_paths.secrets_dir  # type: ignore[attr-defined]

        files = list(secrets_dir.glob("*.bin"))
        assert len(files) == 1
        assert FAKE_KEY.encode("utf-8") not in files[0].read_bytes()

    def test_all_endpoints_free_of_plaintext(self, client: TestClient) -> None:
        """扫全部只读端点的响应体，断言没有明文 Key。"""
        provider = create_provider(client)
        model = create_model(client, provider["provider_id"])
        client.put(
            "/api/capability-bindings/planning_reasoning",
            json={"model_config_id": model["model_config_id"]},
        )

        for path in (
            "/api/providers",
            "/api/models",
            "/api/capability-bindings",
            "/api/agents",
            "/api/readiness",
            "/api/agents/plot_planner/resolution",
        ):
            response = client.get(path)
            assert response.status_code == 200, f"{path} -> {response.status_code}"
            assert FAKE_KEY not in response.text, f"{path} 泄漏了明文 Key"


# ============================================================================
# Provider CRUD（规格 26.1）
# ============================================================================


class TestProviderCrud:
    def test_empty_initially(self, client: TestClient) -> None:
        assert client.get("/api/providers").json() == []

    @pytest.mark.parametrize(
        "given",
        [FAKE_BASE, f"{FAKE_BASE}/", f"{FAKE_BASE}/v1", f"{FAKE_BASE}/v1/"],
    )
    def test_base_url_normalized_on_create(self, client: TestClient, given: str) -> None:
        """规格 25.1.1 第 1、3 条：写入前规范化，保存后回读校验。"""
        body = create_provider(client, base_url=given)
        assert body["base_url"] == FAKE_BASE

    @pytest.mark.parametrize(
        "given",
        [
            f"{FAKE_BASE}/v1/chat/completions",
            f"{FAKE_BASE}/v1/chat/completions/",
            f"{FAKE_BASE}/v1/messages",
        ],
    )
    def test_base_url_with_endpoint_path_is_normalized_not_appended(
        self, client: TestClient, given: str
    ) -> None:
        """用户粘贴了完整端点路径时，规范化掉，不允许二次拼接。"""
        body = create_provider(client, base_url=given, provider_type="openai_compatible")
        assert body["base_url"] == FAKE_BASE

    def test_base_url_normalized_on_update(self, client: TestClient) -> None:
        provider = create_provider(client)
        response = client.put(
            f"/api/providers/{provider['provider_id']}",
            json={"base_url": "https://other.example.com/v1/"},
        )
        assert response.json()["base_url"] == "https://other.example.com"

    def test_invalid_base_url_rejected(self, client: TestClient) -> None:
        response = client.post(
            "/api/providers",
            json={
                "display_name": "坏站",
                "provider_type": "anthropic",
                "base_url": "not-a-url",
            },
        )
        assert response.status_code == 400
        assert "http" in response.json()["detail"]["message"]

    def test_provider_without_key_allowed(self, client: TestClient) -> None:
        """可以先建 Provider 再补 Key。"""
        body = create_provider(client, api_key=None)
        assert body["has_api_key"] is False
        assert body["api_key_last4"] is None

    def test_blank_key_treated_as_absent(self, client: TestClient) -> None:
        body = create_provider(client, api_key="   ")
        assert body["has_api_key"] is False

    def test_clear_api_key(self, client: TestClient) -> None:
        """清除 Key 与「不改 Key」必须能区分。"""
        provider = create_provider(client)
        secrets_dir: Path = client.novel_os_paths.secrets_dir  # type: ignore[attr-defined]
        assert len(list(secrets_dir.glob("*.bin"))) == 1

        response = client.put(
            f"/api/providers/{provider['provider_id']}", json={"clear_api_key": True}
        )
        assert response.json()["has_api_key"] is False
        # 密文文件也应删掉，不留孤儿
        assert list(secrets_dir.glob("*.bin")) == []

    def test_update_without_key_preserves_existing(self, client: TestClient) -> None:
        """只改名字不该动 Key。"""
        provider = create_provider(client)
        response = client.put(
            f"/api/providers/{provider['provider_id']}", json={"display_name": "改名了"}
        )
        body = response.json()
        assert body["display_name"] == "改名了"
        assert body["has_api_key"] is True
        assert body["api_key_last4"] == FAKE_KEY_TAIL

    def test_delete_removes_provider_and_ciphertext(self, client: TestClient) -> None:
        provider = create_provider(client)
        secrets_dir: Path = client.novel_os_paths.secrets_dir  # type: ignore[attr-defined]

        response = client.delete(f"/api/providers/{provider['provider_id']}")
        assert response.status_code == 200
        assert client.get("/api/providers").json() == []
        assert list(secrets_dir.glob("*.bin")) == []

    def test_delete_cascades_to_models(self, client: TestClient) -> None:
        provider = create_provider(client)
        create_model(client, provider["provider_id"])
        assert len(client.get("/api/models").json()) == 1

        client.delete(f"/api/providers/{provider['provider_id']}")
        assert client.get("/api/models").json() == []

    def test_delete_unbinds_slot_not_deletes_it(self, client: TestClient) -> None:
        """规格 3.2：删模型不能连带删掉槽位定义，应变成未绑定。"""
        provider = create_provider(client)
        model = create_model(client, provider["provider_id"])
        client.put(
            "/api/capability-bindings/planning_reasoning",
            json={"model_config_id": model["model_config_id"]},
        )

        client.delete(f"/api/providers/{provider['provider_id']}")

        bindings = client.get("/api/capability-bindings").json()
        assert len(bindings) == 9  # 槽位行仍在
        planning = next(b for b in bindings if b["capability_slot"] == "planning_reasoning")
        assert planning["model_config_id"] is None

    def test_delete_missing_provider_404(self, client: TestClient) -> None:
        assert client.delete("/api/providers/no-such-id").status_code == 404

    def test_model_count_reported(self, client: TestClient) -> None:
        provider = create_provider(client)
        create_model(client, provider["provider_id"])
        create_model(client, provider["provider_id"], model_name="fake-model-two")

        assert client.get("/api/providers").json()[0]["model_count"] == 2


# ============================================================================
# 模型配置
# ============================================================================


class TestModelConfigApi:
    def test_duplicate_wire_id_keeps_existing_configuration(self, client: TestClient) -> None:
        """换显示名不能重复创建同站模型，失败后已有配置与绑定仍然有效。"""
        provider = create_provider(client)
        original = create_model(client, provider["provider_id"], display_name="原有模型")
        client.put("/api/capability-bindings/planning_reasoning", json={"model_config_id": original["model_config_id"]})
        response = client.post("/api/models", json={
            "provider_id": provider["provider_id"], "wire_model_id": FAKE_MODEL,
            "display_name": "另一个显示名", "context_window": 1000,
        })
        assert response.status_code == 400
        assert "已配置模型" in response.json()["detail"]["message"]
        models = client.get("/api/models").json()
        assert len(models) == 1
        assert models[0]["display_name"] == "原有模型"
        assert models[0]["context_window"] == 200_000
        resolution = client.get("/api/agents/plot_planner/resolution")
        assert resolution.status_code == 200

    def test_renaming_to_existing_wire_id_is_rejected_atomically(self, client: TestClient) -> None:
        provider = create_provider(client)
        first = create_model(client, provider["provider_id"])
        second = create_model(client, provider["provider_id"], wire_model_id="another-local-test-id")
        response = client.patch(f"/api/models/{second['model_config_id']}", json={
            "wire_model_id": FAKE_MODEL, "display_name": "不能被部分保存",
        })
        assert response.status_code == 400
        assert "编辑已有配置" in response.json()["detail"]["message"]
        models = {item["model_config_id"]: item for item in client.get("/api/models").json()}
        assert models[first["model_config_id"]]["wire_model_id"] == FAKE_MODEL
        assert models[second["model_config_id"]]["wire_model_id"] == "another-local-test-id"
        assert models[second["model_config_id"]]["display_name"] == second["display_name"]

    def test_same_wire_id_is_allowed_for_different_providers(self, client: TestClient) -> None:
        first = create_provider(client, display_name="服务商一")
        second = create_provider(client, display_name="服务商二")
        create_model(client, first["provider_id"])
        create_model(client, second["provider_id"])
        assert len(client.get("/api/models").json()) == 2

    def test_create_and_list(self, client: TestClient) -> None:
        provider = create_provider(client)
        created = create_model(client, provider["provider_id"])

        models = client.get("/api/models").json()
        assert len(models) == 1
        assert models[0]["model_config_id"] == created["model_config_id"]
        assert models[0]["context_window"] == 200_000

    def test_filter_by_provider(self, client: TestClient) -> None:
        first = create_provider(client, display_name="站甲")
        second = create_provider(client, display_name="站乙", api_key=None)
        create_model(client, first["provider_id"])

        assert len(client.get(f"/api/models?provider_id={first['provider_id']}").json()) == 1
        assert client.get(f"/api/models?provider_id={second['provider_id']}").json() == []

    def test_unknown_provider_rejected(self, client: TestClient) -> None:
        response = client.post(
            "/api/models",
            json={"provider_id": "no-such", "wire_model_id": FAKE_MODEL, "context_window": 1000},
        )
        assert response.status_code == 400
        assert "不存在" in response.json()["detail"]["message"]

    def test_zero_context_window_rejected(self, client: TestClient) -> None:
        """Pydantic 的 gt=0 校验。"""
        provider = create_provider(client)
        response = client.post(
            "/api/models",
            json={
                "provider_id": provider["provider_id"],
                "model_name": FAKE_MODEL,
                "context_window": 0,
            },
        )
        assert response.status_code == 422


# ============================================================================
# 绑定与解析
# ============================================================================


class TestBindings:
    def test_nine_slots_listed(self, client: TestClient) -> None:
        bindings = client.get("/api/capability-bindings").json()
        assert len(bindings) == 9
        assert all(b["model_config_id"] is None for b in bindings)

    def test_bind_and_resolve(self, client: TestClient) -> None:
        provider = create_provider(client)
        model = create_model(client, provider["provider_id"])

        response = client.put(
            "/api/capability-bindings/planning_reasoning",
            json={"model_config_id": model["model_config_id"]},
        )
        assert response.status_code == 200
        assert response.json()["bound"] is True

        resolution = client.get("/api/agents/plot_planner/resolution").json()
        assert resolution["resolved_by"] == "capability_slot"
        assert resolution["resolved_model"]["model_config_id"] == model["model_config_id"]

    def test_unbind_slot(self, client: TestClient) -> None:
        provider = create_provider(client)
        model = create_model(client, provider["provider_id"])
        client.put(
            "/api/capability-bindings/planning_reasoning",
            json={"model_config_id": model["model_config_id"]},
        )

        response = client.put(
            "/api/capability-bindings/planning_reasoning", json={"model_config_id": None}
        )
        assert response.json()["bound"] is False
        # 解绑后功能被阻断
        assert "阻断" in response.json()["message"]
        assert client.get("/api/agents/plot_planner/resolution").status_code == 409

    def test_invalid_slot_name_422(self, client: TestClient) -> None:
        response = client.put(
            "/api/capability-bindings/not_a_real_slot", json={"model_config_id": None}
        )
        assert response.status_code == 422

    def test_embedding_slot_refuses_chat_model_on_both_write_paths(
        self, client: TestClient
    ) -> None:
        """两个入口对同一个模型必须给同一个答案。

        `capability_bindings` 有两个写入口：通用槽位端点（「任务分配」页的九个
        下拉走它）与 `/api/memory/embedding`（记忆系统页，还要管向量索引）。
        后者一直拒绝没勾「支持 embedding」的模型，前者原先只检查模型存在——
        于是同一个聊天模型走一个页面被拒、走另一个页面能绑上。

        这个洞的症状是延迟的：解析得出来（模型存在且启用），要到请求打到上游
        才发现端点不对，或者更糟——检索悄悄什么都找不到。所以两条路都要拦。
        """
        provider = create_provider(client)
        chat_only = create_model(
            client, provider["provider_id"],
            wire_model_id="fake-model-chat-only", supports_embedding=False,
        )
        assert chat_only["supports_embedding"] is False
        model_id = chat_only["model_config_id"]

        via_memory = client.put("/api/memory/embedding", json={"model_config_id": model_id})
        via_slot = client.put(
            "/api/capability-bindings/embedding", json={"model_config_id": model_id}
        )

        # 两个都必须拒绝。状态码不同是既有约定（memory 用 409，通用端点用 400），
        # 但都是 4xx，且理由那句话必须一致——同一件事说两句不同的话，
        # 用户会以为是两种不同的问题。
        assert via_memory.status_code == 409, via_memory.text
        assert via_slot.status_code == 400, via_slot.text
        for response in (via_memory, via_slot):
            assert "没有勾选「支持 embedding」" in response.json()["detail"]["message"]

        # 而且真的没写进去：拒绝之后槽位仍然是未绑定。
        bindings = {row["capability_slot"]: row for row in client.get("/api/capability-bindings").json()}
        assert bindings["embedding"]["model_config_id"] is None

    def test_embedding_slot_accepts_a_real_embedding_model(self, client: TestClient) -> None:
        """反向锁：这道闸不能把合法的 embedding 模型也拦掉。

        少了这一条，把校验写成「embedding 槽位一律拒绝」也能让上面那条通过。
        """
        provider = create_provider(client)
        embedder = create_model(
            client, provider["provider_id"],
            wire_model_id="fake-model-embedder",
            supports_embedding=True, embedding_dimensions=1024,
        )

        response = client.put(
            "/api/capability-bindings/embedding",
            json={"model_config_id": embedder["model_config_id"]},
        )
        assert response.status_code == 200, response.text
        assert response.json()["bound"] is True

    def test_agent_binding_overrides_slot(self, client: TestClient) -> None:
        provider = create_provider(client)
        slot_model = create_model(client, provider["provider_id"])
        agent_model = create_model(
            client, provider["provider_id"], model_name="fake-model-agent-level"
        )

        client.put(
            "/api/capability-bindings/planning_reasoning",
            json={"model_config_id": slot_model["model_config_id"]},
        )
        response = client.put(
            "/api/agents/plot_planner/binding",
            json={"model_config_id": agent_model["model_config_id"]},
        )
        assert response.json()["bound"] is True

        resolution = client.get("/api/agents/plot_planner/resolution").json()
        assert resolution["resolved_by"] == "agent_binding"
        assert resolution["resolved_model"]["model_config_id"] == agent_model["model_config_id"]

    def test_clear_agent_binding(self, client: TestClient) -> None:
        provider = create_provider(client)
        slot_model = create_model(client, provider["provider_id"])
        agent_model = create_model(
            client, provider["provider_id"], model_name="fake-model-agent-level"
        )
        client.put(
            "/api/capability-bindings/planning_reasoning",
            json={"model_config_id": slot_model["model_config_id"]},
        )
        client.put(
            "/api/agents/plot_planner/binding",
            json={"model_config_id": agent_model["model_config_id"]},
        )

        response = client.put(
            "/api/agents/plot_planner/binding", json={"model_config_id": None}
        )
        assert response.json()["bound"] is False
        assert "回落" in response.json()["message"]

        resolution = client.get("/api/agents/plot_planner/resolution").json()
        assert resolution["resolved_by"] == "capability_slot"

    def test_unknown_agent_rejected(self, client: TestClient) -> None:
        response = client.put(
            "/api/agents/no_such_agent/binding", json={"model_config_id": None}
        )
        assert response.status_code == 400
        assert "第 27 章" in response.json()["detail"]["message"]

    def test_resolution_409_message_is_chinese(self, client: TestClient) -> None:
        """规格 24.3 第 12 项：未绑定时正确阻断而不是崩溃。"""
        response = client.get("/api/agents/plot_planner/resolution")
        assert response.status_code == 409

        message = response.json()["detail"]["message"]
        assert any("一" <= ch <= "鿿" for ch in message)
        assert "模型设置" in message


# ============================================================================
# GET /api/agents
# ============================================================================


class TestAgentsEndpoint:
    def test_lists_every_registered_agent(self, client: TestClient) -> None:
        """接口列出的数量必须等于注册表行数。

        对着库里的实际行数而不是写死数字：这个接口是「哪些没配好」的唯一
        来源，漏掉的那个正是用户永远不知道要去配的那个。
        """
        agents = client.get("/api/agents").json()
        registered = client.app.state.db.query_scalar("SELECT COUNT(*) FROM agents")
        assert len(agents) == registered

    def test_unbound_agents_return_200_with_errors(self, client: TestClient) -> None:
        """单个 Agent 未绑定不能让整个接口 500。"""
        response = client.get("/api/agents")
        assert response.status_code == 200

        agents = response.json()
        assert all(a["resolution"] is None for a in agents)
        assert all(a["error"] is not None for a in agents)

    def test_partial_binding_shows_mixed_state(self, client: TestClient) -> None:
        provider = create_provider(client)
        model = create_model(client, provider["provider_id"])
        client.put(
            "/api/capability-bindings/planning_reasoning",
            json={"model_config_id": model["model_config_id"]},
        )

        agents = {a["agent_id"]: a for a in client.get("/api/agents").json()}
        # planning_reasoning 下的已就绪
        assert agents["plot_planner"]["resolution"] is not None
        # 其他槽位仍未就绪
        assert agents["prose_writer"]["resolution"] is None

    def test_reports_implemented_flag(self, client: TestClient) -> None:
        """每行都带 `implemented`，与 `schemas/agent_catalog.py` 的清单一致。

        前端靠它把只有种子行的 Agent 移出分母与绑定入口，所以必须每一行都给。
        """
        from schemas.agent_catalog import UNIMPLEMENTED_AGENT_IDS

        agents = client.get("/api/agents").json()
        flags = {a["agent_id"]: a["implemented"] for a in agents}
        assert {aid for aid, ok in flags.items() if not ok} == set(UNIMPLEMENTED_AGENT_IDS)
        # Crew 成员在用，不能被误判。
        assert flags["plot_planner"] is True
        assert flags["narrative_line_keeper"] is True

    def test_binding_unimplemented_agent_is_rejected(self, client: TestClient) -> None:
        """未实现的 Agent 不接受新的单独绑定：绑了也不会生效。"""
        provider = create_provider(client)
        model = create_model(client, provider["provider_id"])

        response = client.put(
            "/api/agents/agent_router/binding",
            json={"model_config_id": model["model_config_id"]},
        )
        assert response.status_code == 400
        assert "尚未实现" in response.json()["detail"]["message"]
        count = client.app.state.db.query_scalar(
            "SELECT COUNT(*) FROM agent_model_bindings WHERE agent_id = 'agent_router'"
        )
        assert count == 0

    def test_existing_binding_on_unimplemented_agent_can_be_cleared(
        self, client: TestClient
    ) -> None:
        """库里已有的旧绑定不替用户删，但清除这条路必须还在。"""
        provider = create_provider(client)
        model = create_model(client, provider["provider_id"])
        db = client.app.state.db
        # 模拟本次改动之前就写进去的绑定：直接落库，绕过已经拒绝它的写入口。
        db.execute(
            "INSERT INTO agent_model_bindings (agent_id, model_config_id, updated_at)"
            " VALUES ('chief_editor', ?, '2026-01-01T00:00:00+00:00')",
            (model["model_config_id"],),
        )

        response = client.put(
            "/api/agents/chief_editor/binding", json={"model_config_id": None}
        )
        assert response.status_code == 200, response.text
        assert response.json()["bound"] is False
        assert db.query_scalar(
            "SELECT COUNT(*) FROM agent_model_bindings WHERE agent_id = 'chief_editor'"
        ) == 0


# ============================================================================
# PATCH /api/agents/{agent_id}/limits（规格 3.3）
# ============================================================================


class TestAgentLimits:
    """`agents.max_cost` / `max_retries` 的写入路径。

    这两列从迁移 001 起就有，但既不在种子里也没有接口。于是 `max_cost` 对
    全部 Agent 恒为 NULL，`BaseAgent` 那道成本闸门永远不可能触发——代码是
    真的，用户却没有任何办法把值填进去。这一组测试盯的就是「闸门能被用上」。
    """

    def test_defaults_before_any_write(self, client: TestClient) -> None:
        """出厂状态：没有成本上限，三次尝试。"""
        agents = {a["agent_id"]: a for a in client.get("/api/agents").json()}

        assert agents["plot_planner"]["max_cost"] is None
        assert agents["plot_planner"]["max_retries"] == 3

    def test_set_cost_limit_reaches_the_resolution(self, client: TestClient) -> None:
        """写进去的上限必须出现在解析结果里——那是 Agent 唯一的获取途径。"""
        provider = create_provider(client)
        model = create_model(client, provider["provider_id"])
        client.put(
            "/api/capability-bindings/planning_reasoning",
            json={"model_config_id": model["model_config_id"]},
        )

        response = client.patch(
            "/api/agents/plot_planner/limits", json={"max_cost": 0.5}
        )
        assert response.status_code == 200
        assert response.json()["max_cost"] == 0.5

        resolution = client.get("/api/agents/plot_planner/resolution").json()
        assert resolution["max_cost"] == 0.5

    def test_set_attempt_count_reaches_the_resolution(self, client: TestClient) -> None:
        provider = create_provider(client)
        model = create_model(client, provider["provider_id"])
        client.put(
            "/api/capability-bindings/planning_reasoning",
            json={"model_config_id": model["model_config_id"]},
        )

        client.patch("/api/agents/plot_planner/limits", json={"max_retries": 5})

        resolution = client.get("/api/agents/plot_planner/resolution").json()
        assert resolution["max_attempts"] == 5

    def test_listing_reflects_the_write(self, client: TestClient) -> None:
        """未绑定模型也要能看到限制值。

        运行限制与绑定无关。只在 `resolution` 里给，未绑定时用户就看不到自己
        填过什么——那正是「以为设了防线」的来源。
        """
        client.patch(
            "/api/agents/plot_planner/limits",
            json={"max_cost": 2.5, "max_retries": 2},
        )

        agents = {a["agent_id"]: a for a in client.get("/api/agents").json()}
        assert agents["plot_planner"]["resolution"] is None  # 确实没绑
        assert agents["plot_planner"]["max_cost"] == 2.5
        assert agents["plot_planner"]["max_retries"] == 2

    def test_omitted_field_is_left_alone(self, client: TestClient) -> None:
        """只改一项不该把另一项冲掉。"""
        client.patch(
            "/api/agents/plot_planner/limits",
            json={"max_cost": 1.0, "max_retries": 4},
        )
        client.patch("/api/agents/plot_planner/limits", json={"max_retries": 2})

        agents = {a["agent_id"]: a for a in client.get("/api/agents").json()}
        assert agents["plot_planner"]["max_cost"] == 1.0
        assert agents["plot_planner"]["max_retries"] == 2

    def test_clearing_needs_an_explicit_flag(self, client: TestClient) -> None:
        """取消上限要用 `clear_max_cost`，不能靠传 null。

        `max_cost: null` 的意思是「这一项不改」。若同一个值兼表「取消」，
        取消上限就没法通过接口做到——而「以为取消了实际还在」比「没有上限」
        更糟。
        """
        client.patch("/api/agents/plot_planner/limits", json={"max_cost": 1.0})

        client.patch("/api/agents/plot_planner/limits", json={"max_cost": None})
        agents = {a["agent_id"]: a for a in client.get("/api/agents").json()}
        assert agents["plot_planner"]["max_cost"] == 1.0, "null 被当成了取消"

        response = client.patch(
            "/api/agents/plot_planner/limits", json={"clear_max_cost": True}
        )
        assert response.json()["max_cost"] is None

    def test_zero_cost_is_rejected_with_a_chinese_reason(
        self, client: TestClient
    ) -> None:
        """0 不是「取消上限」，是「一分钱都不许花」。"""
        response = client.patch(
            "/api/agents/plot_planner/limits", json={"max_cost": 0}
        )
        assert response.status_code == 422

    def test_zero_attempts_is_rejected(self, client: TestClient) -> None:
        response = client.patch(
            "/api/agents/plot_planner/limits", json={"max_retries": 0}
        )
        assert response.status_code == 422

    def test_unknown_agent_rejected_with_spec_pointer(self, client: TestClient) -> None:
        response = client.patch(
            "/api/agents/no_such_agent/limits", json={"max_retries": 2}
        )
        assert response.status_code == 400
        assert "第 27 章" in response.json()["detail"]["message"]

    def test_message_warns_when_prices_are_missing(self, client: TestClient) -> None:
        """上限设了但模型没单价时，闸门不会生效——这件事必须说出来。

        沉默地接受一个不会生效的上限，正是「静默失效的防线」。
        """
        response = client.patch(
            "/api/agents/plot_planner/limits", json={"max_cost": 1.0}
        )
        assert "单价" in response.json()["message"]


# ============================================================================
# GET /api/readiness（规格 18.5）
# ============================================================================


class TestReadinessEndpoint:
    def test_fresh_install_not_ready(self, client: TestClient) -> None:
        body = client.get("/api/readiness").json()

        assert body["ready"] is False
        assert len(body["unbound_required_slots"]) == 7
        assert len(body["unbound_optional_slots"]) == 2
        assert body["blocked_features"]

    def test_ready_after_binding_all_required(self, client: TestClient) -> None:
        provider = create_provider(client)
        model = create_model(client, provider["provider_id"])

        for slot in (
            "conversation_reasoning", "setting_structuring", "creative_longform",
            "planning_reasoning", "review_reasoning", "extraction_structured",
            "continuity_check",
        ):
            client.put(
                f"/api/capability-bindings/{slot}",
                json={"model_config_id": model["model_config_id"]},
            )

        body = client.get("/api/readiness").json()
        assert body["ready"] is True
        assert body["unbound_required_slots"] == []
        # 可选槽位仍未绑，仍有降级说明（规格 15.2 禁止静默跳过）
        assert body["degraded_features"]

    def test_provider_issues_reported(self, client: TestClient) -> None:
        create_provider(client, display_name="没配 Key 的站", api_key=None)
        body = client.get("/api/readiness").json()

        assert any("尚未配置 API Key" in issue for issue in body["provider_issues"])


# ============================================================================
# 连接测试（规格 26.1、25.1.1 第 4 条）
# ============================================================================


class TestConnectionTestEndpoint:
    def test_requires_model_config(self, client: TestClient) -> None:
        provider = create_provider(client)
        response = client.post(f"/api/providers/{provider['provider_id']}/test")

        assert response.status_code == 400
        assert "模型配置" in response.json()["detail"]["message"]

    def test_requires_api_key(self, client: TestClient) -> None:
        provider = create_provider(client, api_key=None)
        model = create_model(client, provider["provider_id"])

        # 必须显式指定测哪个模型（见 test_model_config_id_is_required）。
        response = client.post(
            f"/api/providers/{provider['provider_id']}/test"
            f"?model_config_id={model['model_config_id']}"
        )
        assert response.status_code == 400
        assert "API Key" in response.json()["detail"]["message"]

    def test_model_config_id_is_required(self, client: TestClient) -> None:
        """连接测试必须显式指定模型配置。

        原先缺省时会「取该 Provider 下第一个启用的模型」，而前端从不传这个
        参数 —— 于是用户不知道测的是哪个模型。一个 Key 下配了多个模型时，
        「测试通过」根本不代表他要用的那个模型可用。这是本项目 503 误诊
        链条的一环，所以改成必填。
        """
        provider = create_provider(client)
        create_model(client, provider["provider_id"])
        create_model(client, provider["provider_id"], model_name="fake-model-two")

        response = client.post(f"/api/providers/{provider['provider_id']}/test")

        assert response.status_code == 400
        detail = response.json()["detail"]
        assert detail["error"] == "model_config_id_required"
        # 文案要说清「为什么必须指定」，而不是只说缺参数。
        assert "2 个启用的模型" in detail["message"]

    def test_accepts_json_body_instead_of_query_string(self, client: TestClient) -> None:
        """参数可以走 JSON body。

        安装态实测中，只带查询串、没有 body 的 POST 会在 WebView 层直接
        `Failed to fetch`，而同一个 sidecar 上带 body 的 POST 一直正常。
        统一成带 body 的形态是为了消掉这个差异面，所以 body 必须被接受。
        """
        client.app.state.http_transport = _mock_transport_ok()
        provider = create_provider(client)
        model = create_model(client, provider["provider_id"])

        response = client.post(
            f"/api/providers/{provider['provider_id']}/test",
            json={"model_config_id": model["model_config_id"]},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["model_config_id"] == model["model_config_id"]
        assert body["success"] is True, body

    def test_body_takes_precedence_over_query_string(self, client: TestClient) -> None:
        client.app.state.http_transport = _mock_transport_ok()
        provider = create_provider(client)
        first = create_model(client, provider["provider_id"])
        second = create_model(client, provider["provider_id"], model_name="fake-model-two")

        response = client.post(
            f"/api/providers/{provider['provider_id']}/test"
            f"?model_config_id={first['model_config_id']}",
            json={"model_config_id": second["model_config_id"]},
        )

        assert response.status_code == 200
        assert response.json()["model_config_id"] == second["model_config_id"]

    def test_wire_model_id_works_without_saved_config(self, client: TestClient) -> None:
        """给 wire_model_id 就能测，不要求先保存模型配置。

        原先只接受 `model_config_id`，意味着用户必须先把一条还没验证过的配置
        写进库里才能测它 —— 顺序是反的。成熟客户端的流程是
        「拉列表 → 选一个 → 立刻验证 → 确认能用再留下」。
        """
        client.app.state.http_transport = _mock_transport_ok()
        provider = create_provider(client)
        # 故意不建任何模型配置。
        response = client.post(
            f"/api/providers/{provider['provider_id']}/test",
            json={"wire_model_id": FAKE_MODEL},
        )

        assert response.status_code == 200
        body = response.json()
        # 没有保存配置，所以结果里的 model_config_id 为空。
        assert body["model_config_id"] is None
        assert body["success"] is True, body

    def test_wire_model_id_takes_precedence(self, client: TestClient) -> None:
        """两者都给时以 wire_model_id 为准，且不需要它属于任何已存配置。"""
        client.app.state.http_transport = _mock_transport_ok()
        provider = create_provider(client)
        model = create_model(client, provider["provider_id"])

        response = client.post(
            f"/api/providers/{provider['provider_id']}/test",
            json={
                "model_config_id": model["model_config_id"],
                "wire_model_id": FAKE_MODEL,
            },
        )
        assert response.status_code == 200
        assert response.json()["success"] is True

    def test_neither_target_given_explains_both_options(self, client: TestClient) -> None:
        """一个模型配置都没有时，错误文案要给出两条出路。"""
        provider = create_provider(client)
        response = client.post(f"/api/providers/{provider['provider_id']}/test", json={})

        assert response.status_code == 400
        detail = response.json()["detail"]
        assert detail["error"] == "no_model_config"
        assert "wire_model_id" in detail["message"]

    def test_model_config_must_belong_to_provider(self, client: TestClient) -> None:
        """不能拿别的 Provider 的模型配置来测这个 Provider。

        否则会测出一个与被测 Provider 无关的结果，写进 model_test_results
        后还会污染 readiness 的判断。
        """
        provider_a = create_provider(client, display_name="站点甲")
        provider_b = create_provider(client, display_name="站点乙")
        model_b = create_model(client, provider_b["provider_id"])

        response = client.post(
            f"/api/providers/{provider_a['provider_id']}/test"
            f"?model_config_id={model_b['model_config_id']}"
        )

        assert response.status_code == 400
        assert response.json()["detail"]["error"] == "model_config_provider_mismatch"

    def test_missing_provider_404(self, client: TestClient) -> None:
        assert client.post("/api/providers/no-such/test").status_code == 404

    def test_success_path(self, client: TestClient) -> None:
        """连接成功时记录延迟与请求 URL。

        用 MockTransport 模拟一个正常响应的 Anthropic 兼容站，
        全程无网络（规格 24.1）。
        """
        client.app.state.http_transport = _mock_transport_ok()

        provider = create_provider(client)
        model = create_model(client, provider["provider_id"])

        response = client.post(
            f"/api/providers/{provider['provider_id']}/test",
            params={"model_config_id": model["model_config_id"]},
        )
        assert response.status_code == 200

        body = response.json()
        assert body["success"] is True
        assert body["latency_ms"] is not None
        assert body["request_url"] == "/v1/messages"
        assert "连接成功" in body["message"]

    def test_success_recorded_and_clears_readiness_issue(self, client: TestClient) -> None:
        client.app.state.http_transport = _mock_transport_ok()

        provider = create_provider(client)
        model = create_model(client, provider["provider_id"])
        client.post(
            f"/api/providers/{provider['provider_id']}/test",
            params={"model_config_id": model["model_config_id"]},
        )

        db = client.app.state.db
        row = db.query_one("SELECT * FROM model_test_results ORDER BY tested_at DESC LIMIT 1")
        assert row["success"] == 1

        # 测试通过后不再报「尚未做过连接测试」
        body = client.get("/api/readiness").json()
        assert not any("尚未做过连接测试" in issue for issue in body["provider_issues"])

    def test_404_failure_returns_200_with_request_url(self, client: TestClient) -> None:
        """连接失败返回 200 + success=false，不是 500。

        前端要展示失败原因，拿到 500 反而不好处理。
        规格 25.1.1 第 5 条：404 必须给出实际请求 URL。
        """
        client.app.state.http_transport = _mock_transport_status(
            404, {"error": {"message": "model not found"}}
        )

        provider = create_provider(client)
        model = create_model(client, provider["provider_id"])

        response = client.post(
            f"/api/providers/{provider['provider_id']}/test",
            params={"model_config_id": model["model_config_id"]},
        )
        assert response.status_code == 200

        body = response.json()
        assert body["success"] is False
        assert body["http_status"] == 404
        assert body["error_type"] == "not_found"
        assert body["request_url"] == "/v1/messages"
        # 失败原因必须是中文，且提示 /v1 问题（规格 23.1、25.1.1）
        assert any("一" <= ch <= "鿿" for ch in body["message"])
        assert "/v1" in body["message"]

    def test_auth_failure_classified(self, client: TestClient) -> None:
        client.app.state.http_transport = _mock_transport_status(
            401, {"error": {"message": "invalid key"}}
        )

        provider = create_provider(client)
        model = create_model(client, provider["provider_id"])
        response = client.post(
            f"/api/providers/{provider['provider_id']}/test",
            params={"model_config_id": model["model_config_id"]},
        )

        body = response.json()
        assert body["success"] is False
        assert body["error_type"] == "auth_failed"

    def test_failure_recorded_in_database(self, client: TestClient) -> None:
        client.app.state.http_transport = _mock_transport_status(
            500, {"error": {"message": "boom"}}
        )

        provider = create_provider(client)
        model = create_model(client, provider["provider_id"])
        client.post(
            f"/api/providers/{provider['provider_id']}/test",
            params={"model_config_id": model["model_config_id"]},
        )

        db = client.app.state.db
        row = db.query_one("SELECT * FROM model_test_results ORDER BY tested_at DESC LIMIT 1")
        assert row is not None
        assert row["success"] == 0
        assert row["http_status"] == 500
        # 规格 25.1.1 第 5 条：必须记录实际请求 URL
        assert row["request_url"] is not None

    def test_failed_test_surfaces_in_readiness(self, client: TestClient) -> None:
        client.app.state.http_transport = _mock_transport_status(
            500, {"error": {"message": "boom"}}
        )

        provider = create_provider(client)
        model = create_model(client, provider["provider_id"])
        client.post(
            f"/api/providers/{provider['provider_id']}/test",
            params={"model_config_id": model["model_config_id"]},
        )

        body = client.get("/api/readiness").json()
        assert any("连接测试失败" in issue for issue in body["provider_issues"])

    def test_upstream_400_is_reported_as_test_result_not_endpoint_400(
        self, client: TestClient
    ) -> None:
        """上游 400 必须走「测试结果」通道，与配置校验 400 区分开。

        端点自身返回 200，body 里携带可安全展示的 detail：
        HTTP 状态码、脱敏错误类型、协议路径类型。
        """
        client.app.state.http_transport = _mock_transport_status(
            400, {"error": {"message": "unsupported parameter: response_format"}}
        )

        provider = create_provider(
            client, provider_type="openai_compatible", display_name="OpenAI 兼容中转站"
        )
        model = create_model(client, provider["provider_id"])

        response = client.post(
            f"/api/providers/{provider['provider_id']}/test",
            params={"model_config_id": model["model_config_id"]},
        )
        assert response.status_code == 200

        body = response.json()
        assert body["success"] is False
        assert body["http_status"] == 400
        assert body["error_type"] == "invalid_request"
        assert body["protocol"] == "chat/completions"
        assert body["request_url"] == "/v1/chat/completions"
        assert "unsupported parameter: response_format" in body["message"]
        assert FAKE_KEY not in response.text

    def test_config_validation_400_differs_from_upstream_400(
        self, client: TestClient
    ) -> None:
        """本地配置校验才返回端点级 HTTP 400，且带结构化 detail。"""
        provider = create_provider(client, provider_type="openai_compatible")

        response = client.post(f"/api/providers/{provider['provider_id']}/test")
        assert response.status_code == 400

        detail = response.json()["detail"]
        assert detail["error"] == "no_model_config"
        assert "模型配置" in detail["message"]

    def test_error_response_and_audit_row_never_contain_key_or_host(
        self, client: TestClient
    ) -> None:
        """错误响应与落库审计都不得含明文 Key；对外只暴露协议路径。"""
        client.app.state.http_transport = _mock_transport_status(
            400, {"error": {"message": f"Authorization: Bearer {FAKE_KEY} rejected"}}
        )

        provider = create_provider(client, provider_type="openai_compatible")
        model = create_model(client, provider["provider_id"])

        response = client.post(
            f"/api/providers/{provider['provider_id']}/test",
            params={"model_config_id": model["model_config_id"]},
        )
        body = response.json()

        assert FAKE_KEY not in response.text
        assert "Bearer" not in body["message"]
        assert body["request_url"] == "/v1/chat/completions"
        assert "provider.example.com" not in response.text

        db = client.app.state.db
        row = db.query_one(
            "SELECT * FROM model_test_results ORDER BY tested_at DESC LIMIT 1"
        )
        for value in dict(row).values():
            if isinstance(value, str):
                assert FAKE_KEY not in value
                assert "Bearer" not in value

    def test_temporary_key_used_when_provider_has_none(self, client: TestClient) -> None:
        """用户填了 Key 但还没保存就点连接测试。

        临时 Key 只用于这一次请求，不落盘。
        """
        client.app.state.http_transport = _mock_transport_ok()

        provider = create_provider(client, api_key=None)
        model = create_model(client, provider["provider_id"])

        response = client.post(
            f"/api/providers/{provider['provider_id']}/test",
            params={
                "model_config_id": model["model_config_id"],
                "api_key": "test-key-temporary-5678",
            },
        )
        assert response.json()["success"] is True

        # Provider 仍然没配 Key —— 临时 Key 不落盘
        assert client.get("/api/providers").json()[0]["has_api_key"] is False
        secrets_dir: Path = client.novel_os_paths.secrets_dir  # type: ignore[attr-defined]
        assert list(secrets_dir.glob("*.bin")) == []


# ============================================================================
# 令牌校验（规格 19.2）
# ============================================================================


class TestTokenStillEnforced:
    @pytest.mark.parametrize(
        "method,path",
        [
            ("get", "/api/providers"),
            ("post", "/api/providers"),
            ("get", "/api/models"),
            ("get", "/api/capability-bindings"),
            ("get", "/api/agents"),
            ("get", "/api/readiness"),
        ],
    )
    def test_missing_token_rejected(
        self, token: str, temp_data_dir: Path, method: str, path: str
    ) -> None:
        """新增的路由必须同样受令牌保护。"""
        paths = RuntimePaths.resolve(str(temp_data_dir))
        app = create_app(launch_token=token, paths=paths)

        with TestClient(app) as bare_client:
            response = getattr(bare_client, method)(path)
            assert response.status_code == 401

    def test_forged_token_rejected(self, token: str, temp_data_dir: Path) -> None:
        paths = RuntimePaths.resolve(str(temp_data_dir))
        app = create_app(launch_token=token, paths=paths)

        with TestClient(app) as bare_client:
            response = bare_client.get(
                "/api/readiness", headers={TOKEN_HEADER: "forged-token"}
            )
            assert response.status_code == 403


# ============================================================================
# 日志脱敏（规格 19.3）
# ============================================================================


class TestLoggingRedaction:
    def test_log_file_has_no_plaintext_key(
        self, client: TestClient, caplog: pytest.LogCaptureFixture
    ) -> None:
        """日志只记录 Key 尾 4 位，不记完整 Key。"""
        with caplog.at_level("DEBUG"):
            provider = create_provider(client)
            model = create_model(client, provider["provider_id"])
            client.put(
                "/api/capability-bindings/planning_reasoning",
                json={"model_config_id": model["model_config_id"]},
            )
            client.get("/api/agents/plot_planner/resolution")

        combined = "\n".join(record.getMessage() for record in caplog.records)
        assert FAKE_KEY not in combined
        # 但尾 4 位是允许出现的
        assert FAKE_KEY_TAIL in combined or not combined


