"""Story Bible 16 类资产契约。

规格依据：
- 第 10 章：16 类资产，每类都有 status 字段，取值 canon / plan / candidate。
- 第 10.1 节：三层数据分层的写入方式与对生成的影响。
- 第 5.1、5.2 节：手动表单录入与自然语言录入都产出这些结构。
- 第 26.3 节：Story Bible 接口清单。
- 第 12.1、12.2 节：叙事线类型与字段。
- 第 14 章、第 20 章第 7 项：角色知识状态显式建模，防止越权知情。
设计依据：docs/phase-0-design.md 第 3.3 项（单表 + 类型化 JSON 载荷）。

## 单表 + JSON 为什么站得住

`bible_assets` 一张表覆盖 16 类，差异字段存 `payload`。这不是「用 JSON
逃避建模」——每类都有本模块里的严格 Pydantic 契约，按 `asset_type`
分派校验，只是落库形态统一。好处是三层分层、变更历史、提案接受拒绝
这些对所有类型逻辑相同的部分只实现一次。

## extra="forbid" 与 custom_fields 的取舍

phase-2-report 第 7 节要求「每类资产的 Pydantic 模型必须严格
（extra="forbid"），否则单表 + JSON 会退化成什么都能塞的字典」。

但设定库是创作工具，用户会有本模型没预料到的字段（某本书特有的
「命格」「灵根纯度」）。若只给严格契约，用户会被迫把内容硬塞进
`notes`，或者干脆绕开设定库。

因此所有 payload 模型继承 `AssetPayload`，它提供 `custom_fields`
逃生口：结构化字段仍然严格校验（拼错字段名会立刻报错，不会静默
落进一个错名字的键），自定义内容走 `custom_fields` 显式声明。

## 与独立表的关系（本阶段的判定）

`narrative_line` 与 `outline` 既在本模块的 16 类里，也各有独立表
（`narrative_lines`、`outlines`，见 phase-0-design 第 3.5 项）。

判定：`bible_assets` 是 Story Bible 的权威分层表，满足规格第 10 章
「16 类都有 status」的要求（`narrative_lines` 表连 status 列都没有，
撑不起三层分层）。独立表是 Phase 6 三级大纲系统与停滞告警要用的
**运行态投影**，本阶段不写入它们。
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from types import UnionType
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel, ConfigDict, Field, model_validator

from schemas.craft_reference import CraftReference
from schemas.style_profile import (
    EmotionStats,
    ParagraphLengthStats,
    SentenceLengthStats,
    StyleSourceType,
    SyntaxStats,
    VocabularyStats,
)

# ============================================================================
# 枚举：分层与类型
# ============================================================================


class AssetStatus(str, Enum):
    """规格 10.1 的三层分层。

    | 层 | 含义 | 写入方式 | 是否影响后续生成 |
    | --- | --- | --- | --- |
    | canon | 已确认的事实 | 仅 State Manager，用户确认后 | 是，最高优先级 |
    | plan | 计划中的安排 | Agent 或用户创建 | 是，但可被推翻 |
    | candidate | 待确认提案 | Agent 生成 | 否，除非用户确认 |

    只有这三个取值。生命周期（已拒绝 / 已删除）是另一个维度，
    存 `bible_asset_lifecycle` 表，见迁移 004。
    """

    CANON = "canon"
    PLAN = "plan"
    CANDIDATE = "candidate"


class AssetLifecycle(str, Enum):
    """资产生命周期。与 `AssetStatus` 正交。

    `status` 回答「这条设定处于哪一层」，`lifecycle` 回答
    「这条记录还活着吗」。混在一个字段里会让规格 10.1 的三层语义变形。
    """

    ACTIVE = "active"
    REJECTED = "rejected"
    DELETED = "deleted"


class AssetType(str, Enum):
    """规格第 10 章的 16 类资产。

    取值必须与 `001_initial_schema.sql` 里 `bible_assets.asset_type`
    的 CHECK 约束逐项一致。有一条测试比对两边清单，防止只改一边。

    新增类型必须同时改：规格第 10 章、迁移脚本的 CHECK、本枚举、
    下方的 `PAYLOAD_MODELS` 注册表、`ASSET_TYPE_LABELS`。
    """

    CHARACTER = "character"                      # 1  角色
    CHARACTER_RELATION = "character_relation"    # 2  角色关系
    CHARACTER_KNOWLEDGE = "character_knowledge"  # 3  角色知识状态
    LOCATION = "location"                        # 4  地点
    FACTION = "faction"                          # 5  势力与组织
    WORLD_RULE = "world_rule"                    # 6  世界规则与力量体系
    ITEM = "item"                                # 7  物品与道具
    TERM = "term"                                # 8  术语与专有名词
    TIMELINE_EVENT = "timeline_event"            # 9  时间线事件
    FORESHADOW = "foreshadow"                    # 10 伏笔
    NARRATIVE_LINE = "narrative_line"            # 11 叙事线
    REDLINE = "redline"                          # 12 红线与禁止项
    STYLE_PROFILE = "style_profile"              # 13 风格档案
    AUTHOR_PREFERENCE = "author_preference"      # 14 作者偏好档案
    OUTLINE = "outline"                          # 15 卷纲 / 近纲 / 单章纲
    REFERENCE = "reference"                       # 16 参考素材与灵感片段
    CRAFT_REFERENCE = "craft_reference"           # E1 创作基线


#: 中文标签。面向用户的所有文案用中文（规格 30.5），错误信息与 UI 都用它。
ASSET_TYPE_LABELS: dict[AssetType, str] = {
    AssetType.CHARACTER: "角色",
    AssetType.CHARACTER_RELATION: "角色关系",
    AssetType.CHARACTER_KNOWLEDGE: "角色知识状态",
    AssetType.LOCATION: "地点",
    AssetType.FACTION: "势力与组织",
    AssetType.WORLD_RULE: "世界规则与力量体系",
    AssetType.ITEM: "物品与道具",
    AssetType.TERM: "术语与专有名词",
    AssetType.TIMELINE_EVENT: "时间线事件",
    AssetType.FORESHADOW: "伏笔",
    AssetType.NARRATIVE_LINE: "叙事线",
    AssetType.REDLINE: "红线与禁止项",
    AssetType.STYLE_PROFILE: "风格档案",
    AssetType.AUTHOR_PREFERENCE: "作者偏好档案",
    AssetType.OUTLINE: "卷纲 / 近纲 / 单章纲",
    AssetType.REFERENCE: "参考素材与灵感片段",
    AssetType.CRAFT_REFERENCE: "创作基线",
}


#: 合法的状态迁移（规格 10.1、phase-0-design 第 4.2 项）。
#:
#:     candidate ──用户确认──> canon      提案被接受为事实
#:     candidate ──用户确认──> plan       提案被接受为计划而非事实
#:     plan      ──用户确认──> canon      计划落实为事实
#:     plan      ──用户推翻──> candidate  退回待议
#:     canon     ──────────>  不可降级
#:
#: `canon` 没有出边：phase-0-design 4.2 的迁移图明确写「canon 不可自动降级」。
#: 要更正一条错误的 Canon，走「修改 payload（带用户确认，写 history）」
#: 或「软删除」，而不是把它降回 candidate——后者会让「Canon 是已确认事实」
#: 这条保证失效（规格最高原则 13）。
ALLOWED_TRANSITIONS: dict[AssetStatus, frozenset[AssetStatus]] = {
    AssetStatus.CANDIDATE: frozenset({AssetStatus.CANON, AssetStatus.PLAN}),
    AssetStatus.PLAN: frozenset({AssetStatus.CANON, AssetStatus.CANDIDATE}),
    AssetStatus.CANON: frozenset(),
}


#: 会影响后续生成的层（规格 10.1 表格第 4 列）。
#: Context Builder 只注入这些，`candidate` 绝不自动进上下文——
#: 否则一次随口的头脑风暴就会影响后续所有生成（规格最高原则 17）。
GENERATION_VISIBLE_STATUSES: frozenset[AssetStatus] = frozenset(
    {AssetStatus.CANON, AssetStatus.PLAN}
)


# ============================================================================
# payload 基类
# ============================================================================

#: 所有 payload 模型的共同配置。
#:
#: extra="forbid"：拼错字段名立刻报错，而不是静默落进一个错名字的键。
#: str_strip_whitespace：用户从别处粘贴设定时常带首尾空白。
_PAYLOAD_CONFIG = ConfigDict(
    extra="forbid",
    str_strip_whitespace=True,
    protected_namespaces=(),
)


class AssetPayload(BaseModel):
    """16 类 payload 的共同基类。

    只放两样东西：自定义字段逃生口，与所有类型都可能需要的备注。
    其余字段各类型自己定义——共同字段放多了会变成「什么都往基类塞」。
    """

    model_config = _PAYLOAD_CONFIG

    #: 本模型没预料到的字段。值统一为字符串：设定库里的自定义内容
    #: 本质是给人读的文本，允许嵌套结构会让 UI 无法通用渲染。
    custom_fields: dict[str, str] = Field(default_factory=dict)
    #: 自由备注。不参与任何自动逻辑，纯粹给作者自己看。
    notes: str | None = None


#: 章节号。1 起算，与 `chapters.chapter_number` 一致。
ChapterNumber = Annotated[int, Field(ge=1)]


# ============================================================================
# 1 角色
# ============================================================================


class CharacterRole(str, Enum):
    PROTAGONIST = "protagonist"    # 主角
    DEUTERAGONIST = "deuteragonist"  # 主要配角
    SUPPORTING = "supporting"      # 配角
    ANTAGONIST = "antagonist"      # 反派
    MINOR = "minor"                # 龙套


class VitalStatus(str, Enum):
    """存活状态。规格 14.3 第 1 项要检测「死人复活」，需要显式建模。"""

    ALIVE = "alive"
    DEAD = "dead"
    MISSING = "missing"
    UNKNOWN = "unknown"


class CharacterPayload(AssetPayload):
    """角色（规格第 10 章第 1 类）。

    字段来源：规格 5.2 的自然语言录入示例（身份、外貌特征）、
    规格 7.1 人物 Agent 的职责（动机、关系、成长曲线、知识状态）。

    关系与知识状态**不放在这里**，各有独立类型（第 2、3 类）：
    一个角色有 N 条关系、M 条知识，塞进角色 payload 会让
    「查某条关系的变更历史」变成不可能——history 是按 asset_id 记的。
    """

    role_type: CharacterRole = CharacterRole.SUPPORTING
    #: 别名、化名、绰号。命名归一化 Agent（规格 7.3）用它检测同人异名。
    aliases: list[str] = Field(default_factory=list)
    #: 身份。规格 5.2 示例：「被青岚宗放逐的前任少主」。
    identity: str | None = None
    #: 外貌特征。规格 5.2 示例：「左眼有黑焰印记」。
    appearance: str | None = None
    personality: str | None = None
    #: 核心动机。人物 Agent 判断行为合理性的主要依据。
    motivation: str | None = None
    goals: list[str] = Field(default_factory=list)
    background: str | None = None
    #: 能力与修为。规格 14.3 第 5 项要检测「能力等级倒退且无解释」。
    abilities: list[str] = Field(default_factory=list)
    power_level: str | None = None
    #: 说话风格。写手 Agent 用它保持对白一致。
    speech_style: str | None = None
    #: 成长曲线（规格 7.1 人物 Agent 职责）。
    growth_arc: str | None = None
    vital_status: VitalStatus = VitalStatus.ALIVE
    first_appearance_chapter: ChapterNumber | None = None
    #: 死亡 / 退场章节。填了就意味着此后不该再出场。
    exit_chapter: ChapterNumber | None = None

    @model_validator(mode="after")
    def check_exit_after_first_appearance(self) -> CharacterPayload:
        first = self.first_appearance_chapter
        exit_at = self.exit_chapter
        if first is not None and exit_at is not None and exit_at < first:
            raise ValueError(
                f"退场章节（第 {exit_at} 章）早于首次出场章节（第 {first} 章）。"
            )
        return self


# ============================================================================
# 2 角色关系
# ============================================================================


class RelationType(str, Enum):
    FAMILY = "family"          # 血亲
    MASTER_DISCIPLE = "master_disciple"  # 师徒
    ALLY = "ally"              # 结盟
    FRIEND = "friend"          # 友人
    ROMANCE = "romance"        # 情感
    RIVAL = "rival"            # 竞争
    ENEMY = "enemy"            # 敌对
    SUPERIOR = "superior"      # 上下级
    STRANGER = "stranger"      # 陌生
    OTHER = "other"


class CharacterRelationPayload(AssetPayload):
    """角色关系（规格第 10 章第 2 类）。

    规格 14.1 的 `relation_change` 事件与 14.3 第 6 项
    「关系变化无因果来源」都指向这类资产。

    `from_asset_id` / `to_asset_id` 引用角色资产的 asset_id。
    不用角色名：改名后引用会断，而改名在创作过程中很常见。
    """

    from_asset_id: str = Field(min_length=1)
    to_asset_id: str = Field(min_length=1)
    relation_type: RelationType
    #: 关系是否双向对称。「师徒」不对称，「结盟」对称。
    is_mutual: bool = True
    #: 当前状态描述，例如「表面结盟，暗中提防」。
    current_state: str | None = None
    description: str | None = None
    #: 关系建立与最近一次变化的章节，供连续性检查定位因果。
    established_in_chapter: ChapterNumber | None = None
    last_changed_in_chapter: ChapterNumber | None = None
    #: 双方是否知道这段关系。用于「角色不该知道的信息」检查。
    known_to_from: bool = True
    known_to_to: bool = True

    @model_validator(mode="after")
    def check_not_self_relation(self) -> CharacterRelationPayload:
        if self.from_asset_id == self.to_asset_id:
            raise ValueError("角色关系的双方不能是同一个角色。")
        return self


# ============================================================================
# 3 角色知识状态
# ============================================================================


class KnowledgeLevel(str, Enum):
    """知道到什么程度。二元的「知道 / 不知道」不够——

    悬念往往建立在「猜到了但没证实」这个中间态上。
    """

    UNKNOWN = "unknown"        # 完全不知道
    SUSPECTS = "suspects"      # 有所怀疑
    PARTIAL = "partial"        # 知道一部分
    KNOWS = "knows"            # 完全知道
    MISBELIEVES = "misbelieves"  # 以为知道，但信息是错的


class CharacterKnowledgePayload(AssetPayload):
    """角色知识状态（规格第 10 章第 3 类）。

    规格第 20 章第 7 项：「显式建模每个角色知道什么，防止越权知情」。
    规格 14.3 第 4 项要检测「角色知道自己不该知道的信息」。
    规格 5.2 的示例红线「真实血脉在第 50 章前不能暴露」就落在这里的
    `forbidden_before_chapter`。

    一条记录 = 一个角色对一个信息点的认知状态。
    """

    character_asset_id: str = Field(min_length=1)
    #: 信息点。用短语而非长句，便于跨角色比对同一个信息点。
    #: 例如「林烬的真实血脉」。
    subject: str = Field(min_length=1)
    knowledge_level: KnowledgeLevel = KnowledgeLevel.UNKNOWN
    #: 从哪一章开始知道。knowledge_level 为 unknown 时应为 None。
    learned_in_chapter: ChapterNumber | None = None
    #: 怎么知道的。连续性检查要求关系与认知变化都有因果来源。
    learned_from: str | None = None
    #: 这个信息本身是否是秘密。
    is_secret: bool = False
    #: 在此章之前不得让该角色知道。违反即 blocker（规格 14.3 第 4 项）。
    forbidden_before_chapter: ChapterNumber | None = None
    #: misbelieves 时，该角色以为的内容是什么。
    believed_value: str | None = None

    @model_validator(mode="after")
    def check_knowledge_consistency(self) -> CharacterKnowledgePayload:
        if (
            self.knowledge_level is KnowledgeLevel.UNKNOWN
            and self.learned_in_chapter is not None
        ):
            raise ValueError(
                "知识状态为「完全不知道」时不应有获知章节。"
                "若该角色后来知道了，请把 knowledge_level 改成对应等级。"
            )
        if (
            self.knowledge_level is KnowledgeLevel.MISBELIEVES
            and self.believed_value is None
        ):
            raise ValueError(
                "知识状态为「以为知道但信息有误」时必须填写 believed_value，"
                "否则无法判断该角色的错误认知是什么。"
            )
        learned = self.learned_in_chapter
        forbidden = self.forbidden_before_chapter
        if learned is not None and forbidden is not None and learned < forbidden:
            raise ValueError(
                f"该角色在第 {learned} 章获知，但设定要求第 {forbidden} 章前"
                "不得知晓——这两条自相矛盾，请先确认哪一条才是本意。"
            )
        return self


# ============================================================================
# 4 地点
# ============================================================================


class LocationPayload(AssetPayload):
    """地点（规格第 10 章第 4 类）。

    规格 14.1 的 `location_move` 事件与 14.3 第 3 项
    「角色同时在两地」都依赖这类资产。
    """

    location_type: str | None = None
    #: 所属上级地点的 asset_id，构成地理层级（大陆 → 国 → 城 → 坊）。
    parent_asset_id: str | None = None
    description: str | None = None
    #: 氛围。环境氛围写手（规格 7.2）的主要输入。
    atmosphere: str | None = None
    notable_features: list[str] = Field(default_factory=list)
    #: 控制该地的势力 asset_id。
    controlled_by_asset_id: str | None = None
    #: 到其他地点的距离或路程，键是地点 asset_id。
    #: 用它判断「角色同时在两地」是否物理上可能。
    travel_notes: dict[str, str] = Field(default_factory=dict)
    first_appearance_chapter: ChapterNumber | None = None


# ============================================================================
# 5 势力与组织
# ============================================================================


class FactionPayload(AssetPayload):
    """势力与组织（规格第 10 章第 5 类）。"""

    faction_type: str | None = None
    description: str | None = None
    #: 首领角色的 asset_id。
    leader_asset_id: str | None = None
    #: 总部所在地点的 asset_id。
    headquarters_asset_id: str | None = None
    scale: str | None = None
    influence: str | None = None
    goals: list[str] = Field(default_factory=list)
    #: 内部等级序列，从低到高。判断「越级行事」是否合理。
    ranks: list[str] = Field(default_factory=list)
    ally_asset_ids: list[str] = Field(default_factory=list)
    enemy_asset_ids: list[str] = Field(default_factory=list)
    first_appearance_chapter: ChapterNumber | None = None


# ============================================================================
# 6 世界规则与力量体系
# ============================================================================


class WorldRuleType(str, Enum):
    POWER_SYSTEM = "power_system"    # 力量体系
    NATURAL_LAW = "natural_law"      # 自然法则
    SOCIAL_RULE = "social_rule"      # 社会规则
    TABOO = "taboo"                  # 禁忌
    OTHER = "other"


class WorldRulePayload(AssetPayload):
    """世界规则与力量体系（规格第 10 章第 6 类）。

    世界观 Agent（规格 7.1）从这里产出 WorldConstraint 列表。
    """

    rule_type: WorldRuleType = WorldRuleType.OTHER
    description: str = Field(min_length=1)
    #: 硬性约束。写手不得违反的具体条目，会进上下文（规格 11.2 第 6 项）。
    constraints: list[str] = Field(default_factory=list)
    #: 力量等级序列，从低到高。规格 14.3 第 5 项检测「能力等级倒退」
    #: 需要一个有序清单才能判断什么是倒退。
    power_levels: list[str] = Field(default_factory=list)
    #: 例外情况。有例外要写清，否则审校 Agent 会把合理的破例判为矛盾。
    exceptions: list[str] = Field(default_factory=list)
    applies_to: str | None = None


# ============================================================================
# 7 物品与道具
# ============================================================================


class ItemState(str, Enum):
    """物品状态。规格 14.3 第 2 项要检测「物品既失去又使用」。"""

    INTACT = "intact"
    DAMAGED = "damaged"
    LOST = "lost"
    DESTROYED = "destroyed"
    UNKNOWN = "unknown"


class ItemPayload(AssetPayload):
    """物品与道具（规格第 10 章第 7 类）。

    规格 14.1 的 `item_gained` / `item_lost` 事件对应这类资产。
    """

    item_type: str | None = None
    description: str | None = None
    abilities: list[str] = Field(default_factory=list)
    origin: str | None = None
    #: 当前持有者的角色 asset_id。
    owner_asset_id: str | None = None
    #: 当前所在地点的 asset_id。无主物品用这个。
    location_asset_id: str | None = None
    item_state: ItemState = ItemState.INTACT
    acquired_in_chapter: ChapterNumber | None = None
    #: 失去 / 损毁的章节。填了之后此章往后不得再被使用。
    lost_in_chapter: ChapterNumber | None = None

    @model_validator(mode="after")
    def check_lost_state_matches_chapter(self) -> ItemPayload:
        lost_states = {ItemState.LOST, ItemState.DESTROYED}
        if self.lost_in_chapter is not None and self.item_state not in lost_states:
            raise ValueError(
                f"填写了失去章节（第 {self.lost_in_chapter} 章），"
                f"但物品状态是「{self.item_state.value}」。"
                "两者不一致会让「物品既失去又使用」的检查失效。"
            )
        acquired = self.acquired_in_chapter
        lost = self.lost_in_chapter
        if acquired is not None and lost is not None and lost < acquired:
            raise ValueError(
                f"失去章节（第 {lost} 章）早于获得章节（第 {acquired} 章）。"
            )
        return self


# ============================================================================
# 8 术语与专有名词
# ============================================================================


class TermPayload(AssetPayload):
    """术语与专有名词（规格第 10 章第 8 类）。

    命名归一化 Agent（规格 7.3）用 `canonical_form` 与 `variants`
    检测同一概念的不一致写法。
    """

    term_type: str | None = None
    definition: str = Field(min_length=1)
    #: 规范写法。检测到 variants 里的写法时建议改成这个。
    canonical_form: str | None = None
    #: 已知的其他写法。包括错误写法——记录下来才能自动纠正。
    variants: list[str] = Field(default_factory=list)
    usage_notes: str | None = None
    first_appearance_chapter: ChapterNumber | None = None


# ============================================================================
# 9 时间线事件
# ============================================================================


class TimelineEventPayload(AssetPayload):
    """时间线事件（规格第 10 章第 9 类）。

    与 `truth_events` 表的区别：这里是**作者维护的时间线**（可含未写到的
    过往与计划中的未来），`truth_events` 是**从正文提取的事实事件**。
    前者是设定，后者是从文本抽出的证据。规格 14.3 第 8 项
    「时间线顺序矛盾」要靠两者比对才能发现。
    """

    #: 时间线上的相对位置。用整数而非日期：多数网文没有绝对纪年。
    #: 数值只需保证顺序正确，不要求连续。
    timeline_position: int | None = None
    #: 故事内的时间描述，例如「开元三年冬」「主角十六岁那年」。
    in_story_time: str | None = None
    event_type: str | None = None
    description: str = Field(min_length=1)
    #: 参与者的角色 asset_id。
    participant_asset_ids: list[str] = Field(default_factory=list)
    location_asset_id: str | None = None
    consequences: list[str] = Field(default_factory=list)
    #: 在哪一章被写出。None 表示尚未写到（前史或未来计划）。
    narrated_in_chapter: ChapterNumber | None = None


# ============================================================================
# 10 伏笔
# ============================================================================


class ForeshadowState(str, Enum):
    """伏笔状态。

    规格 24.3 验收清单要求「埋下的伏笔都有记录，到期有提醒」
    「已回收伏笔不再被当作未回收」——后者需要 PAID_OFF 是终态且可判定。
    """

    PLANNED = "planned"        # 计划埋设，还没写
    PLANTED = "planted"        # 已埋设
    HINTED = "hinted"          # 已提示
    REINFORCED = "reinforced"  # 已多次强化
    PAID_OFF = "paid_off"      # 已回收
    ABANDONED = "abandoned"    # 已放弃


class ForeshadowPayload(AssetPayload):
    """伏笔（规格第 10 章第 10 类）。

    伏笔 Agent（规格 7.1）负责埋设、追踪、到期提醒、回收校验。
    规格 11.2 第 7 项把「到期或临近到期的伏笔」列为固定注入来源之一。
    """

    foreshadow_type: str | None = None
    #: 伏笔内容：埋的是什么。
    hint_description: str = Field(min_length=1)
    #: 计划怎么回收。埋伏笔时就该想清楚，否则容易变成填不上的坑。
    payoff_description: str | None = None
    state: ForeshadowState = ForeshadowState.PLANNED
    planted_in_chapter: ChapterNumber | None = None
    #: 预计回收章节。到期提醒靠它（规格 7.1 伏笔 Agent 的「到期告警」）。
    expected_payoff_chapter: ChapterNumber | None = None
    #: 实际回收章节。
    paid_off_in_chapter: ChapterNumber | None = None
    #: 明伏笔读者能察觉，暗伏笔读者事后才恍然。影响提示强度。
    is_visible_to_reader: bool = True
    related_character_asset_ids: list[str] = Field(default_factory=list)
    related_line_asset_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_state_matches_chapters(self) -> ForeshadowPayload:
        if self.state is ForeshadowState.PAID_OFF and self.paid_off_in_chapter is None:
            raise ValueError(
                "伏笔状态是「已回收」但没有填写回收章节。"
                "缺这个数字就无法校验回收是否发生在埋设之后。"
            )
        if self.state is not ForeshadowState.PAID_OFF and self.paid_off_in_chapter is not None:
            raise ValueError(
                f"填写了回收章节（第 {self.paid_off_in_chapter} 章），"
                f"但状态仍是「{self.state.value}」。请把状态改为「已回收」。"
            )
        planted = self.planted_in_chapter
        paid = self.paid_off_in_chapter
        if planted is not None and paid is not None and paid < planted:
            raise ValueError(
                f"回收章节（第 {paid} 章）早于埋设章节（第 {planted} 章）。"
            )
        return self


# ============================================================================
# 11 叙事线
# ============================================================================


class NarrativeLineType(str, Enum):
    """规格 12.1 的 9 种线类型。"""

    MAIN = "main"            # 主线
    SUB = "sub"              # 支线
    OPEN = "open"            # 明线
    HIDDEN = "hidden"        # 暗线
    CHARACTER = "character"  # 人物线
    ROMANCE = "romance"      # 感情线
    FACTION = "faction"      # 势力线
    FORESHADOW = "foreshadow"  # 伏笔线
    PAYOFF = "payoff"        # 爽点线


class NarrativeLineState(str, Enum):
    """规格 12.2 的 status 字段：未启动 / 进行中 / 暂停 / 已收束 / 已废弃。

    与 `AssetStatus`（分层）不是一回事，因此单独命名为 state。
    """

    NOT_STARTED = "not_started"
    ACTIVE = "active"
    PAUSED = "paused"
    RESOLVED = "resolved"
    ABANDONED = "abandoned"


class NarrativeLinePayload(AssetPayload):
    """叙事线（规格第 10 章第 11 类，字段按规格 12.2）。

    字段与 `narrative_lines` 表一一对应。本阶段只写 `bible_assets`，
    独立表留给 Phase 6 的停滞告警与滚动规划做运行态投影。
    """

    line_type: NarrativeLineType
    description: str | None = None
    state: NarrativeLineState = NarrativeLineState.NOT_STARTED
    current_stage: str | None = None
    target_stage: str | None = None
    last_active_chapter: ChapterNumber | None = None
    #: 规格 12.3：超过这个章数未推进就告警。
    stall_threshold: int = Field(default=10, ge=1)
    related_character_asset_ids: list[str] = Field(default_factory=list)
    related_foreshadow_asset_ids: list[str] = Field(default_factory=list)


# ============================================================================
# 12 红线与禁止项
# ============================================================================


class RedlineScope(str, Enum):
    GLOBAL = "global"        # 全书
    VOLUME = "volume"        # 本卷
    CHARACTER = "character"  # 针对某角色
    PLOT = "plot"            # 针对某情节


class RedlinePayload(AssetPayload):
    """红线与禁止项（规格第 10 章第 12 类）。

    规格 11.2 第 1 项：红线**永远注入，不可裁剪**。
    红线检测 Agent（规格 7.3）产出的 Finding 一律是 blocker。

    因此这类资产没有 severity 字段：红线就是不可违反，
    「可以违反的红线」在概念上不成立。
    """

    redline_type: str | None = None
    #: 禁止项的正面陈述。写成「不得……」这种可直接判定的形式，
    #: 而不是「注意……」这类无法机械校验的措辞。
    statement: str = Field(min_length=1)
    scope: RedlineScope = RedlineScope.GLOBAL
    #: scope 为 volume / character / plot 时，指向对应对象。
    scope_ref_id: str | None = None
    #: 到此章为止有效。规格 5.2 示例：「真实血脉第 50 章前不能暴露」。
    #: None 表示全程有效。
    applies_until_chapter: ChapterNumber | None = None
    #: 为什么设这条红线。用户几十章后会忘，写下来避免自己误删。
    rationale: str | None = None
    #: 违反的典型样子。注入 prompt 时给具体例子比抽象要求有效。
    violation_examples: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_scope_ref_present(self) -> RedlinePayload:
        needs_ref = {RedlineScope.VOLUME, RedlineScope.CHARACTER, RedlineScope.PLOT}
        if self.scope in needs_ref and not self.scope_ref_id:
            raise ValueError(
                f"红线范围是「{self.scope.value}」时必须填写 scope_ref_id，"
                "否则无法判断这条红线约束的是谁。"
            )
        return self


# ============================================================================
# 13 风格档案
# ============================================================================


class StyleProfilePayload(AssetPayload):
    """StyleProfile 资产适配层。

    统计指纹字段与旧版 UI 使用的少量兼容字段都属于文本风格，
    不包含 CraftReference 的爽点、伏笔或钩子结构参数。
    """

    source_type: str = "preset"
    sample_word_count: int = Field(default=0, ge=0)
    sentence_length: dict[str, Any] = Field(default_factory=dict)
    paragraph_length: dict[str, Any] = Field(default_factory=dict)
    vocabulary: dict[str, Any] = Field(default_factory=dict)
    syntax: dict[str, Any] = Field(default_factory=dict)
    emotion: dict[str, Any] = Field(default_factory=dict)
    tolerance: dict[str, float] = Field(default_factory=dict)
    distilled_at: datetime | None = None
    version: int = Field(default=1, ge=1)
    algorithm_version: str = "w28-v1"
    source_note: str | None = None
    # 旧版本兼容：仍是文本统计/编辑偏好，不承载创作结构。
    tone: str | None = None
    avg_sentence_length: float | None = Field(default=None, gt=0)
    sentence_length_variance: float | None = Field(default=None, ge=0)
    avg_paragraph_length: float | None = Field(default=None, gt=0)
    dialogue_ratio: float | None = Field(default=None, ge=0, le=1)
    description_density: float | None = Field(default=None, ge=0, le=1)
    vocabulary_level: str | None = None
    taboo_expressions: list[str] = Field(default_factory=list)
    preferred_expressions: list[str] = Field(default_factory=list)
    distilled_from: str | None = None
    distilled_from_word_count: int | None = Field(default=None, ge=0)
    is_preset: bool = False


# ============================================================================
# 14 作者偏好档案
# ============================================================================


class AuthorPreferencePayload(AssetPayload):
    """作者偏好档案 AuthorPreferenceProfile（规格第 10 章第 14 类）。

    规格第 16 章第 10 项：「更新 AuthorPreferenceProfile，记录用户这次改了什么」。
    规格第 20 章第 8 项：「学习用户每次改稿的偏好，反哺文风 Agent」。

    一条记录 = 一条观察到的偏好。带 `confidence` 是因为这类记录由
    修订行为推断而来，不是用户明确声明的事实——低置信度的推断
    不该和用户亲手写的红线同等对待。
    """

    preference_type: str | None = None
    #: 观察到的模式，例如「总是把『他心想』改成直接内心独白」。
    observed_pattern: str = Field(min_length=1)
    #: 据此应该怎么做。没有可执行动作的偏好记录没有价值。
    suggested_action: str | None = None
    #: 证据来源章节号。空表示尚无具体证据（用户手动录入的偏好）。
    evidence_chapters: list[ChapterNumber] = Field(default_factory=list)
    #: 0 到 1。由多少次一致的修订推断出来。
    confidence: float = Field(default=0.5, ge=0, le=1)
    #: 用户是否已确认这条偏好属实。未确认的推断不注入 prompt。
    confirmed_by_user: bool = False


# ============================================================================
# 15 卷纲 / 近纲 / 单章纲
# ============================================================================


class OutlineLevel(str, Enum):
    """规格第 13 章的三级大纲。"""

    VOLUME = "volume"        # 卷纲，一卷 20 到 50 章
    NEAR_TERM = "near_term"  # 近纲，未来 5 到 10 章
    CHAPTER = "chapter"      # 单章纲，当前 1 章


class NarrativeLineLinkInput(BaseModel):
    """大纲与叙事线共享同一关联契约，归档和大纲写入必须能够相互读回。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, protected_namespaces=())
    line_asset_id: str = Field(min_length=1)
    role: str = Field(default="advance", min_length=1, max_length=64)


