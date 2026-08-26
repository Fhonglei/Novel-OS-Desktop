"""规格 24.3 的受控 30 章测试小说 fixture。

规格 24.3 要求「用一部至少 30 章的测试小说验证」十七项。在此之前所有后端测试
都是单章或少数章的定向场景，没有一部连贯的多章语料，因此 24.3 的多数项只能
记为 `NOT_RUN` / `PARTIAL`。本模块提供那部小说。

## 三条硬性纪律

1. **不调用任何模型。** 正文由确定性模板拼装，与 Provider、embedding、网络无关。
   本 fixture 只能用于验证**结构性与事实一致性**能力；它不能、也不打算证明
   任何真实模型的文学质量（规格 24.3 第 1、7 项的文学部分仍需人工验收）。
2. **只经 StateManager 写正式数据。** 章节正文与 Canon 走
   `StateManager.commit_chapter()`；`bible_assets` 走 `StateManager.create_asset()`。
   本模块不新开任何绕过 State Manager 的写路径（最高原则 11）。
3. **完全确定性。** 不用随机数、不读系统时间做分支、不依赖字典遍历顺序。
   同一次调用两次构建出的语料逐字节相同，因此断言可以精确到「第几章、哪个实体」。

## 缺陷样本是标注过的，不是「有输出就算通过」

`EXPECTED_DEFECTS` 逐条写明每个缺陷样本的类型、所在章、涉及实体与**预期检出结果**；
`CLEAN_SAMPLES` 写明必须**不**被检出的正确样本。据此断言的是「按预期检出」与
「按预期不误报」，而不是「有 Finding 就算检出成功」。

## 结构

- 3 卷、30 章，章号 1..30 连续；
- 每章正文字数受控：多数章落在 `chapter_word_tolerance` 内，另有刻意超长、
  偏短与严重偏短的章，用于验证字数判定四档；
- 角色含存活、已死亡（带 `exit_chapter`）、知识边界受限者与一组同人异名；
- 资产含伏笔（逾期未回收 / 未来待回收 / 已回收 / 已放弃）、叙事线
  （停滞 / 活跃 / 暂停）、红线、物品、地点。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from database.connection import Database
from database.state_manager import (
    FactAssertionInput,
    StateManager,
    TruthEventInput,
    count_chinese_words,
)
from tests.conftest_db import make_test_db

#: 卷 → 章号区间（含端点）。3 卷 30 章。
VOLUME_LAYOUT: tuple[tuple[int, str, int, int], ...] = (
    (1, "第一卷·黑风谷", 1, 10),
    (2, "第二卷·青岚城", 11, 20),
    (3, "第三卷·归墟", 21, 30),
)

TOTAL_CHAPTERS = 30

#: 创作参数。目标 3000 字、容差 ±20% → 允许区间 [2400, 3600]。
CHAPTER_TARGET_WORDS = 3000
CHAPTER_WORD_TOLERANCE = 0.20

#: 字数异常章：章号 → (预期判定, 目标字数)。其余章都落在容差内。
#: 覆盖 `build_word_count_report` 的四档判定（规格 29.3）。
WORD_COUNT_OUTLIERS: dict[int, tuple[str, int]] = {
    7: ("too_long", 4200),        # 高于上限 3600
    13: ("too_short", 2000),      # 低于下限 2400，但不到「一半」那么少
    22: ("severely_short", 1200), # 低于目标一半（1500），规格判 blocker
}

#: 主角。知识边界与大部分事实链挂在他身上。
PROTAGONIST = "林烬"
#: 第 12 章死亡的角色，用于「死人复活」样本。
DEAD_CHARACTER = "陆昭"

#: 同人异名样本：同一个人被登记成两个独立 canon 角色资产，
#: 且「沈老」既是 A 的别名又是 B 的正名 —— 这是可确定性检出的命名冲突。
ALIAS_PRIMARY_NAME = "沈重楼"
ALIAS_PRIMARY_ALIASES = ("沈老", "重楼先生")
ALIAS_DUPLICATE_NAME = "沈老"

#: 命名正确样本：两个真正不同的角色，正名与别名互不重叠。
DISTINCT_NAME_A = "云绮"
DISTINCT_NAME_B = "裴渊"


@dataclass(frozen=True)
class DefectSample:
    """一个标注过的缺陷样本。

    `detector` 是**预期检出它的机制**，`expected` 是预期结论。
    断言必须按这两个字段核对，而不是「有任意输出即通过」。
    """

    key: str
    #: 24.3 清单里的项号。
    spec_item: int
    detector: str
    chapter_number: int
    description: str
    #: 预期检出的冲突类型（`fact_conflicts.conflict_type`）或告警标识。
    expected: str


@dataclass(frozen=True)
class CleanSample:
    """必须**不**被检出的正确样本，用于验证不误报。"""

    key: str
    spec_item: int
    detector: str
    chapter_number: int
    description: str


@dataclass
class Novel30:
    """构建好的 30 章语料句柄。"""

    db: Database
    project_id: str
    #: 卷号 → volume_id。
    volumes: dict[int, str] = field(default_factory=dict)
    #: 章号 → chapter_id。
    chapters: dict[int, str] = field(default_factory=dict)
    #: 章号 → 正文。
    prose: dict[int, str] = field(default_factory=dict)
    #: 逻辑名 → asset_id。
    assets: dict[str, str] = field(default_factory=dict)

    def chapter_id(self, number: int) -> str:
        return self.chapters[number]

    def asset_id(self, key: str) -> str:
        return self.assets[key]

    def word_count(self, number: int) -> int:
        return count_chinese_words(self.prose[number])


# ---------------------------------------------------------------------------
# 缺陷样本与正确样本清单（断言依据）
# ---------------------------------------------------------------------------

EXPECTED_DEFECTS: tuple[DefectSample, ...] = (
    DefectSample(
        key="dead_revived",
        spec_item=2,
        detector="fact_validation",
        chapter_number=18,
        description=f"{DEAD_CHARACTER} 在第 12 章死亡，第 18 章却被写成重新存活且无复活因果链。",
        expected="dead_revived",
    ),
    DefectSample(
        key="item_lost_but_used",
        spec_item=2,
        detector="fact_validation",
        chapter_number=19,
        description="玄印在第 14 章已失去，第 19 章却被直接再次持有，且谓词不含「找回」。",
        expected="item_lost_but_used",
    ),
    DefectSample(
        key="character_in_two_places",
        spec_item=2,
        detector="fact_validation",
        chapter_number=20,
        description=f"{PROTAGONIST} 在时间点 20 已确认位于青岚城，同一时间点又移动到归墟。",
        expected="character_in_two_places",
    ),
    DefectSample(
        key="knows_forbidden_info",
        spec_item=3,
        detector="fact_validation",
        chapter_number=17,
        description=f"{PROTAGONIST} 对「归墟真相」的知识状态是未知，第 17 章却无来源地知晓。",
        expected="knows_forbidden_info",
    ),
    DefectSample(
        key="oath_or_redline_violated",
        spec_item=8,
        detector="fact_validation",
        chapter_number=25,
        description="第 25 章的背誓事件与已确认誓约值冲突。",
        expected="oath_or_redline_violated",
    ),
    DefectSample(
        key="overdue_foreshadow",
        spec_item=4,
        detector="list_due_foreshadows",
        chapter_number=8,
        description="「黑焰印记」预期第 8 章回收，至第 30 章仍未回收，必须出现在到期提醒中。",
        expected="due",
    ),
    DefectSample(
        key="stalled_narrative_line",
        spec_item=6,
        detector="narrative_line_stall",
        chapter_number=6,
        description="叙事线「宗门清算」最后推进于第 6 章，阈值 5 章，至第 30 章已严重停滞。",
        expected="stalled",
    ),
    DefectSample(
        key="alias_collision",
        spec_item=9,
        detector="alias_registry",
        chapter_number=11,
        description=(
            f"「{ALIAS_DUPLICATE_NAME}」既是 {ALIAS_PRIMARY_NAME} 的别名，"
            f"又被登记为另一个 canon 角色的正名，构成同人异名。"
        ),
        expected="collision",
    ),
    DefectSample(
        key="word_count_too_long",
        spec_item=17,
        detector="build_word_count_report",
        chapter_number=7,
        description="第 7 章字数高于容差上限。",
        expected="too_long",
    ),
    DefectSample(
        key="word_count_too_short",
        spec_item=17,
        detector="build_word_count_report",
        chapter_number=13,
        description="第 13 章字数低于容差下限但未低于目标一半。",
        expected="too_short",
    ),
    DefectSample(
        key="word_count_severely_short",
        spec_item=17,
        detector="build_word_count_report",
        chapter_number=22,
        description="第 22 章字数低于目标一半，规格 29.3 判为 blocker 级。",
        expected="severely_short",
    ),
)

CLEAN_SAMPLES: tuple[CleanSample, ...] = (
    CleanSample(
        key="legitimate_death",
        spec_item=2,
        detector="fact_validation",
        chapter_number=12,
        description=f"{DEAD_CHARACTER} 第 12 章的死亡本身是 DEATH 事件，不得被判为复活冲突。",
    ),
    CleanSample(
        key="item_recovered_with_predicate",
        spec_item=2,
        detector="fact_validation",
        chapter_number=15,
        description="第 15 章以「找回」谓词重新取得玄印，属正当回收，不得判为物品复用。",
    ),
    CleanSample(
        key="location_move_different_time",
        spec_item=2,
        detector="fact_validation",
        chapter_number=21,
        description="不同时间点的位置移动是正常行程，不得判为同时在两地。",
    ),
    CleanSample(
        key="info_learned_with_cause",
        spec_item=3,
        detector="fact_validation",
        chapter_number=16,
        description="第 16 章知晓信息带上游因果事件，属正当获知，不得判为越权知情。",
    ),
    CleanSample(
        key="paid_off_foreshadow",
        spec_item=5,
        detector="list_due_foreshadows",
        chapter_number=9,
        description="「断剑之约」已在第 9 章回收，不得再出现在到期提醒中。",
    ),
    CleanSample(
        key="abandoned_foreshadow",
        spec_item=5,
        detector="list_due_foreshadows",
        chapter_number=5,
        description="「旧城谣言」已放弃，不得再出现在到期提醒中。",
    ),
    CleanSample(
        key="active_narrative_line",
        spec_item=6,
        detector="narrative_line_stall",
        chapter_number=29,
        description="叙事线「归墟之门」最近在第 29 章推进，未超阈值，不得告警。",
    ),
    CleanSample(
        key="paused_narrative_line",
        spec_item=6,
        detector="narrative_line_stall",
        chapter_number=4,
        description="叙事线「少主旧怨」为 paused 状态，规格只要求告警进行中的线，不得告警。",
    ),
    CleanSample(
        key="distinct_characters",
        spec_item=9,
        detector="alias_registry",
        chapter_number=2,
        description=f"{DISTINCT_NAME_A} 与 {DISTINCT_NAME_B} 是不同角色，不得判为同人异名。",
    ),
)


# ---------------------------------------------------------------------------
# 确定性正文生成
# ---------------------------------------------------------------------------

#: 每章开头的关键句模板。索引 = (章号 - 1) % len，因此完全确定。
#: 关键句放在正文最前面，让 TruthEvent 的 source_span 能指向真实存在的区间。
_OPENING_TEMPLATES: tuple[str, ...] = (
    "{who}在{where}停下脚步，听见风里有铁锈的味道。",
    "{who}沿着{where}的石阶往下走，火光在墙上摇动。",
    "{who}在{where}外等了很久，直到雪落满肩头。",
    "{who}把手按在{where}的门环上，铜面冰冷。",
    "{who}穿过{where}的回廊，脚步声被水汽吞掉。",
)

#: 填充段模板。用于把字数堆到目标值，内容与情节无关但可读。
_FILLER_TEMPLATES: tuple[str, ...] = (
    "灯影落在青砖上，一层一层往深处退去，像是有人把整条巷子折了起来。",
    "远处传来更鼓，三声之后又归于沉寂，只剩檐角滴水的声响。",
    "他把袖口的血迹按下去，指节发白，却始终没有松开掌心那道旧痕。",
    "廊下的铜铃没有风也在动，铃舌撞出细而短的一声，随即咽住。",
    "石阶尽头堆着未烧尽的符纸，边缘卷曲，墨迹被潮气泡开成一团。",
    "她说这话时没有抬头，只把茶盏往前推了半寸，水面微微一晃。",
    "山门外的雾比昨夜更厚，连最近的那盏灯也只剩一个模糊的黄点。",
    "刀鞘擦过门框，留下一道浅白的印子，很快又被灰尘盖住。",
)

_LOCATIONS: tuple[str, ...] = ("黑风谷", "青岚城", "归墟", "断剑崖", "旧城残垣")


def _chapter_prose(number: int, target_words: int) -> str:
    """按章号确定性地生成一章正文，字数逼近 `target_words`。

    只用取模索引与固定模板，不用随机数：同一章号每次得到完全相同的文本。
    """
    who = PROTAGONIST if number % 3 else DISTINCT_NAME_A
    where = _LOCATIONS[(number - 1) % len(_LOCATIONS)]
    opening = _OPENING_TEMPLATES[(number - 1) % len(_OPENING_TEMPLATES)].format(
        who=who, where=where
    )

    paragraphs: list[str] = [f"第 {number} 章。{opening}"]
    index = 0
    # 以模板轮转填充，直到达到目标字数。逐段追加而不是一次性估算，
    # 保证最终字数稳定落在目标附近，不受模板长度差异影响。
    while count_chinese_words("\n\n".join(paragraphs)) < target_words:
        filler = _FILLER_TEMPLATES[(number + index) % len(_FILLER_TEMPLATES)]
        paragraphs.append(f"{filler}（第 {number} 章第 {index + 1} 段）")
        index += 1
        if index > 400:  # 防御：模板恒为空时不至于死循环
            break
    return "\n\n".join(paragraphs)


def target_words_for(number: int) -> int:
    """该章的目标字数。异常章取 `WORD_COUNT_OUTLIERS`，其余取项目目标值。"""
    outlier = WORD_COUNT_OUTLIERS.get(number)
    return outlier[1] if outlier else CHAPTER_TARGET_WORDS


def expected_word_verdict(number: int) -> str:
    """该章预期的字数判定档位。"""
    outlier = WORD_COUNT_OUTLIERS.get(number)
    return outlier[0] if outlier else "ok"


# ---------------------------------------------------------------------------
# Story Bible 资产
# ---------------------------------------------------------------------------


def _create_assets(state: StateManager, project_id: str) -> dict[str, str]:
    """建全部 Canon 资产。只经 StateManager.create_asset。"""
    ids: dict[str, str] = {}

    def add(key: str, asset_type: str, name: str, payload: dict[str, Any]) -> None:
        ids[key] = state.create_asset(
            project_id=project_id,
            asset_type=asset_type,
            name=name,
            payload=payload,
            status="canon",
            confirmed_by="user",
            reason="24.3 受控 30 章 fixture 预置 Canon 资产",
            canon_since_chapter=1,
        )

    # --- 角色 ---
    add("protagonist", "character", PROTAGONIST, {
        "role_type": "protagonist",
        "aliases": ["烬儿"],
        "identity": "被青岚宗放逐的前任少主",
        "personality": "寡言，记仇，对承诺极认真",
        "motivation": "查清归墟之门背后的真相",
        "vital_status": "alive",
        "first_appearance_chapter": 1,
    })
    add("dead_character", "character", DEAD_CHARACTER, {
        "role_type": "supporting",
        "aliases": [],
        "identity": "黑风谷守墓人",
        "personality": "沉稳，认死理",
        "vital_status": "dead",
        "first_appearance_chapter": 2,
        "exit_chapter": 12,
    })
    # 同人异名样本：两个独立 canon 资产其实是同一个人。
    add("alias_primary", "character", ALIAS_PRIMARY_NAME, {
        "role_type": "supporting",
        "aliases": list(ALIAS_PRIMARY_ALIASES),
        "identity": "旧城最后一位铸剑师",
        "vital_status": "alive",
        "first_appearance_chapter": 11,
    })
    add("alias_duplicate", "character", ALIAS_DUPLICATE_NAME, {
        "role_type": "supporting",
        "aliases": [],
        "identity": "旧城铸剑师（与沈重楼实为同一人，属命名未归一）",
        "vital_status": "alive",
        "first_appearance_chapter": 11,
    })
    # 命名正确样本：两个真正不同的角色。
    add("distinct_a", "character", DISTINCT_NAME_A, {
        "role_type": "supporting", "aliases": ["绮姑娘"],
        "vital_status": "alive", "first_appearance_chapter": 3,
    })
    add("distinct_b", "character", DISTINCT_NAME_B, {
        "role_type": "antagonist", "aliases": ["渊先生"],
        "vital_status": "alive", "first_appearance_chapter": 4,
    })

    # --- 物品 ---
    add("item_seal", "item", "玄印", {
        "item_type": "artifact",
        "description": "黑风谷镇墓之物，可短暂压制归墟之门",
    })

    # --- 伏笔 ---
    add("foreshadow_overdue", "foreshadow", "黑焰印记", {
        "state": "planted",
        "planted_chapter": 1,
        "expected_payoff_chapter": 8,
        "description": "主角左眼的黑焰印记来历未明",
    })
    add("foreshadow_future", "foreshadow", "归墟钟声", {
        "state": "planted",
        "planted_chapter": 20,
        "expected_payoff_chapter": 45,
        "description": "归墟深处传来的钟声，计划在第 45 章回收",
    })
    add("foreshadow_paid", "foreshadow", "断剑之约", {
        "state": "paid_off",
        "planted_chapter": 3,
        "expected_payoff_chapter": 9,
        "payoff_chapter": 9,
        "description": "断剑崖上的约定，已在第 9 章回收",
    })
    add("foreshadow_abandoned", "foreshadow", "旧城谣言", {
        "state": "abandoned",
        "planted_chapter": 5,
        "expected_payoff_chapter": 12,
        "description": "旧城的传言线索，已放弃",
    })

    # --- 叙事线 ---
    add("line_stalled", "narrative_line", "宗门清算", {
        "line_type": "sub",
        "state": "active",
        "last_active_chapter": 6,
        "stall_threshold": 5,
        "description": "青岚宗内部对放逐一事的清算",
        "current_stage": "对峙",
        "target_stage": "清算落定",
    })
    add("line_active", "narrative_line", "归墟之门", {
        "line_type": "main",
        "state": "active",
        "last_active_chapter": 29,
        "stall_threshold": 5,
        "description": "归墟之门的开启与代价",
        "current_stage": "门前",
        "target_stage": "门开",
    })
    add("line_paused", "narrative_line", "少主旧怨", {
        "line_type": "sub",
        "state": "paused",
        "last_active_chapter": 4,
        "stall_threshold": 5,
        "description": "与旧日同门的私怨，作者主动搁置",
    })

    # --- 红线 ---
    add("redline_bloodline", "redline", "血脉不得提前暴露", {
        "statement": "不得在第 50 章前让任何角色明确说出主角的真实血脉。",
        "scope": "global",
        "rationale": "血脉是全书最大反转，提前暴露会毁掉后续所有铺垫",
        "violation_examples": ["某角色直接喊出主角的真实姓氏"],
    })

    return ids


# ---------------------------------------------------------------------------
# 事实链：每章提交时一并写入的 TruthEvent 与 FactAssertion
# ---------------------------------------------------------------------------


def _facts_for_chapter(
    number: int, chapter_id: str, assets: dict[str, str]
) -> tuple[list[TruthEventInput], list[FactAssertionInput]]:
    """该章要写入的事实。

    这些是**已确认的 Canon 事实**，构成后续冲突检测的比对基线。
    缺陷样本本身不写在这里——它们是「新来的草稿事件」，由测试用
    `FactValidationService.persist_and_check()` 提交，从而走真实检测路径。
    """
    events: list[TruthEventInput] = []
    assertions: list[FactAssertionInput] = []
    hero = assets["protagonist"]
    dead = assets["dead_character"]
    seal = assets["item_seal"]

    if number == 1:
        assertions.append(FactAssertionInput(
            entity_id=hero, attribute="是否存活", value="存活", valid_from_chapter=1,
        ))
        assertions.append(FactAssertionInput(
            entity_id=hero, attribute="所在位置", value="黑风谷", valid_from_chapter=1,
        ))
        # 知识边界：主角对归墟真相的知识状态显式为「未知」。
        assertions.append(FactAssertionInput(
            entity_id=hero, attribute="知识状态", value="未知", valid_from_chapter=1,
        ))
        assertions.append(FactAssertionInput(
            entity_id=hero, attribute="誓约", value="不入归墟", valid_from_chapter=1,
        ))
    if number == 2:
        assertions.append(FactAssertionInput(
            entity_id=dead, attribute="是否存活", value="存活", valid_from_chapter=2,
        ))
    if number == 6:
        assertions.append(FactAssertionInput(
            entity_id=hero, attribute="持有状态", value="持有", valid_from_chapter=6,
        ))
    if number == 12:
        # 正确样本：DEATH 事件本身合法，并把存活断言翻为「死亡」。
        events.append(TruthEventInput(
            chapter_id=chapter_id, event_type="death", subject_id=dead,
            predicate="死于守墓", value_before="存活", value_after="死亡",
            timeline_position=12, source_span_start=0, source_span_end=8,
        ))
        assertions.append(FactAssertionInput(
            entity_id=dead, attribute="是否存活", value="死亡", valid_from_chapter=12,
        ))
    if number == 14:
        assertions.append(FactAssertionInput(
            entity_id=seal, attribute="持有状态", value="已失去", valid_from_chapter=14,
        ))
    if number == 20:
        # 位置与可比较时间点：character_in_two_places 的比对基线。
        assertions.append(FactAssertionInput(
            entity_id=hero, attribute="所在位置", value="青岚城", valid_from_chapter=20,
        ))
        assertions.append(FactAssertionInput(
            entity_id=hero, attribute="位置时间点", value="20", valid_from_chapter=20,
        ))
    return events, assertions


# ---------------------------------------------------------------------------
# 构建入口
# ---------------------------------------------------------------------------


def build_novel30(db: Database, *, schedule_postcommit: bool = False) -> Novel30:
    """在给定的临时数据库里构建 30 章受控语料。

    Args:
        db: 已跑完迁移的**临时**数据库。绝不能传真实运行库。
        schedule_postcommit: 是否为每章排入 10 项提交后闭环任务。
            默认 False：30 章会产生 300 条任务行，而绝大多数验收项不需要它们。
            需要验证提交后闭环时显式打开。

    Returns:
        `Novel30` 句柄，含章号→chapter_id、章号→正文、资产键→asset_id 映射。
    """
    state = StateManager(db)
    project_id = state.create_project(
        title="受控验收测试小说",
        genre="default",
        chapter_target_words=CHAPTER_TARGET_WORDS,
        chapter_word_tolerance=CHAPTER_WORD_TOLERANCE,
    )

    novel = Novel30(db=db, project_id=project_id)
    novel.assets = _create_assets(state, project_id)

    for volume_number, title, first, last in VOLUME_LAYOUT:
        volume_id = state.create_volume(
            project_id=project_id, volume_number=volume_number, title=title
        )
        novel.volumes[volume_number] = volume_id
        for number in range(first, last + 1):
            chapter_id = state.create_chapter(
                volume_id=volume_id,
                chapter_number=number,
                title=f"第 {number} 章",
            )
            prose = _chapter_prose(number, target_words_for(number))
            events, assertions = _facts_for_chapter(number, chapter_id, novel.assets)
            state.commit_chapter(
                chapter_id,
                content=prose,
                confirmed_by="user",
                truth_events=events,
                fact_assertions=assertions,
                schedule_postcommit=schedule_postcommit,
            )
            novel.chapters[number] = chapter_id
            novel.prose[number] = prose

    return novel


def make_novel30_db(tmp_path: Path, name: str = "novel30.db") -> Database:
    """建一个跑完迁移的临时库。绝不碰真实运行数据目录。"""
    return make_test_db(tmp_path, name)


def defect(key: str) -> DefectSample:
    """按 key 取缺陷样本，找不到就报错——避免测试里用错 key 却静默通过。"""
    for sample in EXPECTED_DEFECTS:
        if sample.key == key:
            return sample
    raise KeyError(f"未定义的缺陷样本：{key}")


def clean(key: str) -> CleanSample:
    for sample in CLEAN_SAMPLES:
        if sample.key == key:
            return sample
    raise KeyError(f"未定义的正确样本：{key}")


__all__ = [
    "ALIAS_DUPLICATE_NAME",
    "ALIAS_PRIMARY_ALIASES",
    "ALIAS_PRIMARY_NAME",
    "CHAPTER_TARGET_WORDS",
    "CHAPTER_WORD_TOLERANCE",
    "CLEAN_SAMPLES",
    "DEAD_CHARACTER",
    "DISTINCT_NAME_A",
    "DISTINCT_NAME_B",
    "EXPECTED_DEFECTS",
    "PROTAGONIST",
    "TOTAL_CHAPTERS",
    "VOLUME_LAYOUT",
    "WORD_COUNT_OUTLIERS",
    "CleanSample",
    "DefectSample",
    "Novel30",
    "build_novel30",
    "clean",
    "defect",
    "expected_word_verdict",
    "make_novel30_db",
    "target_words_for",
]
