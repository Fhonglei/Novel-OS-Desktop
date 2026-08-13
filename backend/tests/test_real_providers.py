"""真实 Provider 适配器测试。

规格依据：第 24.1 节（CI 与本地测试不得依赖真实 API Key）、
第 25.1.1 节（Base URL 拼接与连接测试）、第 23.1 节（错误处理）。

**全部用 `httpx.MockTransport`，零网络请求。** 这样既能测真实适配器的
协议转换与错误分类，又不需要任何真实 Key 或网络连通性。

测试里出现的域名一律是 `example.com`，模型名一律是明显的假名——
代码与测试中都不得出现真实供应商域名或模型名（规格最高原则 15）。
"""

from __future__ import annotations

import json

import httpx
import pytest

from providers.anthropic import AnthropicProvider
from providers.base import (
    CompletionRequest,
    ProviderError,
    ProviderErrorType,
)
from providers.openai_compatible import OpenAICompatibleProvider
from providers.registry import (
    MissingApiKeyError,
    UnsupportedProviderTypeError,
    build_provider,
    build_provider_for_test,
    run_connection_test,
)
from schemas.model_config import ProviderType, ResolvedModel

FAKE_BASE = "https://provider.example.com"
FAKE_KEY = "test-key-not-real-0000"
FAKE_MODEL = "fake-model-for-test"


def make_request(**overrides) -> CompletionRequest:
    defaults = dict(
        model_name=FAKE_MODEL,
        system_prompt="你是测试用的系统提示。",
        messages=[{"role": "user", "content": "测试输入"}],
        max_output_tokens=512,
    )
    defaults.update(overrides)
    return CompletionRequest(**defaults)


# ============================================================================
# Base URL 拼接（规格 25.1.1，一类高频误诊来源）
# ============================================================================


class TestBaseUrlJoining:
    @pytest.mark.parametrize(
        "configured",
        [
            "https://provider.example.com",
            "https://provider.example.com/",
            "https://provider.example.com/v1",
            "https://provider.example.com/v1/",
        ],
    )
    def test_anthropic_never_doubles_v1(self, configured: str) -> None:
        """无论用户怎么填，最终只有一个 /v1。

        存库前 `normalize_base_url()` 去尾，这里再验一遍拼接结果：
        `/v1/v1/messages` 会让上游返回 404，被误报成「模型不存在」。
        """
        from providers.base import normalize_base_url

        provider = AnthropicProvider(
            base_url=normalize_base_url(configured), api_key=FAKE_KEY
        )
        assert provider.messages_url == "https://provider.example.com/v1/messages"
        assert "/v1/v1" not in provider.messages_url

    @pytest.mark.parametrize(
        "configured",
        [
            "https://provider.example.com",
            "https://provider.example.com/",
            "https://provider.example.com/v1",
            "https://provider.example.com/v1/",
        ],
    )
    def test_openai_never_doubles_v1(self, configured: str) -> None:
        from providers.base import normalize_base_url

        provider = OpenAICompatibleProvider(
            base_url=normalize_base_url(configured), api_key=FAKE_KEY
        )
        assert provider.chat_url == "https://provider.example.com/v1/chat/completions"
        assert "/v1/v1" not in provider.chat_url

    def test_subpath_proxy_preserved(self) -> None:
        """子路径中转站：只去尾部 /v1，保留中间路径。"""
        from providers.base import normalize_base_url

        provider = AnthropicProvider(
            base_url=normalize_base_url("https://provider.example.com/proxy/v1"),
            api_key=FAKE_KEY,
        )
        assert provider.messages_url == "https://provider.example.com/proxy/v1/messages"

    def test_anthropic_count_tokens_url(self) -> None:
        provider = AnthropicProvider(base_url=FAKE_BASE, api_key=FAKE_KEY)
        assert provider.count_tokens_url == f"{FAKE_BASE}/v1/messages/count_tokens"

    def test_openai_embeddings_url(self) -> None:
        provider = OpenAICompatibleProvider(base_url=FAKE_BASE, api_key=FAKE_KEY)
        assert provider.embeddings_url == f"{FAKE_BASE}/v1/embeddings"


# ============================================================================
# 协议差异（请求头与请求体）
# ============================================================================


