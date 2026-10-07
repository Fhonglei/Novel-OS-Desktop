"""章节生成工作流的 LangGraph 状态载体。

规格依据：
- 第 8.1 节：章节生成十七步主干（规格文件 486-507 行）。
- 第 9.2 节：检查点与续跑——每个节点执行前后都要写 workflow_checkpoints。
- 设计依据：docs/phase-0-design.md 第 7.2 节（1377-1402 行）的 21 节点表。

## 为什么 state 里只有数据

LangGraph 会把 state 序列化进检查点（`NovelOSCheckpointer.put` 走
`serde.dumps_typed`）。Database、Repository、StateManager、Provider 这些
资源句柄不可序列化，塞进来会在第一次写检查点时炸掉；即便能序列化，
反序列化出的连接也早已失效。

因此这些依赖走另一条路：图装配时以闭包注入节点函数
（见 `workflows/graph.py` 的 `WorkflowDependencies`）。
state 只承载「节点之间要传递的事实」。

## Reducer 字段

LangGraph 默认的 state 合并语义是「后写覆盖先写」。有两类字段不能覆盖：

| 字段 | Reducer | 为什么 |
| --- | --- | --- |
| `findings` | `_merge_findings` | 多个检查节点并行产出，必须累加而不是互相覆盖 |
| `usage` | `_merge_usage` | token 与成本要跨节点累计，覆盖会丢账 |
| `character_constraints` | `_merge_constraints` | collect_constraints 两路并行写同一轮 |
| `worldbuilding_constraints` | `_merge_constraints` | 同上 |

其余字段是「一个节点负责写、后续节点只读」，默认覆盖语义正确。
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

#: 工作流状态契约版本。改字段语义或 reducer 行为都必须改这个值，
#: 让「为什么旧检查点续跑出来的状态不对」可追溯（规格 9.2）。
WORKFLOW_STATE_CONTRACT_VERSION = "wf-2"


def _merge_current_node(left: str | None, right: str | None) -> str | None:
    """并行审校时取稳定的最后一个节点名，避免 LastValue 冲突。"""
    return right or left

def _merge_completed_nodes(left: list[str] | None, right: list[str] | None) -> list[str]:
    """并行节点完成标记的稳定合并，并支持循环重置哨兵。"""
    if right and right[0] == "__replace_completed__":
        return list(dict.fromkeys(right[1:]))
    return list(dict.fromkeys([*(left or []), *(right or [])]))


def _merge_findings(
    left: list[dict[str, Any]] | None,
    right: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Findings 累加。

    并行的 check_continuity / check_redline / review_editorial 各自返回自己
    发现的问题，必须全部保留。去重是 aggregate_findings 节点的职责
    （规格 8.1 第 13 步），不在 reducer 里做——reducer 只负责不丢数据。
    """
    # `aggregate_findings` / `reset_review_cycle` 用首项哨兵显式替换当前轮，
    # 而不是让修订循环把旧轮 Findings 再次叠加。哨兵在 reducer 内剥离，
    # 因而永不进入可检查点状态。
    if right and right[0].get("__replace_findings__") is True:
        return list(right[1:])
    return [*(left or []), *(right or [])]


