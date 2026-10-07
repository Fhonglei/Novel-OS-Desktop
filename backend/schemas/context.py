"""ContextPacket 契约。

规格依据：
- 第 11.2 节：固定检索规则，10 类来源的注入顺序与优先级。
- 第 11.3 节：ContextPacket 字段清单。
- 第 11.4 节：预算规则，超预算时从后往前裁剪，第 1、2 项不可裁剪。
- 第 10.1 节：canon 最高优先级；plan 次之且需标注可被推翻；candidate 不注入。
- 第 3.4 节：模型上下文长度不足时必须压缩或阻止任务。
设计依据：docs/phase-0-design.md 第 6.1 项。

## 枚举顺序即注入优先级

`ContextSourceType` 的成员顺序**就是**规格 11.2 的注入顺序。裁剪时从末尾
弹出，所以不需要另一张优先级表——两处定义必然不同步，一处定义不会。

## 校验器是最后一道闸门

`ContextPacket` 的 model_validator 拒绝构造违反规格的对象：不可裁剪项出现在
`truncated_sources` 里、section 顺序错乱、`total_tokens` 与各段之和不符、
总量超预算、manifest 里出现 candidate。Builder 写出这类 bug 时会直接抛异常，
而不是静默落库然后在几十章后表现为「生成时忘了我的红线」。
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from utils.tokens import normalize_for_hash

#: Context Builder 的契约版本。写进 ContextPacket 的 builder_version
#: （与估算器版本一起），让「为什么同一章两次组装结果不同」可追溯。
#: 改动注入顺序、渲染格式或裁剪算法都必须改这个值。
#:
#: ctx-2：第 9 类由「只有最近 N 章全文」扩成三段——最近 N 章全文、
#: 本卷内更早各章的 `chapters.summary`、之前各卷的 `volumes.summary`。
#: 取数范围、source_id 格式与渲染文本三者都变了，因此必须升版本。
#: 缓存键里含 builder_version（`context_builder._request_key`），
#: 所以升版本天然让 ctx-1 的旧 packet 不再被复用，不需要清 context_cache 表。
BUILDER_CONTRACT_VERSION = "ctx-4"


class ContextSourceType(str, Enum):
    """规格 11.2 的 10 类来源。**成员顺序即注入优先级。**

    | # | 取值 | 规格 11.2 原文 |
    | --- | --- | --- |
    | 1 | `redline` | 红线与禁止项，永远注入，不可裁剪 |
    | 2 | `chapter_goal` | 当前章节目标与单章纲，永远注入 |
    | 3 | `lorebook_tagged` | 标签命中的 Lorebook，按 weight 降序 |
    | 4 | `lorebook_always_on` | always_on 的 Lorebook，按 weight 降序 |
    | 5 | `character_canon` | 本章出场角色 Canon，含知识状态 |
    | 6 | `world_rule` | 相关世界规则约束 |
    | 7 | `foreshadow_due` | 到期或临近到期的伏笔 |
    | 8 | `narrative_line` | 相关叙事线状态 |
    | 9 | `rolling_summary` | 滚动摘要 + 最近 N 章原文尾部 |
    | 10 | `semantic_search` | 语义检索补充，可选，仅在预算有余时 |

    规格 11.2 末句：「标签命中优先于语义检索。语义检索只是补充，
    绝不能替代标签与 Canon。」这一点由第 3 项排在第 10 项之前落地——
    裁剪从末尾开始，语义检索必然先被丢掉。

    第 9 项内部还有三个粒度（最近 N 章全文、本卷内更早各章的摘要、
    之前各卷的卷摘要），用 `group_priority` 分层，不额外占枚举成员——
    三者相对第 8 与第 10 项的位置完全一致，拆成三个成员会让
    「10 类来源」与规格对不上。见 `context_builder._ROLLING_TIER_*`。
    """

    REDLINE = "redline"
    CHAPTER_GOAL = "chapter_goal"
    LOREBOOK_TAGGED = "lorebook_tagged"
    LOREBOOK_ALWAYS_ON = "lorebook_always_on"
    CHARACTER_CANON = "character_canon"
    WORLD_RULE = "world_rule"
    FORESHADOW_DUE = "foreshadow_due"
    NARRATIVE_LINE = "narrative_line"
    ROLLING_SUMMARY = "rolling_summary"
    SEMANTIC_SEARCH = "semantic_search"
    EXTERNAL_REFERENCE = "external_reference"


#: 注入顺序号，1 起算。由枚举定义顺序推导，不手写。
SOURCE_ORDER: dict[ContextSourceType, int] = {
    kind: index for index, kind in enumerate(ContextSourceType, start=1)
}

#: 中文标签。渲染进 prompt 的段落标题，也用于 UI 与错误信息（规格 30.5）。
SOURCE_LABELS: dict[ContextSourceType, str] = {
    ContextSourceType.REDLINE: "红线与禁止项",
    ContextSourceType.CHAPTER_GOAL: "本章目标与单章纲",
    ContextSourceType.LOREBOOK_TAGGED: "标签命中的设定条目",
    ContextSourceType.LOREBOOK_ALWAYS_ON: "常驻设定条目",
    ContextSourceType.CHARACTER_CANON: "出场角色设定与知识状态",
    ContextSourceType.WORLD_RULE: "世界规则约束",
    ContextSourceType.FORESHADOW_DUE: "到期或临近到期的伏笔",
    ContextSourceType.NARRATIVE_LINE: "叙事线状态",
    ContextSourceType.ROLLING_SUMMARY: "前情摘要与最近正文",
    ContextSourceType.SEMANTIC_SEARCH: "语义检索补充",
    ContextSourceType.EXTERNAL_REFERENCE: "本章外部参考（非正式事实）",
}

#: 不可裁剪的来源（规格 11.4：第 1 和第 2 项不可裁剪）。
#:
#: 丢掉红线意味着可能违反用户明确设定的禁止项；丢掉章节目标意味着
#: 模型不知道这一章要写什么。两者被裁剪都不是「质量下降」而是「跑错了」。
UNTRIMMABLE: frozenset[ContextSourceType] = frozenset(
    {ContextSourceType.REDLINE, ContextSourceType.CHAPTER_GOAL}
)

#: 允许尾部截断的来源。其余类型只能整条丢弃。
#:
#: 规格 11.2 第 9 项写的是「滚动摘要 + 最近 N 章原文**尾部**」——
#: 尾部截断本来就是这一项的语义，越靠近当前章的内容越相关。
#:
#: 离散记录（Lorebook 条目、角色 Canon、世界规则、语义补充）不在此列：
#: 截半张角色卡比不给更糟，模型会拿着不完整的设定当完整的用。
PARTIALLY_TRUNCATABLE: frozenset[ContextSourceType] = frozenset(
    {ContextSourceType.ROLLING_SUMMARY}
)

#: plan 层内容的注入标注（规格 10.1：plan「是，但可被推翻」）。
#:
#: 不标注的后果：模型把「打算让他在第 30 章叛变」当成既定事实来写，
#: 而用户其实还没决定。这个前缀直接进 prompt 文本，因此会跟着
#: content_hash 一起被固定下来——改动它等于改变注入内容。
PLAN_ANNOTATION = "【计划中，可被推翻】"

#: 数据源不可用的原因。规格 23.1 禁止静默失败：某类来源没能注入时，
#: 必须在 manifest 里说清为什么，而不是让它悄悄消失。
UnavailableReason = Literal[
    "not_configured",     # 未配置（如 embedding 槽位未绑定）
    "no_data",            # 项目里没有这类数据
    "unverified_summary", # 历史摘要没有可核对的正文证据
    "stale_summary",      # 正文、摘要或证据已变化，原验证失效
    "deferred_phase",     # 功能属后续阶段
    "disabled_by_user",   # 用户显式关闭
]

_DTO = ConfigDict(extra="forbid", protected_namespaces=(), str_strip_whitespace=False)


# ============================================================================
# section
# ============================================================================


class ContextSection(BaseModel):
    """一段注入内容（规格 11.3 的 `sections`）。

    **一条记录一段。** 一个角色、一条 Lorebook、一章正文各占一段。
    这样裁剪能按记录粒度丢弃，manifest 也能精确到「丢的是哪一条」。

    注意 `str_strip_whitespace=False`：`content` 是要进 prompt 的文本，
    去掉首尾空白会改变注入内容，从而改变 content_hash。
    """

    model_config = _DTO

    source_type: ContextSourceType
    #: 来源记录的 id（asset_id / entry_id / chapter_id）。
    #: 合成段落（如「最近 3 章」的整体摘要）可以为 None。
    source_id: str | None = None
    #: 已渲染好的注入文本，含 plan 标注。
    content: str
    token_count: int = Field(ge=0)
    #: 分层。canon 或 plan——candidate 不该出现在任何 section 里
    #: （规格最高原则 17），`ContextPacket` 的校验器会拦住。
    status: Literal["canon", "plan", "reference", "instruction"] = "canon"
    #: 组内优先级，越小越先注入。Lorebook 用负权重（weight 1000 → -1000），
    #: 最近章节用负章节号，这样「组内高优先级在前」与
    #: 「裁剪从末尾弹出低优先级」是同一个机制。
    group_priority: int = 0
    #: 是否被尾部截断过。UI 要能告诉用户「这段不完整」。
    truncated: bool = False

    @property
    def source_order(self) -> int:
        return SOURCE_ORDER[self.source_type]

    @property
    def sort_key(self) -> tuple[int, int, str]:
        """排序键：(来源顺序, 组内优先级, source_id)。

        末位带 source_id 是为了让同优先级记录的顺序稳定——
        否则两次组装可能产生不同的 content_hash，缓存与复现都会失效。
        """
        return (self.source_order, self.group_priority, self.source_id or "")

    @property
    def is_untrimmable(self) -> bool:
        return self.source_type in UNTRIMMABLE


TruncationReason = Literal[
    "budget_exceeded",       # 总量超预算（规格 11.4）
    "max_tokens_per_entry",  # 超过该 Lorebook 条目自身的 max_tokens（规格 11.1）
    "disabled",              # 条目被禁用
]


class TruncatedSource(BaseModel):
    """一条被裁剪的来源（规格 11.3 的 `truncated_sources`）。

    规格 11.4：「任何裁剪必须记录到 truncated_sources，并在 UI 可见。」

    字段要足够让用户判断「丢掉的这条重要吗」：是哪条记录、丢了多少 token、
    为什么丢、是整条丢还是只截了尾部。
    """

    model_config = _DTO

    source_type: ContextSourceType
    source_id: str | None = None
    #: 记录标题，让用户不必拿 id 去查是哪一条。
    label: str | None = None
    reason: TruncationReason
    dropped_tokens: int = Field(ge=0)
    #: True 表示整条丢弃，False 表示只截断了尾部、仍有部分注入。
    dropped_entirely: bool = True


class SourceManifestEntry(BaseModel):
    """完整来源清单里的一条（规格 11.3 的 `source_manifest`）。

    规格 11.3 要求这是**完整**来源清单，用于溯源。因此被裁剪掉的来源
    也必须出现在这里——「为什么这次生成没用上那条设定」只能靠它回答。
    """

    model_config = _DTO

    source_type: ContextSourceType
    source_id: str | None = None
    label: str | None = None
    status: Literal["canon", "plan", "reference", "instruction"] | None = None
    #: 裁剪前的原始 token 数。
    original_tokens: int = Field(ge=0)
    injected: bool
    #: 在 `sections` 里的下标。未注入时为 None。
    section_index: int | None = None
    #: 未注入或被截断的原因。
    excluded_reason: TruncationReason | UnavailableReason | None = None
    #: 这条原因的中文说明：发生了什么、可以怎么做（规格 23.1）。
    #
    # 光有 `excluded_reason` 不够用。它是枚举，只有四个字面量
    # （`not_configured` / `no_data` / `deferred_phase` / `disabled_by_user`），
    # 而同一个 `no_data` 背后可能是「这一章还没写目标」，也可能是
    # 「索引里有几条已经不该注入了、重建一次能清掉」——用户要做的事完全不同。
    # Builder 一直在算这段文字，但此前没有字段承载，写完就被丢掉了。
    excluded_detail: str | None = None

    @model_validator(mode="after")
    def check_reason_consistency(self) -> SourceManifestEntry:
        """未注入必须给原因，已注入且完整不该有原因。

        没有这条校验，manifest 会退化成「有些条目没说为什么」，
        而那恰恰是用户最需要答案的情况（规格 23.1 禁止静默失败）。
        """
        if not self.injected and self.excluded_reason is None:
            raise ValueError(
                f"来源 {self.source_type.value}/{self.source_id} 未注入但没有说明原因。"
                "规格 23.1 不允许静默失败。"
            )
        if self.injected and self.section_index is None:
            raise ValueError(
                f"来源 {self.source_type.value}/{self.source_id} 标为已注入，"
                "但没有给出它在 sections 里的下标。"
            )
        return self


# ============================================================================
# 预算
# ============================================================================


class BudgetSource(str, Enum):
    """预算是哪一级定的（规格 11.4）。

    与 `ResolvedBy` 同样的用途：让用户能回答「为什么这次上下文只有 8000
    token」，而不是面对一个来源不明的数字。
    """

    EXPLICIT = "explicit"            # 调用方显式指定
    CAPABILITY_SLOT = "capability_slot"  # capability_bindings.context_budget
    MODEL_WINDOW = "model_window"    # 从模型上下文窗口推算
    FALLBACK = "fallback"            # 都没有，用保守兜底值


#: 兜底预算。取值偏小是刻意的：没有任何配置依据时，宁可注入得少一点，
#: 也不要拿一个乐观的大数字去撞模型窗口，让请求在上游失败。
FALLBACK_BUDGET_TOKENS = 8_000

#: 从模型上下文窗口推算预算时留给输出与 prompt 骨架的比例。
#:
#: 上下文窗口是输入加输出的总量。正文写手一章要输出两三千字
#: （规格 29.2 chapter_target_words），再加 prompt 模板、schema 说明、
#: 多轮修订的历史，留 40% 是个保守的估计。
MODEL_WINDOW_RESERVE_RATIO = 0.40


class BudgetPlan(BaseModel):
    """本次组装的预算及其来源（规格 11.4）。"""

    model_config = _DTO

    budget_limit: int = Field(gt=0)
    source: BudgetSource
    #: 按哪个能力槽位取的预算。显式指定或兜底时为 None。
    capability_slot: str | None = None
    #: 该槽位绑定模型的上下文窗口。未绑定模型时为 None。
    model_context_window: int | None = None
    #: 面向用户的中文说明，解释这个数字从哪来。
    note: str


# ============================================================================
# ContextPacket
# ============================================================================


class ContextPacket(BaseModel):
    """组装好的上下文（规格 11.3）。

    字段与规格 11.3 逐项对应。校验器保证任何构造出来的实例都不违反
    规格 11.2 与 11.4——见类文档末尾。

    ## 对话模式（chapter_id=None）

    对话模式用于非章节场景（如对话、brainstorm），此时 chapter_id=None：

    - 红线按 project.current_progress_chapter 解析
    - 章节目标、大纲、伏笔、叙事线、滚动摘要、最近章节均不注入
    - 只包含：红线、Lorebook、角色 Canon、世界规则
    - 对话历史不进 sections，由调用方在 prompt 中单独处理
    - 缓存键用 "chat" 标识，与章节模式隔离

    章节模式与对话模式共用同一 ContextPacket 结构，通过 chapter_id
    是否为 None 区分。
    """

    model_config = ConfigDict(
        extra="forbid",
        protected_namespaces=(),
        str_strip_whitespace=False,
        frozen=True,
    )

    packet_id: str
    project_id: str
    chapter_id: str | None = None
    job_id: str | None = None
    sections: list[ContextSection] = Field(default_factory=list)
    total_tokens: int = Field(ge=0)
    budget_limit: int = Field(gt=0)
    truncated_sources: list[TruncatedSource] = Field(default_factory=list)
    #: 完整来源清单，含被裁剪的（规格 11.3）。
    source_manifest: list[SourceManifestEntry] = Field(default_factory=list)
    #: 对 sections 求的 SHA256，用于缓存与复现（规格 11.3）。
    content_hash: str
    built_at: datetime
    #: 契约版本 + 估算器版本，例如 `ctx-1/heuristic-1`。
    builder_version: str
    #: 预算来源，便于 UI 解释这个数字。
    budget_plan: BudgetPlan | None = None

    # ---------- 校验器：规格的最后一道闸门 ----------

    @model_validator(mode="after")
    def check_untrimmable_not_trimmed(self) -> ContextPacket:
        """红线与章节目标被裁剪就是 Builder 的实现错误（规格 11.4）。"""
        trimmed = {t.source_type for t in self.truncated_sources}
        violated = trimmed & UNTRIMMABLE
        if violated:
            names = "、".join(SOURCE_LABELS[v] for v in sorted(violated, key=lambda s: SOURCE_ORDER[s]))
            raise ValueError(
                f"来源「{names}」不可裁剪，违反规格 11.4。"
                "这是 Context Builder 的实现错误，不是配置问题。"
            )
        return self

    @model_validator(mode="after")
    def check_sections_in_spec_order(self) -> ContextPacket:
        """section 顺序必须严格符合规格 11.2 的固定注入顺序。

        规格 11.2 开头：「必须按以下固定顺序与优先级注入，
        不得让模型自由决定。」顺序错了等于没有固定顺序。
        """
        keys = [section.sort_key for section in self.sections]
        if keys != sorted(keys):
            actual = " → ".join(
                f"{s.source_order}:{s.source_type.value}" for s in self.sections
            )
            raise ValueError(
                "sections 未按规格 11.2 的固定注入顺序排列。实际顺序："
                f"{actual}"
            )
        return self

    @model_validator(mode="after")
    def check_total_matches_sections(self) -> ContextPacket:
        """total_tokens 必须等于各段之和。

        裁剪后忘了重算总量，预算判定就会基于一个错误的数字——
        既可能白裁一堆内容，也可能超预算却以为没超。
        """
        expected = sum(section.token_count for section in self.sections)
        if self.total_tokens != expected:
            raise ValueError(
                f"total_tokens（{self.total_tokens}）与各段之和（{expected}）不符。"
                "裁剪后必须重算总量。"
            )
        return self

    @model_validator(mode="after")
    def check_within_budget(self) -> ContextPacket:
        """总量不得超预算（规格 11.4）。

        唯一的例外由 Builder 负责：不可裁剪项本身就超预算时，
        Builder 必须抛异常阻断任务（规格 3.4），而不是产出一个超预算的
        ContextPacket 让上游去撞模型窗口。
        """
        if self.total_tokens > self.budget_limit:
            raise ValueError(
                f"总量 {self.total_tokens} 超过预算上限 {self.budget_limit}。"
                "超预算时必须裁剪，无法裁剪时必须阻断任务（规格 11.4、3.4）。"
            )
        return self

    @model_validator(mode="after")
    def check_no_candidate_content(self) -> ContextPacket:
        """candidate 绝不进上下文（规格最高原则 17）。

        `ContextSection.status` 的类型已经排除了 candidate，这条校验守的是
        manifest：如果 Builder 把一条 candidate 记录进了清单并标为已注入，
        说明取数路径用错了 Repository 方法。
        """
        leaked = [
            entry
            for entry in self.source_manifest
            if entry.injected and entry.status not in ("canon", "plan", "reference", "instruction", None)
        ]
        if leaked:
            ids = "、".join(str(e.source_id) for e in leaked)
            raise ValueError(
                f"来源 {ids} 的分层不是 canon 或 plan 却被注入。"
                "待确认提案绝不能进入上下文（规格最高原则 17）。"
            )
        return self

    # ---------- 便捷属性 ----------

    @property
    def budget_used_ratio(self) -> float:
        return self.total_tokens / self.budget_limit if self.budget_limit else 0.0

    @property
    def has_truncation(self) -> bool:
        return bool(self.truncated_sources)

    def sections_of(self, source_type: ContextSourceType) -> list[ContextSection]:
        return [s for s in self.sections if s.source_type is source_type]

    def render(self) -> str:
        """拼成最终注入文本。

        每类来源加一个中文小标题，让模型能区分「这是红线」与
        「这是前情摘要」。同一类的多条记录合在一个标题下。

        这是唯一产出完整 prompt 文本的地方。**返回值不得写入日志**
        （规格 19.3：不记录完整 prompt 与完整正文）。
        """
        blocks: list[str] = []
        current_type: ContextSourceType | None = None

        for section in self._sections_in_reading_order():
            if section.source_type is not current_type:
                blocks.append(f"## {SOURCE_LABELS[section.source_type]}")
                current_type = section.source_type
            blocks.append(section.content)

        return "\n\n".join(blocks)

    def _sections_in_reading_order(self) -> list[ContextSection]:
        """注入文本里的段落次序：滚动摘要一类改成按时间正序。

        `sections` 里滚动摘要是**从近到远**排的——group_priority 一个数同时管
        注入顺序与裁剪顺序，而裁剪必须先丢最旧的（见 context_builder 第 9 类的
        说明）。那个顺序要留着：它是裁剪与哈希的依据，也受顺序校验约束。

        但原样拼进 prompt，最早一章的结尾就成了离写作位置最近的正文。真实模型
        长跑第 3 章，上下文里第 2 章在前、第 1 章在后，第 1 章正文停在「他没有
        回头」，写手就从那里接着写，把第 2 章的情节整个重演了一遍。每段自带
        章号不够：模型续写时看的是紧挨着的那段文字，不是标题里的数字。

        所以只在渲染时把这一类整段倒过来：卷摘要 → 各章摘要 → 最近正文，
        各层内部也由远到近，上一章的结尾落在前情的最后。
        """
        ordered = list(self.sections)
        indices = [
            i for i, s in enumerate(ordered)
            if s.source_type is ContextSourceType.ROLLING_SUMMARY
        ]
        if len(indices) > 1:
            # 同类段落在 sections 里是连续的（顺序校验保证），整段反转即可。
            start, end = indices[0], indices[-1] + 1
            ordered[start:end] = ordered[start:end][::-1]
        return ordered

    def describe_for_log(self) -> str:
        """可安全写入日志的摘要（规格 19.3）。

        只有计数与哈希，没有任何正文片段。
        """
        by_type: dict[str, int] = {}
        for section in self.sections:
            by_type[section.source_type.value] = by_type.get(section.source_type.value, 0) + 1
        parts = " ".join(f"{k}={v}" for k, v in sorted(by_type.items()))
        return (
            f"packet={self.packet_id[:12]} tokens={self.total_tokens}/{self.budget_limit} "
            f"sections={len(self.sections)} trimmed={len(self.truncated_sources)} "
            f"hash={self.content_hash[:19]} [{parts}]"
        )


def compute_content_hash(sections: list[ContextSection]) -> str:
    """对 sections 求 SHA256（规格 11.3 的 `content_hash`）。

    哈希输入是每段的 `(source_type, source_id, content)` 三元组。
    **不含** token_count 与 group_priority：前者是估算值，换估算器不该让
    「内容相同」变成「内容不同」；后者只影响排序，而排序已经由拼接顺序体现。

    文本先过 `normalize_for_hash()` 统一换行与 Unicode 形态，
    避免同一份内容经不同路径（粘贴、导入、数据库往返）算出不同哈希。
    """
    digest = hashlib.sha256()
    for section in sections:
        digest.update(section.source_type.value.encode("utf-8"))
        digest.update(b"\x00")
        digest.update((section.source_id or "").encode("utf-8"))
        digest.update(b"\x00")
        digest.update(normalize_for_hash(section.content).encode("utf-8"))
        digest.update(b"\x1e")
    return f"sha256:{digest.hexdigest()}"


# ============================================================================
# API 契约
# ============================================================================


class ContextBuildRequest(BaseModel):
    """组装一次上下文（预览用）。

    正式生成路径由 Phase 7 的 LangGraph 节点直接调 Builder，不经 HTTP。
    这个接口的用途是让用户在生成前看到「这一章会注入什么」——
    规格 18.1 右栏的「上下文来源清单」。
    """

    model_config = _DTO

    chapter_id: str
    #: 按哪个 Agent 的能力槽位取预算（规格 11.4）。
    agent_id: str | None = None
    #: 显式预算上限，优先于槽位。用于预览不同预算下的裁剪结果。
    budget_limit: int | None = Field(default=None, gt=0)
    #: 触发标签。留空时按本章出场角色的标签自动推导。
    tags: list[str] = Field(default_factory=list)
    #: 注入最近几章的正文尾部（规格 11.2 第 9 项的 N）。
    recent_chapter_count: int = Field(default=2, ge=0, le=10)
    #: 伏笔提前提醒的章数窗口。
    foreshadow_lookahead: int = Field(default=10, ge=0, le=100)
    #: 是否把组装结果落库。预览默认落库，因为规格 11.3 要求 packet 可溯源，
    #: 而「用户看过但没存」会让事后排查少一环。
    persist: bool = True


class ContextPacketSummary(BaseModel):
    """packet 列表项，不含正文。

    列表接口不返回 sections：一份 packet 的内容可能有几万字，
    列出十份就是几 MB。
    """

    model_config = _DTO

    packet_id: str
    project_id: str
    chapter_id: str | None
    job_id: str | None
    total_tokens: int
    budget_limit: int
    section_count: int
    truncated_count: int
    content_hash: str
    builder_version: str
    built_at: datetime


class SourceTypeBreakdown(BaseModel):
    """按来源类型的用量分解。UI 右栏的「上下文来源清单」用它。"""

    model_config = _DTO

    source_type: ContextSourceType
    label: str
    order: int
    section_count: int
    token_count: int
    truncated_count: int
    untrimmable: bool


def breakdown_by_source(packet: ContextPacket) -> list[SourceTypeBreakdown]:
    """把 packet 按来源类型分解。

    返回**全部 10 类**，含数量为 0 的——UI 要显示完整的注入顺序，
    否则用户看不出「语义检索这次没启用」。
    """
    trimmed_counts: dict[ContextSourceType, int] = {}
    for item in packet.truncated_sources:
        trimmed_counts[item.source_type] = trimmed_counts.get(item.source_type, 0) + 1

    result: list[SourceTypeBreakdown] = []
    for kind in ContextSourceType:
        sections = packet.sections_of(kind)
        result.append(
            SourceTypeBreakdown(
                source_type=kind,
                label=SOURCE_LABELS[kind],
                order=SOURCE_ORDER[kind],
                section_count=len(sections),
                token_count=sum(s.token_count for s in sections),
                truncated_count=trimmed_counts.get(kind, 0),
                untrimmable=kind in UNTRIMMABLE,
            )
        )
    return result
