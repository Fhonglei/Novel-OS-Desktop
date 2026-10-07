"""第 10 类来源：语义检索补充（规格 11.2 第 10 项）。

## 这一类补的是什么

前 9 类靠**标签**与**结构关系**取数：标签命中、出场角色、到期伏笔、最近 N 章。
凡是没被标签命中、又不在最近几章里的东西，前 9 类一律取不到 —— 比如第 12 章
埋的一个设定，到第 80 章突然又相关了，而当初没人给它打上「这一章会用到」
的标签。那正是长篇最容易崩的地方。

## 这一组守的五件事

1. **知识库切块永不进小说上下文。** `knowledge_documents` 与 `bible_assets`
   是两张独立的表，这正是最高原则 17 那道闸门。知识库装的是别人的小说与参考
   资料，注进写作提示等于让模型拿着别人的原文往下写。
2. **内容从 SQLite 回读，不用索引里的文本**（原则 14）。索引里可能是几个月前
   的旧版本，分层也可能已经从 canon 改成 candidate —— 直接用索引里的文本
   就是注入未确认内容（违反原则 13），而且完全静默。
3. **非 canon 一律不注入。** 这一类是系统自己挑的，没有任何人工确认环节
   兜得住它。plan 与 candidate 都挡在外面。
4. **前 9 类已注入的不再注一遍。** 同一张角色卡出现两次不只是浪费预算，
   它会让模型以为这条设定被强调了。
5. **失败降级，绝不阻断。** 向量库坏了只让这一类不可用，不影响出章。

## 为什么这些必须是测试而不是 code review

这一类的错误形态是「静默注入了不该注入的东西」：多注一条 candidate 设定，
生成照样成功、packet 照样合法，只是几十章之后设定开始自相矛盾。
到那时已经无法回溯是哪一次注入引入的。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from database.connection import Database
from database.state_manager import StateManager
from schemas.context import ContextSourceType
from services.context_builder import ContextBuilder
from tests.conftest_db import (
    make_asset,
    make_chapter,
    make_project,
    make_test_db,
    make_volume,
)

HUGE_BUDGET = 500_000
TARGET_CHAPTER = 30


@dataclass
class FakeHit:
    """`VectorHit` 的替身。只带这一类真正读的四个字段。"""

    source_type: str
    source_id: str
    distance: float = 0.1
    text: str = "索引里的旧文本"


class FakeIndex:
    """按脚本返回命中的假索引。

    不用真 Chroma：这一组验的是**筛选与回读**逻辑，而真索引会把断言变成
    「embedding 把这条排在第几」——那取决于模型，不取决于我们的代码。
    """

    def __init__(self, hits: list[FakeHit] | None = None) -> None:
        self.hits = hits or []
        self.queries: list[str] = []

    def search(self, *, project_id: str, query: str, limit: int = 5, **_: Any):
        self.queries.append(query)
        return self.hits[:limit]


class ExplodingIndex:
    """检索一定抛异常。用来验降级。"""

    def search(self, **_: Any):
        raise RuntimeError("chroma 挂了")


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path, "context_semantic.db")
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
def novel(db: Database) -> dict:
    """一本有前情的小说：第 1 章已提交并有摘要，第 30 章待写。

    第 30 章要有章节目标：没有目标就没有检索词，这一类会直接以 `no_data`
    退出，那样所有断言都测不到真正的筛选逻辑。
    """
    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    early = make_chapter(
        db, project_id, volume_id, number=1,
        content="林烬在书院里第一次拔剑。", status="committed",
    )
    target = make_chapter(db, project_id, volume_id, number=TARGET_CHAPTER, status="planned")
    db.execute(
        "UPDATE chapters SET chapter_goal = ? WHERE chapter_id = ?",
        ("第 30 章要让林烬回到书院旧址。", target),
    )
    from utils.summary_evidence import text_hash
    StateManager(db).save_chapter_summary(
        early, "林烬在书院里第一次拔剑，云长老默许。",
        evidence=[{"quote": "林烬在书院里第一次拔剑。"}],
        source_content_hash=text_hash("林烬在书院里第一次拔剑。"),
    )
    return {"project_id": project_id, "early": early, "target": target}


def build(db: Database, novel: dict, index: Any, **kwargs):
    """按第 30 章组装。默认给足预算、不落库、不走缓存。"""
    builder = ContextBuilder(db, vector_index=index)
    params: dict[str, Any] = {
        "chapter_id": novel["target"],
        "budget_limit": HUGE_BUDGET,
        "persist": False,
        "use_cache": False,
    }
    params.update(kwargs)
    return builder.build(**params)


def semantic(packet) -> list:
    return packet.sections_of(ContextSourceType.SEMANTIC_SEARCH)


def reason_of(packet) -> str | None:
    """manifest 里这一类的未注入原因。"""
    for entry in packet.source_manifest:
        if entry.source_type == ContextSourceType.SEMANTIC_SEARCH and not entry.injected:
            return entry.excluded_reason
    return None


class TestKnowledgeChunksNeverEnter:
    """最高原则 17：知识库切块永不进小说上下文。

    这一条是安全约束不是质量取舍，所以单独一个类，且断言写死在「一条都没有」。
    """

    def test_knowledge_chunk_hit_is_dropped(self, db: Database, novel: dict) -> None:
        index = FakeIndex([FakeHit("knowledge_chunk", "chunk-1", distance=0.01)])

        packet = build(db, novel, index)

        # 距离 0.01 —— 它是最相关的那一条，照样不进。
        assert semantic(packet) == []

    def test_chunk_is_not_counted_as_a_stale_hit(
        self, db: Database, novel: dict
    ) -> None:
        """切块要走**显式那道闸门**，不能靠回读失败兜住。

        这条是为了钉住闸门本身。把 `source_type == "knowledge_chunk"` 那行
        改坏，切块照样不会注入 —— 因为 `_render_semantic_hit` 对认不出的
        来源返回 None，于是它从「滞后命中」那条路掉出去。也就是说光断言
        「没注入」根本测不到闸门在不在。

        两条路的可观察差别在**给用户的话**上：滞后命中会说「有 N 条命中已经
        不该注入，重建一次索引可以清掉」。而切块本来就该待在索引里，那句话是
        错的建议。所以断言写在原因文案上 —— 它同时是闸门存在的证据。
        """
        index = FakeIndex([FakeHit("knowledge_chunk", "chunk-1", distance=0.01)])

        packet = build(db, novel, index)

        reason_text = next(
            entry.excluded_detail
            for entry in packet.source_manifest
            if entry.source_type == ContextSourceType.SEMANTIC_SEARCH
            and not entry.injected
        )
        assert "重建" not in (reason_text or "")

    def test_chunk_does_not_consume_a_slot(self, db: Database, novel: dict) -> None:
        """切块不占额度：被挡掉之后后面的真命中要能补上来。

        写成测试是因为「先取 N 条再过滤」与「过滤到 N 条」差别很大：
        前者会让一个装满切块的索引把这一类挤成空的。
        """
        # 用 location：前 9 类不自动拉地点。角色会被第 5 类全量拉进来
        # （无标签时 `_resolve_cast` 取全部 canon 角色），于是被去重挡住 ——
        # 那样测的就不是「切块占不占额度」了。
        asset_id = make_asset(
            db, novel["project_id"], asset_type="location", name="书院旧址",
            payload={"summary": "书院在城东三十里，早已废弃。"}, status="canon",
        )
        index = FakeIndex([
            FakeHit("knowledge_chunk", "chunk-1", distance=0.01),
            FakeHit("knowledge_chunk", "chunk-2", distance=0.02),
            FakeHit("bible_asset", asset_id, distance=0.2),
        ])

        packet = build(db, novel, index)

        assert [s.source_id for s in semantic(packet)] == [asset_id]


class TestOnlyCanonIsInjected:
    """非 canon 一律挡在外面（原则 13、规格 10.1）。"""

    @pytest.mark.parametrize("status", ["candidate", "plan"])
    def test_non_canon_asset_is_not_injected(
        self, db: Database, novel: dict, status: str
    ) -> None:
        """索引里有、但当前分层不是 canon —— 不注入。

        这种状态是正常的：资产可能在索引之后被改回 candidate，而向量还在
        （原则 14 允许索引滞后）。用索引里的文本就等于注入未确认内容。
        """
        asset_id = make_asset(
            db, novel["project_id"], name="未定的设定",
            payload={"summary": "还没定。"}, status=status,
        )
        index = FakeIndex([FakeHit("bible_asset", asset_id)])

        packet = build(db, novel, index)

        assert semantic(packet) == []

    def test_disabled_lorebook_is_not_injected(self, db: Database, novel: dict) -> None:
        """停用的 Lorebook 条目不能从语义这条路绕进来。

        它本来就不注入上下文；从这条路进来等于绕过用户的停用动作。
        """
        entry_id = StateManager(db).create_lorebook_entry(
            project_id=novel["project_id"], title="废弃设定", content="先不用。",
            enabled=False,
        )
        index = FakeIndex([FakeHit("lorebook", entry_id)])

        packet = build(db, novel, index)

        assert semantic(packet) == []

    def test_enabled_lorebook_is_injected(self, db: Database, novel: dict) -> None:
        entry_id = StateManager(db).create_lorebook_entry(
            project_id=novel["project_id"], title="书院规矩", content="入夜不得出院。",
        )
        index = FakeIndex([FakeHit("lorebook", entry_id)])

        packet = build(db, novel, index)

        assert [s.source_id for s in semantic(packet)] == [entry_id]
        assert "入夜不得出院" in semantic(packet)[0].content

    def test_vanished_source_is_skipped_and_explained(
        self, db: Database, novel: dict
    ) -> None:
        """索引里有、SQLite 里已经没了 —— 跳过并在 manifest 里说清。

        这正是「向量库只是可重建索引」的日常形态。静默跳过会让用户看不出
        自己的索引已经陈旧到该重建了。
        """
        index = FakeIndex([FakeHit("bible_asset", "早就删了的 id")])

        packet = build(db, novel, index)

        assert semantic(packet) == []
        assert reason_of(packet) == "no_data"


class TestNoDoubleInjection:
    """前 9 类已经注入的，第 10 类不再注一遍。"""

    def test_already_injected_asset_is_not_repeated(
        self, db: Database, novel: dict
    ) -> None:
        """canon 角色已由第 5 类注入，语义命中同一条时跳过。

        重复注入不只是浪费预算：同一条设定出现两次会让模型以为它被强调了。
        """
        asset_id = make_asset(
            db, novel["project_id"], asset_type="character", name="林烬",
            payload={"summary": "主角。"}, status="canon",
        )
        index = FakeIndex([FakeHit("bible_asset", asset_id)])

        packet = build(db, novel, index)

        # 第 5 类里在，第 10 类里不在。
        assert any(
            s.source_id == asset_id
            for s in packet.sections_of(ContextSourceType.CHARACTER_CANON)
        )
        assert semantic(packet) == []

    def test_recent_chapter_summary_is_not_repeated(
        self, db: Database, novel: dict
    ) -> None:
        """第 9 类已注入的章节摘要不重复。

        两边的 id 口径本来就是分叉的：第 9 类用 `chapter:{章号}`，
        而 `summary` 命中给的是 chapter_id。所以去重靠的是额外算出来的
        去重键，不是「id 恰好相同」——这条锁住的就是那个键。
        """
        index = FakeIndex([FakeHit("summary", novel["early"])])

        packet = build(db, novel, index)

        # 第 9 类里在（口径是章号）。
        assert any(
            section.source_id == "chapter:1"
            for section in packet.sections_of(ContextSourceType.ROLLING_SUMMARY)
        )
        assert semantic(packet) == []


class TestDegradesNeverBlocks:
    """失败只让这一类不可用，绝不阻断出章。"""

    def test_search_failure_still_produces_a_packet(
        self, db: Database, novel: dict
    ) -> None:
        packet = build(db, novel, ExplodingIndex())

        # 前 9 类照常在位。
        assert packet.sections_of(ContextSourceType.CHAPTER_GOAL)
        assert semantic(packet) == []
        assert reason_of(packet) == "not_configured"

    def test_no_index_keeps_slot_unavailable(self, db: Database, novel: dict) -> None:
        """不传索引句柄时这一类不可用，且原因不是「暂缓」。

        四处只有 db 的构造点走的就是这条路。原因写成 `not_configured`
        而不是 `deferred_phase`：功能已经实现了，是这条路径没接线 ——
        两者对用户的下一步完全不同。
        """
        packet = build(db, novel, None)

        assert semantic(packet) == []
        assert reason_of(packet) == "not_configured"

    def test_no_query_text_says_what_to_do(self, db: Database) -> None:
        """既没目标也没标签时说清「先写一句本章目标」。

        这一类的检索词来自目标与标签。两者都空时它无从检索，而那不是错误，
        是用户还没写目标 —— 所以要给下一步，不是报错。
        """
        project_id = make_project(db)
        volume_id = make_volume(db, project_id)
        target = make_chapter(db, project_id, volume_id, number=1, status="planned")
        index = FakeIndex([FakeHit("bible_asset", "任何 id")])

        packet = build(
            db, {"project_id": project_id, "target": target}, index,
        )

        assert semantic(packet) == []
        assert reason_of(packet) == "no_data"
        # 一次检索都不该发出去。
        assert index.queries == []


class TestSupplementNotSubstitute:
    """规格 11.2 末句：语义检索只是补充，绝不能替代标签与 Canon。"""

    def _locations(self, db: Database, project_id: str, count: int) -> list[str]:
        return [
            make_asset(
                db, project_id, asset_type="location", name=f"地点{index}",
                payload={"summary": f"第 {index} 个地点。"}, status="canon",
            )
            for index in range(count)
        ]

    def test_hit_count_is_capped(self, db: Database, novel: dict) -> None:
        """最多补 5 条。

        上限不是性能考虑：不设上限时，一个查询词宽泛的章节会让这一类挤满
        预算余量，把「补充」变成主体 —— 而它挑出来的东西没有任何人工确认过。
        """
        ids = self._locations(db, novel["project_id"], 12)
        index = FakeIndex([FakeHit("bible_asset", asset_id) for asset_id in ids])

        packet = build(db, novel, index)

        assert len(semantic(packet)) == 5

    def test_far_hits_are_dropped(self, db: Database, novel: dict) -> None:
        """距离超阈值的不注入。

        向量检索永远给得出答案，它不会说「没有相关的」。没有阈值时，一个与
        本作无关的查询词照样返回「最近的」几条，而那几条会以「系统认为相关的
        前情」身份进 prompt —— 比不注入更坏。
        """
        ids = self._locations(db, novel["project_id"], 2)
        index = FakeIndex([
            FakeHit("bible_asset", ids[0], distance=0.2),
            FakeHit("bible_asset", ids[1], distance=0.95),
        ])

        packet = build(db, novel, index)

        assert [s.source_id for s in semantic(packet)] == [ids[0]]

    def test_chapter_content_hits_are_not_injected(
        self, db: Database, novel: dict
    ) -> None:
        """整章正文这一档刻意不接。

        一章三千字会一口吃掉预算余量，而第 9 类已经给了「最近 N 章原文尾部」，
        远处章节则由 `summary` 那一档用几十分之一的预算表达同一件事。
        """
        index = FakeIndex([FakeHit("chapter", novel["early"])])

        packet = build(db, novel, index)

        assert semantic(packet) == []

    def test_slot_is_last_in_order(self, db: Database, novel: dict) -> None:
        """注入顺序上它在最后一位（规格 11.2 第 10 项）。

        顺序决定裁剪次序：裁剪从后往前，所以「仅在预算有余时」是靠位置
        实现的，不靠额外的预算判断。
        """
        ids = self._locations(db, novel["project_id"], 1)
        index = FakeIndex([FakeHit("bible_asset", ids[0])])

        packet = build(db, novel, index)

        kinds = [section.source_type for section in packet.sections]
        assert kinds[-1] == ContextSourceType.SEMANTIC_SEARCH

    def test_dropped_first_when_budget_is_tight(
        self, db: Database, novel: dict
    ) -> None:
        """预算不够时它第一个被丢，而红线与章节目标留着。"""
        ids = self._locations(db, novel["project_id"], 3)
        index = FakeIndex([FakeHit("bible_asset", asset_id) for asset_id in ids])
        make_asset(
            db, novel["project_id"], asset_type="redline", name="不得提前暴露血脉",
            payload={"statement": "不得在第 50 章前说出主角真实血脉。", "scope": "global"},
            status="canon",
        )

        baseline = build(db, novel, FakeIndex([]))
        complete = build(db, novel, index)
        first_hit = semantic(complete)[0]
        # 预算随真实高优先级内容计算；移除自由摘要后旧的120预算已能容纳一整条命中。
        # 临界值少1 token时，语义补充应全部让位，前九类的内容保持完整。
        packet = build(db, novel, index, budget_limit=baseline.total_tokens + first_hit.token_count - 1)

        assert semantic(packet) == []
        assert packet.sections_of(ContextSourceType.REDLINE)
        assert packet.sections_of(ContextSourceType.CHAPTER_GOAL)
        assert [(s.source_type, s.source_id, s.content) for s in packet.sections] == [
            (s.source_type, s.source_id, s.content) for s in baseline.sections
        ]
        assert {item.source_id for item in packet.truncated_sources} == set(ids)
        assert all(item.dropped_entirely for item in packet.truncated_sources)

        # 再多1 token，恰好保留最相关的完整一条，不能把次要来源挤进来或裁掉高优先级。
        just_fits = build(db, novel, index, budget_limit=baseline.total_tokens + first_hit.token_count)
        assert [s.source_id for s in semantic(just_fits)] == [first_hit.source_id]
        assert semantic(just_fits)[0].content == first_hit.content
        assert [(s.source_type, s.source_id, s.content) for s in just_fits.sections if s.source_type is not ContextSourceType.SEMANTIC_SEARCH] == [
            (s.source_type, s.source_id, s.content) for s in baseline.sections
        ]


class TestQueryComposition:
    """检索词用什么拼。"""

    def test_query_uses_goal_and_title_not_previous_prose(
        self, db: Database, novel: dict
    ) -> None:
        """用本章目标，不用上一章正文。

        目标写的是「这一章要发生什么」，那才是「哪些旧设定现在相关」的判据。
        用上一章正文会把检索拉向刚写过的内容 —— 而那些内容已经由第 9 类
        注进去了，再检索一遍只会拿回同样的东西。
        """
        index = FakeIndex([])

        build(db, novel, index)

        assert len(index.queries) == 1
        query = index.queries[0]
        assert "书院旧址" in query
        # 上一章正文不该出现在检索词里。
        assert "第一次拔剑" not in query

    def test_cast_names_are_included(self, db: Database, novel: dict) -> None:
        """出场角色名要进检索词：目标里常常只写「他」。"""
        make_asset(
            db, novel["project_id"], asset_type="character", name="云长老",
            payload={"summary": "书院长老。"}, status="canon",
        )
        index = FakeIndex([])

        build(db, novel, index)

        assert "云长老" in index.queries[0]