class OutlinePayload(AssetPayload):
    """卷纲 / 近纲 / 单章纲（规格第 10 章第 15 类，层级按第 13 章）。

    规格第 13 章的三条规则：不允许一次性生成百万字全书细纲；
    近纲必须滚动更新；卷纲变更需用户确认（后者由 status 的
    candidate → canon 迁移天然满足）。

    Phase 6 的 Patch 同时写入权威资产与 `outlines` 投影；两种入口必须
    使用兼容的字段契约，否则已有大纲会在归档校验时被错误拒绝。
    """

    level: OutlineLevel
    #: 兼容 Patch 保存的名称与卷归属；早期手工资产可以没有这两个字段。
    name: str | None = Field(default=None, min_length=1, max_length=200)
    volume_id: str | None = Field(default=None, min_length=1)
    #: 覆盖的章节区间。单章纲两者相等。
    covers_from: ChapterNumber | None = None
    covers_to: ChapterNumber | None = None
    #: 卷纲对应的卷号。
    volume_number: int | None = Field(default=None, ge=1)
    content: str = Field(min_length=1)
    #: 事件节拍。剧情策划 Agent 产出 ChapterBlueprint 时的直接输入。
    beats: list[str] = Field(default_factory=list)
    #: 本段大纲要推进哪几条叙事线。
    target_line_asset_ids: list[str] = Field(default_factory=list)
    narrative_lines: list[NarrativeLineLinkInput] = Field(default_factory=list)
    #: 滚动更新的版次。近纲每章提交后更新一次（规格第 13 章）。
    revision: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def check_coverage_range(self) -> OutlinePayload:
        start, end = self.covers_from, self.covers_to
        if start is not None and end is not None:
            if end < start:
                raise ValueError(
                    f"覆盖区间非法：起始第 {start} 章晚于结束第 {end} 章。"
                )
            if self.level is OutlineLevel.CHAPTER and start != end:
                raise ValueError(
                    f"单章纲只能覆盖一章，当前覆盖第 {start} 到 {end} 章。"
                    "跨多章请用近纲（near_term）。"
                )
        return self


