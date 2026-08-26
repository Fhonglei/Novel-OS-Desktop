"""Fake Provider 测试。

规格依据：第 24.1 节。Fake Provider 必须能返回可预测内容与结构化 JSON，
并能模拟超时、限流、非法 JSON、空内容。
"""

from __future__ import annotations

import json

import pytest

from providers.base import (
    CompletionRequest,
    ProviderError,
    ProviderErrorType,
    base_url_mode,
    normalize_base_url,
    strip_base_url_marker,
)
from providers.fake import FakeBehavior, FakeProvider, FakeProviderConfig


def make_request(**overrides) -> CompletionRequest:
    defaults = dict(
        model_name="fake-model-a",
        system_prompt="你是测试用的系统提示。",
        messages=[{"role": "user", "content": "测试输入"}],
        max_output_tokens=512,
    )
    defaults.update(overrides)
    return CompletionRequest(**defaults)


class TestPredictableOutput:
    @pytest.mark.asyncio
    async def test_returns_scripted_text(self) -> None:
        provider = FakeProvider(FakeProviderConfig(responses=["固定回复甲"]))
        response = await provider.complete(make_request())
        assert response.text == "固定回复甲"
        assert response.model_name == "fake-model-a"

    @pytest.mark.asyncio
    async def test_returns_structured_json(self) -> None:
        payload = {"chapter_title": "第一章 出宗", "word_count": 3200}
        provider = FakeProvider(FakeProviderConfig(structured_response=payload))
        response = await provider.complete(make_request())
        assert json.loads(response.text) == payload

    @pytest.mark.asyncio
    async def test_queue_advances_then_repeats_last(self) -> None:
        """多条预设按序返回，耗尽后重复最后一条。

        这样测试不必精确匹配调用次数，改流程时不会脆断。
        """
        provider = FakeProvider(FakeProviderConfig(responses=["甲", "乙", "丙"]))
        texts = [(await provider.complete(make_request())).text for _ in range(5)]
        assert texts == ["甲", "乙", "丙", "丙", "丙"]

    @pytest.mark.asyncio
    async def test_records_calls_for_assertion(self) -> None:
        """记录请求，便于断言注入的上下文（例如红线是否真的进了 prompt）。"""
        provider = FakeProvider()
        await provider.complete(make_request(system_prompt="红线：不得暴露真实血脉"))
        assert len(provider.calls) == 1
        assert "红线" in provider.calls[0].system_prompt

    @pytest.mark.asyncio
    async def test_reports_token_usage(self) -> None:
        provider = FakeProvider(
            FakeProviderConfig(input_tokens=1234, output_tokens=567, cached_tokens=89)
        )
        usage = (await provider.complete(make_request())).usage
        assert (usage.input_tokens, usage.output_tokens, usage.cached_tokens) == (1234, 567, 89)


class TestFailureSimulation:
    """规格 24.1 要求的四类失败必须都能模拟。"""

    @pytest.mark.asyncio
    async def test_timeout(self) -> None:
        provider = FakeProvider(FakeProviderConfig(behavior=FakeBehavior.TIMEOUT))
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())
        assert exc.value.error_type is ProviderErrorType.TIMEOUT
        assert "超时" in exc.value.message

    @pytest.mark.asyncio
    async def test_rate_limited(self) -> None:
        provider = FakeProvider(FakeProviderConfig(behavior=FakeBehavior.RATE_LIMITED))
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())
        assert exc.value.error_type is ProviderErrorType.RATE_LIMITED
        assert exc.value.status_code == 429

    @pytest.mark.asyncio
    async def test_invalid_json(self) -> None:
        provider = FakeProvider(FakeProviderConfig(behavior=FakeBehavior.INVALID_JSON))
        response = await provider.complete(make_request())
        with pytest.raises(json.JSONDecodeError):
            json.loads(response.text)

    @pytest.mark.asyncio
    async def test_empty_content(self) -> None:
        provider = FakeProvider(FakeProviderConfig(behavior=FakeBehavior.EMPTY))
        response = await provider.complete(make_request())
        assert response.text == ""

    @pytest.mark.asyncio
    async def test_not_found_includes_request_url(self) -> None:
        """规格 25.1.1 第 5 条：404 的错误提示必须给出实际请求 URL。"""
        provider = FakeProvider(FakeProviderConfig(behavior=FakeBehavior.NOT_FOUND))
        with pytest.raises(ProviderError) as exc:
            await provider.complete(make_request())
        assert exc.value.status_code == 404
        assert exc.value.request_url is not None
        assert exc.value.request_url in str(exc.value)


