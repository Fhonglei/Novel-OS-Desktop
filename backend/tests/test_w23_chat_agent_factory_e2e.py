"""ChatAgentFactory 端到端集成测试（任务 5，W21 报告第 93 条自陈的缺口）。

真实走通：ModelResolver 四级解析 → SecretStore 解密 → build_provider
→ Provider Adapter → Agent.run → AgentRunAuditStore.record → agent_runs 表。

网络层用 httpx.MockTransport 拦截，SecretStore 用 tmp_path 下的临时目录，
不使用真实 API Key、不发起真实网络请求。
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from database.connection import Database
from database.model_config_store import ModelConfigStore
from providers import registry as provider_registry
from schemas.model_config import CapabilitySlot, ProviderType
from services.chat_agent_factory import ChatAgentFactory
from services.secret_store import SecretStore
from tests.conftest_db import make_test_db

FAKE_BASE = "https://provider.example.com"
FAKE_MODEL = "fake-intent-model-e2e"
FAKE_API_KEY = "test-key-not-real-e2e-0001"


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def secret_store(tmp_path: Path) -> SecretStore:
    """真实 SecretStore，落在 tmp_path 下——不是 %APPDATA%，也不是运行库。"""
    secrets_dir = tmp_path / "secrets"
    return SecretStore(secrets_dir)


def intent_transport() -> httpx.MockTransport:
    """返回结构化 JSON，满足 IntentResult 的 Schema。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": FAKE_MODEL,
                "id": "msg_fake_for_test",
                "type": "message",
                "role": "assistant",
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "content": [
                    {
                        "type": "text",
                        "text": (
                            '{"intent": "casual_chat", '
                            '"confidence": 0.92, '
                            '"clarifying_question": null, '
                            '"reasoning": "用户在闲聊"}'
                        ),
                    }
                ],
                "usage": {
                    "input_tokens": 187,
                    "output_tokens": 43,
                    "cache_read_input_tokens": 12,
                },
            },
        )

    return httpx.MockTransport(handler)


@pytest.fixture
def wired_resolution(db: Database, secret_store: SecretStore):
    """走真实四级解析的完整接线：Provider → 模型配置 → 能力槽位绑定 → Key。

    这是本测试的核心：不 mock ModelResolver、不 mock build_provider，
    只在最外层的网络传输上用 MockTransport。
    """
    store = ModelConfigStore(db)

    stored_key = secret_store.store_key(FAKE_API_KEY)

    provider = store.create_provider(
        display_name="端到端测试中转站",
        provider_type=ProviderType.ANTHROPIC,
        base_url=FAKE_BASE,
        api_key_ref=stored_key.api_key_ref,
        api_key_last4=stored_key.api_key_last4,
    )
    model = store.create_model_config(
        provider_id=provider.provider_id,
        model_name=FAKE_MODEL,
        context_window=100_000,
        supports_structured=True,
        supports_streaming=False,
        supports_embedding=False,
        embedding_dimensions=None,
    )
    store.bind_capability_slot(
        CapabilitySlot.CONVERSATION_REASONING, model_config_id=model.model_config_id
    )
    return provider, model