# ============================================================================
# 16 参考素材与灵感片段
# ============================================================================


class ReferencePayload(AssetPayload):
    """参考素材与灵感片段（规格第 10 章第 16 类）。

    这类资产**不该进 Canon**：它是外部素材与灵感，不是小说内的事实。
    Service 层会拦住把 reference 提升为 canon 的请求。
    """

    reference_type: str | None = None
    #: 素材来源。引用他人作品时记下来源，避免日后混淆自创与借鉴。
    source: str | None = None
    content: str = Field(min_length=1)
    #: 为什么留着它。灵感库最容易变成一堆看不懂的碎片。
    why_relevant: str | None = None


class CraftReferencePayload(CraftReference, AssetPayload):
    """CraftReference 资产适配层，保留 Bible 的 custom_fields/notes。"""

    pass


# ============================================================================
# 注册表：asset_type → payload 模型
# ============================================================================

#: 按 `asset_type` 分派校验。这是「单表 + 类型化 JSON」方案的核心——
#: 落库形态统一，但每类都必须过自己的严格契约。
#:
#: 有一条测试断言这个表的键集合与 `AssetType` 完全一致，
#: 且与迁移脚本里 `bible_assets.asset_type` 的 CHECK 清单逐项一致。
PAYLOAD_MODELS: dict[AssetType, type[AssetPayload]] = {
    AssetType.CHARACTER: CharacterPayload,
    AssetType.CHARACTER_RELATION: CharacterRelationPayload,
    AssetType.CHARACTER_KNOWLEDGE: CharacterKnowledgePayload,
    AssetType.LOCATION: LocationPayload,
    AssetType.FACTION: FactionPayload,
    AssetType.WORLD_RULE: WorldRulePayload,
    AssetType.ITEM: ItemPayload,
    AssetType.TERM: TermPayload,
    AssetType.TIMELINE_EVENT: TimelineEventPayload,
    AssetType.FORESHADOW: ForeshadowPayload,
    AssetType.NARRATIVE_LINE: NarrativeLinePayload,
    AssetType.REDLINE: RedlinePayload,
    AssetType.STYLE_PROFILE: StyleProfilePayload,
    AssetType.AUTHOR_PREFERENCE: AuthorPreferencePayload,
    AssetType.OUTLINE: OutlinePayload,
    AssetType.REFERENCE: ReferencePayload,
    AssetType.CRAFT_REFERENCE: CraftReferencePayload,
}


