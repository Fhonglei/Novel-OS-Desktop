"""Phase 11 项目归档与还原点 API。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from database.connection import Database
from schemas.project_archive import ArchiveSecurityError, ArchiveValidationError
from services.backup_service import BackupError, BackupService
from services.project_archive_service import ProjectArchiveService
from utils.paths import RuntimePaths


class ImportArchiveRequest(BaseModel):
    archive_path: str = Field(min_length=1)
    title: str | None = Field(default=None, max_length=200)


class RestorePointRequest(BaseModel):
    label: str = Field(default="手动还原点", min_length=1, max_length=100)


def _db(request: Request) -> Database:
    database = getattr(request.app.state, "db", None)
    if database is None:
        raise HTTPException(503, detail={"error": "database_not_ready", "message": "数据库尚未初始化，请稍后重试。"})
    return database


def _paths(request: Request) -> RuntimePaths:
    paths = getattr(request.app.state, "runtime_paths", None)
    if paths is None:
        raise HTTPException(503, detail={"error": "paths_not_ready", "message": "运行数据目录尚未初始化，请稍后重试。"})
    return paths


def _archive_path(raw: str, paths: RuntimePaths) -> Path:
    path = Path(raw).resolve()
    exports = paths.exports_dir.resolve()
    try:
        path.relative_to(exports)
    except ValueError as exc:
        raise HTTPException(400, detail={"error": "invalid_archive_path", "message": "导入文件必须位于本地导出目录。"}) from exc
    return path


def build_project_archive_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["project-archive"])

    @router.post("/projects/{project_id}/export")
    def export_project(request: Request, project_id: str) -> dict:
        service = ProjectArchiveService(_db(request))
        try:
            return service.export_project(project_id, _paths(request).exports_dir).model_dump()
        except ArchiveValidationError as exc:
            raise HTTPException(404, detail={"error": "export_failed", "message": str(exc)}) from exc

    @router.post("/projects/import/inspect")
    def inspect_project_archive(request: Request, payload: ImportArchiveRequest) -> dict:
        try:
            bundle = ProjectArchiveService(_db(request)).inspect_archive(_archive_path(payload.archive_path, _paths(request)))
            return {"manifest": bundle.manifest.model_dump(), "message": "导入包校验通过；导入时将创建新项目，不会覆盖既有项目。"}
        except ArchiveSecurityError as exc:
            raise HTTPException(400, detail={"error": "archive_security_error", "message": str(exc)}) from exc
        except ArchiveValidationError as exc:
            raise HTTPException(422, detail={"error": "archive_validation_error", "message": str(exc)}) from exc

    @router.post("/projects/import")
    def import_project_archive(request: Request, payload: ImportArchiveRequest) -> dict:
        try:
            return ProjectArchiveService(_db(request)).import_archive(
                _archive_path(payload.archive_path, _paths(request)), title=payload.title
            ).model_dump()
        except ArchiveSecurityError as exc:
            raise HTTPException(400, detail={"error": "archive_security_error", "message": str(exc)}) from exc
        except ArchiveValidationError as exc:
            raise HTTPException(422, detail={"error": "archive_validation_error", "message": str(exc)}) from exc

    @router.post("/projects/{project_id}/backup")
    def create_restore_point(request: Request, project_id: str, payload: RestorePointRequest) -> dict:
        if _db(request).query_one("SELECT 1 FROM projects WHERE project_id = ?", (project_id,)) is None:
            raise HTTPException(404, detail={"error": "not_found", "message": "项目不存在，无法创建还原点。"})
        return BackupService(_db(request), _paths(request).backups_dir).create_restore_point(label=payload.label)

    @router.post("/backups/{backup_id}/restore")
    def restore_backup(request: Request, backup_id: str) -> dict:
        """在应用生命周期内安全恢复全库还原点。"""
        database = _db(request)
        app = request.app
        lock = getattr(app.state, "restore_lock", None)
        if lock is None:
            raise HTTPException(503, detail={"error": "restore_unavailable", "message": "应用恢复服务尚未初始化。"})
        with lock:
            if database.maintenance:
                raise HTTPException(409, detail={"error": "restore_busy", "message": "数据库正在安全恢复，请稍后重试。"})
            database.set_maintenance(True)
            old_db = database
            replacement = None
            try:
                backup = getattr(app.state, "backup_service", BackupService(database, _paths(request).backups_dir))
                def before_close() -> None:
                    executor = getattr(app.state, "job_executor", None)
                    if executor is not None:
                        executor.shutdown()
                    event_bus = getattr(app.state, "job_event_bus", None)
                    if event_bus is not None:
                        event_bus.close()

                def rebind(path: Path) -> None:
                    nonlocal replacement
                    from database.migrations.runner import init_database
                    replacement = init_database(path)
                    from main import _rebind_runtime_services
                    _rebind_runtime_services(app, old_db, replacement, _paths(request))
                    replacement.set_maintenance(False)

                def rollback(path: Path) -> None:
                    nonlocal replacement
                    from database.migrations.runner import init_database
                    replacement = init_database(path)
                    from main import _rebind_runtime_services
                    _rebind_runtime_services(app, old_db, replacement, _paths(request))
                    replacement.set_maintenance(False)

                result = backup.restore_active_database(
                    backup_id,
                    active_path=old_db.path,
                    before_close=before_close,
                    after_replace=rebind,
                    after_rollback=rollback,
                )
                if replacement is not None:
                    app.state.db = replacement
                return {**result, "message": "还原点已恢复，应用服务已重新连接。"}
            except BackupError as exc:
                if replacement is None:
                    old_db.set_maintenance(False)
                raise HTTPException(422, detail={"error": "restore_failed", "message": str(exc)}) from exc
            finally:
                active = getattr(app.state, "db", None)
                if active is not None and not active.maintenance:
                    active.set_maintenance(False)

    @router.get("/backups")
    def list_restore_points(request: Request) -> list[dict]:
        return BackupService(_db(request), _paths(request).backups_dir).list_restore_points()

    @router.post("/backups/{backup_id}/verify")
    def verify_restore_point(request: Request, backup_id: str) -> dict:
        try:
            return BackupService(_db(request), _paths(request).backups_dir).verify_restore_point(backup_id)
        except BackupError as exc:
            raise HTTPException(422, detail={"error": "backup_invalid", "message": str(exc)}) from exc

    return router