class TestProtocolTranslation:
    def test_anthropic_uses_x_api_key(self) -> None:
        provider = AnthropicProvider(base_url=FAKE_BASE, api_key=FAKE_KEY)
        headers = provider._headers()

        assert headers["x-api-key"] == FAKE_KEY
        assert "anthropic-version" in headers
        assert "Authorization" not in headers

    def test_openai_uses_bearer(self) -> None:
        provider = OpenAICompatibleProvider(base_url=FAKE_BASE, api_key=FAKE_KEY)
        headers = provider._headers()

        assert headers["Authorization"] == f"Bearer {FAKE_KEY}"
        assert "x-api-key" not in headers

    def test_anthropic_system_is_top_level(self) -> None:
        provider = AnthropicProvider(base_url=FAKE_BASE, api_key=FAKE_KEY)
        payload = provider._build_payload(make_request(system_prompt="红线提示"))

        assert payload["system"] == "红线提示"
        assert all(m.get("role") != "system" for m in payload["messages"])

    def test_openai_system_becomes_first_message(self) -> None:
        provider = OpenAICompatibleProvider(base_url=FAKE_BASE, api_key=FAKE_KEY)
        payload = provider._build_payload(make_request(system_prompt="红线提示"))

        assert payload["messages"][0] == {"role": "system", "content": "红线提示"}
        assert "system" not in payload

    def test_no_system_prompt_omits_field(self) -> None:
        anthropic = AnthropicProvider(base_url=FAKE_BASE, api_key=FAKE_KEY)
        assert "system" not in anthropic._build_payload(make_request(system_prompt=None))

        openai = OpenAICompatibleProvider(base_url=FAKE_BASE, api_key=FAKE_KEY)
        payload = openai._build_payload(make_request(system_prompt=None))
        assert all(m.get("role") != "system" for m in payload["messages"])

    def test_openai_structured_output_uses_response_format(self) -> None:
        """OpenAI 有原生结构化输出参数，用它比只靠 prompt 可靠。"""
        provider = OpenAICompatibleProvider(base_url=FAKE_BASE, api_key=FAKE_KEY)
        schema = {"type": "object", "properties": {"title": {"type": "string"}}}
        payload = provider._build_payload(make_request(response_schema=schema))

        assert payload["response_format"]["type"] == "json_schema"
        assert payload["response_format"]["json_schema"]["schema"] == schema
        assert payload["response_format"]["json_schema"]["strict"] is True

    def test_openai_stream_requests_usage(self) -> None:
        """流式下也要拿 usage，否则 token 统计会缺失（规格 3.6）。"""
        provider = OpenAICompatibleProvider(base_url=FAKE_BASE, api_key=FAKE_KEY)
        payload = provider._build_payload(make_request(stream=True))

        assert payload["stream"] is True
        assert payload["stream_options"] == {"include_usage": True}


# ============================================================================
# 成功路径
# ============================================================================


def anthropic_success_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "msg_fake123",
                "model": FAKE_MODEL,
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "林烬睁开眼。"}],
                "usage": {
                    "input_tokens": 120,
                    "output_tokens": 45,
                    "cache_read_input_tokens": 30,
                },
            },
        )

    return httpx.MockTransport(handler)


def openai_success_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl_fake123",
                "model": FAKE_MODEL,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "林烬睁开眼。"},
                    }
                ],
                "usage": {
                    "prompt_tokens": 120,
                    "completion_tokens": 45,
                    "prompt_tokens_details": {"cached_tokens": 30},
                },
            },
        )

    return httpx.MockTransport(handler)