#: 不允许成为 Canon 的类型。
#:
#: `reference` 是外部素材与灵感，不是小说内的事实。让它进 Canon 会
#: 让「Canon 是已确认的小说事实」这条定义变模糊，也会把参考素材
#: 注入到正文生成的上下文里（规格 11.2 的注入清单里没有这一类）。
CANON_FORBIDDEN_TYPES: frozenset[AssetType] = frozenset({AssetType.REFERENCE})


def describe_payload_fields() -> str:
    """把每类资产的 payload 字段清单渲染成 prompt 可读文本。

    ## 为什么必须有这一份

    设定整理 Agent 此前只收到「类型 id + 中文名」（`ASSET_TYPE_LABELS`），
    从来没收到过**字段名**。整份 prompt 里出现过的字段名只有示例里顺带
    带出的 `identity`、`appearance`、`statement`、`description` 四个。

    于是模型只能凭语义造字段名，而 `extra="forbid"` 逐字拒收。实测一份
    真实设定文档的世界规则 10 块全灭：模型造出 `phenomenon`、`symptoms`、
    `mitigation`、`functions`、`design_intent` 等三十多个野字段，同时把
    描述写进了自造的键里，于是必填的 `description` 又算「缺失」。

    这类失败在提案阶段看不出来——`SettingProposalItem.payload` 是自由
    dict，刻意不校验（见那里的注释）。它在落库那一刻整条死掉，用户连
    「改两个字段再确认」的机会都没有。

    ## 为什么从模型反射而不是手写一份

    与 `_generate_asset_type_catalog()` 同一个理由：手抄一份会与
    `PAYLOAD_MODELS` 漂移，而漂移的表现恰恰是「prompt 说的字段名落库时
    不认」——与本来要修的缺陷一模一样。

    ## 为什么不把不认识的字段自动塞进 custom_fields

    那会绕过本模块开头写明的取舍：严格契约的价值就在于「拼错字段名会
    立刻报错，不会静默落进一个错名字的键」。告诉模型正确字段名是修因，
    自动收编野字段是把因掩盖掉。
    """
    lines: list[str] = []
    for asset_type, model in PAYLOAD_MODELS.items():
        label = ASSET_TYPE_LABELS[asset_type]
        required: list[str] = []
        optional: list[str] = []
        for name, field in model.model_fields.items():
            # 基类的两个字段对所有类型相同，在 prompt 里单独说一次即可。
            if name in {"custom_fields", "notes"}:
                continue
            entry = f"{name}（{_describe_field_type(field.annotation)}）"
            (required if field.is_required() else optional).append(entry)

        lines.append(f"### {asset_type.value} — {label}")
        if required:
            lines.append(f"- 必填：{'、'.join(required)}")
        else:
            lines.append("- 必填：无")
        lines.append(f"- 可选：{'、'.join(optional) if optional else '无'}")
        lines.append("")
    return "\n".join(lines).rstrip()


