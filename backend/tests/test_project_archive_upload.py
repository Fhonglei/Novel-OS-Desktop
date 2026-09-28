"""浏览器归档导入边界：预检不写作品、版本一致、失败清理与全库快照。"""
from __future__ import annotations

import io
import os
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from database.state_manager import StateManager
from main import create_app
from services.project_archive_uploads import ProjectArchiveUploads, UPLOAD_TTL_SECONDS
from tests.conftest_db import make_chapter, make_project, make_volume
from utils.paths import RuntimePaths


@pytest.fixture
def archive_session(temp_data_dir: Path):
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app("archive-browser-test", paths)
    headers = {"X-Novel-OS-Token": "archive-browser-test"}
    with TestClient(app) as client:
        project_id = make_project(app.state.db, title="浏览器归档原作")
        volume_id = make_volume(app.state.db, project_id)
        chapter_id = make_chapter(app.state.db, project_id, volume_id, content="原作正文不可被覆盖。", status="planned")
        StateManager(app.state.db).save_chapter_content(chapter_id, "原作正文不可被覆盖。", source="user")
        exported = client.post(f"/api/projects/{project_id}/export", headers=headers).json()
        yield client, app, paths, headers, project_id, chapter_id, exported


def upload_archive(client: TestClient, headers: dict, exported: dict):
    return client.post(
        "/api/projects/import/upload",
        headers={**headers, "Content-Type": "application/zip"},
        content=Path(exported["path"]).read_bytes(),
    )


def test_upload_previews_without_creating_project_or_accepting_client_path(archive_session):
    client, app, paths, headers, _project_id, _chapter_id, exported = archive_session
    response = upload_archive(client, headers, exported)
    assert response.status_code == 200
    body = response.json()
    assert body["manifest"]["project_title"] == "浏览器归档原作"
    assert body["manifest"]["table_counts"]["chapters"] == 1
    assert app.state.db.query_scalar("SELECT COUNT(*) FROM projects") == 1
    assert "path" not in body and "archive_path" not in body
    staged = ProjectArchiveUploads(paths.exports_dir).resolve(body["upload_id"])
    assert staged.parent == paths.exports_dir / ".imports"
    assert staged.stat().st_size == body["bytes"]
    assert list(staged.parent.glob("*.partial")) == []


def test_uploaded_archive_imports_new_project_and_preserves_original(archive_session):
    client, app, paths, headers, original_project, chapter_id, exported = archive_session
    uploaded = upload_archive(client, headers, exported).json()
    response = client.post("/api/projects/import", headers=headers, json={
        "upload_id": uploaded["upload_id"], "content_digest": uploaded["manifest"]["content_digest"],
        "title": "浏览器导入副本",
    })
    assert response.status_code == 200
    result = response.json()
    assert result["project_id"] != original_project
    assert result["title"] == "浏览器导入副本"
    assert app.state.db.query_scalar("SELECT content FROM chapters WHERE chapter_id = ?", (chapter_id,)) == "原作正文不可被覆盖。"
    assert app.state.db.query_scalar("SELECT content FROM chapters WHERE project_id = ?", (result["project_id"],)) == "原作正文不可被覆盖。"
    assert app.state.db.query_scalar("SELECT COUNT(*) FROM projects") == 2
    assert list((paths.exports_dir / ".imports").glob("*.zip")) == []
    assert Path(exported["path"]).is_file()


def test_import_rechecks_preview_digest_and_keeps_upload_for_retry(archive_session):
    client, app, paths, headers, _project_id, _chapter_id, exported = archive_session
    uploaded = upload_archive(client, headers, exported).json()
    response = client.post("/api/projects/import", headers=headers, json={
        "upload_id": uploaded["upload_id"], "content_digest": "0" * 64,
    })
    assert response.status_code == 409
    assert response.json()["detail"]["error"] == "archive_preview_changed"
    assert app.state.db.query_scalar("SELECT COUNT(*) FROM projects") == 1
    assert ProjectArchiveUploads(paths.exports_dir).resolve(uploaded["upload_id"]).is_file()
    response = client.post("/api/projects/import", headers=headers, json={
        "upload_id": uploaded["upload_id"], "content_digest": uploaded["manifest"]["content_digest"],
    })
    assert response.status_code == 200