class TestSuccessPath:
    @pytest.mark.asyncio
    async def test_anthropic_parses_text_and_usage(self) -> None:
        provider = AnthropicProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=anthropic_success_transport(),
        )
        response = await provider.complete(make_request())

        assert response.text == "林烬睁开眼。"
        assert response.model_name == FAKE_MODEL
        assert response.usage.input_tokens == 120
        assert response.usage.output_tokens == 45
        assert response.usage.cached_tokens == 30

    @pytest.mark.asyncio
    async def test_openai_parses_text_and_usage(self) -> None:
        provider = OpenAICompatibleProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=openai_success_transport(),
        )
        response = await provider.complete(make_request())

        assert response.text == "林烬睁开眼。"
        assert response.usage.input_tokens == 120
        assert response.usage.output_tokens == 45
        assert response.usage.cached_tokens == 30

    @pytest.mark.asyncio
    async def test_raw_meta_excludes_content(self) -> None:
        """raw_meta 只留排错元信息，不含正文（规格 19.3）。"""
        provider = AnthropicProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=anthropic_success_transport(),
        )
        response = await provider.complete(make_request())

        serialized = json.dumps(response.raw_meta, ensure_ascii=False)
        assert "林烬" not in serialized
        assert response.raw_meta["stop_reason"] == "end_turn"

    @pytest.mark.asyncio
    async def test_request_actually_hits_expected_url(self) -> None:
        """验证请求真的发到了 /v1/messages。"""
        seen: dict[str, str] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            seen["key"] = request.headers.get("x-api-key", "")
            return httpx.Response(
                200,
                json={
                    "model": FAKE_MODEL,
                    "content": [{"type": "text", "text": "ok"}],
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                },
            )

        provider = AnthropicProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        await provider.complete(make_request())

        assert seen["url"] == f"{FAKE_BASE}/v1/messages"
        assert seen["key"] == FAKE_KEY


# ============================================================================
# 错误分类（规格 23.1）
# ============================================================================


def error_transport(status: int, body: dict | str) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body)

    return httpx.MockTransport(handler)


@pytest.fixture(params=["anthropic", "openai"])
def any_provider(request):
    """两个适配器的错误分类行为应一致。"""

    def build(transport: httpx.MockTransport):
        if request.param == "anthropic":
            return AnthropicProvider(
                base_url=FAKE_BASE, api_key=FAKE_KEY, transport=transport
            )
        return OpenAICompatibleProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY, transport=transport
        )

    return build


class TestErrorClassification:
    @pytest.mark.asyncio
    async def test_401_is_auth_failed(self, any_provider) -> None:
        provider = any_provider(
            error_transport(401, {"error": {"message": "invalid api key"}})
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.AUTH_FAILED
        assert exc.value.status_code == 401
        assert "API Key" in exc.value.message

    @pytest.mark.asyncio
    async def test_403_is_auth_failed(self, any_provider) -> None:
        provider = any_provider(error_transport(403, {"error": {"message": "forbidden"}}))
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())
        assert exc.value.error_type is ProviderErrorType.AUTH_FAILED

    @pytest.mark.asyncio
    async def test_404_includes_request_url_and_v1_hint(self, any_provider) -> None:
        """规格 25.1.1 第 5 条：404 必须给出实际请求 URL 并提示 /v1 问题。

        这是一类高频误诊来源：Base URL 多写了 /v1 导致 404，
        却被理解成「模型不存在」。
        """
        provider = any_provider(error_transport(404, {"error": {"message": "not found"}}))
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.NOT_FOUND
        assert exc.value.status_code == 404
        # 提示里必须同时有 /v1 与实际 URL
        assert "/v1" in exc.value.message
        assert exc.value.request_url is not None
        assert exc.value.request_url in str(exc.value)

    @pytest.mark.asyncio
    async def test_429_is_rate_limited(self, any_provider) -> None:
        provider = any_provider(error_transport(429, {"error": {"message": "slow down"}}))
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.RATE_LIMITED
        assert "限流" in exc.value.message

    @pytest.mark.asyncio
    async def test_500_is_network(self, any_provider) -> None:
        provider = any_provider(error_transport(500, {"error": {"message": "boom"}}))
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.NETWORK
        assert "服务商" in exc.value.message

    @pytest.mark.asyncio
    async def test_timeout_classified(self, any_provider) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.TimeoutException("timed out", request=request)

        provider = any_provider(httpx.MockTransport(handler))
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.TIMEOUT
        assert "超时" in exc.value.message

    @pytest.mark.asyncio
    async def test_network_error_classified(self, any_provider) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        provider = any_provider(httpx.MockTransport(handler))
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.NETWORK

    @pytest.mark.asyncio
    async def test_non_json_error_body_handled(self, any_provider) -> None:
        """错误体不是 JSON 时不能二次崩溃。"""
        provider = any_provider(error_transport(502, "<html>Bad Gateway</html>"))
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())
        assert exc.value.status_code == 502

    @pytest.mark.asyncio
    async def test_all_error_messages_are_chinese(self, any_provider) -> None:
        """规格 23.1：所有面向用户的错误信息必须是中文。"""
        for status in (401, 404, 429, 500):
            provider = any_provider(error_transport(status, {"error": {"message": "x"}}))
            with pytest.raises(ProviderError) as exc:
                await provider.complete(make_request())
            assert any("一" <= ch <= "鿿" for ch in exc.value.message), (
                f"状态码 {status} 的错误文案缺中文：{exc.value.message}"
            )


