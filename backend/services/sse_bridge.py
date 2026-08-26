"""jobs SSE 的同步事件到异步生成器桥接。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from schemas.jobs import JobEvent
from services.job_event_bus import JobEventBus


def format_sse(event_name: str, payload: dict[str, Any]) -> str:
    return f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def stream_job_events(
    *,
    request: Any,
    job_id: str,
    snapshot: dict[str, Any],
    bus: JobEventBus,
    terminal: bool = False,
    heartbeat_seconds: float = 1.0,
) -> AsyncIterator[str]:
    """发快照、消费 live 事件，并在断线/终态时清理订阅。"""
    yield format_sse("snapshot", snapshot)
    if terminal:
        yield format_sse("done", {"job_id": job_id, "status": snapshot.get("status")})
        return

    token, queue = bus.subscribe(job_id)
    try:
        while True:
            if await request.is_disconnected():
                return
            try:
                event: JobEvent = await asyncio.wait_for(
                    queue.get(), timeout=heartbeat_seconds
                )
            except asyncio.TimeoutError:
                if await request.is_disconnected():
                    return
                yield ": heartbeat\n\n"
                continue
            yield format_sse(event.event_type.value, event.model_dump(mode="json"))
            if event.event_type.terminal:
                return
    finally:
        bus.unsubscribe(job_id, token)
