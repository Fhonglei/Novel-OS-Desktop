"""能力槽位四级模型解析测试。

规格依据：第 3.2 节（模型解析优先级与禁止清单）、第 3.4 节（兼容性校验）、
第 18.5 节（未绑定必需槽位时功能置灰）、第 26.1 节（API 清单）、
第 24.3 节验收清单第 12 项（未绑定模型时功能被正确阻断而不是报错崩溃）。

重点验证规格 3.2 的**禁止清单**：
- 不自动使用内置默认模型
- 不静默切换模型
- Agent 找不到模型时不继续运行
"""

from __future__ import annotations

from pathlib import Path

import pytest

from database.connection import Database
from database.model_config_store import ModelConfigStore
from models.resolver import (
    AgentNotRegisteredError,
    ModelBindingBrokenError,
    ModelNotBoundError,
    ModelResolutionError,
    ModelResolver,
)
from schemas.model_config import (
    OPTIONAL_SLOTS,
    REQUIRED_SLOTS,
    CapabilitySlot,
    ProviderType,
    ResolvedBy,
)
from tests.conftest_db import make_job, make_project, make_test_db


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def store(db: Database) -> ModelConfigStore:
    return ModelConfigStore(db)


@pytest.fixture
def resolver(db: Database) -> ModelResolver:
    return ModelResolver(db)


def make_provider(
    store: ModelConfigStore,
    *,
    display_name: str = "测试中转站",
    provider_type: ProviderType = ProviderType.ANTHROPIC,
    base_url: str = "https://provider.example.com",
    api_key_ref: str | None = "ref-fake-0001",
    api_key_last4: str | None = "9876",
):
    """建一个 Provider。

    base_url 用 example.com —— 代码里不出现任何真实供应商域名
    （规格最高原则 15）。
    """
    return store.create_provider(
        display_name=display_name,
        provider_type=provider_type,
        base_url=base_url,
        api_key_ref=api_key_ref,
        api_key_last4=api_key_last4,
    )


def make_model(
    store: ModelConfigStore,
    provider_id: str,
    *,
    model_name: str = "fake-model-for-test",
    context_window: int = 200_000,
    supports_structured: bool = True,
    supports_streaming: bool = True,
    supports_embedding: bool = False,
    embedding_dimensions: int | None = None,
    price_input_per_1m: float | None = None,
    price_output_per_1m: float | None = None,
):
    """建一个模型配置。model_name 是明显的假名。"""
    return store.create_model_config(
        provider_id=provider_id,
        model_name=model_name,
        context_window=context_window,
        supports_structured=supports_structured,
        supports_streaming=supports_streaming,
        supports_embedding=supports_embedding,
        embedding_dimensions=embedding_dimensions,
        price_input_per_1m=price_input_per_1m,
        price_output_per_1m=price_output_per_1m,
    )


@pytest.fixture
def bound_slot(store: ModelConfigStore):
    """把 planning_reasoning 槽位绑好模型，返回 (provider, model)。"""
    provider = make_provider(store)
    model = make_model(store, provider.provider_id)
    store.bind_capability_slot(
        CapabilitySlot.PLANNING_REASONING, model_config_id=model.model_config_id
    )
    return provider, model


# ============================================================================
# 槽位常量
# ============================================================================


class TestSlotConstants:
    def test_nine_slots_total(self) -> None:
        """规格 3.1 定义 9 个能力槽位。"""
        assert len(CapabilitySlot) == 9

    def test_required_and_optional_partition_all_slots(self) -> None:
        """必需与可选必须不重叠、且并集覆盖全部 9 个。"""
        assert REQUIRED_SLOTS & OPTIONAL_SLOTS == frozenset()
        assert REQUIRED_SLOTS | OPTIONAL_SLOTS == frozenset(CapabilitySlot)

    def test_seven_required_slots(self) -> None:
        assert len(REQUIRED_SLOTS) == 7

    def test_optional_slots_are_the_two_degradable_ones(self) -> None:
        """规格 15.2 与 11.2：这两个可留空并降级运行。"""
        assert OPTIONAL_SLOTS == frozenset(
            {CapabilitySlot.AI_STYLE_DETECTION, CapabilitySlot.EMBEDDING}
        )