class TestMalformedResponses:
    @pytest.mark.asyncio
    async def test_anthropic_missing_content_field(self) -> None:
        """Base URL 指到了非 Anthropic 接口时的典型症状。"""
        provider = AnthropicProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=error_transport(200, {"unexpected": "shape"}),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.INVALID_RESPONSE
        assert "content" in exc.value.message

    @pytest.mark.asyncio
    async def test_openai_missing_choices_field(self) -> None:
        provider = OpenAICompatibleProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=error_transport(200, {"unexpected": "shape"}),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.INVALID_RESPONSE
        assert "choices" in exc.value.message

    @pytest.mark.asyncio
    async def test_anthropic_empty_text(self) -> None:
        provider = AnthropicProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=error_transport(200, {"content": [], "usage": {}}),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.EMPTY_RESPONSE

    @pytest.mark.asyncio
    async def test_openai_empty_content(self) -> None:
        provider = OpenAICompatibleProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=error_transport(
                200, {"choices": [{"message": {"content": ""}}], "usage": {}}
            ),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.EMPTY_RESPONSE

    @pytest.mark.asyncio
    async def test_invalid_json_body(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="{not valid json")

        provider = AnthropicProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.INVALID_RESPONSE


# ============================================================================
# 流式输出（规格 9.5）
# ============================================================================


def sse_transport(lines: list[str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content="\n".join(lines).encode("utf-8"),
            headers={"content-type": "text/event-stream"},
        )

    return httpx.MockTransport(handler)


class TestStreaming:
    @pytest.mark.asyncio
    async def test_anthropic_reassembles_deltas(self) -> None:
        lines = [
            'data: {"type":"message_start","message":{"id":"msg_1"}}',
            "",
            'data: {"type":"content_block_delta","delta":{"text":"林烬"}}',
            "",
            'data: {"type":"content_block_delta","delta":{"text":"睁开眼"}}',
            "",
            'data: {"type":"content_block_delta","delta":{"text":"。"}}',
            "",
            'data: {"type":"message_stop"}',
            "",
        ]
        provider = AnthropicProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY, transport=sse_transport(lines)
        )

        chunks = [c async for c in provider.stream_complete(make_request(stream=True))]
        assert "".join(chunks) == "林烬睁开眼。"
        assert len(chunks) == 3

    @pytest.mark.asyncio
    async def test_openai_reassembles_deltas(self) -> None:
        lines = [
            'data: {"choices":[{"delta":{"role":"assistant"}}]}',
            "",
            'data: {"choices":[{"delta":{"content":"林烬"}}]}',
            "",
            'data: {"choices":[{"delta":{"content":"睁开眼。"}}]}',
            "",
            'data: {"choices":[],"usage":{"prompt_tokens":10}}',
            "",
            "data: [DONE]",
            "",
        ]
        provider = OpenAICompatibleProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY, transport=sse_transport(lines)
        )

        chunks = [c async for c in provider.stream_complete(make_request(stream=True))]
        assert "".join(chunks) == "林烬睁开眼。"

    @pytest.mark.asyncio
    async def test_malformed_sse_line_does_not_break_stream(self) -> None:
        """上游偶发的畸形行不应中断整个流。"""
        lines = [
            'data: {"type":"content_block_delta","delta":{"text":"甲"}}',
            "",
            "data: {broken json",
            "",
            'data: {"type":"content_block_delta","delta":{"text":"乙"}}',
            "",
        ]
        provider = AnthropicProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY, transport=sse_transport(lines)
        )

        chunks = [c async for c in provider.stream_complete(make_request(stream=True))]
        assert "".join(chunks) == "甲乙"

    @pytest.mark.asyncio
    async def test_stream_error_classified(self) -> None:
        provider = AnthropicProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=error_transport(429, {"error": {"message": "slow down"}}),
        )
        with pytest.raises(ProviderError) as exc:
            async for _ in provider.stream_complete(make_request(stream=True)):
                pass

        assert exc.value.error_type is ProviderErrorType.RATE_LIMITED

    @pytest.mark.asyncio
    async def test_stream_timeout_mentions_draft_preserved(self) -> None:
        """规格 23.1：网络断开时保留本地草稿。错误文案要说明这点。"""

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.TimeoutException("timed out", request=request)

        provider = AnthropicProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY, transport=httpx.MockTransport(handler)
        )
        with pytest.raises(ProviderError) as exc:
            async for _ in provider.stream_complete(make_request(stream=True)):
                pass

        assert "草稿" in exc.value.message


