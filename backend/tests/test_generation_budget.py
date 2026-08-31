"""生成路径的上下文预算解析（规格 11.4）。

## 这组测试守的是什么

改动前，`ContextBuilderAdapter` 调 `ContextBuilder.build(chapter_id, job_id)`
不传任何 Agent 标识，于是 `resolve_budget` 走到「agent_id 为 None」那一支，
无条件返回 `FALLBACK_BUDGET_TOKENS`（8000）。后果是整条生成路径永远拿 8000
token 的预算，与用户给槽位绑了什么模型完全无关——上一轮把规格 11.2 第 9 类
拆成三层之后，实测第 1 到 24 章仍然进不了上下文，因为预算不够。

改动后按**共用这份 packet 的全部 Agent 里最紧的那个槽位**取预算。
为什么是「最紧」而不是「正文写手」，见 `resolve_budget_for_consumers` 的文档：
同一份 `packet.render()` 文本会喂给横跨 5 个槽位的 13 个 Agent，
按大窗口槽位裁剪会让小窗口的那个节点在生成中途被上游拒绝。

## 为什么测试要走 adapter 而不是直接调 ContextBuilder

直接调 `ContextBuilder.build(budget_agent_ids=[...])` 只能证明
「传了参数就会生效」，证明不了「生产装配真的传了」。缺陷本身就出在装配处
少传一个参数，所以断言必须从 `ContextBuilderAdapter` 或工作流节点入手。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from database.connection import Database
from database.model_config_store import ModelConfigStore
from database.state_manager import StateManager
from schemas.context import (
    FALLBACK_BUDGET_TOKENS,
    MODEL_WINDOW_RESERVE_RATIO,
    BudgetSource,
    ContextSourceType,
)
from schemas.model_config import CapabilitySlot, ProviderType
from services.chapter_operations_service import REQUIRED_GENERATION_AGENT_IDS
from services.context_builder import (
    ContextBuilder,
    UntrimmableBudgetError,
)
from workflows.adapters import ContextBuilderAdapter
from workflows.ports import ContextBuilderPort
from tests.conftest_db import (
    make_asset,
    make_chapter,
    make_job,
    make_project,
    make_test_db,
    make_volume,
)

#: 卷号 → (首章, 末章)。3 卷 30 章，与 conftest_novel30 的分卷一致。
VOLUME_LAYOUT: tuple[tuple[int, int, int], ...] = ((1, 1, 10), (2, 11, 20), (3, 21, 30))

TARGET_CHAPTER = 30

#: 假模型的上下文窗口。真实规模的长文模型量级，但模型名是明显的假名。
FAKE_WINDOW = 200_000

#: 按窗口推算的预期预算：预留 40% 给输出与 prompt 骨架。
EXPECTED_FROM_WINDOW = int(FAKE_WINDOW * (1 - MODEL_WINDOW_RESERVE_RATIO))

def bind_all_slots(
    db: Database,
    *,
    window: int = FAKE_WINDOW,
    overrides: dict[CapabilitySlot, int] | None = None,
) -> None:
    """给九个槽位各绑一个假模型。

    **不出现任何明文 Key**：`create_provider` 只收 `api_key_ref`
    （规格 19.1：明文 Key 绝不进入任何 Pydantic 模型）。
    base_url 用 example.com、模型名用明显假名——代码里不出现真实供应商信息
    （规格最高原则 15）。
    """
    store = ModelConfigStore(db)
    provider = store.create_provider(
        display_name="测试中转站",
        provider_type=ProviderType.OPENAI_COMPATIBLE,
        base_url="https://provider.example.com",
        api_key_ref="ref-fake-0001",
        api_key_last4="9876",
    )
    for slot in CapabilitySlot:
        model = store.create_model_config(
            provider_id=provider.provider_id,
            model_name=f"fake-model-{slot.value}",
            context_window=(overrides or {}).get(slot, window),
            supports_structured=True,
            supports_streaming=True,
            supports_embedding=(slot is CapabilitySlot.EMBEDDING),
            embedding_dimensions=1536 if slot is CapabilitySlot.EMBEDDING else None,
        )
        store.bind_capability_slot(slot=slot, model_config_id=model.model_config_id)


def _prose(number: int) -> str:
    """确定性正文，规模接近真实一章（约 3000 字）。"""
    return f"第 {number} 章。" + "他把手按在门环上，铜面冰冷，风里有铁锈的味道。" * 130


def _summary(number: int) -> str:
    """确定性摘要，长度贴近 postcommit 的 500 字确定性截断上限。"""
    return (f"第 {number} 章摘要：" + "主角在此章推进了一件关键的事并付出了代价。" * 22)[:500]


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def novel(db: Database) -> dict:
    """3 卷 30 章：1-29 章已提交并写好摘要，第 30 章待生成。

    摘要经 `StateManager.save_chapter_summary` 写入，与 postcommit 的生产路径
    一致（卷摘要由它一并刷新）。
    """
    project_id = make_project(db, title="预算解析测试")
    state = StateManager(db)
    chapters: dict[int, str] = {}

    for volume_number, first, last in VOLUME_LAYOUT:
        volume_id = make_volume(
            db, project_id, number=volume_number, title=f"第{volume_number}卷"
        )
        for number in range(first, last + 1):
            is_target = number == TARGET_CHAPTER
            chapters[number] = make_chapter(
                db, project_id, volume_id,
                number=number,
                content="" if is_target else _prose(number),
                status="planned" if is_target else "committed",
            )

    # 卷摘要直接调生产那支拼接函数，不在测试里手抄——手抄的那份会在生产改了
    # 之后留在旧行为上，于是 fixture 造的上下文和真实运行时的不是一回事。
    from services.postcommit_service import PostcommitService

    for _volume_number, first, last in VOLUME_LAYOUT:
        labelled: list[tuple[int, str]] = []
        for number in range(first, last + 1):
            if number == TARGET_CHAPTER:
                continue
            labelled.append((number, _summary(number)))
            state.save_chapter_summary(
                chapters[number],
                _summary(number),
                volume_summary=PostcommitService._compose_volume_summary(labelled),
            )

    # 红线与章节目标：不可裁剪项，UntrimmableBudgetError 的断言锚点。
    make_asset(
        db, project_id,
        asset_type="redline", name="血脉不得提前暴露",
        payload={"statement": "不得在第 50 章前说出主角真实血脉。", "scope": "global"},
        status="canon",
    )
    db.execute(
        "UPDATE chapters SET chapter_goal = ? WHERE chapter_id = ?",
        ("第 30 章要让主角抵达归墟门前。", chapters[TARGET_CHAPTER]),
    )

    job_id, _ = make_job(db, project_id, chapter_id=chapters[TARGET_CHAPTER])
    return {"project_id": project_id, "chapters": chapters, "job_id": job_id}


@pytest.fixture
def builder(db: Database) -> ContextBuilder:
    return ContextBuilder(db)


@pytest.fixture
def adapter(builder: ContextBuilder) -> ContextBuilderAdapter:
    """按生产装配的形态构造 adapter（见 main.py 的 WorkflowDependencies）。"""
    return ContextBuilderAdapter(
        builder, budget_agent_ids=REQUIRED_GENERATION_AGENT_IDS
    )


def build_via_adapter(adapter: ContextBuilderAdapter, novel: dict) -> dict:
    return adapter.build(
        project_id=novel["project_id"],
        chapter_id=novel["chapters"][TARGET_CHAPTER],
        job_id=novel["job_id"],
    )


class TestGenerationPathResolvesRealBudget:
    """生成路径必须按槽位取预算，不再无条件落兜底值。"""

    def test_adapter_budget_comes_from_model_window_not_fallback(
        self, adapter: ContextBuilderAdapter, builder: ContextBuilder,
        novel: dict, db: Database
    ) -> None:
        """经 adapter 组装时，预算等于按窗口推算的值，来源不是 FALLBACK。

        断言走 adapter 而不是直接调 ContextBuilder：缺陷本身就出在装配处
        少传参数，直接调 builder 证明不了生产装配传了。
        """
        bind_all_slots(db)
        result = build_via_adapter(adapter, novel)

        # budget_limit 会落库，所以能从持久化的 packet 反查——
        # 这证明的是「adapter 真的把消费者名单传下去了」。
        packet = builder.get_packet(
            packet_id=result["packet_id"], project_id=novel["project_id"]
        )
        assert packet.budget_limit == EXPECTED_FROM_WINDOW
        assert packet.budget_limit != FALLBACK_BUDGET_TOKENS

        plan = builder.resolve_budget_for_consumers(REQUIRED_GENERATION_AGENT_IDS)
        assert plan.source is BudgetSource.MODEL_WINDOW
        assert plan.source is not BudgetSource.FALLBACK
        assert plan.model_context_window == FAKE_WINDOW

    def test_adapter_without_consumers_keeps_old_fallback_behaviour(
        self, builder: ContextBuilder, novel: dict, db: Database
    ) -> None:
        """不给消费者名单的 adapter 仍走兜底值。

        W23 时代的装配与测试替身是这个形态，不能因为新增参数就坏掉。
        """
        bind_all_slots(db)
        legacy = ContextBuilderAdapter(builder)  # 未传 budget_agent_ids
        result = build_via_adapter(legacy, novel)

        packet = builder.get_packet(
            packet_id=result["packet_id"], project_id=novel["project_id"]
        )
        assert packet.budget_limit == FALLBACK_BUDGET_TOKENS

    def test_unbound_slots_degrade_to_fallback_without_raising(
        self, builder: ContextBuilder
    ) -> None:
        """槽位没绑模型时降级到 FALLBACK 且不抛异常。

        规格 3.2 的阻断由 `ModelResolver.assert_ready_for()` 在真正调模型前负责
        （见 `chapter_operations_service._assert_generation_ready`）。
        预算解析本身不阻断——否则用户连「我的设定够不够」都没法预览。
        """
        plan = builder.resolve_budget_for_consumers(REQUIRED_GENERATION_AGENT_IDS)

        assert plan.budget_limit == FALLBACK_BUDGET_TOKENS
        assert plan.source is BudgetSource.FALLBACK

    def test_unbound_note_leads_with_the_real_reason(
        self, builder: ContextBuilder
    ) -> None:
        """兜底值胜出时，note 必须先说「有槽位没绑模型」。

        说成「槽位 X 给出 8000 token」会让用户以为那是正常的槽位配置，
        于是去翻预算设置，而真正要做的是绑模型。
        """
        note = builder.resolve_budget_for_consumers(REQUIRED_GENERATION_AGENT_IDS).note

        assert "还没绑定模型" in note
        assert "未指定 Agent" not in note, "这是改动前的过期文案，不该再出现"

    def test_empty_consumer_list_falls_back(self, builder: ContextBuilder) -> None:
        """空名单退回兜底值，不炸。"""
        plan = builder.resolve_budget_for_consumers(())

        assert plan.budget_limit == FALLBACK_BUDGET_TOKENS
        assert plan.source is BudgetSource.FALLBACK


class TestBudgetTakesTightestConsumer:
    """一份 packet 多个消费者时取最紧的那个。"""

    def test_smallest_window_among_consumers_wins(
        self, builder: ContextBuilder, db: Database
    ) -> None:
        """extraction_structured 绑小窗口模型时，它决定预算。

        这是本轮最关键的一条。同一份 `packet.render()` 会喂给横跨 5 个槽位的
        Agent：只按 prose_writer（creative_longform，常绑大窗口）取预算，
        会装出一份小窗口节点根本收不下的 packet，而失败发生在生成中途、
        在另一个节点上，报的是「上下文超长」——根因几乎不可能被想到。
        """
        bind_all_slots(db, overrides={CapabilitySlot.EXTRACTION_STRUCTURED: 32_000})

        only_prose = builder.resolve_budget(agent_id="prose_writer")
        tightest = builder.resolve_budget_for_consumers(REQUIRED_GENERATION_AGENT_IDS)

        assert only_prose.capability_slot == "creative_longform"
        assert only_prose.budget_limit == EXPECTED_FROM_WINDOW

        assert tightest.capability_slot == "extraction_structured"
        assert tightest.budget_limit == int(32_000 * (1 - MODEL_WINDOW_RESERVE_RATIO))
        assert tightest.budget_limit < only_prose.budget_limit

        # 若按 prose_writer 取，会超出 32k 窗口——这正是要避免的。
        assert only_prose.budget_limit > 32_000

    def test_note_explains_which_consumer_bound_the_budget(
        self, builder: ContextBuilder, db: Database
    ) -> None:
        """note 要说清是哪个槽位定的、怎么算的、为什么取最小值。

        规格 23.1：错误与状态信息必须说明「发生了什么、可以怎么做」。
        预算从 8000 跳到几万会直接体现在账单上，用户必须能查出原因。
        """
        bind_all_slots(db, overrides={CapabilitySlot.CONTINUITY_CHECK: 64_000})
        note = builder.resolve_budget_for_consumers(REQUIRED_GENERATION_AGENT_IDS).note

        assert "continuity_check" in note
        assert "最紧" in note
        assert "上下文窗口" in note  # 计算依据
        assert str(int(64_000 * (1 - MODEL_WINDOW_RESERVE_RATIO))) in note

    def test_single_consumer_returns_plan_unchanged(
        self, builder: ContextBuilder, db: Database
    ) -> None:
        """只有一个消费者时不加「取最紧」的包装，直接返回原 plan。"""
        bind_all_slots(db)
        single = builder.resolve_budget_for_consumers(["prose_writer"])
        direct = builder.resolve_budget(agent_id="prose_writer")

        assert single.budget_limit == direct.budget_limit
        assert single.note == direct.note

    def test_result_is_deterministic(
        self, builder: ContextBuilder, db: Database
    ) -> None:
        """同样的绑定两次解析必须完全一致。

        预算参与缓存键，不确定的预算会让缓存反复失效。
        """
        bind_all_slots(db, overrides={CapabilitySlot.REVIEW_REASONING: 100_000})
        first = builder.resolve_budget_for_consumers(REQUIRED_GENERATION_AGENT_IDS)
        second = builder.resolve_budget_for_consumers(REQUIRED_GENERATION_AGENT_IDS)

        assert first.model_dump() == second.model_dump()


class TestRollingSummaryFinallyReachesTheModel:
    """上一轮（ctx-2）的三层修复在生成路径上真正生效的证据。"""

    def test_all_earlier_chapters_covered_on_generation_path(
        self, adapter: ContextBuilderAdapter, builder: ContextBuilder,
        novel: dict, db: Database
    ) -> None:
        """预算充足时，第 1 到 29 章全部有交代。

        三种合法形态：9b 章摘要、9a 卷摘要覆盖、manifest 里的 no_data。
        改动前这条会失败——实测第 1 到 24 章既没进上下文也不在 manifest 的
        no_data 里，而是被预算裁掉了（excluded_reason=budget_exceeded）。
        """
        bind_all_slots(db)
        result = build_via_adapter(adapter, novel)
        packet = builder.get_packet(
            packet_id=result["packet_id"], project_id=novel["project_id"]
        )

        covered: set[int] = set()
        for section in packet.sections_of(ContextSourceType.ROLLING_SUMMARY):
            if section.source_id.startswith("chapter:"):
                covered.add(int(section.source_id.split(":")[1]))
            else:
                for volume_number, first, last in VOLUME_LAYOUT:
                    if f"第 {volume_number} 卷" in section.content:
                        covered.update(range(first, last + 1))

        flagged = {
            int(entry.source_id.split(":")[1])
            for entry in packet.source_manifest
            if entry.source_type is ContextSourceType.ROLLING_SUMMARY
            and not entry.injected
            and entry.excluded_reason == "no_data"
            and entry.source_id
            and entry.source_id.startswith("chapter:")
        }

        uncovered = sorted(set(range(1, TARGET_CHAPTER)) - covered - flagged)
        assert not uncovered, (
            f"第 {uncovered} 章在生成路径上仍然进不了上下文。"
            "预算解析没有生效，或预算仍然不足。"
        )

    def test_nothing_is_trimmed_when_budget_is_adequate(
        self, adapter: ContextBuilderAdapter, builder: ContextBuilder,
        novel: dict, db: Database
    ) -> None:
        """30 章、200k 窗口下不该有任何裁剪。

        改动前同一份语料在 8000 预算下裁掉 7 项。
        """
        bind_all_slots(db)
        result = build_via_adapter(adapter, novel)

        assert result["truncated_sources"] == []

    def test_packet_is_content_bound_not_budget_bound(
        self, adapter: ContextBuilderAdapter, builder: ContextBuilder,
        novel: dict, db: Database
    ) -> None:
        """R1：预算涨到 120k 不等于每次都真发 120k token。

        实际用量由内容决定：30 章语料只用到约 1.8 万 token，
        占预算 15% 左右。断言「远低于预算」是为了防止有人把
        「预算 = 实际发送量」当成事实去估成本。

        用量确实超预算才是 bug —— 那说明裁剪没生效。
        """
        bind_all_slots(db)
        result = build_via_adapter(adapter, novel)
        packet = builder.get_packet(
            packet_id=result["packet_id"], project_id=novel["project_id"]
        )

        assert packet.total_tokens <= packet.budget_limit, "超预算说明裁剪失效"
        assert packet.total_tokens < packet.budget_limit // 2, (
            "30 章语料的实际用量应当远低于 120k 预算——"
            f"实测 {packet.total_tokens}/{packet.budget_limit}"
        )


class TestBudgetSafetyInvariants:
    """R2、R3：预算变大不得让阻断路径与缓存隔离失效。"""

    def test_untrimmable_over_tiny_budget_still_raises(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """R2：红线 + 章节目标超过极小预算时仍抛 UntrimmableBudgetError。

        规格 11.4 与 3.4：不可裁剪项自己就超预算时无法靠丢内容解决，
        必须阻断任务，而不是产出一个超预算的 packet 让上游去撞模型窗口。
        预算解析改动只影响「预算是多少」，不该动这条阻断。
        """
        with pytest.raises(UntrimmableBudgetError) as excinfo:
            builder.build(
                chapter_id=novel["chapters"][TARGET_CHAPTER],
                budget_limit=1,
                persist=False, use_cache=False,
            )

        message = str(excinfo.value)
        assert "不可裁剪" in message
        # 规格 23.1：必须告诉用户可以怎么办。
        assert "提高" in message or "更大" in message

    def test_cache_key_differs_when_budget_differs(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """R3：预算不同必须算出不同的缓存键。

        若缓存键不含 budget_limit，同一章在不同预算下会命中同一条缓存，
        返回按错误预算裁剪过的 packet——用户改了预算却看不到变化。
        """
        keys = {
            budget: builder._request_key(
                project_id=novel["project_id"],
                chapter_id=novel["chapters"][TARGET_CHAPTER],
                job_id=novel["job_id"],
                budget_limit=budget,
                agent_id=None,
                tags=[],
                recent_chapter_count=2,
                foreshadow_lookahead=10,
            )
            for budget in (FALLBACK_BUDGET_TOKENS, EXPECTED_FROM_WINDOW, 19_200)
        }

        assert len(set(keys.values())) == 3, f"预算不同却算出相同缓存键：{keys}"

    def test_different_budgets_do_not_share_cached_packet(
        self, builder: ContextBuilder, novel: dict, db: Database
    ) -> None:
        """R3 的端到端形态：换预算重建，拿到的是按新预算裁剪的 packet。"""
        small = builder.build(
            chapter_id=novel["chapters"][TARGET_CHAPTER],
            job_id=novel["job_id"], budget_limit=FALLBACK_BUDGET_TOKENS,
            persist=True, use_cache=True,
        )
        large = builder.build(
            chapter_id=novel["chapters"][TARGET_CHAPTER],
            job_id=novel["job_id"], budget_limit=EXPECTED_FROM_WINDOW,
            persist=True, use_cache=True,
        )

        assert small.packet_id != large.packet_id
        assert small.budget_limit == FALLBACK_BUDGET_TOKENS
        assert large.budget_limit == EXPECTED_FROM_WINDOW
        assert large.total_tokens > small.total_tokens, (
            "预算放大后应当注入更多内容，否则缓存串了"
        )

    def test_budget_source_is_logged_without_packet_content(
        self, adapter: ContextBuilderAdapter, novel: dict, db: Database,
        caplog: pytest.LogCaptureFixture
    ) -> None:
        """预算来源要进日志，但正文绝不进日志（规格 19.3）。"""
        bind_all_slots(db)
        with caplog.at_level("INFO", logger="novel_os.services.context_builder"):
            build_via_adapter(adapter, novel)

        messages = "\n".join(record.getMessage() for record in caplog.records)
        assert "本次预算" in messages
        assert BudgetSource.MODEL_WINDOW.value in messages
        assert str(EXPECTED_FROM_WINDOW) in messages
        # 正文片段不得出现。
        assert "他把手按在门环上" not in messages
        assert "主角在此章推进" not in messages


class TestPortContractUnchanged:
    """方案二的前提：`ContextBuilderPort` 协议没有变。"""

    def test_adapter_still_satisfies_the_port(
        self, adapter: ContextBuilderAdapter, builder: ContextBuilder
    ) -> None:
        """加了构造参数的 adapter 仍满足 Port 协议。"""
        assert isinstance(adapter, ContextBuilderPort)
        assert isinstance(ContextBuilderAdapter(builder), ContextBuilderPort)

    def test_existing_three_arg_doubles_still_satisfy_the_port(self) -> None:
        """只实现三参数 build 的替身仍然合规。

        这条是方案二相对方案一的核心收益：预算参数没有进 Port 协议，
        所以仓库里 6 个 `ContextBuilderPort` 测试替身
        （test_w23_executor、test_w23_workflow_graph、test_phase11_crash_resume、
        test_w26_cancellation_and_atomicity、test_w26_interrupt_resume、
        test_w26_production_graph）一个都不用改。
        若哪天有人把 agent_id 加进协议，这条会立刻失败。
        """

        class ThreeArgDouble:
            def build(self, *, project_id: str, chapter_id: str | None, job_id: str) -> dict:
                return {"packet_id": "p", "total_tokens": 0, "truncated_sources": []}

        assert isinstance(ThreeArgDouble(), ContextBuilderPort)

    def test_preview_path_single_agent_still_works(
        self, builder: ContextBuilder, novel: dict, db: Database
    ) -> None:
        """预览路径（api/context_router.py）的单 Agent 取预算不受影响。"""
        bind_all_slots(db)
        packet = builder.build(
            chapter_id=novel["chapters"][TARGET_CHAPTER],
            agent_id="prose_writer",
            persist=False, use_cache=False,
        )

        assert packet.budget_plan is not None
        assert packet.budget_plan.capability_slot == "creative_longform"
        assert packet.budget_limit == EXPECTED_FROM_WINDOW

    def test_explicit_budget_still_overrides_consumers(
        self, builder: ContextBuilder, novel: dict, db: Database
    ) -> None:
        """显式预算优先于消费者名单——预览不同预算下的裁剪结果要用它。"""
        bind_all_slots(db)
        packet = builder.build(
            chapter_id=novel["chapters"][TARGET_CHAPTER],
            budget_limit=12_345,
            budget_agent_ids=REQUIRED_GENERATION_AGENT_IDS,
            persist=False, use_cache=False,
        )

        assert packet.budget_limit == 12_345
        assert packet.budget_plan is not None
        assert packet.budget_plan.source is BudgetSource.EXPLICIT
