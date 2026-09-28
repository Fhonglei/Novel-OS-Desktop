"""jobs 的协作式取消协议。

这里不持有线程对象，也不提供强杀能力；执行器必须在节点边界检查令牌。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Protocol


class JobCancellationRequested(RuntimeError):
    """执行器在安全边界发现取消请求后抛出的控制流异常。"""


class JobPauseRequested(RuntimeError):
    """执行器在节点安全边界发现暂停请求后抛出的控制流异常。"""


class CancellableExecutor(Protocol):
    def request_cancel(self, job_id: str, *, reason: str | None = None) -> bool:
        """请求协作式取消，返回本次是否首次置位。"""

    def check_cancelled(self, job_id: str) -> None:
        """节点前后调用；已取消时抛 JobCancellationRequested。"""

    def pause(self, job_id: str) -> bool:
        """请求在下一个安全边界暂停。"""

    def resume(self, job_id: str) -> bool:
        """请求恢复执行。"""

    def request_rerun_node(self, job_id: str, node_name: str | None) -> None:
        """W23 接线点：重跑指定节点。"""

    def resolve_interrupt(self, job_id: str, decision: str, payload: dict) -> None:
        """W23 接线点：恢复人审中断。"""

    def restart_review(self, job_id: str, updates: dict) -> None:
        """切换候选后失效旧审校，并实际调度全部审校角色。"""

    def resume_from_checkpoint(self, job_id: str, checkpoint_id: str | None) -> None:
        """W23 接线点：从最后成功检查点恢复。"""


@dataclass
class _Cancellation:
    reason: str | None = None


class CancellationRegistry:
    """线程安全的 job 取消标志注册表。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._flags: dict[str, _Cancellation] = {}
        self._paused: set[str] = set()

    def register(self, job_id: str) -> None:
        with self._lock:
            self._flags.setdefault(job_id, _Cancellation())

    def unregister(self, job_id: str) -> None:
        with self._lock:
            self._flags.pop(job_id, None)
            self._paused.discard(job_id)

    def request(self, job_id: str, *, reason: str | None = None) -> bool:
        with self._lock:
            flag = self._flags.setdefault(job_id, _Cancellation())
            first = flag.reason is None
            if first:
                flag.reason = reason or "用户取消任务"
            return first

    def is_cancelled(self, job_id: str) -> bool:
        with self._lock:
            return job_id in self._flags and self._flags[job_id].reason is not None

    def request_pause(self, job_id: str) -> bool:
        with self._lock:
            was_paused = job_id in self._paused
            self._paused.add(job_id)
            return not was_paused

    def clear_pause(self, job_id: str) -> bool:
        with self._lock:
            was_paused = job_id in self._paused
            self._paused.discard(job_id)
            return was_paused

    def is_paused(self, job_id: str) -> bool:
        with self._lock:
            return job_id in self._paused

    def check(self, job_id: str) -> None:
        if self.is_cancelled(job_id):
            raise JobCancellationRequested(f"任务 {job_id} 已请求取消")
        if self.is_paused(job_id):
            raise JobPauseRequested(f"任务 {job_id} 已请求暂停")
        if self.is_paused(job_id):
            raise JobPauseRequested(f"任务 {job_id} 已请求暂停")

    def active_count(self) -> int:
        with self._lock:
            return len(self._flags)

    def clear(self) -> None:
        with self._lock:
            self._flags.clear()
            self._paused.clear()
