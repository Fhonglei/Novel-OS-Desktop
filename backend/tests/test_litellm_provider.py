"""LiteLLMProvider 的映射规则、环境变量隔离与异常翻译。

规格依据：第 3 章、第 9.5 节、第 19.1 节（凭据不外泄）、第 23.1 节（错误处理）、
第 24.1 节（测试不依赖真实 Key 与网络）、第 25.1.1 节（Base URL 拼接）。

全部用假 Key + `httpx.MockTransport`，零网络请求。

## 这个文件守什么

四件在重构中最容易悄悄错掉、且错了不会立刻报错的事：

1. **模型串与 api_base 的映射**。两条协议的 URL 拼接规则不同，写错就 404，
   然后被误诊成「模型不存在」（规格 25.1.1 点名的高频误诊来源）。
2. **环境变量隔离**。litellm 到处读 `XXX_API_KEY` / `XXX_API_BASE`。用户机器上
   恰好有这些变量时，会静默覆盖他在 UI 里填的配置 —— 调到一个自己没配过的
   模型或站点，且毫无提示。
3. **异常翻译**。litellm 的原始异常不得泄漏到 Agent 层，且分类必须正确
   （5xx 不能报成本地网络问题）。
4. **离线可用**。tiktoken 不得联网下载 BPE 文件，否则桌面版离线首启崩溃。
"""

from __future__ import annotations

import os

import httpx
import pytest

from providers.base import CompletionRequest, ProviderError, ProviderErrorType
from providers.litellm_provider import (
    LiteLLMProvider,
    litellm_api_base,
    litellm_model_string,
    map_litellm_error,
)

FAKE_BASE = "https://provider.example.com"
FAKE_KEY = "test-key-not-real-0000"
FAKE_MODEL = "fake-model-for-test"

#: 假的环境变量值。用于证明它们**没有**被采纳。
INTRUDER_KEY = "intruder-key-must-not-be-used"
INTRUDER_BASE = "https://intruder.example.net"


def make_request(**overrides) -> CompletionRequest:
    defaults = dict(
        model_name=FAKE_MODEL,
        system_prompt=None,
        messages=[{"role": "user", "content": "测试输入"}],
        max_output_tokens=64,
    )
    defaults.update(overrides)
    return CompletionRequest(**defaults)