# ============================================================================
# 三级命中（规格 3.2 第 1 到 3 级）
# ============================================================================


class TestCapabilitySlotLevel:
    """第 3 级：能力槽位绑定。"""

    def test_resolves_via_slot(self, resolver: ModelResolver, bound_slot) -> None:
        _, model = bound_slot
        resolution = resolver.resolve("plot_planner")

        assert resolution.resolved_by is ResolvedBy.CAPABILITY_SLOT
        assert resolution.resolved_model.model_config_id == model.model_config_id
        assert resolution.capability_slot is CapabilitySlot.PLANNING_REASONING

    def test_all_agents_in_slot_share_binding(
        self, resolver: ModelResolver, bound_slot
    ) -> None:
        """同一槽位下的多个 Agent 都解析到同一模型。"""
        _, model = bound_slot
        # 规格 7.1：这几个 Agent 都属于 planning_reasoning。
        for agent_id in ("chief_editor", "outline_director", "plot_planner",
                         "character_keeper", "worldbuilding_keeper"):
            resolution = resolver.resolve(agent_id)
            assert resolution.resolved_model.model_config_id == model.model_config_id

    def test_provider_fields_flattened_into_resolution(
        self, resolver: ModelResolver, bound_slot
    ) -> None:
        """解析结果自带 Provider 信息，调用方不必再查一次库。"""
        provider, _ = bound_slot
        resolved = resolver.resolve("plot_planner").resolved_model

        assert resolved.provider_id == provider.provider_id
        assert resolved.provider_type is ProviderType.ANTHROPIC
        assert resolved.base_url == "https://provider.example.com"
        assert resolved.api_key_ref == "ref-fake-0001"

    def test_resolution_carries_ref_not_plaintext_key(
        self, resolver: ModelResolver, bound_slot
    ) -> None:
        """解析结果只带密钥引用键，绝不带明文 Key（规格 19.1）。"""
        resolved = resolver.resolve("plot_planner").resolved_model
        dumped = resolved.model_dump_json()

        assert "api_key_ref" in dumped
        # ResolvedModel 上不存在任何明文 Key 字段。
        assert not hasattr(resolved, "api_key")
        assert "api_key\"" not in dumped.replace("api_key_ref", "")


class TestAgentBindingLevel:
    """第 2 级：Agent 独立绑定，优先于能力槽位。"""

    def test_agent_binding_wins_over_slot(
        self, resolver: ModelResolver, store: ModelConfigStore, bound_slot
    ) -> None:
        provider, slot_model = bound_slot
        agent_model = make_model(store, provider.provider_id, model_name="fake-agent-level")
        store.bind_agent_model("plot_planner", model_config_id=agent_model.model_config_id)

        resolution = resolver.resolve("plot_planner")
        assert resolution.resolved_by is ResolvedBy.AGENT_BINDING
        assert resolution.resolved_model.model_config_id == agent_model.model_config_id
        assert resolution.resolved_model.model_config_id != slot_model.model_config_id

    def test_agent_binding_does_not_affect_other_agents(
        self, resolver: ModelResolver, store: ModelConfigStore, bound_slot
    ) -> None:
        provider, slot_model = bound_slot
        agent_model = make_model(store, provider.provider_id, model_name="fake-agent-level")
        store.bind_agent_model("plot_planner", model_config_id=agent_model.model_config_id)

        # 同槽位的另一个 Agent 仍走槽位绑定。
        other = resolver.resolve("character_keeper")
        assert other.resolved_by is ResolvedBy.CAPABILITY_SLOT
        assert other.resolved_model.model_config_id == slot_model.model_config_id

    def test_clearing_agent_binding_falls_back_to_slot(
        self, resolver: ModelResolver, store: ModelConfigStore, bound_slot
    ) -> None:
        """清除覆盖后回落到槽位。

        这是**用户显式解绑**，不是静默切换——与
        ModelBindingBrokenError 的场景要区分开。
        """
        provider, slot_model = bound_slot
        agent_model = make_model(store, provider.provider_id, model_name="fake-agent-level")

        store.bind_agent_model("plot_planner", model_config_id=agent_model.model_config_id)
        assert resolver.resolve("plot_planner").resolved_by is ResolvedBy.AGENT_BINDING

        store.bind_agent_model("plot_planner", model_config_id=None)
        resolution = resolver.resolve("plot_planner")
        assert resolution.resolved_by is ResolvedBy.CAPABILITY_SLOT
        assert resolution.resolved_model.model_config_id == slot_model.model_config_id


