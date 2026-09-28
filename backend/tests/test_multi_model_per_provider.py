"""一个 Key 多模型、wire ID 与显示名分离、迁移 013 的升级路径。

规格依据：第 3 章（模型配置系统）、第 3.2 节（模型解析优先级）、
第 3.5 节（数据表）、第 24.1 节（测试不依赖真实 Key 与网络）。

## 这个文件守什么

本轮重构的三条功能需求，以及一条数据兼容性：

1. 一个 Provider 持有一份凭据，其下可有 N 个模型，各自独立启用/停用
2. 不同 Agent 槽位可绑定同一 Provider 下的**不同**模型
3. `wire_model_id` 与 `display_name` 分离，上游请求只用前者
4. 迁移 013 对既有数据无损，且可重复执行
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from database.connection import Database
from database.migrations.runner import migrate
from database.model_config_store import ModelConfigError, ModelConfigStore
from models.resolver import ModelResolver
from providers.litellm_provider import LiteLLMProvider
from schemas.model_config import CapabilitySlot, DiscoveredFrom, ProviderType

FAKE_BASE = "https://provider.example.com"
FAKE_KEY = "test-key-not-real-0000"


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "multi_model.db")
    migrate(database)
    yield database
    database.close()


@pytest.fixture
def store(db: Database) -> ModelConfigStore:
    return ModelConfigStore(db)


def _provider(store: ModelConfigStore, name: str = "中转站") -> str:
    config = store.create_provider(
        display_name=name,
        provider_type=ProviderType.OPENAI_COMPATIBLE,
        base_url=FAKE_BASE,
        api_key_ref="ref-shared",
        api_key_last4="0000",
    )
    return config.provider_id


def _model(
    store: ModelConfigStore,
    provider_id: str,
    wire: str,
    *,
    display: str | None = None,
    enabled: bool = True,
    discovered_from: DiscoveredFrom = DiscoveredFrom.MANUAL,
) -> str:
    config = store.create_model_config(
        provider_id=provider_id,
        model_name=wire,
        wire_model_id=wire,
        display_name=display,
        discovered_from=discovered_from,
        context_window=200_000,
        supports_structured=True,
        supports_streaming=True,
        enabled=enabled,
    )
    return config.model_config_id


# ============================================================================
# 一、一个 Key 多模型
# ============================================================================


class TestOneKeyManyModels:
    def test_one_provider_holds_many_models(self, store: ModelConfigStore) -> None:
        provider_id = _provider(store)
        for wire in ("model-a", "model-b", "model-c"):
            _model(store, provider_id, wire)

        models = store.list_model_configs(provider_id=provider_id)
        assert len(models) == 3
        # 共用同一份凭据。
        assert {m.provider_id for m in models} == {provider_id}

    def test_models_are_independently_enabled(self, store: ModelConfigStore) -> None:
        """各模型独立启停，互不影响。"""
        provider_id = _provider(store)
        a = _model(store, provider_id, "model-a")
        b = _model(store, provider_id, "model-b")
        c = _model(store, provider_id, "model-c")

        store.update_model_config(b, enabled=False)

        enabled = {m.model_config_id for m in store.list_enabled_model_configs(provider_id)}
        assert enabled == {a, c}
        assert store.get_model_config(b).enabled is False
        # 停用不等于删除。
        assert len(store.list_model_configs(provider_id=provider_id)) == 3

    def test_no_first_enabled_shortcut_in_listing(self, store: ModelConfigStore) -> None:
        """读取入口返回**全部**启用的模型，不是「第一个」。

        原先连接测试端点会「取该 Provider 下第一个启用的模型配置」，
        用户因此不知道测的是哪个 —— 这是 503 误诊链条的一环。
        """
        provider_id = _provider(store)
        wires = [f"model-{i}" for i in range(5)]
        for wire in wires:
            _model(store, provider_id, wire)

        enabled = store.list_enabled_model_configs(provider_id)
        assert [m.wire_model_id for m in enabled] == wires

    def test_deleting_one_model_keeps_others(self, store: ModelConfigStore) -> None:
        provider_id = _provider(store)
        a = _model(store, provider_id, "model-a")
        b = _model(store, provider_id, "model-b")

        store.delete_model_config(a)

        remaining = store.list_model_configs(provider_id=provider_id)
        assert [m.model_config_id for m in remaining] == [b]

    def test_same_wire_id_allowed_across_providers(self, store: ModelConfigStore) -> None:
        """两个 Provider 可以有同名 wire ID —— 唯一约束是 (provider, wire)。

        同一个模型在不同中转站都能用是常态。
        """
        first = _provider(store, "站点甲")
        second = _provider(store, "站点乙")
        _model(store, first, "shared-model")
        _model(store, second, "shared-model")

        assert len(store.list_model_configs()) == 2

    def test_duplicate_wire_id_in_same_provider_rejected(
        self, store: ModelConfigStore
    ) -> None:
        provider_id = _provider(store)
        _model(store, provider_id, "model-a")

        with pytest.raises(ModelConfigError, match="已配置模型"):
            _model(store, provider_id, "model-a")
        models = store.list_model_configs(provider_id=provider_id)
        assert len(models) == 1
        assert models[0].wire_model_id == "model-a"


# ============================================================================
# 二、不同槽位绑同 Provider 的不同模型
# ============================================================================


class TestSlotsBindDifferentModels:
    def test_two_slots_bind_different_models_of_same_provider(
        self, db: Database, store: ModelConfigStore
    ) -> None:
        provider_id = _provider(store)
        cheap = _model(store, provider_id, "model-cheap", display="便宜的")
        strong = _model(store, provider_id, "model-strong", display="强的")

        # 正文生成用强模型，结构化提取用便宜模型 —— 典型的省钱配置。
        store.bind_capability_slot(
            CapabilitySlot.CREATIVE_LONGFORM, model_config_id=strong
        )
        store.bind_capability_slot(
            CapabilitySlot.EXTRACTION_STRUCTURED, model_config_id=cheap
        )

        resolver = ModelResolver(db)
        prose = resolver.resolve("prose_writer")
        extractor = resolver.resolve("memory_extractor")

        assert prose.resolved_model.wire_model_id == "model-strong"
        assert extractor.resolved_model.wire_model_id == "model-cheap"
        # 同一个 Provider、同一份凭据。
        assert prose.resolved_model.provider_id == extractor.resolved_model.provider_id
        assert prose.resolved_model.api_key_ref == extractor.resolved_model.api_key_ref

    def test_agent_override_picks_another_model_of_same_provider(
        self, db: Database, store: ModelConfigStore
    ) -> None:
        """Agent 级覆盖可以在同 Provider 内换模型（规格 3.2 第 2 级）。"""
        provider_id = _provider(store)
        slot_model = _model(store, provider_id, "model-slot")
        agent_model = _model(store, provider_id, "model-agent")

        store.bind_capability_slot(
            CapabilitySlot.PLANNING_REASONING, model_config_id=slot_model
        )
        store.bind_agent_model("plot_planner", model_config_id=agent_model)

        resolver = ModelResolver(db)
        assert resolver.resolve("plot_planner").resolved_model.wire_model_id == "model-agent"
        # 同槽位的其他 Agent 仍走槽位绑定。
        assert resolver.resolve("outline_director").resolved_model.wire_model_id == "model-slot"

    def test_disabling_bound_model_blocks_instead_of_falling_back(
        self, db: Database, store: ModelConfigStore
    ) -> None:
        """绑定的模型被停用时必须阻断，**不能**静默改用同 Provider 的其他模型。

        规格 3.2 禁止静默切换模型：用户会拿到非预期的结果而不知情。
        """
        from models.resolver import ModelBindingBrokenError

        provider_id = _provider(store)
        bound = _model(store, provider_id, "model-bound")
        _model(store, provider_id, "model-other")

        store.bind_capability_slot(
            CapabilitySlot.REVIEW_REASONING, model_config_id=bound
        )
        store.update_model_config(bound, enabled=False)

        with pytest.raises(ModelBindingBrokenError):
            ModelResolver(db).resolve("reviewer_reader")


# ============================================================================
# 三、wire ID 与显示名分离 —— 本轮故障的直接根因
# ============================================================================


class TestWireIdDisplayNameSeparation:
    """上游请求只用 wire_model_id，显示名永不参与请求。

    故障回放：用户在 UI 里把「Claude Opus 5」这样的人类可读显示名填进了
    模型 ID 位置，中转站按字面值找不到渠道，返回 503。根因是数据模型里
    只有一个字段同时承担两种职责，而 UI 让用户手输它。
    """

    def test_display_name_defaults_to_wire_id(self, store: ModelConfigStore) -> None:
        provider_id = _provider(store)
        model_id = _model(store, provider_id, "model-x", display=None)

        model = store.get_model_config(model_id)
        assert model.wire_model_id == "model-x"
        # 没给显示名时不能是 None —— UI 得有东西显示。
        assert model.display_name == "model-x"

    def test_display_name_can_differ_from_wire_id(self, store: ModelConfigStore) -> None:
        provider_id = _provider(store)
        model_id = _model(
            store, provider_id, "vendor-internal-id-abc123", display="我的写作模型"
        )

        model = store.get_model_config(model_id)
        assert model.wire_model_id == "vendor-internal-id-abc123"
        assert model.display_name == "我的写作模型"

    @pytest.mark.asyncio
    async def test_upstream_request_uses_wire_id_never_display_name(
        self, db: Database, store: ModelConfigStore
    ) -> None:
        """**本文件最重要的一条断言。**

        请求体里的 model 字段必须是 wire ID，且显示名不得以任何形式出现在
        请求里。显示名进了请求体就是 503 那次故障的复现。
        """
        provider_id = _provider(store)
        model_id = _model(
            store, provider_id, "vendor-wire-id-xyz", display="人类可读的名字"
        )
        store.bind_capability_slot(
            CapabilitySlot.CREATIVE_LONGFORM, model_config_id=model_id
        )

        resolved = ModelResolver(db).resolve("prose_writer").resolved_model

        sink: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            sink["body"] = request.content.decode("utf-8")
            sink["payload"] = json.loads(sink["body"])
            return httpx.Response(200, json={
                "id": "chatcmpl_fake", "object": "chat.completion",
                "model": "vendor-wire-id-xyz",
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": "正文"},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            })

        from providers.base import CompletionRequest

        provider = LiteLLMProvider(
            provider_type=resolved.provider_type.value,
            base_url=resolved.base_url,
            api_key=FAKE_KEY,
            transport=httpx.MockTransport(handler),
        )
        await provider.complete(CompletionRequest(
            model_name=resolved.wire_model_id,
            system_prompt=None,
            messages=[{"role": "user", "content": "写一段"}],
            max_output_tokens=64,
        ))

        assert sink["payload"]["model"] == "vendor-wire-id-xyz"
        assert "人类可读的名字" not in sink["body"], (
            "显示名出现在了发给上游的请求里。这正是 503「找不到渠道」的成因。"
        )

    def test_model_name_and_wire_id_stay_identical(self, store: ModelConfigStore) -> None:
        """`model_name` 是 `wire_model_id` 的历史副本，两者恒等（跨表）。

        013 把 wire ID 放进了 `model_config_identity` 副表，`model_name` 留在
        `model_configs`。跨表双写更容易漂移，所以要有测试钉住。
        漂移的后果：「发给上游的到底是哪个值」重新变成没有唯一答案的问题。
        """
        provider_id = _provider(store)
        model_id = _model(store, provider_id, "model-original")

        model = store.get_model_config(model_id)
        assert model.model_name == model.wire_model_id

        # 改 wire ID 之后仍然恒等。
        store.update_model_config(model_id, wire_model_id="model-renamed")
        updated = store.get_model_config(model_id)
        assert updated.wire_model_id == "model-renamed"
        assert updated.model_name == "model-renamed"
        assert updated.model_name == updated.wire_model_id

    def test_mismatched_model_name_is_rejected(self, store: ModelConfigStore) -> None:
        """显式给出不同的 model_name 必须报错，不能静默接受。"""
        provider_id = _provider(store)

        from database.model_config_store import ModelConfigError

        with pytest.raises(ModelConfigError) as exc:
            store.create_model_config(
                provider_id=provider_id,
                model_name="displayish-name",
                wire_model_id="actual-wire-id",
                context_window=1000,
            )
        assert "必须与 wire_model_id" in str(exc.value)

    def test_resolved_model_carries_wire_id(
        self, db: Database, store: ModelConfigStore
    ) -> None:
        """解析结果里必须有 wire ID —— Provider 只该读这个字段。"""
        provider_id = _provider(store)
        model_id = _model(store, provider_id, "resolved-wire-id", display="别的名字")
        store.bind_capability_slot(
            CapabilitySlot.CONTINUITY_CHECK, model_config_id=model_id
        )

        resolved = ModelResolver(db).resolve("continuity_checker").resolved_model
        assert resolved.wire_model_id == "resolved-wire-id"
        assert resolved.model_name == "resolved-wire-id"

    def test_discovered_from_is_recorded(self, store: ModelConfigStore) -> None:
        """手填与从列表选取要能区分 —— 手填的更容易出错。"""
        provider_id = _provider(store)
        manual = _model(
            store, provider_id, "manual-model", discovered_from=DiscoveredFrom.MANUAL
        )
        listed = _model(
            store, provider_id, "listed-model",
            discovered_from=DiscoveredFrom.PROVIDER_LISTING,
        )

        assert store.get_model_config(manual).discovered_from is DiscoveredFrom.MANUAL
        assert (
            store.get_model_config(listed).discovered_from
            is DiscoveredFrom.PROVIDER_LISTING
        )


# ============================================================================
# 四、所有读取路径都能拿到 wire_model_id
# ============================================================================


class TestNoQueryMissesWireId:
    """013 之后读模型配置要联副表。任何漏了 JOIN 的查询都会拿到 None。

    这类遗漏不会立刻报错，会在实际调用上游时表现为「模型不存在」——
    正是 013 想根除的故障形态。所以把全部读取入口过一遍。
    """

    def test_every_read_path_returns_wire_id(
        self, db: Database, store: ModelConfigStore
    ) -> None:
        provider_id = _provider(store)
        model_id = _model(store, provider_id, "wire-id-under-test")
        store.bind_capability_slot(
            CapabilitySlot.SETTING_STRUCTURING, model_config_id=model_id
        )

        # 1. 单条读取
        assert store.get_model_config(model_id).wire_model_id == "wire-id-under-test"

        # 2. 全量列表
        assert all(m.wire_model_id for m in store.list_model_configs())

        # 3. 按 Provider 过滤
        assert all(
            m.wire_model_id for m in store.list_model_configs(provider_id=provider_id)
        )

        # 4. 只取启用的
        assert all(m.wire_model_id for m in store.list_enabled_model_configs(provider_id))

        # 5. 解析路径
        resolved = store.load_resolved_model(model_id)
        assert resolved is not None and resolved.wire_model_id == "wire-id-under-test"

        # 6. ModelResolver 的四级解析
        resolution = ModelResolver(db).resolve("setting_structurer")
        assert resolution.resolved_model.wire_model_id == "wire-id-under-test"

        # 7. 已配置 wire ID 集合（模型发现去重用）
        assert store.configured_wire_ids(provider_id) == {"wire-id-under-test"}

        # 8. Agent 状态列表
        statuses = ModelResolver(db).list_agent_status()
        bound = [s for s in statuses if s.resolution is not None]
        assert bound, "没有任何 Agent 解析成功，测试前提不成立"
        assert all(s.resolution.resolved_model.wire_model_id for s in bound)


# ============================================================================
# 五、迁移 013 的升级路径
# ============================================================================


class TestMigration013UpgradePath:
    """013 必须对既有数据无损，且可重复执行。

    构造方式：先迁到 012（013 之前的状态），插入「旧世界」的数据，
    再迁到 013，验证数据完好且 wire ID 已回填。
    """

    @pytest.fixture
    def legacy_db(self, tmp_path: Path) -> Database:
        """停在 012 的数据库，内含旧格式数据。"""
        database = Database(tmp_path / "legacy.db")
        migrate(database, target_version=12)

        # 旧世界：model_configs.model_name 同时承担 wire ID 与展示名，
        # 且 display_name 可能为空。
        with database.transaction():
            database.execute(
                """
                INSERT INTO model_providers
                    (provider_id, display_name, provider_type, base_url,
                     api_key_ref, api_key_last4, enabled, created_at, updated_at)
                VALUES ('p-legacy', '旧中转站', 'openai_compatible',
                        'https://legacy.example.com', 'ref-legacy', '9999', 1,
                        '2026-08-01T00:00:00+00:00', '2026-08-01T00:00:00+00:00')
                """
            )
            for index, (mc_id, name, display) in enumerate([
                ("mc-legacy-1", "legacy-wire-id-1", None),
                ("mc-legacy-2", "legacy-wire-id-2", ""),
                ("mc-legacy-3", "legacy-wire-id-3", "已有显示名"),
            ]):
                database.execute(
                    """
                    INSERT INTO model_configs
                        (model_config_id, provider_id, model_name, display_name,
                         context_window, supports_structured, supports_streaming,
                         supports_embedding, enabled, created_at, updated_at)
                    VALUES (?, 'p-legacy', ?, ?, 128000, 1, 1, 0, 1,
                            '2026-08-01T00:00:00+00:00', '2026-08-01T00:00:00+00:00')
                    """,
                    (mc_id, name, display),
                )
            # 旧世界已有的槽位绑定与 Agent 覆盖，迁移后必须仍然有效。
            database.execute(
                """
                UPDATE capability_bindings
                SET model_config_id = 'mc-legacy-1', updated_at = '2026-08-01T00:00:00+00:00'
                WHERE capability_slot = 'creative_longform'
                """
            )
            database.execute(
                """
                INSERT INTO agent_model_bindings (agent_id, model_config_id, updated_at)
                VALUES ('prose_writer', 'mc-legacy-2', '2026-08-01T00:00:00+00:00')
                """
            )

        yield database
        database.close()

    def test_wire_id_backfilled_from_model_name(self, legacy_db: Database) -> None:
        """既有配置的 wire ID 沿用旧 model_name。

        这是唯一安全的填充策略：我们无法知道用户填的到底是 wire ID 还是
        显示名（那需要联网问上游，迁移里不能做）。沿用旧值保证原本能用的
        继续能用、原本填错的继续报同样的错，不会变出新的失败模式。
        """
        migrate(legacy_db)
        store = ModelConfigStore(legacy_db)

        for mc_id, expected in [
            ("mc-legacy-1", "legacy-wire-id-1"),
            ("mc-legacy-2", "legacy-wire-id-2"),
            ("mc-legacy-3", "legacy-wire-id-3"),
        ]:
            model = store.get_model_config(mc_id)
            assert model is not None, f"{mc_id} 在迁移后消失了"
            assert model.wire_model_id == expected
            assert model.model_name == expected

    def test_blank_display_name_backfilled(self, legacy_db: Database) -> None:
        """空显示名补成 model_name，非空的不动。"""
        migrate(legacy_db)
        store = ModelConfigStore(legacy_db)

        assert store.get_model_config("mc-legacy-1").display_name == "legacy-wire-id-1"
        assert store.get_model_config("mc-legacy-2").display_name == "legacy-wire-id-2"
        # 已有显示名的不得被覆盖。
        assert store.get_model_config("mc-legacy-3").display_name == "已有显示名"

    def test_discovered_from_defaults_to_manual(self, legacy_db: Database) -> None:
        """013 之前的配置都是手填的。"""
        migrate(legacy_db)
        store = ModelConfigStore(legacy_db)

        for mc_id in ("mc-legacy-1", "mc-legacy-2", "mc-legacy-3"):
            assert store.get_model_config(mc_id).discovered_from is DiscoveredFrom.MANUAL

    def test_existing_bindings_survive(self, legacy_db: Database) -> None:
        """既有的槽位绑定与 Agent 覆盖必须仍然有效。

        这是 013 用副表而不用整表重建的直接理由：重建 model_configs 时
        删旧表那一刻，五张表的 ON DELETE CASCADE 会级联清空用户的全部绑定。
        """
        migrate(legacy_db)
        resolver = ModelResolver(legacy_db)

        # Agent 级覆盖（第 2 级）
        assert resolver.resolve("prose_writer").resolved_model.wire_model_id == "legacy-wire-id-2"
        # 能力槽位绑定（第 3 级）
        assert resolver.resolve("style_enforcer").resolved_model.wire_model_id == "legacy-wire-id-1"

    def test_provider_data_untouched(self, legacy_db: Database) -> None:
        """Provider 的凭据引用与 Base URL 不得被改动。"""
        migrate(legacy_db)
        provider = ModelConfigStore(legacy_db).get_provider("p-legacy")

        assert provider is not None
        assert provider.base_url == "https://legacy.example.com"
        assert provider.api_key_ref == "ref-legacy"
        assert provider.api_key_last4 == "9999"
        assert provider.display_name == "旧中转站"

    def test_migration_is_idempotent(self, legacy_db: Database) -> None:
        """重复执行 013 安全 —— runner 在极端情况下会重跑脚本。

        `runner.py` 的注释说明：脚本执行成功但版本记录失败时，下次启动会
        重跑该脚本。所以 013 只用 CREATE TABLE IF NOT EXISTS +
        INSERT OR IGNORE + 条件 UPDATE，不用 ALTER TABLE ADD COLUMN
        （后者重跑会报 duplicate column name）。
        """
        migrate(legacy_db)
        before = {
            m.model_config_id: (m.wire_model_id, m.display_name, m.discovered_from)
            for m in ModelConfigStore(legacy_db).list_model_configs()
        }

        # 手动重跑 013 的脚本本体，模拟「脚本成功但版本记录失败」后的重跑。
        script = (
            Path(__file__).resolve().parent.parent
            / "database" / "migrations" / "013_litellm_model_identity.sql"
        )
        legacy_db.execute_script(script.read_text(encoding="utf-8"))

        after = {
            m.model_config_id: (m.wire_model_id, m.display_name, m.discovered_from)
            for m in ModelConfigStore(legacy_db).list_model_configs()
        }
        assert after == before, "重跑 013 改变了数据"

    def test_manual_wire_id_edit_survives_rerun(self, legacy_db: Database) -> None:
        """用户改过的 wire ID 不得被重跑的回填覆盖。

        回填用 INSERT OR IGNORE：已有身份行的不动。若写成 INSERT OR REPLACE，
        重跑会把用户从模型列表里重新选过的正确 wire ID 覆盖回旧的错误值 ——
        故障会「自己长回来」。
        """
        migrate(legacy_db)
        store = ModelConfigStore(legacy_db)

        # 用户发现填错了，改成从列表里拉到的真实 ID。
        store.update_model_config(
            "mc-legacy-1",
            wire_model_id="corrected-real-wire-id",
            discovered_from=DiscoveredFrom.PROVIDER_LISTING,
        )

        script = (
            Path(__file__).resolve().parent.parent
            / "database" / "migrations" / "013_litellm_model_identity.sql"
        )
        legacy_db.execute_script(script.read_text(encoding="utf-8"))

        model = store.get_model_config("mc-legacy-1")
        assert model.wire_model_id == "corrected-real-wire-id", (
            "重跑迁移把用户修正过的 wire ID 覆盖回了旧值"
        )
        assert model.discovered_from is DiscoveredFrom.PROVIDER_LISTING

    def test_new_tables_exist_after_migration(self, legacy_db: Database) -> None:
        migrate(legacy_db)
        names = {
            row["name"]
            for row in legacy_db.query_all(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert "model_config_identity" in names
        assert "provider_model_listings" in names

    def test_deleting_model_cascades_identity_row(self, legacy_db: Database) -> None:
        """删模型配置时身份行随之删除，不留孤儿。"""
        migrate(legacy_db)
        store = ModelConfigStore(legacy_db)
        store.delete_model_config("mc-legacy-3")

        remaining = legacy_db.query_scalar(
            "SELECT COUNT(*) FROM model_config_identity WHERE model_config_id = ?",
            ("mc-legacy-3",),
        )
        assert remaining == 0


class TestModelListingCache:
    """模型发现缓存是纯派生数据，可整体替换。"""

    def test_replace_is_wholesale_not_incremental(self, store: ModelConfigStore) -> None:
        """整体替换而非增量合并。

        上游下架某个模型时，增量合并会让它永远留在列表里，
        用户选到一个已经不存在的模型 —— 又回到 503 那类故障。
        """
        provider_id = _provider(store)
        store.replace_model_listings(provider_id, [("m1", "owner"), ("m2", "owner")])
        store.replace_model_listings(provider_id, [("m2", "owner"), ("m3", "owner")])

        cached = store.list_model_listings(provider_id)
        assert [row["wire_model_id"] for row in cached] == ["m2", "m3"]

    def test_order_is_preserved(self, store: ModelConfigStore) -> None:
        provider_id = _provider(store)
        wires = ["zeta", "alpha", "middle"]
        store.replace_model_listings(provider_id, [(w, None) for w in wires])

        cached = store.list_model_listings(provider_id)
        assert [row["wire_model_id"] for row in cached] == wires

    def test_configured_wire_ids_marks_existing(self, store: ModelConfigStore) -> None:
        """已建过配置的 wire ID 要能识别出来，供 UI 去重。"""
        provider_id = _provider(store)
        _model(store, provider_id, "already-configured")
        store.replace_model_listings(
            provider_id, [("already-configured", None), ("brand-new", None)]
        )

        assert store.configured_wire_ids(provider_id) == {"already-configured"}

    def test_cache_is_per_provider(self, store: ModelConfigStore) -> None:
        first = _provider(store, "站点甲")
        second = _provider(store, "站点乙")
        store.replace_model_listings(first, [("a", None)])
        store.replace_model_listings(second, [("b", None)])

        assert [r["wire_model_id"] for r in store.list_model_listings(first)] == ["a"]
        assert [r["wire_model_id"] for r in store.list_model_listings(second)] == ["b"]
