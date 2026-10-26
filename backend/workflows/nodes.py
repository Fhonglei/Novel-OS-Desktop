"""章节生成工作流的前 8 个节点实现。

规格依据：
- 第 8.1 节：章节生成十七步主干（规格文件 486-507 行）。
- 设计文档：docs/phase-0-design.md 第 7.2 节（1377-1402 行）的 21 节点表。
- 第 9.1 节：四类网关表——网关不通过时必须给出中文理由并让 job 进入正确状态。
- 第 9.2 节：检查点与续跑——每个节点执行前后都要写 workflow_checkpoints。

W23 范围：前 8 个节点
    1. confirm_intent（网关）
    2. build_context（确定性）
    3. update_outline（outline_director）
    4. plan_chapter（Planning Crew）
    5. plan_pacing（pacing_controller）
    6. plan_foreshadow（foreshadow_tracker）
    7. collect_constraints（character_keeper + worldbuilding_keeper 并行）
    8. quality_gate_blueprint（网关）

步骤 9 到 17（write_prose 及之后）留给后续轮次。

## 节点契约

每个节点函数签名：`def node(state: ChapterWorkflowState) -> dict[str, Any]`，
返回的 dict 会被 LangGraph 合并回 state（默认覆盖，Annotated reducer 累加）。

节点内部通过闭包访问依赖（`WorkflowDependencies`），不从 state 里取
Database / Repository / Provider 等资源句柄（规格明确：那些东西不可序列化）。

## 检查点写入时机

规格 9.2 要求「每个节点执行前后都要写 workflow_checkpoints」。
LangGraph 的 `NovelOSCheckpointer` 在图执行过程中自动写检查点：
- 节点入口：state 更新 current_node 后，图自动写一次（「准备执行该节点」）。
- 节点出口：state 合并节点返回值后，图自动写一次（「该节点已完成」）。

因此节点函数只需在入口更新 `current_node` 与 `completed_nodes`，
无需显式调用 checkpointer——图的执行器负责那一层。
"""

from __future__ import annotations

import hashlib
import logging
import re
from typing import Any

from schemas.outline import OutlineDirectorInput, OutlineDirectorTask
from schemas.workflow import ChapterWorkflowState, GateDecision
from schemas.writing import INSERTION_MAX_CHARS
from services.job_execution import CancellationRegistry
from utils.creative_requirements import render_creative_requirements
from workflows.ports import (
    CheckerPort,
    ConstraintKeeperPort,
    ContextBuilderPort,
    ContextPacketBridgePort,
    ContextPacketUnavailableError,
    DraftRevisorPort,
    DraftWriterPort,
    ForeshadowTrackerPort,
    GateRejectedError,
    OutlineDirectorPort,
    PacingControllerPort,
    PlanningCrewPort,
    ProseContinuerPort,
    ReviewerPort,
    ReviewFindingWriterPort,
    SelectionPatchWriterPort,
    StructuredCheckerPort,
    SummarizerPort,
    FactValidationPort,
    WorkflowDomainError,
)

logger = logging.getLogger("novel_os.workflows.nodes")


def already_done(state: ChapterWorkflowState, node_name: str) -> bool:
    """该节点是否已在之前的执行里成功完成。

    续跑的核心（规格 9.2：续跑必须从最后一个成功节点开始，
    不得重跑整章）。已完成的节点直接返回空更新，不再调用 Agent、
    不再消耗 token。

    判定依据是 state 里的 `completed_nodes`——它随检查点一起持久化，
    因此进程重启后依然有效。
    """
    if node_name in state.completed_nodes:
        logger.info(
            "[%s] job=%s 已完成过，续跑时跳过", node_name, state.job_id
        )
        return True
    return False


def _mark_done(state: ChapterWorkflowState, node_name: str) -> list[str]:
    """把节点追加进已完成列表，去重。"""
    if node_name in state.completed_nodes:
        return list(state.completed_nodes)
    return [*state.completed_nodes, node_name]


def _usable_truth_events(
    raw_events: list[Any], *, chapter_id: str, prose: str, job_id: str,
    skips: list[dict[str, Any]] | None = None,
) -> list[Any]:
    """把连续性检查器提取的事实转成 TruthEvent，坏的逐条丢弃而不是整章失败。

    ## chapter_id 由编排层盖章

    检查器的上下文里**没有** chapter_id（见 `check_continuity` 组装的 context），
    模型只能编一个。编错了，`persist_and_check` 就抛「chapter_id 必须与当前草稿
    章节一致」，异常一路冒到工作流顶层——已经写好的正文随任务失败一起丢掉。
    桩上游会造出一致的 id，所以测试一直绿；首页待办的测试注释记着真实数据里
    这条踩过 7 次，2026-09-29 的真实整章实测也死在这里。
    事件属于哪一章是编排层确定的事实，不该由模型声明。

    ## 单条无效只丢这一条

    结构不合法、引用区间越出正文，都是「这一条事实提取错了」，不是「这一章
    写坏了」。整章失败的代价（正文丢失、重跑整条链的费用）远大于少一条候选
    事实——候选事实本来就要用户在确认面板里逐条确认才进 Canon。
    """
    from schemas.facts import TruthEvent

    usable: list[TruthEvent] = []
    for index, item in enumerate(raw_events):
        if not isinstance(item, dict):
            logger.warning("job=%s 第 %d 条事实不是对象，已跳过", job_id, index)
            if skips is not None:
                skips.append({"conflict_type": "invalid_event_evidence", "reason": f"第 {index + 1} 条候选事实不是对象，未参与校验。", "new_event_id": None, "existing_assertion_id": None})
            continue
        try:
            event = TruthEvent.model_validate({**item, "chapter_id": chapter_id})
            event = event.validate_against(prose)
        except ValueError as exc:  # pydantic.ValidationError 是 ValueError 的子类
            logger.warning("job=%s 第 %d 条事实无效，已跳过：%s", job_id, index, exc)
            if skips is not None:
                skips.append({"conflict_type": "invalid_event_evidence", "reason": f"第 {index + 1} 条候选事实的字段或引文无法核对，未参与校验：{exc}", "new_event_id": None, "existing_assertion_id": None})
            continue
        usable.append(event)
    return usable


def intent_params(state: ChapterWorkflowState) -> dict[str, Any]:
    """取本次操作的参数，屏蔽 `intent_request` 的两种形状。

    ## 为什么需要这个函数

    生产路径的 `intent_request` 是 `ChapterOperationIntent` 的序列化结果，
    形如 `{"operation": ..., "payload": {...}}`——参数全在 `payload` 里。
    而 W23 时期的节点（以及大量测试替身）直接读顶层同名键。

    两种读法并存的后果不是「有的地方读不到」这么轻：读不到时取的是
    默认值，于是候选数恒为 1、修订轮数恒为 3、token 预算恒为无限，
    **看起来一切正常**。近纲那一处更严重，它读不到 objective 就构造出
    空串，被 Pydantic 的 `min_length=1` 拒掉，整个生成在第 3 个节点崩掉。

    所以统一在这里合并：`payload` 优先，顶层作为回退。两种形状都能读，
    不必把所有测试替身改成嵌套形状。
    """
    merged = {k: v for k, v in state.intent_request.items() if k != "payload"}
    payload = state.intent_request.get("payload")
    if isinstance(payload, dict):
        merged.update(payload)
    return merged

# ============================================================================
# 节点 1：confirm_intent（网关）
# ============================================================================


def confirm_intent(state: ChapterWorkflowState) -> dict[str, Any]:
    """意图确认网关（规格 8.1 第 1 步、9.1 网关表）。

    检查用户请求是否包含必要字段、是否符合业务规则。
    不通过时抛 GateRejectedError，由执行器捕获并置 job 为正确状态。

    W23 范围：简化实现，检查 intent_request 非空即通过。
    完整校验（章节锁定、冲突检测等）留给后续轮次。
    """
    node_name = "confirm_intent"
    if already_done(state, node_name):
        return {}

    logger.info("[%s] job=%s 意图确认网关", node_name, state.job_id)

    # W23 简化判定：intent_request 非空即通过。
    # 完整判定（章节锁、并发冲突、卷边界）随后续步骤补齐。
    if not state.intent_request:
        reason = "生成请求为空，无法确定意图"
        logger.warning("[%s] job=%s 网关拒绝：%s", node_name, state.job_id, reason)
        raise GateRejectedError(node_name, reason)

    logger.info("[%s] job=%s 意图确认通过", node_name, state.job_id)
    return {
        "current_node": node_name,
        "intent_gate": GateDecision(passed=True),
        "completed_nodes": _mark_done(state, node_name),
    }


# ============================================================================
# 节点 2：build_context（确定性）
# ============================================================================


def make_build_context(
    context_builder: ContextBuilderPort,
    cancellation: CancellationRegistry,
):
    """构造 build_context 节点，注入 ContextBuilder 依赖。"""

    def build_context(state: ChapterWorkflowState) -> dict[str, Any]:
        """组装 ContextPacket（规格 8.1 第 2 步、11.3）。

        调用 ContextBuilder 组装上下文，只把引用（packet_id）与统计
        （total_tokens、truncated_sources）写进 state，不搬运正文
        （规格 9.6：ContextPacket 可达数万 token，塞进 state 会让检查点膨胀）。
        """
        node_name = "build_context"
        if already_done(state, node_name):
            return {}
        cancellation.check(state.job_id)
        logger.info("[%s] job=%s 组装 ContextPacket", node_name, state.job_id)

        result = context_builder.build(
            project_id=state.project_id,
            chapter_id=state.chapter_id,
            job_id=state.job_id,
        )

        logger.info(
            "[%s] job=%s ContextPacket 已组装：packet_id=%s, tokens=%d",
            node_name,
            state.job_id,
            result.get("packet_id"),
            result.get("total_tokens", 0),
        )

        return {
            "current_node": node_name,
            "context_packet_id": result.get("packet_id"),
            "context_total_tokens": result.get("total_tokens", 0),
            "context_truncated_sources": result.get("truncated_sources", []),
            "completed_nodes": _mark_done(state, node_name),
        }

    return build_context


# ============================================================================
# 节点 3：update_outline（outline_director Agent）
# ============================================================================


