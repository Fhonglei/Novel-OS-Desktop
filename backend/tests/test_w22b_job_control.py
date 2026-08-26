from __future__ import annotations

import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from database.connection import Database
from database.job_store import InvalidJobTransitionError, JobStore, JobTerminalError
from schemas.jobs import JobEvent, JobEventType, JobStatus
from services.job_event_bus import JobEventBus
from services.job_execution import CancellationRegistry, JobCancellationRequested
from tests.conftest_db import make_project, make_test_db


@pytest.fixture
def db(tmp_path: Path) -> Database:
    value = make_test_db(tmp_path)
    yield value
    value.close()


def _job(store: JobStore, db: Database, *, status: JobStatus = JobStatus.PENDING) -> dict:
    job = store.create(project_id=make_project(db), job_type="chapter_generate")
    if status != JobStatus.PENDING:
        store.transition(job["job_id"], JobStatus.RUNNING)
    if status not in (JobStatus.PENDING, JobStatus.RUNNING):
        store.transition(job["job_id"], status)
    return store.get_required(job["job_id"])


@pytest.mark.parametrize(
    ("source", "target"),
    [
        (JobStatus.PENDING, JobStatus.RUNNING),
        (JobStatus.PENDING, JobStatus.CANCELLED),
        (JobStatus.RUNNING, JobStatus.PAUSED),
        (JobStatus.RUNNING, JobStatus.AWAITING_USER),
        (JobStatus.RUNNING, JobStatus.COMPLETED),
        (JobStatus.RUNNING, JobStatus.FAILED),
        (JobStatus.RUNNING, JobStatus.CANCELLED),
        (JobStatus.PAUSED, JobStatus.RUNNING),
        (JobStatus.PAUSED, JobStatus.CANCELLED),
        (JobStatus.AWAITING_USER, JobStatus.RUNNING),
        (JobStatus.AWAITING_USER, JobStatus.CANCELLED),
    ],
)
def test_job_store_every_legal_transition(db: Database, source: JobStatus, target: JobStatus) -> None:
    store = JobStore(db)
    job = _job(store, db, status=source)
    assert store.transition(job["job_id"], target)["status"] == target.value


@pytest.mark.parametrize("source", list(JobStatus))
def test_job_store_illegal_transition_has_chinese_domain_error(
    db: Database, source: JobStatus
) -> None:
    store = JobStore(db)
    job = _job(store, db, status=source)
    target = JobStatus.PENDING
    if source == JobStatus.PENDING:
        target = JobStatus.COMPLETED
    with pytest.raises((InvalidJobTransitionError, JobTerminalError), match="任务"):
        store.transition(job["job_id"], target)


def test_terminal_jobs_cannot_migrate_out(db: Database) -> None:
    store = JobStore(db)
    for terminal in (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED):
        job = _job(store, db, status=JobStatus.RUNNING)
        store.finish(job["job_id"], status=terminal)
        with pytest.raises(InvalidJobTransitionError, match="任务状态"):
            store.transition(job["job_id"], JobStatus.RUNNING)


def test_thread_id_unique_and_generated_ids_are_unique(db: Database) -> None:
    store = JobStore(db)
    project = make_project(db)
    first = store.create(project_id=project, job_type="chapter_generate", thread_id="same-thread")
    second = store.create(project_id=project, job_type="chapter_generate")
    assert first["thread_id"] != second["thread_id"]
    with pytest.raises(sqlite3.IntegrityError):
        store.create(project_id=project, job_type="chapter_generate", thread_id="same-thread")


def test_usage_tokens_cost_and_revision_accumulate_concurrently(db: Database) -> None:
    store = JobStore(db)
    job = _job(store, db)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: store.add_usage(job["job_id"], tokens_delta=2, cost_delta=0.25, revision_delta=1), range(40)))
    row = store.get_required(job["job_id"])
    assert row["tokens_used"] == 80
    assert row["cost_used"] == pytest.approx(10.0)
    assert row["revision_round"] == 40


def _event(job_id: str, event_type: JobEventType, sequence: int) -> JobEvent:
    return JobEvent(job_id=job_id, event_type=event_type, sequence=sequence, created_at="now")


def test_event_bus_all_subscribers_receive_all_events() -> None:
    async def run() -> None:
        bus = JobEventBus(capacity=8)
        subscriptions = [bus.subscribe("job") for _ in range(3)]
        events = [_event("job", JobEventType.PROGRESS, 1), _event("job", JobEventType.COMPLETED, 2)]
        for event in events:
            bus.publish(event)
        for _, queue in subscriptions:
            assert [await queue.get(), await queue.get()] == events
        for token, _ in subscriptions:
            bus.unsubscribe("job", token)

    asyncio.run(run())


def test_event_bus_slow_consumer_drops_middle_but_delivers_terminal() -> None:
    async def run() -> None:
        bus = JobEventBus(capacity=2)
        token, queue = bus.subscribe("job")
        for sequence in range(10):
            bus.publish(_event("job", JobEventType.PROGRESS, sequence))
        bus.publish(_event("job", JobEventType.COMPLETED, 10))
        received = [await queue.get(), await queue.get()]
        assert received[-1].event_type is JobEventType.COMPLETED
        bus.unsubscribe("job", token)

    asyncio.run(run())


def test_event_bus_disconnect_cleans_registry_and_terminal_resources() -> None:
    async def run() -> None:
        bus = JobEventBus()
        token, _ = bus.subscribe("job")
        bus.unsubscribe("job", token)
        assert bus.subscriber_count("job") == 0
        bus.publish(_event("job", JobEventType.COMPLETED, 1))
        assert not bus.has_job_resources("job")

    asyncio.run(run())


def test_terminal_event_remains_deliverable_to_active_subscriber() -> None:
    async def run() -> None:
        bus = JobEventBus()
        token, queue = bus.subscribe("job")
        bus.publish(_event("job", JobEventType.COMPLETED, 1))
        assert (await queue.get()).event_type is JobEventType.COMPLETED
        assert bus.has_job_resources("job")
        bus.unsubscribe("job", token)
        assert not bus.has_job_resources("job")

    asyncio.run(run())


def test_cancellation_registry_stops_fake_nodes_at_boundary() -> None:
    registry = CancellationRegistry()
    executed: list[str] = []
    registry.register("job")
    registry.request("job", reason="用户取消")
    for node in ("node-a", "node-b", "node-c"):
        try:
            registry.check("job")
        except JobCancellationRequested:
            break
        executed.append(node)
    assert executed == []
    assert registry.is_cancelled("job")


def test_cancellation_pause_flag_round_trip() -> None:
    registry = CancellationRegistry()
    assert registry.request_pause("job")
    assert registry.is_paused("job")
    assert registry.clear_pause("job")
    assert not registry.is_paused("job")