def anthropic_ok(sink: dict | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if sink is not None:
            sink["url"] = str(request.url)
            sink["headers"] = request.headers
        return httpx.Response(200, json={
            "id": "msg_fake_for_test", "type": "message", "role": "assistant",
            "model": FAKE_MODEL, "stop_reason": "end_turn", "stop_sequence": None,
            "content": [{"type": "text", "text": "ok"}],
            "usage": {"input_tokens": 1, "output_tokens": 1},
        })

    return httpx.MockTransport(handler)


def openai_ok(sink: dict | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if sink is not None:
            sink["url"] = str(request.url)
            sink["headers"] = request.headers
        return httpx.Response(200, json={
            "id": "chatcmpl_fake", "object": "chat.completion", "model": FAKE_MODEL,
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": "ok"},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        })

    return httpx.MockTransport(handler)


# ============================================================================
# 一、模型串与 api_base 的映射（规格 25.1.1）
# ============================================================================


class TestModelStringMapping:
    """provider_type + wire ID -> litellm 的 model 参数。"""

    def test_anthropic_prefix(self) -> None:
        assert litellm_model_string("anthropic", FAKE_MODEL) == f"anthropic/{FAKE_MODEL}"

    @pytest.mark.parametrize(
        "provider_type", ["openai", "openai_compatible", "deepseek"]
    )
    def test_openai_family_all_use_openai_prefix(self, provider_type: str) -> None:
        """三种类型都映射到 `openai/`，**deepseek 也是**。

        deepseek 刻意不走 litellm 的 `deepseek/` 前缀：那条分支会读
        `DEEPSEEK_API_BASE` 环境变量并硬编码一个默认域名，既违反最高原则
        15、16（不硬编码供应商），又会让环境变量静默覆盖用户在 UI 填的
        Base URL。用 `openai/` + 显式 api_base 完全绕开。
        """
        assert litellm_model_string(provider_type, FAKE_MODEL) == f"openai/{FAKE_MODEL}"

    def test_unknown_type_raises_chinese_error(self) -> None:
        with pytest.raises(ProviderError) as exc:
            litellm_model_string("local", FAKE_MODEL)
        assert "没有对应的协议映射" in exc.value.message

    def test_wire_id_is_passed_through_verbatim(self) -> None:
        """wire ID 原样透传，不做大小写转换或任何规范化。

        wire ID 大小写敏感，改一个字符上游就找不到渠道。
        """
        odd = "Weird-Model.ID_v2:Beta"
        assert litellm_model_string("openai", odd).endswith(odd)


class TestApiBaseMapping:
    """provider_type + base_url -> litellm 的 api_base。

    两条协议的补全规则不同，这是本次重构最容易写错的一处：

    - OpenAI 家族：litellm 只补 `chat/completions`，所以 api_base 要带 `/v1`
    - Anthropic：litellm 自己补 `/v1/messages`，所以 api_base **不能**带
    """

    def test_anthropic_does_not_append_v1(self) -> None:
        assert litellm_api_base("anthropic", FAKE_BASE) == FAKE_BASE

    @pytest.mark.parametrize(
        "provider_type", ["openai", "openai_compatible", "deepseek"]
    )
    def test_openai_family_appends_v1(self, provider_type: str) -> None:
        assert litellm_api_base(provider_type, FAKE_BASE) == f"{FAKE_BASE}/v1"

    def test_openai_v1_append_is_idempotent(self) -> None:
        """已带 /v1 时不再重复追加。

        规范化后的 base_url 不该带 /v1，但外部直接构造 Provider 时可能带。
        拼出 /v1/v1/chat/completions 会让上游 404，然后被误诊成
        「模型不存在」—— 规格 25.1.1 点名的高频误诊来源。
        """
        assert litellm_api_base("openai_compatible", f"{FAKE_BASE}/v1") == f"{FAKE_BASE}/v1"

    def test_trailing_slash_stripped(self) -> None:
        assert litellm_api_base("anthropic", f"{FAKE_BASE}/") == FAKE_BASE
        assert litellm_api_base("openai", f"{FAKE_BASE}/") == f"{FAKE_BASE}/v1"


class TestActualRequestUrl:
    """最终真的打到哪个 URL —— 用捕获真实请求验证，不看属性。"""

    @pytest.mark.asyncio
    async def test_anthropic_hits_v1_messages_exactly_once(self) -> None:
        sink: dict = {}
        provider = LiteLLMProvider(
            provider_type="anthropic", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=anthropic_ok(sink),
        )
        await provider.complete(make_request())

        assert sink["url"] == f"{FAKE_BASE}/v1/messages"
        assert sink["url"].count("/v1") == 1

    @pytest.mark.parametrize(
        "provider_type", ["openai", "openai_compatible", "deepseek"]
    )
    @pytest.mark.asyncio
    async def test_openai_family_hits_chat_completions_exactly_once(
        self, provider_type: str
    ) -> None:
        sink: dict = {}
        provider = LiteLLMProvider(
            provider_type=provider_type, base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=openai_ok(sink),
        )
        await provider.complete(make_request())

        assert sink["url"] == f"{FAKE_BASE}/v1/chat/completions"
        assert sink["url"].count("/v1") == 1
        assert sink["url"].count("/chat/completions") == 1

    @pytest.mark.asyncio
    async def test_deepseek_ignores_litellm_default_domain(self) -> None:
        """deepseek 必须打到用户填的 Base URL，不是 litellm 内置的默认域名。

        litellm 的 deepseek 分支硬编码了一个默认域名。如果我们走它的
        `deepseek/` 前缀，用户填的 Base URL 会被无声替换。
        """
        sink: dict = {}
        provider = LiteLLMProvider(
            provider_type="deepseek", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=openai_ok(sink),
        )
        await provider.complete(make_request())

        assert sink["url"].startswith(FAKE_BASE), (
            f"deepseek 请求打到了 {sink['url']}，不是用户配置的 {FAKE_BASE}"
        )


# ============================================================================
# 二、环境变量隔离（规格最高原则 15、16）
# ============================================================================


#: litellm 会读的环境变量，覆盖本项目支持的四种 provider_type。
#: 用户机器上可能因为别的工具而存在这些变量。
_INTRUDER_ENV = {
    "OPENAI_API_KEY": INTRUDER_KEY,
    "OPENAI_BASE_URL": INTRUDER_BASE,
    "OPENAI_API_BASE": INTRUDER_BASE,
    "ANTHROPIC_API_KEY": INTRUDER_KEY,
    "ANTHROPIC_API_BASE": INTRUDER_BASE,
    "ANTHROPIC_BASE_URL": INTRUDER_BASE,
    "DEEPSEEK_API_KEY": INTRUDER_KEY,
    "DEEPSEEK_API_BASE": INTRUDER_BASE,
    "LITELLM_API_KEY": INTRUDER_KEY,
}


@pytest.fixture
def polluted_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """把所有 litellm 可能读的环境变量都设成入侵值。"""
    for name, value in _INTRUDER_ENV.items():
        monkeypatch.setenv(name, value)


class TestEnvironmentIsolation:
    """用户在 UI 里填的配置**必须**胜过环境变量。

    这组测试比映射测试更重要：映射错了会立刻 404，一眼能看出来；
    环境变量污染是**静默**的 —— 请求成功返回，但用的是另一个 Key
    或另一个站点。用户会以为自己在用配置好的模型，账单和结果都对不上，
    而且没有任何提示。

    规格最高原则 15、16：不允许硬编码 API Key、供应商或具体模型，
    所有模型信息由用户在 UI 填写。环境变量污染等于绕过了这条。
    """

    @pytest.mark.asyncio
    async def test_anthropic_uses_injected_key_not_env(self, polluted_env: None) -> None:
        sink: dict = {}
        provider = LiteLLMProvider(
            provider_type="anthropic", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=anthropic_ok(sink),
        )
        await provider.complete(make_request())

        assert sink["headers"]["x-api-key"] == FAKE_KEY
        assert INTRUDER_KEY not in str(sink["headers"])

    @pytest.mark.asyncio
    async def test_anthropic_uses_injected_base_not_env(self, polluted_env: None) -> None:
        sink: dict = {}
        provider = LiteLLMProvider(
            provider_type="anthropic", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=anthropic_ok(sink),
        )
        await provider.complete(make_request())

        assert sink["url"].startswith(FAKE_BASE)
        assert INTRUDER_BASE not in sink["url"]

    @pytest.mark.parametrize(
        "provider_type", ["openai", "openai_compatible", "deepseek"]
    )
    @pytest.mark.asyncio
    async def test_openai_family_uses_injected_key_not_env(
        self, provider_type: str, polluted_env: None
    ) -> None:
        sink: dict = {}
        provider = LiteLLMProvider(
            provider_type=provider_type, base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=openai_ok(sink),
        )
        await provider.complete(make_request())

        assert sink["headers"]["authorization"] == f"Bearer {FAKE_KEY}"
        assert INTRUDER_KEY not in str(sink["headers"])

    @pytest.mark.parametrize(
        "provider_type", ["openai", "openai_compatible", "deepseek"]
    )
    @pytest.mark.asyncio
    async def test_openai_family_uses_injected_base_not_env(
        self, provider_type: str, polluted_env: None
    ) -> None:
        sink: dict = {}
        provider = LiteLLMProvider(
            provider_type=provider_type, base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=openai_ok(sink),
        )
        await provider.complete(make_request())

        assert sink["url"].startswith(FAKE_BASE), (
            f"请求打到了 {sink['url']}，环境变量 {INTRUDER_BASE} 覆盖了用户配置"
        )
        assert INTRUDER_BASE not in sink["url"]

    @pytest.mark.asyncio
    async def test_env_pollution_does_not_leak_into_error_message(
        self, polluted_env: None
    ) -> None:
        """环境变量里的 Key 不得因为任何路径进入错误文案。"""
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"error": {"message": "bad key"}})

        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert INTRUDER_KEY not in exc.value.message
        assert FAKE_KEY not in exc.value.message


# ============================================================================
# 三、重试不叠加（规格 17.5）
# ============================================================================


class TestNoRetryStacking:
    """litellm 的自带重试必须关掉。

    重试由本项目按规格 17.5 控制。两层重试叠加会让真实调用次数不可预测 ——
    按 token 计费的场景下那是钱的问题：本项目重试 3 次、litellm 每次再重试
    2 次，实际就是 9 次计费调用，而日志里只记 3 次。
    """

    @pytest.mark.asyncio
    async def test_upstream_500_is_requested_exactly_once(self) -> None:
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            return httpx.Response(500, json={"error": {"message": "boom"}})

        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        with pytest.raises(ProviderError):
            await provider.complete(make_request())

        assert len(calls) == 1, (
            f"上游 500 触发了 {len(calls)} 次真实请求，说明 litellm 或 SDK 层"
            "仍在自行重试。重试必须由本项目控制（规格 17.5）。"
        )

    @pytest.mark.asyncio
    async def test_upstream_429_is_requested_exactly_once(self) -> None:
        """429 最容易触发第三方库的自动重试。"""
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            return httpx.Response(429, json={"error": {"message": "slow down"}})

        provider = LiteLLMProvider(
            provider_type="anthropic", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        with pytest.raises(ProviderError):
            await provider.complete(make_request())

        assert len(calls) == 1, f"上游 429 触发了 {len(calls)} 次真实请求"


# ============================================================================
# 四、异常翻译（规格 23.1）
# ============================================================================


#: (状态码, 期望分类)。用真实 HTTP 状态码驱动，覆盖两条协议。
_STATUS_CASES = [
    (400, ProviderErrorType.INVALID_REQUEST),
    (401, ProviderErrorType.AUTH_FAILED),
    (403, ProviderErrorType.AUTH_FAILED),
    (404, ProviderErrorType.NOT_FOUND),
    (422, ProviderErrorType.INVALID_REQUEST),
    (429, ProviderErrorType.RATE_LIMITED),
    (500, ProviderErrorType.UPSTREAM_UNAVAILABLE),
    (502, ProviderErrorType.UPSTREAM_UNAVAILABLE),
    (503, ProviderErrorType.UPSTREAM_UNAVAILABLE),
    (504, ProviderErrorType.UPSTREAM_UNAVAILABLE),
]


class TestErrorMapping:
    """litellm 的异常必须翻译成本项目的分类，且分类要正确。

    ## 为什么不能信 litellm 自己的说法

    实测 litellm 的异常类型与 status_code 都不可靠：

    | 真实情况 | litellm 报的 |
    | --- | --- |
    | anthropic 返回 403 | `APIConnectionError`，status_code=500 |
    | 响应缺字段 / 非 JSON | `APIConnectionError`，status_code=500 |
    | 本机连不上上游 | `InternalServerError`，status_code=500 |
    | openai 响应缺 choices | `InternalServerError`，status_code=500 |

    照它的说法分类，会把鉴权失败、响应格式错误、本地网络故障统统报成
    「上游 5xx」。这与「把 503 报成 network」是同一类误诊，方向相反而已，
    代价一样：用户按错误的方向排查。

    因此 Provider 自己在传输层记录真实状态码（`_RecordingTransport`），
    分类以它为准。这组测试就是钉住这一点。
    """

    @pytest.mark.parametrize(("status", "expected"), _STATUS_CASES)
    @pytest.mark.parametrize("provider_type", ["anthropic", "openai_compatible"])
    @pytest.mark.asyncio
    async def test_status_maps_to_expected_type(
        self, status: int, expected: ProviderErrorType, provider_type: str
    ) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status, json={"error": {"message": "upstream said no"}})

        provider = LiteLLMProvider(
            provider_type=provider_type, base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is expected, (
            f"{provider_type} 收到 HTTP {status}，分类成了 "
            f"{exc.value.error_type.value}，期望 {expected.value}"
        )
        assert exc.value.status_code == status

    @pytest.mark.asyncio
    async def test_swallowed_4xx_is_still_invalid_request_after_crew_string_llm(self) -> None:
        """CrewAI 用字符串 llm 装配过一次后，litellm 会把 openai_compatible
        的 422 吞成「成功但没有 choices」。

        单独跑本文件全绿，全量跑会红——污染源是
        `test_editorial_crew_gets_canon.py` 里 `"stub/not-a-real-model"`。
        这里自己先装配一次，钉住 complete / stream_complete 那道状态码闸，
        不依赖字母序。
        """
        from workflows.crews.editorial_review_crew import (
            EDITORIAL_REVIEW_MEMBERS,
            build_editorial_review_crew,
        )

        build_editorial_review_crew(
            llms={member.agent_id: "stub/not-a-real-model" for member in EDITORIAL_REVIEW_MEMBERS},
            context={"project_id": "p", "context_packet_id": "k"},
        )

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(422, json={"error": {"message": "upstream said no"}})

        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        with pytest.raises(ProviderError) as caught:
            await provider.complete(make_request())

        assert caught.value.error_type is ProviderErrorType.INVALID_REQUEST
        assert caught.value.status_code == 422
        assert "请确认 Base URL" not in (caught.value.message or "")

        collected: list[str] = []
        with pytest.raises(ProviderError) as streamed:
            async for piece in provider.stream_complete(make_request()):
                collected.append(piece)
        assert not collected, collected
        assert streamed.value.error_type is ProviderErrorType.INVALID_REQUEST
        assert streamed.value.status_code == 422
        assert "请确认 Base URL" not in (streamed.value.message or "")

    @pytest.mark.parametrize("status", [500, 502, 503, 504])
    @pytest.mark.parametrize("provider_type", ["anthropic", "openai_compatible"])
    @pytest.mark.asyncio
    async def test_5xx_is_never_network(self, status: int, provider_type: str) -> None:
        """5xx 绝不能归为 NETWORK。

        这是本项目 503 误诊的核心教训：能收到上游的 HTTP 状态码，
        就说明本地网络是通的。把它报成 network 会让用户去查自己的网络。
        """
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status, json={"error": {"message": "boom"}})

        provider = LiteLLMProvider(
            provider_type=provider_type, base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is not ProviderErrorType.NETWORK
        assert "检查本机网络" not in exc.value.message

    @pytest.mark.parametrize("provider_type", ["anthropic", "openai_compatible"])
    @pytest.mark.asyncio
    async def test_local_connect_failure_is_network(self, provider_type: str) -> None:
        """真正的本地网络故障才归 NETWORK。

        与上一条互为对照：litellm 把 ConnectError 包成 InternalServerError
        （status 500），若照它的说法就会报成「上游不可用」，
        让用户去等服务商恢复，而实际是他自己的网络断了。
        """
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        provider = LiteLLMProvider(
            provider_type=provider_type, base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.NETWORK
        assert exc.value.error_type is not ProviderErrorType.UPSTREAM_UNAVAILABLE

    @pytest.mark.parametrize("provider_type", ["anthropic", "openai_compatible"])
    @pytest.mark.asyncio
    async def test_timeout_is_timeout(self, provider_type: str) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out", request=request)

        provider = LiteLLMProvider(
            provider_type=provider_type, base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.TIMEOUT

    @pytest.mark.parametrize("provider_type", ["anthropic", "openai_compatible"])
    @pytest.mark.asyncio
    async def test_2xx_with_unparseable_body_is_invalid_response(
        self, provider_type: str
    ) -> None:
        """收到 200 却解析不了 —— 是响应格式问题，不是网络问题。"""
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html>this is not an api</html>")

        provider = LiteLLMProvider(
            provider_type=provider_type, base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        assert exc.value.error_type is ProviderErrorType.INVALID_RESPONSE
        assert exc.value.error_type is not ProviderErrorType.NETWORK

    @pytest.mark.asyncio
    async def test_no_litellm_exception_leaks_to_caller(self) -> None:
        """litellm 的原始异常类型绝不允许向上传播。

        `agents/` 下 14 个文件只认 `providers.base` 的契约。让第三方异常
        泄漏进去，会让错误处理与重试判定在将来某次 litellm 升级时静默失效。
        """
        import litellm.exceptions as litellm_exc

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, json={"error": {"message": "no channel"}})

        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        raised = exc.value
        assert isinstance(raised, ProviderError)
        # 逐一排除 litellm 的异常基类
        for name in ("APIError", "APIConnectionError", "ServiceUnavailableError"):
            klass = getattr(litellm_exc, name, None)
            if klass is not None:
                assert not isinstance(raised, klass), f"泄漏了 litellm 的 {name}"

    def test_error_detail_redacts_bearer_credentials(self) -> None:
        """上游回显 Authorization 时必须整段脱敏（规格 19.1）。"""
        class _FakeExc(Exception):
            status_code = 400
            message = 'Bad request: {"headers": {"Authorization": "Bearer sk-leaked-value"}}'

        error = map_litellm_error(
            _FakeExc(), request_url=f"{FAKE_BASE}/v1/chat/completions",
            timeout_seconds=30.0, observed_status=400,
        )

        assert "sk-leaked-value" not in error.message
        assert "Bearer" not in error.message
        assert "已脱敏" in error.message

    def test_error_detail_redacts_request_body(self) -> None:
        """上游回显请求正文时必须脱敏 —— 正文含小说内容。"""
        class _FakeExc(Exception):
            status_code = 400
            message = 'Invalid: {"messages": [{"role": "user", "content": "林烬睁开眼"}]}'

        error = map_litellm_error(
            _FakeExc(), request_url=f"{FAKE_BASE}/v1/chat/completions",
            timeout_seconds=30.0, observed_status=400,
        )

        assert "林烬" not in error.message
        assert "已脱敏" in error.message

    @pytest.mark.asyncio
    async def test_upstream_503_no_channel_gives_actionable_chinese_message(self) -> None:
        """本次故障的原始形态。文案必须指向正确的排查方向。"""
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, json={"error": {"message": (
                "No available channel for model under group default (distributor)"
            )}})

        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())

        message = exc.value.message
        assert exc.value.error_type is ProviderErrorType.UPSTREAM_UNAVAILABLE
        assert exc.value.status_code == 503
        # 要说清「请求已到达上游」，否则用户会去查网络
        assert "已到达服务商" in message
        # 要指向 wire ID 这个真正的原因
        assert "模型 ID" in message
        # 不得把用户引向本地网络
        assert "检查本机网络" not in message


# ============================================================================
# 五、离线可用（桌面版必须能离线首启）
# ============================================================================


class TestOfflineCapability:
    """完整生成路径不得触发 tiktoken 的网络下载。

    ## 这条为什么是硬要求

    litellm 的 `default_encoding.py` 在**模块导入期**就
    `tiktoken.get_encoding("cl100k_base")`。tiktoken 会校验缓存文件的
    SHA-256，失配就 `os.remove()` 再联网下载。而 litellm 1.97.0 的
    win_amd64 wheel 把那三个 BPE 文件打成了 CRLF 换行，哈希必然失配。

    后果不是降级而是**崩溃**：离线环境下下载抛 ConnectionError，
    `import litellm` 直接失败，且第一次尝试已经把包内文件删掉了。

    修法是 `scripts/normalize-litellm-tokenizers.py`（LF 归一化后哈希精确
    匹配），并由 `build-sidecar.ps1` 在打包前无条件执行。这组测试守的是
    「修法确实生效」。
    """

    def test_tiktoken_cache_dir_points_into_litellm_package(self) -> None:
        """TIKTOKEN_CACHE_DIR 必须指向 litellm 自带的目录。

        指向别处（或没设）意味着 tiktoken 会去用户临时目录找，找不到就联网。
        """
        import litellm  # noqa: F401  # 触发 default_encoding 的副作用

        cache_dir = os.environ.get("TIKTOKEN_CACHE_DIR")
        assert cache_dir, "TIKTOKEN_CACHE_DIR 未设置，tiktoken 会尝试联网下载"
        assert "litellm" in cache_dir.replace("\\", "/")
        assert os.path.isdir(cache_dir), f"缓存目录不存在：{cache_dir}"

    def test_bundled_bpe_files_match_tiktoken_expected_hashes(self) -> None:
        """三个 BPE 文件的哈希必须等于 tiktoken 硬编码的期望值。

        判据从 tiktoken 源码现读，不抄常量 —— tiktoken 升级换了期望值时
        这条测试会自动跟着变，而不是因为我们抄了一份旧值而失去同步。
        """
        import hashlib
        import re
        from pathlib import Path

        import tiktoken_ext.openai_public as public

        source = Path(public.__file__).read_text(encoding="utf-8")
        cache_dir = Path(os.environ["TIKTOKEN_CACHE_DIR"])

        # tiktoken 的缓存键是编码 URL 的 SHA-1。
        checked = 0
        for name in ("cl100k_base", "o200k_base", "p50k_base"):
            block = re.search(rf"def {name}\(\):(.*?)(?=\ndef |\Z)", source, re.S)
            assert block is not None, f"tiktoken 源码里找不到 {name} 的定义"
            url_match = re.search(r'"(https://[^"]+\.tiktoken)"', block.group(1))
            hash_match = re.search(r'expected_hash="([0-9a-f]{64})"', block.group(1))
            if url_match is None or hash_match is None:
                continue

            cache_key = hashlib.sha1(url_match.group(1).encode()).hexdigest()
            cached = cache_dir / cache_key
            if not cached.is_file():
                continue

            data = cached.read_bytes()
            actual = hashlib.sha256(data).hexdigest()
            assert actual == hash_match.group(1), (
                f"{name} 的缓存文件哈希不匹配 tiktoken 的期望值。\n"
                f"  实际 {actual}\n  期望 {hash_match.group(1)}\n"
                f"  CRLF 计数 {data.count(bytes([13, 10]))}（应为 0）\n"
                "请运行 scripts/normalize-litellm-tokenizers.py。"
                "不修的后果：离线首启时 tiktoken 会删掉这个文件并尝试联网下载，"
                "import litellm 失败。"
            )
            assert data.count(bytes([13, 10])) == 0, f"{name} 仍是 CRLF 换行"
            checked += 1

        assert checked >= 1, (
            "没有校验到任何 BPE 文件。可能是 litellm 换了目录结构，"
            "或文件已被 tiktoken 删除（说明离线保护已失效）。"
        )

    def test_main_sets_local_model_cost_map_before_any_import(self) -> None:
        """`main.py` 必须在任何非 os 导入之前设 LITELLM_LOCAL_MODEL_COST_MAP。

        litellm 在**导入期**会请求 GitHub 上的价格表。它会降级到包内备份，
        但降级发生在**读超时之后** —— 等于给 sidecar 每次启动白加数秒。

        判据是扫 `main.py` 的 AST，而不是读当前进程的环境变量：
        pytest 不导入 `main.py`，读环境变量只会得到 None，
        那样这条测试就变成了永远失败或永远无意义。

        与 `test_architecture_guards.py` 里的遥测守卫同一手法、同一理由：
        设置的**位置**才是要守的东西，晚一步就没用了。
        """
        import ast
        from pathlib import Path

        main_file = Path(__file__).resolve().parent.parent / "main.py"
        tree = ast.parse(main_file.read_text(encoding="utf-8"), filename=str(main_file))

        cost_map_line: int | None = None
        first_non_os_import: int | None = None

        for node in tree.body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = (
                    [a.name for a in node.names]
                    if isinstance(node, ast.Import)
                    else [node.module or ""]
                )
                if names == ["os"]:
                    continue
                if first_non_os_import is None:
                    first_non_os_import = node.lineno

            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if (
                        isinstance(target, ast.Subscript)
                        and isinstance(target.value, ast.Attribute)
                        and target.value.attr == "environ"
                        and isinstance(target.slice, ast.Constant)
                        and target.slice.value == "LITELLM_LOCAL_MODEL_COST_MAP"
                    ):
                        cost_map_line = node.lineno

        assert cost_map_line is not None, (
            "main.py 没有设置 LITELLM_LOCAL_MODEL_COST_MAP。"
            "sidecar 启动时会尝试联网拉取价格表并卡到读超时。"
        )
        assert first_non_os_import is not None
        assert cost_map_line < first_non_os_import, (
            f"LITELLM_LOCAL_MODEL_COST_MAP 在第 {cost_map_line} 行设置，"
            f"但第 {first_non_os_import} 行已经有其他 import。"
            "必须早于所有非 os 的导入，否则 litellm 可能已被传递导入。"
        )

    @pytest.mark.asyncio
    async def test_full_completion_makes_no_request_outside_mock(self) -> None:
        """完整生成路径只发一次请求，且只发到 mock 指向的地址。

        断言方式是「所有出站请求都被 MockTransport 接住」：如果 litellm 或
        tiktoken 绕过我们的 client 自行发请求（例如去下载 BPE 文件），
        那个请求不会经过 MockTransport，计数就对不上。
        """
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            return httpx.Response(200, json={
                "id": "chatcmpl_fake", "object": "chat.completion", "model": FAKE_MODEL,
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": "生成的正文"},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            })

        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        response = await provider.complete(make_request())

        assert response.text == "生成的正文"
        assert len(seen) == 1, f"预期 1 次请求，实际 {len(seen)} 次：{seen}"
        assert all(url.startswith(FAKE_BASE) for url in seen)
        # 绝不能出现 tiktoken 的 BPE 下载地址。
        assert not any("openaipublic" in url for url in seen)


# ============================================================================
# 八、工具调用（对话模式的 Agentic 循环）
# ============================================================================


def openai_tool_call(
    calls: list[dict], *, content: str | None = None, sink: dict | None = None
) -> httpx.MockTransport:
    """返回一个带 tool_calls 的 OpenAI 形状响应。

    默认 `content` 为 None —— 那正是真实上游只发工具调用时的形状，也是
    这组测试要守的那个坑。
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if sink is not None:
            import json as _json

            sink["body"] = _json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={
            "id": "chatcmpl_tools", "object": "chat.completion", "model": FAKE_MODEL,
            "choices": [{
                "index": 0,
                "message": {
                    "role": "assistant", "content": content, "tool_calls": calls,
                },
                "finish_reason": "tool_calls",
            }],
            "usage": {"prompt_tokens": 12, "completion_tokens": 6},
        })

    return httpx.MockTransport(handler)


READ_SETTINGS_TOOL = {
    "type": "function",
    "function": {
        "name": "read_settings",
        "description": "读取本项目已确认的设定条目。",
        "parameters": {
            "type": "object",
            "properties": {"asset_type": {"type": "string"}},
            "required": [],
        },
    },
}


class TestToolCallsAreNotEmptyResponses:
    """只发工具调用、不带正文，是正常的一轮。

    ## 为什么单独一组

    `_parse_response` 原先判 `if not text: raise EMPTY_RESPONSE`。而实测
    Claude 与 GPT 在决定调工具时 `content` 就是 null —— 也就是说工具循环的
    第一轮会被本项目自己的适配器判成「上游返回了空内容」。

    更坏的是那句错误文案指向「内容过滤」与「输出上限设得过小」，两个都不是
    真因：排查会从一开始就走错方向，而真正的原因在本地这一行判断里。
    """

    @pytest.mark.asyncio
    async def test_tool_call_without_content_is_not_empty_response(self) -> None:
        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=openai_tool_call([{
                "id": "call_abc",
                "type": "function",
                "function": {"name": "read_settings", "arguments": '{"asset_type":"character"}'},
            }]),
        )
        response = await provider.complete(make_request(tools=[READ_SETTINGS_TOOL]))

        assert response.wants_tools, "带 tool_calls 的响应必须被识别为「还要调工具」"
        assert len(response.tool_calls) == 1
        call = response.tool_calls[0]
        assert (call.call_id, call.tool_name) == ("call_abc", "read_settings")
        assert call.arguments == '{"asset_type":"character"}'
        # 正文为空串而不是 None：下游多数是字符串拼接。
        assert response.text == ""

    @pytest.mark.asyncio
    async def test_still_raises_when_both_text_and_tools_are_empty(self) -> None:
        """真正的空响应仍然要报错。

        放宽判据不等于取消判据：`content` 与 `tool_calls` 都空时，
        上游确实什么都没给，那时的 EMPTY_RESPONSE 文案是对的。
        """
        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=openai_tool_call([], content=None),
        )
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request(tools=[READ_SETTINGS_TOOL]))
        assert exc.value.error_type is ProviderErrorType.EMPTY_RESPONSE

    @pytest.mark.asyncio
    async def test_content_and_tool_calls_can_coexist(self) -> None:
        """模型可以一边说话一边调工具，两者都要保留。

        丢掉其中任何一个都会造成静默的信息损失：丢正文，用户看不到 AI 的
        说明；丢工具调用，循环直接结束在半途。
        """
        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=openai_tool_call(
                [{
                    "id": "call_1", "type": "function",
                    "function": {"name": "read_settings", "arguments": "{}"},
                }],
                content="我先看一下现有设定。",
            ),
        )
        response = await provider.complete(make_request(tools=[READ_SETTINGS_TOOL]))

        assert response.text == "我先看一下现有设定。"
        assert len(response.tool_calls) == 1

    @pytest.mark.asyncio
    async def test_multiple_tool_calls_keep_their_own_ids(self) -> None:
        """一轮多个调用，call_id 必须各自保留。

        结果回传时靠 call_id 对号。错位不会报错，只会让模型读到属于另一个
        调用的数据，然后照着错的数据往下写。
        """
        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=openai_tool_call([
                {"id": "call_a", "type": "function",
                 "function": {"name": "read_settings", "arguments": '{"asset_type":"character"}'}},
                {"id": "call_b", "type": "function",
                 "function": {"name": "read_settings", "arguments": '{"asset_type":"world_rule"}'}},
            ]),
        )
        response = await provider.complete(make_request(tools=[READ_SETTINGS_TOOL]))

        assert [c.call_id for c in response.tool_calls] == ["call_a", "call_b"]
        assert [c.arguments for c in response.tool_calls] == [
            '{"asset_type":"character"}', '{"asset_type":"world_rule"}',
        ]

    def test_call_missing_id_is_dropped_not_faked(self) -> None:
        """缺 id 的条目丢弃，不补假 id。

        补一个假 call_id 会让结果回传时对不上号，而那种错位是静默的。
        丢弃至少让循环层看到「模型要调工具但一个都没取到」——可诊断。

        ## 为什么直接测 `_tool_calls_from` 而不走 wire

        实测：走 MockTransport 时 **litellm 会给缺 id 的条目补一个 UUID**，
        于是这条防御在那条路上永远到不了 —— 从 wire 测等于在测 litellm 的
        归一化行为，不是本项目的代码。

        这个防御仍然要留：`_tool_calls_from` 也处理 dict 形状的输入
        （不同上游、不同版本下 `function` 可能是 dict），那条路没有 litellm
        的归一化兜底。所以在它自己的层面钉住它自己的契约。
        """
        from types import SimpleNamespace

        from providers.litellm_provider import _tool_calls_from

        message = SimpleNamespace(tool_calls=[
            {"function": {"name": "read_settings", "arguments": "{}"}},
            {"id": "call_ok", "function": {"name": "read_settings", "arguments": "{}"}},
        ])
        calls = _tool_calls_from(message)

        assert [c.call_id for c in calls] == ["call_ok"]

    def test_call_missing_name_is_dropped(self) -> None:
        """缺 name 的条目同样丢弃——没有名字无法分派到任何工具。"""
        from types import SimpleNamespace

        from providers.litellm_provider import _tool_calls_from

        message = SimpleNamespace(tool_calls=[
            {"id": "call_x", "function": {"arguments": "{}"}},
        ])
        assert _tool_calls_from(message) == []

    @pytest.mark.asyncio
    async def test_missing_arguments_becomes_empty_object(self) -> None:
        """缺 arguments 按空对象处理。

        与「丢弃缺 id」不同：无参工具本来就没有参数，上游给 null 或省略都
        见过，而空参数不会造成错位。
        """
        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=openai_tool_call([
                {"id": "call_noargs", "type": "function",
                 "function": {"name": "read_settings"}},
            ]),
        )
        response = await provider.complete(make_request(tools=[READ_SETTINGS_TOOL]))

        assert response.tool_calls[0].arguments == "{}"


class TestToolsReachTheWire:
    """`tools` 必须真的进请求体。

    ## 为什么用捕获请求体来验，而不是断言 kwargs

    `drop_params=True` 会静默丢掉上游不接受的参数。它丢的本该只是采样参数，
    但如果 `tools` 也被丢掉，症状是「模型收不到工具、只能用自然语言描述它想
    干什么」，而调用方仍在等一个 tool_calls —— 表现为 AI 光说不做，且没有
    任何报错。这类失败只有看真实请求体才抓得到。
    """

    @pytest.mark.asyncio
    async def test_tools_appear_in_request_body(self) -> None:
        sink: dict = {}
        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=openai_tool_call([
                {"id": "c1", "type": "function",
                 "function": {"name": "read_settings", "arguments": "{}"}},
            ], sink=sink),
        )
        await provider.complete(make_request(tools=[READ_SETTINGS_TOOL]))

        body = sink["body"]
        assert "tools" in body, (
            "请求体里没有 tools。模型收不到工具就只会用自然语言描述意图，"
            "而调用方在等 tool_calls —— 表现为「AI 光说不做」且无报错。"
        )
        names = [t["function"]["name"] for t in body["tools"]]
        assert names == ["read_settings"]

    @pytest.mark.asyncio
    async def test_no_tools_key_when_none_given(self) -> None:
        """不传工具时请求体里不该出现 tools。

        空 `tools: []` 在部分上游会被当成「有工具但一个都不可用」而报错，
        与「这次调用不用工具」不是一回事。
        """
        sink: dict = {}
        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=openai_ok(),
        )

        def handler(request: httpx.Request) -> httpx.Response:
            import json as _json

            sink["body"] = _json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json={
                "id": "chatcmpl_fake", "object": "chat.completion", "model": FAKE_MODEL,
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": "ok"},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            })

        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        await provider.complete(make_request())

        assert "tools" not in sink["body"]

    @pytest.mark.asyncio
    async def test_tool_choice_is_forwarded_when_given(self) -> None:
        sink: dict = {}
        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=openai_tool_call([
                {"id": "c1", "type": "function",
                 "function": {"name": "read_settings", "arguments": "{}"}},
            ], sink=sink),
        )
        await provider.complete(
            make_request(tools=[READ_SETTINGS_TOOL], tool_choice="required")
        )

        assert sink["body"].get("tool_choice") == "required"

    @pytest.mark.asyncio
    async def test_anthropic_protocol_also_carries_tools(self) -> None:
        """Anthropic 协议下工具同样要到位。

        两条协议的工具格式不同（Anthropic 用 `input_schema`），由 litellm
        翻译。这条钉的是「翻译确实发生了」，而不是我们自己拼的格式。
        """
        sink: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            import json as _json

            sink["body"] = _json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json={
                "id": "msg_tools", "type": "message", "role": "assistant",
                "model": FAKE_MODEL, "stop_reason": "tool_use", "stop_sequence": None,
                "content": [{
                    "type": "tool_use", "id": "toolu_1",
                    "name": "read_settings", "input": {"asset_type": "character"},
                }],
                "usage": {"input_tokens": 3, "output_tokens": 2},
            })

        provider = LiteLLMProvider(
            provider_type="anthropic", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        response = await provider.complete(make_request(tools=[READ_SETTINGS_TOOL]))

        assert "tools" in sink["body"], "Anthropic 请求体里没有 tools"
        assert sink["body"]["tools"][0]["name"] == "read_settings"
        # 回包方向：tool_use 块要能被读成 ToolCall。
        assert response.wants_tools
        assert response.tool_calls[0].tool_name == "read_settings"