class TestRunOverrideLevel:
    """第 1 级：本次任务临时指定，优先于一切。"""

    def test_run_override_wins_over_agent_binding(
        self, resolver: ModelResolver, store: ModelConfigStore, db: Database, bound_slot
    ) -> None:
        provider, _ = bound_slot
        agent_model = make_model(store, provider.provider_id, model_name="fake-agent-level")
        run_model = make_model(store, provider.provider_id, model_name="fake-run-level")

        store.bind_agent_model("plot_planner", model_config_id=agent_model.model_config_id)

        project_id = make_project(db)
        job_id, _ = make_job(db, project_id)
        store.set_run_override(
            job_id=job_id, agent_id="plot_planner",
            model_config_id=run_model.model_config_id,
        )

        resolution = resolver.resolve("plot_planner", job_id=job_id)
        assert resolution.resolved_by is ResolvedBy.RUN_OVERRIDE
        assert resolution.resolved_model.model_config_id == run_model.model_config_id

    def test_run_override_ignored_without_job_id(
        self, resolver: ModelResolver, store: ModelConfigStore, db: Database, bound_slot
    ) -> None:
        """不传 job_id 时不查第 1 级。"""
        provider, slot_model = bound_slot
        run_model = make_model(store, provider.provider_id, model_name="fake-run-level")

        project_id = make_project(db)
        job_id, _ = make_job(db, project_id)
        store.set_run_override(
            job_id=job_id, agent_id="plot_planner",
            model_config_id=run_model.model_config_id,
        )

        resolution = resolver.resolve("plot_planner")
        assert resolution.resolved_by is ResolvedBy.CAPABILITY_SLOT
        assert resolution.resolved_model.model_config_id == slot_model.model_config_id

    def test_run_override_scoped_to_its_job(
        self, resolver: ModelResolver, store: ModelConfigStore, db: Database, bound_slot
    ) -> None:
        """任务级覆盖不泄漏到别的任务。"""
        provider, slot_model = bound_slot
        run_model = make_model(store, provider.provider_id, model_name="fake-run-level")

        project_id = make_project(db)
        job_a, _ = make_job(db, project_id)
        job_b, _ = make_job(db, project_id)
        store.set_run_override(
            job_id=job_a, agent_id="plot_planner",
            model_config_id=run_model.model_config_id,
        )

        assert resolver.resolve("plot_planner", job_id=job_a).resolved_model.model_config_id == run_model.model_config_id
        assert resolver.resolve("plot_planner", job_id=job_b).resolved_model.model_config_id == slot_model.model_config_id


# ============================================================================
# 第 4 级：阻断（规格 3.2 禁止清单）
# ============================================================================


