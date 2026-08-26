"""模型发现：拉取上游真实可用的 model ID 列表。

规格依据：第 3 章（模型信息由用户配置）、第 23.1 节（错误处理）、
第 24.1 节（测试不依赖真实 Key 与网络）、第 25.1.1 节（Base URL 拼接）。

全部用假 Key + `httpx.MockTransport`，零网络请求。

## 这个能力为什么存在

一次真实故障：用户手输模型 ID，填的是人类可读的显示名，上游返回 503
「找不到该模型的渠道」。请求已到达上游、鉴权通过、路径正确 —— 纯粹是
wire ID 填错了。成熟客户端都不让用户手输 wire ID，而是拉真实列表让他选。

手输通道仍然保留（有些自建站不提供 `/v1/models`），但不再是唯一选择。
所以「拉取失败时必须仍能手输」也是本文件要守的东西。
"""

from __future__ import annotations

import httpx
import pytest

from providers.base import ProviderError, ProviderErrorType
from providers.model_discovery import fetch_model_list

FAKE_BASE = "https://provider.example.com"
FAKE_KEY = "test-key-not-real-0000"


def _transport(status: int, body: object, sink: dict | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if sink is not None:
            sink["url"] = str(request.url)
            sink["method"] = request.method
            sink["headers"] = request.headers
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body)

    return httpx.MockTransport(handler)


def _openai_listing(*ids: str) -> dict:
    return {
        "object": "list",
        "data": [
            {"id": model_id, "object": "model", "owned_by": "test-owner"}
            for model_id in ids
        ],
    }


# ============================================================================
# 成功路径
# ============================================================================


class TestSuccessfulDiscovery:
    @pytest.mark.asyncio
    async def test_parses_openai_style_listing(self) -> None:
        entries, url = await fetch_model_list(
            provider_type="openai_compatible",
            base_url=FAKE_BASE,
            api_key=FAKE_KEY,
            transport=_transport(200, _openai_listing("model-alpha", "model-beta")),
        )

        assert entries == [("model-alpha", "test-owner"), ("model-beta", "test-owner")]
        assert url == f"{FAKE_BASE}/v1/models"

    @pytest.mark.asyncio
    async def test_hits_v1_models_exactly_once(self) -> None:
        """URL 只拼一次 /v1（规格 25.1.1）。"""
        sink: dict = {}
        await fetch_model_list(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=_transport(200, _openai_listing("m"), sink),
        )

        assert sink["url"] == f"{FAKE_BASE}/v1/models"
        assert sink["url"].count("/v1") == 1
        assert sink["method"] == "GET"

    @pytest.mark.asyncio
    async def test_preserves_upstream_order(self) -> None:
        """顺序必须与上游一致。

        UI 按这个顺序展示，用户在其他客户端看到的次序也是它 ——
        重排会让人怀疑拉到的是不是同一份列表。
        """
        ids = ["zeta", "alpha", "middle", "beta"]
        entries, _ = await fetch_model_list(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=_transport(200, _openai_listing(*ids)),
        )

        assert [wire for wire, _ in entries] == ids

    @pytest.mark.asyncio
    async def test_wire_ids_are_not_normalized(self) -> None:
        """wire ID 原样保留，不做大小写转换。

        wire ID 大小写敏感，改一个字符上游就找不到渠道 ——
        那正是本项目踩过的坑的另一种形态。
        """
        odd = "Weird-Model.ID_v2:Beta"
        entries, _ = await fetch_model_list(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=_transport(200, _openai_listing(odd)),
        )

        assert entries[0][0] == odd

    @pytest.mark.asyncio
    async def test_deduplicates_repeated_ids(self) -> None:
        entries, _ = await fetch_model_list(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=_transport(200, _openai_listing("dup", "other", "dup")),
        )

        assert [wire for wire, _ in entries] == ["dup", "other"]

    @pytest.mark.asyncio
    async def test_accepts_bare_array_response(self) -> None:
        """少数站点直接返回数组而不是 {"data": [...]}。"""
        entries, _ = await fetch_model_list(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=_transport(200, [{"id": "m1"}, {"id": "m2"}]),
        )

        assert [wire for wire, _ in entries] == ["m1", "m2"]

    @pytest.mark.asyncio
    async def test_accepts_string_array_response(self) -> None:
        entries, _ = await fetch_model_list(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=_transport(200, ["m1", "m2"]),
        )

        assert [wire for wire, _ in entries] == ["m1", "m2"]

    @pytest.mark.asyncio
    async def test_missing_owned_by_is_tolerated(self) -> None:
        entries, _ = await fetch_model_list(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=_transport(200, {"data": [{"id": "m1"}]}),
        )

        assert entries == [("m1", None)]


