"""本机无鉴权 embedding 端点：Key 可留空 + 连接测试发对协议。

规格依据：第 3.1 节（embedding 槽位）、第 19.1 节（凭据不外泄）、
第 23.1 节（错误处理）、第 24.1 节（测试不依赖真实 Key 与网络）、
第 25.1.1 节第 4 条（连接测试必须真发一次最小请求并断言响应有内容）。

## 这个文件守什么

用户要在本机跑一个小的 embedding 模型（Ollama / llama.cpp / LM Studio 之类）。
这条路原先被两处挡住，且**两处的失败样子都会把人带向错误方向**：

1. `build_provider()` 无条件要求 API Key。本机端点不需要凭据，用户只能编一个
   假 Key 才能过 —— 一个必须靠谣传才知道的偏方，还会在 UI 上留下看起来像真
   凭据的 `has_api_key: true`。
2. 连接测试固定发 chat completion。拿它测 embedding 模型，上游回的
   404 /「不支持 chat」与「模型名写错」「Base URL 多带了 /v1」长得一模一样。

所以这里的断言分两组：**判据是地址而不是「填没填」**，以及**探针类型跟着模型
类型走**。两组都要能反向咬住 —— 远端缺 Key 依旧报错，探针不匹配时不许静默
回退到聊天请求（那会给出一个与实际用途无关的「通过」，比失败更有害）。
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from main import create_app, generate_launch_token
from providers.base import (
    LOCAL_PLACEHOLDER_KEY,
    ProviderError,
    ProviderErrorType,
    is_loopback_base_url,
)
from providers.litellm_provider import LiteLLMProvider
from providers.registry import (
    MissingApiKeyError,
    UnsupportedProbeError,
    build_provider,
    run_connection_test,
)
from schemas.model_config import ProviderType, ResolvedModel
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths

FAKE_MODEL = "fake-embedding-model-for-test"
LOCAL_BASE = "http://127.0.0.1:11434"
REMOTE_BASE = "https://provider.example.com"


def embedding_ok(sink: dict | None = None, *, dimensions: int = 4) -> httpx.MockTransport:
    """一个会正常返回向量的假 embeddings 端点。"""

    def handler(request: httpx.Request) -> httpx.Response:
        if sink is not None:
            sink["url"] = str(request.url)
            sink["headers"] = request.headers
            sink["body"] = request.content.decode("utf-8")
        return httpx.Response(200, json={
            "object": "list",
            "model": FAKE_MODEL,
            "data": [{
                "object": "embedding",
                "index": 0,
                "embedding": [0.1] * dimensions,
            }],
            "usage": {"prompt_tokens": 1, "total_tokens": 1},
        })

    return httpx.MockTransport(handler)


def _local_provider(transport: httpx.MockTransport) -> LiteLLMProvider:
    return LiteLLMProvider(
        provider_type="openai_compatible",
        base_url=LOCAL_BASE,
        api_key=LOCAL_PLACEHOLDER_KEY,
        timeout_seconds=5.0,
        transport=transport,
    )


class _NoEmbedProvider:
    """只有聊天探针的 Provider 替身，对应 Fake Provider 的形状。"""

    async def test_connection(self) -> dict:
        return {"ok": True}

    async def test_connection_with_model(self, model_name: str) -> dict:
        return {"ok": True, "probe": "chat", "model_name": model_name}


# ============================================================================
# 一、回环地址判定
# ============================================================================


class TestLoopbackDetection:
    @pytest.mark.parametrize("url", [
        "http://127.0.0.1:11434",
        "http://127.0.0.1:8080/v1",
        "http://127.9.9.9:1234",
        "http://localhost:1234",
        "http://LocalHost:1234/v1/",
        "http://[::1]:8000",
        "http://127.0.0.1:11434/api/#",
    ])
    def test_本机地址算回环(self, url: str) -> None:
        assert is_loopback_base_url(url) is True

    @pytest.mark.parametrize("url", [
        "https://api.example.com",
        "https://dashscope.example.com/compatible-mode/v1",
        # 局域网地址**不算**：已经跨机器，凭据该照常要求。
        "http://192.168.1.9:11434",
        "http://10.0.0.5:8080",
        "",
        "not a url at all",
    ])
    def test_非本机地址不算回环(self, url: str) -> None:
        assert is_loopback_base_url(url) is False

    def test_域名指向本机也不算(self) -> None:
        """刻意不做 DNS 解析。

        DNS 可以把任意域名指到 127.0.0.1，跟着解析走等于让「这个地址需不需要
        凭据」由外部记录决定，还会让一次配置校验依赖网络。
        """
        assert is_loopback_base_url("http://localhost.example.com") is False


# ============================================================================
# 二、构造 Provider 时 Key 是否必需
# ============================================================================


class _FakeSecretStore:
    """只在真的需要解密时才该被调用。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def load_key(self, ref: str) -> str:
        self.calls.append(ref)
        return "decrypted-key-not-real"


