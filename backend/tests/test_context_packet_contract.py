"""ContextPacket 契约测试。

规格依据：第 11.2 节（固定注入顺序）、第 11.3 节（字段清单）、
第 11.4 节（不可裁剪项）、第 10.1 节（分层）、第 19.3 节（日志脱敏）。

## 校验器是最后一道闸门

Builder 写出违反规格的 packet 时，这些校验器让它**构造不出来**，
而不是静默落库然后在几十章后表现为「生成时忘了我的红线」。

因此每条校验器都有一个正向用例（合法的能构造）与一个反向用例
（违规的被拒绝）。只测一个方向的校验器可能是永远通过的空壳。
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from schemas.context import (
    BUILDER_CONTRACT_VERSION,
    PARTIALLY_TRUNCATABLE,
    PLAN_ANNOTATION,
    SOURCE_LABELS,
    SOURCE_ORDER,
    UNTRIMMABLE,
    BudgetPlan,
    BudgetSource,
    ContextBuildRequest,
    ContextPacket,
    ContextSection,
    ContextSourceType,
    SourceManifestEntry,
    TruncatedSource,
    breakdown_by_source,
    compute_content_hash,
)


def section(
    source_type: ContextSourceType,
    source_id: str = "s1",
    content: str = "内容",
    tokens: int = 10,
    **kwargs,
) -> ContextSection:
    return ContextSection(
        source_type=source_type,
        source_id=source_id,
        content=content,
        token_count=tokens,
        **kwargs,
    )


def packet(sections: list[ContextSection], **kwargs) -> ContextPacket:
    kwargs.setdefault("budget_limit", 10_000)
    return ContextPacket(
        packet_id="pk1",
        project_id="pr1",
        sections=sections,
        total_tokens=sum(s.token_count for s in sections),
        content_hash=compute_content_hash(sections),
        built_at=datetime.now(timezone.utc),
        builder_version=f"{BUILDER_CONTRACT_VERSION}/heuristic-1",
        **kwargs,
    )


ORDERED = [
    section(ContextSourceType.REDLINE, "r1", "不得暴露真实血脉", 12),
    section(ContextSourceType.CHAPTER_GOAL, "c1", "林烬被逐出青岚宗", 10),
    section(ContextSourceType.LOREBOOK_TAGGED, "l1", "青岚宗内外门分明", 20),
    section(ContextSourceType.ROLLING_SUMMARY, "ch1", "前情提要", 30),
]


# ============================================================================
# 注入顺序（规格 11.2）
# ============================================================================


class TestInjectionOrder:
    def test_enum_order_matches_spec(self) -> None:
        """枚举顺序就是规格 11.2 的 10 项顺序。

        这条测试把规格表格钉死在代码里：改了枚举顺序就是改了注入优先级，
        必须是有意识的决定。
        """
        assert [kind.value for kind in ContextSourceType] == [
            "redline",
            "chapter_goal",
            "lorebook_tagged",
            "lorebook_always_on",
            "character_canon",
            "world_rule",
            "foreshadow_due",
            "narrative_line",
            "rolling_summary",
            "semantic_search",
            "external_reference",
        ]

    def test_order_numbers_are_one_based_and_dense(self) -> None:
        assert SOURCE_ORDER[ContextSourceType.REDLINE] == 1
        assert SOURCE_ORDER[ContextSourceType.SEMANTIC_SEARCH] == 10
        assert SOURCE_ORDER[ContextSourceType.EXTERNAL_REFERENCE] == 11
        assert sorted(SOURCE_ORDER.values()) == list(range(1, 12))

    def test_tagged_lorebook_outranks_semantic_search(self) -> None:
        """规格 11.2 末句：「标签命中优先于语义检索。」

        由第 3 项排在第 10 项之前落地——裁剪从末尾开始，
        语义检索必然先被丢掉。
        """
        assert (
            SOURCE_ORDER[ContextSourceType.LOREBOOK_TAGGED]
            < SOURCE_ORDER[ContextSourceType.SEMANTIC_SEARCH]
        )

    def test_every_type_has_chinese_label(self) -> None:
        assert set(SOURCE_LABELS) == set(ContextSourceType)
        for kind, label in SOURCE_LABELS.items():
            assert label.strip(), f"{kind.value} 的标签为空"

    def test_correct_order_is_accepted(self) -> None:
        assert len(packet(ORDERED).sections) == 4

    def test_wrong_order_is_rejected(self) -> None:
        shuffled = [ORDERED[3], ORDERED[0], ORDERED[1], ORDERED[2]]
        with pytest.raises(ValidationError, match="固定注入顺序"):
            packet(shuffled)

    def test_group_priority_orders_within_type(self) -> None:
        """组内按 group_priority 升序。

        Lorebook 用负权重，所以 weight 900 的排在 weight 100 之前。
        """
        high = section(ContextSourceType.LOREBOOK_TAGGED, "hi", "高权重", 10,
                       group_priority=-900)
        low = section(ContextSourceType.LOREBOOK_TAGGED, "lo", "低权重", 10,
                      group_priority=-100)
        assert len(packet([high, low]).sections) == 2
        with pytest.raises(ValidationError, match="固定注入顺序"):
            packet([low, high])

    def test_sort_key_is_stable_for_equal_priority(self) -> None:
        """同优先级按 source_id 排。

        不稳定的排序会让两次组装产生不同的 content_hash，
        缓存与复现都会失效。
        """
        first = section(ContextSourceType.WORLD_RULE, "aaa", "甲", 5)
        second = section(ContextSourceType.WORLD_RULE, "bbb", "乙", 5)
        assert first.sort_key < second.sort_key


# ============================================================================
# 不可裁剪（规格 11.4）
# ============================================================================


class TestUntrimmable:
    def test_exactly_first_two_are_untrimmable(self) -> None:
        """规格 11.4：「第 1 和第 2 项不可裁剪。」"""
        assert UNTRIMMABLE == {
            ContextSourceType.REDLINE,
            ContextSourceType.CHAPTER_GOAL,
        }
        assert {SOURCE_ORDER[k] for k in UNTRIMMABLE} == {1, 2}

    @pytest.mark.parametrize("kind", sorted(UNTRIMMABLE, key=lambda k: k.value))
    def test_trimming_untrimmable_is_rejected(self, kind: ContextSourceType) -> None:
        with pytest.raises(ValidationError, match="不可裁剪"):
            packet(ORDERED, truncated_sources=[
                TruncatedSource(
                    source_type=kind, reason="budget_exceeded", dropped_tokens=5
                )
            ])

    def test_trimming_others_is_allowed(self) -> None:
        result = packet(ORDERED, truncated_sources=[
            TruncatedSource(
                source_type=ContextSourceType.SEMANTIC_SEARCH,
                reason="budget_exceeded", dropped_tokens=500,
            )
        ])
        assert result.has_truncation

    def test_section_reports_untrimmable(self) -> None:
        assert section(ContextSourceType.REDLINE).is_untrimmable
        assert not section(ContextSourceType.WORLD_RULE).is_untrimmable

    def test_partially_truncatable_are_continuous_text(self) -> None:
        """只有连续文本类型允许尾部截断。

        离散记录（Lorebook 条目、角色卡）截半张比不给更糟：
        模型会拿着不完整的设定当完整的用。
        """
        assert PARTIALLY_TRUNCATABLE == {
            ContextSourceType.ROLLING_SUMMARY,
        }
        assert not (PARTIALLY_TRUNCATABLE & UNTRIMMABLE)


# ============================================================================
# 预算（规格 11.4）
# ============================================================================


class TestBudget:
    def test_within_budget_is_accepted(self) -> None:
        assert packet(ORDERED, budget_limit=1000).total_tokens == 72

    def test_over_budget_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="超过预算上限"):
            packet(ORDERED, budget_limit=10)

    def test_exactly_at_budget_is_accepted(self) -> None:
        total = sum(s.token_count for s in ORDERED)
        assert packet(ORDERED, budget_limit=total).budget_used_ratio == 1.0

    def test_total_must_match_sections(self) -> None:
        """裁剪后忘了重算总量，预算判定就会基于错误的数字。"""
        with pytest.raises(ValidationError, match="与各段之和"):
            ContextPacket(
                packet_id="pk", project_id="pr", sections=ORDERED,
                total_tokens=999, budget_limit=10_000, content_hash="x",
                built_at=datetime.now(timezone.utc), builder_version="v",
            )

    def test_zero_budget_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            packet([], budget_limit=0)

    def test_empty_packet_is_valid(self) -> None:
        """没有任何来源时也要能构造。

        新项目第一章可能确实什么都还没录入——那时 Builder 会在 manifest 里
        说明各类来源为空，而不是崩掉。
        """
        empty = packet([])
        assert empty.total_tokens == 0
        assert empty.budget_used_ratio == 0.0


class TestBudgetPlan:
    @pytest.mark.parametrize("source", list(BudgetSource))
    def test_every_source_constructs(self, source: BudgetSource) -> None:
        plan = BudgetPlan(budget_limit=1000, source=source, note="说明")
        assert plan.source is source

    def test_note_is_required(self) -> None:
        """预算来源必须有中文说明。

        用户要能回答「为什么这次上下文只有 8000 token」，
        而不是面对一个来源不明的数字。
        """
        with pytest.raises(ValidationError):
            BudgetPlan(budget_limit=1000, source=BudgetSource.FALLBACK)


# ============================================================================
# 分层（规格 10.1、最高原则 17）
# ============================================================================


class TestLayering:
    def test_candidate_status_is_not_constructible(self) -> None:
        """`ContextSection.status` 的类型排除了 candidate。

        规格最高原则 17：一次随口的头脑风暴不该影响后续所有生成。
        在类型层面排除比在运行时过滤更可靠。
        """
        with pytest.raises(ValidationError):
            section(ContextSourceType.WORLD_RULE, status="candidate")

    @pytest.mark.parametrize("status", ["canon", "plan"])
    def test_canon_and_plan_allowed(self, status: str) -> None:
        assert section(ContextSourceType.WORLD_RULE, status=status).status == status

    def test_manifest_rejects_injected_candidate(self) -> None:
        """manifest 里出现已注入的 candidate 说明取数用错了 Repository。"""
        bad = SourceManifestEntry.model_construct(
            source_type=ContextSourceType.WORLD_RULE,
            source_id="w1", label="规则", status="candidate",
            original_tokens=5, injected=True, section_index=0,
        )
        with pytest.raises(ValidationError, match="待确认提案"):
            packet(ORDERED, source_manifest=[bad])

    def test_plan_annotation_is_a_visible_prefix(self) -> None:
        """标注要进 prompt 文本，不能只放在元数据里。

        模型看不到元数据。不标注的后果是它把「打算让他在第 30 章叛变」
        当成既定事实来写。
        """
        assert PLAN_ANNOTATION
        assert "计划" in PLAN_ANNOTATION and "推翻" in PLAN_ANNOTATION


# ============================================================================
# manifest（规格 11.3）
# ============================================================================


class TestSourceManifest:
    def test_injected_entry_needs_index(self) -> None:
        with pytest.raises(ValidationError, match="下标"):
            SourceManifestEntry(
                source_type=ContextSourceType.WORLD_RULE,
                original_tokens=5, injected=True,
            )

    def test_excluded_entry_needs_reason(self) -> None:
        """规格 23.1 不允许静默失败。

        没有原因的未注入条目恰恰是用户最需要答案的情况。
        """
        with pytest.raises(ValidationError, match="静默失败"):
            SourceManifestEntry(
                source_type=ContextSourceType.WORLD_RULE,
                original_tokens=5, injected=False,
            )

    def test_valid_entries_construct(self) -> None:
        injected = SourceManifestEntry(
            source_type=ContextSourceType.WORLD_RULE, source_id="w1",
            label="灵力法则", status="canon", original_tokens=20,
            injected=True, section_index=3,
        )
        excluded = SourceManifestEntry(
            source_type=ContextSourceType.SEMANTIC_SEARCH,
            original_tokens=0, injected=False, excluded_reason="deferred_phase",
        )
        assert injected.section_index == 3
        assert excluded.excluded_reason == "deferred_phase"

    @pytest.mark.parametrize(
        "reason",
        ["budget_exceeded", "max_tokens_per_entry", "disabled",
         "not_configured", "no_data", "deferred_phase", "disabled_by_user"],
    )
    def test_all_exclusion_reasons_accepted(self, reason: str) -> None:
        entry = SourceManifestEntry(
            source_type=ContextSourceType.WORLD_RULE,
            original_tokens=1, injected=False, excluded_reason=reason,
        )
        assert entry.excluded_reason == reason


# ============================================================================
# content_hash（规格 11.3）
# ============================================================================


class TestContentHash:
    def test_stable_across_calls(self) -> None:
        assert compute_content_hash(ORDERED) == compute_content_hash(ORDERED)

    def test_sensitive_to_content(self) -> None:
        changed = list(ORDERED)
        changed[0] = section(ContextSourceType.REDLINE, "r1", "换了内容", 12)
        assert compute_content_hash(changed) != compute_content_hash(ORDERED)

    def test_sensitive_to_source_id(self) -> None:
        changed = list(ORDERED)
        changed[0] = section(ContextSourceType.REDLINE, "r-other", "不得暴露真实血脉", 12)
        assert compute_content_hash(changed) != compute_content_hash(ORDERED)

    def test_sensitive_to_order(self) -> None:
        a = [section(ContextSourceType.WORLD_RULE, "w1", "甲", 5),
             section(ContextSourceType.WORLD_RULE, "w2", "乙", 5)]
        assert compute_content_hash(a) != compute_content_hash(list(reversed(a)))

    def test_insensitive_to_token_count(self) -> None:
        """换估算器不该让「内容相同」变成「内容不同」。

        token_count 是估算值。把它算进哈希会让升级估算器时全部缓存失效，
        而内容其实一个字都没变。
        """
        a = [section(ContextSourceType.WORLD_RULE, "w1", "甲", 5)]
        b = [section(ContextSourceType.WORLD_RULE, "w1", "甲", 999)]
        assert compute_content_hash(a) == compute_content_hash(b)

    def test_insensitive_to_line_endings(self) -> None:
        crlf = [section(ContextSourceType.WORLD_RULE, "w1", "甲\r\n乙", 5)]
        lf = [section(ContextSourceType.WORLD_RULE, "w1", "甲\n乙", 5)]
        assert compute_content_hash(crlf) == compute_content_hash(lf)

    def test_field_separator_prevents_collision(self) -> None:
        """字段间有分隔符，避免拼接产生的碰撞。

        没有分隔符时 ("ab","c") 与 ("a","bc") 会算出同一个哈希。
        """
        a = [section(ContextSourceType.WORLD_RULE, "ab", "c", 5)]
        b = [section(ContextSourceType.WORLD_RULE, "a", "bc", 5)]
        assert compute_content_hash(a) != compute_content_hash(b)

    def test_has_algorithm_prefix(self) -> None:
        """带算法前缀，将来换哈希算法时旧值能识别。"""
        assert compute_content_hash(ORDERED).startswith("sha256:")

    def test_empty_sections_hash(self) -> None:
        assert compute_content_hash([]).startswith("sha256:")


# ============================================================================
# 渲染与日志（规格 19.3）
# ============================================================================


class TestRenderAndLog:
    def test_render_groups_by_source_with_headings(self) -> None:
        text = packet(ORDERED).render()
        assert "## 红线与禁止项" in text
        assert "## 本章目标与单章纲" in text
        assert text.index("## 红线与禁止项") < text.index("## 本章目标与单章纲")

    def test_render_emits_one_heading_per_group(self) -> None:
        two = [
            section(ContextSourceType.WORLD_RULE, "w1", "甲", 5),
            section(ContextSourceType.WORLD_RULE, "w2", "乙", 5),
        ]
        assert packet(two).render().count("## 世界规则约束") == 1

    def test_render_includes_all_content(self) -> None:
        text = packet(ORDERED).render()
        for item in ORDERED:
            assert item.content in text

    def test_log_summary_has_no_content(self) -> None:
        """规格 19.3：不记录完整小说正文与完整 prompt。"""
        secret = "林烬睁开眼，这段正文绝不能进日志。"
        result = packet([section(ContextSourceType.ROLLING_SUMMARY, "c1", secret, 20)])
        summary = result.describe_for_log()

        assert secret not in summary
        assert "林烬" not in summary
        assert "tokens=" in summary and "hash=" in summary

    def test_log_summary_reports_counts(self) -> None:
        summary = packet(ORDERED, truncated_sources=[
            TruncatedSource(source_type=ContextSourceType.SEMANTIC_SEARCH,
                            reason="budget_exceeded", dropped_tokens=10)
        ]).describe_for_log()
        assert "sections=4" in summary
        assert "trimmed=1" in summary


# ============================================================================
# 便捷查询与分解
# ============================================================================


class TestQueriesAndBreakdown:
    def test_sections_of_filters_by_type(self) -> None:
        result = packet(ORDERED)
        assert len(result.sections_of(ContextSourceType.REDLINE)) == 1
        assert result.sections_of(ContextSourceType.SEMANTIC_SEARCH) == []

    def test_breakdown_covers_all_eleven_types(self) -> None:
        """返回全部 11 类，含数量为 0 的。

        UI 要显示完整的注入顺序，否则用户看不出
        「语义检索这次没启用」。
        """
        rows = breakdown_by_source(packet(ORDERED))
        assert len(rows) == 11
        assert [r.order for r in rows] == list(range(1, 12))

    def test_breakdown_reports_tokens_and_trimming(self) -> None:
        rows = breakdown_by_source(packet(ORDERED, truncated_sources=[
            TruncatedSource(source_type=ContextSourceType.ROLLING_SUMMARY,
                            source_id="ch1", reason="budget_exceeded",
                            dropped_tokens=5, dropped_entirely=False)
        ]))
        by_type = {r.source_type: r for r in rows}
        assert by_type[ContextSourceType.REDLINE].token_count == 12
        assert by_type[ContextSourceType.REDLINE].untrimmable is True
        assert by_type[ContextSourceType.ROLLING_SUMMARY].truncated_count == 1
        assert by_type[ContextSourceType.SEMANTIC_SEARCH].section_count == 0


class TestBuildRequest:
    def test_defaults_are_conservative(self) -> None:
        req = ContextBuildRequest(chapter_id="c1")
        assert req.recent_chapter_count == 2
        assert req.foreshadow_lookahead == 10
        assert req.persist is True
        assert req.tags == []

    @pytest.mark.parametrize(
        ("field", "value"),
        [("budget_limit", 0), ("recent_chapter_count", -1),
         ("recent_chapter_count", 99), ("foreshadow_lookahead", -1),
         ("foreshadow_lookahead", 999)],
    )
    def test_out_of_range_rejected(self, field: str, value: int) -> None:
        with pytest.raises(ValidationError):
            ContextBuildRequest(chapter_id="c1", **{field: value})

    def test_unknown_field_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ContextBuildRequest(chapter_id="c1", bogus=1)