# ============================================================================
# 鉴权头按协议区分
# ============================================================================


class TestAuthHeaders:
    @pytest.mark.asyncio
    async def test_openai_family_uses_bearer(self) -> None:
        sink: dict = {}
        await fetch_model_list(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=_transport(200, _openai_listing("m"), sink),
        )

        assert sink["headers"]["authorization"] == f"Bearer {FAKE_KEY}"
        assert "x-api-key" not in sink["headers"]

    @pytest.mark.asyncio
    async def test_anthropic_uses_x_api_key(self) -> None:
        sink: dict = {}
        await fetch_model_list(
            provider_type="anthropic", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=_transport(200, _openai_listing("m"), sink),
        )

        assert sink["headers"]["x-api-key"] == FAKE_KEY
        assert "anthropic-version" in sink["headers"]
        assert "authorization" not in sink["headers"]


# ============================================================================
# 失败路径：每一种都要给出中文原因，且不能变成 500
# ============================================================================


class TestFailureModes:
    """拉取失败必须分类正确、文案中文、且保留手动输入通道的提示。"""

    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            (401, ProviderErrorType.AUTH_FAILED),
            (403, ProviderErrorType.AUTH_FAILED),
            (404, ProviderErrorType.NOT_FOUND),
            (429, ProviderErrorType.RATE_LIMITED),
            (500, ProviderErrorType.UPSTREAM_UNAVAILABLE),
            (502, ProviderErrorType.UPSTREAM_UNAVAILABLE),
            (503, ProviderErrorType.UPSTREAM_UNAVAILABLE),
        ],
    )
    @pytest.mark.asyncio
    async def test_status_classified(
        self, status: int, expected: ProviderErrorType
    ) -> None:
        with pytest.raises(ProviderError) as exc:
            await fetch_model_list(
                provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
                transport=_transport(status, {"error": {"message": "upstream said no"}}),
            )

        assert exc.value.error_type is expected
        assert exc.value.status_code == status
        assert exc.value.request_url == f"{FAKE_BASE}/v1/models"

    @pytest.mark.asyncio
    async def test_5xx_is_not_network(self) -> None:
        """5xx 不能归为本地网络问题 —— 与生成路径同一条教训。"""
        with pytest.raises(ProviderError) as exc:
            await fetch_model_list(
                provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
                transport=_transport(503, {"error": {"message": "unavailable"}}),
            )

        assert exc.value.error_type is not ProviderErrorType.NETWORK

    @pytest.mark.asyncio
    async def test_404_suggests_manual_entry(self) -> None:
        """站点不提供 /v1/models 时，必须告诉用户还能手填。

        否则用户会以为「这个站点没法用」，而实际只是缺一个可选接口。
        """
        with pytest.raises(ProviderError) as exc:
            await fetch_model_list(
                provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
                transport=_transport(404, {"error": {"message": "not found"}}),
            )

        assert "手动填写模型 ID" in exc.value.message
        # 同时要提醒 /v1 重复这个高频误诊来源（规格 25.1.1）。
        assert "/v1" in exc.value.message

    @pytest.mark.asyncio
    async def test_timeout_classified_and_suggests_manual(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out", request=request)

        with pytest.raises(ProviderError) as exc:
            await fetch_model_list(
                provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
                transport=httpx.MockTransport(handler),
            )

        assert exc.value.error_type is ProviderErrorType.TIMEOUT
        assert "手动填写模型 ID" in exc.value.message

    @pytest.mark.asyncio
    async def test_connect_error_is_network(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        with pytest.raises(ProviderError) as exc:
            await fetch_model_list(
                provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
                transport=httpx.MockTransport(handler),
            )

        assert exc.value.error_type is ProviderErrorType.NETWORK

    @pytest.mark.asyncio
    async def test_non_json_body_is_invalid_response(self) -> None:
        """用户把 Base URL 填成了网页地址的典型症状。"""
        with pytest.raises(ProviderError) as exc:
            await fetch_model_list(
                provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
                transport=_transport(200, "<html><body>登录页</body></html>"),
            )

        assert exc.value.error_type is ProviderErrorType.INVALID_RESPONSE
        assert "不是合法 JSON" in exc.value.message
        assert "API 根地址" in exc.value.message

    @pytest.mark.asyncio
    async def test_missing_data_array_is_invalid_response(self) -> None:
        with pytest.raises(ProviderError) as exc:
            await fetch_model_list(
                provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
                transport=_transport(200, {"unexpected": "shape"}),
            )

        assert exc.value.error_type is ProviderErrorType.INVALID_RESPONSE
        assert "手动填写模型 ID" in exc.value.message

    @pytest.mark.asyncio
    async def test_empty_listing_is_empty_response(self) -> None:
        """空列表不是成功。

        返回空列表让 UI 显示「0 个模型可选」而不给原因，用户会卡住。
        明确报出来，并说明可能的原因。
        """
        with pytest.raises(ProviderError) as exc:
            await fetch_model_list(
                provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
                transport=_transport(200, {"data": []}),
            )

        assert exc.value.error_type is ProviderErrorType.EMPTY_RESPONSE
        assert "手动填写模型 ID" in exc.value.message

    @pytest.mark.asyncio
    async def test_all_messages_are_chinese(self) -> None:
        """全部失败文案必须是中文（规格 23.1）。"""
        cases = [
            _transport(401, {"error": {"message": "unauthorized"}}),
            _transport(404, {"error": {"message": "not found"}}),
            _transport(503, {"error": {"message": "unavailable"}}),
            _transport(200, "not json"),
            _transport(200, {"data": []}),
        ]
        for transport in cases:
            with pytest.raises(ProviderError) as exc:
                await fetch_model_list(
                    provider_type="openai_compatible", base_url=FAKE_BASE,
                    api_key=FAKE_KEY, transport=transport,
                )
            assert any("一" <= ch <= "鿿" for ch in exc.value.message), (
                f"错误文案里没有中文：{exc.value.message}"
            )


# ============================================================================
# 凭据不外泄（规格 19.1）
# ============================================================================


class TestNoCredentialLeak:
    @pytest.mark.asyncio
    async def test_key_never_appears_in_error_message(self) -> None:
        for status in (401, 403, 404, 429, 500, 503):
            with pytest.raises(ProviderError) as exc:
                await fetch_model_list(
                    provider_type="openai_compatible", base_url=FAKE_BASE,
                    api_key=FAKE_KEY,
                    transport=_transport(status, {"error": {"message": "denied"}}),
                )
            assert FAKE_KEY not in exc.value.message
            assert FAKE_KEY not in str(exc.value)

    @pytest.mark.asyncio
    async def test_echoed_bearer_credential_is_redacted(self) -> None:
        """上游把 Authorization 回显在错误里时必须整段脱敏。"""
        with pytest.raises(ProviderError) as exc:
            await fetch_model_list(
                provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
                transport=_transport(401, {"error": {"message": (
                    f"invalid header Authorization: Bearer {FAKE_KEY}"
                )}}),
            )

        assert FAKE_KEY not in exc.value.message
        assert "已脱敏" in exc.value.message
