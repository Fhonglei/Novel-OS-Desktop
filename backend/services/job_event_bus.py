"""进程内 jobs 事件总线。

执行侧同步发布，SSE 侧异步消费；事件不持久化，持久事实仍由 jobs/checkpoints 承担。
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections import deque
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from schemas.jobs import JobEvent


@dataclass
class _Subscription:
    token: str
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue[JobEvent]
    pending: deque[JobEvent]


class JobEventBus:
    """按 job 广播事件，每个消费者拥有独立的有界队列。"""

    CAPACITY = 128

    def __init__(self, *, capacity: int = CAPACITY) -> None:
        if capacity < 2:
            raise ValueError("事件队列容量必须至少为 2")
        self.capacity = capacity
        self._lock = threading.RLock()
        self._subscriptions: dict[str, dict[str, _Subscription]] = {}
        self._terminals: dict[str, JobEvent] = {}
        self._observers: list[Any] = []

    def add_observer(self, observer) -> None:
        """后台助手复用现有事件总线，在实际状态变化后核对持久依赖。"""
        with self._lock:
            self._observers.append(observer)

    def subscribe(
        self,
        job_id: str,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> tuple[str, asyncio.Queue[JobEvent]]:
        event_loop = loop or asyncio.get_running_loop()
        token = uuid4().hex
        queue: asyncio.Queue[JobEvent] = asyncio.Queue(maxsize=self.capacity)
        subscription = _Subscription(token, event_loop, queue, deque())
        with self._lock:
            self._subscriptions.setdefault(job_id, {})[token] = subscription
            terminal = self._terminals.get(job_id)
        if terminal is not None:
            self._schedule_put(subscription, terminal)
        return token, queue

    def unsubscribe(self, job_id: str, token: str) -> None:
        with self._lock:
            subscribers = self._subscriptions.get(job_id)
            if subscribers is None:
                return
            subscribers.pop(token, None)
            if not subscribers:
                self._subscriptions.pop(job_id, None)
                if job_id in self._terminals:
                    self._terminals.pop(job_id, None)

    def publish(self, event: JobEvent) -> None:
        with self._lock:
            observers = list(self._observers)
            subscribers = list(self._subscriptions.get(event.job_id, {}).values())
            if event.event_type.terminal and subscribers:
                # 终态单独保留：慢消费者的中间进度被丢弃也不能丢终态。
                self._terminals[event.job_id] = event
        for subscription in subscribers:
            self._schedule_put(subscription, event)
        for observer in observers:
            try:
                observer(event)
            except Exception:
                logging.getLogger(__name__).exception("任务事件观察者失败；任务事实已保留")

    def _schedule_put(self, subscription: _Subscription, event: JobEvent) -> None:
        def deliver() -> None:
            try:
                if subscription.queue.full():
                    # 中间进度是可重建的快照，丢弃最旧一条以避免阻塞执行线程。
                    # 终态事件有独立 latch，永不因该策略丢失。
                    if not event.event_type.terminal:
                        try:
                            subscription.queue.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    else:
                        while subscription.queue.full():
                            try:
                                subscription.queue.get_nowait()
                            except asyncio.QueueEmpty:
                                break
                subscription.queue.put_nowait(event)
            except (asyncio.QueueFull, RuntimeError):
                # 事件循环已关闭或消费者已断线，发布方不应被拖住。
                return

        try:
            subscription.loop.call_soon_threadsafe(deliver)
        except RuntimeError:
            return

    def subscriber_count(self, job_id: str) -> int:
        with self._lock:
            return len(self._subscriptions.get(job_id, {}))

    def has_job_resources(self, job_id: str) -> bool:
        with self._lock:
            return job_id in self._subscriptions or job_id in self._terminals

    def close_job(self, job_id: str) -> None:
        with self._lock:
            self._subscriptions.pop(job_id, None)
            self._terminals.pop(job_id, None)

    def close(self) -> None:
        with self._lock:
            self._observers.clear()
            self._subscriptions.clear()
            self._terminals.clear()
