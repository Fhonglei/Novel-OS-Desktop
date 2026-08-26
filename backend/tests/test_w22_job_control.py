from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from database.connection import Database
from database.job_store import (
    InvalidJobTransitionError,
    JobStore,
    JobTerminalError,
)
from schemas.jobs import JobStatus
from services.job_event_bus import JobEventBus
from tests.conftest_db import make_project, make_test_db


@pytest.fixture
def db(tmp_path: Path) -> Database:
    value = make_test_db(tmp_path)
    yield value
    value.close()


def test_job_store_state_machine_and_terminal(db: Database) -> None:
    project_id = make_project(db)
    store = JobStore(db)
    job = store.create(project_id=project_id, job_type="chapter_generate")
    store.transition(job["job_id"], JobStatus.RUNNING)
    store.transition(job["job_id"], JobStatus.AWAITING_USER)
    store.transition(job["job_id"], JobStatus.RUNNING)
    store.finish(job["job_id"])
    assert store.get_required(job["job_id"])["finished_at"]
    assert store.finish(job["job_id"])["status"] == "completed"
    with pytest.raises(JobTerminalError):
        store.cancel(job["job_id"])


def test_illegal_transition_has_chinese_statuses(db: Database) -> None:
    project_id = make_project(db)
    store = JobStore(db)
    job = store.create(project_id=project_id, job_type="chapter_generate")
    with pytest.raises(InvalidJobTransitionError, match="pending.*completed"):
        store.transition(job["job_id"], JobStatus.COMPLETED)


def test_usage_sql_accumulates_concurrently(db: Database) -> None:
    project_id = make_project(db)
    store = JobStore(db)
    job = store.create(project_id=project_id, job_type="chapter_generate")
    store.transition(job["job_id"], JobStatus.RUNNING)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: store.add_usage(job["job_id"], tokens_delta=1), range(20)))
    assert store.get_required(job["job_id"])["tokens_used"] == 20


def test_event_bus_multiple_subscribers_and_terminal_latch() -> None:
    import asyncio

    async def run() -> None:
        bus = JobEventBus(capacity=2)
        t1, q1 = bus.subscribe("j")
        t2, q2 = bus.subscribe("j")
        from schemas.jobs import JobEvent, JobEventType

        for i in range(5):
            bus.publish(JobEvent(job_id="j", event_type=JobEventType.PROGRESS, sequence=i, created_at="now"))
        terminal = JobEvent(job_id="j", event_type=JobEventType.COMPLETED, sequence=9, created_at="now")
        bus.publish(terminal)
        assert (await q1.get()).event_type == JobEventType.PROGRESS
        assert (await q2.get()).event_type == JobEventType.PROGRESS
        assert (await q1.get()).event_type == JobEventType.COMPLETED
        assert (await q2.get()).event_type == JobEventType.COMPLETED
        bus.unsubscribe("j", t1)
        bus.unsubscribe("j", t2)
        assert bus.subscriber_count("j") == 0

    asyncio.run(run())