def _resolved(base_url: str, api_key_ref: str | None) -> ResolvedModel:
    return ResolvedModel(
        provider_id="p-local",
        provider_type=ProviderType.OPENAI_COMPATIBLE,
        base_url=base_url,
        api_key_ref=api_key_ref,
        model_config_id="mc-local",
        model_name=FAKE_MODEL,
        wire_model_id=FAKE_MODEL,
        context_window=8192,
        max_output_tokens=None,
        supports_structured=False,
        supports_streaming=False,
        supports_embedding=True,
        embedding_dimensions=1024,
    )


class TestKeyRequirement:
    def test_本机地址缺_key_也能构造(self) -> None:
        secrets = _FakeSecretStore()
        provider = build_provider(_resolved(LOCAL_BASE, None), secrets)  # type: ignore[arg-type]

        # 穿过重试装饰器看适配器本体（规格 17.5，providers/retrying.py）。
        assert isinstance(provider.inner, LiteLLMProvider)  # type: ignore[attr-defined]
        # 没有 ref 就不该去碰 SecretStore。
        assert secrets.calls == []

    def test_远端地址缺_key_照旧报错(self) -> None:
        """反向断言：放宽只针对本机。

        远端少了 Key 时如果放过去，错误会变成上游 401，而 401 在用户眼里
        跟「模型名写错了」长得一样。
        """
        with pytest.raises(MissingApiKeyError) as exc:
            build_provider(_resolved(REMOTE_BASE, None), _FakeSecretStore())  # type: ignore[arg-type]

        assert "尚未配置 API Key" in str(exc.value)

    def test_报错文案点出本机可留空(self) -> None:
        """错误信息要说明「可以怎么做」（规格 23.1）。"""
        with pytest.raises(MissingApiKeyError) as exc:
            build_provider(_resolved(REMOTE_BASE, None), _FakeSecretStore())  # type: ignore[arg-type]

        assert "127.0.0.1" in str(exc.value)

    def test_有_key_时仍走解密路径(self) -> None:
        """本机地址也不例外：填了就用填的，不能被占位值顶掉。"""
        secrets = _FakeSecretStore()
        build_provider(_resolved(LOCAL_BASE, "ref-abc"), secrets)  # type: ignore[arg-type]

        assert secrets.calls == ["ref-abc"]

    def test_占位_key_不是空串(self) -> None:
        """空 Bearer 头会被部分服务端判成格式错误的鉴权然后 400。

        那条 400 看起来像「本地服务坏了」，实际是我们发歪了。
        """
        assert LOCAL_PLACEHOLDER_KEY
        assert LOCAL_PLACEHOLDER_KEY.strip() == LOCAL_PLACEHOLDER_KEY


# ============================================================================
# 三、连接测试的探针类型（规格 25.1.1 第 4 条）
# ============================================================================


