"""模型的额外请求体参数（迁移 026）：用户填什么，上游就收到什么。

起因是一次真实整章实测：中转站上的模型默认开思考，思考 token 计入 max_tokens，
额度用完时正文为空、`finish_reason=length`。第 8 个 Agent 连续 3 次空内容，整章
在写正文前失败；同一请求加 `{"thinking": {"type": "disabled"}}` 立刻正常。
这类字段因服务商而异，只能由用户填（最高原则 15、16），本项目原样透传。

锁定四件事：
1. 参数真的进了**发出去的请求体**（两条协议都验，只断言 kwargs 不算数）；
2. 本项目自己管理的字段（model、max_tokens、messages…）不许被覆盖；
3. 存储→解析→构造 Provider 全链带着它（漏一环就是静默失效）；
4. 思考吃满额度时，错误文案说出真因，而不是「可能是内容过滤」。
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from database.model_config_store import ModelConfigError, ModelConfigStore
from providers.base import CompletionRequest, ProviderError, ProviderErrorType
from providers.litellm_provider import LiteLLMProvider
from schemas.model_config import (
    ModelConfigCreateRequest,
    ModelConfigUpdateRequest,
    ProviderType,
)
from tests.conftest_db import make_test_db

FAKE_BASE = "https://provider.example.com"
FAKE_KEY = "test-key-not-real-0000"
FAKE_MODEL = "fake-model-for-test"
THINKING_OFF = {"thinking": {"type": "disabled"}}


def _request(**overrides) -> CompletionRequest:
    defaults = dict(
        model_name=FAKE_MODEL,
        system_prompt=None,
        messages=[{"role": "user", "content": "测试输入"}],
        max_output_tokens=64,
    )
    defaults.update(overrides)
    return CompletionRequest(**defaults)


def _openai_transport(sink: dict, message: dict | None = None, finish: str = "stop"):
    def handler(request: httpx.Request) -> httpx.Response:
        sink["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "id": "chatcmpl_fake", "object": "chat.completion", "model": FAKE_MODEL,
            "choices": [{
                "index": 0,
                "message": message or {"role": "assistant", "content": "ok"},
                "finish_reason": finish,
            }],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        })
    return httpx.MockTransport(handler)


def _anthropic_transport(sink: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        sink["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "id": "msg_fake", "type": "message", "role": "assistant",
            "model": FAKE_MODEL, "stop_reason": "end_turn", "stop_sequence": None,
            "content": [{"type": "text", "text": "ok"}],
            "usage": {"input_tokens": 1, "output_tokens": 1},
        })
    return httpx.MockTransport(handler)


class TestReachesTheWire:
    @pytest.mark.asyncio
    async def test_openai_compatible_body_carries_extra_fields(self) -> None:
        sink: dict = {}
        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=_openai_transport(sink), extra_body=THINKING_OFF,
        )
        await provider.complete(_request())
        assert sink["body"]["thinking"] == {"type": "disabled"}
        assert "extra_body" not in sink["body"]
        # 自己管理的字段照旧由配置决定。
        assert sink["body"]["model"] == FAKE_MODEL
        assert sink["body"]["max_tokens"] == 64

    @pytest.mark.asyncio
    async def test_anthropic_body_carries_extra_fields(self) -> None:
        """这一条曾经失败：litellm 的 anthropic 适配器把 `extra_body` 原样当成一个
        叫 `extra_body` 的字段发出去，顶层的 `thinking` 又会被它按参数表吞掉。
        所以合并放在传输层，这里断言的是线上真正收到的请求体。"""
        sink: dict = {}
        provider = LiteLLMProvider(
            provider_type="anthropic", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=_anthropic_transport(sink), extra_body=THINKING_OFF,
        )
        await provider.complete(_request())
        assert sink["body"]["thinking"] == {"type": "disabled"}
        assert "extra_body" not in sink["body"]
        assert sink["body"]["max_tokens"] == 64

    @pytest.mark.asyncio
    async def test_absent_means_body_unchanged(self) -> None:
        sink: dict = {}
        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=_openai_transport(sink),
        )
        await provider.complete(_request())
        assert "thinking" not in sink["body"]

    @pytest.mark.asyncio
    async def test_repeated_calls_do_not_mutate_stored_options(self) -> None:
        """litellm 会就地改传入的 dict；存的那份被改掉，第二次请求就变了形。"""
        sink: dict = {}
        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=_openai_transport(sink), extra_body=THINKING_OFF,
        )
        await provider.complete(_request())
        await provider.complete(_request())
        assert sink["body"]["thinking"] == {"type": "disabled"}
        assert THINKING_OFF == {"thinking": {"type": "disabled"}}


class TestValidation:
    @pytest.mark.parametrize("key", ["model", "max_tokens", "messages", "tools", "response_format", "MODEL"])
    def test_reserved_fields_are_rejected(self, key: str) -> None:
        with pytest.raises(ValueError, match="不能包含"):
            ModelConfigCreateRequest(
                provider_id="p", wire_model_id="m", context_window=1000,
                extra_body={key: "x"},
            )

    def test_must_be_object(self) -> None:
        with pytest.raises(ValueError, match="JSON 对象"):
            ModelConfigUpdateRequest(extra_body=["thinking"])  # type: ignore[arg-type]

    def test_oversized_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="过长"):
            ModelConfigUpdateRequest(extra_body={"note": "字" * 3000})

    def test_empty_object_means_unset(self) -> None:
        assert ModelConfigUpdateRequest(extra_body={}).extra_body is None


class TestStoredAndResolved:
    @pytest.fixture
    def store(self, tmp_path: Path):
        db = make_test_db(tmp_path, "extra_body.db")
        store = ModelConfigStore(db)
        try:
            yield store
        finally:
            db.close()

    def _provider(self, store: ModelConfigStore) -> str:
        return store.create_provider(
            display_name="中转站", provider_type=ProviderType.OPENAI_COMPATIBLE,
            base_url=FAKE_BASE, api_key_ref=None, api_key_last4=None,
        ).provider_id

    def test_roundtrip_create_update_clear(self, store: ModelConfigStore) -> None:
        provider_id = self._provider(store)
        created = store.create_model_config(
            provider_id=provider_id, model_name=FAKE_MODEL, context_window=8000,
            extra_body=THINKING_OFF,
        )
        assert created.extra_body == THINKING_OFF
        resolved = store.load_resolved_model(created.model_config_id)
        assert resolved is not None and resolved.extra_body == THINKING_OFF

        updated, _ = store.update_model_config(
            created.model_config_id, extra_body={"thinking": {"type": "enabled"}}
        )
        assert updated.extra_body == {"thinking": {"type": "enabled"}}

        # 改别的字段不动它。
        updated, _ = store.update_model_config(created.model_config_id, display_name="新名字")
        assert updated.extra_body == {"thinking": {"type": "enabled"}}

        cleared, _ = store.update_model_config(created.model_config_id, extra_body=None)
        assert cleared.extra_body is None
        assert store.load_resolved_model(created.model_config_id).extra_body is None  # type: ignore[union-attr]

    def test_store_rejects_reserved_even_without_api_layer(self, store: ModelConfigStore) -> None:
        provider_id = self._provider(store)
        with pytest.raises(ModelConfigError, match="不能包含"):
            store.create_model_config(
                provider_id=provider_id, model_name=FAKE_MODEL, context_window=8000,
                extra_body={"max_tokens": 1},
            )

    def test_build_provider_carries_it(self, store: ModelConfigStore) -> None:
        """解析结果 → build_provider → 适配器实例，这一环漏了就是静默失效。"""
        from providers.registry import build_provider

        provider_id = self._provider(store)
        created = store.create_model_config(
            provider_id=provider_id, model_name=FAKE_MODEL, context_window=8000,
            extra_body=THINKING_OFF,
        )
        resolved = store.load_resolved_model(created.model_config_id)
        # 回环地址不需要 Key，省掉 SecretStore。
        resolved = resolved.model_copy(update={"base_url": "http://127.0.0.1:9"})  # type: ignore[union-attr]
        provider = build_provider(resolved, secret_store=None)  # type: ignore[arg-type]
        inner = getattr(provider, "_inner", provider)
        assert inner._extra_body == THINKING_OFF


class TestEmptyResponseDiagnosis:
    @pytest.mark.asyncio
    async def test_reasoning_ate_the_budget_says_so(self) -> None:
        sink: dict = {}
        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=_openai_transport(
                sink,
                message={"role": "assistant", "content": "", "reasoning_content": "让我想想……" * 50},
                finish="length",
            ),
        )
        with pytest.raises(ProviderError) as info:
            await provider.complete(_request())
        assert info.value.error_type is ProviderErrorType.EMPTY_RESPONSE
        text = str(info.value)
        assert "思考过程用完了" in text
        assert "额外请求参数" in text
        assert "内容过滤" not in text

    @pytest.mark.asyncio
    async def test_length_without_reasoning_points_at_the_limit(self) -> None:
        sink: dict = {}
        provider = LiteLLMProvider(
            provider_type="openai_compatible", base_url=FAKE_BASE, api_key=FAKE_KEY,
            transport=_openai_transport(
                sink, message={"role": "assistant", "content": ""}, finish="length"
            ),
        )
        with pytest.raises(ProviderError) as info:
            await provider.complete(_request())
        assert "输出上限" in str(info.value)
        assert "思考过程用完了" not in str(info.value)