# ============================================================================
# 连接测试（规格 25.1.1 第 4 条）
# ============================================================================


class TestConnectionTest:
    @pytest.mark.asyncio
    async def test_sends_real_business_request(self) -> None:
        """不能只探测主机可达，必须真发 POST /v1/messages。"""
        seen: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["method"] = request.method
            seen["url"] = str(request.url)
            return httpx.Response(
                200,
                json={
                    "model": FAKE_MODEL,
                    "content": [{"type": "text", "text": "pong"}],
                    "usage": {"input_tokens": 5, "output_tokens": 2},
                },
            )

        provider = AnthropicProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY, transport=httpx.MockTransport(handler)
        )
        result = await provider.test_connection_with_model(FAKE_MODEL)

        assert seen["method"] == "POST"
        assert seen["url"] == f"{FAKE_BASE}/v1/messages"
        assert result["ok"] is True
        assert result["latency_ms"] >= 0
        assert result["request_url"] == f"{FAKE_BASE}/v1/messages"

    @pytest.mark.asyncio
    async def test_200_on_root_is_not_enough(self) -> None:
        """规格 25.1.1 第 4 条：`GET /` 返回 200 只说明网站活着。

        这里模拟一个「网站活着但接口不对」的中转站：
        返回 200 但响应体不是 Messages API 格式。连接测试必须失败。
        """
        provider = AnthropicProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=error_transport(200, {"html": "welcome page"}),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.test_connection_with_model(FAKE_MODEL)

        assert exc.value.error_type is ProviderErrorType.INVALID_RESPONSE

    @pytest.mark.asyncio
    async def test_no_model_name_gives_clear_message(self) -> None:
        provider = AnthropicProvider(base_url=FAKE_BASE, api_key=FAKE_KEY)
        with pytest.raises(ProviderError) as exc:
            await provider.test_connection()
        assert "模型配置" in exc.value.message

    @pytest.mark.asyncio
    async def test_run_connection_test_dispatches(self) -> None:
        """registry 的统一入口对两种适配器都工作。"""
        provider = OpenAICompatibleProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=openai_success_transport(),
        )
        result = await run_connection_test(provider, FAKE_MODEL)
        assert result["ok"] is True

    @pytest.mark.asyncio
    async def test_run_connection_test_with_fake_provider(self) -> None:
        """Fake Provider 只有无参 test_connection，也要能走通。"""
        from providers.fake import FakeProvider

        result = await run_connection_test(FakeProvider(), FAKE_MODEL)
        assert result["ok"] is True


# ============================================================================
# Registry（唯一解密点）
# ============================================================================


def make_resolved(
    *,
    provider_type: ProviderType = ProviderType.ANTHROPIC,
    api_key_ref: str | None = "ref-1",
) -> ResolvedModel:
    return ResolvedModel(
        model_config_id="mc-1",
        model_name=FAKE_MODEL,
        provider_id="p-1",
        provider_type=provider_type,
        base_url=FAKE_BASE,
        api_key_ref=api_key_ref,
        context_window=200_000,
        max_output_tokens=4096,
        supports_structured=True,
        supports_streaming=True,
        supports_embedding=False,
        embedding_dimensions=None,
    )


class _StubSecretStore:
    """只实现 load_key 的假 SecretStore，避免测试依赖 DPAPI。"""

    def __init__(self, key: str = FAKE_KEY) -> None:
        self._key = key
        self.load_calls: list[str] = []

    def load_key(self, ref: str) -> str:
        self.load_calls.append(ref)
        return self._key