def make_update_outline(
    outline_director: OutlineDirectorPort,
    context_packet_bridge: ContextPacketBridgePort,
    cancellation: CancellationRegistry,
):
    """构造 update_outline 节点，注入 OutlineDirector 依赖。"""

    def update_outline(state: ChapterWorkflowState) -> dict[str, Any]:
        """近纲更新（规格 8.1 第 3 步）。

        调用 outline_director Agent，判定本次生成是否需要调整近纲。
        Agent 返回 updated(bool) / summary(str|None)。
        """
        node_name = "update_outline"
        if already_done(state, node_name):
            return {}
        cancellation.check(state.job_id)
        logger.info("[%s] job=%s 近纲更新", node_name, state.job_id)

        if context_packet_bridge is None:
            # 兼容 W23 的测试替身；生产 composition root 必须注入只读桥接。
            result = outline_director.update_outline(
                context={
                    "context_packet_id": state.context_packet_id,
                    "intent_request": state.intent_request,
                },
                job_id=state.job_id,
                node_name=node_name,
            )
        else:
            # 只读桥接：Agent 接收 packet 正文快照，不接收可自行查库的 ID。
            if not state.context_packet_id:
                raise ContextPacketUnavailableError(
                    "近纲更新缺少 ContextPacket 引用，无法构造 Agent 输入。"
                )
            packet = context_packet_bridge.get(
                packet_id=state.context_packet_id,
                project_id=state.project_id,
            )
            params = intent_params(state)
            objective = str(
                params.get("objective") or params.get("request") or ""
            ).strip()
            if not objective:
                # `OutlineDirectorTask.objective` 是 min_length=1，空串会被
                # Pydantic 拒掉，而那个报错是英文的、指向 schema 名，用户
                # 看到的是「工作流异常」而不是「谁没给目标」。这里先抛一个
                # 说得清的：objective 由服务层计算（规格 7.5），缺了就是
                # 上游少填，不是模型的问题。
                raise GateRejectedError(
                    node_name,
                    "本次生成没有可用的章节目标，无法更新近纲。"
                    "请为本章填写章节目标，或在生成时给出具体要求。",
                )
            task = OutlineDirectorTask(
                project_id=state.project_id,
                patch_id=state.job_id,
                objective=objective,
                required_level=params.get("required_level", "near_term"),
                covers_from=params.get("covers_from"),
                covers_to=params.get("covers_to"),
                volume_number=params.get("volume_number"),
            )
            director_input = OutlineDirectorInput(
                task=task,
                context_packet=packet.render(),
            )
            result = outline_director.update_outline(
                input=director_input, job_id=state.job_id, node_name=node_name
            )

        updated = result.get("updated", False)
        summary = result.get("summary")
        logger.info(
            "[%s] job=%s 近纲%s",
            node_name,
            state.job_id,
            f"已调整（{summary}）" if updated else "无需调整",
        )

        return {
            "current_node": node_name,
            "outline_updated": updated,
            "outline_change_summary": summary,
            "completed_nodes": _mark_done(state, node_name),
        }

    return update_outline


# ============================================================================
# 节点 4：plan_chapter（Planning Crew）
# ============================================================================


def make_plan_chapter(
    planning_crew: PlanningCrewPort,
    cancellation: CancellationRegistry,
):
    """构造 plan_chapter 节点，注入 Planning Crew 依赖。"""

    def plan_chapter(state: ChapterWorkflowState) -> dict[str, Any]:
        """章节蓝图生成（规格 8.1 第 4 步、9.7 Planning Crew）。

        调用 Planning Crew（三个 Agent 圆桌），产出通过 Schema 校验的
        ChapterBlueprint。规格 9.7 第 8 条要求输出必须过校验，
        失败按第 17.5 节处理（三次重试后仍失败则上报）。
        """
        node_name = "plan_chapter"
        if already_done(state, node_name):
            return {}
        cancellation.check(state.job_id)
        logger.info("[%s] job=%s Planning Crew 生成章节蓝图", node_name, state.job_id)

        context = {
            "context_packet_id": state.context_packet_id,
            "intent_request": state.intent_request,
            "outline_updated": state.outline_updated,
            "outline_change_summary": state.outline_change_summary,
            # 前几章的章末钩子类型：规划要知道才避得开，否则蓝图网关 B1.e 会拒。
            "recent_hook_types": list(state.recent_hook_types),
            "max_same_hook_type_streak": state.max_same_hook_type_streak,
        }

        blueprint = planning_crew.plan_chapter(
            context=context, job_id=state.job_id, node_name=node_name
        )

        logger.info("[%s] job=%s 章节蓝图已生成", node_name, state.job_id)

        return {
            "current_node": node_name,
            "chapter_blueprint": blueprint,
            "completed_nodes": _mark_done(state, node_name),
        }

    return plan_chapter


# ============================================================================
# 节点 5：plan_pacing（pacing_controller Agent）
# ============================================================================


def make_plan_pacing(
    pacing_controller: PacingControllerPort,
    cancellation: CancellationRegistry,
):
    """构造 plan_pacing 节点，注入 pacing_controller Agent 依赖。"""

    def plan_pacing(state: ChapterWorkflowState) -> dict[str, Any]:
        """节奏计划（规格 8.1 第 5 步）。

        调用 pacing_controller Agent，确定本章在连载节奏中的位置与张力曲线。
        """
        node_name = "plan_pacing"
        if already_done(state, node_name):
            return {}
        cancellation.check(state.job_id)
        logger.info("[%s] job=%s 节奏计划", node_name, state.job_id)

        context = {
            "project_id": state.project_id,
            "context_packet_id": state.context_packet_id,
            "chapter_blueprint": state.chapter_blueprint,
        }

        pacing = pacing_controller.plan_pacing(
            context=context, job_id=state.job_id, node_name=node_name
        )

        logger.info("[%s] job=%s 节奏计划已完成", node_name, state.job_id)

        return {
            "current_node": node_name,
            "pacing_plan": pacing,
            "completed_nodes": _mark_done(state, node_name),
        }

    return plan_pacing


# ============================================================================
# 节点 6：plan_foreshadow（foreshadow_tracker Agent）
# ============================================================================


def make_plan_foreshadow(
    foreshadow_tracker: ForeshadowTrackerPort,
    cancellation: CancellationRegistry,
):
    """构造 plan_foreshadow 节点，注入 foreshadow_tracker Agent 依赖。"""

    def plan_foreshadow(state: ChapterWorkflowState) -> dict[str, Any]:
        """伏笔计划（规格 8.1 第 6 步）。

        调用 foreshadow_tracker Agent，确定本章要埋的伏笔与要回收的伏笔。
        """
        node_name = "plan_foreshadow"
        if already_done(state, node_name):
            return {}
        cancellation.check(state.job_id)
        logger.info("[%s] job=%s 伏笔计划", node_name, state.job_id)

        context = {
            "project_id": state.project_id,
            "context_packet_id": state.context_packet_id,
            "chapter_blueprint": state.chapter_blueprint,
        }

        foreshadow = foreshadow_tracker.plan_foreshadow(
            context=context, job_id=state.job_id, node_name=node_name
        )

        logger.info("[%s] job=%s 伏笔计划已完成", node_name, state.job_id)

        return {
            "current_node": node_name,
            "foreshadow_plan": foreshadow,
            "completed_nodes": _mark_done(state, node_name),
        }

    return plan_foreshadow


# ============================================================================
# 节点 7：collect_constraints（并行 Agent）
# ============================================================================


def make_collect_constraints(
    character_keeper: ConstraintKeeperPort,
    worldbuilding_keeper: ConstraintKeeperPort,
    cancellation: CancellationRegistry,
):
    """构造 collect_constraints 节点，注入两个 keeper 依赖。"""

    def collect_constraints(state: ChapterWorkflowState) -> dict[str, Any]:
        """约束收集（规格 8.1 第 7 步，并行执行）。

        调用 character_keeper 与 worldbuilding_keeper 两个 Agent，
        并行收集角色约束与世界观约束。

        两路并行由本节点内的逻辑实现（同步调用两次，稍后可改为真正并行）。
        规格要求真正并行，但 W23 简化为串行调用——两路间无依赖，
        串行不影响正确性，只损失一点执行速度。真正并行（asyncio.gather 或
        LangGraph 的 Send）在约束 keeper 落地后补齐。
        """
        node_name = "collect_constraints"
        if already_done(state, node_name):
            return {}
        cancellation.check(state.job_id)
        logger.info(
            "[%s] job=%s 并行收集角色与世界观约束",
            node_name,
            state.job_id,
        )

        context = {
            "project_id": state.project_id,
            "context_packet_id": state.context_packet_id,
            "chapter_blueprint": state.chapter_blueprint,
        }

        # W23 简化为串行，真正并行留给 W24
        char_constraints = character_keeper.collect(
            context=context, job_id=state.job_id, node_name=f"{node_name}.character"
        )
        logger.info(
            "[%s] job=%s character_keeper 收集到 %d 条约束",
            node_name,
            state.job_id,
            len(char_constraints),
        )

        world_constraints = worldbuilding_keeper.collect(
            context=context, job_id=state.job_id, node_name=f"{node_name}.worldbuilding"
        )
        logger.info(
            "[%s] job=%s worldbuilding_keeper 收集到 %d 条约束",
            node_name,
            state.job_id,
            len(world_constraints),
        )

        # 两路写各自字段，Reducer 保证累加而不是覆盖
        return {
            "current_node": node_name,
            "character_constraints": char_constraints,
            "worldbuilding_constraints": world_constraints,
            "completed_nodes": _mark_done(state, node_name),
        }

    return collect_constraints


# ============================================================================
# 节点 8：quality_gate_blueprint（网关）
# ============================================================================


