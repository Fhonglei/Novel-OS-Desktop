"""记忆系统测试。

规格依据：3.1（embedding 可选槽位）、11.2（语义检索是补充）、
最高原则 14（向量库是可重建的派生索引）、23.1（空态说明原因）、
25.1.1 第 4 条（连接测试必须真发请求并断言有内容）。

## 这组测试主要防什么

**「界面显示已绑定，后端什么都没做」。** 这是本轮改动之前的真实状态：
`embedding` 槽位能绑，`LiteLLMProvider.embed()` 也存在，但两者之间没有连线。
所以这里的核心断言不是「绑定接口返回 200」，而是：

- 绑定聊天模型必须被**拒绝**（否则错误要到几十章后才暴露）；
- 未绑定时向量写入必须**报错**，不能静默标记成功；
- 语义检索的「已启用」判定必须是实际能力，不是绑定状态。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from main import create_app, generate_launch_token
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


def _make_provider(client: TestClient) -> str:
    response = client.post("/api/providers", json={
        "display_name": "本地网关",
        "provider_type": "openai_compatible",
        "base_url": "https://gateway.example.com",
        "api_key": "sk-test-key-value",
        "enabled": True,
    })
    assert response.status_code == 201, response.text
    return response.json()["provider_id"]


def _make_model(
    client: TestClient,
    provider_id: str,
    *,
    wire_model_id: str,
    supports_embedding: bool,
    embedding_dimensions: int | None = None,
) -> str:
    body = {
        "provider_id": provider_id,
        "wire_model_id": wire_model_id,
        "context_window": 8192,
        "supports_structured": not supports_embedding,
        "supports_streaming": not supports_embedding,
        "supports_embedding": supports_embedding,
        "enabled": True,
    }
    if embedding_dimensions is not None:
        body["embedding_dimensions"] = embedding_dimensions
    response = client.post("/api/models", json=body)
    assert response.status_code == 201, response.text
    return response.json()["model_config_id"]


# ============================================================================
# 令牌门禁
# ============================================================================


def test_memory_endpoints_require_launch_token(token: str, temp_data_dir: Path) -> None:
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as bare:
        assert bare.get("/api/memory/status").status_code == 401
        assert bare.put("/api/memory/embedding", json={}).status_code == 401
        assert bare.post("/api/memory/embedding/test").status_code == 401


# ============================================================================
# 未绑定：预期状态，不是错误
# ============================================================================


def test_unbound_reports_degraded_not_error(client: TestClient) -> None:
    """未绑定 embedding 是可选槽位的预期状态，要说明「不阻塞写作」。"""
    response = client.get("/api/memory/status")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["slot_bound"] is False
    assert body["embedding_model"] is None
    assert body["semantic_search_enabled"] is False
    # 必须说清后果：语义检索不可用，但标签检索仍然工作（规格 11.2）。
    assert "标签命中" in body["degraded_reason"]
    assert body["vector_index"]["available"] is False


def test_vector_index_is_never_source_of_truth(client: TestClient) -> None:
    """最高原则 14 写在响应里，不依赖前端记得加说明。"""
    body = client.get("/api/memory/status").json()
    assert body["vector_index"]["is_source_of_truth"] is False


def test_no_embedding_model_tells_user_to_add_one(client: TestClient) -> None:
    """一个 embedding 模型都没有时，要指出下一步是先去加模型。"""
    body = client.get("/api/memory/status").json()
    assert body["available_models"] == []
    assert "支持 embedding" in body["message"]


def test_test_endpoint_without_binding_says_so(client: TestClient) -> None:
    """没绑定就测试，返回 200 + success=false，而不是 500。"""
    response = client.post("/api/memory/embedding/test")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["success"] is False
    assert "还没有绑定" in body["message"]


# ============================================================================
# 绑定校验：这是本轮最重要的闸门
# ============================================================================


def test_binding_chat_model_is_rejected(client: TestClient) -> None:
    """把聊天模型绑到 embedding 槽位必须被拒绝。

    这条闸门的价值在于失败时机：上游会返回「不支持该端点」，而这个错误
    要到实际索引章节时才出现，届时表现为「语义检索查不到东西」，极难追查。
    """
    provider_id = _make_provider(client)
    chat_model = _make_model(
        client, provider_id, wire_model_id="some-chat-model", supports_embedding=False,
    )

    response = client.put(
        "/api/memory/embedding", json={"model_config_id": chat_model}
    )
    assert response.status_code == 409, response.text
    message = response.json()["detail"]["message"]
    assert "没有勾选" in message
    assert "embedding" in message

    # 拒绝之后槽位仍然是未绑定，不能留下半绑定状态。
    assert client.get("/api/memory/status").json()["slot_bound"] is False


def test_binding_missing_model_gives_chinese_error(client: TestClient) -> None:
    response = client.put(
        "/api/memory/embedding", json={"model_config_id": "does-not-exist"}
    )
    assert response.status_code == 409
    assert "找不到" in response.json()["detail"]["message"]


def test_available_models_exclude_chat_models(client: TestClient) -> None:
    """下拉框只列 embedding 模型。混进聊天模型会让用户绑错。"""
    provider_id = _make_provider(client)
    _make_model(client, provider_id, wire_model_id="chat-a", supports_embedding=False)
    _make_model(
        client, provider_id, wire_model_id="embed-a",
        supports_embedding=True, embedding_dimensions=1024,
    )

    body = client.get("/api/memory/status").json()
    wire_ids = [item["wire_model_id"] for item in body["available_models"]]
    assert wire_ids == ["embed-a"]


# ============================================================================
# 绑定成功后的状态
# ============================================================================


def test_binding_embedding_model_succeeds_and_reports_dimensions(
    client: TestClient,
) -> None:
    provider_id = _make_provider(client)
    embed_model = _make_model(
        client, provider_id, wire_model_id="qwen3-embedding",
        supports_embedding=True, embedding_dimensions=1024,
    )

    response = client.put(
        "/api/memory/embedding", json={"model_config_id": embed_model}
    )
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["slot_bound"] is True
    assert body["embedding_model"]["wire_model_id"] == "qwen3-embedding"
    assert body["embedding_model"]["embedding_dimensions"] == 1024


def test_bound_but_no_index_is_not_enabled(client: TestClient) -> None:
    """绑定成功 ≠ 语义检索在工作。索引还没建时必须报未启用。

    这是本轮改动的核心区分：把「已绑定」显示成「已启用」就是静默失败。
    """
    provider_id = _make_provider(client)
    embed_model = _make_model(
        client, provider_id, wire_model_id="qwen3-embedding",
        supports_embedding=True, embedding_dimensions=1024,
    )
    client.put("/api/memory/embedding", json={"model_config_id": embed_model})

    body = client.get("/api/memory/status").json()
    assert body["slot_bound"] is True
    assert body["semantic_search_enabled"] is False
    assert "索引" in body["degraded_reason"]


def test_missing_dimensions_gives_note(client: TestClient) -> None:
    """没填维度时要说明无法校验一致性，并给出补救办法。"""
    provider_id = _make_provider(client)
    embed_model = _make_model(
        client, provider_id, wire_model_id="qwen3-embedding", supports_embedding=True,
    )
    body = client.put(
        "/api/memory/embedding", json={"model_config_id": embed_model}
    ).json()

    assert body["embedding_model"]["embedding_dimensions"] is None
    assert body["dimension_note"] is not None
    assert "维度" in body["dimension_note"]


def test_unbinding_clears_slot(client: TestClient) -> None:
    """解绑不报错，也不删索引（索引是独立的显式动作）。"""
    provider_id = _make_provider(client)
    embed_model = _make_model(
        client, provider_id, wire_model_id="qwen3-embedding",
        supports_embedding=True, embedding_dimensions=1024,
    )
    client.put("/api/memory/embedding", json={"model_config_id": embed_model})

    body = client.put("/api/memory/embedding", json={"model_config_id": None}).json()
    assert body["slot_bound"] is False


def test_disabled_model_is_treated_as_unbound(client: TestClient) -> None:
    """绑定的模型被禁用后，状态要回到未绑定并说明语义检索不可用。

    不能继续显示「已绑定 X」——那个模型已经不能用了。
    """
    provider_id = _make_provider(client)
    embed_model = _make_model(
        client, provider_id, wire_model_id="qwen3-embedding",
        supports_embedding=True, embedding_dimensions=1024,
    )
    client.put("/api/memory/embedding", json={"model_config_id": embed_model})
    assert client.get("/api/memory/status").json()["slot_bound"] is True

    # 禁用整个 Provider。
    assert client.put(
        f"/api/providers/{provider_id}", json={"enabled": False}
    ).status_code == 200

    body = client.get("/api/memory/status").json()
    assert body["slot_bound"] is False
    assert body["semantic_search_enabled"] is False


# ============================================================================
# 知识库计数
# ============================================================================


def test_knowledge_counts_only_canon(client: TestClient) -> None:
    """知识库数的是 Canon。候选提案还没确认，不算记忆（最高原则 13、10.1）。"""
    project = client.post("/api/projects", json={"title": "九天剑主"})
    project_id = project.json()["project_id"]

    # 新建的资产默认是 candidate。
    created = client.post(f"/api/projects/{project_id}/bible/character", json={
        "name": "姬夜璃",
        "payload": {"identity": "魔族圣女"},
    })
    assert created.status_code == 201, created.text

    body = client.get("/api/memory/status").json()
    characters = next(item for item in body["knowledge"] if item["key"] == "character")
    assert characters["count"] == 0, "candidate 资产不该计入记忆库"


def test_knowledge_includes_chapter_summaries(client: TestClient) -> None:
    """章节摘要不在 bible_assets 里，但它是检索时最常命中的一类。"""
    body = client.get("/api/memory/status").json()
    keys = [item["key"] for item in body["knowledge"]]
    assert "chapter_summary" in keys


def test_project_memory_keeps_counts_separate_and_rejects_missing_project(client: TestClient) -> None:
    projects = [client.post("/api/projects", json={"title": title}).json()["project_id"]
                for title in ("雾河", "雪城")]
    for index, project_id in enumerate(projects):
        for number in range(index + 1):
            response = client.post(f"/api/projects/{project_id}/bible/character", json={
                "name": f"角色{number}", "status": "canon", "canon_since_chapter": 1,
                "payload": {"identity": "渡口旅人"},
            })
            assert response.status_code == 201, response.text
    response = client.get("/api/memory/status", params={"project_id": projects[0]})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["project"]["project_title"] == "雾河"
    assert next(item["count"] for item in body["project"]["knowledge"] if item["key"] == "character") == 1
    assert next(item["count"] for item in body["knowledge"] if item["key"] == "character") == 3
    assert body["project"]["indexed_count"] is None
    assert client.get("/api/memory/status").json()["project"] is None
    assert client.get("/api/memory/status", params={"project_id": "missing"}).status_code == 404


# ============================================================================
# 向量写入：未绑定时必须报错而不是静默跳过
# ============================================================================


def test_lazy_index_raises_when_embedding_unbound(temp_data_dir: Path) -> None:
    """未绑定 embedding 时写向量必须抛错。

    静默跳过意味着 outbox 被标成已完成而向量并不存在，之后绑定了模型
    也不会补回来——那才是真正难查的失忆。
    """
    from services.embedding_provider import EmbeddingNotBoundError
    from services.vector_index import LazyVectorIndex

    class UnboundEmbedding:
        bound = False

        def __call__(self, input: list[str]) -> list[list[float]]:  # noqa: A002
            raise AssertionError("未绑定时不该走到实际调用")

    index = LazyVectorIndex(
        indexes_dir=temp_data_dir / "indexes", embedding=UnboundEmbedding(),
    )
    with pytest.raises(EmbeddingNotBoundError) as caught:
        index.upsert(
            project_id="p1", source_type="chapter", source_id="c1", text="血月当空",
        )
    assert "未绑定" in str(caught.value)


def test_lazy_index_does_not_create_directory_when_unbound(temp_data_dir: Path) -> None:
    """未绑定时不该留下一个空的索引目录。

    空索引目录会让状态页报「索引已就绪」，比没有索引更容易误导。
    """
    from services.embedding_provider import EmbeddingNotBoundError
    from services.vector_index import LazyVectorIndex

    class UnboundEmbedding:
        bound = False

        def __call__(self, input: list[str]) -> list[list[float]]:  # noqa: A002
            raise AssertionError("不该被调用")

    indexes_dir = temp_data_dir / "indexes"
    index = LazyVectorIndex(indexes_dir=indexes_dir, embedding=UnboundEmbedding())
    with pytest.raises(EmbeddingNotBoundError):
        index.upsert(project_id="p1", source_type="chapter", source_id="c1", text="x")

    assert not (indexes_dir / "chroma").exists()


# ============================================================================
# 槽位解析
# ============================================================================


def test_resolve_capability_slot_works_without_agent(client: TestClient) -> None:
    """embedding 没有对应 Agent，必须能按槽位直接解析（规格 7.5）。"""
    from database.connection import Database
    from models.resolver import ModelNotBoundError, ModelResolver
    from schemas.model_config import CapabilitySlot

    provider_id = _make_provider(client)
    embed_model = _make_model(
        client, provider_id, wire_model_id="qwen3-embedding",
        supports_embedding=True, embedding_dimensions=1024,
    )
    client.put("/api/memory/embedding", json={"model_config_id": embed_model})

    database: Database = client.app.state.db
    resolver = ModelResolver(database)
    resolution = resolver.resolve_capability_slot(CapabilitySlot.EMBEDDING)

    assert resolution.resolved_model.wire_model_id == "qwen3-embedding"
    # agent_id 显式标明这不是一个 Agent。
    assert resolution.agent_id == "slot:embedding"

    # 解绑后必须抛，不返回任何默认模型（规格 3.2 禁止 fallback）。
    client.put("/api/memory/embedding", json={"model_config_id": None})
    with pytest.raises(ModelNotBoundError):
        resolver.resolve_capability_slot(CapabilitySlot.EMBEDDING)