class TestFourthLevelBlocks:
    def test_unbound_slot_raises(self, resolver: ModelResolver) -> None:
        """四级全未命中必须抛异常，不返回任何默认模型。"""
        with pytest.raises(ModelNotBoundError) as exc:
            resolver.resolve("plot_planner")

        assert exc.value.capability_slot is CapabilitySlot.PLANNING_REASONING
        assert "planning_reasoning" in exc.value.message
        # 面向用户的错误信息必须是中文，且告诉用户怎么做（规格 23.1）。
        assert "模型设置" in exc.value.message

    def test_unregistered_agent_raises_distinct_error(
        self, resolver: ModelResolver
    ) -> None:
        """未注册的 agent_id 与「未绑定」是不同的问题，用不同异常。"""
        with pytest.raises(AgentNotRegisteredError) as exc:
            resolver.resolve("no_such_agent")

        assert "未在数据库中注册" in exc.value.message
        assert "第 27 章" in exc.value.message

    def test_all_failures_share_base_class(self, resolver: ModelResolver) -> None:
        """API 层捕获基类即可覆盖全部失败形态。"""
        with pytest.raises(ModelResolutionError):
            resolver.resolve("plot_planner")
        with pytest.raises(ModelResolutionError):
            resolver.resolve("no_such_agent")

    def test_resolve_never_returns_on_failure(self, resolver: ModelResolver) -> None:
        """反向断言：解析失败时不返回任何值。

        规格 3.2 禁止「自动使用内置默认模型」。如果哪天有人加了
        fallback，这条会失败。
        """
        result = None
        try:
            result = resolver.resolve("plot_planner")
        except ModelResolutionError:
            pass
        assert result is None

    def test_every_agent_unresolvable_on_fresh_database(
        self, resolver: ModelResolver, db: Database
    ) -> None:
        """空库上 31 个 Agent 全部解析不出模型。

        规格 24.3 第 12 项：未绑定模型时功能被正确阻断而不是报错崩溃。
        这里「阻断」= 抛可捕获的异常。
        """
        agent_ids = [row["agent_id"] for row in db.query_all("SELECT agent_id FROM agents")]
        # 31 = 规格第 27 章的 30 个 + conversation_responder（迁移 019）。
        # 那一个补的是规格 3.1 与第 27 章之间的缺口：`conversation_reasoning`
        # 槽位职责有四项，而名册里绑到它的只有 intent_dispatcher 一个。
        assert len(agent_ids) == 31

        for agent_id in agent_ids:
            with pytest.raises(ModelResolutionError):
                resolver.resolve(agent_id)


# ============================================================================
# 禁止静默切换模型（规格 3.2 禁止清单第 2 条）
# ============================================================================


class TestNoSilentFallback:
    """绑定坏了必须报错，不能偷偷换用下一级的模型。"""

    def test_disabled_agent_binding_raises_not_falls_back(
        self, resolver: ModelResolver, store: ModelConfigStore, bound_slot
    ) -> None:
        provider, slot_model = bound_slot
        agent_model = make_model(store, provider.provider_id, model_name="fake-agent-level")
        store.bind_agent_model("plot_planner", model_config_id=agent_model.model_config_id)

        # 禁用 Agent 级绑定指向的模型
        store.update_model_config(agent_model.model_config_id, enabled=False)

        with pytest.raises(ModelBindingBrokenError) as exc:
            resolver.resolve("plot_planner")

        assert exc.value.resolved_by is ResolvedBy.AGENT_BINDING
        assert exc.value.model_config_id == agent_model.model_config_id
        # 明确告诉用户不会自动回退
        assert "不会自动改用其他模型" in exc.value.message

    def test_disabled_provider_breaks_binding(
        self, resolver: ModelResolver, store: ModelConfigStore, bound_slot
    ) -> None:
        """Provider 被禁用时，其下模型也不可用。"""
        provider, _ = bound_slot
        store.update_provider(provider.provider_id, enabled=False)

        with pytest.raises(ModelBindingBrokenError) as exc:
            resolver.resolve("plot_planner")
        assert exc.value.resolved_by is ResolvedBy.CAPABILITY_SLOT

    def test_disabled_slot_model_raises(
        self, resolver: ModelResolver, store: ModelConfigStore, bound_slot
    ) -> None:
        """槽位级的模型被禁用，也是「绑定坏了」而非「未绑定」。

        对用户的含义不同：前者要查那个模型为什么被禁用，
        后者要去绑一个模型。
        """
        _, model = bound_slot
        store.update_model_config(model.model_config_id, enabled=False)

        with pytest.raises(ModelBindingBrokenError):
            resolver.resolve("plot_planner")

    def test_deleted_model_unbinds_slot_via_foreign_key(
        self, resolver: ModelResolver, store: ModelConfigStore, db: Database, bound_slot
    ) -> None:
        """删除模型配置会让槽位变成未绑定（外键 ON DELETE SET NULL）。

        这与「禁用」不同：删除后槽位真的没绑东西了，
        所以是 ModelNotBoundError 而不是 ModelBindingBrokenError。
        规格 3.2：删模型不能连带删掉槽位定义，应变成未绑定状态。
        """
        _, model = bound_slot
        store.delete_model_config(model.model_config_id)

        assert db.query_scalar(
            "SELECT model_config_id FROM capability_bindings WHERE capability_slot = ?",
            (CapabilitySlot.PLANNING_REASONING.value,),
        ) is None

        with pytest.raises(ModelNotBoundError):
            resolver.resolve("plot_planner")