def quality_gate_blueprint(state: ChapterWorkflowState) -> dict[str, Any]:
    """蓝图完整性 + 红线网关（规格 8.1 第 8 步、9.1）。

    W24 增强：
    - B1：reader_pull 6字段检查 + 5条否决规则
    - B5：hook_assessment 接入（hook_strength=weak 触发否决）

    检查蓝图、节奏、伏笔、约束是否齐备。
    """
    node_name = "quality_gate_blueprint"
    if already_done(state, node_name):
        return {}
    logger.info("[%s] job=%s 蓝图完整性网关（含 B1/B5 增强）", node_name, state.job_id)

    updates = {"current_node": node_name}

    # 基础字段检查（W23）
    missing: list[str] = []
    if not state.chapter_blueprint:
        missing.append("章节蓝图")
    if not state.pacing_plan:  # None 或空字典都算缺失
        missing.append("节奏计划")
    if not state.foreshadow_plan:  # None 或空字典都算缺失
        missing.append("伏笔计划")
    if not state.character_constraints and not state.worldbuilding_constraints:
        missing.append("角色或世界观约束")

    if missing:
        reason = f"蓝图不完整，缺少：{', '.join(missing)}"
        logger.warning("[%s] job=%s 网关拒绝：%s", node_name, state.job_id, reason)
        updates["blueprint_gate"] = GateDecision(
            passed=False, reason=reason, details={"missing_fields": missing}
        )
        raise GateRejectedError(node_name, reason)

    # B1：reader_pull 检查（W24）
    blueprint = state.chapter_blueprint
    reader_pull = blueprint.get("reader_pull", {})

    # B1.a：6个字段全部非空
    required_fields = [
        "opening_hook",
        "central_question",
        "question_resolution",
        "ending_hook",
        "hook_type",
        "expectation_curve",
    ]
    missing_reader_pull = [f for f in required_fields if f not in reader_pull or reader_pull.get(f) is None]
    if missing_reader_pull:
        reason = f"reader_pull 缺少字段：{', '.join(missing_reader_pull)}"
        logger.warning("[%s] job=%s B1.a 网关拒绝：%s", node_name, state.job_id, reason)
        updates["blueprint_gate"] = GateDecision(
            passed=False, reason=reason, details={"rule": "B1.a", "missing_reader_pull": missing_reader_pull}
        )
        raise GateRejectedError(node_name, reason)

    # B1.b：central_question 不得与上一章相同。
    central_question = str(reader_pull.get("central_question", "")).strip()
    previous_question = (state.previous_central_question or "").strip()
    if previous_question and central_question == previous_question:
        reason = "central_question 与上一章相同，读者驱动力缺少变化"
        logger.warning("[%s] job=%s B1.b 网关拒绝：%s", node_name, state.job_id, reason)
        updates["blueprint_gate"] = GateDecision(
            passed=False,
            reason=reason,
            details={
                "rule": "B1.b",
                "central_question": central_question,
                "previous_central_question": previous_question,
            },
        )
        raise GateRejectedError(node_name, reason)

    # B1.c：question_resolution=resolved 但 ending_hook 为空
    if reader_pull.get("question_resolution") == "resolved" and not reader_pull.get("ending_hook"):
        reason = "question_resolution=resolved 时 ending_hook 不能为空"
        logger.warning("[%s] job=%s B1.c 网关拒绝：%s", node_name, state.job_id, reason)
        updates["blueprint_gate"] = GateDecision(
            passed=False, reason=reason, details={"rule": "B1.c"}
        )
        raise GateRejectedError(node_name, reason)

    # B1.d：opening_hook 空泛（含套话）
    empty_phrases = ["引人入胜", "吸引读者", "精彩开篇", "令人期待"]
    opening_hook = reader_pull.get("opening_hook", "")
    if any(phrase in opening_hook for phrase in empty_phrases):
        reason = f"opening_hook 空泛，含套话：{opening_hook[:50]}"
        logger.warning("[%s] job=%s B1.d 网关拒绝：%s", node_name, state.job_id, reason)
        updates["blueprint_gate"] = GateDecision(
            passed=False, reason=reason, details={"rule": "B1.d", "opening_hook": opening_hook}
        )
        raise GateRejectedError(node_name, reason)

    # B1.e：按 CraftReference 的显式阈值检查 hook_type 连续重复。
    hook_type = str(reader_pull.get("hook_type", "")).strip()
    recent_hooks = [str(item).strip() for item in state.recent_hook_types if str(item).strip()]
    hook_threshold = state.max_same_hook_type_streak
    if len(recent_hooks) >= hook_threshold - 1 and all(
        item == hook_type for item in recent_hooks[: hook_threshold - 1]
    ):
        streak_label = "三章" if hook_threshold == 3 else f"{hook_threshold}章"
        reason = f"hook_type 已连续{streak_label}相同，需更换章末钩子类型"
        logger.warning("[%s] job=%s B1.e 网关拒绝：%s", node_name, state.job_id, reason)
        updates["blueprint_gate"] = GateDecision(
            passed=False,
            reason=reason,
            details={
                "rule": "B1.e",
                "hook_type": hook_type,
                "recent_hook_types": recent_hooks[: hook_threshold - 1],
                "max_same_hook_type_streak": hook_threshold,
                "threshold_source": state.hook_threshold_source,
                "threshold_reason": state.hook_threshold_reason,
            },
        )
        raise GateRejectedError(node_name, reason)

    # B5：hook_assessment 检查（W24）
    pacing_plan = state.pacing_plan or {}
    # PacingPlan 允许未提供钩子评估；结构化序列化会显式保留 null。
    hook_assessment = pacing_plan.get("hook_assessment") or {}

    # B5.a：Schema 的 strength=weak 触发否决
    if hook_assessment.get("strength") == "weak":
        reason = f"钩子强度不足（weak）：{hook_assessment.get('reason', '未说明')}"
        logger.warning("[%s] job=%s B5.a 网关拒绝：%s", node_name, state.job_id, reason)
        updates["blueprint_gate"] = GateDecision(
            passed=False, reason=reason, details={"rule": "B5.a", "hook_assessment": hook_assessment}
        )
        raise GateRejectedError(node_name, reason)

    # B5.b：节奏 Agent 自报的 same_type_streak **只记录，不否决**。
    #
    # 它曾经一票否决：真实模型长跑第 3 章被「钩子类型连续 3 章重复」拒掉整章。可节奏
    # Agent 看不到前几章用了什么钩子，那个数只能是猜的——一个没有依据的模型自评不该
    # 拦下整章，重新生成它照样看不到、照样可能再猜一次。「连续 N 章同类」这条规则
    # 现在由上面的 B1.e 按确定性历史执行（`services.hook_history` 从已提交章节的
    # 检查点读出，此前那个字段从没被赋值，B1.e 实际上从未生效）。
    same_type_streak = int(hook_assessment.get("same_type_streak", 0) or 0)
    if same_type_streak >= state.max_same_hook_type_streak:
        logger.info(
            "[%s] job=%s B5.b 节奏 Agent 自报钩子连续 %d 章（阈值 %d），未采信；"
            "按已提交章节的实际历史 %s 由 B1.e 判定",
            node_name, state.job_id, same_type_streak,
            state.max_same_hook_type_streak, state.recent_hook_types,
        )

    logger.info("[%s] job=%s 蓝图完整性通过（含 B1/B5 检查）", node_name, state.job_id)
    updates["blueprint_gate"] = GateDecision(passed=True)
    updates["completed_nodes"] = _mark_done(state, node_name)
    return updates


# ============================================================================
# 节点 10：review_editorial（三视角并行审校）
# ============================================================================


def word_count_findings(state: ChapterWorkflowState) -> list[dict[str, Any]]:
    """字数超出容差时产出的确定性 Finding（规格 29.3）。

    规格要求「超出容差产生 minor Finding，严重超短判 blocker」，此前只有章节
    详情接口会算这份对照，审校循环里一条都没有。后果是真实模型写出目标
    六成篇幅时，修订者收到的全是文笔意见，没人告诉它「短了」，两轮修订后
    正文仍短（真实实测第 6 轮：目标 3000 字，交出 1683 字）。

    判定复用 `build_word_count_report`，与详情接口同一口径：两边各算一套，
    迟早会出现「审校说够了、详情页说太短」。

    `source_agent` 挂在 `pacing_controller` 名下是被外键逼的：findings 表
    要求它指向 agents 表里的一行，而字数按规格 7.5 不做成 Agent。篇幅是
    节奏控制的职责范围，描述里写明是代码统计，不冒充模型判断。
    """
    params = intent_params(state)
    target = params.get("chapter_target_words")
    tolerance = params.get("chapter_word_tolerance")
    if not state.prose_draft or not target or tolerance is None:
        # 未设目标字数时写手按场景量自定篇幅（见 prose_writer 的篇幅渲染），
        # 此时没有可对照的数字，不编一个出来判它。
        return []

    from services.project_service import build_word_count_report, count_chinese_words

    report = build_word_count_report(
        word_count=count_chinese_words(state.prose_draft),
        target_words=int(target),
        tolerance=float(tolerance),
    )
    if report.verdict == "ok":
        return []
    if report.verdict == "too_long":
        suggestion = "压缩重复的描写与对白，保留推进情节的部分。"
    else:
        suggestion = (
            "按章节蓝图把每个场景写完整：补足场景之间的过渡、人物的动作与反应，"
            "不要靠堆砌形容词或重复已有内容凑字数。"
        )
    return [{
        "source_agent": "pacing_controller",
        "category": "pacing",
        "severity": "blocker" if report.verdict == "severely_short" else "minor",
        "finding_kind": "defect",
        "span_start": None,
        "span_end": None,
        "description": f"篇幅不符（代码统计）：{report.message}",
        "evidence": None,
        "suggestion": suggestion,
        "auto_fixable": False,
        "revision_round": state.revision_round,
    }]


#: 正文里的章节编号。只认「章」：「第三回」「第二节」在叙事里常指「第三次」「第二截」，
#: 「第六夜」是故事内时间，都不是元信息。
_META_CHAPTER_REFERENCE = re.compile(
    r"第\s*[0-9０-９一二三四五六七八九十百千两]+\s*章|[上下前本]一?章(?:末|尾|开头)?"
)


def meta_reference_findings(state: ChapterWorkflowState) -> list[dict[str, Any]]:
    """正文写出「第8章末」「上一章」这类章节元信息时产出的确定性 Finding。

    真实模型长跑第 9 章正文两次写出「比第8章末又前了半寸」。来源不是写手自己：
    规划 Crew 的关键节拍原文就是这么写的，写手照抄了；提示词禁止也没拦住，三个
    审校与修订者都没把它当问题（修订后的稿子里还在）。人物不知道自己活在第几章，
    这种字一出现就出戏，而它又是能精确查出来的——按规格 7.5 用代码查，不靠模型。

    定为 blocker 是为了保证修订轮一定处理它：major 不足以触发修订，整章通过网关
    时它就原样留在稿子里。findings 的 blocker 只影响修订路由，不拦提交（提交闸门
    拦的是事实冲突），修不掉时人审照样看得到这条。
    """
    if not state.prose_draft:
        return []
    matches = list(_META_CHAPTER_REFERENCE.finditer(state.prose_draft))
    if not matches:
        return []
    first = matches[0]
    quoted = "、".join(dict.fromkeys(f"「{m.group(0)}」" for m in matches))
    context = state.prose_draft[max(first.start() - 15, 0):first.end() + 15]
    return [{
        # 与字数 Finding 同一个理由：findings 外键要求指向 agents 表，这条挂在
        # 编辑视角名下，描述里写明是代码统计，不冒充模型判断。
        "source_agent": "reviewer_editor",
        "category": "style",
        "severity": "blocker",
        "finding_kind": "defect",
        "span_start": first.start(),
        "span_end": first.end(),
        "description": f"正文出现章节编号等元信息（代码统计，共 {len(matches)} 处）：{quoted}。",
        "evidence": context,
        "suggestion": "改成故事内的说法，例如「昨夜」「上回靠岸时」「那一桨之后」；人物不知道自己在第几章。",
        "auto_fixable": True,
        "revision_round": state.revision_round,
    }]


