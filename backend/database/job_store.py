"""jobs 表的唯一生产写入口。

Job 是运行控制事实，不是 Canon，因此这里刻意不依赖 StateManager。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from database.connection import Database
from schemas.jobs import JobEvent, JobEventType, JobStatus, JobType


class JobStoreError(RuntimeError):
    """jobs 控制面的领域错误。"""


class JobNotFoundError(JobStoreError):
    def __init__(self, job_id: str) -> None:
        super().__init__(f"任务不存在：{job_id}")
        self.job_id = job_id


class InvalidJobTransitionError(JobStoreError):
    def __init__(self, current: str, target: str) -> None:
        super().__init__(f"任务状态不允许从「{current}」迁移到「{target}」")
        self.current = current
        self.target = target


class JobTerminalError(JobStoreError):
    def __init__(self, status: str) -> None:
        super().__init__(f"任务已处于终态「{status}」，不能继续操作")
        self.status = status


LEGAL_JOB_TRANSITIONS: Mapping[JobStatus, frozenset[JobStatus]] = {
    JobStatus.PENDING: frozenset({JobStatus.RUNNING, JobStatus.CANCELLED}),
    JobStatus.RUNNING: frozenset(
        {
            JobStatus.PAUSED,
            JobStatus.AWAITING_USER,
            JobStatus.COMPLETED,
            JobStatus.FAILED,
            JobStatus.CANCELLED,
        }
    ),
    JobStatus.PAUSED: frozenset({JobStatus.RUNNING, JobStatus.CANCELLED}),
    JobStatus.AWAITING_USER: frozenset({JobStatus.RUNNING, JobStatus.CANCELLED}),
    JobStatus.COMPLETED: frozenset(),
    JobStatus.FAILED: frozenset(),
    JobStatus.CANCELLED: frozenset(),
}

_TERMINAL_STATUSES = frozenset(
    {JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED}
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _as_status(value: str | JobStatus) -> JobStatus:
    return value if isinstance(value, JobStatus) else JobStatus(value)


class JobStore:
    """对 jobs 表执行事务化写入，并在提交后通知事件发布器。"""

    def __init__(self, db: Database, event_publisher: Any | None = None) -> None:
        self._db = db
        self._event_publisher = event_publisher
        self._sequence: dict[str, int] = {}

    def create(
        self,
        *,
        project_id: str,
        job_type: str | JobType,
        chapter_id: str | None = None,
        job_id: str | None = None,
        thread_id: str | None = None,
        current_node: str | None = None,
        progress_note: str | None = None,
    ) -> dict[str, Any]:
        job_id = job_id or f"job_{uuid4().hex}"
        thread_id = thread_id or f"thread_{uuid4().hex}"
        now = _now()
        try:
            with self._db.transaction():
                self._db.execute(
                    """
                    INSERT INTO jobs (
                        job_id, project_id, chapter_id, job_type, status,
                        current_node, thread_id, progress_note, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?)
                    """,
                    (
                        job_id,
                        project_id,
                        chapter_id,
                        getattr(job_type, "value", job_type),
                        current_node,
                        thread_id,
                        progress_note,
                        now,
                        now,
                    ),
                )
        except sqlite3.IntegrityError:
            raise
        return self.get_required(job_id)

    def get(self, job_id: str) -> dict[str, Any] | None:
        row = self._db.query_one("SELECT * FROM jobs WHERE job_id = ?", (job_id,))
        return dict(row) if row else None

    def get_required(self, job_id: str) -> dict[str, Any]:
        row = self.get(job_id)
        if row is None:
            raise JobNotFoundError(job_id)
        return row

    def transition(
        self,
        job_id: str,
        target: str | JobStatus,
        *,
        progress_note: str | None = None,
        current_node: str | None = None,
        error_type: str | None = None,
        error_detail: str | None = None,
    ) -> dict[str, Any]:
        target_status = _as_status(target)
        event: JobEvent | None = None
        with self._db.transaction():
            row = self._db.query_one("SELECT * FROM jobs WHERE job_id = ?", (job_id,))
            if row is None:
                raise JobNotFoundError(job_id)
            current_status = _as_status(row["status"])
            if target_status not in LEGAL_JOB_TRANSITIONS[current_status]:
                raise InvalidJobTransitionError(current_status.value, target_status.value)
            now = _now()
            finished_at = now if target_status in _TERMINAL_STATUSES else row["finished_at"]
            self._db.execute(
                """
                UPDATE jobs
                SET status = ?, current_node = COALESCE(?, current_node),
                    progress_note = COALESCE(?, progress_note),
                    error_type = COALESCE(?, error_type),
                    error_detail = COALESCE(?, error_detail),
                    updated_at = ?, finished_at = ?
                WHERE job_id = ?
                """,
                (
                    target_status.value,
                    current_node,
                    progress_note,
                    error_type,
                    error_detail,
                    now,
                    finished_at,
                    job_id,
                ),
            )
            event = self._make_event(
                job_id,
                JobEventType(
                    target_status.value
                    if target_status in _TERMINAL_STATUSES
                    else "status_changed"
                ),
                status=target_status,
                progress_note=progress_note,
                error_type=error_type,
                error_detail=error_detail,
                payload={"from_status": current_status.value},
            )
        self._publish(event)
        return self.get_required(job_id)

    def update_progress(
        self,
        job_id: str,
        *,
        current_node: str | None = None,
        progress_note: str | None = None,
        event_type: JobEventType = JobEventType.PROGRESS,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._db.transaction():
            if self.get(job_id) is None:
                raise JobNotFoundError(job_id)
            self._db.execute(
                """
                UPDATE jobs
                SET current_node = COALESCE(?, current_node),
                    progress_note = COALESCE(?, progress_note), updated_at = ?
                WHERE job_id = ?
                """,
                (current_node, progress_note, _now(), job_id),
            )
            event = self._make_event(
                job_id,
                event_type,
                node_name=current_node,
                progress_note=progress_note,
                payload=payload or {},
            )
        self._publish(event)
        return self.get_required(job_id)

    def add_usage(
        self,
        job_id: str,
        *,
        tokens_delta: int = 0,
        cost_delta: float = 0.0,
        revision_delta: int = 0,
    ) -> dict[str, Any]:
        with self._db.transaction():
            if self.get(job_id) is None:
                raise JobNotFoundError(job_id)
            self._db.execute(
                """
                UPDATE jobs
                SET tokens_used = tokens_used + ?,
                    cost_used = cost_used + ?,
                    revision_round = revision_round + ?, updated_at = ?
                WHERE job_id = ?
                """,
                (tokens_delta, cost_delta, revision_delta, _now(), job_id),
            )
            event = self._make_event(
                job_id,
                JobEventType.TOKENS,
                tokens_delta=tokens_delta,
                cost_delta=cost_delta,
            )
        self._publish(event)
        return self.get_required(job_id)

    def finish(
        self,
        job_id: str,
        *,
        status: str | JobStatus = JobStatus.COMPLETED,
        error_type: str | None = None,
        error_detail: str | None = None,
    ) -> dict[str, Any]:
        target = _as_status(status)
        if target not in _TERMINAL_STATUSES:
            raise ValueError("终态收尾只能使用 completed、failed 或 cancelled")
        current = self.get_required(job_id)
        if _as_status(current["status"]) == target:
            return current
        return self.transition(
            job_id,
            target,
            error_type=error_type,
            error_detail=error_detail,
        )

    def resume_from_checkpoint(self, job_id: str) -> dict[str, Any]:
        """把可恢复的失败任务重新置为 running。

        普通 ``transition`` 严格禁止终态迁移；只有已经保留 checkpoint 的
        workflow 恢复入口可以重开 failed job，避免 API 绕过状态机。
        """
        current = self.get_required(job_id)
        status = _as_status(current["status"])
        if status == JobStatus.FAILED:
            with self._db.transaction():
                self._db.execute(
                    """
                    UPDATE jobs
                    SET status = ?, error_type = NULL, error_detail = NULL,
                        progress_note = ?, updated_at = ?, finished_at = NULL
                    WHERE job_id = ?
                    """,
                    (JobStatus.RUNNING.value, "正在从检查点恢复工作流", _now(), job_id),
                )
                event = self._make_event(
                    job_id,
                    JobEventType.STATUS_CHANGED,
                    status=JobStatus.RUNNING,
                    progress_note="正在从检查点恢复工作流",
                    payload={"from_status": JobStatus.FAILED.value},
                )
            self._publish(event)
            return self.get_required(job_id)
        if status in {JobStatus.PAUSED, JobStatus.AWAITING_USER}:
            return self.transition(
                job_id, JobStatus.RUNNING, progress_note="正在从检查点恢复工作流"
            )
        if status == JobStatus.RUNNING:
            return current
        raise JobTerminalError(status.value)

    def cancel(self, job_id: str, *, reason: str | None = None) -> dict[str, Any]:
        current = self.get_required(job_id)
        status = _as_status(current["status"])
        if status == JobStatus.CANCELLED:
            return current
        if status.terminal:
            raise JobTerminalError(status.value)
        return self.transition(
            job_id,
            JobStatus.CANCELLED,
            error_type="cancelled_by_user",
            error_detail=reason or "用户取消任务",
        )

    def _make_event(
        self,
        job_id: str,
        event_type: JobEventType,
        *,
        status: JobStatus | None = None,
        node_name: str | None = None,
        progress_note: str | None = None,
        tokens_delta: int | None = None,
        cost_delta: float | None = None,
        error_type: str | None = None,
        error_detail: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> JobEvent:
        sequence = self._sequence.get(job_id, 0) + 1
        self._sequence[job_id] = sequence
        return JobEvent(
            job_id=job_id,
            event_type=event_type,
            sequence=sequence,
            created_at=_now(),
            status=status,
            node_name=node_name,
            progress_note=progress_note,
            tokens_delta=tokens_delta,
            cost_delta=cost_delta,
            error_type=error_type,
            error_detail=error_detail,
            payload=payload or {},
        )

    def _publish(self, event: JobEvent | None) -> None:
        if event is not None and self._event_publisher is not None:
            self._event_publisher.publish(event)
