"""历史摘要可由作者逐章修复，不能重复收费或牵动其他后处理。"""
import pytest

from database.postcommit_store import PostcommitStore, PostcommitTaskStateError
from database.repositories.summary_evidence import SummaryEvidenceRepository
from database.state_manager import StateManager, utcnow_iso
from services.commit_service import CommitNotFoundError
from services.postcommit_service import PostcommitService
from services.summary_repair_service import SummaryRepairService
from tests.conftest_db import make_chapter, make_project, make_test_db, make_volume

SOURCE = "林烬猜测钥匙在师兄手里，但没有证据。"


@pytest.fixture
def novel(tmp_path):
    db = make_test_db(tmp_path)
    project = make_project(db)
    volume = make_volume(db, project)
    chapter = make_chapter(db, project, volume, number=1, content=SOURCE, status="committed")
    current = make_chapter(db, project, volume, number=2)
    db.execute("UPDATE chapters SET summary = ? WHERE chapter_id = ?", ("钥匙已经交给师兄。", chapter))
    try:
        yield db, project, chapter, current
    finally:
        db.close()


def test_health_is_read_only_paginated_and_rejects_other_project(novel):
    db, project, chapter, current = novel
    service = SummaryRepairService(db)
    page = service.list_health(project, before_chapter_id=current, limit=1)
    assert [(item.chapter_id, item.reason) for item in page.items] == [(chapter, "unverified_summary")]
    assert page.next_offset is None
    assert db.query_scalar("SELECT COUNT(*) FROM postcommit_tasks") == 0
    assert service.list_health(project, before_chapter_id=chapter).items == []
    other = make_project(db, title="另一个作品")
    with pytest.raises(CommitNotFoundError):
        service.list_health(other, before_chapter_id=current)


def test_imported_chapter_without_tasks_can_rebuild_once(novel):
    db, _, chapter, _ = novel
    calls = []
    def summarize(row):
        calls.append(row["chapter_id"])
        return {"summary": "林烬对钥匙归属有所猜测。", "evidence": [{"quote": SOURCE}]}
    worker = PostcommitService(db, summarizer=summarize)
    repair = SummaryRepairService(db)
    result = repair.rebuild(chapter, worker)
    assert result.status == "completed"
    assert calls == [chapter]
    assert SummaryEvidenceRepository(db).get(chapter).reason is None
    assert db.query_scalar("SELECT content FROM chapters WHERE chapter_id = ?", (chapter,)) == SOURCE
    assert [row["task_type"] for row in db.query_all("SELECT task_type FROM postcommit_tasks")] == ["summary"]
    assert repair.rebuild(chapter, worker).idempotent
    assert calls == [chapter]


def test_completed_legacy_summary_is_rebuilt_without_resetting_other_tasks(novel):
    db, _, chapter, _ = novel
    StateManager(db)._schedule_postcommit_tasks(chapter, utcnow_iso())
    db.execute("UPDATE postcommit_tasks SET status = 'completed', attempt_count = 1 WHERE chapter_id = ?", (chapter,))
    result = SummaryRepairService(db).rebuild(chapter, PostcommitService(db, summarizer=lambda row: {
        "summary": "林烬仅有猜测。", "evidence": [{"quote": SOURCE}]}))
    assert result.status == "completed"
    assert db.query_scalar("SELECT attempt_count FROM postcommit_tasks WHERE task_id = ?", (result.task_id,)) == 2
    assert db.query_scalar("SELECT COUNT(*) FROM postcommit_tasks WHERE task_type != 'summary' AND status = 'completed' AND attempt_count = 1") == 9


def test_failed_evidence_preserves_previous_summary_and_remains_retryable(novel):
    db, _, chapter, _ = novel
    worker = PostcommitService(db, summarizer=lambda row: {"summary": "师兄死了。", "evidence": [{"quote": "师兄死了。"}]})
    result = SummaryRepairService(db).rebuild(chapter, worker)
    assert result.status == "failed"
    assert db.query_scalar("SELECT summary FROM chapters WHERE chapter_id = ?", (chapter,)) == "钥匙已经交给师兄。"
    assert PostcommitStore(db).get(result.task_id)["status"] == "failed"


def test_running_summary_and_uncommitted_chapter_are_not_reset(novel):
    db, _, chapter, current = novel
    store = PostcommitStore(db)
    task = store.request_summary_rebuild(chapter)
    assert store.claim(task["task_id"])
    with pytest.raises(PostcommitTaskStateError, match="正在重建"):
        store.request_summary_rebuild(chapter)
    assert store.get(task["task_id"])["status"] == "running"
    with pytest.raises(PostcommitTaskStateError, match="先确认提交"):
        store.request_summary_rebuild(current)


def test_health_and_rebuild_api_use_existing_postcommit_worker(tmp_path):
    from fastapi.testclient import TestClient
    from main import create_app, generate_launch_token
    from utils.paths import RuntimePaths
    from utils.auth import TOKEN_HEADER
    token = generate_launch_token()
    app = create_app(launch_token=token, paths=RuntimePaths.resolve(str(tmp_path)))
    with TestClient(app, headers={TOKEN_HEADER: token}) as client:
        db = app.state.db
        project = make_project(db)
        volume = make_volume(db, project)
        chapter = make_chapter(db, project, volume, number=1, content=SOURCE, status="committed")
        current = make_chapter(db, project, volume, number=2)
        app.state.postcommit_service = PostcommitService(db, summarizer=lambda row: {
            "summary": "只是一项猜测。", "evidence": [{"quote": SOURCE}]})
        health = client.get(f"/api/projects/{project}/summary-health", params={"before_chapter_id": current})
        assert health.status_code == 200
        assert health.json()["items"][0]["reason"] == "no_data"
        assert client.post(f"/api/chapters/{chapter}/summary/rebuild").json()["status"] == "completed"
        assert client.post(f"/api/chapters/{chapter}/summary/rebuild").json()["idempotent"] is True
        assert client.post(f"/api/chapters/{current}/summary/rebuild").status_code == 409
        assert client.get(f"/api/projects/{project}/summary-health?limit=500").status_code == 422
