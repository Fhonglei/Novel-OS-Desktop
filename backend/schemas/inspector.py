"""右栏审校面板与控制台用量的只读 DTO。

## 为什么这些响应都带一个说明字段

这一组接口共同的失败方式不是「取不到数」，而是**取到 0 条却说不清为什么**。
「这一章没有审校意见」和「这一章从来没跑过审校」在界面上长得一样，
但含义完全相反：前者是好消息，后者说明用户还没做那一步。

所以每个响应都带 `message`（一句中文说明）与足够的计数字段，让前端不必
靠「数组长不长」猜结论。规格 23.1 要求错误与空态都说明「发生了什么、
可以怎么做」，空结果同样适用。

## 为什么没有「健康分」

`StoryHealthReport` 只给确定性计数，不给百分制总分。规格 17.2 已经为
findings 拒绝过这种设计：无法校准的分数会被用户当成可信结论。
`is_model_generated=False` 显式标注这些数字是数出来的，不是模型评的——
与 `postcommit_service._handle_health_report` 的口径一致。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

#: 与其他 DTO 一致：显式声明 protected_namespaces 为空，
#: 否则字段名里带 `model_` 前缀会撞上 Pydantic v2 的保护命名空间。
_DTO = ConfigDict(protected_namespaces=())


# ========================================================================
# 审校意见
# ========================================================================


class FindingView(BaseModel):
    """一条审校意见（`findings` 表的对外视图）。

    `span_start` / `span_end` 可能为 None：不是所有意见都能定位到具体文字
    （例如「整章节奏偏慢」）。前端据此决定要不要显示「跳到原文」。
    """

    model_config = _DTO

    finding_id: str
    job_id: str
    chapter_id: str | None
    source_agent: str
    category: str
    severity: str
    finding_kind: str = "defect"
    span_start: int | None = None
    span_end: int | None = None
    description: str
    evidence: str | None = None
    suggestion: str | None = None
    auto_fixable: bool = False
    resolved: bool = False
    superseded_at: str | None = None
    superseded_reason: str | None = None
    revision_round: int = 0
    review_id: str | None = None
    review_batch_id: str | None = None
    source_candidate_id: str | None = None
    source_draft_hash: str | None = None
    created_at: str


class FindingReviewRoundView(BaseModel):
    """审校轮的版本与成功来源；来源缺失的旧记录保持未知。"""

    model_config = _DTO

    review_id: str
    job_id: str
    completed_at: str
    review_batch_id: str | None = None
    source_candidate_id: str | None = None
    source_draft_hash: str | None = None
    revision_round: int | None = None
    checked_sources: list[str] = Field(default_factory=list)
    superseded_at: str | None = None


class FindingsByChapterResponse(BaseModel):
    """某章的审校意见汇总。

    `has_any_run` 区分「审校过但没问题」与「根本没审校过」——
    这是这个响应存在的主要理由。
    """

    model_config = _DTO

    chapter_id: str
    items: list[FindingView] = Field(default_factory=list)
    #: 按严重度计数，含为 0 的档位，UI 不必自己聚合。
    by_severity: dict[str, int] = Field(default_factory=dict)
    #: 按类别计数。三视角审校与 AI 味面板靠它分流。
    by_category: dict[str, int] = Field(default_factory=dict)
    #: 这一章是否有完整审校轮记录或历史持久化意见。
    has_any_run: bool = False
    review_rounds: list[FindingReviewRoundView] = Field(default_factory=list)
    current_draft_reviewed: bool = False
    message: str


class ReviewDimension(BaseModel):
    """审核报告的一个维度（设计稿右下角雷达图的一根轴）。

    `score` 是**按 findings 计数算出来的**，不是模型打的分。见
    `ChapterReviewReportResponse` 的说明。
    """

    model_config = _DTO

    #: 类别枚举值，与 `FindingCategory` 一致。
    category: str
    label: str
    score: float
    #: 这一维有几条待处理意见。分数就是从它算的，摊开给用户对账。
    finding_count: int = 0
    blocker_count: int = 0
    #: 这一维负责的 Agent 跑过没有。没跑过时 score 为 None 的语义由前端处理。
    checked: bool = False


class ChapterReviewReportResponse(BaseModel):
    """章节审核报告（设计稿图 1 右下角那一块）。

    ## 分数是算出来的，不是模型打的

    设计稿写着「综合评分 8.7/10 + 六维雷达图」。直接让审校 Agent 打分不可行：
    同一章跑两次会得 84 和 91，那 7 分之差是采样噪声；换审校模型所有分数会
    整体漂移，历史分数之间不可比。

    所以这里的分数由**代码按 findings 计数**算：100 起，每条 blocker −25、
    major −8、minor −2，下限 0，再折算到 10 分制。这样：

    - 视觉上与设计稿一致（有综合分、有雷达图）
    - 数字可解释、可对账——用户点开就能看到「这 8.7 是因为 1 条 major、2 条 minor」
    - 门禁仍然只看 blocker 数量与用户确认（规格 17.2），分数不参与判定

    ## 为什么不落库

    `findings` 表刻意没有 score 列（迁移 002 第 245 行），
    `test_migrations.py::test_findings_has_no_score_column` 钉住这条。
    分数随 findings 变化随时可重算，存下来必然与 findings 不同步——
    用户修掉一条 blocker，存着的旧分数还是低的。所以只存公式输入，不存输出。
    """

    model_config = _DTO

    chapter_id: str
    #: 综合分，10 分制一位小数。`has_any_run` 为假时是 None（不是 0）——
    #: 「没审校过」与「审校过得 0 分」是两件事。
    overall: float | None = None
    #: 折算成五星（overall / 2），供设计稿那个星标显示。
    stars: float | None = None
    dimensions: list[ReviewDimension] = Field(default_factory=list)
    #: 三档分别的条数，给「严重问题(1) / 中等问题(2)」那两个标题用。
    blocker_count: int = 0
    major_count: int = 0
    minor_count: int = 0
    #: 按严重度分组的意见，UI 直接分组渲染，不必自己筛。
    blockers: list[FindingView] = Field(default_factory=list)
    majors: list[FindingView] = Field(default_factory=list)
    minors: list[FindingView] = Field(default_factory=list)
    has_any_run: bool = False
    #: 分数怎么来的，一句话。界面必须显示它，否则用户会把它当质量判断。
    score_basis: str = ""
    message: str


class FindingMatrixCell(BaseModel):
    """矩阵里的一格：某个严重度 × 某个类别。

    `defect_count` 与 `flat_count` 拆开给，不是为了好看：规格增补文档 4.3 把
    `finding_kind` 定为与 severity **完全正交**的维度，且 8.3 的「连续两轮
    blocker 未下降」只统计 `defect` 类。一个 `blocker/flat`（这段没错但完不成
    叙事功能）与一个 `blocker/defect`（这段有错）要用户做的事不一样，
    合成一个数字会把规格刻意分开的两件事又并回去。
    """

    model_config = _DTO

    severity: str
    category: str
    #: 这一格的全部条数，等于 defect_count + flat_count。
    count: int = 0
    defect_count: int = 0
    flat_count: int = 0
    #: 这一格的 finding_id，供界面点开只显示这一格。
    finding_ids: list[str] = Field(default_factory=list)


class FindingCategoryStatus(BaseModel):
    """一个类别这一章有没有被查过，以及没查过的原因。

    ## 为什么必须有这个，而不是只给计数

    计数为 0 有两种完全不同的含义：「查过、没问题」与「**根本没查**」。
    只给数字的话，界面会把后者显示成前者——那是凭空捏造的结论。

    `FindingsByChapterResponse.has_any_run` 已经在章级别区分了这件事，但它是
    **一个布尔量**，答不了「风格这一列查过吗」。而这个区别在本项目里是常态而非
    边缘情况：`ai_style_detection` 是刻意的可选槽位（规格 3.1），未绑定时降级
    运行并**必须在 UI 明示**，不得静默跳过。
    """

    model_config = _DTO

    category: str
    #: 负责这个类别的 Agent 在这一章有没有 run 记录。
    checked: bool = False
    #: 没查过的原因，直接给界面显示。checked 为真时是 None。
    reason: str | None = None
    #: 已检查但范围有限时，说明限制，例如只完成 AI 味规则与统计层。
    scope_note: str | None = None


class ChapterFindingMatrixResponse(BaseModel):
    """章节维度状态矩阵（严重度 × 类别）。

    ## 刻意不含任何分数

    规格 17.2：不使用无法校准的百分制总分作为唯一门禁，门禁只看 blocker 数量与
    用户确认。这条在库层已经强制——`findings` 表没有 score 列，
    `test_migrations.py::test_findings_has_no_score_column` 钉住它。

    这个响应保持一致：只给计数与类别状态，不给也不算总分。同一章跑两次得 84 和
    91，那 7 分之差是采样噪声；而看到「节奏 84」的用户不会再去读那三条可动手改
    的意见——分数会把 findings 挤掉。
    """

    model_config = _DTO

    chapter_id: str
    #: 只含非空的格子。空格子由前端按 severities × categories 补全，
    #: 响应里逐个列出 24 个空格没有意义。
    cells: list[FindingMatrixCell] = Field(default_factory=list)
    #: 恒定三档，顺序即显示顺序（严重的在前）。
    severities: list[str] = Field(default_factory=list)
    #: 恒定八类，顺序即显示顺序。
    categories: list[str] = Field(default_factory=list)
    #: 每个类别的查验状态，与 `categories` 一一对应。
    category_status: list[FindingCategoryStatus] = Field(default_factory=list)
    current_draft_reviewed: bool = False
    #: 这一章是否已有审校结果；每类是否成功检查另由 category_status 表示。
    has_any_run: bool = False
    message: str


class ReviewPerspective(BaseModel):
    """综合审稿或历史单视角的结果。"""

    model_config = _DTO

    agent_id: str
    label: str
    #: 这个视角是否成功完成过检查；失败调用不能据此显示为没有意见。
    has_run: bool = False
    items: list[FindingView] = Field(default_factory=list)


class ThreePerspectiveReviewResponse(BaseModel):
    """审稿结果；保留 API 契约名称，按真实流程返回综合或历史三视角。"""

    model_config = _DTO

    chapter_id: str
    perspectives: list[ReviewPerspective] = Field(default_factory=list)
    current_draft_reviewed: bool = False
    message: str


class AiStyleFindingsResponse(BaseModel):
    """AI 味整改项（`category = 'ai_style'`）。

    `slot_bound` 为 False 时表示 `ai_style_detection` 槽位未绑定。
    规格 3.1 把它定为可选槽位：未绑定时降级运行并在 UI 明示，
    不得静默跳过（CLAUDE.md 交付纪律）。
    """

    model_config = _DTO

    chapter_id: str
    items: list[FindingView] = Field(default_factory=list)
    auto_fixable_count: int = 0
    slot_bound: bool = True
    message: str


# ========================================================================
# 伏笔与叙事线
# ========================================================================


class ForeshadowReminder(BaseModel):
    """一条伏笔到期提醒。

    `chapters_overdue` 为正数表示已过期：预期回收章早于当前章。
    这是最该处理的一类，排在最前。
    """

    model_config = _DTO

    asset_id: str
    name: str
    summary: str | None = None
    state: str
    hint_description: str | None = None
    payoff_description: str | None = None
    planted_in_chapter: int | None = None
    expected_payoff_chapter: int | None = None
    is_visible_to_reader: bool = True
    status: str
    #: 距到期还有几章；负数表示已过期几章；None 表示没设预期回收章。
    chapters_until_due: int | None = None
    is_overdue: bool = False


class ForeshadowRemindersResponse(BaseModel):
    """伏笔到期提醒（规格 11.2 第 7 项、7.1 伏笔 Agent 的到期告警）。"""

    model_config = _DTO

    project_id: str
    #: 以哪一章为基准算到期。没选章节时取项目已提交的最大章号。
    current_chapter: int
    lookahead: int
    items: list[ForeshadowReminder] = Field(default_factory=list)
    overdue_count: int = 0
    message: str


# ========================================================================
# 故事健康
# ========================================================================


class ChapterMetricView(BaseModel):
    """一章的确定性文本指标。

    全是统计量，不含评价。`has_hook` 是布尔计数结果而非「钩子好不好」。
    """

    model_config = _DTO

    chapter_number: int
    title: str
    word_count: int
    scene_count: int | None = None
    has_hook: bool | None = None
    sentence_len_variance: float | None = None
    paragraph_len_variance: float | None = None
    idiom_density: float | None = None
    repeated_pattern_count: int | None = None
    vocabulary_richness: float | None = None
    style_deviation: float | None = None
    computed_at: str | None = None


class StoryHealthReport(BaseModel):
    """故事健康报告：确定性计数快照。

    与 `postcommit_service._handle_health_report` 同一口径。
    `is_model_generated` 恒为 False 且写在响应里，
    这样「这不是模型评估」这件事不依赖前端记得加说明。
    """

    model_config = _DTO

    project_id: str
    #: 恒为 False：这些数字是数出来的。
    is_model_generated: bool = False
    open_conflicts: int = 0
    open_blocker_conflicts: int = 0
    committed_chapters: int = 0
    total_chapters: int = 0
    committed_words: int = 0
    active_assertions: int = 0
    pending_proposals: int = 0
    unresolved_findings: dict[str, int] = Field(default_factory=dict)
    stalled_line_count: int = 0
    overdue_foreshadow_count: int = 0
    recent_metrics: list[ChapterMetricView] = Field(default_factory=list)
    #: 需要用户处理的事项，按紧急程度排好。空列表表示当前没有待办。
    attention_items: list[str] = Field(default_factory=list)
    message: str


# ========================================================================
# 设定库命名一致性
# ========================================================================


class NamingAssetRef(BaseModel):
    """一条命名问题涉及的资产。前端据此跳到设定库里的那一条。"""

    model_config = _DTO

    asset_id: str
    asset_type: str
    asset_type_label: str
    name: str
    #: canon / plan。候选层不参与检查，所以不会出现在这里。
    status: str


class NamingIssue(BaseModel):
    """一处设定库内部的命名冲突。

    `original` / `normalized` 与 `schemas.writing.NamingFix` 同义：
    前者是应被替换或处理的写法，后者是建议统一到的写法。
    `suggestion` 是给用户的操作建议——修复一律由用户在设定库里做，
    本检查没有写入口（最高原则 11）。
    """

    model_config = _DTO

    #: duplicate_primary_name / alias_shadows_primary_name / ambiguous_alias
    kind: str
    kind_label: str
    original: str
    normalized: str
    reason: str
    suggestion: str
    assets: list[NamingAssetRef] = Field(default_factory=list)


class NamingTypeCount(BaseModel):
    """某一类命名实体参与了检查的数量。"""

    model_config = _DTO

    asset_type: str
    asset_type_label: str
    count: int = 0


class NamingConsistencyReport(BaseModel):
    """设定库命名一致性检查结果（`NamingConsistencyService.inspect_project`）。

    三种状态必须分得开，否则用户会把「库是空的」当成「命名没问题」：

    - `checked_asset_count == 0`：没有可比对的名字，`issues` 必为空但**不代表通过**；
    - `checked_asset_count > 0` 且 `issues` 为空：检查过，未发现冲突；
    - `issues` 非空：逐条列出。
    """

    model_config = _DTO

    project_id: str
    #: 恒为 False：结果是按设定库字段逐项比对出来的，没有模型参与。
    is_model_generated: bool = False
    checked_asset_count: int = 0
    checked_by_type: list[NamingTypeCount] = Field(default_factory=list)
    #: 待确认的候选资产数。它们不参与检查（还没被用户确认，同名不算缺陷），
    #: 单独报出来，免得用户以为刚录入的那条也被查过了。
    skipped_candidate_count: int = 0
    issues: list[NamingIssue] = Field(default_factory=list)
    #: 检查范围的固定说明：只查设定库的登记，不读正文。
    scope_note: str
    message: str


# ========================================================================
# token 用量
# ========================================================================
#
# 上下文来源清单**不在这里定义 DTO**：`schemas/context.py` 已经有
# `SourceTypeBreakdown` 与 `breakdown_by_source()`，且 context_router 暴露了
# `GET /api/chapters/{id}/context-packets` 与
# `GET /api/context-packets/{id}/breakdown`。右栏面板串这两个现成接口即可。
# 再包一层「合并版」响应只会让同一份分解逻辑有两个实现，迟早不一致。


class UsageByAgent(BaseModel):
    """按 Agent 的用量。"""

    model_config = _DTO

    agent_id: str
    capability_slot: str
    model_name: str | None = None
    run_count: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cost: float = 0.0
    failed_runs: int = 0
    avg_latency_ms: float = 0.0
    last_run_at: str | None = None


class UsageByDay(BaseModel):
    """按天的用量。"""

    model_config = _DTO

    day: str
    run_count: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0


class ActivityLogEntry(BaseModel):
    """创作日志的一条（规格 18.1 底部控制台运行日志、第 3.6 节运行记录字段）。

    ## 只报记录里真有的东西

    设计稿上那一列写着「正文生成完成(2,842字)」「伏笔检查完成，发现1条可回收
    伏笔」。这类结论出自 Agent 的结构化输出（`agent_runs.output_payload`），
    而那一列可能有几万字，列表接口不返回它（规格 19.3）。所以这里给的是
    **确实记录在案的**：谁跑的、跑的哪个节点、成没成、用了多久、多少 token。

    宁可少一句话，不能把「AI 检查了伏笔」写成「发现 1 条可回收伏笔」——
    后者是编的，而用户会拿它当结论。
    """

    model_config = _DTO

    run_id: str
    prompt_version: str | None = None
    job_id: str
    #: 任务类型，例如 chapter_generate。日志按任务分段时用它。
    job_type: str | None = None
    agent_id: str
    #: Agent 的中文名。`agents` 表被清过时可能取不到，此时回落到 agent_id。
    agent_name: str
    #: planning / writing / review / memory。
    agent_group: str | None = None
    agent_group_label: str | None = None
    node_name: str | None = None
    capability_slot: str
    #: 实际发给上游的 wire model ID（原则 15、16：显示真实用了哪个模型）。
    model_name: str
    provider: str
    #: ok / schema_error / model_error / blocked，四态见迁移 002 的 CHECK。
    status: str
    status_label: str
    #: 成功与否。给前端做筛选与图形编码，省掉在前端重复一遍四态映射。
    succeeded: bool
    latency_ms: int | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0
    retry_count: int = 0
    error_type: str | None = None
    error_detail: str | None = None
    created_at: str


class ActivityLogResponse(BaseModel):
    """某一章的创作日志。"""

    model_config = _DTO

    chapter_id: str
    entries: list[ActivityLogEntry] = Field(default_factory=list)
    #: 各状态的**总**条数，不受 limit 影响。筛选器上的数字必须是这个。
    counts_by_status: dict[str, int] = Field(default_factory=dict)
    total_count: int = 0
    #: 记录数超过 limit，列表是截断的。不说的话用户会以为这就是全部。
    truncated: bool = False
    message: str


class JobNodeEventsResponse(BaseModel):
    """一次任务的节点执行时间线（Agent 中心「当前工作流」）。

    ## 只有已发生的调用，没有「等待中的节点」

    `entries` 来自 `agent_runs`，正序。后端没有「这个任务计划要跑哪些节点」
    的清单，所以这里不编一份 wait 列表——设计稿画的等待行在真实数据下
    不存在，前端只能画「已发生 + 正在跑（current_node）」。

    ## 复用 ActivityLogEntry

    字段与创作日志完全同源（同一张 `agent_runs`、同一批 JOIN），
    再造一个只是字段名不同的模型会让两边慢慢漂移。
    """

    model_config = _DTO

    job_id: str
    #: chapter_generate / selection_polish 等（迁移 017 后共 10 种）。
    job_type: str
    #: 任务当前状态。前端据此决定「正在跑」行画不画。
    job_status: str
    #: 正在执行的节点名。终态任务下是最后停留的节点。
    current_node: str | None = None
    entries: list[ActivityLogEntry] = Field(default_factory=list)
    #: 总条数，不受 limit 影响。
    total_count: int = 0
    truncated: bool = False
    message: str


class UsageRunView(BaseModel):
    """一次模型调用的明细（不含输出正文与 prompt）。"""

    model_config = _DTO

    run_id: str
    job_id: str | None = None
    project_id: str | None = None
    agent_id: str
    node_name: str | None = None
    capability_slot: str
    provider: str
    model_name: str
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cost: float = 0.0
    latency_ms: int | None = None
    status: str
    error_type: str | None = None
    error_detail: str | None = None
    retry_count: int = 0
    created_at: str


class UsageSummaryResponse(BaseModel):
    """token 与费用统计。

    `cost_is_partial` 是这个响应最重要的字段：用户没给模型配价格时
    `cost` 会偏低，把一个偏低的数字当账单显示是在误导。
    """

    model_config = _DTO

    project_id: str | None = None
    run_count: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    total_tokens: int = 0
    cost: float = 0.0
    retry_count: int = 0
    failed_runs: int = 0
    #: 有 token 但 cost 为 0 的调用数。大于 0 说明金额被低估。
    runs_without_cost: int = 0
    cost_is_partial: bool = False
    first_run_at: str | None = None
    last_run_at: str | None = None
    by_agent: list[UsageByAgent] = Field(default_factory=list)
    by_day: list[UsageByDay] = Field(default_factory=list)
    recent_runs: list[UsageRunView] = Field(default_factory=list)
    message: str


def as_bool(value: Any) -> bool:
    """SQLite 的 0/1 转 bool。

    单独抽出来是因为 `findings.auto_fixable` / `resolved` 与
    `chapter_metrics.has_hook` 都是 INTEGER CHECK (IN (0,1))，
    直接塞进 bool 字段会让 Pydantic 收到 int——它能转，
    但 None 与 0 的区别会丢：`has_hook` 是三态（未计算 / 无 / 有）。
    """
    return bool(value)