def _describe_field_type(annotation: Any) -> str:
    """把字段类型注解渲染成一句中文，枚举要把取值全列出来。

    枚举取值必须全列：模型不知道 `scope` 只收四个英文值时，会往里写中文
    （实测写进「全书永久有效」），报错是 `enum：取值不在允许范围内`，
    而用户看不出该填什么。
    """
    args = [arg for arg in get_args(annotation) if arg is not type(None)]
    origin = get_origin(annotation)

    if origin in {Union, UnionType}:
        # `X | None` 只剩一个实际类型，直接描述它；真联合极少见，逐个拼。
        return "或".join(_describe_field_type(arg) for arg in args)
    if origin in {list, set, frozenset, tuple}:
        inner = _describe_field_type(args[0]) if args else "字符串"
        return f"{inner}数组"
    if origin is dict:
        return "字符串字典"
    if isinstance(annotation, type):
        if issubclass(annotation, Enum):
            values = "|".join(str(member.value) for member in annotation)
            return f"只能取 {values}"
        if issubclass(annotation, bool):
            return "布尔"
        if issubclass(annotation, int):
            return "整数"
        if issubclass(annotation, float):
            return "数字"
        if issubclass(annotation, str):
            return "字符串"
        if issubclass(annotation, datetime):
            return "时间"
        if issubclass(annotation, BaseModel):
            return "嵌套对象"
    if args:
        # Annotated[int, Field(ge=1)] 这类，实际类型在第一个参数上。
        return _describe_field_type(args[0])
    return "字符串"


