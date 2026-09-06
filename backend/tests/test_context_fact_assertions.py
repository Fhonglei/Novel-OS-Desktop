"""事实断言进生成前的上下文（第 5 类角色 Canon 内部）。

## 这一层补的是什么

`fact_assertions` 带 `valid_from_chapter` / `valid_to_chapter`，`FactRepository.
list_effective_assertions()` 是全书范围、无 LIMIT、不受预算裁剪影响的查询——
本项目唯一真正抗长度的事实层。

但在此之前它只有一个读取点：`fact_validation_service`，而那是**草稿生成之后**
的校验（规格 14.4）。后果是模型先瞎写、再被纠：某角色在第 90 章立的誓、
第 150 章断的手都在库里躺着，生成第 280 章时模型看不见，只能等写完由连续性
Agent 报冲突，然后进修订循环。一次本可避免的返工要多花一轮完整的正文生成。

本文件钉住：注入了、按时点过滤、只给出场角色、与角色卡同生共死。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from database.connection import Database
from database.state_manager import FactAssertionInput, StateManager
from schemas.context import ContextSourceType
from services.context_builder import ContextBuilder
from tests.conftest_db import make_asset, make_chapter, make_project, make_test_db, make_volume

#: 目标章。取个偏后的章号，让「第 3 章确立的事实到这里仍然有效」有意义。
TARGET_CHAPTER = 40


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def novel(db: Database) -> dict:
    """两个出场角色、一个不出场角色，各自带断言。

    返回 `{"project_id", "chapter_id", "hero", "ally", "absent"}`。
    """
    project_id = make_project(db, title="事实断言注入测试")
    volume_id = make_volume(db, project_id, number=1, title="第一卷")

    hero = make_asset(
        db, project_id, asset_type="character", name="林烬",
        payload={"identity": "散修", "motivation": "查明师门灭门真相"},
        status="canon", tags=["主角"],
    )
    ally = make_asset(
        db, project_id, asset_type="character", name="姬夜璃",
        payload={"identity": "北境剑修"},
        status="canon", tags=["主角"],
    )
    # 不在本章 cast 里：它的断言绝不该出现在本次上下文里。
    absent = make_asset(
        db, project_id, asset_type="character", name="沈无咎",
        payload={"identity": "宗门长老"},
        status="canon", tags=["反派"],
    )

    chapter_id = make_chapter(
        db, project_id, volume_id, number=TARGET_CHAPTER, content="", status="planned",
    )
    db.execute(
        "UPDATE chapters SET chapter_goal = ? WHERE chapter_id = ?",
        ("第 40 章要让主角抵达归墟门前。", chapter_id),
    )

    return {
        "project_id": project_id,
        "chapter_id": chapter_id,
        "volume_id": volume_id,
        "hero": hero,
        "ally": ally,
        "absent": absent,
    }


def _commit_with_assertions(
    db: Database,
    project_id: str,
    volume_id: str,
    *,
    chapter_number: int,
    assertions: list[FactAssertionInput],
) -> str:
    """提交一章并随之写入断言，返回 chapter_id。

    经 `StateManager.commit_chapter()` 而不是直接 INSERT：State Manager 是唯一
    Canon 写入口（最高原则 11），而「同一 (entity, attribute) 的旧断言在本章
    失效」这条逻辑也在那里。手写 INSERT 会绕过它，于是测试验的是一份生产里
    不存在的数据形状——尤其是时间旅行查询依赖的「任一时刻每个属性只有一条
    有效断言」会被破坏。

    `schedule_postcommit=False`：本文件不测闭环，排一堆任务只是噪音。
    """
    chapter_id = make_chapter(
        db, project_id, volume_id,
        number=chapter_number, content=f"第 {chapter_number} 章正文。" * 20,
        status="awaiting_confirm",
    )
    StateManager(db).commit_chapter(
        chapter_id,
        content=f"第 {chapter_number} 章正文。" * 20,
        confirmed_by="user",
        fact_assertions=assertions,
        schedule_postcommit=False,
    )
    return chapter_id


def _character_sections(packet) -> dict[str, str]:
    """按 source_id 取角色卡正文。"""
    return {
        section.source_id: section.content
        for section in packet.sections
        if section.source_type == ContextSourceType.CHARACTER_CANON
    }


def _build(db: Database, novel: dict, **kwargs):
    """按目标章组装。

    默认传 `tags=["主角"]`：cast 由标签解析（`_resolve_cast`），不给标签会退化成
    「取全部 canon 角色」，那样 `absent` 也会进 cast，作用域相关的断言就失去意义。
    """
    builder = ContextBuilder(db)
    params = {
        "chapter_id": novel["chapter_id"],
        "tags": ["主角"],
        "budget_limit": 200_000,
        "persist": False,
        "use_cache": False,
    }
    params.update(kwargs)
    return builder.build(**params)


class TestInjection:
    """断言进得去，且带时间标记。"""

    def test_assertion_appears_in_character_card(self, db: Database, novel: dict) -> None:
        volume_id = novel["volume_id"]
        _commit_with_assertions(
            db, novel["project_id"], volume_id,
            chapter_number=3,
            assertions=[
                FactAssertionInput(
                    entity_id=novel["hero"], attribute="修为",
                    value="炼气三层", valid_from_chapter=3,
                ),
            ],
        )

        cards = _character_sections(_build(db, novel))
        assert novel["hero"] in cards, "主角必须在 cast 里"
        card = cards[novel["hero"]]
        assert "已确立事实" in card
        assert "修为：炼气三层" in card
        # 生效章号是必要的：模型要判断「现在提到它」是否符合时间线，
        # 只给属性和值会让第 3 章确立的和第 200 章确立的看起来一样新。
        assert "第 3 章起" in card

    def test_multiple_entities_get_their_own_facts(self, db: Database, novel: dict) -> None:
        """断言必须落在正确的角色卡上，不能串。"""
        volume_id = novel["volume_id"]
        _commit_with_assertions(
            db, novel["project_id"], volume_id,
            chapter_number=3,
            assertions=[
                FactAssertionInput(
                    entity_id=novel["hero"], attribute="修为",
                    value="炼气三层", valid_from_chapter=3,
                ),
                FactAssertionInput(
                    entity_id=novel["ally"], attribute="所在地",
                    value="北境驿站", valid_from_chapter=3,
                ),
            ],
        )

        cards = _character_sections(_build(db, novel))
        assert "修为：炼气三层" in cards[novel["hero"]]
        assert "所在地" not in cards[novel["hero"]]
        assert "所在地：北境驿站" in cards[novel["ally"]]
        assert "修为" not in cards[novel["ally"]]

    def test_no_assertions_means_no_section(self, db: Database, novel: dict) -> None:
        """一条断言都没有时不该出现空标题。

        空的「已确立事实：」会让模型以为这个角色被明确声明为「没有任何已确立
        事实」，而真实情况只是还没提取过。
        """
        cards = _character_sections(_build(db, novel))
        assert cards, "应当有角色卡"
        assert all("已确立事实" not in card for card in cards.values())


class TestTimeTravel:
    """按本章时点过滤，这是断言层的核心语义。"""

    def test_superseded_assertion_is_not_injected(self, db: Database, novel: dict) -> None:
        """被取代的旧断言不注入，只给当前有效的那条。

        同一 (entity, attribute) 的旧断言在新断言生效时被 `commit_chapter`
        关闭（写 `valid_to_chapter`）。两条都注入会让模型同时读到
        「炼气三层」和「筑基初期」，那比不给更坏。
        """
        volume_id = novel["volume_id"]
        _commit_with_assertions(
            db, novel["project_id"], volume_id, chapter_number=3,
            assertions=[FactAssertionInput(
                entity_id=novel["hero"], attribute="修为",
                value="炼气三层", valid_from_chapter=3,
            )],
        )
        _commit_with_assertions(
            db, novel["project_id"], volume_id, chapter_number=20,
            assertions=[FactAssertionInput(
                entity_id=novel["hero"], attribute="修为",
                value="筑基初期", valid_from_chapter=20,
            )],
        )

        card = _character_sections(_build(db, novel))[novel["hero"]]
        assert "筑基初期" in card
        assert "炼气三层" not in card, "被取代的旧断言不该注入"

    def test_future_assertion_is_not_injected(self, db: Database, novel: dict) -> None:
        """生效章号晚于本章的断言不注入。

        写第 40 章时不该看到第 50 章才确立的事实——那是剧透，而且会让模型
        把还没发生的事当成既定前提。
        """
        volume_id = novel["volume_id"]
        _commit_with_assertions(
            db, novel["project_id"], volume_id, chapter_number=50,
            assertions=[FactAssertionInput(
                entity_id=novel["hero"], attribute="血脉",
                value="真龙后裔", valid_from_chapter=50,
            )],
        )

        card = _character_sections(_build(db, novel))[novel["hero"]]
        assert "真龙后裔" not in card, f"第 50 章的事实不该出现在第 40 章：{card}"


class TestScoping:
    """只给出场角色，这是它能撑住百万字的关键。"""

    def test_absent_character_facts_are_not_injected(self, db: Database, novel: dict) -> None:
        """不出场角色的断言不注入。

        全书断言可能上千条。全注入会挤掉别的来源，而且注入量会随书长线性增长——
        那正是这一层要避免的问题。
        """
        volume_id = novel["volume_id"]
        _commit_with_assertions(
            db, novel["project_id"], volume_id, chapter_number=3,
            assertions=[FactAssertionInput(
                entity_id=novel["absent"], attribute="所在地",
                value="宗门禁地", valid_from_chapter=3,
            )],
        )

        packet = _build(db, novel)
        assert novel["absent"] not in _character_sections(packet)
        assert "宗门禁地" not in packet.render(), "不出场角色的事实不该进上下文"

    def test_per_entity_cap_is_enforced(self, db: Database, novel: dict) -> None:
        """单角色断言条数有上限，防止主角把角色卡撑爆。"""
        volume_id = novel["volume_id"]
        # 20 个不同属性，都在第 3 章生效，都仍然有效。
        _commit_with_assertions(
            db, novel["project_id"], volume_id, chapter_number=3,
            assertions=[
                FactAssertionInput(
                    entity_id=novel["hero"], attribute=f"属性{index:02d}",
                    value=f"值{index:02d}", valid_from_chapter=3,
                )
                for index in range(20)
            ],
        )

        card = _character_sections(_build(db, novel))[novel["hero"]]
        injected = sum(1 for line in card.splitlines() if "：值" in line)
        assert injected == ContextBuilder._ASSERTIONS_PER_ENTITY, (
            f"应当只注入 {ContextBuilder._ASSERTIONS_PER_ENTITY} 条，实际 {injected}"
        )


class TestTrimming:
    """断言与角色卡同生共死。"""

    def test_assertions_are_dropped_with_the_character_card(
        self, db: Database, novel: dict
    ) -> None:
        """预算紧张时角色卡被整条丢弃，断言不会单独留下。

        这是把断言放进第 5 类内部而不是新增一类的理由：分开成一类会让预算紧张时
        出现「事实还在、角色卡被裁了」——那时模型读到一串不知道属于谁的属性值。
        """
        volume_id = novel["volume_id"]
        _commit_with_assertions(
            db, novel["project_id"], volume_id, chapter_number=3,
            assertions=[FactAssertionInput(
                entity_id=novel["ally"], attribute="所在地",
                value="北境驿站", valid_from_chapter=3,
            )],
        )

        # 给一个只够装不可裁剪项（红线缺失，所以只有章节目标）加一点余量的预算。
        packet = _build(db, novel, budget_limit=120)
        rendered = packet.render()
        # ally 的卡如果被裁掉，它的断言也必须一起消失。
        if novel["ally"] not in _character_sections(packet):
            assert "北境驿站" not in rendered, "角色卡被裁了，它的事实不该还在"
