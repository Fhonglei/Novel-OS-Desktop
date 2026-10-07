"""把真实工作流节点的执行进度投影到 jobs 与 SSE。"""

from __future__ import annotations

import logging
import threading
from asyncio import CancelledError as AsyncCancelledError
from collections.abc import Mapping
from concurrent.futures import CancelledError
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.runnables import RunnableConfig
from langgraph.errors import GraphBubbleUp, GraphInterrupt

from database.job_store import JobStore
from schemas.jobs import JobEventType
from services.job_execution import JobCancellationRequested, JobPauseRequested


logger = logging.getLogger("novel_os.workflows.progress")


NODE_LABELS: dict[str, str] = {
    "confirm_intent": "确认写作请求",
    "build_context": "整理章节上下文",
    "update_outline": "更新章节大纲",
    "plan_chapter": "规划章节蓝图",
    "plan_pacing": "安排情节节奏",
    "plan_foreshadow": "安排伏笔",
    "collect_constraints": "核对人物与世界设定",
    "quality_gate_blueprint": "检查章节蓝图",
    "write_prose": "生成正文草稿",
    "review_editorial": "编辑审校",
    "check_continuity": "连续性检查",
    "check_redline": "红线检查",
    "detect_ai_style": "文风检查",
    "aggregate_findings": "汇总审校意见",
    "quality_gate_revision": "评估修订结果",
    "revise_draft": "生成修订方案",
    "apply_revision": "应用草稿修订",
    "reset_review_cycle": "准备下一轮审校",
    "human_review_gate": "作者审核",
    "prepare_canon_proposals": "准备设定确认提案",
    "confirm_selection_intent": "确认选区操作",
    "build_selection_context": "整理选区上下文",
    "rewrite_selection": "改写所选正文",
    "continue_prose": "续写正文",
    "summarize_selection": "生成正文摘要",
    "check_selection_redline": "检查改写红线",
    "check_selection_continuity": "检查改写连续性",
    "persist_selection_patch": "保存待确认补丁",
    "validate_facts": "核对事实与创作规则",
    "review_specialists": "按需专项复核",
    "review_selection": "综合检查改写结果",
}

# 选区分支复用了节点函数，完成标记沿用被复用函数的名称。
_COMPLETION_KEYS = {
    "build_selection_context": "build_context",
    "check_selection_redline": "check_redline",
    "check_selection_continuity": "check_continuity",
}


@dataclass(frozen=True)
class _NodeRun:
    name: str
    step: int | None


class WorkflowProgress(BaseCallbackHandler):
    """每次 invoke 独立的节点观察器，不修改图、正文或检查点。

    LangGraph 的节点及其内部 Runnable 都带 langgraph_node；只有图根的
    直接子运行才是调度节点。通过独立 run_id 过滤嵌套 Agent、条件路由与
    写入器，并用节点自己的输入判断是否只是重放已完成检查点。
    """

    run_inline = True

    def __init__(self, job_store: JobStore, job_id: str) -> None:
        self._job_store = job_store
        self._job_id = job_id
        self._root_run_id = uuid4()
        self._lock = threading.RLock()
        self._active: dict[UUID, _NodeRun] = {}
        self._failed_node: _NodeRun | None = None
        self._closed = False

    def config(self, thread_id: str) -> RunnableConfig:
        """只给实际执行接入回调；读取和修改检查点不产生运行进度。"""
        return {
            "configurable": {"thread_id": thread_id},
            "run_id": self._root_run_id,
            "callbacks": [self],
        }

    def close(self) -> None:
        """执行结束后屏蔽尚未收敛的并行回调，避免覆盖恢复后的任务。"""
        with self._lock:
            self._closed = True
            self._active.clear()

    def on_chain_start(
        self,
        serialized: dict[str, Any] | None,
        inputs: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        with self._lock:
            if self._closed or self._failed_node or parent_run_id != self._root_run_id:
                return
            node_name = (metadata or {}).get("langgraph_node")
            if node_name not in NODE_LABELS or kwargs.get("name") != node_name:
                return
            if isinstance(inputs, Mapping):
                job_id = inputs.get("job_id")
                completed = inputs.get("completed_nodes") or ()
            else:
                job_id = getattr(inputs, "job_id", None)
                completed = getattr(inputs, "completed_nodes", ())
            if job_id != self._job_id:
                return
            if _COMPLETION_KEYS.get(node_name, node_name) in completed:
                return
            step = (metadata or {}).get("langgraph_step")
            node = _NodeRun(node_name, step if isinstance(step, int) else None)
            self._active[run_id] = node
            self._publish(node, JobEventType.NODE_ENTERED, self._running_note(), "running")

    def on_chain_end(self, outputs: Any, *, run_id: UUID, **kwargs: Any) -> None:
        with self._lock:
            node = self._active.pop(run_id, None)
            if self._closed or node is None or self._failed_node:
                return
            self._publish(
                node, JobEventType.NODE_LEFT, f"已完成：{NODE_LABELS[node.name]}", "completed",
            )
            if self._active:
                # NODE_LEFT 记录实际离开的节点，另发当前仍在执行的并行分支。
                # `dict_values` 不支持 `reversed()`；按插入顺序取最后一个
                # 活跃分支，避免并行节点完成时进度回调抛 TypeError。
                active_node = self._active[next(reversed(self._active))]
                self._publish(active_node, JobEventType.PROGRESS, self._running_note(), "running")

    def on_chain_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        with self._lock:
            node = self._active.pop(run_id, None)
            if self._closed or node is None or self._failed_node:
                return
            if isinstance(error, GraphInterrupt):
                note, outcome = "工作流等待用户审核", "awaiting_user"
            elif isinstance(error, JobPauseRequested):
                note, outcome = "任务已在安全边界暂停，可从检查点继续", "paused"
            elif isinstance(error, JobCancellationRequested):
                note, outcome = "任务已在安全边界取消", "cancelled"
            elif isinstance(error, (GraphBubbleUp, CancelledError, AsyncCancelledError)):
                # 图内部控制信号或并行分支被取消，都不能冒充业务失败。
                return
            else:
                # 首个真实失败优先，其他并行节点晚到的成功回调不得覆盖它。
                self._failed_node = node
                note, outcome = f"执行失败：{NODE_LABELS[node.name]}", "failed"
            self._publish(node, JobEventType.NODE_LEFT, note, outcome)

    def _running_note(self) -> str:
        labels = list(dict.fromkeys(NODE_LABELS[node.name] for node in self._active.values()))
        prefix = "正在并行执行：" if len(labels) > 1 else "正在执行："
        return prefix + "、".join(labels)

    def _publish(
        self, node: _NodeRun, event_type: JobEventType, note: str, outcome: str,
    ) -> None:
        try:
            self._job_store.update_progress(
                self._job_id,
                current_node=node.name,
                progress_note=note,
                event_type=event_type,
                only_if_running=True,
                payload={
                    "outcome": outcome,
                    "active_nodes": list(dict.fromkeys(item.name for item in self._active.values())),
                    "langgraph_step": node.step,
                },
            )
        except Exception:
            # 进度投影异常不能让已成功生成的正文或审校结果丢失。
            logger.exception("[progress] job=%s node=%s 写入进度失败", self._job_id, node.name)
