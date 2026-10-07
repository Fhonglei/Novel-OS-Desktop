"""章节生成工作流的 LangGraph 图装配。

规格依据：
- 第 8.1 节：章节生成十七步主干。
- 第 9.2 节：检查点与续跑——每个节点执行前后都要写 workflow_checkpoints；
  重启后必须能列出未完成任务并支持续跑；续跑必须从最后一个成功节点开始。
- 第 9.6 节：自研 NovelOSCheckpointer(BaseCheckpointSaver[int])。

## 图结构

W23 范围：前 8 个节点的线性链，无分支、无循环。

    confirm_intent
        ↓
    build_context
        ↓
    update_outline
        ↓
    plan_chapter
        ↓
    plan_pacing
        ↓
    plan_foreshadow
        ↓
    collect_constraints
        ↓
    quality_gate_blueprint
        ↓
    END

步骤 9 到 17（write_prose 及之后）会引入分支（网关判定）与循环
（修订轮次），在后续轮次加入图中。

## 依赖注入

节点函数需要的依赖（Repository、Agent、Crew、CancellationRegistry）
通过闭包注入，不从 state 里取——那些资源句柄不可序列化。
`WorkflowDependencies` 是依赖容器，图装配时传入所有依赖，
由 `make_*` 函数闭包捕获。

## 检查点与续跑

LangGraph 的检查点机制：
- 图启动时指定 `checkpointer` 与 `thread_id`。
- 每个节点执行完后，LangGraph 自动调用 `checkpointer.put()` 写入当前 state。
- 续跑时，用同一 `thread_id` 启动图，LangGraph 从最后一个检查点恢复 state，
  继续执行后续节点。

节点函数只需在入口更新 `current_node` 与出口更新 `completed_nodes`，
无需显式调用 checkpointer。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from schemas.workflow import ChapterWorkflowState
from services.job_execution import CancellationRegistry
from workflows.checkpointer import NovelOSCheckpointer
from workflows.nodes import (
    confirm_intent,
    confirm_selection_intent,
    make_continue_prose,
    make_persist_selection_patch,
    make_rewrite_selection,
    make_summarize_selection,
    make_build_context,
    make_check_continuity,
    make_check_redline,
    make_collect_constraints,
    make_plan_chapter,
    make_plan_foreshadow,
    make_plan_pacing,
    make_prepare_canon_proposals,
    make_review_editorial,
    make_update_outline,
    make_detect_ai_style,
    make_revise_draft,
    make_write_prose,
    quality_gate_revision,
    reset_review_cycle,
    make_aggregate_findings,
    apply_revision,
    human_review_gate,
    quality_gate_blueprint,
)
from workflows.ports import (
    CheckerPort,
    ComprehensiveReviewerPort,
    ConstraintKeeperPort,
    ContextBuilderPort,
    ContextPacketBridgePort,
    ForeshadowTrackerPort,
    OutlineDirectorPort,
    PacingControllerPort,
    PlanningCrewPort,
    ReviewerPort,
    ReviewFindingWriterPort,
    ProseWriterPort,
    AiStyleDetectorPort,
    DraftRevisorPort,
    DraftWriterPort,
    FactValidationPort,
    ProseContinuerPort,
    SelectionPatchWriterPort,
    StructuredCheckerPort,
    SummarizerPort,
    WorkflowDependencyNotWiredError,
)


@dataclass(frozen=True)
class WorkflowDependencies:
    """工作流依赖容器。

    图装配时传入所有依赖，由节点的 `make_*` 函数闭包捕获。
    这些依赖不进入 state（不可序列化），只在节点函数内通过闭包访问。
    """

    context_builder: ContextBuilderPort
    outline_director: OutlineDirectorPort
    planning_crew: PlanningCrewPort
    pacing_controller: PacingControllerPort
    foreshadow_tracker: ForeshadowTrackerPort
    character_keeper: ConstraintKeeperPort
    worldbuilding_keeper: ConstraintKeeperPort
    cancellation: CancellationRegistry
    context_packet_bridge: ContextPacketBridgePort | None = None
    # W24 审校与检测节点
    editorial_reviewer: ReviewerPort | None = None
    reviewer_reader: ReviewerPort | None = None
    reviewer_professional: ReviewerPort | None = None
    reviewer_editor: ReviewerPort | None = None
    continuity_checker: CheckerPort | None = None
    redline_checker: CheckerPort | None = None
    prose_writer: ProseWriterPort | None = None
    ai_style_detector: AiStyleDetectorPort | None = None
    draft_revisor: DraftRevisorPort | None = None
    fact_validation: FactValidationPort | None = None
    # 选区 / 光标分支。整章生成不用这三个，所以允许为 None——
    # 真正跑到那条分支而它们没接线时，`_missing` 会抛中文错误。
    prose_continuer: ProseContinuerPort | None = None
    summarizer: SummarizerPort | None = None
    selection_patch_writer: SelectionPatchWriterPort | None = None
    #: 人审批准后把整章草稿落到 `chapters.draft_content` 的端口。
    #:
    #: 允许为 None：不接线时整章链照样跑完，只是正文停留在检查点里，用户既看不到
    #: 也提交不了（见 `DraftWriterPort`）。这里刻意不用 `_missing` 占位，因为
    #: 那会把「装配漏了」变成运行时才暴露的失败。
    draft_writer: DraftWriterPort | None = None
    #: 执行器注入完整审校轮持久化端口，纯图单测可只验证汇总逻辑。
    finding_writer: ReviewFindingWriterPort | None = None
    #: 选区改写用的修订端口。
    #:
    #: 与 `draft_revisor` 分开而不是复用同一个字段：两者都调 reviser Agent，
    #: 但喂给它的 context 形状不同——整章那条链给 `prose_draft + findings`
    #: （按审校意见修整章），选区给 `selected_text + instruction`
    #: （按用户要求改一段）。共用一个字段会让其中一条链拿到错误形状的 context，
    #: 而那不会报错，只会让模型收到一份缺字段的 prompt。
    selection_revisor: DraftRevisorPort | None = None
    #: 新任务使用精简职责；旧端口保留以恢复已经开始的任务。
    compact_planner: PlanningCrewPort | None = None
    comprehensive_reviewer: ComprehensiveReviewerPort | None = None
    #: 每个执行图独享校验结果，避免并发章节混用 get_last_conflicts/get_last_skips。
    fact_validation_factory: Callable[[], FactValidationPort] | None = None
    usage_reader: Callable[[str], dict[str, float]] | None = None


def _missing(name: str) -> Any:
    """返回在首次执行时抛中文错误的依赖占位。"""
    class Missing:
        def __getattr__(self, method: str) -> Any:
            def fail(*args: Any, **kwargs: Any) -> Any:
                raise WorkflowDependencyNotWiredError(name, planned_phase="Phase 7 W26")
            return fail
    return Missing()


def _revision_route(state: ChapterWorkflowState) -> str:
    if state.termination_reason == "user_aborted":
        return "end"
    if state.termination_reason in {
        "quality_met", "max_rounds", "blocker_not_decreasing", "token_budget_exceeded",
    }:
        return "human_review"
    return "revise"


def _review_decision_route(state: ChapterWorkflowState) -> str:
    if state.human_review_decision == "approved":
        return "prepare_canon"
    if state.human_review_decision == "revise":
        return "revise"
    return "end"


def _blueprint_route(state: ChapterWorkflowState) -> str:
    # 蓝图按钮只授权规划，不能在作者核对前继续消耗写作与审校调用。
    return "end" if state.intent_request.get("operation") == "blueprint_generate" else "write"


#: 走选区 / 光标分支的 operation 值。
#:
#: 与 `JobType` 里对应的成员一一对应，但刻意不直接引用那个枚举：这里判定的是
#: **意图请求里的 operation 字符串**，而 job_type 是任务表的分类。两者目前同名，
#: 但让路由依赖 JobType 会把「任务怎么归类」与「图怎么走」绑在一起，
#: 将来加一个不产生新 job_type 的操作就会卡住。
SELECTION_OPERATIONS: frozenset[str] = frozenset({
    "selection_polish", "selection_rewrite", "selection_expand",
    "chapter_continue", "chapter_summarize",
})


def _entry_route(state: ChapterWorkflowState) -> str:
    """入口分流：整章生成，还是选区 / 光标操作。

    ## 为什么分流点在入口而不是 build_context 之后

    选区分支也需要上下文，所以「在 build_context 之后再分」看起来更省。但整章
    那条链的 `build_context` 之后紧接着是 `update_outline` 与 `plan_chapter`
    ——固定边，跑不掉。要在那之后分流就得把那两条边也改成条件边，于是整章那条
    已经验证过的链被动了两处。

    在入口分流的代价只是选区分支要自己接一次 build_context，收益是整章链
    一条边都不用改。
    """
    if (state.intent_request.get("operation") or "") in SELECTION_OPERATIONS:
        return "selection"
    return "chapter"


def _selection_route(state: ChapterWorkflowState) -> str:
    """选区分支内部分流：改写类 / 续写 / 总结。

    三条路的形态不同：改写与续写产出补丁并要过红线与连续性检查，
    总结不改正文因此不需要检查（它读的是已有文字，不产生新文本）。
    """
    operation = state.selection_operation or ""
    if operation == "chapter_summarize":
        return "summarize"
    if operation == "chapter_continue":
        return "continue"
    return "rewrite"


def build_chapter_workflow_graph(
    deps: WorkflowDependencies,
    checkpointer: NovelOSCheckpointer | None = None,
    *,
    workflow_profile: str = "legacy",
) -> CompiledStateGraph:
    """构造章节生成工作流的 LangGraph 图。

    Args:
        deps: 依赖容器，包含所有节点需要的 Port 实现与 CancellationRegistry。
        checkpointer: 检查点存储。**必须在这里传**——LangGraph 的
            checkpointer 是 `compile()` 的参数（vendor 源码
            `StateGraph.compile` 的第一个关键字参数），传给 `invoke()`
            会被静默忽略，结果是一条检查点都不写、规格 9.2 完全落空。
            允许为 None 只为纯图结构单测；生产路径必须传。

    Returns:
        编译好的 LangGraph 图，ready to invoke。
    """
    if workflow_profile == "compact":
        from workflows.compact_graph import build_compact_workflow_graph
        return build_compact_workflow_graph(deps, checkpointer)
    if workflow_profile != "legacy":
        raise ValueError(f"无法识别工作流版本：{workflow_profile}")
    graph = StateGraph(ChapterWorkflowState)
    from workflows.usage import track_usage

    def add_node(name, node):
        graph.add_node(name, track_usage(name, node, deps.usage_reader))

    # 添加节点（节点名必须与 ChapterWorkflowState.current_node 写入值一致）
    add_node("confirm_intent", confirm_intent)
    add_node("build_context", make_build_context(
        deps.context_builder, deps.cancellation
    ))
    add_node("update_outline", make_update_outline(
        deps.outline_director, deps.context_packet_bridge, deps.cancellation
    ))
    add_node("plan_chapter", make_plan_chapter(
        deps.planning_crew, deps.cancellation
    ))
    add_node("plan_pacing", make_plan_pacing(
        deps.pacing_controller, deps.cancellation
    ))
    add_node("plan_foreshadow", make_plan_foreshadow(
        deps.foreshadow_tracker, deps.cancellation
    ))
    add_node("collect_constraints", make_collect_constraints(
        deps.character_keeper, deps.worldbuilding_keeper, deps.cancellation
    ))
    add_node("quality_gate_blueprint", quality_gate_blueprint)
    add_node("write_prose", make_write_prose(
        deps.prose_writer or _missing("prose_writer"), deps.cancellation, deps.usage_reader
    ))
    add_node("review_editorial", make_review_editorial(
        deps.editorial_reviewer or deps.reviewer_reader or _missing("editorial_reviewer"),
        deps.reviewer_professional,
        deps.reviewer_editor,
        deps.cancellation,
    ))
    add_node("check_continuity", make_check_continuity(
        deps.continuity_checker or _missing("continuity_checker"), deps.cancellation,
        deps.fact_validation,
    ))
    add_node("check_redline", make_check_redline(
        deps.redline_checker or _missing("redline_checker"), deps.cancellation
    ))
    add_node("detect_ai_style", make_detect_ai_style(
        deps.ai_style_detector or _missing("ai_style_detector"), deps.cancellation
    ))
    add_node("aggregate_findings", make_aggregate_findings(deps.finding_writer))
    add_node("quality_gate_revision", quality_gate_revision)
    add_node("revise_draft", make_revise_draft(
        deps.draft_revisor or _missing("draft_revisor"), deps.cancellation
    ))
    add_node("apply_revision", apply_revision)
    add_node("reset_review_cycle", reset_review_cycle)
    add_node("human_review_gate", human_review_gate)
    # draft_writer 不给 `_missing` 兜底：没接线时 `make_prepare_canon_proposals`
    # 只跳过落库，图照样跑完——而那恰好是要修的缺陷。用 None 让「没接线」在
    # 装配处就看得见，而不是等到运行时才炸一句依赖未接线。
    add_node("prepare_canon_proposals", make_prepare_canon_proposals(
        deps.draft_writer
    ))

    # ------------------------------------------------------------------
    # 选区 / 光标分支的节点。见 nodes.py 里那一段分节注释。
    # ------------------------------------------------------------------
    add_node("confirm_selection_intent", confirm_selection_intent)
    add_node("build_selection_context", make_build_context(
        deps.context_builder, deps.cancellation
    ))
    add_node("rewrite_selection", make_rewrite_selection(
        deps.selection_revisor or _missing("selection_revisor（选区改写）"),
        deps.context_packet_bridge,
        deps.cancellation,
    ))
    add_node("continue_prose", make_continue_prose(
        deps.prose_continuer or _missing("prose_continuer（续写）"),
        deps.context_packet_bridge,
        deps.cancellation,
    ))
    add_node("summarize_selection", make_summarize_selection(
        deps.summarizer or _missing("summarizer（摘要）"),
        deps.cancellation,
    ))
    add_node("check_selection_redline", make_check_redline(
        deps.redline_checker or _missing("redline_checker"), deps.cancellation
    ))
    add_node("check_selection_continuity", make_check_continuity(
        deps.continuity_checker or _missing("continuity_checker"), deps.cancellation,
        deps.fact_validation,
    ))
    add_node("persist_selection_patch", make_persist_selection_patch(
        deps.selection_patch_writer or _missing("selection_patch_writer（补丁落库）"),
        deps.cancellation,
    ))

    graph.set_entry_point("confirm_intent")
    # 分流放在 confirm_intent **之后**，入口保持无条件。
    #
    # 试过 `set_conditional_entry_point`，那样会坏掉 `update_state`：
    # LangGraph 在 update_state 时会求值 `__start__` 上的分支路由，而求值前要把
    # **增量更新字典**强制转成 ChapterWorkflowState（vendor 源码
    # `graph/state.py::_coerce_state`）。增量字典里没有 job_id / project_id /
    # thread_id 这三个必填字段，于是直接 ValidationError，端点回 500。
    #
    # 候选切换（jobs_service.select_candidate）与 Blueprint 修改
    # （executor.update_blueprint）都走 update_state，所以那条路不能用。
    #
    # 放在 confirm_intent 之后没有这个问题，代价只是选区请求也过一遍那个网关
    # ——它只检查 intent_request 非空，对选区请求同样成立。
    graph.add_conditional_edges(
        "confirm_intent",
        _entry_route,
        {"chapter": "build_context", "selection": "confirm_selection_intent"},
    )
    graph.add_edge("build_context", "update_outline")
    graph.add_edge("update_outline", "plan_chapter")
    graph.add_edge("plan_chapter", "plan_pacing")
    graph.add_edge("plan_pacing", "plan_foreshadow")
    graph.add_edge("plan_foreshadow", "collect_constraints")
    graph.add_edge("collect_constraints", "quality_gate_blueprint")
    graph.add_conditional_edges(
        "quality_gate_blueprint", _blueprint_route, {"write": "write_prose", "end": END}
    )
    graph.add_edge("write_prose", "review_editorial")
    graph.add_edge("write_prose", "check_continuity")
    graph.add_edge("write_prose", "check_redline")
    graph.add_edge("write_prose", "detect_ai_style")
    for branch in ("review_editorial", "check_continuity", "check_redline", "detect_ai_style"):
        graph.add_edge(branch, "aggregate_findings")
    graph.add_edge("aggregate_findings", "quality_gate_revision")
    graph.add_conditional_edges(
        "quality_gate_revision",
        _revision_route,
        {"revise": "revise_draft", "human_review": "human_review_gate", "end": END},
    )
    graph.add_edge("revise_draft", "apply_revision")
    graph.add_edge("apply_revision", "reset_review_cycle")
    for branch in ("review_editorial", "check_continuity", "check_redline", "detect_ai_style"):
        graph.add_edge("reset_review_cycle", branch)
    graph.add_conditional_edges(
        "human_review_gate",
        _review_decision_route,
        {
            "prepare_canon": "prepare_canon_proposals",
            "revise": "revise_draft",
            "end": END,
        },
    )
    graph.add_edge("prepare_canon_proposals", END)

    # ------------------------------------------------------------------
    # 选区 / 光标分支的边
    #
    # 改写与续写：产出新文 → 红线与连续性并行检查**新文** → 落成待确认补丁。
    # 总结：不产生新正文，因此不过检查，直接结束。
    # ------------------------------------------------------------------
    graph.add_edge("confirm_selection_intent", "build_selection_context")
    graph.add_conditional_edges(
        "build_selection_context",
        _selection_route,
        {
            "rewrite": "rewrite_selection",
            "continue": "continue_prose",
            "summarize": "summarize_selection",
        },
    )
    # 检查跑在改写之后：要拦的是 AI 写出来的东西，不是用户原来的文字。
    for producer in ("rewrite_selection", "continue_prose"):
        graph.add_edge(producer, "check_selection_redline")
        graph.add_edge(producer, "check_selection_continuity")
    for checker in ("check_selection_redline", "check_selection_continuity"):
        graph.add_edge(checker, "persist_selection_patch")
    graph.add_edge("persist_selection_patch", END)
    graph.add_edge("summarize_selection", END)

    return graph.compile(checkpointer=checkpointer)


def invoke_workflow(
    graph: CompiledStateGraph,
    initial_state: dict[str, Any],
    thread_id: str,
) -> dict[str, Any]:
    """执行工作流图，返回最终 state。

    Args:
        graph: 编译好的图。检查点存储已在 `compile()` 时绑定，
            这里不再传——传了也不生效（见 build_chapter_workflow_graph 的说明）。
        initial_state: 初始 state dict（至少含 job_id / project_id / thread_id）。
        thread_id: LangGraph 线程 ID，检查点按它分组。

    Returns:
        最终 state 的 dict 形式。
    """
    config = {"configurable": {"thread_id": thread_id}}
    return graph.invoke(initial_state, config=config)