def make_review_editorial(
    reviewer_reader: ReviewerPort,
    reviewer_professional: ReviewerPort | None,
    reviewer_editor: ReviewerPort | None,
    cancellation: CancellationRegistry,
):
    """构造 review_editorial 节点，注入三个审校视角依赖。"""

    def review_editorial(state: ChapterWorkflowState) -> dict[str, Any]:
        """三视角并行审校（规格 8.1 第 10 步、增补文档 4.1）。

        调用 reviewer_reader、reviewer_professional、reviewer_editor 三个 Agent，
        并行产出各自的 Findings。三路结果由 LangGraph reducer 累加合并。
        """
        node_name = "review_editorial"
        if already_done(state, node_name):
            return {}
        cancellation.check(state.job_id)
        logger.info(
            "[%s] job=%s 三视角并行审校",
            node_name,
            state.job_id,
        )

        if not state.prose_draft:
            logger.warning("[%s] job=%s prose_draft 为空，跳过审校", node_name, state.job_id)
            return {
                "current_node": node_name,
                "completed_nodes": _mark_done(state, node_name),
            }

        context = {
            "project_id": state.project_id,
            "context_packet_id": state.context_packet_id,
            "prose_draft": state.prose_draft,
            "chapter_blueprint": state.chapter_blueprint,
        }

        if reviewer_professional is None or reviewer_editor is None:
            findings = reviewer_reader.review(
                context=context, job_id=state.job_id, node_name=node_name
            )
            return {
                "current_node": node_name,
                "findings": findings + word_count_findings(state) + meta_reference_findings(state),
                "reviewed_sources": list(getattr(reviewer_reader, "reviewed_agent_ids", ("reviewer_reader",))),
                "completed_nodes": _mark_done(state, node_name),
            }

        # 兼容旧的三端口 fake；生产 composition root 传入同一个 Editorial Crew
        # adapter，并以单次收敛输出避免重复 Findings。
        reader_findings = reviewer_reader.review(
            context=context, job_id=state.job_id, node_name=f"{node_name}.reader"
        )
        logger.info(
            "[%s] job=%s reviewer_reader 产出 %d 条 Findings",
            node_name,
            state.job_id,
            len(reader_findings),
        )

        professional_findings = reviewer_professional.review(
            context=context, job_id=state.job_id, node_name=f"{node_name}.professional"
        )
        logger.info(
            "[%s] job=%s reviewer_professional 产出 %d 条 Findings",
            node_name,
            state.job_id,
            len(professional_findings),
        )

        editor_findings = reviewer_editor.review(
            context=context, job_id=state.job_id, node_name=f"{node_name}.editor"
        )
        logger.info(
            "[%s] job=%s reviewer_editor 产出 %d 条 Findings",
            node_name,
            state.job_id,
            len(editor_findings),
        )

        # 三路 Findings 通过 reducer 累加合并
        return {
            "current_node": node_name,
            "findings": (
                reader_findings + professional_findings + editor_findings
                + word_count_findings(state) + meta_reference_findings(state)
            ),
            "reviewed_sources": ["reviewer_reader", "reviewer_professional", "reviewer_editor"],
            "completed_nodes": _mark_done(state, node_name),
        }

    return review_editorial


# ============================================================================
# 节点 11：check_continuity（连续性校验）
# ============================================================================


def make_check_continuity(
    continuity_checker: CheckerPort,
    cancellation: CancellationRegistry,
    fact_validation: FactValidationPort | None = None,
):
    """构造 check_continuity 节点，注入连续性校验依赖。"""

    def check_continuity(state: ChapterWorkflowState) -> dict[str, Any]:
        """连续性校验（规格第 14 章、8.1 第 11 步）。

        检查正文与已确认设定、前文事实的一致性。
        """
        node_name = "check_continuity"
        if already_done(state, node_name):
            return {}
        cancellation.check(state.job_id)
        logger.info("[%s] job=%s 连续性校验", node_name, state.job_id)

        if not state.prose_draft:
            logger.warning("[%s] job=%s prose_draft 为空，跳过检测", node_name, state.job_id)
            return {
                "current_node": node_name,
                "completed_nodes": _mark_done(state, node_name),
            }

        context = {
            "project_id": state.project_id,
            "context_packet_id": state.context_packet_id,
            "prose_draft": state.prose_draft,
            "chapter_blueprint": state.chapter_blueprint,
        }

        structured = None
        if isinstance(continuity_checker, StructuredCheckerPort):
            structured = continuity_checker.check_structured(
                context=context, job_id=state.job_id, node_name=node_name
            )
            findings = structured.get("findings", [])
        else:
            findings = continuity_checker.check(
                context=context, job_id=state.job_id, node_name=node_name
            )
        fact_events: list[dict[str, Any]] = []
        fact_findings: list[dict[str, Any]] = []
        event_skips: list[dict[str, Any]] = []
        if structured and fact_validation is not None and not state.selection_operation:
            from schemas.facts import TruthEvent
            chapter_number = int((state.chapter_blueprint or {}).get("chapter_number", 1))
            events = _usable_truth_events(
                structured.get("truth_events", []),
                chapter_id=state.chapter_id or "",
                prose=state.prose_draft,
                job_id=state.job_id,
                skips=event_skips,
            )
            fact_events, fact_findings = fact_validation.persist_and_check(
                project_id=state.project_id, chapter_id=state.chapter_id or "",
                chapter_number=chapter_number, prose_draft=state.prose_draft, events=events,
                foreshadow_plan=state.foreshadow_plan,
            )
            findings = findings + fact_findings
        from workflows.craft_reference_checks import check_foreshadow_span, check_pacing_payoff
        findings.extend(check_pacing_payoff(
            prose=state.prose_draft,
            interval_words=state.payoff_interval_words,
            source=state.payoff_threshold_source,
            reason=state.payoff_threshold_reason,
        ))
        findings.extend(check_foreshadow_span(
            foreshadow_plan=state.foreshadow_plan,
            typical_span=state.foreshadow_typical_span,
            source=state.foreshadow_threshold_source,
            reason=state.foreshadow_threshold_reason,
        ))
        logger.info(
            "[%s] job=%s 产出 %d 条 Findings",
            node_name,
            state.job_id,
            len(findings),
        )

        return {
            "current_node": node_name,
            "findings": findings,
            "truth_events": fact_events,
            "fact_conflicts": fact_validation.get_last_conflicts() if fact_validation is not None else [],
            "fact_validation_skips": event_skips + (fact_validation.get_last_skips() if fact_validation is not None else []),
            "reviewed_sources": ["continuity_checker"],
            "completed_nodes": _mark_done(state, node_name),
        }

    return check_continuity


# ============================================================================
# 节点 12：check_redline（红线检测）
# ============================================================================


def make_check_redline(
    redline_checker: CheckerPort,
    cancellation: CancellationRegistry,
):
    """构造 check_redline 节点，注入红线检测依赖。"""

    def check_redline(state: ChapterWorkflowState) -> dict[str, Any]:
        """红线检测（规格 8.1 第 12 步）。

        检查正文是否违反用户设定的不可逾越红线。
        """
        node_name = "check_redline"
        if already_done(state, node_name):
            return {}
        cancellation.check(state.job_id)
        logger.info("[%s] job=%s 红线检测", node_name, state.job_id)

        if not state.prose_draft:
            logger.warning("[%s] job=%s prose_draft 为空，跳过检测", node_name, state.job_id)
            return {
                "current_node": node_name,
                "completed_nodes": _mark_done(state, node_name),
            }

        context = {
            "project_id": state.project_id,
            "context_packet_id": state.context_packet_id,
            "prose_draft": state.prose_draft,
            "chapter_blueprint": state.chapter_blueprint,
        }

        findings = redline_checker.check(
            context=context, job_id=state.job_id, node_name=node_name
        )
        logger.info(
            "[%s] job=%s 产出 %d 条 Findings",
            node_name,
            state.job_id,
            len(findings),
        )

        return {
            "current_node": node_name,
            "findings": findings,
            "reviewed_sources": ["redline_checker"],
            "completed_nodes": _mark_done(state, node_name),
        }

    return check_redline


# ============================================================================
# 节点 9：write_prose（正文写作）
# ============================================================================


def make_write_prose(
    prose_writer_port,  # ProseWriterPort
    cancellation: CancellationRegistry,
    usage_reader=None,
):
    """构造 write_prose 节点，注入正文写手依赖。"""

    def write_prose(state: ChapterWorkflowState) -> dict[str, Any]:
        """正文写作（规格 8.1 第 9 步）。

        根据蓝图、节奏、伏笔、约束生成章节正文初稿。
        """
        node_name = "write_prose"
        if already_done(state, node_name):
            return {}
        cancellation.check(state.job_id)
        logger.info("[%s] job=%s 生成正文初稿", node_name, state.job_id)

        # 检查前置条件
        if not state.chapter_blueprint:
            logger.warning("[%s] job=%s 蓝图为空，无法生成正文", node_name, state.job_id)
            return {
                "current_node": node_name,
                "completed_nodes": _mark_done(state, node_name),
            }

        context = {
            "project_id": state.project_id,
            "context_packet_id": state.context_packet_id,
            "chapter_blueprint": state.chapter_blueprint,
            "pacing_plan": state.pacing_plan or {},
            "foreshadow_plan": state.foreshadow_plan or {},
            "character_constraints": state.character_constraints or [],
            "worldbuilding_constraints": state.worldbuilding_constraints or [],
            # 目标字数必须告诉写手：章节详情接口会按它判「严重超短 = 写手
            # 没写完」（规格 29.3），而写手此前根本收不到这个数。
            # 节点不查库，所以由服务层算进 payload（见
            # `chapter_operations_service._generation_constraints`）。
            "chapter_target_words": intent_params(state).get("chapter_target_words"),
            "chapter_word_tolerance": intent_params(state).get("chapter_word_tolerance"),
            # 题材、视角、场景数、章末钩子（规格 29.2），渲染成中文要求。
            "creative_requirements": render_creative_requirements(intent_params(state)),
            # 文笔控制的两个输入（由入口查库后放进 state，节点不查库）。
            # 缺了它们，写手只剩结构约束，产出会是「结构合规但读不下去」——
            # 而那种稿子缺陷类审校查不出问题，只能靠 flat 维度拦。
            "style_profile": state.style_profile,
            "craft_reference": state.craft_reference,
            "author_preferences": state.author_preferences,
            "recurring_phrases": list(state.recurring_phrases),
        }

        # 复用蓝图时不会再经过规划节点；本次生成要求也必须直接交给写手。
        instruction = intent_params(state).get("instruction")
        if isinstance(instruction, str) and instruction.strip():
            context["creative_requirements"] += "\n\n作者本次生成要求：\n" + instruction.strip()

        written = prose_writer_port.write(
            context=context, job_id=state.job_id, node_name=node_name
        )
        drafts = written if isinstance(written, list) else [written]
        requested_count = int(intent_params(state).get("candidate_count", 1) or 1)
        requested_count = min(max(requested_count, 1), 5)
        # 生产写手一次返回一稿；不能仅切片一个元素却声称已按候选数量生成。
        while len(drafts) < requested_count:
            cancellation.check(state.job_id)
            budget = intent_params(state).get("chapter_token_budget")
            if budget is not None and usage_reader is not None:
                usage = usage_reader(state.job_id)
                if usage["tokens_in"] + usage["tokens_out"] >= int(budget):
                    # 保留已经付出调用成本的候选，下一节点会明确报告预算耗尽。
                    break
            extra = prose_writer_port.write(context=context, job_id=state.job_id, node_name=node_name)
            extra_drafts = extra if isinstance(extra, list) else [extra]
            if not extra_drafts:
                raise ValueError("正文写手未返回剩余候选，请重试正文生成。")
            drafts.extend(extra_drafts)
        drafts = drafts[:requested_count]
        if not drafts or any(not isinstance(item, str) or not item.strip() for item in drafts):
            raise ValueError("正文写手未返回有效草稿候选，无法进入审校流程。")

        candidates = [
            {
                "candidate_id": hashlib.sha256(
                    f"{state.job_id}:{state.revision_round}:{index}:{draft}".encode("utf-8")
                ).hexdigest()[:24],
                "ordinal": index + 1,
                "source_node": node_name,
                "content": draft,
                "content_hash": hashlib.sha256(draft.encode("utf-8")).hexdigest(),
                "revision_round": state.revision_round,
                "status": "available",
            }
            for index, draft in enumerate(drafts)
        ]
        selected_index = 0
        prose_draft = candidates[selected_index]["content"]
        candidates[selected_index]["status"] = "selected"
        logger.info(
            "[%s] job=%s 生成 %d 个正文候选，当前选择第 %d 个（%d 字）",
            node_name,
            state.job_id,
            len(candidates),
            selected_index + 1,
            len(prose_draft),
        )

        return {
            "current_node": node_name,
            "prose_draft": prose_draft,
            "draft_candidates": candidates,
            "selected_draft_index": selected_index,
            "selected_candidate_id": candidates[selected_index]["candidate_id"],
            "selected_draft_hash": candidates[selected_index]["content_hash"],
            "completed_nodes": _mark_done(state, node_name),
        }

    return write_prose