class TestRegistry:
    def test_anthropic_type_builds_anthropic_provider(self) -> None:
        store = _StubSecretStore()
        provider = build_provider(make_resolved(), store)  # type: ignore[arg-type]

        assert isinstance(provider, AnthropicProvider)
        assert store.load_calls == ["ref-1"]

    @pytest.mark.parametrize(
        "provider_type",
        [ProviderType.OPENAI, ProviderType.OPENAI_COMPATIBLE, ProviderType.DEEPSEEK],
    )
    def test_openai_family_shares_adapter(self, provider_type: ProviderType) -> None:
        """三种类型协议一致，共用适配器，但保留各自的类型标识。"""
        provider = build_provider(
            make_resolved(provider_type=provider_type), _StubSecretStore()  # type: ignore[arg-type]
        )

        assert isinstance(provider, OpenAICompatibleProvider)
        assert provider.provider_type == provider_type.value

    @pytest.mark.parametrize(
        "provider_type", [ProviderType.LOCAL, ProviderType.CUSTOM]
    )
    def test_reserved_types_give_clear_error(self, provider_type: ProviderType) -> None:
        """规格第 3 章把 local / custom 列为预留。

        用户选了要给明确中文提示，不能静默失败（规格 23.1）。
        """
        with pytest.raises(UnsupportedProviderTypeError) as exc:
            build_provider(
                make_resolved(provider_type=provider_type), _StubSecretStore()  # type: ignore[arg-type]
            )

        assert "尚未实现适配器" in str(exc.value)
        assert "当前支持" in str(exc.value)

    def test_missing_key_gives_clear_error(self) -> None:
        with pytest.raises(MissingApiKeyError) as exc:
            build_provider(make_resolved(api_key_ref=None), _StubSecretStore())  # type: ignore[arg-type]

        assert "尚未配置 API Key" in str(exc.value)

    def test_build_for_test_bypasses_secret_store(self) -> None:
        """用户填了 Key 但还没保存就点连接测试的场景。"""
        provider = build_provider_for_test(
            provider_type=ProviderType.ANTHROPIC,
            base_url=FAKE_BASE,
            api_key=FAKE_KEY,
        )
        assert isinstance(provider, AnthropicProvider)

    def test_build_for_test_rejects_reserved_types(self) -> None:
        with pytest.raises(UnsupportedProviderTypeError):
            build_provider_for_test(
                provider_type=ProviderType.LOCAL,
                base_url=FAKE_BASE,
                api_key=FAKE_KEY,
            )

    def test_provider_does_not_expose_key_attribute(self) -> None:
        """Provider 实例上不该有公开的 Key 属性。

        明文只存在于 `_api_key` 私有字段与 HTTP 头里，
        不应出现在任何公开接口上（规格 19.1）。
        """
        provider = build_provider(make_resolved(), _StubSecretStore())  # type: ignore[arg-type]

        public_attrs = [a for a in dir(provider) if not a.startswith("_")]
        for attr in public_attrs:
            assert "key" not in attr.lower(), f"公开属性 {attr} 可能泄漏 Key"


# ============================================================================
# embedding
# ============================================================================


class TestEmbedding:
    @pytest.mark.asyncio
    async def test_embed_returns_vectors(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"data": [{"embedding": [0.1, 0.2]}, {"embedding": [0.3, 0.4]}]},
            )

        provider = OpenAICompatibleProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY, transport=httpx.MockTransport(handler)
        )
        vectors = await provider.embed(["甲", "乙"], model_name="fake-embedding-model")

        assert vectors == [[0.1, 0.2], [0.3, 0.4]]

    @pytest.mark.asyncio
    async def test_embed_hits_embeddings_url(self) -> None:
        seen: dict[str, str] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            return httpx.Response(200, json={"data": [{"embedding": [0.1]}]})

        provider = OpenAICompatibleProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY, transport=httpx.MockTransport(handler)
        )
        await provider.embed(["甲"], model_name="fake-embedding-model")

        assert seen["url"] == f"{FAKE_BASE}/v1/embeddings"

    @pytest.mark.asyncio
    async def test_embed_malformed_response(self) -> None:
        provider = OpenAICompatibleProvider(
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=error_transport(200, {"wrong": "shape"}),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.embed(["甲"], model_name="fake-embedding-model")

        assert exc.value.error_type is ProviderErrorType.INVALID_RESPONSE