class TestNoHardcodedDefaults:
    """反向断言：resolver 源码里不存在任何默认模型。"""

    def test_resolver_source_has_no_fallback_model(self) -> None:
        # 用 __file__ 锚定而不是 cwd 相对路径：从仓库根目录跑
        # `pytest backend/tests` 时 cwd 不是 backend\，相对路径会读不到文件。
        # 同仓 tests/test_architecture_guards.py 的 BACKEND_ROOT 是同一写法。
        backend_root = Path(__file__).resolve().parent.parent
        source = (backend_root / "models" / "resolver.py").read_text(encoding="utf-8")
        # 不应出现「默认模型」这类兜底常量名
        for forbidden in ("DEFAULT_MODEL", "FALLBACK_MODEL", "default_model_name"):
            assert forbidden not in source, f"resolver 里不应有 {forbidden}"


# ============================================================================
# 兼容性校验（规格 3.4）
# ============================================================================


class TestCompatibilityWarnings:
    """警告不阻断运行，但必须产出。"""

    def test_structured_output_unsupported_warns(
        self, resolver: ModelResolver, store: ModelConfigStore
    ) -> None:
        provider = make_provider(store)
        model = make_model(store, provider.provider_id, supports_structured=False)
        store.bind_capability_slot(
            CapabilitySlot.PLANNING_REASONING, model_config_id=model.model_config_id
        )

        # plot_planner 的 requires_structured_output=1（003 迁移预置）
        resolution = resolver.resolve("plot_planner")
        kinds = {w.kind for w in resolution.warnings}

        assert "structured_output_unsupported" in kinds
        # 有警告但解析成功——不阻断
        assert resolution.resolved_model.model_config_id == model.model_config_id

    def test_streaming_unsupported_warns(
        self, resolver: ModelResolver, store: ModelConfigStore
    ) -> None:
        provider = make_provider(store)
        model = make_model(store, provider.provider_id, supports_streaming=False)
        store.bind_capability_slot(
            CapabilitySlot.CREATIVE_LONGFORM, model_config_id=model.model_config_id
        )

        # prose_writer 的 requires_streaming=1
        resolution = resolver.resolve("prose_writer")
        warning = next(w for w in resolution.warnings if w.kind == "streaming_unsupported")
        assert "禁用流式显示" in warning.message

    def test_small_context_window_warns(
        self, resolver: ModelResolver, store: ModelConfigStore
    ) -> None:
        provider = make_provider(store)
        model = make_model(store, provider.provider_id, context_window=8_000)
        store.bind_capability_slot(
            CapabilitySlot.PLANNING_REASONING, model_config_id=model.model_config_id
        )

        resolution = resolver.resolve("plot_planner", required_context_tokens=100_000)
        kinds = {w.kind for w in resolution.warnings}
        assert "context_window_small" in kinds

    def test_sufficient_context_window_no_warning(
        self, resolver: ModelResolver, bound_slot
    ) -> None:
        resolution = resolver.resolve("plot_planner", required_context_tokens=1_000)
        kinds = {w.kind for w in resolution.warnings}
        assert "context_window_small" not in kinds

    def test_compatible_model_has_only_provider_warning(
        self, resolver: ModelResolver, bound_slot
    ) -> None:
        """完全兼容的模型只剩 Provider 未测试的警告。

        那条属于 Provider 健康度，不是模型能力问题。
        """
        resolution = resolver.resolve("plot_planner")
        kinds = {w.kind for w in resolution.warnings}
        assert kinds == {"provider_untested"}

    def test_all_warning_messages_are_chinese(
        self, resolver: ModelResolver, store: ModelConfigStore
    ) -> None:
        """规格 23.1：所有面向用户的错误信息必须是中文。"""
        provider = make_provider(store)
        model = make_model(
            store, provider.provider_id,
            supports_structured=False, supports_streaming=False, context_window=4_000,
        )
        store.bind_capability_slot(
            CapabilitySlot.CREATIVE_LONGFORM, model_config_id=model.model_config_id
        )

        resolution = resolver.resolve("prose_writer", required_context_tokens=50_000)
        assert len(resolution.warnings) >= 3

        for warning in resolution.warnings:
            assert any("一" <= ch <= "鿿" for ch in warning.message), (
                f"警告文案缺中文：{warning.message}"
            )