# ============================================================================
# 节点 12后：detect_ai_style（AI 味检测）
# ============================================================================


def make_detect_ai_style(
    ai_style_detector_port,  # AiStyleDetectorPort
    cancellation: CancellationRegistry,
):
    """构造 detect_ai_style 节点，注入 AI 味检测依赖。"""

    def detect_ai_style(state: ChapterWorkflowState) -> dict[str, Any]:
        """AI 味检测（增补文档 3.1/3.2，步骤 12 后）。

        规则层（硬编码词表 + 不依赖基线的统计型检查）+ 统计层（StyleProfile
        偏离）。两层的结果都转成 Finding。模型层不实现（硬约束 16）。
        """
        node_name = "detect_ai_style"
        if already_done(state, node_name):
            return {}
        cancellation.check(state.job_id)
        logger.info("[%s] job=%s AI 味检测", node_name, state.job_id)

        if not state.prose_draft:
            logger.warning("[%s] job=%s prose_draft 为空，跳过检测", node_name, state.job_id)
            return {
                "current_node": node_name,
                "completed_nodes": _mark_done(state, node_name),
            }

        detect_kwargs = {
            "prose_draft": state.prose_draft,
            "job_id": state.job_id,
            "node_name": node_name,
        }
        if state.style_profile is not None:
            detect_kwargs["style_profile"] = state.style_profile
        report = ai_style_detector_port.detect(**detect_kwargs)

        # 将 AiStyleReport 转换为 Findings
        findings = []
        for hit in report.get("rule_hits", []):
            findings.append({
                "source_agent": "ai_style_detector",
                "category": "ai_style",
                "severity": hit["severity"],
                "finding_kind": "flat",  # AI 味属于平庸类，不是缺陷类
                "span_start": hit.get("offset"),
                "span_end": hit.get("offset") + len(hit["pattern"]) if hit.get("offset") is not None else None,
                "description": f"检测到 AI 味词汇：{hit['pattern']}",
                "evidence": hit.get("matched_text", ""),
                "suggestion": hit["suggestion"],
                "auto_fixable": False,
                "revision_round": state.revision_round,
            })
        # 统计型信号（规则层的分布检查 + 统计层的基线偏离）。此前统计层只进
        # 报告、不进 Findings，于是既不参与修订循环也不影响达标判定——作者看得到
        # 「句长方差偏离基线」，修订 Agent 却从来没收到过这条意见。
        # 严重度由检测器决定且刻意克制（几乎全是 minor），理由见
        # `agents/ai_style_rules.py` 文件头：这里的 major 会被 `ai_style_blockers`
        # 数进去并阻止达标。
        for signal in report.get("signals", []):
            findings.append({
                "source_agent": "ai_style_detector",
                "category": "ai_style",
                "severity": signal["severity"],
                # 写得平，不是写错了（增补文档 4.3）。
                "finding_kind": "flat",
                "span_start": signal.get("span_start"),
                "span_end": signal.get("span_end"),
                "description": f"{signal['issue_type']}：{signal['description']}",
                "evidence": signal.get("evidence", ""),
                "suggestion": signal["suggestion"],
                "auto_fixable": False,
                "revision_round": state.revision_round,
            })

        logger.info(
            "[%s] job=%s 检测到 %d 处 AI 味",
            node_name,
            state.job_id,
            len(findings),
        )

        return {
            "current_node": node_name,
            "findings": findings,  # 通过 reducer 累加
            # 此节点只做规则与统计检查，矩阵必须说明其范围不含模型层。
            "reviewed_sources": ["ai_style_detector"],
            "completed_nodes": _mark_done(state, node_name),
        }

    return detect_ai_style


# ============================================================================
# 节点 13：aggregate_findings（汇总 Findings）
# ============================================================================


def aggregate_findings(state: ChapterWorkflowState) -> dict[str, Any]:
    """汇总 Findings（规格 8.1 第 13 步）。

    纯逻辑节点，无 Agent。汇总 4 路 Findings：
    - review_editorial（三视角审校）
    - check_continuity（连续性校验）
    - check_redline（红线检测）
    - detect_ai_style（AI 味检测）

    去重逻辑：按 (source_agent, description, span_start, span_end) 组合去重。
    保留：source_agent、severity、finding_kind。
    """
    node_name = "aggregate_findings"
    if already_done(state, node_name):
        return {}

    logger.info("[%s] job=%s 汇总 Findings", node_name, state.job_id)

    # state.findings 已经通过 reducer 累加了所有路的 Findings
    all_findings = state.findings or []
    logger.info(
        "[%s] job=%s 收到 %d 条 Findings（来自 4 路审校）",
        node_name,
        state.job_id,
        len(all_findings),
    )

    # 去重：按 (source_agent, description, span_start, span_end) 组合
    seen = set()
    deduplicated = []
    for finding in all_findings:
        # 构造唯一键
        key = (
            finding.get("source_agent", ""),
            finding.get("description", ""),
            finding.get("span_start"),
            finding.get("span_end"),
        )
        if key not in seen:
            seen.add(key)
            deduplicated.append(finding)

    logger.info(
        "[%s] job=%s 去重后剩余 %d 条 Findings",
        node_name,
        state.job_id,
        len(deduplicated),
    )

    # 按严重度排序：blocker > major > minor
    severity_order = {"blocker": 0, "major": 1, "minor": 2}
    deduplicated.sort(
        key=lambda f: (
            severity_order.get(f.get("severity", "minor"), 3),
            f.get("span_start") or 0,
        )
    )

    defect_blockers = sum(
        1
        for finding in deduplicated
        if finding.get("severity") == "blocker"
        and finding.get("finding_kind", "defect") == "defect"
    )
    return {
        "current_node": node_name,
        # reducer 的替换哨兵让每个完整审校轮成为独立快照。
        "findings": [{"__replace_findings__": True}, *deduplicated],
        "findings_history": [*state.findings_history, deduplicated],
        "defect_blocker_history": [*state.defect_blocker_history, defect_blockers],
        "completed_nodes": _mark_done(state, node_name),
    }


def make_aggregate_findings(
    writer: ReviewFindingWriterPort | None,
    *,
    required_nodes: set[str] | None = None,
):
    """完整汇总后才落库；失败时不提交该轮完成标记，也不覆盖上一轮意见。"""
    review_nodes = required_nodes if required_nodes is not None else {
        "review_editorial", "check_continuity", "check_redline", "detect_ai_style",
    }

    def aggregate_and_record(state: ChapterWorkflowState) -> dict[str, Any]:
        updates = aggregate_findings(state)
        if not updates or writer is None:
            return updates
        missing = review_nodes.difference(state.completed_nodes)
        if missing:
            raise WorkflowDomainError("审校尚未完整结束，暂不能更新章节意见。")
        if not state.prose_draft or not state.prose_draft.strip():
            raise WorkflowDomainError("缺少待审校正文，不能将空结果记为审校完成。")

        findings = writer.record_review(
            project_id=state.project_id,
            chapter_id=state.chapter_id,
            job_id=state.job_id,
            review_batch_id=state.review_batch_id,
            selected_candidate_id=state.selected_candidate_id,
            prose_draft=state.prose_draft,
            revision_round=state.revision_round,
            review_round=len(state.findings_history),
            findings=updates["findings_history"][-1],
            checked_sources=state.reviewed_sources,
        )
        return {
            **updates,
            "findings": [{"__replace_findings__": True}, *findings],
            "findings_history": [*state.findings_history, findings],
        }

    return aggregate_and_record


def reset_review_cycle(state: ChapterWorkflowState) -> dict[str, Any]:
    """为修订后的新正文重置审校节点完成标记。

    规划节点保持完成，只有依赖正文的审校/汇总/修订节点允许在下一轮再次运行。
    """
    review_nodes = {
        "review_editorial", "check_continuity", "check_redline", "detect_ai_style",
        "validate_facts", "review_specialists",
        "aggregate_findings", "quality_gate_revision", "revise_draft", "apply_revision",
        "human_review_gate", "prepare_canon_proposals",
    }
    return {
        "current_node": "reset_review_cycle",
        "completed_nodes": [
            "__replace_completed__",
            *[name for name in state.completed_nodes if name not in review_nodes],
        ],
        "findings": [{"__replace_findings__": True}],
        "reviewed_sources": ["__replace_completed__"],
        "revision_patch_base_hash": None,
        "quality_assessment": None,
        "termination_reason": None,
        "human_review_decision": None,
        "review_truth_events": [],
        "truth_events": [],
        "fact_conflicts": [],
        "fact_validation_skips": [],
    }


# ============================================================================
# 节点 14：revise_draft（修订草稿）
# ============================================================================


def make_revise_draft(
    draft_revisor_port,  # DraftRevisorPort
    cancellation: CancellationRegistry,
):
    """构造 revise_draft 节点，注入修订 Agent 依赖。"""

    def revise_draft(state: ChapterWorkflowState) -> dict[str, Any]:
        """修订草稿（规格 8.1 第 14 步、增补文档 4.3）。

        根据 Findings 产出定点修订补丁（RevisionPatch），不整章重写。
        """
        node_name = "revise_draft"
        if already_done(state, node_name):
            return {}
        cancellation.check(state.job_id)
        logger.info("[%s] job=%s 生成修订补丁", node_name, state.job_id)

        if not state.prose_draft:
            logger.warning("[%s] job=%s prose_draft 为空，跳过修订", node_name, state.job_id)
            return {
                "current_node": node_name,
                "completed_nodes": _mark_done(state, node_name),
            }

        if not state.findings and state.human_review_decision != "revise":
            logger.info("[%s] job=%s 无 Findings，跳过修订", node_name, state.job_id)
            return {
                "current_node": node_name,
                "completed_nodes": _mark_done(state, node_name),
            }

        context = {
            "prose_draft": state.prose_draft,
            "findings": state.findings,
            "chapter_blueprint": state.chapter_blueprint or {},
            "user_instruction": state.human_review_feedback,
        }

        revision_patch = draft_revisor_port.revise(
            context=context, job_id=state.job_id, node_name=node_name
        )

        edits_count = len(revision_patch.get("edits", []))
        logger.info(
            "[%s] job=%s 产出 %d 处修订编辑",
            node_name,
            state.job_id,
            edits_count,
        )

        return {
            "current_node": node_name,
            "revision_patch": revision_patch,
            "revision_patch_base_hash": hashlib.sha256(
                state.prose_draft.encode("utf-8")
            ).hexdigest(),
            "completed_nodes": _mark_done(state, node_name),
        }

    return revise_draft


