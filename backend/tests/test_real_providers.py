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
from typing import Any, TypedDict

import httpx
import pytest

from providers.base import (
    CompletionRequest,
    ProviderError,
    ProviderErrorType,
)
from providers.litellm_provider import (
    LiteLLMProvider,
    litellm_api_base,
    litellm_model_string,
)
from providers.registry import (
    MissingApiKeyError,
    UnsupportedProviderTypeError,
    build_provider,
    build_provider_for_test,
    run_connection_test,
)
from providers.retrying import RetryingProvider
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

        provider = LiteLLMProvider(
        provider_type="anthropic",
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

        provider = LiteLLMProvider(
        provider_type="openai_compatible",
            base_url=normalize_base_url(configured), api_key=FAKE_KEY
        )
        assert provider.chat_url == "https://provider.example.com/v1/chat/completions"
        assert "/v1/v1" not in provider.chat_url

    @pytest.mark.parametrize(
        "configured",
        [
            "https://provider.example.com/v1/chat/completions",
            "https://provider.example.com/v1/chat/completions/",
        ],
    )
    def test_openai_base_url_with_endpoint_is_normalized(self, configured: str) -> None:
        """Base URL 已含 /chat/completions 时规范化掉，禁止重复拼接。"""
        from providers.base import normalize_base_url

        provider = LiteLLMProvider(
        provider_type="openai_compatible",
            base_url=normalize_base_url(configured), api_key=FAKE_KEY
        )
        assert provider.chat_url == "https://provider.example.com/v1/chat/completions"
        assert provider.chat_url.count("/chat/completions") == 1

    def test_base_url_with_query_string_rejected(self) -> None:
        """带查询参数的 Base URL 可能夹带凭据，直接拒绝。"""
        from providers.base import normalize_base_url

        with pytest.raises(ValueError):
            normalize_base_url("https://provider.example.com/v1?key=secret-token")

    def test_subpath_proxy_preserved(self) -> None:
        """子路径中转站：只去尾部 /v1，保留中间路径。"""
        from providers.base import normalize_base_url

        provider = LiteLLMProvider(
        provider_type="anthropic",
            base_url=normalize_base_url("https://provider.example.com/proxy/v1"),
            api_key=FAKE_KEY,
        )
        assert provider.messages_url == "https://provider.example.com/proxy/v1/messages"

    def test_anthropic_count_tokens_url(self) -> None:
        provider = LiteLLMProvider(provider_type="anthropic", base_url=FAKE_BASE, api_key=FAKE_KEY)
        assert provider.count_tokens_url == f"{FAKE_BASE}/v1/messages/count_tokens"

    def test_openai_embeddings_url(self) -> None:
        provider = LiteLLMProvider(provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY)
        assert provider.embeddings_url == f"{FAKE_BASE}/v1/embeddings"


# ============================================================================
# 协议差异（请求头与请求体）
# ============================================================================


def _system_text(system: object) -> str:
    """取 system 的文本，兼容纯字符串与 content block 数组两种形态。

    LiteLLM 发 Anthropic 请求时用 block 数组（支持 cache_control），
    旧的手写适配器用纯字符串。两者都是合法的 Anthropic 请求体，
    断言要盯语义而不是某一种序列化形态。
    """
    if isinstance(system, str):
        return system
    if isinstance(system, list):
        return "".join(b.get("text", "") for b in system if isinstance(b, dict))
    raise AssertionError(f"意外的 system 字段类型：{type(system).__name__}")


class _Captured(TypedDict, total=False):
    method: str
    url: str
    headers: httpx.Headers
    payload: dict[str, Any]


def capture_transport(sink: _Captured, *, provider_type: str = "anthropic") -> httpx.MockTransport:
    """记录真实发出的请求，并回一个该协议的最小合法响应。

    协议差异的断言改成「捕获真实请求」而不是调 Provider 的私有方法：
    原先测的是手写适配器的 `_build_payload()` / `_headers()`，那两个方法
    在改用 LiteLLM 之后不复存在（请求体由 LiteLLM 构造）。
    捕获真实请求的判据更强 —— 它验证的是**实际发到网络上的字节**，
    而不是某个内部方法的返回值。
    """

    def handler(request: httpx.Request) -> httpx.Response:
        sink["method"] = request.method
        sink["url"] = str(request.url)
        sink["headers"] = request.headers
        sink["payload"] = json.loads(request.content.decode("utf-8"))

        if provider_type == "anthropic":
            return httpx.Response(200, json={
                "id": "msg_fake_for_test",
                "type": "message",
                "role": "assistant",
                "model": FAKE_MODEL,
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "content": [{"type": "text", "text": "ok"}],
                "usage": {"input_tokens": 1, "output_tokens": 1},
            })
        return httpx.Response(200, json={
            "id": "chatcmpl_fake_for_test",
            "object": "chat.completion",
            "model": FAKE_MODEL,
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": "ok"},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        })

    return httpx.MockTransport(handler)


async def _send(provider: LiteLLMProvider, **overrides) -> None:
    """发一次请求，忽略响应。用于只关心请求形态的测试。"""
    await provider.complete(make_request(**overrides))


class TestBaseUrlEscapeHatchJoining:
    """两个逃生口必须真的改变最终 URL，而不只是被存下来。

    存对了但拼错了等于没做——所以这里断言的是端点属性，不是存储值。
    """

    def test_no_version_mode_omits_v1(self) -> None:
        """API 根不在 /v1 下的中转站：补 /chat/completions，不补 /v1。"""
        from providers.base import normalize_base_url

        provider = LiteLLMProvider(
            provider_type="openai_compatible",
            base_url=normalize_base_url("https://relay.example.com/api/openai/"),
            api_key=FAKE_KEY,
        )
        assert provider.base_mode == "no_version"
        assert provider.chat_url == "https://relay.example.com/api/openai/chat/completions"
        assert "/v1" not in provider.chat_url
        assert provider.models_url == "https://relay.example.com/api/openai/models"

    def test_no_version_mode_anthropic(self) -> None:
        from providers.base import normalize_base_url

        provider = LiteLLMProvider(
            provider_type="anthropic",
            base_url=normalize_base_url("https://relay.example.com/api/claude/"),
            api_key=FAKE_KEY,
        )
        assert provider.messages_url == "https://relay.example.com/api/claude/messages"
        assert "/v1" not in provider.messages_url

    def test_exact_mode_appends_nothing(self) -> None:
        """原样模式：用户给的就是完整端点，一个字符都不加。"""
        from providers.base import normalize_base_url

        configured = "https://relay.example.com/weird/hook/completions#"
        provider = LiteLLMProvider(
            provider_type="openai_compatible",
            base_url=normalize_base_url(configured),
            api_key=FAKE_KEY,
        )
        assert provider.base_mode == "exact"
        expected = "https://relay.example.com/weird/hook/completions"
        assert provider.chat_url == expected
        assert provider.request_url == expected
        assert provider.api_base == expected

    def test_exact_mode_keeps_user_v1(self) -> None:
        """原样模式下用户自己写的 /v1 必须留着，不能被剥。"""
        from providers.base import normalize_base_url

        provider = LiteLLMProvider(
            provider_type="openai_compatible",
            base_url=normalize_base_url("https://relay.example.com/v1/chat/completions#"),
            api_key=FAKE_KEY,
        )
        assert provider.chat_url == "https://relay.example.com/v1/chat/completions"
        assert provider.chat_url.count("/v1") == 1
        assert provider.chat_url.count("/chat/completions") == 1

    def test_default_mode_unchanged(self) -> None:
        """回归锁：加了逃生口之后，默认模式的行为必须一个字没变。"""
        from providers.base import normalize_base_url

        for configured in (
            "https://provider.example.com",
            "https://provider.example.com/",
            "https://provider.example.com/v1",
            "https://provider.example.com/v1/",
        ):
            provider = LiteLLMProvider(
                provider_type="openai_compatible",
                base_url=normalize_base_url(configured),
                api_key=FAKE_KEY,
            )
            assert provider.base_mode == "versioned"
            assert provider.chat_url == "https://provider.example.com/v1/chat/completions"

    @pytest.mark.asyncio
    async def test_no_version_mode_actually_requested(self) -> None:
        """不只看属性——真发一次请求，断言 litellm 打到的就是这个 URL。"""
        from providers.base import normalize_base_url

        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            return httpx.Response(200, json={
                "id": "chatcmpl_fake_for_test",
                "object": "chat.completion",
                "model": FAKE_MODEL,
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": "ok"},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            })

        provider = LiteLLMProvider(
            provider_type="openai_compatible",
            base_url=normalize_base_url("https://relay.example.com/api/openai/"),
            api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        await _send(provider)

        assert seen, "没有观测到任何请求"
        assert seen[0] == "https://relay.example.com/api/openai/chat/completions"
        assert "/v1" not in seen[0]


class TestProtocolTranslation:
    """协议差异必须真的体现在发出的请求里。

    全部通过捕获真实 HTTP 请求断言，不碰 Provider 的内部方法。
    """

    @pytest.mark.asyncio
    async def test_anthropic_uses_x_api_key(self) -> None:
        sink: _Captured = {}
        provider = LiteLLMProvider(
            provider_type="anthropic", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=capture_transport(sink),
        )
        await _send(provider)

        assert sink["headers"]["x-api-key"] == FAKE_KEY
        assert "anthropic-version" in sink["headers"]
        assert "authorization" not in sink["headers"]

    @pytest.mark.asyncio
    async def test_openai_uses_bearer(self) -> None:
        sink: _Captured = {}
        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=capture_transport(sink, provider_type="openai_compatible"),
        )
        await _send(provider)

        assert sink["headers"]["authorization"] == f"Bearer {FAKE_KEY}"
        assert "x-api-key" not in sink["headers"]

    @pytest.mark.asyncio
    async def test_anthropic_system_is_top_level(self) -> None:
        sink: _Captured = {}
        provider = LiteLLMProvider(
            provider_type="anthropic", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=capture_transport(sink),
        )
        await _send(provider, system_prompt="红线提示")

        assert _system_text(sink["payload"]["system"]) == "红线提示"
        assert all(m.get("role") != "system" for m in sink["payload"]["messages"])

    @pytest.mark.asyncio
    async def test_openai_system_becomes_first_message(self) -> None:
        sink: _Captured = {}
        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=capture_transport(sink, provider_type="openai_compatible"),
        )
        await _send(provider, system_prompt="红线提示")

        assert sink["payload"]["messages"][0] == {"role": "system", "content": "红线提示"}
        assert "system" not in sink["payload"]

    @pytest.mark.asyncio
    async def test_no_system_prompt_omits_field(self) -> None:
        anthropic_sink: _Captured = {}
        anthropic = LiteLLMProvider(
            provider_type="anthropic", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=capture_transport(anthropic_sink),
        )
        await _send(anthropic, system_prompt=None)
        assert "system" not in anthropic_sink["payload"]

        openai_sink: _Captured = {}
        openai = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=capture_transport(openai_sink, provider_type="openai_compatible"),
        )
        await _send(openai, system_prompt=None)
        assert all(m.get("role") != "system" for m in openai_sink["payload"]["messages"])

    @pytest.mark.asyncio
    async def test_openai_structured_output_uses_response_format(self) -> None:
        """OpenAI 有原生结构化输出参数，用它比只靠 prompt 可靠。"""
        sink: _Captured = {}
        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=capture_transport(sink, provider_type="openai_compatible"),
        )
        schema = {"type": "object", "properties": {"title": {"type": "string"}}}
        await _send(provider, response_schema=schema)

        response_format = sink["payload"]["response_format"]
        assert response_format["type"] == "json_schema"
        assert response_format["json_schema"]["schema"] == schema
        assert response_format["json_schema"]["strict"] is True

    @pytest.mark.asyncio
    async def test_openai_stream_requests_usage(self) -> None:
        """流式下也要拿 usage，否则 token 统计会缺失（规格 3.6）。"""
        sink: _Captured = {}

        def handler(request: httpx.Request) -> httpx.Response:
            sink["payload"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=b'data: {"choices":[{"delta":{"content":"x"},"index":0}]}\n\n'
                        b"data: [DONE]\n\n",
            )

        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        async for _ in provider.stream_complete(make_request(stream=True)):
            pass

        assert sink["payload"]["stream"] is True
        assert sink["payload"]["stream_options"] == {"include_usage": True}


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
                "type": "message",
                "role": "assistant",
                "stop_sequence": None,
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
        provider = LiteLLMProvider(
        provider_type="anthropic",
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=anthropic_success_transport(),
        )
        response = await provider.complete(make_request())

        assert response.text == "林烬睁开眼。"
        assert response.model_name == FAKE_MODEL
        # 120 + 30（cache_read_input_tokens）= 150。
        #
        # Anthropic 的 input_tokens **不含**缓存命中部分，OpenAI 的
        # prompt_tokens **含**，LiteLLM 统一到 OpenAI 语义。原先的手写
        # 适配器直接读 Anthropic 原始字段，少算了缓存那部分输入 tokens ——
        # 写进 agent_runs 的成本会偏低（规格 3.6）。新数字更准确。
        # 下面 openai 的用例读的是同一份数字，两条协议因此对齐。
        assert response.usage.input_tokens == 150
        assert response.usage.output_tokens == 45
        assert response.usage.cached_tokens == 30

    @pytest.mark.asyncio
    async def test_openai_parses_text_and_usage(self) -> None:
        provider = LiteLLMProvider(
        provider_type="openai_compatible",
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=openai_success_transport(),
        )
        response = await provider.complete(make_request())

        assert response.text == "林烬睁开眼。"
        assert response.usage.input_tokens == 120
        assert response.usage.output_tokens == 45
        assert response.usage.cached_tokens == 30

    @pytest.mark.asyncio
    async def test_two_protocols_report_identical_usage(self) -> None:
        """两条协议的 usage 归一化后必须给出相同的数字。

        这条测试的价值在于两个 mock 给的是**不同协议的原始字段**：

        场景固定为「总输入 150 个 token，其中 30 个来自缓存命中」，
        两条协议对这同一件事的表达方式不同：

        | 协议 | 原始字段 |
        | --- | --- |
        | Anthropic | `input_tokens` 120（**不含**缓存）+ `cache_read_input_tokens` 30 |
        | OpenAI | `prompt_tokens` 150（**已含**缓存）+ `cached_tokens` 30 |

        归一化后两边都应报 150。原先手写的适配器直接读各自协议的原始字段，
        于是同一次调用在 Anthropic 下记 120、在 OpenAI 下记 150 ——
        写进 `agent_runs` 的成本因协议而异（规格 3.6）。
        切到 LiteLLM 后两边对齐到 OpenAI 语义。

        换 Provider 不该改变成本口径，所以这条一致性必须有测试守着。
        """
        # mock 在本测试内自建，不复用上面两个共享 transport ——
        # 那两个的数字并不描述同一次调用（一个 prompt_tokens=120、
        # 一个 input_tokens=120+cache 30），拿来比一致性会得出假结论。
        #
        # 这里刻意让两份 mock 描述**同一次真实调用**：总输入 150 个 token，
        # 其中 30 个来自缓存命中。两条协议对这同一件事的表达方式不同。
        def anthropic_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "id": "msg_fake_for_test", "type": "message", "role": "assistant",
                "model": FAKE_MODEL, "stop_reason": "end_turn", "stop_sequence": None,
                "content": [{"type": "text", "text": "ok"}],
                # Anthropic：input_tokens 不含缓存，另给 cache_read_input_tokens
                "usage": {
                    "input_tokens": 120,
                    "output_tokens": 45,
                    "cache_read_input_tokens": 30,
                },
            })

        def openai_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "id": "chatcmpl_fake_for_test", "object": "chat.completion",
                "model": FAKE_MODEL,
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": "ok"},
                    "finish_reason": "stop",
                }],
                # OpenAI：prompt_tokens 已含缓存部分
                "usage": {
                    "prompt_tokens": 150,
                    "completion_tokens": 45,
                    "prompt_tokens_details": {"cached_tokens": 30},
                },
            })

        anthropic = LiteLLMProvider(
            provider_type="anthropic", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(anthropic_handler),
        )
        openai = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(openai_handler),
        )

        a = (await anthropic.complete(make_request())).usage
        o = (await openai.complete(make_request())).usage

        assert (a.input_tokens, a.output_tokens, a.cached_tokens) == (150, 45, 30)
        assert (o.input_tokens, o.output_tokens, o.cached_tokens) == (150, 45, 30)
        assert a == o, (
            "两条协议对同一次调用报出了不同的 token 用量。"
            "换 Provider 不该改变成本口径。"
        )

    @pytest.mark.asyncio
    async def test_raw_meta_excludes_content(self) -> None:
        """raw_meta 只留排错元信息，不含正文（规格 19.3）。"""
        provider = LiteLLMProvider(
        provider_type="anthropic",
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=anthropic_success_transport(),
        )
        response = await provider.complete(make_request())

        serialized = json.dumps(response.raw_meta, ensure_ascii=False)
        assert "林烬" not in serialized
        # LiteLLM 把两条协议的结束原因归一化成 OpenAI 的 finish_reason
        # （Anthropic 的 "end_turn" → "stop"）。字段名与取值都随之变化，
        # 但本条测试要守的语义不变：raw_meta 只留排错元信息，不含正文。
        assert response.raw_meta["finish_reason"] == "stop"
        assert "stop_reason" not in response.raw_meta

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
                    "id": "msg_fake_for_test",
                    "type": "message",
                    "role": "assistant",
                    "stop_reason": "end_turn",
                    "stop_sequence": None,
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                },
            )

        provider = LiteLLMProvider(
        provider_type="anthropic",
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
            return LiteLLMProvider(
        provider_type="anthropic",
                base_url=FAKE_BASE, api_key=FAKE_KEY, transport=transport
            )
        return LiteLLMProvider(
        provider_type="openai_compatible",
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
    async def test_500_is_upstream_unavailable_not_network(self, any_provider) -> None:
        """5xx 归 UPSTREAM_UNAVAILABLE，**不能**归 NETWORK。

        这条断言的由来是一次真实误诊：中转站返回
        503 "No available channel for model ... under group default"，
        当时的实现把 status >= 500 一律归为 NETWORK。用户看到「network」
        去排查自己的网络，而真实原因是上游没有该模型的渠道 ——
        请求已到达上游、鉴权已通过、路径正确。

        判据：能收到上游的 HTTP 状态码，就说明本地网络是通的，不是 NETWORK。
        """
        provider = any_provider(error_transport(500, {"error": {"message": "boom"}}))
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.UPSTREAM_UNAVAILABLE
        assert exc.value.error_type is not ProviderErrorType.NETWORK
        assert exc.value.status_code == 500
        assert "上游服务不可用" in exc.value.message

    @pytest.mark.asyncio
    async def test_503_no_channel_is_upstream_not_network(self, any_provider) -> None:
        """本次故障的原始形态：503 + 「找不到渠道」。

        文案必须指向「模型 ID 是否为上游真实存在的 ID」，
        而不是让用户去查网络。
        """
        provider = any_provider(
            error_transport(
                503,
                {"error": {"message": "No available channel for model under group default"}},
            )
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.UPSTREAM_UNAVAILABLE
        assert exc.value.status_code == 503
        assert "模型 ID" in exc.value.message
        # 不得把用户引向排查本地网络。
        assert "检查本机网络" not in exc.value.message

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


class TestUpstream400Classification:
    @pytest.mark.asyncio
    async def test_400_is_invalid_request_with_protocol_hint(self) -> None:
        """上游 400 单独分类，并提示协议与字段可能不受支持。"""
        provider = LiteLLMProvider(
        provider_type="openai_compatible",
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=error_transport(
                400, {"error": {"message": "unsupported parameter: response_format"}}
            ),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.INVALID_REQUEST
        assert exc.value.status_code == 400
        assert "/chat/completions" in exc.value.message
        assert "response_format" in exc.value.message

    @pytest.mark.asyncio
    async def test_400_detail_redacts_bearer_credentials(self) -> None:
        """上游回显 Authorization 时必须脱敏，Key 不得进入错误文案。"""
        provider = LiteLLMProvider(
        provider_type="openai_compatible",
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=error_transport(
                400,
                {"error": {"message": f"bad header Authorization: Bearer {FAKE_KEY}"}},
            ),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert FAKE_KEY not in exc.value.message
        assert "Bearer" not in exc.value.message
        assert "已脱敏" in exc.value.message

    @pytest.mark.asyncio
    async def test_400_detail_redacts_echoed_request_body(self) -> None:
        """上游回显请求正文时脱敏，避免完整 prompt 落进错误与日志。"""
        provider = LiteLLMProvider(
        provider_type="openai_compatible",
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=error_transport(
                400,
                {"error": {"message": '{"messages": [{"role": "user", "content": "测试输入"}]}'}},
            ),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert "测试输入" not in exc.value.message
        assert "已脱敏" in exc.value.message


class TestMalformedResponses:
    @pytest.mark.asyncio
    async def test_anthropic_missing_content_field(self) -> None:
        """Base URL 指到了非 Anthropic 接口时的典型症状。"""
        provider = LiteLLMProvider(
        provider_type="anthropic",
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=error_transport(200, {"unexpected": "shape"}),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.INVALID_RESPONSE
        assert "content" in exc.value.message

    @pytest.mark.asyncio
    async def test_openai_missing_choices_field(self) -> None:
        provider = LiteLLMProvider(
        provider_type="openai_compatible",
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=error_transport(200, {"unexpected": "shape"}),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.INVALID_RESPONSE
        assert "choices" in exc.value.message

    @pytest.mark.asyncio
    async def test_anthropic_empty_text(self) -> None:
        provider = LiteLLMProvider(
        provider_type="anthropic",
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            # stop_reason 等字段必须给：litellm 解析 Anthropic 响应时会读它们，
            # 缺了会先抛解析错误，走不到「内容为空」这条判断上。
            transport=error_transport(200, {
                "id": "msg_fake_for_test", "type": "message", "role": "assistant",
                "model": FAKE_MODEL, "stop_reason": "end_turn", "stop_sequence": None,
                "content": [], "usage": {"input_tokens": 1, "output_tokens": 0},
            }),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.EMPTY_RESPONSE

    @pytest.mark.asyncio
    async def test_openai_empty_content(self) -> None:
        provider = LiteLLMProvider(
        provider_type="openai_compatible",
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

        provider = LiteLLMProvider(
        provider_type="anthropic",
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
        provider = LiteLLMProvider(
        provider_type="anthropic",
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
        provider = LiteLLMProvider(
        provider_type="openai_compatible",
            base_url=FAKE_BASE, api_key=FAKE_KEY, transport=sse_transport(lines)
        )

        chunks = [c async for c in provider.stream_complete(make_request(stream=True))]
        assert "".join(chunks) == "林烬睁开眼。"

    @pytest.mark.asyncio
    async def test_malformed_sse_line_truncates_stream_known_regression(self) -> None:
        """畸形 SSE 行会截断流。**这是切到 LiteLLM 后的已知能力回退。**

        原先手写的 SSE 解析器遇到解析不了的行会跳过、继续读下一行，
        所以这个用例原本断言得到「甲乙」。LiteLLM 的流式处理器不同：
        遇到畸形行就停止产出，且**不抛异常**，`finish_reason` 仍报 "stop"。
        实测结果是只拿到「甲」，调用方无法从返回值判断内容被截断了。

        为什么接受这个回退而不是绕开 LiteLLM 自己解析 SSE：

        - 自己解析 SSE 等于把「协议适配交给 LiteLLM」这个决定推翻一半，
          两条协议的流式格式差异又要自己维护，回到重构前的成本。
        - 后果被草稿机制兜住：流式产出的是草稿，不是 Canon（最高原则 13）。
          用户在编辑器里看到的就是实际收到的文本，截断可见。
          只有用户确认的章节修订才会成为 Canon，所以截断不会污染小说记忆。
        - 畸形 SSE 行是上游异常行为，正常服务商不产生。

        **这条测试保留且必须继续通过**：它把当前的真实行为钉死。
        若将来 LiteLLM 修了这个问题，本测试会失败 —— 那正是我们想要的提醒，
        届时把断言改回「甲乙」并删掉这段说明。删掉测试则会让这个回退
        彻底失去可见性。

        风险与后续建议已写入交付报告。
        """
        lines = [
            'data: {"type":"content_block_delta","delta":{"text":"甲"}}',
            "",
            "data: {broken json",
            "",
            'data: {"type":"content_block_delta","delta":{"text":"乙"}}',
            "",
        ]
        provider = LiteLLMProvider(
            provider_type="anthropic",
            base_url=FAKE_BASE, api_key=FAKE_KEY, transport=sse_transport(lines)
        )

        chunks = [c async for c in provider.stream_complete(make_request(stream=True))]
        received = "".join(chunks)

        # 畸形行之前的内容不丢。
        assert received == "甲", (
            f"预期只收到畸形行之前的「甲」，实际收到 {received!r}。"
            "若收到「甲乙」，说明 LiteLLM 已修复畸形行处理 —— "
            "请把本测试的断言改回「甲乙」并删除说明中的回退描述。"
        )
        assert "乙" not in received, "畸形行之后的内容在当前 LiteLLM 版本下不可达"

    @pytest.mark.asyncio
    async def test_stream_error_classified(self) -> None:
        provider = LiteLLMProvider(
        provider_type="anthropic",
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

        provider = LiteLLMProvider(
        provider_type="anthropic",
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
                    "id": "msg_fake_for_test",
                    "type": "message",
                    "role": "assistant",
                    "stop_reason": "end_turn",
                    "stop_sequence": None,
                    "usage": {"input_tokens": 5, "output_tokens": 2},
                },
            )

        provider = LiteLLMProvider(
        provider_type="anthropic",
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
        provider = LiteLLMProvider(
        provider_type="anthropic",
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=error_transport(200, {"html": "welcome page"}),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.test_connection_with_model(FAKE_MODEL)

        assert exc.value.error_type is ProviderErrorType.INVALID_RESPONSE

    @pytest.mark.asyncio
    async def test_no_model_name_gives_clear_message(self) -> None:
        provider = LiteLLMProvider(provider_type="anthropic", base_url=FAKE_BASE, api_key=FAKE_KEY)
        with pytest.raises(ProviderError) as exc:
            await provider.test_connection()
        assert "模型配置" in exc.value.message

    @pytest.mark.asyncio
    async def test_run_connection_test_dispatches(self) -> None:
        """registry 的统一入口对两种适配器都工作。"""
        provider = LiteLLMProvider(
        provider_type="openai_compatible",
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=openai_success_transport(),
        )
        result = await run_connection_test(provider, FAKE_MODEL)
        assert result["ok"] is True

    @pytest.mark.asyncio
    async def test_openai_test_uses_chat_completions_protocol_once(self) -> None:
        """连接测试走 OpenAI Chat Completions，模型名原样传递，路径只拼一次。"""
        seen: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["method"] = request.method
            seen["url"] = str(request.url)
            seen["auth"] = request.headers.get("Authorization", "")
            seen["body"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "model": FAKE_MODEL,
                    "choices": [
                        {"finish_reason": "stop", "message": {"content": "pong"}}
                    ],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                },
            )

        provider = LiteLLMProvider(
            provider_type="openai_compatible",
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        result = await provider.test_connection_with_model(FAKE_MODEL)

        assert seen["method"] == "POST"
        assert seen["url"] == f"{FAKE_BASE}/v1/chat/completions"
        assert str(seen["url"]).count("/chat/completions") == 1
        assert seen["auth"] == f"Bearer {FAKE_KEY}"
        body = seen["body"]
        assert body["model"] == FAKE_MODEL  # 模型 ID 原样传递
        assert body["messages"][0]["role"] == "user"
        assert "max_tokens" in body
        assert result["request_url"] == f"{FAKE_BASE}/v1/chat/completions"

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
        wire_model_id=FAKE_MODEL,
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

        # 全部类型都走 LiteLLMProvider；类型差异体现在 provider_type 标识
        # 与它推导出的 model 串 / api_base 上，不再是不同的类。
        #
        # 外面还套着一层重试装饰器（规格 17.5，providers/retrying.py），
        # 所以要穿过 `.inner` 看适配器本体。断言仍然落在具体类上而不是放宽成
        # `hasattr(provider, "complete")`：这条测试的用途正是钉住「三种 provider_type
        # 共用同一个适配器」，放宽了就测不到那件事。
        assert isinstance(provider, RetryingProvider)
        assert isinstance(provider.inner, LiteLLMProvider)
        assert provider.provider_type == "anthropic"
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

        assert isinstance(provider.inner, LiteLLMProvider)  # 见上一条：穿过重试层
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
        assert isinstance(provider, LiteLLMProvider)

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

        provider = LiteLLMProvider(
        provider_type="openai_compatible",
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

        provider = LiteLLMProvider(
        provider_type="openai_compatible",
            base_url=FAKE_BASE, api_key=FAKE_KEY, transport=httpx.MockTransport(handler)
        )
        await provider.embed(["甲"], model_name="fake-embedding-model")

        assert seen["url"] == f"{FAKE_BASE}/v1/embeddings"

    @pytest.mark.asyncio
    async def test_embed_malformed_response(self) -> None:
        provider = LiteLLMProvider(
        provider_type="openai_compatible",
            base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=error_transport(200, {"wrong": "shape"}),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.embed(["甲"], model_name="fake-embedding-model")

        assert exc.value.error_type is ProviderErrorType.INVALID_RESPONSE
