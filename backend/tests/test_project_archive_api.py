from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from database.state_manager import StateManager
from main import create_app
from utils.paths import RuntimePaths


def test_archive_endpoints_require_launch_token(temp_data_dir: Path):
    app = create_app("phase11-test-token", RuntimePaths.resolve(str(temp_data_dir)))
    with TestClient(app) as client:
        response = client.get("/api/backups")
        assert response.status_code == 401
        response = client.get("/api/backups", headers={"X-Novel-OS-Token": "wrong"})
        assert response.status_code == 403


def test_archive_endpoints_use_temp_runtime_directory(temp_data_dir: Path):
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app("phase11-test-token", paths)
    with TestClient(app) as client:
        response = client.get("/api/backups", headers={"X-Novel-OS-Token": "phase11-test-token"})
        assert response.status_code == 200
        assert response.json() == []
    assert paths.db_path.exists()
    assert paths.db_path.parent == temp_data_dir


def test_archive_and_restore_api_rebinds_application_services(temp_data_dir: Path):
    token = "phase11-test-token"
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(token, paths)
    headers = {"X-Novel-OS-Token": token}
    with TestClient(app) as client:
        created = client.post("/api/projects", headers=headers, json={"title": "恢复 API 验收"})
        assert created.status_code == 201
        project_id = created.json()["project_id"]

        exported = client.post(f"/api/projects/{project_id}/export", headers=headers)
        assert exported.status_code == 200
        archive_path = exported.json()["path"]
        inspected = client.post("/api/projects/import/inspect", headers=headers, json={"archive_path": archive_path})
        assert inspected.status_code == 200
        imported = client.post("/api/projects/import", headers=headers, json={"archive_path": archive_path, "title": "导入副本"})
        assert imported.status_code == 200
        assert imported.json()["project_id"] != project_id

        before_db = app.state.db
        before_store = app.state.job_store
        backup = client.post(f"/api/projects/{project_id}/backup", headers=headers, json={"label": "API 还原点"})
        assert backup.status_code == 200
        backup_id = backup.json()["backup_id"]
        assert client.post(f"/api/backups/{backup_id}/verify", headers=headers).status_code == 200

        StateManager(app.state.db).update_project(project_id, title="恢复前的变更")
        restored = client.post(f"/api/backups/{backup_id}/restore", headers=headers)
        assert restored.status_code == 200
        assert restored.json()["status"] == "completed"
        assert app.state.db is not before_db
        assert app.state.job_store is not before_store

        projects = client.get("/api/projects", headers=headers)
        assert projects.status_code == 200
        assert any(item["project_id"] == project_id and item["title"] == "恢复 API 验收" for item in projects.json())
        updated = client.put(f"/api/projects/{project_id}", headers=headers, json={"title": "恢复后的写入"})
        assert updated.status_code == 200