class TestCostLimitWarnings:
    """`agents.max_cost` 的事前提示（规格 3.3）。

    硬闸门在 `BaseAgent`（见 tests/test_agent_cost_limit.py）。这里测的是
    「任务还没启动就能看出要出事」那一层——规格 3.4 要求这类问题在任务开始前提示。
    """

    def _bind_with_cost_limit(
        self,
        db: Database,
        store: ModelConfigStore,
        *,
        max_cost: float,
        price_input_per_1m: float | None,
        price_output_per_1m: float | None,
    ) -> None:
        provider = make_provider(store)
        model = make_model(
            store,
            provider.provider_id,
            price_input_per_1m=price_input_per_1m,
            price_output_per_1m=price_output_per_1m,
        )
        store.bind_capability_slot(
            CapabilitySlot.PLANNING_REASONING, model_config_id=model.model_config_id
        )
        # 直接写 agents.max_cost：这一列没有对外的配置接口（用户在 Agent 配置
        # 界面改），测试要的是解析器读到它以后的行为。
        db.execute(
            "UPDATE agents SET max_cost = ? WHERE agent_id = ?",
            (max_cost, "plot_planner"),
        )

    def test_missing_prices_make_the_limit_unenforceable(
        self, resolver: ModelResolver, db: Database, store: ModelConfigStore
    ) -> None:
        """设了上限但没填单价——必须明说上限不生效。

        不说的话用户以为有防线：`_cost()` 缺单价时一律算 0，闸门永远不触发。
        """
        self._bind_with_cost_limit(
            db, store, max_cost=1.0, price_input_per_1m=None, price_output_per_1m=None
        )
        resolution = resolver.resolve("plot_planner")
        warning = next(
            w for w in resolution.warnings if w.kind == "cost_limit_unenforceable"
        )
        assert "上限不会生效" in warning.message
        assert "补上单价" in warning.message

    def test_input_side_estimate_over_limit_warns(
        self, resolver: ModelResolver, db: Database, store: ModelConfigStore
    ) -> None:
        self._bind_with_cost_limit(
            db, store, max_cost=0.5, price_input_per_1m=10.0, price_output_per_1m=10.0
        )
        # 100k token × 10/1M = 1.0，已经是上限的两倍。
        resolution = resolver.resolve("plot_planner", required_context_tokens=100_000)
        warning = next(
            w for w in resolution.warnings if w.kind == "cost_limit_likely_exceeded"
        )
        assert "还没算输出部分" in warning.message

    def test_affordable_task_gets_no_cost_warning(
        self, resolver: ModelResolver, db: Database, store: ModelConfigStore
    ) -> None:
        self._bind_with_cost_limit(
            db, store, max_cost=100.0, price_input_per_1m=1.0, price_output_per_1m=1.0
        )
        resolution = resolver.resolve("plot_planner", required_context_tokens=100_000)
        kinds = {w.kind for w in resolution.warnings}
        assert "cost_limit_likely_exceeded" not in kinds
        assert "cost_limit_unenforceable" not in kinds

    def test_no_limit_means_no_cost_warnings_at_all(
        self, resolver: ModelResolver, store: ModelConfigStore
    ) -> None:
        """没设上限时连「缺单价」都不提：那时缺单价只影响统计，不影响防线。"""
        provider = make_provider(store)
        model = make_model(store, provider.provider_id)
        store.bind_capability_slot(
            CapabilitySlot.PLANNING_REASONING, model_config_id=model.model_config_id
        )
        resolution = resolver.resolve("plot_planner", required_context_tokens=100_000)
        kinds = {w.kind for w in resolution.warnings}
        assert not any(kind.startswith("cost_limit") for kind in kinds)

    def test_limit_reaches_the_resolution(
        self, resolver: ModelResolver, db: Database, store: ModelConfigStore
    ) -> None:
        """上限要出现在解析结果里，否则 composition root 传不下去。"""
        self._bind_with_cost_limit(
            db, store, max_cost=2.5, price_input_per_1m=1.0, price_output_per_1m=1.0
        )
        assert resolver.resolve("plot_planner").max_cost == pytest.approx(2.5)

    def test_unset_limit_resolves_to_none(
        self, resolver: ModelResolver, bound_slot
    ) -> None:
        assert resolver.resolve("plot_planner").max_cost is None