def test_invalid_zip_is_reported_and_partial_upload_is_removed(archive_session):
    client, app, paths, headers, *_rest = archive_session
    response = client.post("/api/projects/import/upload", headers={**headers, "Content-Type": "application/zip"}, content=b"invalid archive")
    assert response.status_code == 422
    assert "不是有效的 ZIP" in response.json()["detail"]["message"]
    assert list((paths.exports_dir / ".imports").iterdir()) == []
    assert app.state.db.query_scalar("SELECT COUNT(*) FROM projects") == 1


def test_uploaded_zip_reuses_path_traversal_validation(archive_session):
    client, app, paths, headers, *_rest = archive_session
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        archive.writestr("../outside.txt", "不能写出暂存目录")
    response = client.post("/api/projects/import/upload", headers={**headers, "Content-Type": "application/zip"}, content=content.getvalue())
    assert response.status_code == 400
    assert response.json()["detail"]["error"] == "archive_security_error"
    assert not (paths.exports_dir / "outside.txt").exists()
    assert list((paths.exports_dir / ".imports").iterdir()) == []
    assert app.state.db.query_scalar("SELECT COUNT(*) FROM projects") == 1


def test_upload_size_is_checked_during_stream_without_content_length(archive_session, monkeypatch):
    import api.project_archive_router as archive_router

    client, _app, paths, headers, *_rest = archive_session
    monkeypatch.setattr(archive_router, "MAX_ARCHIVE_BYTES", 64)
    response = client.post("/api/projects/import/upload", headers={**headers, "Content-Type": "application/zip"}, content=iter([b"a" * 40, b"b" * 40]))
    assert response.status_code == 413
    assert list((paths.exports_dir / ".imports").iterdir()) == []


def test_upload_requires_launch_token_before_writing_a_file(archive_session):
    client, _app, paths, _headers, *_rest = archive_session
    response = client.post("/api/projects/import/upload", headers={"Content-Type": "application/zip"}, content=b"no token")
    assert response.status_code == 401
    assert not (paths.exports_dir / ".imports").exists()


def test_upload_handle_cannot_be_a_path_or_override_legacy_path(archive_session):
    client, app, _paths, headers, _project_id, _chapter_id, exported = archive_session
    for payload in (
        {"upload_id": "../../novel_os.db"},
        {"upload_id": "a" * 32, "archive_path": exported["path"]},
        {},
    ):
        assert client.post("/api/projects/import", headers=headers, json=payload).status_code == 422
    assert app.state.db.query_scalar("SELECT COUNT(*) FROM projects") == 1


def test_expired_upload_requires_reselection_and_cleanup_preserves_exports(archive_session):
    client, app, paths, headers, _project_id, _chapter_id, exported = archive_session
    uploaded = upload_archive(client, headers, exported).json()
    uploads = ProjectArchiveUploads(paths.exports_dir)
    staged = uploads.resolve(uploaded["upload_id"])
    past = time.time() - UPLOAD_TTL_SECONDS - 10
    os.utime(staged, (past, past))
    response = client.post("/api/projects/import", headers=headers, json={"upload_id": uploaded["upload_id"]})
    assert response.status_code == 422
    assert "过期" in response.json()["detail"]["message"]
    uploads.cleanup_expired()
    assert not staged.exists()
    assert Path(exported["path"]).is_file()
    assert app.state.db.query_scalar("SELECT COUNT(*) FROM projects") == 1


def test_workspace_restore_point_can_be_created_without_selected_project(temp_data_dir: Path):
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app("archive-global-test", paths)
    with TestClient(app) as client:
        response = client.post("/api/backups", headers={"X-Novel-OS-Token": "archive-global-test"}, json={"label": "空工作台恢复前备份"})
        assert response.status_code == 200
        assert response.json()["integrity_check"] == "ok"
        assert list(paths.backups_dir.glob("*.db"))
