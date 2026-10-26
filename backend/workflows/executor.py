"""章节生成工作流执行器（CancellableExecutor 实现）。

规格依据：
- 第 9.2 节：检查点与续跑——每个节点执行前后都要写 workflow_checkpoints；
  重启后必须能列出未完成任务并支持续跑；
  续跑必须从最后一个成功节点开始，不得重跑整章。
- services/job_execution.py 的 CancellableExecutor Protocol 七方法。

## 为什么图要按 job 编译

LangGraph 的 checkpointer 是 `compile()` 的参数，不是 `invoke()` 的
（`StateGraph.compile` 的第一个关键字参数）。而 `NovelOSCheckpointer`
构造时要带 `job_id`（写进 `workflow_checkpoints.job_id`，让检查点能
按任务反查）。两者相乘的结论是：每个 job 要有自己编译的图。

编译本身是纯内存操作（建节点表与边表），单章一次的开销可以忽略。
早期版本把编译好的图放在 `app.state`、把 checkpointer 传给 `invoke()`，
结果检查点一条都没写——`invoke()` 会静默忽略这个参数。

## 续跑为什么不重跑整章

精简流程用同一 `thread_id` 与 `invoke(None)` 恢复持久化的待执行节点，
不把修订循环重新送进入口。旧流程保留 `completed_nodes` 跳过已完成节点的
原有恢复方式；显式指定精简流程检查点时，图版本与执行位置都取该检查点。

## 职责边界

执行器负责：启动图、按异常类型把 job 置为正确状态、实现七方法。
执行器不负责：写检查点（LangGraph 经 checkpointer 自动完成）、
检查取消信号（节点函数调 `CancellationRegistry.check`）、
状态机合法性（`JobStore` 自己保证）。
"""

from __future__ import annotations

import logging
import hashlib
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from typing import Any, Callable
from uuid import uuid4

from langgraph.types import Command

from database.connection import Database
from database.finding_store import FindingStore
from database.job_store import JobNotFoundError, JobStore, JobTerminalError
from database.repositories import JobRepository
from database.state_manager import StateManager
from schemas.jobs import JobStatus
from schemas.workflow import ChapterWorkflowState
from services.job_event_bus import JobEventBus
from services.job_execution import (
    CancellationRegistry,
    JobCancellationRequested,
    JobPauseRequested,
)
from services.workflow_finding_writer import WorkflowFindingWriter
from workflows.checkpointer import NovelOSCheckpointer
from workflows.graph import WorkflowDependencies, build_chapter_workflow_graph
from workflows.nodes import reset_review_cycle
from workflows.ports import (
    GateRejectedError,
    WorkflowDependencyNotWiredError,
    WorkflowDomainError,
)
from workflows.progress import WorkflowProgress

logger = logging.getLogger("novel_os.workflows.executor")

#: W23 实现的节点顺序，用于「从最后一个成功节点续跑」的定位。
#: 与 graph.py 的边顺序一致；两处不一致会让续跑跳错节点，
#: 因此有测试钉住二者相同。
W23_NODE_SEQUENCE: tuple[str, ...] = (
    "confirm_intent",
    "build_context",
    "update_outline",
    "plan_chapter",
    "plan_pacing",
    "plan_foreshadow",
    "collect_constraints",
    "quality_gate_blueprint",
)


W26_NODE_SEQUENCE: tuple[str, ...] = (
    "confirm_intent", "build_context", "update_outline", "plan_chapter",
    "plan_pacing", "plan_foreshadow", "collect_constraints", "quality_gate_blueprint",
    "write_prose", "review_editorial", "check_continuity", "check_redline",
    "detect_ai_style", "aggregate_findings", "quality_gate_revision", "revise_draft",
    "apply_revision", "reset_review_cycle", "human_review_gate", "prepare_canon_proposals",
)
COMPACT_NODE_SEQUENCE: tuple[str, ...] = (
    "confirm_intent", "build_context", "plan_chapter", "quality_gate_blueprint",
    "write_prose", "review_editorial", "validate_facts", "detect_ai_style", "review_specialists",
    "aggregate_findings", "quality_gate_revision", "revise_draft", "apply_revision",
    "reset_review_cycle", "human_review_gate", "prepare_canon_proposals",
)
class WorkflowNotResumableError(WorkflowDomainError):
    """任务没有可用于续跑的检查点。"""

    def __init__(self, job_id: str) -> None:
        super().__init__(
            f"任务 {job_id} 没有可续跑的检查点。"
            "可能是任务尚未开始执行，或检查点已被清理。"
        )
        self.job_id = job_id