class TestEmbeddingProbe:
    @pytest.mark.asyncio
    async def test_embed_探针打到_embeddings_端点(self) -> None:
        sink: dict = {}
        provider = _local_provider(embedding_ok(sink))

        result = await run_connection_test(provider, FAKE_MODEL, probe="embed")

        assert result["ok"] is True
        # 关键断言：打的是 embeddings，不是 chat/completions。
        assert sink["url"].endswith("/v1/embeddings")
        assert "chat/completions" not in sink["url"]

    @pytest.mark.asyncio
    async def test_embed_探针返回维度(self) -> None:
        """维度要摆在测试结果里。

        换 embedding 模型时维度变了必须重建索引（`MemoryService` 会检测到
        不一致）。在这里当场给出维度，用户就知道这次换模型要不要重建，
        而不是等到检索命不中才发现。
        """
        provider = _local_provider(embedding_ok(dimensions=1024))

        result = await run_connection_test(provider, FAKE_MODEL, probe="embed")

        assert result["dimensions"] == 1024
        assert result["model_name"] == FAKE_MODEL

    @pytest.mark.asyncio
    async def test_默认探针仍是聊天(self) -> None:
        """不传 probe 时行为不变 —— 绝大多数模型是对话模型。"""
        probe_used: list[str] = []

        class _Recorder(_NoEmbedProvider):
            async def test_connection_with_model(self, model_name: str) -> dict:
                probe_used.append("chat")
                return {"ok": True}

        await run_connection_test(_Recorder(), FAKE_MODEL)  # type: ignore[arg-type]

        assert probe_used == ["chat"]

    @pytest.mark.asyncio
    async def test_空向量算失败(self) -> None:
        """`data` 非空但向量为空，是「静默的坏」。

        写入索引不会报错，检索永远命不中 —— 这种失败必须在连接测试就暴露，
        规格 25.1.1 第 4 条要的就是「断言响应里真有内容」。
        """
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "object": "list", "model": FAKE_MODEL,
                "data": [{"object": "embedding", "index": 0, "embedding": []}],
            })

        provider = _local_provider(httpx.MockTransport(handler))

        with pytest.raises(ProviderError) as exc:
            await run_connection_test(provider, FAKE_MODEL, probe="embed")

        assert exc.value.error_type is ProviderErrorType.EMPTY_RESPONSE
        assert "空向量" in exc.value.message

    @pytest.mark.asyncio
    async def test_没有_embed_能力时不静默回退成聊天(self) -> None:
        """反向断言：宁可报错，也不给一个测错了对象的「通过」。

        规格 3.2 不允许静默降级。一次没测到真正要用的接口的「连接成功」，
        比一次失败更有害 —— 用户会带着错误的信心去用它。
        """
        with pytest.raises(UnsupportedProbeError):
            await run_connection_test(_NoEmbedProvider(), FAKE_MODEL, probe="embed")  # type: ignore[arg-type]

    @pytest.mark.asyncio
    async def test_本机端点不带真实凭据也能测通(self) -> None:
        """端到端：占位 Key + 回环地址 + embeddings 探针。"""
        sink: dict = {}
        provider = _local_provider(embedding_ok(sink))

        result = await run_connection_test(provider, FAKE_MODEL, probe="embed")

        assert result["ok"] is True
        # 占位值确实作为 Bearer 发出去了（本地服务会忽略它），
        # 而不是发了一个空头。
        assert sink["headers"]["authorization"] == f"Bearer {LOCAL_PLACEHOLDER_KEY}"


# ============================================================================
# 四、API 层：探针推断与 Key 放宽
# ============================================================================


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


def _local_provider_only(client: TestClient, sink: dict) -> str:
    """建一个「本机、无 Key」的 Provider。不给 api_key 正是要验证的那件事。"""
    client.app.state.http_transport = embedding_ok(sink)  # type: ignore[attr-defined]

    provider = client.post("/api/providers", json={
        "display_name": "本机嵌入服务",
        "provider_type": "openai_compatible",
        "base_url": LOCAL_BASE,
    })
    assert provider.status_code == 201, provider.text
    return provider.json()["provider_id"]


def _local_embedding_setup(
    client: TestClient, sink: dict, *, supports_embedding: bool = True
) -> tuple[str, str]:
    """本机无 Key 的 Provider + 一条模型配置。"""
    provider_id = _local_provider_only(client, sink)

    model = client.post("/api/models", json={
        "provider_id": provider_id,
        "wire_model_id": FAKE_MODEL,
        "context_window": 8192,
        "supports_structured": False,
        "supports_streaming": False,
        "supports_embedding": supports_embedding,
        "embedding_dimensions": 4 if supports_embedding else None,
    })
    assert model.status_code == 201, model.text
    return provider_id, model.json()["model_config_id"]