# ============================================================================
# 节点 15：apply_revision（应用修订）
# ============================================================================


def apply_revision(state: ChapterWorkflowState) -> dict[str, Any]:
    """应用修订（规格 8.1 第 15 步）。

    纯逻辑节点，无 Agent。将 RevisionPatch 应用到 prose_draft，
    产出新版本正文，并递增 revision_round。

    应用规则：
    1. edits 按 span_start 降序应用（从后往前），避免偏移量失效。
    2. 检查 original_text 与坐标是否合法，不匹配时拒绝应用。
    3. revision_round += 1。
    """
    node_name = "apply_revision"
    if already_done(state, node_name):
        return {}

    logger.info("[%s] job=%s 应用修订补丁", node_name, state.job_id)

    if not state.prose_draft:
        logger.warning("[%s] job=%s prose_draft 为空，无法应用修订", node_name, state.job_id)
        return {
            "current_node": node_name,
            "completed_nodes": _mark_done(state, node_name),
        }

    revision_patch = state.revision_patch
    if not revision_patch or not revision_patch.get("edits"):
        logger.info("[%s] job=%s 无修订补丁，跳过", node_name, state.job_id)
        return {
            "current_node": node_name,
            # 精简流程按已请求的修订计轮次；空补丁也已消耗一次模型调用。
            # 旧检查点沿用原计数语义，避免恢复时改变既有终止条件。
            "revision_round": state.revision_round + int(
                state.workflow_profile == "compact" and revision_patch is not None
            ),
            "completed_nodes": _mark_done(state, node_name),
        }

    current_hash = hashlib.sha256(state.prose_draft.encode("utf-8")).hexdigest()
    if state.revision_patch_base_hash and state.revision_patch_base_hash != current_hash:
        raise ValueError("修订补丁对应的草稿已变化，请重新生成补丁。")

    prose = state.prose_draft
    edits = revision_patch["edits"]

    # 按 span_start 降序排序（从后往前应用）
    edits_sorted = sorted(edits, key=lambda e: e["span_start"], reverse=True)

    applied_count = 0
    for edit in edits_sorted:
        span_start = edit["span_start"]
        span_end = edit["span_end"]
        original_text = edit["original_text"]
        revised_text = edit["revised_text"]

        if not 0 <= span_start <= span_end <= len(prose):
            raise ValueError("修订补丁的坐标超出当前草稿，拒绝应用。")

        # 检查原文是否匹配
        actual_text = prose[span_start:span_end]
        if actual_text != original_text:
            logger.warning(
                "[%s] job=%s edit=%s 原文不匹配（预期 %d 字，实际 %d 字），拒绝应用补丁",
                node_name,
                state.job_id,
                edit["edit_id"],
                len(original_text),
                len(actual_text),
            )
            raise ValueError(
                f"修订补丁 {edit['edit_id']} 的原文与当前草稿不匹配，请重新生成补丁"
            )

        # 应用修订
        prose = prose[:span_start] + revised_text + prose[span_end:]
        applied_count += 1

    logger.info(
        "[%s] job=%s 应用了 %d 处修订，正文长度 %d → %d 字",
        node_name,
        state.job_id,
        applied_count,
        len(state.prose_draft),
        len(prose),
    )

    return {
        "current_node": node_name,
        "prose_draft": prose,
        "revision_round": state.revision_round + 1,
        "completed_nodes": _mark_done(state, node_name),
    }


# ============================================================================
# 节点 16：quality_gate_revision（质量网关 + B2/B4 终止判定）
# ============================================================================

#: 达标退出允许的**缺陷类** major 上限。原有值，不改。
MAX_DEFECT_MAJOR_FOR_QUALITY_MET = 3

#: 达标退出允许的**平庸类** major 上限。
#:
#: 为什么比缺陷类严：flat/major 的语义是「明显低于本作品既有水平」
#: （增补文档 4.3 的语义表），不是「小瑕疵」。允许三条等于允许交出一章
#: 明显退步的稿子，而平庸是弃书主因（增补文档 1.3）。
#:
#: 为什么不设成 0：flat 判定来自 LLM 审校，本身有波动，卡到 0 会让修订循环
#: 每次都跑满 3 轮再以 MAX_ROUNDS 退出——那样 QUALITY_MET 就永远达不到，
#: 「达标」这个信号会失去意义。留 1 条是「允许一处有提升空间」，
#: 不是「允许整章平庸」。
#:
#: 注意 flat/blocker 不在这里：它由 `blocker_count == 0` 覆盖，
#: 语义是「该段无法完成叙事功能」，一条都不允许。
MAX_FLAT_MAJOR_FOR_QUALITY_MET = 1


def quality_gate_revision(state: ChapterWorkflowState) -> dict[str, Any]:
    """质量网关：确定性计算当前轮的自动修订路由依据。"""
    node_name = "quality_gate_revision"
    if already_done(state, node_name):
        return {}

    from schemas.writing import QualityAssessment, TerminationReason

    findings = state.findings or []
    blocker_count = sum(1 for item in findings if item.get("severity") == "blocker")
    major_count = sum(1 for item in findings if item.get("severity") == "major")
    defect_blocker_count = sum(
        1 for item in findings
        if item.get("severity") == "blocker"
        and item.get("finding_kind", "defect") == "defect"
    )
    # flat 与 defect 必须分开统计（增补文档 4.3 与 §898：每处对 Findings 的统计
    # 都要显式声明过滤哪一类）。
    #
    # 分开的实际后果：原先终止条件是 `major_count <= 3`，而 major_count 混着
    # 两类。三条 flat/major（语义是「明显低于本作品既有水平」）可以凑满配额
    # 却依然判 QUALITY_MET —— 一章「逻辑严密、无错、毫无吸引力」的稿子就这样
    # 通过了。增补文档 1.3 把平庸列为弃书主因，网关却没为它设过阈值。
    defect_major_count = sum(
        1 for item in findings
        if item.get("severity") == "major"
        and item.get("finding_kind", "defect") == "defect"
    )
    flat_blocker_count = sum(
        1 for item in findings
        if item.get("severity") == "blocker"
        and item.get("finding_kind") == "flat"
    )
    flat_major_count = sum(
        1 for item in findings
        if item.get("severity") == "major"
        and item.get("finding_kind") == "flat"
    )
    ai_style_blockers = sum(
        1 for item in findings
        if item.get("source_agent") == "ai_style_detector"
        and item.get("severity") in {"blocker", "major"}
    )
    params = intent_params(state)
    max_rounds = int(params.get("revision_max_rounds", 3) or 0)
    token_budget = params.get("chapter_token_budget")
    used_tokens = int((state.usage or {}).get("tokens_in", 0) + (state.usage or {}).get("tokens_out", 0))
    history = state.defect_blocker_history or [defect_blocker_count]

    reason: TerminationReason | None = None
    quality_met = False
    if state.human_review_decision == "abort":
        reason = TerminationReason.USER_ABORTED
    elif (
        blocker_count == 0
        # 缺陷类 major 沿用原有配额 3。
        and defect_major_count <= MAX_DEFECT_MAJOR_FOR_QUALITY_MET
        # 平庸类单独设阈值，比缺陷类严：flat/major 的语义是「明显低于本作品
        # 既有水平」，允许三条就等于允许交出一章明显退步的稿子。
        and flat_major_count <= MAX_FLAT_MAJOR_FOR_QUALITY_MET
        and ai_style_blockers == 0
    ):
        reason = TerminationReason.QUALITY_MET
        quality_met = True
    elif token_budget is not None and used_tokens >= int(token_budget):
        reason = TerminationReason.TOKEN_BUDGET_EXCEEDED
    elif max_rounds >= 0 and state.revision_round >= max_rounds:
        reason = TerminationReason.MAX_ROUNDS
    elif (
        defect_blocker_count > 0
        and len(history) >= 2
        and history[-1] >= history[-2]
    ):
        reason = TerminationReason.BLOCKER_NOT_DECREASING

    details = {
        "blocker_count": blocker_count,
        "defect_blocker_count": defect_blocker_count,
        "major_count": major_count,
        # 拆开报出来，UI 才能告诉用户「这章没过是因为平庸，不是因为出错」——
        # 两者的下一步动作完全不同：缺陷改细节，平庸要重写段落。
        "defect_major_count": defect_major_count,
        "flat_blocker_count": flat_blocker_count,
        "flat_major_count": flat_major_count,
        "minor_count": sum(1 for item in findings if item.get("severity") == "minor"),
        "ai_style_issues": ai_style_blockers,
        "defect_blocker_history": history,
        "tokens_used": used_tokens,
        "chapter_token_budget": token_budget,
    }
    if reason is None:
        # 说清是哪一类在拦，否则用户看到「仍存在可自动修订的问题」而
        # Findings 里全是 flat，会以为网关坏了。两类的下一步动作也不同：
        # 缺陷改细节，平庸要重写段落（规格 23.1：错误信息要说明「可以怎么做」）。
        if flat_blocker_count or flat_major_count > MAX_FLAT_MAJOR_FOR_QUALITY_MET:
            continue_reason = (
                f"存在平庸问题（{flat_blocker_count} 处无法完成叙事功能、"
                f"{flat_major_count} 处明显低于既有水平），继续修订。"
            )
        else:
            continue_reason = "仍存在可自动修订的问题。"
        details["continue_reason"] = continue_reason
        # 必须落日志：本分支不返回 details（未达标时不产出 QualityAssessment，
        # 否则 UI 会把「还在改」显示成「已终止」），所以 details 到此就被丢掉。
        # 不记的话这段判断等于没写——查「为什么这章跑满了三轮」时无迹可循。
        logger.info(
            "[%s] job=%s 第 %d 轮未达标：%s（blocker=%d defect_major=%d "
            "flat_blocker=%d flat_major=%d）",
            node_name,
            state.job_id,
            state.revision_round,
            continue_reason,
            blocker_count,
            defect_major_count,
            flat_blocker_count,
            flat_major_count,
        )
        return {
            "current_node": node_name,
            "termination_reason": None,
            "completed_nodes": _mark_done(state, node_name),
        }

    assessment = QualityAssessment(
        quality_met=quality_met,
        termination_reason=reason,
        details=details,
        style_profile_present=False,
        style_deviation_status="skipped",
        style_deviation_skip_reason="StyleProfile 未配置，无法计算风格偏差。",
        ai_style_includes_model_layer=False,
    )
    return {
        "current_node": node_name,
        "quality_assessment": assessment.model_dump(mode="json"),
        "termination_reason": reason.value,
        "completed_nodes": _mark_done(state, node_name),
    }


# ============================================================================
# 节点 17：human_review_gate（人审网关 + interrupt）
# ============================================================================