class AssetPayloadError(ValueError):
    """payload 不符合该类型的契约。面向用户的信息必须是中文（规格 23.1）。"""


def payload_model_for(asset_type: AssetType | str) -> type[AssetPayload]:
    """取某类资产的 payload 模型。"""
    try:
        key = AssetType(asset_type)
    except ValueError as exc:
        valid = "、".join(t.value for t in AssetType)
        raise AssetPayloadError(
            f"未知的资产类型「{asset_type}」。规格第 10 章定义了 16 类：{valid}。"
        ) from exc
    return PAYLOAD_MODELS[key]


def validate_payload(asset_type: AssetType | str, payload: dict[str, Any]) -> AssetPayload:
    """按 asset_type 校验 payload，返回已校验的模型实例。

    校验失败抛 `AssetPayloadError`，消息里列出具体哪个字段有问题——
    「payload 校验失败」这种提示对用户毫无帮助（规格 23.1）。
    """
    model = payload_model_for(asset_type)
    try:
        return model.model_validate(payload)
    except AssetPayloadError:
        raise
    except Exception as exc:
        label = ASSET_TYPE_LABELS[AssetType(asset_type)]
        raise AssetPayloadError(
            f"「{label}」的内容不符合契约：{_format_validation_error(exc)}"
        ) from exc