def _merge_constraints(
    left: list[dict[str, Any]] | None,
    right: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """约束累加。collect_constraints 的两路并行分支写各自的字段，
    但 LangGraph 在 fan-in 时仍会合并同名 key，用累加保证两路都留下。
    """
    return [*(left or []), *(right or [])]


def _merge_usage(
    left: dict[str, float] | None,
    right: dict[str, float] | None,
) -> dict[str, float]:
    """用量累加（规格 3.6：每次调用的 token 用量要能记进 agent_runs）。

    显式列出四个 key 而不是 dict 相加：漏 key 时得到 0 而不是 KeyError，
    多出未知 key 时直接丢掉，避免上游写错字段名后静默污染账单。
    """
    left = left or {}
    right = right or {}
    if right.get("__absolute__"):
        # 并行节点会读取同一审计账本；绝对快照取最大值，不能重复累加。
        return {key: max(left.get(key, 0.0), right.get(key, 0.0))
                for key in ("tokens_in", "tokens_out", "cached_tokens", "cost")}
    return {
        "tokens_in": left.get("tokens_in", 0.0) + right.get("tokens_in", 0.0),
        "tokens_out": left.get("tokens_out", 0.0) + right.get("tokens_out", 0.0),
        "cached_tokens": (
            left.get("cached_tokens", 0.0) + right.get("cached_tokens", 0.0)
        ),
        "cost": left.get("cost", 0.0) + right.get("cost", 0.0),
    }


def empty_usage() -> dict[str, float]:
    """用量字段的零值。单独提出来供节点构造增量。"""
    return {"tokens_in": 0.0, "tokens_out": 0.0, "cached_tokens": 0.0, "cost": 0.0}


class GateDecision(BaseModel):
    """网关判定结果（规格 9.1 的四类网关共用）。

    `passed=False` 时 `reason` 必填且必须是中文——规格 16 要求
    「找不到就阻止运行，不静默回退」，阻止时必须说清为什么。
    校验器强制这一点，网关代码写漏理由会当场失败而不是静默放行。
    """

    model_config = ConfigDict(extra="forbid")

    #: 是否通过。
    passed: bool
    #: 不通过的中文理由。通过时为 None。
    reason: str | None = None
    #: 判定依据的明细，供 UI 展示与排查（例如缺失字段列表、命中的红线条目）。
    details: dict[str, Any] = Field(default_factory=dict)

    def require_reason(self) -> str:
        """取不通过理由；通过时调用是编程错误。"""
        if self.passed:
            raise ValueError("网关已通过，没有拒绝理由")
        return self.reason or "网关未通过，但未给出理由"


class ChapterWorkflowState(BaseModel):
    """章节生成工作流的状态。

    字段分组与来源节点见类内注释。所有字段都可序列化（str / int / float /
    bool / dict / list / None），保证 `NovelOSCheckpointer` 能写进
    `workflow_checkpoints`（规格 9.6）。
    """

    # extra="forbid"：节点返回了未声明的 key 时当场失败。
    # 拼错字段名在 LangGraph 里本来会静默丢弃更新，那种 bug 极难查。
    model_config = ConfigDict(extra="forbid")

    # ========================================================================
    # 身份与定位（来源：执行器在启动图之前填好，节点只读）
    # ========================================================================

    #: 任务 ID。来自 `JobStore.create`，是 jobs 表的主键。
    job_id: str
    #: 项目 ID。
    project_id: str
    #: LangGraph 线程 ID，检查点按它分组（`workflow_checkpoints.thread_id`）。
    thread_id: str
    #: 目标章节 ID。规划阶段可能尚未建章，故允许为空。
    chapter_id: str | None = None
    #: 状态契约版本，续跑时用来判断旧检查点是否兼容。
    contract_version: str = WORKFLOW_STATE_CONTRACT_VERSION
    #: 无此字段的旧检查点继续走原图；新任务由执行器明确写入 compact。
    workflow_profile: str = "legacy"
    #: 综合审稿提取的候选事实，校验后才写入 truth_events，不能直接进入 Canon。
    review_truth_events: list[dict[str, Any]] = Field(default_factory=list)

    #: 当前节点名。每个节点入口更新，供 jobs 表的 current_node 与续跑定位
    #: （规格 9.2：续跑必须从最后一个成功节点开始）。
    current_node: Annotated[str | None, _merge_current_node] = None
    #: 已成功完成的节点名序列。续跑时据此跳过已完成节点，不重跑整章。
    completed_nodes: Annotated[list[str], _merge_completed_nodes] = Field(default_factory=list)

    # ========================================================================
    # 步骤 1：confirm_intent（网关，规格 8.1 第 1 步）
    # ========================================================================

    #: 用户请求的生成意图原文，由执行器从 job 参数带入。
    intent_request: dict[str, Any] = Field(default_factory=dict)
    #: 意图确认网关的判定结果。
    intent_gate: GateDecision | None = None

    # ========================================================================
    # 步骤 2：build_context（确定性，规格 8.1 第 2 步、11.3）
    # ========================================================================

    #: 组装好的 ContextPacket 的 ID。**只放引用不放内容**——
    #: ContextPacket 可达数万 token，塞进 state 会让每个检查点都膨胀一份。
    context_packet_id: str | None = None
    #: ContextPacket 的 token 总量，网关判预算时要用（规格 11.4）。
    context_total_tokens: int = 0
    #: 被裁剪掉的来源类型列表，供 UI 提示「哪些上下文没进去」。
    context_truncated_sources: list[str] = Field(default_factory=list)

    # ========================================================================
    # 步骤 3：update_outline（Agent: outline_director，规格 8.1 第 3 步）
    # ========================================================================

    #: 近纲是否被本次生成调整过。
    outline_updated: bool = False
    #: 大纲调整摘要，中文，供后续节点与 UI 使用。
    outline_change_summary: str | None = None

    # ========================================================================
    # 步骤 4：plan_chapter（Planning Crew，规格 8.1 第 4 步、9.7）
    # ========================================================================

    #: ChapterBlueprint。Planning Crew 的收敛输出，必须过 Schema 校验
    #: （规格 9.7 第 8 条），这里存校验后的 dict。
    chapter_blueprint: dict[str, Any] | None = None

    # ========================================================================
    # 步骤 5：plan_pacing（Agent: pacing_controller，规格 8.1 第 5 步）
    # ========================================================================

    #: PacingPlan：本章在连载节奏中的位置与张力曲线。
    pacing_plan: dict[str, Any] | None = None

    # ========================================================================
    # 步骤 6：plan_foreshadow（Agent: foreshadow_tracker，规格 8.1 第 6 步）
    # ========================================================================

    #: ForeshadowPlan：本章要埋的伏笔与要回收的伏笔。
    foreshadow_plan: dict[str, Any] | None = None

    # ========================================================================
    # 步骤 7：collect_constraints（并行 Agent，规格 8.1 第 7 步）
    # ========================================================================

    #: 角色约束，来自 character_keeper。Reducer 累加。
    character_constraints: Annotated[
        list[dict[str, Any]], _merge_constraints
    ] = Field(default_factory=list)
    #: 世界观约束，来自 worldbuilding_keeper。Reducer 累加。
    worldbuilding_constraints: Annotated[
        list[dict[str, Any]], _merge_constraints
    ] = Field(default_factory=list)

    # ========================================================================
    # 步骤 8：quality_gate_blueprint（网关，规格 8.1 第 8 步、9.1）
    # ========================================================================

    #: 蓝图完整性 + 红线网关的判定结果。
    blueprint_gate: GateDecision | None = None
    #: 上一章的 central_question，由上下文装配阶段注入；节点不查库。
    previous_central_question: str | None = None
    #: 最近章节的 hook_type，按时间从近到远排列；节点不查库。
    recent_hook_types: list[str] = Field(default_factory=list)
    #: B1.e 的只读 CraftReference 阈值；由工作流入口/服务解析后注入。
    max_same_hook_type_streak: int = Field(default=3, ge=1, le=100)
    hook_threshold_source: str = "explicit_default"
    hook_threshold_reason: str = "无 CraftReference 基线，使用代码明确声明的默认值 3。"
    #: E1 显式节奏/伏笔阈值；由入口解析后注入，节点不查库。
    payoff_interval_words: int = 2400
    payoff_threshold_source: str = "explicit_default"
    payoff_threshold_reason: str = "无 CraftReference，使用明确默认值 2400。"
    foreshadow_typical_span: int = 20
    foreshadow_threshold_source: str = "explicit_default"
    foreshadow_threshold_reason: str = "无 CraftReference，使用明确默认值 20。"
    #: E1 显式节奏/伏笔阈值；由入口解析后注入，节点不查库。
    payoff_interval_words: int = 2400
    payoff_threshold_source: str = "explicit_default"
    payoff_threshold_reason: str = "无 CraftReference，使用明确默认值 2400。"
    foreshadow_typical_span: int = 20
    foreshadow_threshold_source: str = "explicit_default"
    foreshadow_threshold_reason: str = "无 CraftReference，使用明确默认值 20。"
    #: 只读 StyleProfile 统计基线；不进入 ContextPacket。
    style_profile: dict[str, Any] | None = None
    #: 只读 CraftReference 创作基线；同样不进入 ContextPacket。
    #:
    #: 与上面的阈值三项（payoff_interval_words 等）来自同一份 CraftReference，
    #: 但用途不同：那三项是**给确定性检查用的数字**，这一份是**给写手看的
    #: 创作意图**（核心爽点、主角代价、金手指限制）。只传阈值的话，写手
    #: 知道「每 2400 字要有爽点」却不知道爽点是什么。
    craft_reference: dict[str, Any] | None = None
    #: 作者偏好（Canon，且不是未确认的推断），由入口查库放进来；同样不进 ContextPacket。
    #: 取数规则见 `services.author_preferences`。空列表表示作者没录，写手据此明说「无」。
    author_preferences: list[dict[str, Any]] = Field(default_factory=list)
    #: 最近几章反复出现的短语，由入口查库算好（`services.phrase_repetition`）；
    #: 写手据此避开跨章口头禅。同样不进 ContextPacket。
    recurring_phrases: list[str] = Field(default_factory=list)

    # ========================================================================
    # 步骤 9 之后（W24 审校节点）
    # ========================================================================

    #: 正文初稿（write_prose 的输出，规格 8.1 第 9 步）。
    prose_draft: str | None = None
    #: 当前任务的可选草稿。它们只存在于 job/thread 检查点，绝不属于 Canon。
    #: 每项包含稳定 candidate_id、ordinal、content、content_hash、source_node、
    #: revision_round 与 status，供 Jobs candidates API 投影读取。
    draft_candidates: list[dict[str, Any]] = Field(default_factory=list)
    #: 当前进入审校链的候选下标。None 表示尚未产生候选。
    selected_draft_index: int | None = None
    #: 当前进入审校链的稳定候选标识；Jobs API 的选择操作以该值为唯一输入。
    selected_candidate_id: str | None = None
    #: 已选择候选的内容哈希。Findings 与 RevisionPatch 必须绑定此值，
    #: 防止切换候选后沿用旧正文的审校结论。
    selected_draft_hash: str | None = None
    #: 修订轮次。0 为初稿，apply_revision 成功应用一轮后 +1。
    revision_round: int = 0
    #: 一次显式审校批次的标识。普通续跑复用，换稿重审另建；旧检查点兼容空值。
    review_batch_id: str = ""
    #: 事实级连续性 Agent 在草稿阶段提取的 candidate 事件摘要。
    truth_events: list[dict[str, Any]] = Field(default_factory=list)
    #: 本轮事实冲突摘要；不放 Database/Repository 句柄。
    fact_conflicts: list[dict[str, Any]] = Field(default_factory=list)
    #: 本轮事实冲突摘要；不放 Database/Repository 句柄。
    fact_conflicts: list[dict[str, Any]] = Field(default_factory=list)
    #: 本轮事实检测显式跳过的项目（原因必须可见，不得静默放行或拦截）。
    fact_validation_skips: list[dict[str, Any]] = Field(default_factory=list)
    #: 本轮审校的质量问题列表。多个检查节点并行产出时由 reducer 累加。
    findings: Annotated[list[dict[str, Any]], _merge_findings] = Field(
        default_factory=list
    )
    #: 已完成审校轮的可追溯快照；当前轮 Findings 被下一轮替换时保留到这里。
    findings_history: list[list[dict[str, Any]]] = Field(default_factory=list)
    #: 本轮成功完成检查的来源；空意见仍有记录，失败或跳过不登记。
    reviewed_sources: Annotated[list[str], _merge_completed_nodes] = Field(default_factory=list)
    #: 修订补丁（revise_draft 的输出，规格 8.1 第 14 步）。
    revision_patch: dict[str, Any] | None = None
    #: 当前补丁基于的正文哈希，用于拒绝候选切换后的错位应用。
    revision_patch_base_hash: str | None = None
    #: 每个完整审校轮的 defect/blocker 数。flat/blocker 不进入该序列。
    defect_blocker_history: list[int] = Field(default_factory=list)
    #: 质量评估（quality_gate_revision 的输出）。
    quality_assessment: dict[str, Any] | None = None
    #: 当前自动修订停止或达标的枚举值，供条件边只读判定。
    termination_reason: str | None = None
    #: 人审恢复的用户决定；只接受 approved / revise / abort。
    human_review_decision: str | None = None
    #: 作者本轮要求修订的文字，必须传到修订 Agent，不能仅留在 HTTP 请求里。
    human_review_feedback: str | None = None
    #: approved 后已准备好等待 Phase 9 显式 Canon 提交的数据标记。
    awaiting_explicit_commit: bool = False
    #: 由生成图形成、但尚未由用户在 Canon 确认界面勾选的变更提案。
    canon_change_proposals: list[dict[str, Any]] = Field(default_factory=list)

    # ========================================================================
    # 选区 / 光标分支（规格 6：选区扩写、润色、重写是创作模式的入口之一）
    #
    # 这一组只在选区分支里有值。整章生成走的是上面那条链，不碰它们。
    # ========================================================================

    #: 这次跑的是哪种操作。空表示整章生成那条链。
    #:
    #: 由 confirm_intent 从 `intent_request["operation"]` 抄进 state，
    #: 之后的条件边只读这个字段。不让条件边直接读 intent_request：
    #: 那是外部请求的原样投影，形状由 API 决定；路由判据必须是 state 自己的
    #: 一个受控字段，否则改一次请求体字段名就会静默改变路由。
    selection_operation: str | None = None
    #: 选区在库里那份正文上的字符偏移量。续写时 start == end（光标位置）。
    selection_start: int | None = None
    selection_end: int | None = None
    #: 选中的原文。续写时为空串。
    selected_text: str | None = None
    #: 发起操作那一刻库里正文的哈希，用于补丁落库时的 base_draft_hash。
    selection_source_hash: str | None = None
    #: 改写 / 扩写 / 润色 / 续写产出的新文，待落成补丁。
    selection_result_text: str | None = None
    #: 总结的结果（ChapterSummary 的投影）。只回给界面，不写 chapters.summary
    #: ——那个字段是已提交正文的派生物（最高原则 13：草稿不是事实）。
    chapter_summary: dict[str, Any] | None = None
    #: 落库后的补丁 id，供前端定位。
    selection_patch_id: str | None = None

    # ========================================================================
    # 用量与错误
    # ========================================================================

    #: 累计用量，Reducer 累加。四个 key 见 `empty_usage()`。
    usage: Annotated[dict[str, float], _merge_usage] = Field(
        default_factory=empty_usage
    )

    #: 失败的中文说明。节点抛异常时由执行器写入，供 jobs.error_detail。
    error_message: str | None = None
    #: 失败发生在哪个节点，供续跑定位。
    error_node: str | None = None