class TestProviderHealthWarnings:
    """规格 3.4 最后一条：Provider 连接失败必须在任务开始前提示。"""

    def test_untested_provider_warns(self, resolver: ModelResolver, bound_slot) -> None:
        resolution = resolver.resolve("plot_planner")
        warning = next(w for w in resolution.warnings if w.kind == "provider_untested")
        assert "连接测试" in warning.message

    def test_failed_test_warns(
        self, resolver: ModelResolver, store: ModelConfigStore, bound_slot
    ) -> None:
        provider, model = bound_slot
        store.record_test_result(
            provider_id=provider.provider_id,
            model_config_id=model.model_config_id,
            success=False,
            error_type="not_found",
            error_detail="上游返回 404",
            request_url="https://provider.example.com/v1/messages",
        )

        resolution = resolver.resolve("plot_planner")
        warning = next(
            w for w in resolution.warnings if w.kind == "provider_last_test_failed"
        )
        assert "404" in warning.message

    def test_successful_test_clears_warning(
        self, resolver: ModelResolver, store: ModelConfigStore, bound_slot
    ) -> None:
        provider, model = bound_slot
        store.record_test_result(
            provider_id=provider.provider_id,
            model_config_id=model.model_config_id,
            success=True,
            latency_ms=120,
        )

        resolution = resolver.resolve("plot_planner")
        kinds = {w.kind for w in resolution.warnings}
        assert "provider_untested" not in kinds
        assert "provider_last_test_failed" not in kinds


# ============================================================================
# 就绪状态（规格 26.1、18.5）
# ============================================================================


class TestReadinessReport:
    def test_fresh_database_not_ready(self, resolver: ModelResolver) -> None:
        report = resolver.get_readiness()

        assert report.ready is False
        assert len(report.unbound_required_slots) == 7
        assert len(report.unbound_optional_slots) == 2

    def test_blocked_features_are_chinese(self, resolver: ModelResolver) -> None:
        """规格 18.5：UI 用它决定哪些按钮置灰并提示。"""
        report = resolver.get_readiness()

        assert report.blocked_features
        for feature in report.blocked_features:
            assert any("一" <= ch <= "鿿" for ch in feature)

    def test_degraded_features_mention_downgrade(self, resolver: ModelResolver) -> None:
        """规格 15.2：AI 味检测未绑定时降级到规则层，禁止静默跳过。"""
        report = resolver.get_readiness()
        joined = " ".join(report.degraded_features)

        assert "规则层" in joined
        assert "语义检索" in joined

    def test_ready_when_all_required_bound(
        self, resolver: ModelResolver, store: ModelConfigStore
    ) -> None:
        provider = make_provider(store)
        model = make_model(store, provider.provider_id)
        for slot in REQUIRED_SLOTS:
            store.bind_capability_slot(slot, model_config_id=model.model_config_id)

        report = resolver.get_readiness()
        assert report.ready is True
        assert report.unbound_required_slots == []
        # 可选槽位仍未绑，因此仍有降级说明
        assert set(report.unbound_optional_slots) == set(OPTIONAL_SLOTS)
        assert report.degraded_features

    def test_provider_without_key_reported(
        self, resolver: ModelResolver, store: ModelConfigStore
    ) -> None:
        make_provider(store, display_name="没配 Key 的站", api_key_ref=None, api_key_last4=None)

        report = resolver.get_readiness()
        assert any("尚未配置 API Key" in issue for issue in report.provider_issues)

    def test_provider_untested_reported(
        self, resolver: ModelResolver, store: ModelConfigStore
    ) -> None:
        make_provider(store, display_name="没测过的站")

        report = resolver.get_readiness()
        assert any("尚未做过连接测试" in issue for issue in report.provider_issues)

    def test_disabled_provider_not_reported(
        self, resolver: ModelResolver, store: ModelConfigStore
    ) -> None:
        """被禁用的 Provider 不该产生噪音。"""
        provider = make_provider(store, display_name="停用的站", api_key_ref=None)
        store.update_provider(provider.provider_id, enabled=False)

        report = resolver.get_readiness()
        assert not any("停用的站" in issue for issue in report.provider_issues)


