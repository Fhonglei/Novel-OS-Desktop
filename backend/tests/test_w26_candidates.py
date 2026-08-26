"""W26 候选投影、取消和 Canon 边界的最小行为测试。"""

from __future__ import annotations

from pathlib import Path

from database.job_store import JobStore
from database.migrations.runner import init_database
from database.repositories import ContextPacketRepository, JobRepository
from schemas.jobs import JobType
from services.job_execution import CancellationRegistry
from services.jobs_service import JobsService


def _service(tmp_path: Path):
    from tests.conftest_db import make_project

    db = init_database(tmp_path / "w26_candidates.db")
    project_id = make_project(db)
    store = JobStore(db)
    job = store.create(project_id=project_id, job_type=JobType.CHAPTER_GENERATE.value)
    service = JobsService(
        job_store=store,
        job_repo=JobRepository(db),
        context_repo=ContextPacketRepository(db),
        cancellation=CancellationRegistry(),
    )
    return db, job, service


def test_no_checkpoint_candidates_returns_empty_projection(tmp_path):
    db, job, service = _service(tmp_path)
    try:
        assert service.candidates(job["job_id"]) == []
    finally:
        db.close()


def test_unknown_job_is_not_silently_treated_as_empty(tmp_path):
    db, _job, service = _service(tmp_path)
    try:
        from database.job_store import JobNotFoundError
        try:
            service.candidates("missing-job")
        except JobNotFoundError as exc:
            assert "任务不存在" in str(exc)
        else:
            raise AssertionError("missing job must raise JobNotFoundError")
    finally:
        db.close()
