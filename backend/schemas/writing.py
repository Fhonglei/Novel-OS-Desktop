"""写作质量链路的输出契约（规格 8.1 第 4-15 步、增补文档 B1/B2/B4/B5）。

本模块收拢章节生成主干里「Agent 产出什么」的全部契约：蓝图、节奏、伏笔、
约束、正文、审校、AI 味、命名、修订、终止判定。

## 为什么集中在一个模块

这些契约互相引用（`ChapterBlueprint.reader_pull` 与 `PacingPlan.hook_assessment`
是同一件事的计划端与结果端，见增补文档 4.4），而且 B1 网关、B2 终止条件、
B4 的 `finding_kind` 三者共同决定一次修订循环怎么退出。拆散到多个模块后，
「计划说 strong 实际 weak」这类跨契约判定要靠 import 链拼起来，
容易演化成两处各写一份枚举。

## 与数据库的关系

`Finding` 的字段与 `findings` 表（002 迁移 + 009 迁移的 `finding_kind`）对齐。
`severity` 保持 blocker / major / minor 三档不变——8.3 的「连续两轮 blocker
未下降」拿它算数，动它会连带炸掉终止条件（增补文档 4.3 明确禁止加档）。
平庸维度走正交的 `finding_kind`。
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from schemas.facts import TruthEvent

#: 本模块所有契约共用的配置。`extra="forbid"`：Agent 返回了未声明的字段
#: 当场失败，而不是静默丢弃——静默丢弃会让「模型漏填了 reader_pull」
#: 表现为「网关说缺字段但 Agent 日志显示它填了」。
_CONTRACT = ConfigDict(extra="forbid")

#: 插入类补丁的 replacement_text 字数上限。
#:
#: 只对零宽区间（插入）生效，见 `RevisionPatch.validate_span`。设这个上限的
#: 理由不是「插入不该长」，而是**插入没有 original_text 给它定尺寸**：一个
#: start=0/end=0 的补丁配上三千字新文，形式上是一处定点插入，实质是整章生成
#: 绕开了正文生成通路（那条路有蓝图、审校与人审网关）。
#:
#: 取 2000 字：中文一个自然段落通常两三百字，续写一次给几段是合理的；
#: 到两千字已经是半章，那种篇幅应该走章节生成。
#:
#: 定义位置在文件顶部而不是 `RevisionPatch` 旁边：`ProseContinuation` 的
#: `max_length` 也引用它（两边必须同一个数，否则模型写出来的长度会通过 Agent
#: 校验但被补丁层拒掉），而那个类在前面。
INSERTION_MAX_CHARS = 2000


class HookType(str, Enum):
    """章末钩子类型（增补文档 4.1 的 5 类）。

    B1 的第 4 条否决规则按它统计「连续三章相同」，因此取值必须封闭：
    自由文本会让 same_type_streak 永远算不出 3。
    """

    SUSPENSE = "suspense"
    CRISIS = "crisis"
    TWIST = "twist"
    PROMISE = "promise"
    EMOTION = "emotion"


#: HookType 的中文标签。网关拒绝理由要写中文（规格 23.1），
#: 而中文名不能在 prompt、网关、UI 三处各抄一份。
HOOK_TYPE_LABELS: dict[HookType, str] = {
    HookType.SUSPENSE: "悬念",
    HookType.CRISIS: "危机",
    HookType.TWIST: "反转",
    HookType.PROMISE: "承诺",
    HookType.EMOTION: "情绪",
}


class QuestionResolution(str, Enum):
    """本章疑问的处理方式（增补文档 4.1 的 question_resolution）。

    三取值不是修辞上的区分：B1 第 3 条否决规则只在「已解答」时要求
    ending_hook 非空——部分解答与升级本身就留着驱动力。
    """

    RESOLVED = "resolved"
    PARTIAL = "partial"
    ESCALATED = "escalated"


class HookStrength(str, Enum):
    """钩子强度自评（增补文档 4.4 的 strength）。"""

    STRONG = "strong"
    MODERATE = "moderate"
    WEAK = "weak"


class ReaderPull(BaseModel):
    """读者驱动力字段组（增补文档 4.1，落在 ChapterBlueprint 上）。

    六个字段全部必填且非空——B1 第 1 条否决规则就是查这个。
    用 `min_length=1` 而不是在网关里查空串：契约层能挡住的，
    不要留到网关才发现（那时已经烧掉一次 Planning Crew 的 token）。

    `expectation_curve` 是规格增补 4.1 列出的第 6 个字段。它不参与
    5 条否决规则的任何一条，但仍必填：缺了它，蓝图里就没有「期待怎么
    被吊起与满足」的显式说明，写手只能自己猜。
    """

    model_config = _CONTRACT

    #: 开篇 200 字内抓住读者的具体手段。B1 第 4 条查它是否空泛。
    opening_hook: str = Field(min_length=1, max_length=2000)
    #: 本章向读者提出的疑问。B1 第 2 条与上一章比对它。
    central_question: str = Field(min_length=1, max_length=2000)
    #: 该疑问在本章的处理方式。
    question_resolution: QuestionResolution
    #: 章末钩子的具体内容（计划端；结果端见 HookAssessment.hook_text）。
    ending_hook: str = Field(default="", max_length=2000)
    #: 章末钩子类型（计划端）。
    hook_type: HookType
    #: 读者期待如何被吊起与满足的一句话说明。
    expectation_curve: str = Field(min_length=1, max_length=2000)


class ChapterBlueprint(BaseModel):
    """章节蓝图（Planning Crew 的收敛输出，增补文档 4.1）。

    W23 已有 `scene_list / key_beats / chapter_goal` 三个必填字段；
    W24 新增 `reader_pull`（B1 要求）。
    """

    model_config = _CONTRACT

    scene_list: list[dict[str, Any]] = Field(min_length=1)
    key_beats: list[str] = Field(min_length=1)
    chapter_goal: str = Field(min_length=1, max_length=5000)
    #: B1 要求的读者驱动力字段组。必填——Planning Crew 不输出它，网关就拒。
    reader_pull: ReaderPull


class HookAssessment(BaseModel):
    """章末钩子强度评估（增补文档 4.4，落在 PacingPlan 上，结果端）。

    与 ReaderPull 的计划端对比：蓝图说 strong，成文后 weak，
    就是一条有价值的 Finding（执笔未落实规划）。
    """

    model_config = _CONTRACT

    #: 章末钩子的实际文本（正文里的）。
    hook_text: str = Field(default="", max_length=5000)
    #: 钩子类型（结果端）。
    hook_type: HookType
    #: 强度自评（B5 的核心字段）。
    strength: HookStrength
    #: 强度判定理由（中文，供审校与 UI 展示）。
    reason: str = Field(default="", max_length=2000)
    #: 该 hook_type 已经连续用了几章。B1 第 4 条否决规则读它。
    same_type_streak: int = Field(default=1, ge=1)


class PacingPlan(BaseModel):
    """节奏计划（pacing_controller Agent 的输出，增补文档 4.4）。

    W23 已有 `tension_curve / hook`；W24 新增 `hook_assessment`（B5 字段）。
    兼容原有字段：旧 Fake 测试填的 hook 字符串不受影响。
    """

    model_config = ConfigDict(extra="allow")  # 允许旧字段透传

    #: 张力曲线（0-1 的列表，长度与场景数相同）。
    tension_curve: list[float] = Field(default_factory=list)
    #: B5 的钩子强度自评（结果端）。Agent 填完整版，旧 Fake 可以不填。
    hook_assessment: HookAssessment | None = None


class ForeshadowItem(BaseModel):
    """一个伏笔条目（增补文档 6.3 的伏笔管理）。"""

    model_config = _CONTRACT

    foreshadow_id: str = Field(default="", max_length=200)
    #: 本章要埋（plant）的还是要回收（payoff）的？
    action: str = Field(default="plant", pattern="^(plant|payoff)$")
    description: str = Field(min_length=1, max_length=2000)
    #: 计划回收的章节窗口（仅 plant 时有意义）。
    payoff_window: str = Field(default="", max_length=200)


class ForeshadowPlan(BaseModel):
    """伏笔计划（foreshadow_tracker Agent 的输出）。

    W23 已有 `plant / payoff` 字段（list[str]）。W24 保持兼容，
    同时允许更细的 ForeshadowItem 结构。
    """

    model_config = ConfigDict(extra="allow")

    plant: list[str] = Field(default_factory=list)
    payoff: list[str] = Field(default_factory=list)
    items: list[ForeshadowItem] = Field(default_factory=list)


class ConstraintItem(BaseModel):
    """一条约束（character_keeper / worldbuilding_keeper 的输出条目）。"""

    model_config = _CONTRACT

    kind: str = Field(min_length=1, max_length=100)
    rule: str = Field(min_length=1, max_length=2000)
    #: 违反此约束时的严重程度（供后续排序）。
    severity: str = Field(default="major", pattern="^(blocker|major|minor)$")


class ConstraintPlan(BaseModel):
    """单个 keeper 的结构化约束集合。"""

    model_config = _CONTRACT

    items: list[ConstraintItem]


# ============================================================================
# 正文写手
# ============================================================================


class ProseDraft(BaseModel):
    """正文初稿（write_prose 节点的输出）。"""

    model_config = _CONTRACT

    content: str = Field(min_length=1)
    word_count: int = Field(ge=0)
    #: 段落数，供节奏评估用。
    paragraph_count: int = Field(default=0, ge=0)


class SummaryEvidence(BaseModel):
    """模型选取的完整原文段落；字符位置使用从零开始的半开区间。"""

    model_config = _CONTRACT

    quote: str = Field(min_length=1, max_length=2400)
    span_start: int | None = Field(default=None, ge=0)
    span_end: int | None = Field(default=None, ge=0)


class ChapterSummary(BaseModel):
    """章节或选区的摘要（summarize 节点的输出，规格 7.4 摘要 Agent）。

    ## 为什么不直接写 `chapters.summary`

    那个字段的语义是「**已提交**正文的派生物」——`save_chapter_summary` 的
    注释写明了这一点，提交后闭环负责写它。而工具栏的「总结」跑的是**草稿**。

    工具栏结果只展示；提交后路径会保留展示摘要，并核对 evidence 后另存
    原文摘录记忆。自由 summary/key_points 不得直接进入后续写作上下文。
    """

    model_config = _CONTRACT

    summary: str = Field(min_length=1, max_length=2000)
    #: 三到八条要点。摘要正文之外单独给，便于用户挑一条贴进大纲。
    key_points: list[str] = Field(default_factory=list, max_length=8)
    #: 这次总结覆盖的字数，让用户看出它读的是整章还是一段选区。
    covered_chars: int = Field(default=0, ge=0)
    #: 工具栏旧输出可以没有证据；提交后记忆必须另经代码核对，不能直接采用 summary。
    evidence: list[SummaryEvidence] = Field(default_factory=list, max_length=8)


# ============================================================================
# 审校组（三视角）
# ============================================================================


class FindingKind(str, Enum):
    """Finding 的类型维度（增补文档 4.3 / 任务 2c）。

    与 severity 完全正交：
    - `defect`：缺陷，存在错误，必须修正。
    - `flat`：平庸，无错误但未达到应有效果，必须改善（blocker 级 flat
      意味着该段无法完成叙事功能）。

    8.3 的「连续两轮 blocker 未下降」只统计 `defect` 类 blocker，
    避免 flat 类波动干扰放弃判定（增补文档 4.3 最后一段）。
    """

    DEFECT = "defect"
    FLAT = "flat"


class FindingSeverity(str, Enum):
    """严重度（三档不变，规格 17.2 + 增补文档 4.3 明确禁止增删）。"""

    BLOCKER = "blocker"
    MAJOR = "major"
    MINOR = "minor"


class FindingCategory(str, Enum):
    """缺陷分类（来自 002 迁移的 CHECK 约束）。"""

    LOGIC = "logic"
    CHARACTER = "character"
    PACING = "pacing"
    STYLE = "style"
    FACT = "fact"
    REDLINE = "redline"
    AI_STYLE = "ai_style"
    NAMING = "naming"


class Finding(BaseModel):
    """一条质量问题（findings 表的 Python 表示）。

    与数据库表对齐；不含 finding_id / job_id / chapter_id / created_at，
    那些由写入方（StateManager 或 WorkflowNodes 中间层）补充。
    """

    model_config = _CONTRACT

    source_agent: str = Field(min_length=1, max_length=200)
    category: FindingCategory
    severity: FindingSeverity
    #: W24 新增维度（任务 2c / 增补文档 4.3）。默认 defect 保持向后兼容。
    finding_kind: FindingKind = FindingKind.DEFECT
    span_start: int | None = None
    span_end: int | None = None
    description: str = Field(min_length=1, max_length=5000)
    evidence: str | None = None
    suggestion: str | None = None
    auto_fixable: bool = False
    revision_round: int = Field(default=0, ge=0)


class ReviewReport(BaseModel):
    """一个审校视角的完整报告（三视角共用这个形状）。"""

    model_config = _CONTRACT

    perspective: str = Field(
        min_length=1, max_length=100,
        description="视角名：reader / professional / editor / continuity",
    )
    findings: list[Finding] = Field(default_factory=list)
    #: 连续性 Agent 的结构化事实提取；其他视角保持空列表。
    truth_events: list[TruthEvent] = Field(default_factory=list)
    #: 本视角的整体评价（中文，供 UI 摘要展示）。
    summary: str = Field(default="", max_length=5000)


# ============================================================================
# AI 味检测
# ============================================================================


class AiStyleRuleHit(BaseModel):
    """规则层命中（增补文档 3.2 的词表扫描）。"""

    model_config = _CONTRACT

    pattern: str = Field(min_length=1, max_length=500)
    match_type: str = Field(default="substring", pattern="^(substring|regex)$")
    severity: FindingSeverity
    suggestion: str = Field(default="", max_length=1000)
    #: 命中的文本片段（最多 200 字）。
    matched_text: str = Field(default="", max_length=200)
    offset: int | None = None


class AiStyleSignal(BaseModel):
    """规则层的统计型信号，或统计层（StyleProfile 偏离）转出的整改项。

    与 `AiStyleRuleHit` 分开：词表命中是「某个词出现在某处」，这里是
    「某段文字的分布异常」——证据是一组数字和若干摘录，不是一个 pattern。
    硬塞进 `AiStyleRuleHit` 会让 `pattern` 字段装一句说明文，而节点用
    `len(pattern)` 算 span_end，那样算出来的区间是错的。

    `span_start`/`span_end` 是正文字符区间（规格 15.3 的 span）；整章级的
    信号（例如与基线的偏离）没有单一位置，留空。
    """

    model_config = _CONTRACT

    #: 规则标识，供测试与日志引用（例如 `uniform_sentence_length`）。
    rule_id: str = Field(min_length=1, max_length=64, pattern="^[a-z_]+$")
    #: rule = 规则层（不依赖基线）；stats = 统计层（与 StyleProfile 比对）。
    layer: str = Field(pattern="^(rule|stats)$")
    #: 规格 15.3 的 issue_type 取值之一（套话 / 句式重复 / 总结腔 / 过度排比 ……）。
    issue_type: str = Field(min_length=1, max_length=20)
    severity: FindingSeverity
    description: str = Field(min_length=1, max_length=500)
    evidence: str = Field(default="", max_length=1000)
    suggestion: str = Field(min_length=1, max_length=1000)
    span_start: int | None = Field(default=None, ge=0)
    span_end: int | None = Field(default=None, ge=0)
    #: 触发判定的原始数字（变异系数、次数、密度），便于用户核对阈值。
    metrics: dict[str, float] = Field(default_factory=dict)


class AiStyleMetric(BaseModel):
    """一个确定性统计指标与 StyleProfile 基线的偏离。"""

    model_config = _CONTRACT

    actual: float
    baseline: float
    tolerance: float = Field(ge=0)
    deviation: float = Field(ge=0)
    within_tolerance: bool


class AiStyleReport(BaseModel):
    """AI 味检测报告（增补文档 3.1 / 任务 3 detect_ai_style）。

    硬约束 16：模型层不进本轮，results 里只有规则层与统计层。
    任一层词表 / 基线缺失时，用 skipped=True + reason 标记，
    不得用默认值当作「通过」（增补文档硬约束 18 同构规则）。
    """

    model_config = _CONTRACT

    #: 规则层（词表扫描）命中列表。词表未配置时为空且 rules_skipped=True。
    rule_hits: list[AiStyleRuleHit] = Field(default_factory=list)
    rules_skipped: bool = False
    rules_skip_reason: str = Field(default="", max_length=500)
    #: 规则层的统计型信号（句长/段长均匀、句首重复、套路句式密度……）与
    #: 统计层的基线偏离整改项。与 rule_hits 一样会被节点转成 Finding。
    signals: list[AiStyleSignal] = Field(default_factory=list)

    #: 统计层（文体指标）。无 StyleProfile 基线时 stats_skipped=True。
    stats_skipped: bool = True
    stats_skip_reason: str = Field(
        default="StyleProfile 未配置，无基线可比对（规格 C1 落地前必须跳过）",
        max_length=500,
    )
    #: 统计指标摘要（已有基线时填写）。值是指标名 -> AiStyleMetric 字典。
    stats_summary: dict[str, AiStyleMetric] = Field(default_factory=dict)
    #: 整体偏离状态；无基线时必须是 skipped。
    style_deviation_status: str = Field(default="skipped", pattern="^(checked|skipped)$")
    style_deviation: str = Field(default="无 StyleProfile 基线，未运行统计层。", max_length=1000)
    #: E3 独立报告区；不进入 Findings 或 B2。
    model_layer_status: str = Field(default="unavailable", pattern="^(unavailable|skipped|completed)$")
    model_layer_reason: str = Field(default="未配置 E3 模型层，未发起模型调用。", max_length=1000)
    model_layer: dict[str, Any] = Field(default_factory=dict)

    def any_blocker_or_major(self) -> bool:
        """达标条件 C 项：规则层与统计层无 blocker/major（增补文档 4.2）。

        措辞精确不含「模型层」——模型层一旦启用，质量门的行为会立刻变得
        不可预测，所以此处绝不包含它（硬约束 16）。
        """
        if self.rules_skipped:
            return False
        severe = (FindingSeverity.BLOCKER, FindingSeverity.MAJOR)
        # signals 也要算：节点把它们转成 Finding 后，`ai_style_blockers`
        # 同样会数到其中的 major。两处口径不一致时，报告说「无 major」而
        # 网关却不放行，用户无从判断该信哪个。
        return any(h.severity in severe for h in self.rule_hits) or any(
            s.severity in severe for s in self.signals
        )


# ============================================================================
# 命名归一化
# ============================================================================


class NamingFix(BaseModel):
    """一处命名修正建议（naming_normalizer Agent 的输出条目）。"""

    model_config = _CONTRACT

    original: str = Field(min_length=1, max_length=500)
    normalized: str = Field(min_length=1, max_length=500)
    offset: int | None = None
    reason: str = Field(default="", max_length=500)


class NamingReport(BaseModel):
    """命名归一化报告。"""

    model_config = _CONTRACT

    fixes: list[NamingFix] = Field(default_factory=list)
    summary: str = Field(default="", max_length=2000)


# ============================================================================
# 修订（定点 diff）
# ============================================================================


class RevisionEdit(BaseModel):
    """工作流旧格式的一处编辑；仅用于内部兼容投影。"""
    model_config = _CONTRACT
    edit_id: str = Field(min_length=1, max_length=200)
    span_start: int = Field(ge=0)
    span_end: int = Field(ge=0)
    original_text: str = Field(min_length=0, max_length=100_000)
    revised_text: str = Field(min_length=0, max_length=100_000)
    based_on_finding_ids: list[str] = Field(default_factory=list)
    reason: str = Field(default="", max_length=5000)


class RevisionPatchStatus(str, Enum):
    """RevisionPatch 的生命周期状态。"""

    PENDING = "pending"
    APPLIED = "applied"
    REJECTED = "rejected"
    STALE = "stale"


class RevisionPatch(BaseModel):
    """一处可审计、可定点应用的正文修订补丁。

    一个补丁只描述一个连续文本区间；多处修改必须拆成多个补丁，避免把
    「局部 diff」伪装成整章重写。状态变更和正文写入由用户确认网关处理。
    """

    model_config = _CONTRACT

    patch_id: str = Field(min_length=1, max_length=200)
    target_finding_id: str = Field(min_length=1, max_length=200)
    # min_length 从 1 放宽到 0：续写是在光标处插入，原文为空。
    # 「空原文 + 大段新文 = 整章生成伪装成定点编辑」这条风险由 validate_span
    # 里的插入上限接管，不再靠这里的 min_length 顺带挡。
    original_text: str = Field(min_length=0, max_length=100_000)
    replacement_text: str = Field(min_length=0, max_length=100_000)
    start_offset: int = Field(ge=0)
    # ge 从 1 放宽到 0：零宽区间（start == end）就是插入。
    end_offset: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=5000)
    status: RevisionPatchStatus = RevisionPatchStatus.PENDING
    base_draft_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    created_at: datetime = Field()
    reject_reason: str | None = Field(default=None, max_length=2000)
    stale_reason: str | None = Field(default=None, max_length=2000)
    unresolved_finding_ids: list[str] = Field(default_factory=list)
    summary: str = Field(default="", max_length=2000)

    @property
    def edits(self) -> list[RevisionEdit]:
        return [RevisionEdit(edit_id=self.patch_id, span_start=self.start_offset, span_end=self.end_offset,
                             original_text=self.original_text, revised_text=self.replacement_text,
                             based_on_finding_ids=[self.target_finding_id], reason=self.reason)]

    @model_validator(mode="before")
    @classmethod
    def normalize_legacy_payload(cls, value: Any) -> Any:
        """将旧工作流单编辑 payload 转换为严格单补丁。"""
        if isinstance(value, dict) and "edits" in value and not "patch_id" in value:
            edits = value.get("edits") or []
            if len(edits) != 1:
                raise ValueError("RevisionPatch 必须是单个定点编辑；多处编辑请拆成多个补丁。")
            edit = edits[0]
            original = str(edit.get("original_text", ""))
            start = int(edit.get("span_start", -1))
            end = int(edit.get("span_end", -1))
            if start < 0 or end < start:
                raise ValueError("旧版编辑的 offset 非法。")
            # W24 FakeProvider 的旧格式以 token offset 表示；在兼容层只把
            # 区间校正为 original_text 的字符长度，API 新格式仍严格拒绝错位。
            if end - start != len(original):
                end = start + len(original)
            import hashlib
            value = {
                "patch_id": str(edit.get("edit_id", "legacy-patch")),
                "target_finding_id": str((edit.get("based_on_finding_ids") or ["unlinked"])[0]),
                "original_text": original,
                "replacement_text": str(edit.get("revised_text", "")),
                "start_offset": start,
                "end_offset": end,
                "reason": str(edit.get("reason") or value.get("summary") or "定点修订"),
                "status": "pending",
                "base_draft_hash": str(value.get("base_draft_hash") or "0" * 64),
                "created_at": str(value.get("created_at") or "1970-01-01T00:00:00+00:00"),
                "summary": str(value.get("summary") or edit.get("reason") or "定点修订"),
            }
        return value

    @property
    def is_insertion(self) -> bool:
        """零宽区间：在这一点插入，不替换任何原有字符。

        续写走的是这一种。判据用 offset 相等而不是 `original_text == ""`，
        两者由 `validate_span` 保证等价，但 offset 是补丁真正的坐标。
        """
        return self.start_offset == self.end_offset

    @model_validator(mode="after")
    def validate_span(self) -> "RevisionPatch":
        if self.end_offset < self.start_offset:
            raise ValueError("end_offset 不能小于 start_offset。")
        if self.end_offset - self.start_offset != len(self.original_text):
            raise ValueError("offset 区间长度必须等于 original_text 长度。")
        if self.is_insertion:
            # 插入形态的两条专属约束。
            #
            # 零宽区间原先被 `end_offset >= 1` 与 `original_text` 的
            # `min_length=1` 挡在门外，续写需要它，所以放宽——但那两条约束
            # 顺带挡住的东西必须显式补回来：
            #
            # 1. 空插空是一个什么都不做的补丁，让用户去确认它没有意义。
            # 2. 一个 start=0/end=0 配三千字 replacement_text 的补丁，形式上是
            #    「一处定点插入」，实质是整章生成绕开了正文生成通路。原来的
            #    min_length=1 顺带挡住了它（因为整章插入的原文必然为空），
            #    放宽后要给插入单独设上限。
            #
            # 上限只对插入生效：替换类补丁换掉的是它自己声明的那一段，
            # 长度由 original_text 锚定，不会凭空长出一整章。
            if not self.replacement_text:
                raise ValueError("插入补丁的 replacement_text 不能为空。")
            if len(self.replacement_text) > INSERTION_MAX_CHARS:
                raise ValueError(
                    f"插入补丁最多 {INSERTION_MAX_CHARS} 字，"
                    f"当前 {len(self.replacement_text)} 字。"
                    "整章篇幅的内容要走正文生成，不能用一处插入补丁装进来。"
                )
        if self.status is RevisionPatchStatus.REJECTED and not self.reject_reason:
            raise ValueError("拒绝状态必须提供 reject_reason。")
        if self.status is not RevisionPatchStatus.REJECTED and self.reject_reason:
            raise ValueError("只有 rejected 状态可以提供 reject_reason。")
        return self


# 工作流内部的兼容投影：工作流按轮次携带多个严格 RevisionPatch，
# 不再把旧的「整包 edits」当作用户可直接应用的补丁。
class RevisionPatchBatch(BaseModel):
    model_config = _CONTRACT

    patches: list[RevisionPatch] = Field(default_factory=list, max_length=100)
    unresolved_finding_ids: list[str] = Field(default_factory=list)
    summary: str = Field(default="", max_length=2000)


# ============================================================================
# 8.3 终止条件（增补文档 4.2 / 任务 5）
# ============================================================================


class TerminationReason(str, Enum):
    """修订循环的终止原因枚举（增补文档 4.2）。

    两条路：达标退出（正向）与放弃退出（原有四条保持不变）。
    枚举完整性有测试守护——新增 / 改名时要同步更新。

    硬约束：不得在此枚举新增「放弃」类原因之外的值而把它接入
    `quality_met=True` 路径——那等于篡改了达标语义。
    """

    #: 正向退出：全部达标条件满足。
    QUALITY_MET = "quality_met"
    #: 放弃退出：修订轮数达到上限。
    MAX_ROUNDS = "max_rounds"
    #: 放弃退出：连续两轮 blocker 数量没有下降。
    BLOCKER_NOT_DECREASING = "blocker_not_decreasing"
    #: 放弃退出：用户主动中止。
    USER_ABORTED = "user_aborted"
    #: 放弃退出：token 超出预算上限。
    TOKEN_BUDGET_EXCEEDED = "token_budget_exceeded"


#: 放弃退出的枚举值集合（守卫测试用）。
ABANDONMENT_REASONS: frozenset[TerminationReason] = frozenset({
    TerminationReason.MAX_ROUNDS,
    TerminationReason.BLOCKER_NOT_DECREASING,
    TerminationReason.USER_ABORTED,
    TerminationReason.TOKEN_BUDGET_EXCEEDED,
})


class QualityAssessment(BaseModel):
    """B2 达标判定结果（任务 5 / 增补文档 4.2）。

    `quality_met=True` 当且仅当 termination_reason == QUALITY_MET。
    两者必须一致——有校验器强制。

    style_deviation 一项：StyleProfile 未配置时必须显式 skipped，
    不得用默认值当作「通过」（增补文档硬约束 18 的同构规则）。
    """

    model_config = _CONTRACT

    #: 是否达标退出（True = QUALITY_MET，False = 任意放弃原因）。
    quality_met: bool
    termination_reason: TerminationReason
    #: 达标判定时各条件的详情。
    details: dict[str, Any] = Field(default_factory=dict)
    #: StyleProfile 是否存在。不存在时 style_deviation 跳过。
    style_profile_present: bool = False
    #: style_deviation 条件的状态（checked / skipped）。
    style_deviation_status: str = Field(
        default="skipped",
        pattern="^(checked|skipped)$",
    )
    #: style_deviation 跳过的原因（硬约束 18）。
    style_deviation_skip_reason: str = Field(
        default="StyleProfile 未配置，无法计算风格偏差（C1 落地前必须跳过）",
        max_length=500,
    )
    #: AI 味判定是否覆盖了模型层（必须是 False，硬约束 16）。
    ai_style_includes_model_layer: bool = False

    @model_validator(mode="after")
    def quality_met_matches_reason(self) -> QualityAssessment:
        """quality_met 与 termination_reason 必须一致。"""
        is_met = self.termination_reason == TerminationReason.QUALITY_MET
        if self.quality_met != is_met:
            raise ValueError(
                f"quality_met={self.quality_met} 与 "
                f"termination_reason={self.termination_reason.value} 不一致。"
                "quality_met=True 当且仅当 termination_reason=quality_met。"
            )
        return self

    @model_validator(mode="after")
    def model_layer_not_included(self) -> QualityAssessment:
        """AI 味判定绝不能包含模型层（硬约束 16）。"""
        if self.ai_style_includes_model_layer:
            raise ValueError(
                "ai_style_includes_model_layer 不得为 True（硬约束 16）："
                "模型层本轮未实现，其结果不进达标判定、不进 Findings、"
                "不触发自动修订，连接口都不得留成「可开启」。"
            )
        return self