class TestStreaming:
    @pytest.mark.asyncio
    async def test_stream_reassembles_to_full_text(self) -> None:
        provider = FakeProvider(
            FakeProviderConfig(responses=["流式输出的完整文本内容用于测试"], stream_chunk_size=4)
        )
        chunks = [chunk async for chunk in provider.stream_complete(make_request(stream=True))]
        assert len(chunks) > 1, "应该被切成多块"
        assert "".join(chunks) == "流式输出的完整文本内容用于测试"

    @pytest.mark.asyncio
    async def test_stream_empty_yields_nothing(self) -> None:
        provider = FakeProvider(FakeProviderConfig(behavior=FakeBehavior.EMPTY))
        chunks = [chunk async for chunk in provider.stream_complete(make_request(stream=True))]
        assert chunks == []

    @pytest.mark.asyncio
    async def test_stream_propagates_errors(self) -> None:
        provider = FakeProvider(FakeProviderConfig(behavior=FakeBehavior.TIMEOUT))
        with pytest.raises(ProviderError):
            async for _ in provider.stream_complete(make_request(stream=True)):
                pass


class TestConnectionTest:
    @pytest.mark.asyncio
    async def test_connection_ok(self) -> None:
        result = await FakeProvider().test_connection()
        assert result["ok"] is True
        assert result["models"]

    @pytest.mark.asyncio
    async def test_connection_failure_propagates(self) -> None:
        provider = FakeProvider(FakeProviderConfig(behavior=FakeBehavior.NOT_FOUND))
        with pytest.raises(ProviderError):
            await provider.test_connection()


class TestNormalizeBaseUrl:
    """规格 25.1.1：Base URL 只存协议加主机，不带尾斜杠也不带 /v1。"""

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("https://example.com", "https://example.com"),
            ("https://example.com/", "https://example.com"),
            ("https://example.com/v1", "https://example.com"),
            ("https://example.com/v1/", "https://example.com"),
            ("  https://example.com/v1  ", "https://example.com"),
            ("https://example.com/v1///", "https://example.com"),
            # 子路径中转站：只去尾部的 /v1，不动中间路径。
            ("https://example.com/proxy/v1", "https://example.com/proxy"),
        ],
    )
    def test_normalization(self, raw: str, expected: str) -> None:
        assert normalize_base_url(raw) == expected

    def test_empty_rejected(self) -> None:
        with pytest.raises(ValueError):
            normalize_base_url("   ")

    def test_only_v1_rejected(self) -> None:
        with pytest.raises(ValueError):
            normalize_base_url("/v1")