class TestChatAgentFactoryEndToEnd:
    """核心场景：run_intent 真实走通四级解析 + 解密 + Provider 调用 + 审计。"""

    def test_run_intent_produces_real_audit_row(
        self, db: Database, secret_store: SecretStore, wired_resolution, monkeypatch
    ):
        """全链路：不 mock resolver / secret_store / build_provider，
        只在 httpx 传输层拦截。断言 agent_runs 的字段是真实值，不是占位。
        """
        provider, model = wired_resolution

        # 唯一的测试注入点：把 build_provider 的 transport 参数钉死为
        # MockTransport。生产路径的 transport=None，走真实 httpx.AsyncClient。
        original_build_provider = provider_registry.build_provider

        def patched_build_provider(resolved, secrets, **kwargs):
            kwargs["transport"] = intent_transport()
            return original_build_provider(resolved, secrets, **kwargs)

        monkeypatch.setattr(
            "services.chat_agent_factory.build_provider", patched_build_provider
        )

        factory = ChatAgentFactory(db, secret_store)
        envelope = factory.run_intent(
            user_message="继续写下一段",
            recent_turns="",
            context_packet="",
            job_id=None,
            node_name="intent_dispatch_test",
        )

        assert envelope.status.value == "ok"
        assert envelope.output is not None
        assert envelope.output.intent == "casual_chat"

        rows = db.query_all("SELECT * FROM agent_runs")
        assert len(rows) == 1
        row = rows[0]

        # provider 列不能是 "fake"——必须是真实 Provider 类型名。
        assert row["provider"] == "anthropic"
        assert row["provider"] != "fake"

        # model_name 来自解析结果，不是硬编码。
        assert row["model_name"] == FAKE_MODEL

        # model_config_id 必须是真实生成的 ID，不是零值/占位。
        assert row["model_config_id"] == model.model_config_id
        assert row["model_config_id"] not in (None, "", "0")

        # token 用量必须是 Provider 返回的真实值，不是零值占位。
        # 187 + 12（cache_read_input_tokens）= 199。
        #
        # Anthropic 的 input_tokens 不含缓存命中部分，OpenAI 的 prompt_tokens
        # 含，LiteLLM 统一到 OpenAI 语义。原先的手写适配器直接读 Anthropic
        # 原始字段，少算了缓存那 12 个输入 token —— 写进 agent_runs 的成本
        # 会偏低（规格 3.6）。这里断言新的、更准确的数字。
        assert row["input_tokens"] == 199
        assert row["output_tokens"] == 43
        assert row["cached_tokens"] == 12
        assert row["input_tokens"] != 0
        assert row["output_tokens"] != 0

        # capability_slot 与 agent_id 也应该是真实值。
        assert row["capability_slot"] == "conversation_reasoning"
        assert row["agent_id"] == "intent_dispatcher"

        # input_packet_hash 应该被计算出来（不是 None）。
        assert row["input_packet_hash"] is not None

    def test_secret_store_actually_decrypts_the_key(
        self, db: Database, secret_store: SecretStore, wired_resolution, monkeypatch
    ):
        """确认走的是真实解密路径：篡改密文后，构造 Provider 应该失败。"""
        from services.secret_store import SecretStoreError

        provider, model = wired_resolution

        # 直接损坏密文文件，验证 SecretStore.load_key 是真的在解密
        # 而不是被绕过。
        secret_files = list(secret_store.directory.glob("*"))
        assert len(secret_files) == 1
        secret_files[0].write_bytes(b"corrupted-not-valid-dpapi-blob")

        factory = ChatAgentFactory(db, secret_store)

        with pytest.raises(SecretStoreError):
            factory.run_intent(
                user_message="测试",
                recent_turns="",
                context_packet="",
                job_id=None,
                node_name="intent_dispatch_test",
            )

    def test_model_resolver_four_level_priority_is_actually_used(
        self, db: Database, secret_store: SecretStore
    ):
        """验证走的是四级解析里的能力槽位那一级，不是硬编码某个模型。"""
        from models.resolver import ModelResolver
        from schemas.model_config import ResolvedBy

        store = ModelConfigStore(db)
        stored_key = secret_store.store_key(FAKE_API_KEY)
        provider = store.create_provider(
            display_name="测试",
            provider_type=ProviderType.ANTHROPIC,
            base_url=FAKE_BASE,
            api_key_ref=stored_key.api_key_ref,
            api_key_last4=stored_key.api_key_last4,
        )
        model = store.create_model_config(
            provider_id=provider.provider_id,
            model_name=FAKE_MODEL,
            context_window=100_000,
        )
        store.bind_capability_slot(
            CapabilitySlot.CONVERSATION_REASONING,
            model_config_id=model.model_config_id,
        )

        resolver = ModelResolver(db)
        resolution = resolver.resolve("intent_dispatcher")

        assert resolution.resolved_by == ResolvedBy.CAPABILITY_SLOT
        assert resolution.resolved_model.model_config_id == model.model_config_id

    def test_without_binding_factory_raises_chinese_error_not_fallback(
        self, db: Database, secret_store: SecretStore
    ):
        """未绑定时必须报错，不得回落到任何默认/fake 模型（规格 16）。"""
        from models.resolver import ModelNotBoundError

        factory = ChatAgentFactory(db, secret_store)

        with pytest.raises(ModelNotBoundError):
            factory.run_intent(
                user_message="测试",
                recent_turns="",
                context_packet="",
                job_id=None,
                node_name="intent_dispatch_test",
            )

        # 未绑定时不应产生任何 agent_runs 记录
        rows = db.query_all("SELECT * FROM agent_runs")
        assert len(rows) == 0


class TestChatAgentFactorySettingStructurer:
    """第二条路径：run_structurer 同样走真实四级解析（覆盖两个方法而非一个）。"""

    def test_run_structurer_produces_real_audit_row(
        self, db: Database, secret_store: SecretStore, monkeypatch
    ):
        store = ModelConfigStore(db)
        stored_key = secret_store.store_key(FAKE_API_KEY)
        provider = store.create_provider(
            display_name="设定整理测试",
            provider_type=ProviderType.ANTHROPIC,
            base_url=FAKE_BASE,
            api_key_ref=stored_key.api_key_ref,
            api_key_last4=stored_key.api_key_last4,
        )
        model = store.create_model_config(
            provider_id=provider.provider_id,
            model_name=FAKE_MODEL,
            context_window=100_000,
        )
        store.bind_capability_slot(
            CapabilitySlot.SETTING_STRUCTURING, model_config_id=model.model_config_id
        )

        def structurer_transport() -> httpx.MockTransport:
            def handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(
                    200,
                    json={
                        "model": FAKE_MODEL,
                "id": "msg_fake_for_test",
                "type": "message",
                "role": "assistant",
                "stop_reason": "end_turn",
                "stop_sequence": None,
                        "content": [
                            {
                                "type": "text",
                                "text": (
                                    '{"source_text": "设定：主角叫小明", '
                                    '"items": [{"asset_type": "character", "name": "小明", '
                                    '"payload": {"role": "主角"}, "target_status": "candidate"}], '
                                    '"open_questions": []}'
                                ),
                            }
                        ],
                        "usage": {"input_tokens": 55, "output_tokens": 21},
                    },
                )

            return httpx.MockTransport(handler)

        original_build_provider = provider_registry.build_provider

        def patched_build_provider(resolved, secrets, **kwargs):
            kwargs["transport"] = structurer_transport()
            return original_build_provider(resolved, secrets, **kwargs)

        monkeypatch.setattr(
            "services.chat_agent_factory.build_provider", patched_build_provider
        )

        factory = ChatAgentFactory(db, secret_store)
        envelope = factory.run_structurer(
            source_text="设定：主角叫小明",
            job_id=None,
            node_name="structurer_test",
        )

        assert envelope.status.value == "ok"

        rows = db.query_all(
            "SELECT * FROM agent_runs WHERE agent_id = 'setting_structurer'"
        )
        assert len(rows) == 1
        assert rows[0]["provider"] == "anthropic"
        assert rows[0]["input_tokens"] == 55
        assert rows[0]["output_tokens"] == 21