def _format_validation_error(exc: Exception) -> str:
    """把 Pydantic 的错误列表转成中文可读说明。

    Pydantic 的默认英文消息对用户没有帮助，但字段路径有——
    保留路径，把常见的错误类型翻成中文。
    """
    errors = getattr(exc, "errors", None)
    if not callable(errors):
        return str(exc)

    translations = {
        "missing": "缺少必填字段",
        "extra_forbidden": "不认识这个字段（拼写错误？自定义内容请放进 custom_fields）",
        "string_too_short": "内容不能为空",
        "int_parsing": "需要整数",
        "float_parsing": "需要数字",
        "greater_than": "数值过小",
        "greater_than_equal": "数值过小",
        "less_than_equal": "数值过大",
        "enum": "取值不在允许范围内",
    }

    parts: list[str] = []
    for item in errors():
        location = ".".join(str(p) for p in item.get("loc", ())) or "(整体)"
        kind = item.get("type", "")
        message = translations.get(kind)
        if message is None:
            # value_error 是 model_validator 抛的，消息本身已是中文。
            message = str(item.get("msg", "")).removeprefix("Value error, ")
        parts.append(f"{location}：{message}")

    return "；".join(parts)


# ============================================================================
# API 契约（规格 26.3）
# ============================================================================

_DTO = ConfigDict(extra="forbid", protected_namespaces=(), str_strip_whitespace=True)