def human_review_gate(state: ChapterWorkflowState) -> dict[str, Any]:
    """人审网关（规格 8.1 第 17 步、9.2 中断恢复）。

    使用 LangGraph interrupt() 中断执行，等待用户审核：
    - 批准提交 → 继续到提交节点
    - 要求再改 → 返回修订循环
    - 放弃 → 终止任务

    续跑时：必须保留 prose_draft 与 findings。
    Canon 未提交（提交在后续节点）。
    """
    node_name = "human_review_gate"
    if already_done(state, node_name):
        return {}

    logger.info(
        "[%s] job=%s 人审网关，等待用户审核（prose_draft=%d字）",
        node_name,
        state.job_id,
        len(state.prose_draft or ""),
    )

    # 构造审核数据包
    review_data = {
        "prose_draft": state.prose_draft,
        "findings_count": len(state.findings or []),
        "revision_round": state.revision_round,
        "quality_assessment": state.quality_assessment,
    }

    # LangGraph interrupt：挂起执行，等待用户决策
    # 注意：interrupt() 调用后，当前节点的返回值会被保存到检查点
    # 用户通过 API 发送 "approved" / "revise" / "abort" 信号续跑
    from langgraph.types import interrupt

    user_decision = interrupt(review_data)

    # 续跑时，user_decision 包含用户的决策
    logger.info(
        "[%s] job=%s 用户决策：%s",
        node_name,
        state.job_id,
        user_decision,
    )

    decision = (
        user_decision.get("decision")
        if isinstance(user_decision, dict)
        else user_decision
    )

    if decision == "approved":
        return {
            "current_node": node_name,
            "human_review_decision": "approved",
            "completed_nodes": _mark_done(state, node_name),
        }
    if decision == "revise":
        logger.info("[%s] job=%s 用户要求再改", node_name, state.job_id)
        return {
            "current_node": node_name,
            "human_review_decision": "revise",
            "human_review_feedback": (
                str(user_decision.get("feedback") or "").strip() or None
                if isinstance(user_decision, dict) else None
            ),
            # 不标记 completed；条件边会回到 reset_review_cycle。
        }
    if decision == "abort":
        logger.warning("[%s] job=%s 用户放弃提交", node_name, state.job_id)
        from services.job_execution import JobCancellationRequested
        raise JobCancellationRequested(
            f"用户在人审网关（轮次 {state.revision_round}）放弃提交"
        )
    raise ValueError(f"未知人审决策：{decision}")


# ============================================================================
# W24 遗留调用形状的适配器
#
# 这个函数原名 `make_modify_canon` / 内层 `modify_canon`，是 W24 时期「步骤 18
# 提交到 Canon」的节点工厂。W26 把 Canon 写入从自动图里整个移除之后，它的行为
# 就只剩「生成待确认提案」——名字与行为不符，读代码的人会以为自动图里还有一条
# 写 Canon 的路径。W30 按行为重命名为 `make_prepare_canon_proposals_adapter`。
#
# 为什么可以改名：它不在任何跨阶段公开契约里。
#   - workflows/graph.py 注册的节点是 `prepare_canon_proposals`（本模块下方的
#     函数），从不引用这个工厂。
#   - test_w26_production_graph.py 断言的 `"modify_canon" not in completed_nodes`
#     是**节点名字符串**，而这个适配器返回的更新里 current_node 是
#     `prepare_canon_proposals`，与符号名无关，因此那条边界断言原样保留、
#     行为也不变。
#   - 唯一的调用方是 tests/test_w24_modify_canon.py，同步改名，三条断言一字未动。
#
# 保留这个适配器本身（而不是删掉）是因为它锁住一条边界：即使有人按旧形状调用，
# 也只能拿到提案，拿不到 Canon 写入。正式提交仍只由 Phase 9 的显式用户确认服务
# 调用 StateManager.commit_chapter()。
# ============================================================================
def make_prepare_canon_proposals_adapter(
    state_manager: Any, cancellation: CancellationRegistry
):
    """按旧调用形状返回一个只生成待确认提案的节点，绝不写 Canon。

    `state_manager` 参数刻意保留但**不使用**：旧调用方会传它进来，而这里
    一旦真的用上它就等于恢复了一条自动 Canon 写入路径。签名留着、实现不碰，
    让「传了 StateManager 也写不进 Canon」成为可测试的事实。
    """
    def prepare_canon_proposals_node(state: ChapterWorkflowState) -> dict[str, Any]:
        cancellation.check(state.job_id)
        if not state.chapter_id:
            raise ValueError("chapter_id 为空，无法准备 Canon 提案")
        if not state.prose_draft:
            raise ValueError("prose_draft 为空，无法准备 Canon 提案")
        return prepare_canon_proposals(
            state.model_copy(update={"human_review_decision": "approved"})
        )
    return prepare_canon_proposals_node


def make_prepare_canon_proposals(draft_writer: DraftWriterPort | None = None):
    """构造 prepare_canon_proposals 节点：冻结可提交草稿，并把它落到草稿列。

    ## 为什么这一步要写库

    实测一整条整章生成链跑到 completed 之后，章节仍然是「planned，草稿 0 字」：
    那份正文全程只待在 LangGraph 检查点的 `prose_draft` 里，没有任何节点把它
    写到 `chapters.draft_content`。后果是三重的——手稿区读 `draft_content ??
    content` 所以纸面全白；`CommitService` 读 `draft_content or content` 所以
    提交被「本章还没有草稿正文」挡住；而检查点里的候选只在任务未完成时可达
    （`list_unfinished` 只列 running/paused/awaiting_user），任务一旦 completed，
    那份稿子在 UI 上再也找不回来。

    也就是说生成越顺利，结果越不可达：失败还能重试，成功则是一条死路。
    这类缺陷不会报错，所以既有测试全绿——它们断言的是节点返回的 state 更新，
    而 state 更新一直是对的。详见 `DraftWriterPort` 文档。

    ## 为什么写在这个节点而不是别处

    这里是「人审已批准」唯一成立的位置：往前一步（human_review_gate）用户还没
    表态，往后一步就是 END。写在这里的另一个好处是幂等——`already_done` 已经
    挡住重复执行，续跑不会重复写。

    ## 为什么保留不落库的那条形状

    `draft_writer` 为 None 时只跳过写库，state 更新一字不变。W24 时期的调用形状
    与既有测试直接调下面的 `prepare_canon_proposals`，它们断言的是 state 更新，
    与落库无关；把落库做成必需依赖会让那批断言全都要改成带替身，而它们钉住的
    边界（「传了 StateManager 也写不进 Canon」）本身仍然有效。
    """

    def prepare_canon_proposals_node(state: ChapterWorkflowState) -> dict[str, Any]:
        if already_done(state, "prepare_canon_proposals"):
            return {}
        # 先跑门禁再写库：未获批准或稿子为空时不能留下任何痕迹。
        result = prepare_canon_proposals(state)

        if draft_writer is not None and state.chapter_id:
            # 写库失败必须让节点失败：静默跳过等于回到「生成完成但正文不见了」，
            # 而那正是这个端口存在的理由。用户看到红色失败还能重跑，看到绿色
            # 完成却空白只会以为整个功能坏了。
            draft_writer.save_approved_draft(
                chapter_id=state.chapter_id,
                draft_content=state.prose_draft,
            )
            logger.info(
                "[prepare_canon_proposals] job=%s 草稿已落库 chapter=%s（%d 字），"
                "等待用户显式提交",
                state.job_id, state.chapter_id, len(state.prose_draft),
            )

        return result

    return prepare_canon_proposals_node


def prepare_canon_proposals(state: ChapterWorkflowState) -> dict[str, Any]:
    """人审批准后的门禁与 state 更新。**不写库**，落库见上面的工厂。"""
    node_name = "prepare_canon_proposals"
    if already_done(state, node_name):
        return {}
    if state.fact_conflicts and any(item.get("severity") == "blocker" for item in state.fact_conflicts):
        raise GateRejectedError(node_name, "存在未解决的事实级 blocker，必须交给用户处理后才能准备 Canon 提案。")
    if state.human_review_decision != "approved":
        raise ValueError("未获得用户批准，不能准备 Canon 提交数据。")
    if not state.prose_draft:
        raise ValueError("prose_draft 为空，无法准备 Canon 提交数据。")
    return {
        "current_node": node_name,
        "awaiting_explicit_commit": True,
        "canon_change_proposals": list(state.canon_change_proposals),
        "completed_nodes": _mark_done(state, node_name),
    }


# ============================================================================
# 选区 / 光标分支（规格 6：选区扩写、润色、重写是创作模式的入口之一）
#
# ## 为什么这条分支存在
#
# 改版前 `/api/selection/{polish,rewrite,expand}` 三个端点会创建正确类型的
# 任务，把 `selected_text` 切好放进 payload，然后启动**整章生成工作流**——
# 图里没有任何节点读那个 payload，也没有按 operation 分支。于是「润色这一段」
# 实际跑的是「重写整章」。
#
# ## 为什么只跑红线与连续性，不跑三视角审校
#
# 规格 8.1 第 10–14 步那套审校级联是为整章设计的：三视角审校判断的是「这一章
# 好不好看、结构与商业性如何」，AI 味检测算的是全章统计量。对二十个字的润色跑
# 它们既慢又给不出有用结论。
#
# 但红线不能跳。规格 7.3 把红线检测的输出定为 blocker Findings——一段 AI 改写
# 同样可能撞上用户设定的禁止项，而这条判据与文本长度无关。连续性同理：改写一句
# 对话就足以和 Canon 里的事实冲突。
#
# 检查跑在**改写之后**，查的是新文而不是原文：要拦的是 AI 写出来的东西。
#
# ## blocker 不阻止补丁落库
#
# 撞了红线也照样生成补丁，把 Findings 一起给用户看。理由：补丁本来就要用户
# 逐条确认（规格 25.1 不放宽项），让他看见「这次改写撞了红线 X」再自己决定
# 拒掉，比系统悄悄丢掉他等了二十秒的结果要好。选区分支没有自动修订循环，
# 系统丢掉之后用户唯一能做的是再点一次，而结果大概率一样。
# ============================================================================


def confirm_selection_intent(state: ChapterWorkflowState) -> dict[str, Any]:
    """选区分支的入口网关：把请求里的选区参数收进 state。

    与整章那条链的 `confirm_intent` 分开的理由是判据来源：这里要把
    `intent_request` 里的 operation 与选区坐标抄成 state 自己的字段，
    之后的条件边只读 state。让条件边直接读 `intent_request` 的话，
    改一次请求体字段名就会静默改变路由。
    """
    node_name = "confirm_selection_intent"
    if already_done(state, node_name):
        return {}

    payload = dict(state.intent_request.get("payload") or {})
    operation = str(state.intent_request.get("operation") or "")
    if not operation:
        raise GateRejectedError(node_name, "请求里没有 operation，无法确定要做哪种操作。")

    start = payload.get("selection_start")
    end = payload.get("selection_end")
    if start is None or end is None:
        raise GateRejectedError(
            node_name, "请求里缺少选区位置（selection_start / selection_end）。"
        )
    if int(end) < int(start):
        raise GateRejectedError(node_name, "选区结束位置不能小于起始位置。")

    logger.info(
        "[%s] job=%s 操作=%s 选区=[%s,%s)",
        node_name, state.job_id, operation, start, end,
    )
    return {
        "current_node": node_name,
        "selection_operation": operation,
        "selection_start": int(start),
        "selection_end": int(end),
        "selected_text": str(payload.get("selected_text") or ""),
        "selection_source_hash": payload.get("source_hash"),
        "intent_gate": GateDecision(passed=True),
        "completed_nodes": _mark_done(state, node_name),
    }