class TestBaseUrlEscapeHatches:
    """两个逃生口：尾斜杠「别插版本号」、井号「原样使用」。

    ## 为什么需要它们

    默认模式（剥掉 `/v1` 再由适配器补回）对绝大多数中转站是对的，但有两类
    站点会因此永远用不了：API 根不在 `/v1` 下的，以及用户手里就是一个完整
    端点地址的。原先的实现不但没有逃生口，还把井号当非法输入直接拒掉，
    于是这两类站点无解。

    这套后缀约定是这个生态的既成惯例，采用它意味着用户不需要重新学。
    """

    @pytest.mark.parametrize(
        "raw,expected",
        [
            # 尾斜杠 + 非标准路径 → 保留斜杠作为「别插版本号」标记。
            ("https://example.com/api/", "https://example.com/api/"),
            ("https://example.com/api/openai/", "https://example.com/api/openai/"),
            ("  https://example.com/relay/  ", "https://example.com/relay/"),
            # 井号 → 保留井号作为「原样使用」标记，路径一概不剥。
            ("https://example.com/hooks/x#", "https://example.com/hooks/x#"),
            ("https://example.com/v1/chat/completions#",
             "https://example.com/v1/chat/completions#"),
            ("https://example.com/#", "https://example.com#"),
        ],
    )
    def test_markers_preserved(self, raw: str, expected: str) -> None:
        assert normalize_base_url(raw) == expected

    @pytest.mark.parametrize(
        "raw",
        [
            # 标准布局带尾斜杠必须与不带斜杠完全等价，不能被当成逃生口。
            # 误判会让最终 URL 掉成 /chat/completions，上游 404。
            "https://example.com/",
            "https://example.com/v1/",
            "https://example.com/v1///",
        ],
    )
    def test_trailing_slash_on_standard_layout_is_not_a_marker(self, raw: str) -> None:
        assert normalize_base_url(raw) == "https://example.com"
        assert base_url_mode(normalize_base_url(raw)) == "versioned"

    def test_mode_detection(self) -> None:
        assert base_url_mode("https://example.com") == "versioned"
        assert base_url_mode("https://example.com/api/") == "no_version"
        assert base_url_mode("https://example.com/x#") == "exact"

    @pytest.mark.parametrize(
        "stored",
        [
            # 裸主机多打一个斜杠：没有子路径，不构成「API 根在此」的意思。
            "https://example.com/",
            # 标准版本段带斜杠：等价于不带斜杠。
            "https://example.com/v1/",
            "https://example.com/proxy/v1/",
        ],
    )
    def test_trailing_slash_without_subpath_is_not_a_marker(self, stored: str) -> None:
        """回归锁：`base_url_mode()` 与 `normalize_base_url()` 必须同一条规则。

        这两处的判定分叉过一次：`normalize_base_url()` 看「路径是否标准」，
        而 `base_url_mode()` 只看尾斜杠。代价是未经规范化的
        `https://host/` 会被当成「别插版本号」，最终 URL 掉成
        `/chat/completions`，标准中转站 404。
        """
        assert base_url_mode(stored) == "versioned"

    def test_marker_stripping(self) -> None:
        assert strip_base_url_marker("https://example.com/api/") == "https://example.com/api"
        assert strip_base_url_marker("https://example.com/x#") == "https://example.com/x"
        assert strip_base_url_marker("https://example.com") == "https://example.com"

    def test_bare_marker_rejected(self) -> None:
        with pytest.raises(ValueError):
            normalize_base_url("#")

    def test_mid_url_fragment_rejected(self) -> None:
        """井号只能在最末尾。写在中间说明用户误解了它的含义，要明确告知。"""
        with pytest.raises(ValueError) as caught:
            normalize_base_url("https://example.com/v1#section/more")
        assert "只能写在最末尾" in str(caught.value)

    def test_query_string_still_rejected_in_every_mode(self) -> None:
        """查询参数可能夹带凭据，任何模式下都不接受。"""
        for raw in (
            "https://example.com/v1?key=secret",
            "https://example.com/api/?key=secret",
            "https://example.com/x?key=secret#",
        ):
            with pytest.raises(ValueError):
                normalize_base_url(raw)

    def test_endpoint_path_with_trailing_slash_points_to_hash(self) -> None:
        """完整端点 + 尾斜杠：提示用井号，而不是含糊地拒绝。"""
        with pytest.raises(ValueError) as caught:
            normalize_base_url("https://example.com/weird/chat/completions/x/")
        assert "#" in str(caught.value)