class AssetCreateRequest(BaseModel):
    """新建资产（规格 26.3 `POST /api/projects/{id}/bible/{asset_type}`）。

    `status` 默认 `candidate`。要直接建 Canon（用户手动表单录入，规格 5.1），
    必须显式传 `status='canon'`——Service 层会要求这是用户动作，
    Agent 走不通这条路（规格最高原则 12）。
    """

    model_config = _DTO

    name: str = Field(min_length=1, max_length=200)
    summary: str | None = Field(default=None, max_length=2000)
    #: 类型专属字段。由 `validate_payload()` 按 asset_type 分派校验。
    payload: dict[str, Any] = Field(default_factory=dict)
    status: AssetStatus = AssetStatus.CANDIDATE
    tags: list[str] = Field(default_factory=list)
    #: 提案来源。Agent 生成 candidate 时填，用户手工录入时留空。
    proposed_by_agent: str | None = None
    proposed_in_run: str | None = None
    #: 建 Canon 时的说明，会写进变更历史。
    reason: str | None = None
    #: 这条设定从第几章起成为事实。
    canon_since_chapter: ChapterNumber | None = None


class AssetUpdateRequest(BaseModel):
    """修改资产（规格 26.3 `PUT /api/bible/{asset_type}/{asset_id}`）。

    只传要改的字段。`payload` 传入时是**整体替换**而非合并——
    合并语义无法表达「删掉某个字段」，且会让校验结果依赖历史状态。

    改 Canon 资产必须给 `reason`：几十章后回看变更历史时，
    没有原因的 Canon 变更等于没有留痕（规格 10.1）。
    """

    model_config = _DTO

    name: str | None = Field(default=None, min_length=1, max_length=200)
    summary: str | None = Field(default=None, max_length=2000)
    payload: dict[str, Any] | None = None
    tags: list[str] | None = None
    reason: str | None = None


class AssetStatusChangeRequest(BaseModel):
    """变更分层（提案接受，规格 26.3 `POST /api/proposals/{id}/accept`）。

    `target_status` 默认 `canon`：接受提案最常见的意图是「确认为事实」。
    接受为「计划」时显式传 `plan`（规格 10.1 允许 candidate → plan）。
    """

    model_config = _DTO

    target_status: AssetStatus = AssetStatus.CANON
    reason: str | None = None
    #: 在哪一章确认的。写进变更历史，便于回溯。
    chapter_id: str | None = None
    canon_since_chapter: ChapterNumber | None = None
    #: 接受时顺带修正内容。用户在确认界面改几个字后直接确认是常见操作。
    payload: dict[str, Any] | None = None


class AssetRejectRequest(BaseModel):
    """拒绝提案（规格 26.3 `POST /api/proposals/{id}/reject`）。

    `reason` 必填。拒绝一条提案而不说为什么，几个月后重新看到
    类似提案时无法判断当初为何否掉——这条记录就白留了。
    """

    model_config = _DTO

    reason: str = Field(min_length=1, max_length=1000)


class AssetDeleteRequest(BaseModel):
    """删除资产（规格 26.3 `DELETE /api/bible/{asset_type}/{asset_id}`）。

    软删除。`bible_assets` 是 `truth_events.subject_id` 与
    `fact_assertions.entity_id` 的上游，两者都是 ON DELETE CASCADE——
    硬删一个角色会静默删掉关于他的全部事实与审计历史。
    """

    model_config = _DTO

    reason: str | None = Field(default=None, max_length=1000)


class AssetView(BaseModel):
    """资产的对外视图。"""

    model_config = _DTO

    asset_id: str
    project_id: str
    asset_type: AssetType
    name: str
    summary: str | None
    payload: dict[str, Any]
    status: AssetStatus
    lifecycle: AssetLifecycle
    proposed_by_agent: str | None
    proposed_in_run: str | None
    canon_since_chapter: int | None
    tags: list[str]
    created_at: datetime | None = None
    updated_at: datetime | None = None
    #: 这条资产当前允许迁移到哪些层。UI 用它决定显示哪些按钮，
    #: 而不是在前端复制一份迁移规则（复制就会与后端不同步）。
    allowed_transitions: list[AssetStatus] = Field(default_factory=list)
    #: 是否会进入生成上下文（规格 10.1 表格第 4 列）。
    affects_generation: bool = False


class AssetHistoryEntry(BaseModel):
    """一条变更记录（规格 26.3 `GET /api/bible/{type}/{id}/history`）。"""

    model_config = _DTO

    history_id: str
    change_type: Literal["create", "update", "status_change", "delete"]
    old_status: AssetStatus | None
    new_status: AssetStatus | None
    #: 谁改的。`state_manager` 表示 Agent 提案落库这类非用户直接动作。
    changed_by: Literal["user", "state_manager", "import"]
    reason: str | None
    chapter_id: str | None
    changed_at: datetime
    #: 内容是否发生了变化。前端据此决定是否显示 diff 入口。
    payload_changed: bool = False


class AssetTypeSummary(BaseModel):
    """某类资产的数量统计。UI 左栏的树形浏览器用它显示计数。"""

    model_config = _DTO

    asset_type: AssetType
    label: str
    canon_count: int = 0
    plan_count: int = 0
    candidate_count: int = 0

    @property
    def total(self) -> int:
        return self.canon_count + self.plan_count + self.candidate_count


class TagSummary(BaseModel):
    """标签及其使用次数（规格 11.2 标签命中检索的入口）。"""

    model_config = _DTO

    tag: str
    asset_count: int