def make_rewrite_selection(
    draft_revisor: DraftRevisorPort,
    context_packet_bridge: ContextPacketBridgePort,
    cancellation: CancellationRegistry,
):
    """构造 rewrite_selection 节点（改写 / 扩写 / 润色三合一）。

    三者共用一个节点：它们的输入形状、输出形状、落地方式完全相同，差别只在
    给模型的指示。拆成三个节点会让同一段逻辑抄三遍，而三份抄写会各自漂移。
    """

    #: 三种操作各自的指示。这不是「prompt 模板」——它进的是 revise 的 context，
    #: 由 reviser 那份 prompt 消费。
    INSTRUCTIONS = {
        "polish": (
            "只改文字不改内容：措辞、节奏、重复表达。"
            "不得增删情节、不得改变人物动作或对话的含义。"
        ),
        "rewrite": (
            "按用户要求重写这一段，可以换表达方式与句式结构，"
            "但要保持它在剧情中承担的作用不变。"
        ),
        "expand": (
            "把这一段写得更详细：补充动作细节、环境或心理，"
            "不改变它原有的意思，也不推进剧情。"
        ),
    }

    def rewrite_selection(state: ChapterWorkflowState) -> dict[str, Any]:
        node_name = "rewrite_selection"
        if already_done(state, node_name):
            return {}
        cancellation.check(state.job_id)

        operation = (state.selection_operation or "").replace("selection_", "")
        instruction = INSTRUCTIONS.get(operation)
        if instruction is None:
            raise GateRejectedError(
                node_name, f"未知的选区操作「{operation}」，无法确定改写方式。"
            )
        if not state.selected_text:
            raise GateRejectedError(node_name, "选区原文为空，没有可改写的内容。")

        logger.info(
            "[%s] job=%s %s %d 字",
            node_name, state.job_id, operation, len(state.selected_text),
        )

        packet_text = ""
        if state.context_packet_id:
            try:
                packet = context_packet_bridge.get(
                    packet_id=state.context_packet_id, project_id=state.project_id
                )
                packet_text = str(packet)
            except ContextPacketUnavailableError:
                # 上下文拿不到不阻断改写：润色一句话不必依赖全量设定。
                # 但要记下来——没有设定时模型更容易写出与 Canon 冲突的内容，
                # 而那正是后面连续性检查要拦的。
                logger.warning(
                    "[%s] job=%s ContextPacket 取不到，改写将不带设定上下文",
                    node_name, state.job_id,
                )

        result = draft_revisor.revise(
            context={
                "operation": operation,
                "instruction": instruction,
                "selected_text": state.selected_text,
                "full_text": (state.intent_request.get("payload") or {}).get("full_text") or "",
                "context_packet": packet_text,
                "user_instruction": (state.intent_request.get("payload") or {}).get(
                    "instruction"
                ) or "",
            },
            job_id=state.job_id,
            node_name=node_name,
        )

        new_text = str(result.get("revised_text") or result.get("content") or "").strip()
        if not new_text:
            raise GateRejectedError(node_name, "模型没有给出改写结果。")

        return {
            "current_node": node_name,
            "selection_result_text": new_text,
            # 检查节点读 prose_draft，所以把新文放进去让它们复用同一套端口。
            # 这里放的是**改写后的那一段**，不是整章——检查的对象正是新文。
            "prose_draft": new_text,
            "completed_nodes": _mark_done(state, node_name),
        }

    return rewrite_selection


def make_continue_prose(
    prose_continuer: ProseContinuerPort,
    context_packet_bridge: ContextPacketBridgePort,
    cancellation: CancellationRegistry,
):
    """构造 continue_prose 节点（从光标处续写）。"""

    def continue_prose(state: ChapterWorkflowState) -> dict[str, Any]:
        node_name = "continue_prose"
        if already_done(state, node_name):
            return {}
        cancellation.check(state.job_id)

        payload = dict(state.intent_request.get("payload") or {})
        preceding = str(payload.get("preceding_text") or "")
        if not preceding.strip():
            raise GateRejectedError(
                node_name,
                "光标之前没有正文，续写没有可接的内容。先写下开头再用续写。",
            )

        logger.info(
            "[%s] job=%s 前文 %d 字", node_name, state.job_id, len(preceding)
        )

        packet_text = ""
        if state.context_packet_id:
            try:
                packet = context_packet_bridge.get(
                    packet_id=state.context_packet_id, project_id=state.project_id
                )
                packet_text = str(packet)
            except ContextPacketUnavailableError:
                logger.warning(
                    "[%s] job=%s ContextPacket 取不到，续写将不带设定上下文",
                    node_name, state.job_id,
                )

        result = prose_continuer.continue_prose(
            context={
                "preceding_text": preceding,
                "context_packet": packet_text,
                "chapter_goal": str(payload.get("chapter_goal") or ""),
                "instruction": str(payload.get("instruction") or ""),
            },
            job_id=state.job_id,
            node_name=node_name,
        )

        new_text = str(result.get("content") or "").strip()
        if not new_text:
            raise GateRejectedError(node_name, "模型没有给出续写内容。")

        # 两条确定性校验。规格 7.5：确定性任务必须用普通代码实现，
        # 不得做成 Agent 输出字段——所以不问模型「你接的是哪一句」，自己查。
        #
        # 1) 长度。补丁层对插入有上限（INSERTION_MAX_CHARS），超了会被拒。
        #    在这里拦住，错误就指向「模型写太长」而不是「补丁落库失败」。
        if len(new_text) > INSERTION_MAX_CHARS:
            raise GateRejectedError(
                node_name,
                f"续写给出 {len(new_text)} 字，超过一次插入的上限 "
                f"{INSERTION_MAX_CHARS} 字。这种篇幅应该走章节生成，"
                "或者在要求里写明「短一些」再试。",
            )

        # 2) 复读。模型常把前文最后一句抄一遍再往下写，那样 diff 里会出现
        #    一段莫名的重复，而用户很难看出那是复读而不是他自己写过两遍。
        tail = preceding.rstrip()[-30:]
        if tail and new_text.startswith(tail):
            new_text = new_text[len(tail):].lstrip()
            logger.warning(
                "[%s] job=%s 续写重复了前文尾部 %d 字，已剥掉",
                node_name, state.job_id, len(tail),
            )
            if not new_text:
                raise GateRejectedError(
                    node_name, "续写内容只是把前文又抄了一遍，没有新的正文。"
                )

        return {
            "current_node": node_name,
            "selection_result_text": new_text,
            "prose_draft": new_text,
            "completed_nodes": _mark_done(state, node_name),
        }

    return continue_prose


def make_summarize_selection(
    summarizer: SummarizerPort,
    cancellation: CancellationRegistry,
):
    """构造 summarize_selection 节点（整章或选区摘要）。"""

    def summarize_selection(state: ChapterWorkflowState) -> dict[str, Any]:
        node_name = "summarize_selection"
        if already_done(state, node_name):
            return {}
        cancellation.check(state.job_id)

        payload = dict(state.intent_request.get("payload") or {})
        # 有选区就总结选区，没有就总结整章。整章正文由服务层放进 payload——
        # Agent 与节点都不查库（规格 7.5、9.7）。
        source = state.selected_text or str(payload.get("full_text") or "")
        if not source.strip():
            raise GateRejectedError(node_name, "没有可总结的正文。")

        scope = (
            f"这是本章中的一段选区，位于第 {state.selection_start} 到 "
            f"{state.selection_end} 个字符之间，前后文都不在这段文字里。"
            if state.selected_text
            else "这是完整的一章正文。"
        )
        logger.info("[%s] job=%s 总结 %d 字", node_name, state.job_id, len(source))

        result = summarizer.summarize(
            context={"source_text": source, "scope_note": scope},
            job_id=state.job_id,
            node_name=node_name,
        )

        summary = dict(result or {})
        if not str(summary.get("summary") or "").strip():
            raise GateRejectedError(node_name, "模型没有给出摘要内容。")

        return {
            "current_node": node_name,
            # 只进 state 回给界面，不写 chapters.summary——那个字段是已提交正文
            # 的派生物，草稿摘要写进去会被下游当成 Canon 派生事实读
            # （最高原则 13）。
            "chapter_summary": summary,
            "completed_nodes": _mark_done(state, node_name),
        }

    return summarize_selection


def make_persist_selection_patch(
    patch_writer: SelectionPatchWriterPort,
    cancellation: CancellationRegistry,
):
    """构造 persist_selection_patch 节点：把改写结果落成待确认补丁。

    ## 为什么补丁由端口写而不是节点直接写

    节点在 `workflows/` 下，那里同样不许碰数据库（架构守卫扫的是 `agents/` 与
    `workflows/crews/`，但最高原则 11「State Manager 是唯一 Canon 写入口」与
    原则 12「Agent 只输出结构化结果、审稿意见或变更提案」的意图覆盖整条编排链）。
    补丁不是 Canon——它是**变更提案**，正文要等用户确认才改——所以它走
    `RevisionPatchService`，由执行器注入的端口调用。
    """

    def persist_selection_patch(state: ChapterWorkflowState) -> dict[str, Any]:
        node_name = "persist_selection_patch"
        if already_done(state, node_name):
            return {}
        cancellation.check(state.job_id)

        new_text = state.selection_result_text
        if not new_text:
            raise GateRejectedError(node_name, "没有改写结果可以落成补丁。")
        if state.selection_start is None or state.selection_end is None:
            raise GateRejectedError(node_name, "缺少选区坐标，无法定位补丁。")

        blockers = [
            item for item in state.findings
            if str(item.get("severity")) == "blocker"
        ]
        if blockers:
            # 不丢掉补丁，只把 blocker 数量记进理由里让用户看见。
            # 选区分支没有自动修订循环，系统丢掉之后用户唯一能做的是再点一次，
            # 而结果大概率一样。逐条确认本来就是用户的职责（规格 25.1）。
            logger.warning(
                "[%s] job=%s 改写结果带 %d 条 blocker，补丁仍落库并如实标注",
                node_name, state.job_id, len(blockers),
            )

        patch_id = patch_writer.create_selection_patch(
            chapter_id=state.chapter_id or "",
            job_id=state.job_id,
            original_text=state.selected_text or "",
            replacement_text=new_text,
            start_offset=state.selection_start,
            end_offset=state.selection_end,
            operation=state.selection_operation or "",
            base_draft_hash=state.selection_source_hash or "",
            blocker_findings=blockers,
        )
        logger.info("[%s] job=%s 补丁已落库 %s", node_name, state.job_id, patch_id)

        return {
            "current_node": node_name,
            "selection_patch_id": patch_id,
            "completed_nodes": _mark_done(state, node_name),
        }

    return persist_selection_patch
