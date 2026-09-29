"""第 9 类来源「滚动摘要 + 最近 N 章原文尾部」的三层取数（规格 11.2 第 9 项）。

## 这组测试守的是什么

ctx-1 只实现了规格原文的后半句：只注入最近 N 章（默认 2 章）全文。
`chapters.summary` 与 `volumes.summary` 由提交后闭环写入，却没有任何读取点。
后果是写到第 30 章时模型只看得见第 28、29 章，前 27 章完全不在上下文里——
这正是长篇「AI 忘了前面写过什么」的直接来源。

ctx-2 把这一类拆成三层，用 `group_priority` 表达，不新增来源类型：

| 层 | 内容 | 裁剪次序 |
| --- | --- | --- |
| 9c | 最近 N 章全文 | 最后被裁 |
| 9b | 本卷内、9c 之外各章的 `chapters.summary` | 其次 |
| 9a | 之前各卷的 `volumes.summary` | 最先被裁 |

## 语料

3 卷 30 章：卷一 1-10、卷二 11-20、卷三 21-30。第 1 到 29 章已提交，
第 30 章是待生成的目标章。第 23 章刻意**没有摘要**，用于验证
「已提交但摘要缺失」会以 `no_data` 显式进 manifest 而不是静默消失。

摘要经 `StateManager.save_chapter_summary` 写入——那是生产路径，
卷摘要也由它一并刷新，与 `postcommit_service._handle_summary` 一致。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from database.connection import Database
from database.state_manager import StateManager
from schemas.context import ContextSourceType
from services.context_builder import (
    _ROLLING_TIER_CHAPTER_SUMMARY,
    _ROLLING_TIER_RECENT_FULLTEXT,
    _ROLLING_TIER_SPAN,
    _ROLLING_TIER_VOLUME_SUMMARY,
    ContextBuildError,
    ContextBuilder,
)
from tests.conftest_db import make_asset, make_chapter, make_project, make_test_db, make_volume

#: 卷号 → (首章, 末章)。与 conftest_novel30 的分卷一致。
VOLUME_LAYOUT: tuple[tuple[int, int, int], ...] = ((1, 1, 10), (2, 11, 20), (3, 21, 30))

#: 目标章：待生成的第 30 章，属第三卷。
TARGET_CHAPTER = 30

#: 刻意没有摘要的已提交章节，用于验证 no_data 缺口可见。
CHAPTER_WITHOUT_SUMMARY = 23

#: 一个大到不会触发裁剪的预算，用于先看清「不裁剪时应该注入什么」。
HUGE_BUDGET = 2_000_000

def _prose(number: int) -> str:
    """确定性正文。带章号，便于断言「注入的是哪一章」。"""
    return f"第 {number} 章正文开头。" + f"这是第 {number} 章的内容片段。" * 8


def _summary_text(number: int) -> str:
    """确定性摘要。文本里带章号，断言可以精确到「哪一章的摘要」。"""
    return f"第 {number} 章摘要：主角在此章推进了一件事。"


def tier_of(group_priority: int) -> str:
    """按 group_priority 反推它属于第 9 类的哪一层。

    分层是靠基址间隔实现的，所以从编号就能判定层级——
    这也顺带验证了「层间不串」这条不变量。
    """
    for base, name in (
        (_ROLLING_TIER_RECENT_FULLTEXT, "9c"),
        (_ROLLING_TIER_CHAPTER_SUMMARY, "9b"),
        (_ROLLING_TIER_VOLUME_SUMMARY, "9a"),
    ):
        if base - _ROLLING_TIER_SPAN < group_priority <= base:
            return name
    raise AssertionError(f"group_priority {group_priority} 不落在任何已定义的层内")


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def novel(db: Database) -> dict:
    """3 卷 30 章语料：1-29 章已提交并写好摘要，第 30 章待生成。

    返回 `{"project_id", "volumes": {卷号: volume_id}, "chapters": {章号: chapter_id}}`。
    """
    project_id = make_project(db, title="滚动摘要三层测试")
    state = StateManager(db)
    volumes: dict[int, str] = {}
    chapters: dict[int, str] = {}

    for volume_number, first, last in VOLUME_LAYOUT:
        volume_id = make_volume(
            db, project_id, number=volume_number, title=f"第{volume_number}卷"
        )
        volumes[volume_number] = volume_id

        for number in range(first, last + 1):
            is_target = number == TARGET_CHAPTER
            chapters[number] = make_chapter(
                db, project_id, volume_id,
                number=number,
                content="" if is_target else _prose(number),
                status="planned" if is_target else "committed",
            )

    # 摘要经生产路径写入。卷摘要直接调 postcommit 那支拼接函数，不在测试里
    # 手抄一份：手抄的那份会在生产改了之后悄悄留在旧行为上，于是 fixture 造出
    # 的上下文和真实运行时的上下文不是一回事，而断言全在 fixture 这一侧。
    from services.postcommit_service import PostcommitService

    for volume_number, first, last in VOLUME_LAYOUT:
        labelled: list[tuple[int, str]] = []
        for number in range(first, last + 1):
            if number == TARGET_CHAPTER or number == CHAPTER_WITHOUT_SUMMARY:
                continue  # 目标章未提交；CHAPTER_WITHOUT_SUMMARY 刻意留空。
            labelled.append((number, _summary_text(number)))
            state.save_chapter_summary(
                chapters[number],
                _summary_text(number),
                volume_summary=PostcommitService._compose_volume_summary(labelled),
            )

    # 第 30 章要有红线与章节目标：它们不可裁剪，是裁剪次序断言的锚点。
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

    return {"project_id": project_id, "volumes": volumes, "chapters": chapters}


@pytest.fixture
def builder(db: Database) -> ContextBuilder:
    return ContextBuilder(db)


def build(builder: ContextBuilder, novel: dict, **kwargs):
    """按第 30 章组装。默认给足预算、不落库、不走缓存。"""
    params = {
        "chapter_id": novel["chapters"][TARGET_CHAPTER],
        "budget_limit": HUGE_BUDGET,
        "persist": False,
        "use_cache": False,
    }
    params.update(kwargs)
    return builder.build(**params)


def rolling(packet) -> list:
    return packet.sections_of(ContextSourceType.ROLLING_SUMMARY)


class TestNoChapterVanishesSilently:
    """第 1 到 29 章都必须以某种形态可追溯，一章都不能凭空消失。"""

    def test_every_earlier_chapter_is_accounted_for(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """第 30 章组装时，第 1 到 29 章每一章都必须能在 packet 里找到交代。

        合法的三种形态：

        1. 9b：本卷内的章节给出 `chapters.summary`；
        2. `no_data`：已提交但没有摘要，作为记忆链缺口显式记入 manifest；
        3. 9a：更早各卷的章节由该卷的 `volumes.summary` 覆盖。

        第 3 种是设计使然：9b 限定「本卷内」，跨卷靠卷摘要覆盖，否则第 300 章
        要逐条注入 299 条章摘要。因此断言按「覆盖到了没有」判定，
        而不是要求每章都有独立的 9b section。

        「两者都没有」才是缺陷——那正是 ctx-1 的状态：第 1 到 27 章
        既没有 section 也没有任何说明。
        """
        packet = build(builder, novel)

        summarized = {
            s.source_id for s in rolling(packet) if s.source_id.startswith("chapter:")
        }
        flagged = {
            e.source_id
            for e in packet.source_manifest
            if e.source_type is ContextSourceType.ROLLING_SUMMARY
            and not e.injected
            and e.excluded_reason == "no_data"
            and e.source_id is not None
        }
        # 之前各卷经卷摘要覆盖：把已注入卷摘要覆盖的章号区间展开。
        covered_by_volume: set[int] = set()
        for section in rolling(packet):
            if not section.source_id.startswith("volume:"):
                continue
            for volume_number, first, last in VOLUME_LAYOUT:
                if f"第 {volume_number} 卷" in section.content:
                    covered_by_volume.update(range(first, last + 1))

        uncovered = [
            number
            for number in range(1, TARGET_CHAPTER)
            if f"chapter:{number}" not in summarized
            and f"chapter:{number}" not in flagged
            and number not in covered_by_volume
        ]
        assert not uncovered, (
            f"第 {uncovered} 章既没有摘要 section，也没有 no_data 记录，"
            "也不在任何已注入卷摘要的覆盖区间内——这些章节对模型完全不存在，"
            "且用户无从察觉。这正是 ctx-1 的缺陷形态。"
        )

    def test_committed_chapter_without_summary_is_flagged_not_skipped(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """已提交但 summary 为 NULL 的章节必须以 no_data 出现在 manifest。

        摘要由提交后闭环任务生成，而那个任务是会失败的
        （`_handle_summary` 正文为空时抛错）。静默跳过就等于让用户永远不知道
        自己的记忆链上有个洞（规格 23.1 禁止静默失败）。
        """
        packet = build(builder, novel)

        entries = [
            e
            for e in packet.source_manifest
            if e.source_type is ContextSourceType.ROLLING_SUMMARY
            and e.source_id == f"chapter:{CHAPTER_WITHOUT_SUMMARY}"
        ]
        assert len(entries) == 1, "摘要缺失的章节应当在 manifest 里恰好出现一次"
        entry = entries[0]
        assert entry.injected is False
        assert entry.excluded_reason == "no_data"
        assert f"第 {CHAPTER_WITHOUT_SUMMARY} 章" in (entry.label or "")

        # 同时不得进 sections——没有内容可注入。
        assert f"chapter:{CHAPTER_WITHOUT_SUMMARY}" not in {
            s.source_id for s in rolling(packet)
        }


class TestVolumeSummaryTier:
    """9a：之前各卷的卷摘要注入，当前卷排除。"""

    def test_previous_volumes_injected_current_volume_excluded(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """卷一、卷二的 `volumes.summary` 进 9a；当前卷（卷三）不进。

        当前卷的卷摘要是本卷已提交章节摘要的滚动拼接，与同一次组装里
        按章注入的 9b 内容重复，注入它等于让同一段文字占两份预算。
        """
        packet = build(builder, novel)

        volume_ids = {
            s.source_id for s in rolling(packet) if s.source_id.startswith("volume:")
        }
        assert volume_ids == {
            f"volume:{novel['volumes'][1]}",
            f"volume:{novel['volumes'][2]}",
        }
        assert f"volume:{novel['volumes'][3]}" not in volume_ids, (
            "当前卷的卷摘要不得注入：它与本卷逐章摘要重复。"
        )

    def test_volume_summary_carries_chapter_span_and_no_model_claim(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """9a 段落必须带章号区间，且不得暗示它是模型综述。

        注入顺序是反时序的（最近在前），所以模型不能靠段落先后判断时序，
        必须靠文本里的时间标记。同时 `volumes.summary` 是章节摘要的确定性拼接，
        超预算时整章整章地从最早处丢——措辞说成「综述」会让用户高估它的完整性。
        """
        packet = build(builder, novel)
        sections = [s for s in rolling(packet) if s.source_id.startswith("volume:")]
        assert sections

        for section in sections:
            header = section.content.splitlines()[0]
            assert "卷" in header
            assert "章" in header, f"卷摘要缺少章号区间标记：{header}"
            assert "非整卷综述" in header, f"卷摘要措辞暗示了模型综述：{header}"

    def test_volume_without_summary_is_not_injected(
        self, builder: ContextBuilder, novel: dict, db: Database
    ) -> None:
        """卷摘要为空的卷不进 9a——没有内容可注入。"""
        db.execute(
            "UPDATE volumes SET summary = NULL WHERE volume_id = ?",
            (novel["volumes"][1],),
        )
        packet = build(builder, novel)

        volume_ids = {
            s.source_id for s in rolling(packet) if s.source_id.startswith("volume:")
        }
        assert volume_ids == {f"volume:{novel['volumes'][2]}"}

    def test_draft_chapters_never_become_summaries(
        self, builder: ContextBuilder, novel: dict, db: Database
    ) -> None:
        """草稿章节的摘要不得进上下文（规格最高原则 13：草稿不是事实）。"""
        db.execute(
            "UPDATE chapters SET status = 'drafting' WHERE chapter_number = ?",
            (25,),
        )
        packet = build(builder, novel)

        assert "chapter:25" not in {s.source_id for s in rolling(packet)}
        # 也不该被记成 no_data 缺口：它不是「已提交却缺摘要」。
        assert "chapter:25" not in {
            e.source_id
            for e in packet.source_manifest
            if e.source_type is ContextSourceType.ROLLING_SUMMARY
        }


class TestTierOrdering:
    """层间 9c → 9b → 9a，层内越近越前。"""

    def test_tiers_appear_in_fixed_order(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """三层的相对顺序固定，且同层内的记录连续成块。"""
        packet = build(builder, novel)
        tiers = [tier_of(s.group_priority) for s in rolling(packet)]

        assert tiers, "第 9 类应当有内容"
        # 去重后必须恰好是 9c → 9b → 9a 的子序列，且各层不交错。
        blocks = [tier for index, tier in enumerate(tiers) if index == 0 or tier != tiers[index - 1]]
        assert blocks == ["9c", "9b", "9a"], f"层次交错或次序错误：{tiers}"

    def test_within_each_tier_newer_comes_first(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """层内越近的排越前——与既有的「负章节号」语义一致。

        这同时意味着裁剪（从末尾弹出）会先丢最早的，
        注入顺序与裁剪顺序由同一个 group_priority 表达。
        """
        packet = build(builder, novel)

        chapter_numbers: dict[str, list[int]] = {"9c": [], "9b": []}
        volume_numbers: list[int] = []
        for section in rolling(packet):
            tier = tier_of(section.group_priority)
            if tier == "9a":
                volume_numbers.append(
                    next(
                        number
                        for number, volume_id in novel["volumes"].items()
                        if section.source_id == f"volume:{volume_id}"
                    )
                )
            else:
                chapter_numbers[tier].append(int(section.source_id.split(":")[1]))

        assert chapter_numbers["9c"] == sorted(chapter_numbers["9c"], reverse=True)
        assert chapter_numbers["9b"] == sorted(chapter_numbers["9b"], reverse=True)
        assert volume_numbers == sorted(volume_numbers, reverse=True)

    def test_recent_fulltext_and_summary_never_cover_same_chapter(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """同一章不得既给全文又给摘要——那是重复占预算。"""
        packet = build(builder, novel)
        by_tier: dict[str, set[str]] = {}
        for section in rolling(packet):
            by_tier.setdefault(tier_of(section.group_priority), set()).add(section.source_id)

        assert not (by_tier.get("9c", set()) & by_tier.get("9b", set()))

    def test_each_tier_labels_its_own_kind_in_text(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """每段自带「正文 / 摘要」标记。

        注入顺序是反时序的，模型只能靠文本里的标记判断自己看到的是
        完整一章还是一句概括。分不清会导致把摘要当全文续写。
        """
        packet = build(builder, novel)
        for section in rolling(packet):
            header = section.content.splitlines()[0]
            tier = tier_of(section.group_priority)
            if tier == "9c":
                assert "（正文" in header, header
            elif tier == "9b":
                assert "（摘要）" in header, header

    def test_tier_bases_are_far_enough_apart(self) -> None:
        """层级编号不得串层。

        章号或卷号到达 `_ROLLING_TIER_SPAN` 时，9b 的编号会落进 9c 的区间，
        表现为「摘要比全文更晚被裁」——一种极难追查的错误顺序。
        因此越界要显式报错，而不是 assert（-O 下会被剥掉）。
        """
        assert _ROLLING_TIER_RECENT_FULLTEXT + _ROLLING_TIER_SPAN <= _ROLLING_TIER_CHAPTER_SUMMARY
        assert _ROLLING_TIER_CHAPTER_SUMMARY + _ROLLING_TIER_SPAN <= _ROLLING_TIER_VOLUME_SUMMARY

        # 层内最大可用序号仍在本层内。
        assert (
            tier_of(ContextBuilder._rolling_priority(
                _ROLLING_TIER_CHAPTER_SUMMARY, _ROLLING_TIER_SPAN - 1
            ))
            == "9b"
        )
        with pytest.raises(ContextBuildError, match="超出滚动摘要分层"):
            ContextBuilder._rolling_priority(
                _ROLLING_TIER_CHAPTER_SUMMARY, _ROLLING_TIER_SPAN
            )


class TestTrimOrder:
    """预算收紧时的丢弃次序：9a 最旧 → 9b 最旧 → 9c 最旧。"""

    @staticmethod
    def _budget_dropping_last(packet, count: int) -> int:
        """算出「刚好丢掉末尾 count 段」的预算。

        取 `总量 - 末尾 count 段之和`：此时溢出量等于末尾那段的 token 数，
        `token_count > overflow` 不成立，于是整条丢弃而不是尾部截断——
        这正是要断言的「丢弃次序」路径。
        """
        tail = sum(s.token_count for s in packet.sections[-count:])
        return packet.total_tokens - tail

    def test_oldest_volume_summary_is_dropped_first(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """预算只差一段时，先丢的是 9a 里最旧的那一卷。"""
        full = build(builder, novel)
        tight = build(builder, novel, budget_limit=self._budget_dropping_last(full, 1))

        dropped = {t.source_id for t in tight.truncated_sources if t.dropped_entirely}
        assert dropped == {f"volume:{novel['volumes'][1]}"}, (
            "第一个被丢的必须是最旧的卷摘要"
        )

    def test_drop_sequence_is_oldest_first_across_tiers(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """逐步收紧预算，丢弃次序必须是 9a 全部（旧→新）、再 9b（旧→新）、再 9c。

        这条断言守的是「group_priority 一个数同时表达注入顺序与裁剪顺序」。
        为了「读起来顺」把注入改成时间正序，会让这条断言立刻失败。
        """
        full = build(builder, novel)
        order = [s.source_id for s in rolling(full)]
        # 期望的丢弃次序 = 注入顺序的逆序。
        expected_sequence = list(reversed(order))

        observed: list[str] = []
        for count in range(1, len(rolling(full)) + 1):
            budget = self._budget_dropping_last(full, count)
            packet = build(builder, novel, budget_limit=budget)
            dropped = [
                t.source_id
                for t in packet.truncated_sources
                if t.dropped_entirely
                and t.source_type is ContextSourceType.ROLLING_SUMMARY
            ]
            assert len(dropped) == count, (
                f"预算 {budget} 应当恰好丢掉 {count} 段，实际丢了 {len(dropped)} 段"
            )
            observed = dropped

        assert observed == expected_sequence, (
            "丢弃次序必须是「最旧的先丢」，即注入顺序的逆序。\n"
            f"期望：{expected_sequence}\n实际：{observed}"
        )

    def test_untrimmable_survives_extreme_pressure(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """把预算压到只够不可裁剪项，红线与章节目标必须仍在（规格 11.4）。"""
        full = build(builder, novel)
        untrimmable = [
            s
            for s in full.sections
            if s.source_type
            in (ContextSourceType.REDLINE, ContextSourceType.CHAPTER_GOAL)
        ]
        assert untrimmable, "语料必须含红线与章节目标，否则这条断言是空的"

        packet = build(
            builder, novel,
            budget_limit=sum(s.token_count for s in untrimmable),
        )

        kinds = {s.source_type for s in packet.sections}
        assert ContextSourceType.REDLINE in kinds
        assert ContextSourceType.CHAPTER_GOAL in kinds
        assert not rolling(packet), "预算只够不可裁剪项时，第 9 类应当全部让位"
        assert not (
            {t.source_type for t in packet.truncated_sources}
            & {ContextSourceType.REDLINE, ContextSourceType.CHAPTER_GOAL}
        )

    def test_tail_truncated_section_is_marked_truncated(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """尾部截断的 section 必须把 truncated 置 True 并进 truncated_sources。

        一条摘要被截半是有害的，但本轮不改 PARTIALLY_TRUNCATABLE 的粒度
        （那是契约变更）。至少要让 UI 能显示「这段不完整」。
        """
        full = build(builder, novel)
        last = full.sections[-1]
        # 溢出量小于末段 token 数 → 走尾部截断而不是整条丢弃。
        packet = build(
            builder, novel,
            budget_limit=full.total_tokens - max(1, last.token_count // 2),
        )

        partial = [t for t in packet.truncated_sources if not t.dropped_entirely]
        assert partial, "应当有一段被尾部截断"
        truncated_ids = {t.source_id for t in partial}
        marked = {s.source_id for s in packet.sections if s.truncated}
        assert truncated_ids <= marked, (
            "进了 truncated_sources 的段落必须同时把 section.truncated 置 True，"
            f"否则 UI 无法显示「这段不完整」。缺失：{truncated_ids - marked}"
        )


class TestRenderedReadingOrder:
    """注入文本里前情按时间正序，而 sections 仍从近到远（裁剪次序不动）。

    真实模型长跑第 3 章：前情里第 2 章在前、第 1 章在后，第 1 章正文停在
    「他没有回头」，写手就从那里接着写，把第 2 章整个重演了一遍。
    """

    def test_rendered_rolling_summary_is_chronological(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        packet = build(builder, novel)
        text = packet.render()
        headers = [s.content.splitlines()[0] for s in rolling(packet)]
        positions = [text.index(header) for header in headers]
        # sections 里从近到远，渲染出来恰好反过来。
        assert positions == sorted(positions, reverse=True), headers

    def test_previous_chapter_is_the_last_rolling_block_and_is_marked(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        packet = build(builder, novel)
        text = packet.render()
        previous = f"### 第 {TARGET_CHAPTER - 1} 章"
        assert "本章紧接它的结尾" in text
        marked = [line for line in text.splitlines() if "本章紧接它的结尾" in line]
        assert len(marked) == 1 and marked[0].startswith(previous), marked
        # 它之后不再有别的章节标题：上一章的正文离写作位置最近。
        tail = text[text.index(marked[0]):]
        assert not any(
            line.startswith("### 第 ") for line in tail.splitlines()[1:]
        ), "上一章之后又出现了别的前情段落"

    def test_marker_not_claimed_when_previous_chapter_is_missing(
        self, builder: ContextBuilder
    ) -> None:
        """中间缺章时「紧接」就是假话，不能标。"""
        header = builder._render_recent_chapter(
            {"chapter_number": 5, "title": "t", "content": "正文"}, is_previous=False
        ).splitlines()[0]
        assert header.endswith("（正文）"), header

    def test_sections_order_is_unchanged(self, builder: ContextBuilder, novel: dict) -> None:
        """渲染顺序改了，sections 本身仍是从近到远——裁剪与哈希都依赖它。"""
        numbers = [
            int(s.source_id.split(":")[1])
            for s in rolling(build(builder, novel))
            if tier_of(s.group_priority) == "9c"
        ]
        assert numbers == sorted(numbers, reverse=True)

    def test_truncated_fulltext_keeps_its_header(self, builder: ContextBuilder) -> None:
        """尾部截断保留结尾，但标题在开头：截完要把标题补回去。"""
        from schemas.context import ContextSection

        content = "### 第 7 章 渡口（正文）\n" + "河水很冷。" * 400
        section = ContextSection(
            source_type=ContextSourceType.ROLLING_SUMMARY,
            source_id="chapter:7",
            content=content,
            token_count=builder._estimator.estimate(content),
        )
        kept, tokens = builder._truncate_keeping_header(section, 200)
        assert kept.startswith("### 第 7 章 渡口（正文）（前段已按预算省略）\n"), kept[:60]
        assert kept.endswith("河水很冷。")
        assert 0 < tokens <= 200


class TestRecentCountZero:
    """`recent_chapter_count=0` 只关掉 9c，不关摘要。"""

    def test_zero_disables_fulltext_but_keeps_summaries(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """把最近章节数设为 0 时，9c 为空但 9b、9a 仍注入。

        ctx-1 的行为是整类被标 disabled_by_user、一段都不注入，
        于是「想省点预算别注入两章全文」的用户连前情摘要一起丢了。
        """
        packet = build(builder, novel, recent_chapter_count=0)
        tiers = {tier_of(s.group_priority) for s in rolling(packet)}

        assert "9c" not in tiers, "最近章节数为 0 时不得注入正文"
        assert "9b" in tiers, "摘要不受最近章节数影响"
        assert "9a" in tiers, "卷摘要不受最近章节数影响"

    def test_zero_does_not_mark_whole_type_unavailable(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """有 section 时整类不得标 unavailable，否则 manifest 自相矛盾。

        「整类没注入」与「这里列着注入了的段落」不能同时成立。
        """
        packet = build(builder, novel, recent_chapter_count=0)

        assert rolling(packet), "前提：这一类应当有内容"
        whole_type = [
            e
            for e in packet.source_manifest
            if e.source_type is ContextSourceType.ROLLING_SUMMARY
            and e.source_id is None
        ]
        assert not whole_type, (
            "整类不可用的 manifest 条目（source_id=None）与已注入的段落矛盾："
            f"{[(e.excluded_reason, e.label) for e in whole_type]}"
        )

    def test_no_prior_committed_chapter_reports_no_data(
        self, builder: ContextBuilder, db: Database
    ) -> None:
        """真的什么都没有时，整类记 no_data（这条既有语义保留）。"""
        project_id = make_project(db, title="第一章项目")
        volume_id = make_volume(db, project_id, number=1)
        chapter_id = make_chapter(db, project_id, volume_id, number=1, status="planned")

        packet = builder.build(
            chapter_id=chapter_id, budget_limit=HUGE_BUDGET,
            persist=False, use_cache=False,
        )

        assert not packet.sections_of(ContextSourceType.ROLLING_SUMMARY)
        entries = [
            e
            for e in packet.source_manifest
            if e.source_type is ContextSourceType.ROLLING_SUMMARY
        ]
        assert len(entries) == 1
        assert entries[0].excluded_reason == "no_data"

    def test_zero_with_no_summaries_explains_summaries_are_unaffected(
        self, builder: ContextBuilder, db: Database
    ) -> None:
        """9c 关掉且确实没有摘要时，文案必须说明关掉的只是正文。

        ctx-1 的文案是「未注入前情正文」，用在整类为空的场合会让用户
        以为摘要也是被这个参数关掉的，从而去调错的旋钮。
        """
        project_id = make_project(db, title="无摘要项目")
        volume_id = make_volume(db, project_id, number=1)
        make_chapter(db, project_id, volume_id, number=1,
                     content="第 1 章正文。", status="committed")
        target = make_chapter(db, project_id, volume_id, number=2, status="planned")

        gathered = builder._gather(
            project_id=project_id,
            chapter={
                "chapter_id": target, "project_id": project_id,
                "chapter_number": 2, "title": "第 2 章",
                "chapter_goal": None, "volume_id": volume_id,
            },
            tags=[], recent_chapter_count=0, foreshadow_lookahead=10,
        )

        reason, note = gathered.unavailable[ContextSourceType.ROLLING_SUMMARY]
        assert reason == "disabled_by_user"
        assert "摘要" in note and "不受" in note, (
            f"文案必须说明摘要不受最近章节数影响，实际：{note}"
        )


class TestPacketInvariants:
    """契约不变量：新增三层不得破坏 manifest、预算与分层保障。"""

    @pytest.mark.parametrize("recent_count", [0, 2, 5])
    def test_manifest_covers_every_section_and_explains_every_omission(
        self, builder: ContextBuilder, novel: dict, recent_count: int
    ) -> None:
        """manifest 与 sections、truncated_sources 三者必须对得上。

        - 每个已注入 section 都有一条 injected=True 且 section_index 正确的记录；
        - 每个未注入项都有 excluded_reason（规格 23.1 禁止静默失败）。
        """
        packet = build(builder, novel, recent_chapter_count=recent_count)

        injected = [e for e in packet.source_manifest if e.injected]
        assert len(injected) == len(packet.sections)
        for entry in injected:
            assert entry.section_index is not None
            section = packet.sections[entry.section_index]
            assert section.source_type is entry.source_type
            assert section.source_id == entry.source_id

        for entry in packet.source_manifest:
            if not entry.injected:
                assert entry.excluded_reason is not None, (
                    f"未注入项 {entry.source_type.value}/{entry.source_id} 没有说明原因"
                )

    @pytest.mark.parametrize("divisor", [1, 2, 3, 6])
    def test_total_tokens_equals_sum_and_stays_within_budget(
        self, builder: ContextBuilder, novel: dict, divisor: int
    ) -> None:
        """total_tokens 等于各段之和，且不超预算——含裁剪之后。"""
        full = build(builder, novel)
        packet = build(
            builder, novel,
            budget_limit=max(1, full.total_tokens // divisor),
        )

        assert packet.total_tokens == sum(s.token_count for s in packet.sections)
        assert packet.total_tokens <= packet.budget_limit

    def test_truncated_sources_agree_with_manifest(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """整条丢弃的项在 manifest 里必须是未注入且原因为 budget_exceeded。"""
        full = build(builder, novel)
        packet = build(builder, novel, budget_limit=full.total_tokens // 2)

        assert packet.truncated_sources, "前提：这个预算应当触发裁剪"
        by_id = {
            (e.source_type, e.source_id): e for e in packet.source_manifest
        }
        for item in packet.truncated_sources:
            if not item.dropped_entirely:
                continue
            entry = by_id[(item.source_type, item.source_id)]
            assert entry.injected is False
            assert entry.excluded_reason == "budget_exceeded"

    def test_no_candidate_leaks_into_rolling_summary(
        self, builder: ContextBuilder, novel: dict, db: Database
    ) -> None:
        """candidate 绝不进上下文（规格最高原则 17）。

        第 9 类取的是已提交章节与卷记录，本身不经 `bible_assets`，
        但这条断言要钉住「新增取数路径没有绕开分层过滤」。
        """
        leaked = make_asset(
            db, novel["project_id"],
            asset_type="character", name="待确认角色",
            payload={"role_type": "supporting", "identity": "头脑风暴里随口提的"},
            status="candidate",
        )
        packet = build(builder, novel)

        assert leaked not in {s.source_id for s in packet.sections}
        assert all(s.status in ("canon", "plan") for s in packet.sections)
        assert all(
            e.status in ("canon", "plan", None)
            for e in packet.source_manifest
            if e.injected
        )

    def test_builder_version_records_ctx2(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """packet 必须自报 ctx-2。

        缓存键含 builder_version，所以 ctx-1 时代按旧格式组装的 packet
        不会被当成新格式复用；排查时也能一眼看出是哪一版装的。
        """
        packet = build(builder, novel)
        assert packet.builder_version.startswith("ctx-2/")

    def test_cache_key_isolates_contract_versions(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """契约版本进缓存键——否则旧格式 packet 会被新代码复用。"""
        key = builder._request_key(
            project_id=novel["project_id"],
            chapter_id=novel["chapters"][TARGET_CHAPTER],
            job_id=None, budget_limit=HUGE_BUDGET, agent_id=None,
            tags=[], recent_chapter_count=2, foreshadow_lookahead=10,
        )
        builder_version = builder.builder_version
        assert "ctx-2" in builder_version
        # 换掉版本号必须换出不同的键。
        original = ContextBuilder.builder_version
        try:
            ContextBuilder.builder_version = property(lambda self: "ctx-1/heuristic-1")
            other = builder._request_key(
                project_id=novel["project_id"],
                chapter_id=novel["chapters"][TARGET_CHAPTER],
                job_id=None, budget_limit=HUGE_BUDGET, agent_id=None,
                tags=[], recent_chapter_count=2, foreshadow_lookahead=10,
            )
        finally:
            ContextBuilder.builder_version = original
        assert key != other


class TestChatModeUnchanged:
    """对话模式本轮不动（已知缺口，不静默扩大范围）。"""

    def test_chat_mode_still_excludes_rolling_summary(
        self, builder: ContextBuilder, novel: dict
    ) -> None:
        """`build_for_chat` 仍然不注入第 9 类。

        这是本轮**刻意未处理**的缺口：对话模式看不到任何前情。
        改动它会扩大本轮范围，所以先用断言把现状钉住，
        避免以后误以为对话模式已经修好了。
        """
        packet = builder.build_for_chat(
            project_id=novel["project_id"], budget_limit=HUGE_BUDGET,
            persist=False, use_cache=False,
        )

        assert not packet.sections_of(ContextSourceType.ROLLING_SUMMARY)
        entries = [
            e
            for e in packet.source_manifest
            if e.source_type is ContextSourceType.ROLLING_SUMMARY
        ]
        assert len(entries) == 1
        assert entries[0].injected is False
        assert entries[0].excluded_reason == "no_data"