# ============================================================================
# list_agent_status（规格 26.1 GET /api/agents）
# ============================================================================


class TestListAgentStatus:
    def test_lists_every_registered_agent(self, resolver: ModelResolver) -> None:
        """接口必须列出注册表里的每一个 Agent，不能漏。

        断言对着**库里的实际行数**，不再写死数字：这个接口的用途是让用户
        看到「哪些没配好」，漏掉的那个恰恰是用户永远不知道要去配的那个。
        写死数字则每次增删 Agent 都要改这里，而改的人未必知道为什么是这个数。
        """
        statuses = resolver.list_agent_status()
        registered = resolver._db.query_scalar("SELECT COUNT(*) FROM agents")
        assert len(statuses) == registered

    def test_unbound_agents_report_error_not_raise(
        self, resolver: ModelResolver
    ) -> None:
        """单个 Agent 未绑定不能让整个接口 500。

        这个接口的用途正是让用户看到「哪些没配好」。
        """
        statuses = resolver.list_agent_status()

        assert all(not s.is_ready for s in statuses)
        assert all(s.error is not None for s in statuses)
        assert all(s.resolution is None for s in statuses)

    def test_bound_agents_report_resolution(
        self, resolver: ModelResolver, bound_slot
    ) -> None:
        statuses = resolver.list_agent_status()
        by_id = {s.agent_id: s for s in statuses}

        planner = by_id["plot_planner"]
        assert planner.is_ready
        assert planner.error is None
        assert planner.resolution is not None
        assert planner.resolution.resolved_by is ResolvedBy.CAPABILITY_SLOT

        # 别的槽位仍未绑
        assert not by_id["prose_writer"].is_ready

    def test_broken_binding_reported_as_error(
        self, resolver: ModelResolver, store: ModelConfigStore, bound_slot
    ) -> None:
        _, model = bound_slot
        store.update_model_config(model.model_config_id, enabled=False)

        statuses = resolver.list_agent_status()
        planner = next(s for s in statuses if s.agent_id == "plot_planner")

        assert not planner.is_ready
        assert planner.error is not None
        assert "绑定已失效" in planner.error

    def test_agent_metadata_matches_seed(self, resolver: ModelResolver) -> None:
        """状态里的 Agent 元数据应与 003 迁移的种子一致。"""
        statuses = resolver.list_agent_status()
        by_id = {s.agent_id: s for s in statuses}

        # prose_writer：流式、非结构化（正文写手直接产出正文）
        assert by_id["prose_writer"].requires_streaming is True
        assert by_id["prose_writer"].requires_structured_output is False
        # 伏笔 Agent 的槽位是 extraction_structured（规格 7.1）
        assert by_id["foreshadow_tracker"].capability_slot is CapabilitySlot.EXTRACTION_STRUCTURED


class TestAssertReadyFor:
    """批量预检：任务开始前就发现问题（规格 3.4、8.1 质量网关）。"""

    def test_passes_when_all_bound(self, resolver: ModelResolver, bound_slot) -> None:
        resolver.assert_ready_for(["plot_planner", "character_keeper"])

    def test_raises_on_first_unbound(self, resolver: ModelResolver, bound_slot) -> None:
        with pytest.raises(ModelNotBoundError):
            resolver.assert_ready_for(["plot_planner", "prose_writer"])

    def test_empty_list_passes(self, resolver: ModelResolver) -> None:
        resolver.assert_ready_for([])