class TestConnectionTestEndpoint:
    def test_本机无_key_的_provider_能做连接测试(self, client: TestClient) -> None:
        sink: dict = {}
        provider_id, model_config_id = _local_embedding_setup(client, sink)

        response = client.post(f"/api/providers/{provider_id}/test", json={
            "model_config_id": model_config_id,
            "probe": "embed",
        })

        assert response.status_code == 200, response.text
        assert response.json()["success"] is True, response.text

    def test_远端无_key_仍然_400(self, client: TestClient) -> None:
        """反向断言：放宽只针对本机地址。"""
        provider = client.post("/api/providers", json={
            "display_name": "远端站点",
            "provider_type": "openai_compatible",
            "base_url": REMOTE_BASE,
        })
        provider_id = provider.json()["provider_id"]

        response = client.post(f"/api/providers/{provider_id}/test", json={
            "wire_model_id": FAKE_MODEL,
        })

        assert response.status_code == 400
        detail = response.json()["detail"]
        assert detail["error"] == "missing_api_key"
        # 文案要给出出路（规格 23.1）。
        assert "127.0.0.1" in detail["message"]

    def test_勾了_supports_embedding_就自动发_embeddings(self, client: TestClient) -> None:
        """不传 probe 也要发对协议。

        「测试」按钮在模型设置页有好几个入口，任何一个忘了带这个参数，
        embedding 模型就会被拿聊天请求去测，然后报一个与真实原因无关的 404。
        所以默认值必须在服务端推断。
        """
        sink: dict = {}
        provider_id, model_config_id = _local_embedding_setup(client, sink)

        response = client.post(f"/api/providers/{provider_id}/test", json={
            "model_config_id": model_config_id,
            # 刻意不传 probe。
        })

        assert response.status_code == 200, response.text
        assert response.json()["success"] is True, response.text
        assert sink["url"].endswith("/v1/embeddings")

    def test_绑定到槽位之后仍然发_embeddings(self, client: TestClient) -> None:
        """绑定这条路径也得对。

        判据用的是 `supports_embedding`，而绑 embedding 槽位本身就要求这个
        flag，所以绑定态是被涵盖的 —— 这条钉住那个「涵盖」关系，
        免得日后有人把校验拆开之后这里悄悄退化。
        """
        sink: dict = {}
        provider_id, model_config_id = _local_embedding_setup(client, sink)

        bind = client.put("/api/capability-bindings/embedding", json={
            "model_config_id": model_config_id,
        })
        assert bind.status_code == 200, bind.text

        response = client.post(f"/api/providers/{provider_id}/test", json={
            "model_config_id": model_config_id,
        })

        assert response.json()["success"] is True, response.text
        assert sink["url"].endswith("/v1/embeddings")

    def test_没勾_supports_embedding_时默认发聊天(self, client: TestClient) -> None:
        """反向断言：推断不能把普通对话模型也改成 embeddings 探针。"""
        sink: dict = {}
        provider_id, model_config_id = _local_embedding_setup(
            client, sink, supports_embedding=False
        )

        response = client.post(f"/api/providers/{provider_id}/test", json={
            "model_config_id": model_config_id,
        })

        # 断言落在 URL 上而不是成功与否：这个假端点只返回 embedding 结构，
        # 聊天探针拿到它会失败 —— 但「失败」本身不能证明发的是哪种请求。
        assert response.status_code == 200, response.text
        assert sink["url"].endswith("/v1/chat/completions")

    def test_显式传_probe_压过推断(self, client: TestClient) -> None:
        """flag 勾错了还得有个出口。"""
        sink: dict = {}
        provider_id, model_config_id = _local_embedding_setup(client, sink)

        client.post(f"/api/providers/{provider_id}/test", json={
            "model_config_id": model_config_id,
            "probe": "chat",
        })

        assert sink["url"].endswith("/v1/chat/completions")

    def test_维度写进成功文案(self, client: TestClient) -> None:
        """换 embedding 模型要重建索引，这条提示得在用户看得到的地方。"""
        sink: dict = {}
        provider_id, model_config_id = _local_embedding_setup(client, sink)

        response = client.post(f"/api/providers/{provider_id}/test", json={
            "model_config_id": model_config_id,
            "probe": "embed",
        })

        message = response.json()["message"]
        assert "4 维向量" in message
        assert "重建" in message

    def test_就绪报告不把本机端点报成缺_key(self, client: TestClient) -> None:
        """否则就绪清单永远清不空，而清不空的清单等于没有清单。"""
        sink: dict = {}
        _local_embedding_setup(client, sink)

        readiness = client.get("/api/readiness")
        assert readiness.status_code == 200, readiness.text
        issues = readiness.json()["provider_issues"]

        assert not any("尚未配置 API Key" in issue for issue in issues), issues

    def test_embed_探针的协议字段说_embeddings(self, client: TestClient) -> None:
        """protocol 与 request_url 不能互相打脸。

        同一个响应里 `protocol="chat/completions"` 配
        `request_url="/v1/embeddings"`，排错时比缺字段更费时间 ——
        它会让人以为探针发错了，转头去查一个并不存在的问题。
        """
        sink: dict = {}
        provider_id, model_config_id = _local_embedding_setup(client, sink)

        body = client.post(f"/api/providers/{provider_id}/test", json={
            "model_config_id": model_config_id,
            "probe": "embed",
        }).json()

        assert body["protocol"] == "embeddings"
        assert body["request_url"] == "/v1/embeddings"

    def test_本机端点也能拉模型列表(self, client: TestClient) -> None:
        """否则本机端点只剩手输 wire ID 一条路。

        而手输正是本项目 503 故障的直接原因 —— 用户把显示名填进了 ID 位置。
        「获取模型列表」存在的意义就是消掉这个风险，本机端点不该被排除在外。
        """
        sink: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            sink["url"] = str(request.url)
            return httpx.Response(200, json={
                "object": "list",
                "data": [{"id": FAKE_MODEL, "object": "model", "owned_by": "library"}],
            })

        client.app.state.http_transport = httpx.MockTransport(handler)  # type: ignore[attr-defined]
        provider = client.post("/api/providers", json={
            "display_name": "本机嵌入服务",
            "provider_type": "openai_compatible",
            "base_url": LOCAL_BASE,
        })
        provider_id = provider.json()["provider_id"]

        response = client.post(f"/api/providers/{provider_id}/models/discover")

        assert response.status_code == 200, response.text
        assert response.json()["success"] is True, response.text

    def test_远端拉列表仍要求_key(self, client: TestClient) -> None:
        """反向断言：放宽只针对本机。"""
        provider = client.post("/api/providers", json={
            "display_name": "远端站点",
            "provider_type": "openai_compatible",
            "base_url": REMOTE_BASE,
        })
        provider_id = provider.json()["provider_id"]

        response = client.post(f"/api/providers/{provider_id}/models/discover")

        assert response.status_code == 400
        assert response.json()["detail"]["error"] == "missing_api_key"

    def test_provider_视图告诉前端要不要_key(self, client: TestClient) -> None:
        """判据由后端算好。

        前端如果照着 base_url 自己判一遍，就是同一条规则的第二份实现；
        分叉的那天表现是「后端放行、前端置灰」，很难查。
        """
        sink: dict = {}
        local_id = _local_provider_only(client, sink)
        remote = client.post("/api/providers", json={
            "display_name": "远端站点",
            "provider_type": "openai_compatible",
            "base_url": REMOTE_BASE,
        })
        remote_id = remote.json()["provider_id"]

        views = {row["provider_id"]: row for row in client.get("/api/providers").json()}

        assert views[local_id]["requires_api_key"] is False
        assert views[remote_id]["requires_api_key"] is True
        # 放宽的是「要不要」，不是「有没有」—— has_api_key 仍然如实是 False，
        # 不能为了让 UI 好看就谎报成已配置。
        assert views[local_id]["has_api_key"] is False

    def test_远端缺_key_仍进就绪报告(self, client: TestClient) -> None:
        client.post("/api/providers", json={
            "display_name": "远端站点",
            "provider_type": "openai_compatible",
            "base_url": REMOTE_BASE,
        })

        issues = client.get("/api/readiness").json()["provider_issues"]

        assert any("尚未配置 API Key" in issue for issue in issues), issues
