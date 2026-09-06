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

`ChapterWorkflowState.completed_nodes` 记录已成功的节点。续跑时
LangGraph 用同一 `thread_id` 从最后一个检查点恢复 state，
`_skip_completed` 让已完成节点直接返回空更新（不再调用下游 Agent），
因此不会重复消耗 token、不会重复写库。

## 职责边界

执行器负责：启动图、按异常类型把 job 置为正确状态、实现七方法。
执行器不负责：写检查点（LangGraph 经 checkpointer 自动完成）、
检查取消信号（节点函数调 `CancellationRegistry.check`）、
状态机合法性（`JobStore` 自己保证）。
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from langgraph.types import Command

from database.connection import Database
from database.job_store import JobNotFoundError, JobStore, JobTerminalError
from database.repositories import JobRepository
from schemas.jobs import JobStatus
from schemas.workflow import ChapterWorkflowState
from services.job_event_bus import JobEventBus
from services.job_execution import (
    CancellationRegistry,
    JobCancellationRequested,
    JobPauseRequested,
)
from workflows.checkpointer import NovelOSCheckpointer
from workflows.graph import WorkflowDependencies, build_chapter_workflow_graph
from workflows.ports import (
    GateRejectedError,
    WorkflowDependencyNotWiredError,
    WorkflowDomainError,
)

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
        self._deps = deps
        # 读路径走 Repository，写路径走 JobStore（jobs 表的唯一写入者，
        # 架构守卫 TestJobsSoleWriter 强制这一点）。
        self._job_repo = job_repo or JobRepository(db)
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="novel-workflow")
        self._futures: dict[str, Future[None]] = {}
        self._future_lock = threading.RLock()

    # ========================================================================
    # 内部工具
    # ========================================================================

    def _checkpointer(self, job_id: str) -> NovelOSCheckpointer:
        return NovelOSCheckpointer(self._db, job_id=job_id)

    def _compile(self, job_id: str) -> Any:
        """按 job 编译图，绑定该 job 的 checkpointer。"""
        return build_chapter_workflow_graph(
            self._deps, checkpointer=self._checkpointer(job_id)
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

        做法：把该节点从 `completed_nodes` 里摘掉，再以同一 thread_id
        续跑。`_skip_completed` 于是不会跳过它，该节点会重新执行；
        它之前的节点仍在 completed_nodes 里，不会重跑。
        """
        if not node_name:
            raise WorkflowDomainError("重跑节点必须指定节点名。")
        if node_name not in W26_NODE_SEQUENCE:
            raise WorkflowDomainError(
                f"节点「{node_name}」不在本阶段已实现的节点列表内，无法重跑。"
            )

        state = self._load_state(job_id)
        remaining = [n for n in state.get("completed_nodes", []) if n != node_name]
        state["completed_nodes"] = remaining

        logger.info("[executor] job=%s 重跑节点 %s", job_id, node_name)
        graph = self._compile(job_id)
        config = {"configurable": {"thread_id": state["thread_id"]}}
        result = graph.invoke(
            Command(
                update={"completed_nodes": ["__replace_completed__", *remaining]},
                goto=node_name,
            ),
            config=config,
        )
        if result.get("__interrupt__"):
            current = self._job_store.get_required(job_id)["status"]
            if current != JobStatus.AWAITING_USER.value:
                self._job_store.transition(
                    job_id, JobStatus.AWAITING_USER,
                    current_node="human_review_gate",
                    progress_note="工作流等待用户审核",
                )
        elif result.get("awaiting_explicit_commit"):
            self._job_store.finish(job_id, status=JobStatus.COMPLETED)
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
        resume_value: Any = normalized
        if payload:
            resume_value = {"decision": normalized, **payload}
        self._job_store.transition(
            job_id,
            JobStatus.RUNNING,
            current_node="human_review_gate",
            progress_note="已收到人审决定，正在恢复",
        )
        graph = self._compile(job_id)
        config = {"configurable": {"thread_id": row["thread_id"]}}
        try:
            result = graph.invoke(Command(resume=resume_value), config=config)
        except JobCancellationRequested:
            self._job_store.cancel(job_id, reason="用户在人审网关放弃任务")
            return
        except Exception as exc:
            self._fail(job_id, "interrupt_resume_failed", f"人审恢复失败：{exc}")
            raise
        if result.get("__interrupt__"):
            self._job_store.transition(
                job_id,
                JobStatus.AWAITING_USER,
                current_node="human_review_gate",
                progress_note="工作流再次等待用户审核",
            )
            return
        if normalized == "abort":
            self._job_store.cancel(job_id, reason="用户在人审网关放弃任务")
            return
        self._succeed(job_id)

    def resume_from_checkpoint(
        self, job_id: str, checkpoint_id: str | None
    ) -> None:
        """从最后一个成功节点续跑（规格 9.2）。

        不重跑整章：恢复出的 state 带着 `completed_nodes`，
        已完成节点在 `_skip_completed` 里直接返回，不再调用 Agent。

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
        self._invoke(job_id=job_id, state=state, note="从检查点续跑")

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
        self._cancellation.register(job_id)
        self._job_store.transition(
            job_id,
            JobStatus.RUNNING,
            current_node="confirm_intent",
            progress_note="任务已开始执行",
        )
        with self._future_lock:
            existing = self._futures.get(job_id)
            if existing is not None and not existing.done():
                raise WorkflowDomainError(f"任务 {job_id} 已在执行")
            future = self._pool.submit(
                self.start_chapter_workflow,
                job_id=job_id,
                project_id=project_id,
                chapter_id=chapter_id,
                thread_id=thread_id,
                intent_request=intent_request,
            )
            self._futures[job_id] = future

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
        graph.update_state(config, {"chapter_blueprint": blueprint})
        return blueprint

    def shutdown(self) -> None:
        """应用退出时停止接收新任务并等待现有节点收敛。"""
        self._pool.shutdown(wait=True, cancel_futures=False)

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
        state = ChapterWorkflowState(
            job_id=job_id,
            project_id=project_id,
            thread_id=thread_id,
            chapter_id=chapter_id,
            intent_request=intent_request,
            max_same_hook_type_streak=threshold.value,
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
        ).model_dump()

        self._invoke(job_id=job_id, state=state, note="章节规划")

    def _invoke(
        self, *, job_id: str, state: dict[str, Any], note: str
    ) -> None:
        """跑图并按异常类型收尾 job 状态。

        异常分类对应规格 23.1 的错误归因：网关拒绝、依赖未接线、
        取消、其他异常各有独立的 error_type，UI 才能给出不同提示。
        """
        graph = self._compile(job_id)
        config = {"configurable": {"thread_id": state["thread_id"]}}

        try:
            result = graph.invoke(state, config=config)
        except JobPauseRequested:
            logger.info("[executor] job=%s 已在节点安全边界暂停（%s）", job_id, note)
            current = self._job_store.get_required(job_id)["status"]
            if current != JobStatus.PAUSED.value:
                self._job_store.transition(
                    job_id,
                    JobStatus.PAUSED,
                    progress_note="任务已在安全边界暂停，可从检查点继续",
                )
            return
        except JobCancellationRequested:
            # 取消是正常控制流：JobsService 已先写入 cancelled；人审 abort
            # 则在这里完成收口。两条路径都保留草稿、审校记录和 checkpoint。
            logger.info("[executor] job=%s 已在节点边界取消（%s）", job_id, note)
            current = self._job_store.get_required(job_id)["status"]
            if current != JobStatus.CANCELLED.value:
                self._job_store.cancel(job_id, reason="工作流在安全边界停止")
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
            current = self._job_store.get_required(job_id)["status"]
            if current != JobStatus.AWAITING_USER.value:
                self._job_store.transition(
                    job_id,
                    JobStatus.AWAITING_USER,
                    current_node="human_review_gate",
                    progress_note="工作流等待用户审核",
                )
            return
        logger.info("[executor] job=%s %s 完成", job_id, note)
        if result.get("awaiting_explicit_commit"):
            self._job_store.finish(job_id, status=JobStatus.COMPLETED)
        else:
            self._succeed(job_id)

    def _succeed(self, job_id: str) -> None:
        """把 job 置为 completed。

        W23 范围说明：图目前只实现规格 8.1 的前 8 步（到
        quality_gate_blueprint）。图跑完只代表「规划阶段完成」，
        不代表章节正文已生成——那是步骤 9 到 20 的职责，留给后续轮次。
        这里仍然把 job 收尾为 completed，是因为 W23 的 job_type
        范围就是「规划」本身；等 write_prose 等节点接入后，
        完整链路的终态判定要相应调整（图跑到 commit_chapter 才算真正完成）。
        """
        try:
            self._job_store.finish(job_id, status=JobStatus.COMPLETED)
        except Exception:  # noqa: BLE001
            logger.exception("[executor] job=%s 置 completed 失败", job_id)

    def _fail(self, job_id: str, error_type: str, detail: str) -> None:
        """把 job 置为 failed。已是终态则不重复写。"""
        try:
            self._job_store.finish(
                job_id,
                status=JobStatus.FAILED,
                error_type=error_type,
                error_detail=detail,
            )
        except Exception:  # noqa: BLE001
            # 状态收尾失败不应掩盖原始错误，只记日志。
            logger.exception("[executor] job=%s 置 failed 失败", job_id)