class ChapterWorkflowExecutor:
    """章节生成工作流执行器，实现 CancellableExecutor Protocol。"""

    def __init__(
        self,
        *,
        db: Database,
        job_store: JobStore,
        job_event_bus: JobEventBus,
        cancellation: CancellationRegistry,
        deps: WorkflowDependencies,
        job_repo: JobRepository | None = None,
    ) -> None:
        self._db = db
        self._job_store = job_store
        self._event_bus = job_event_bus
        self._cancellation = cancellation
        from database.agent_run_audit import AgentRunAuditStore
        self._deps = replace(
            deps,
            finding_writer=deps.finding_writer or WorkflowFindingWriter(StateManager(db)),
            usage_reader=deps.usage_reader or AgentRunAuditStore(db).usage_for_job,
        )
        # 读路径走 Repository，写路径走 JobStore（jobs 表的唯一写入者，
        # 架构守卫 TestJobsSoleWriter 强制这一点）。
        self._job_repo = job_repo or JobRepository(db)
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="novel-workflow")
        self._futures: dict[str, Future[None]] = {}
        self._future_lock = threading.RLock()
        self.workspace_assistant = None
        self._closing = False

    # ========================================================================
    # 内部工具
    # ========================================================================

    def _checkpointer(self, job_id: str) -> NovelOSCheckpointer:
        return NovelOSCheckpointer(self._db, job_id=job_id)

    def _compile(self, job_id: str, *, checkpoint_id: str | None = None) -> Any:
        """按 job 编译图，绑定该 job 的 checkpointer。"""
        checkpointer = self._checkpointer(job_id)
        row = self._job_store.get_required(job_id)
        configurable = {"thread_id": row["thread_id"]}
        if checkpoint_id is not None:
            configurable["checkpoint_id"] = checkpoint_id
        checkpoint = checkpointer.get_tuple({"configurable": configurable})
        # 拓扑属于任务版本；升级应用后不能把旧任务的待执行节点换成新图。
        profile = (
            checkpoint.checkpoint.get("channel_values", {}).get("workflow_profile", "legacy")
            if checkpoint else self._new_workflow_profile()
        )
        deps = self._deps
        if deps.fact_validation_factory is not None:
            deps = replace(deps, fact_validation=deps.fact_validation_factory())
        return build_chapter_workflow_graph(
            deps, checkpointer=checkpointer, workflow_profile=profile,
        )

    def _new_workflow_profile(self) -> str:
        return "compact" if self._deps.compact_planner is not None else "legacy"

    def _run_graph(
        self, job_id: str, graph: Any, value: Any, *, thread_id: str,
        checkpoint_id: str | None = None,
    ) -> dict[str, Any]:
        """三个执行入口共用真实节点观察器，检查点读写不接运行回调。"""
        progress = WorkflowProgress(self._job_store, job_id)
        try:
            self._cancellation.check(job_id)
            config = progress.config(thread_id)
            if checkpoint_id is not None:
                config["configurable"]["checkpoint_id"] = checkpoint_id
            result = graph.invoke(value, config=config)
            # 人审和确定性末尾节点也要尊重执行期间收到的暂停、取消请求。
            self._cancellation.check(job_id)
            return result
        finally:
            progress.close()

    def _pause_at_boundary(self, job_id: str) -> None:
        current = JobStatus(self._job_store.get_required(job_id)["status"])
        if current == JobStatus.RUNNING:
            self._job_store.transition(
                job_id, JobStatus.PAUSED,
                progress_note="任务已在安全边界暂停，可从检查点继续",
            )

    def _cancel_at_boundary(self, job_id: str, *, reason: str) -> None:
        current = JobStatus(self._job_store.get_required(job_id)["status"])
        if not current.terminal:
            self._job_store.cancel(job_id, reason=reason)

    def _await_review(self, job_id: str, *, note: str = "工作流等待用户审核") -> None:
        current = self._job_store.get_required(job_id)["status"]
        if current == JobStatus.RUNNING.value:
            self._job_store.transition(
                job_id, JobStatus.AWAITING_USER,
                current_node="human_review_gate", progress_note=note,
            )

    # ========================================================================
    # CancellableExecutor Protocol：七方法
    # ========================================================================

    def request_cancel(self, job_id: str, *, reason: str | None = None) -> bool:
        """请求协作式取消，返回本次是否首次置位。

        真正的中断发生在节点边界：节点入口调 `CancellationRegistry.check`，
        抛 `JobCancellationRequested`。这里只置位，不强杀线程。
        """
        first = self._cancellation.request(job_id, reason=reason)
        logger.info(
            "[executor] job=%s 取消请求已置位（首次=%s）：%s",
            job_id, first, reason or "用户取消任务",
        )
        return first

    def check_cancelled(self, job_id: str) -> None:
        """已取消时抛 JobCancellationRequested（与 Protocol 语义一致）。"""
        self._cancellation.check(job_id)

    def pause(self, job_id: str) -> bool:
        """请求在下一个安全边界暂停。"""
        return self._cancellation.request_pause(job_id)

    def resume(self, job_id: str) -> bool:
        """清除暂停标志，恢复执行。"""
        return self._cancellation.clear_pause(job_id)

    def request_rerun_node(self, job_id: str, node_name: str | None) -> None:
        """重跑指定节点（规格 9.2 的节点级重试）。

        失败节点从断点重试；已完成审校节点的显式重跑开启完整新轮，
        避免追加新意见后因汇总节点仍为已完成而跳过持久化。
        """
        if not node_name:
            raise WorkflowDomainError("重跑节点必须指定节点名。")
        if node_name not in {*W26_NODE_SEQUENCE, *COMPACT_NODE_SEQUENCE}:
            raise WorkflowDomainError(
                f"节点「{node_name}」不在本阶段已实现的节点列表内，无法重跑。"
            )

        row = self._job_store.get_required(job_id)
        if row["status"] in {JobStatus.COMPLETED.value, JobStatus.CANCELLED.value}:
            raise JobTerminalError(row["status"])
        with self._future_lock:
            existing = self._futures.get(job_id)
            if existing is not None and not existing.done():
                raise WorkflowDomainError("任务仍在执行，请等待暂停或失败后再重跑节点。")
            state = self._load_state(job_id)
            sequence = COMPACT_NODE_SEQUENCE if state.get("workflow_profile") == "compact" else W26_NODE_SEQUENCE
            if node_name not in sequence:
                raise WorkflowDomainError("该节点不属于本任务的创作流程，不能重跑。")
            if node_name in state.get("completed_nodes", []) and node_name in {
                "write_prose", "revise_draft", "apply_revision", "rewrite_selection", "continue_prose",
                "update_outline", "plan_chapter", "plan_pacing", "plan_foreshadow", "collect_constraints",
            }:
                raise WorkflowDomainError(
                    "该正文节点已经完成，不能使用失败节点重试重复生成。"
                    "请通过章节的重新生成或定向修订入口创建新稿，再审阅新结果。"
                )
            if node_name in state.get("completed_nodes", []) and node_name in {
                "review_editorial", "check_continuity", "check_redline", "detect_ai_style",
                "aggregate_findings",
                "validate_facts", "review_specialists",
            }:
                review_state = ChapterWorkflowState.model_validate({
                    key: state[key] for key in ChapterWorkflowState.model_fields if key in state
                })
                updates = reset_review_cycle(review_state)
                updates.update({
                    "revision_patch": None,
                    "human_review_feedback": None,
                    "awaiting_explicit_commit": False,
                    "canon_change_proposals": [],
                    "fact_conflicts": [],
                    "fact_validation_skips": [],
                    "truth_events": [],
                    "defect_blocker_history": [],
                })
                self.restart_review(
                    job_id, updates, reason="已请求重新审校当前草稿", supersede_previous=False,
                )
                return
        remaining = [n for n in state.get("completed_nodes", []) if n != node_name]
        state["completed_nodes"] = remaining

        logger.info("[executor] job=%s 重跑节点 %s", job_id, node_name)
        graph = self._compile(job_id)
        self._cancellation.clear_pause(job_id)
        if row["status"] in {JobStatus.FAILED.value, JobStatus.PAUSED.value, JobStatus.AWAITING_USER.value}:
            self._job_store.resume_from_checkpoint(job_id)
        try:
            result = self._run_graph(
                job_id, graph,
                Command(
                    update={"completed_nodes": ["__replace_completed__", *remaining]},
                    goto=node_name,
                ),
                thread_id=state["thread_id"],
            )
        except JobPauseRequested:
            self._pause_at_boundary(job_id)
            return
        except JobCancellationRequested:
            self._cancel_at_boundary(job_id, reason="重跑节点在安全边界停止")
            return
        except Exception as exc:
            self._fail(job_id, "node_retry_failed", f"重跑节点失败：{exc}")
            raise
        if result.get("__interrupt__"):
            self._await_review(job_id)
        else:
            self._succeed(job_id)

    def resolve_interrupt(
        self, job_id: str, decision: str, payload: dict[str, Any]
    ) -> None:
        """以 Command(resume=...) 恢复同一 thread 的人审中断。"""
        try:
            row = self._job_store.get_required(job_id)
        except JobNotFoundError as exc:
            raise WorkflowDomainError(f"任务 {job_id} 没有待处理的人审中断") from exc
        if row["status"] != JobStatus.AWAITING_USER.value:
            raise WorkflowDomainError(
                f"任务 {job_id} 当前状态「{row['status']}」没有待处理的人审中断。"
            )
        normalized = {
            "批准": "approved",
            "approved": "approved",
            "再改": "revise",
            "revise": "revise",
            "放弃": "abort",
            "abort": "abort",
            "rejected": "abort",
        }.get(decision)
        if normalized is None:
            raise WorkflowDomainError(f"不支持的人审决策：{decision}")
        state = self._load_state(job_id)
        current_hash = hashlib.sha256((state.get("prose_draft") or "").encode("utf-8")).hexdigest()
        if payload.get("draft_hash") and payload["draft_hash"] != current_hash:
            raise WorkflowDomainError("当前稿已变化，请重新读取正文和审校结果后再提交人审决定。")
        if payload.get("candidate_id") and payload["candidate_id"] != state.get("selected_candidate_id"):
            raise WorkflowDomainError("当前候选已切换，请重新核对后再提交人审决定。")
        resume_value: Any = normalized
        if payload:
            resume_value = {**payload, "decision": normalized}
        self._job_store.transition(
            job_id,
            JobStatus.RUNNING,
            current_node="human_review_gate",
            progress_note="已收到人审决定，正在恢复",
        )
        graph = self._compile(job_id)
        try:
            result = self._run_graph(
                job_id, graph, Command(resume=resume_value), thread_id=row["thread_id"],
            )
        except JobPauseRequested:
            self._pause_at_boundary(job_id)
            return
        except JobCancellationRequested:
            self._cancel_at_boundary(job_id, reason="用户在人审网关放弃任务")
            return
        except Exception as exc:
            self._fail(job_id, "interrupt_resume_failed", f"人审恢复失败：{exc}")
            raise
        if result.get("__interrupt__"):
            self._await_review(job_id, note="工作流再次等待用户审核")
            return
        if normalized == "abort":
            self._cancel_at_boundary(job_id, reason="用户在人审网关放弃任务")
            return
        self._succeed(job_id)

    def restart_review(
        self, job_id: str, updates: dict[str, Any], *, reason: str = "已切换草稿候选",
        supersede_previous: bool = True,
    ) -> None:
        """从写手之后重新分派审校；保留当前草稿，不复用旧人审中断。"""
        with self._future_lock:
            existing = self._futures.get(job_id)
            if existing is not None and not existing.done():
                raise WorkflowDomainError("任务仍在执行，请等待暂停或人审阶段后再切换候选。")
            row = self._job_store.get_required(job_id)
            if row["status"] in {JobStatus.COMPLETED.value, JobStatus.CANCELLED.value}:
                raise JobTerminalError(row["status"])
            graph = self._compile(job_id)
            config = {"configurable": {"thread_id": row["thread_id"]}}
            # 检查点切换与历史意见失效必须原子提交，避免右栏仍把旧稿意见当作阻塞。
            # 同稿重审先保留上一完整轮，等新轮成功汇总后再替换。
            with self._db.transaction():
                graph.update_state(
                    config, {**updates, "review_batch_id": uuid4().hex}, as_node="write_prose",
                )
                if supersede_previous:
                    FindingStore(self._db).supersede_for_job(
                        job_id, reason=f"{reason}，原审校意见仅保留为历史。",
                    )
            self._cancellation.clear_pause(job_id)
            if row["status"] in {JobStatus.FAILED.value, JobStatus.PAUSED.value, JobStatus.AWAITING_USER.value}:
                self._job_store.resume_from_checkpoint(job_id)
            self._job_store.update_progress(
                job_id, current_node="review_editorial",
                progress_note=(
                    f"{reason}，正在重新审校；原审校记录保留在历史中" if supersede_previous
                    else f"{reason}，新一轮完成后更新意见。"
                ),
            )
            self._futures[job_id] = self._pool.submit(
                self._invoke, job_id=job_id, state={"thread_id": row["thread_id"]},
                note="重新审校", resume_pending=True,
            )

    def resume_from_checkpoint(
        self, job_id: str, checkpoint_id: str | None
    ) -> None:
        """从最后一个成功节点续跑（规格 9.2）。

        精简流程直接继续检查点的待执行节点，避免修订完成后再次进入修订入口。
        旧流程仍依赖恢复 state 的 `completed_nodes` 跳过已完成 Agent。

        `completed` 与 `cancelled` 是终态，必须在**跑图之前**就拒绝。
        原先的实现只对 `failed / paused / awaiting_user` 去问
        `JobStore.resume_from_checkpoint`（终态守卫在那里），其余状态
        直接落到 `_invoke`，于是终态守卫被绕开：一个被用户取消、
        `completed_nodes` 只有一半的任务会把**剩余节点真的跑完**——
        调用写手 Agent、烧真实 token、写 Findings 与 Canon 提案——
        而 jobs 行仍然停在 `cancelled`。最后 `_invoke` 收尾时那句
        `transition(awaiting_user)` 才抛 `InvalidJobTransitionError`，
        调用方看到 409 会以为这是一次「被拒绝的空操作」，
        实际上副作用已经发生了。

        终态判断必须先做：`JobTerminalError` 已被 jobs 路由映射为 409，
        语义与 `JobStore.resume_from_checkpoint` 对终态的处理一致。
        """
        current_status = self._job_store.get_required(job_id)["status"]
        if current_status in {JobStatus.COMPLETED.value, JobStatus.CANCELLED.value}:
            logger.info(
                "[executor] job=%s 处于终态 %s，拒绝续跑", job_id, current_status
            )
            raise JobTerminalError(current_status)

        state = self._load_state(job_id, checkpoint_id=checkpoint_id)
        done = state.get("completed_nodes", [])
        logger.info(
            "[executor] job=%s 从检查点续跑，已完成 %d 个节点：%s",
            job_id, len(done), ", ".join(done) or "(无)",
        )
        if current_status in {
            JobStatus.FAILED.value,
            JobStatus.PAUSED.value,
            JobStatus.AWAITING_USER.value,
        }:
            self._job_store.resume_from_checkpoint(job_id)
        self._cancellation.clear_pause(job_id)
        compact = state.get("workflow_profile") == "compact"
        self._invoke(
            job_id=job_id, state=state, note="从检查点续跑",
            resume_pending=compact, checkpoint_id=checkpoint_id if compact else None,
        )

    def submit_resume_from_checkpoint(
        self, job_id: str, checkpoint_id: str | None,
        *, before_resume: Callable[[], None] | None = None,
    ) -> None:
        """API 只登记续跑，耗时模型调用在提交事务后由线程池执行。"""
        if self.workspace_assistant is not None and self.workspace_assistant.owns(job_id):
            if checkpoint_id or before_resume is not None:
                raise WorkflowDomainError("助手任务只能从最新检查点继续，模型配置变更需核对后新建任务。")
            self.workspace_assistant.submit(job_id)
            return
        with self._future_lock:
            existing = self._futures.get(job_id)
            if existing is not None and not existing.done():
                raise WorkflowDomainError("任务仍在执行，请等待当前调用结束后重试。")
            with self._db.transaction():
                row = self._job_store.get_required(job_id)
                if row['status'] in {JobStatus.COMPLETED.value, JobStatus.CANCELLED.value}:
                    raise JobTerminalError(row['status'])
                if row['status'] not in {JobStatus.FAILED.value, JobStatus.PAUSED.value, JobStatus.AWAITING_USER.value, JobStatus.RUNNING.value}:
                    raise WorkflowDomainError("任务尚未停下，不能重复提交续跑。")
                state = self._load_state(job_id, checkpoint_id=checkpoint_id)
                # 备用覆盖、状态迁移与任务登记保持同一事务，失败不留半次选择。
                if before_resume is not None:
                    before_resume()
                # 进程崩溃留下的 running 没有活跃 Future，也必须能从检查点恢复。
                if row['status'] != JobStatus.RUNNING.value:
                    self._job_store.resume_from_checkpoint(job_id)
                self._cancellation.clear_pause(job_id)
                compact = state.get("workflow_profile") == "compact"
                self._futures[job_id] = self._pool.submit(
                    self._invoke, job_id=job_id, state=state, note="从检查点续跑",
                    resume_pending=compact, checkpoint_id=checkpoint_id if compact else None,
                )

    # ========================================================================
    # 续跑支持（规格 9.2）
    # ========================================================================

    def list_unfinished(self) -> list[dict[str, Any]]:
        """列出未完成任务（规格 9.2：重启后必须能列出未完成任务）。

        数据源是 jobs 表而不是检查点表：jobs 是运行控制事实的权威，
        检查点只是恢复所需的状态快照。
        """
        return self._job_repo.list_unfinished()

    def latest_checkpoint_node(self, job_id: str) -> str | None:
        """取某任务最后一个成功节点名，供 UI 展示续跑起点。"""
        try:
            state = self._load_state(job_id)
        except WorkflowNotResumableError:
            return None
        done = state.get("completed_nodes", [])
        return done[-1] if done else None

    def _load_state(
        self, job_id: str, *, checkpoint_id: str | None = None
    ) -> dict[str, Any]:
        """从检查点恢复 state dict。"""
        row = self._job_store.get_required(job_id)
        thread_id = row["thread_id"]

        configurable: dict[str, Any] = {"thread_id": thread_id}
        if checkpoint_id:
            configurable["checkpoint_id"] = checkpoint_id

        tuple_ = self._checkpointer(job_id).get_tuple({"configurable": configurable})
        if tuple_ is None:
            raise WorkflowNotResumableError(job_id)

        values = tuple_.checkpoint.get("channel_values", {})
        return dict(values)

    # ========================================================================
    # 执行入口
    # ========================================================================

    def start_operation(
        self,
        *,
        job_id: str,
        project_id: str,
        chapter_id: str,
        thread_id: str,
        intent_request: dict[str, Any],
    ) -> None:
        """提交章节操作到应用级线程池。

        完整输入作为初始 state 交给 LangGraph；第一个 super-step 即由
        NovelOSCheckpointer 持久化。状态先迁移为 running，避免返回一个永远
        pending 的“已启动”任务。
        """
        with self._future_lock:
            existing = self._futures.get(job_id)
            if existing is not None and not existing.done():
                raise WorkflowDomainError(f"任务 {job_id} 已在执行")
            if self._closing:
                raise WorkflowDomainError("应用正在关闭，任务尚未派发。")
            self._cancellation.register(job_id)
            row = self._job_store.get_required(job_id)
            if row["status"] != JobStatus.RUNNING.value:
                self._job_store.transition(job_id, JobStatus.RUNNING, current_node="confirm_intent", progress_note="任务已开始执行")
            future = self._pool.submit(
                self.start_chapter_workflow,
                job_id=job_id,
                project_id=project_id,
                chapter_id=chapter_id,
                thread_id=thread_id,
                intent_request=intent_request,
            )
            self._futures[job_id] = future

    def ensure_assistant_child(self, dependency: dict) -> None:
        """只在原助手明确继续后恢复其已登记子任务，复用任务 ID 与共享执行占用。"""
        import json
        job_id = dependency["child_job_id"]
        with self._future_lock:
            active = self._futures.get(job_id)
            if active is not None and not active.done():
                return
            row = self._job_store.get_required(job_id)
            if row["status"] not in {"pending", "running"}:
                return
            checkpoint = self._checkpointer(job_id).get_tuple({"configurable": {"thread_id": row["thread_id"]}})
            if checkpoint:
                self.submit_resume_from_checkpoint(job_id, None)
            else:
                # 没有首个检查点说明尚未进入模型节点，持久化意图可安全派发一次。
                self.start_operation(job_id=job_id, project_id=row["project_id"], chapter_id=row["chapter_id"],
                    thread_id=row["thread_id"], intent_request=json.loads(dependency["intent_json"]))

    def update_blueprint(
        self,
        *,
        job_id: str,
        chapter_id: str,
        project_id: str,
        blueprint: dict[str, Any],
    ) -> dict[str, Any]:
        """通过 LangGraph 公共状态 API 追加 Blueprint 检查点。"""
        row = self._job_store.get_required(job_id)
        graph = self._compile(job_id)
        config = {"configurable": {"thread_id": row["thread_id"]}}
        snapshot = graph.get_state(config)
        if not snapshot.values:
            raise WorkflowNotResumableError(job_id)
        if snapshot.values.get("chapter_id") != chapter_id:
            raise WorkflowDomainError("检查点与目标章节不匹配")
        if snapshot.values.get("project_id") != project_id:
            raise WorkflowDomainError("检查点与目标项目不匹配")
        graph.update_state(config, {
            "chapter_blueprint": blueprint,
            # 修改蓝图后旧配套计划不能冒充新计划；由作者明确触发重新生成。
            "pacing_plan": None, "foreshadow_plan": None,
        })
        return blueprint

    def shutdown(self) -> None:
        """应用退出时停止接收新任务并等待现有节点收敛。"""
        self._closing = True
        if self.workspace_assistant is not None:
            for task_id, future in list(self._futures.items()):
                if not future.done() and self.workspace_assistant.owns(task_id):
                    self._cancellation.request_pause(task_id)
        self._pool.shutdown(wait=True, cancel_futures=False)

    def submit_assistant(self, task_id: str, *, claim: Callable[[], str], run: Callable[[str], None]) -> bool:
        """助手复用同一个工作池和占用登记；并发继续只产生一个执行者。"""
        with self._future_lock:
            if self._closing:
                return False
            current = self._futures.get(task_id)
            if current is not None and not current.done():
                return False
            token = claim()
            self._cancellation.register(task_id)
            self._cancellation.clear_pause(task_id)
            self._futures[task_id] = self._pool.submit(run, token)
            self._futures[task_id].add_done_callback(lambda _: self.workspace_assistant.on_idle(task_id))
            return True

    def has_active_work(self) -> bool:
        with self._future_lock:
            return any(not future.done() for future in self._futures.values())

    def start_chapter_workflow(
        self,
        *,
        job_id: str,
        project_id: str,
        chapter_id: str | None,
        thread_id: str,
        intent_request: dict[str, Any],
    ) -> None:
        """首次执行章节生成工作流。

        调用方负责放到后台线程；本方法同步跑完整条链。
        """
        logger.info(
            "[executor] job=%s 启动章节工作流（project=%s, chapter=%s）",
            job_id, project_id, chapter_id,
        )
        from services.author_preferences import injectable_author_preferences
        from services.hook_history import recent_hook_types
        from services.phrase_repetition import recurring_phrases
        from services.craft_reference_service import CraftReferenceService
        from services.style_profile_service import StyleProfileService
        craft_service = CraftReferenceService(self._db)
        threshold = craft_service.hook_threshold(project_id)
        payoff = craft_service.pacing_threshold(project_id)
        foreshadow = craft_service.foreshadow_threshold(project_id)
        style_profile = StyleProfileService(self._db).current(project_id)
        # 整份基线给写手看（阈值三项只是它的三个数字，见 state 里的说明）。
        # 复用同一个 service 实例：原先每行 new 一个，等于把同一份 Canon
        # 查了三遍，而每次 get_current 都要扫 bible_assets。
        craft_current = craft_service.get_current(project_id)
        payload = intent_request.get("payload") or {}
        confirmed_blueprint = payload.get("confirmed_blueprint")
        planned_nodes = ["update_outline", "plan_chapter"] if confirmed_blueprint else []
        profile = self._new_workflow_profile()
        if profile == "compact":
            # 精简规划节点负责复用已确认计划与刷新只读约束，因此仍要进入该节点。
            planned_nodes = []
        if payload.get("confirmed_pacing_plan") is not None:
            planned_nodes.append("plan_pacing")
        if payload.get("confirmed_foreshadow_plan") is not None:
            planned_nodes.append("plan_foreshadow")
        # 审校已有正文（见 `ChapterOperationsService.review_chapter`）：作者的字就是
        # 待审稿，规划与写作节点标为已完成，它们按 `already_done` 直接跳过。
        # 蓝图网关也跳过——它检查的是「规划齐不齐」，而这条路本来就没有规划。
        existing_draft = payload.get("existing_draft") if (
            intent_request.get("operation") in {"chapter_review", "chapter_revise"}
        ) else None
        review_seed: dict[str, Any] = {}
        if existing_draft:
            planned_nodes = [
                "update_outline", "plan_chapter", "plan_pacing", "plan_foreshadow",
                "collect_constraints", "quality_gate_blueprint", "write_prose",
            ]
            draft_hash = hashlib.sha256(existing_draft.encode("utf-8")).hexdigest()
            candidate_id = draft_hash[:24]
            review_seed = {
                "prose_draft": existing_draft,
                # 形状与 write_prose 产出的候选一致：人审闸门与提交闸门按
                # selected_draft_hash 核对「批准的就是这一份」。
                "draft_candidates": [{
                    "candidate_id": candidate_id,
                    "ordinal": 1,
                    "source_node": "author",
                    "content": existing_draft,
                    "content_hash": draft_hash,
                    "revision_round": 0,
                    "status": "selected",
                }],
                "selected_draft_index": 0,
                "selected_candidate_id": candidate_id,
                "selected_draft_hash": draft_hash,
            }
            if intent_request.get("operation") == "chapter_revise":
                review_seed.update({
                    "findings": payload.get("revision_findings", []),
                    "human_review_feedback": payload.get("instruction"),
                    "human_review_decision": "revise",
                })
        state = ChapterWorkflowState(
            job_id=job_id,
            project_id=project_id,
            thread_id=thread_id,
            chapter_id=chapter_id,
            workflow_profile=profile,
            intent_request=intent_request,
            review_batch_id=uuid4().hex,
            chapter_blueprint=confirmed_blueprint,
            pacing_plan=payload.get("confirmed_pacing_plan"),
            foreshadow_plan=payload.get("confirmed_foreshadow_plan"),
            # 重建上下文与正式约束，已确认的蓝图及配套计划按冻结版本使用。
            completed_nodes=planned_nodes,
            max_same_hook_type_streak=threshold.value,
            # 前几章的钩子类型，B1.e 按它判连续重复（见 services.hook_history）。
            # 此前从没赋值，B1.e 永远拿到空列表。
            recent_hook_types=recent_hook_types(
                self._db, chapter_id, limit=max(threshold.value - 1, 1)
            ),
            recurring_phrases=recurring_phrases(self._db, chapter_id),
            hook_threshold_source=threshold.source,
            hook_threshold_reason=threshold.reason,
            payoff_interval_words=payoff.value,
            payoff_threshold_source=payoff.source,
            payoff_threshold_reason=payoff.reason,
            foreshadow_typical_span=foreshadow.value,
            foreshadow_threshold_source=foreshadow.source,
            foreshadow_threshold_reason=foreshadow.reason,
            style_profile=style_profile.model_dump(mode="json") if style_profile else None,
            craft_reference=(
                craft_current.craft_reference.model_dump(mode="json", exclude_none=True)
                if craft_current
                else None
            ),
            author_preferences=injectable_author_preferences(self._db, project_id),
            **review_seed,
        ).model_dump()

        self._invoke(job_id=job_id, state=state, note="章节规划")

    def _invoke(
        self, *, job_id: str, state: dict[str, Any], note: str, resume_pending: bool = False,
        checkpoint_id: str | None = None,
    ) -> None:
        """跑图并按异常类型收尾 job 状态。

        异常分类对应规格 23.1 的错误归因：网关拒绝、依赖未接线、
        取消、其他异常各有独立的 error_type，UI 才能给出不同提示。
        """
        graph = self._compile(job_id) if checkpoint_id is None else self._compile(
            job_id, checkpoint_id=checkpoint_id,
        )

        try:
            result = self._run_graph(
                job_id, graph, None if resume_pending else state, thread_id=state["thread_id"],
                checkpoint_id=checkpoint_id,
            )
        except JobPauseRequested:
            logger.info("[executor] job=%s 已在节点安全边界暂停（%s）", job_id, note)
            self._pause_at_boundary(job_id)
            return
        except JobCancellationRequested:
            # 取消是正常控制流：JobsService 已先写入 cancelled；人审 abort
            # 则在这里完成收口。两条路径都保留草稿、审校记录和 checkpoint。
            logger.info("[executor] job=%s 已在节点边界取消（%s）", job_id, note)
            self._cancel_at_boundary(job_id, reason="工作流在安全边界停止")
            return
        except GateRejectedError as exc:
            logger.warning(
                "[executor] job=%s 网关拒绝：node=%s reason=%s",
                job_id, exc.node_name, exc.reason,
            )
            self._fail(job_id, "gate_rejected", str(exc))
            return
        except WorkflowDependencyNotWiredError as exc:
            logger.error("[executor] job=%s 依赖未接线：%s", job_id, exc.port_name)
            self._fail(job_id, "dependency_not_wired", str(exc))
            return
        except WorkflowDomainError as exc:
            logger.warning("[executor] job=%s 领域错误：%s", job_id, exc)
            self._fail(job_id, "workflow_domain_error", str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - 兜底，必须落到 jobs 表
            logger.exception("[executor] job=%s 工作流异常", job_id)
            self._fail(job_id, "workflow_exception", f"工作流异常：{exc}")
            return

        if result.get("__interrupt__"):
            self._await_review(job_id)
            return
        logger.info("[executor] job=%s %s 完成", job_id, note)
        self._succeed(job_id)

    def _succeed(self, job_id: str) -> None:
        """把 job 置为 completed。

        蓝图完成、选区产物生成或人审后的提交准备都只结束本次工作流。
        正文与设定的正式提交仍由显式确认入口处理。
        """
        try:
            with self._db.transaction():
                if self._job_store.get_required(job_id)["status"] in {"completed", "failed", "cancelled"}:
                    return
                self._job_store.finish(job_id, status=JobStatus.COMPLETED)
        except Exception:  # noqa: BLE001
            logger.exception("[executor] job=%s 置 completed 失败", job_id)

    def _fail(self, job_id: str, error_type: str, detail: str) -> None:
        """把 job 置为 failed。已是终态则不重复写。"""
        try:
            with self._db.transaction():
                if self._job_store.get_required(job_id)["status"] in {"completed", "failed", "cancelled"}:
                    return
                self._job_store.finish(
                    job_id,
                    status=JobStatus.FAILED,
                    error_type=error_type,
                    error_detail=detail,
                )
        except Exception:  # noqa: BLE001
            # 状态收尾失败不应掩盖原始错误，只记日志。
            logger.exception("[executor] job=%s 置 failed 失败", job_id)
