"""Phase 11 项目归档与还原点 API。

## 导出件怎么到用户手里

`POST /projects/{id}/export` 把 ZIP 写进 `exports_dir` 并返回它的绝对路径。
桌面模式下这就够了——用户去资源管理器打开那个路径即可。

浏览器模式下路径点不开，所以另有 `GET /exports/{archive_id}/download`
把同一个文件带 `Content-Disposition` 端出去。它**按 archive_id 反查文件名**，
不接收任何来自客户端的路径：拼接客户端给的字符串去读盘，就是在这台
放着全部书稿与加密密钥的机器上开一个任意文件读取口子。
"""

from __future__ import annotations

import re
from pathlib import Path

import anyio
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, model_validator

from database.connection import Database
from schemas.project_archive import ArchivePreviewChangedError, ArchiveSecurityError, ArchiveValidationError
from services.backup_service import BackupError, BackupService
from services.project_archive_service import MAX_ARCHIVE_BYTES, ProjectArchiveService
from services.project_archive_uploads import ProjectArchiveUploads
from utils.paths import RuntimePaths


class ImportArchiveRequest(BaseModel):
    archive_path: str | None = Field(default=None, min_length=1)
    upload_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    content_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    title: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def validate_source(self) -> ImportArchiveRequest:
        if (self.archive_path is None) == (self.upload_id is None):
            raise ValueError("请选择一个归档文件，或填写一条本机导出路径。")
        return self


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


def _import_path(payload: ImportArchiveRequest, paths: RuntimePaths) -> Path:
    if payload.upload_id is not None:
        return ProjectArchiveUploads(paths.exports_dir).resolve(payload.upload_id)
    return _archive_path(payload.archive_path or "", paths)


#: `archive_id` 是 `new_id()` 的产物：uuid4 的 32 位十六进制串，无连字符。
#: 下载路由只接受这个形状，别的一概拒绝。
#:
#: 为什么要在拼路径**之前**先卡格式：`archive_id` 会被拼进 glob 模式。
#: 不卡的话，`..`、`/`、`*`、`?` 都能进去，glob 就成了一个可以往上翻目录、
#: 或者用通配符去枚举 `exports_dir` 之外文件的工具。先用白名单字符集判掉，
#: 后面那层 `relative_to` 就只是第二道保险，而不是唯一一道。
_ARCHIVE_ID_RE = re.compile(r"\A[0-9a-f]{32}\Z")


def _exported_archive(archive_id: str, paths: RuntimePaths) -> Path:
    """按 archive_id 在导出目录里反查那个 ZIP。

    **刻意不接收客户端给的路径。** 导入接口收路径是因为用户要指定一个自己
    放好的文件，那里靠 `_archive_path()` 的 `relative_to` 兜住；下载接口没有
    这个需要——要下的文件是本应用刚写出来的，用 id 反查就够。少一个能从
    外部注入的路径入参，就少一类路径穿越的可能。

    文件名形如 `<项目名>-<archive_id[:8]>.novel-os-export.zip`
    （见 `ProjectArchiveService.export_project`），项目名部分不可预测，
    所以按后 8 位前缀 glob，而不是直接拼出完整文件名。
    """
    if _ARCHIVE_ID_RE.match(archive_id) is None:
        raise HTTPException(400, detail={
            "error": "invalid_archive_id",
            "message": "导出编号格式不对。它应当是导出成功时返回的那一串 32 位十六进制编号。",
        })

    exports = paths.exports_dir.resolve()
    matches = sorted(exports.glob(f"*-{archive_id[:8]}.novel-os-export.zip"))

    if not matches:
        raise HTTPException(404, detail={
            "error": "archive_not_found",
            "message": (
                "找不到这个导出件。它可能已经被手动删除或移走了——"
                "导出目录在本机上是可以随意整理的。重新导出一次即可。"
            ),
        })
    if len(matches) > 1:
        # 8 位前缀理论上会撞（16^8 ≈ 43 亿里的生日问题）。撞了就报错而不是
        # 挑一个：挑错了用户拿到的是**另一个项目**的全部数据，而文件名看起来
        # 又像是对的，几乎不可能被发现。
        raise HTTPException(409, detail={
            "error": "ambiguous_archive_id",
            "message": (
                "导出目录里有多个文件匹配这个编号，无法确定要下载哪一个。"
                "请直接到导出目录按文件名取，或删掉多余的旧导出件后重新导出。"
            ),
        })

    resolved = matches[0].resolve()
    # 第二道保险：glob 的结果理论上不会跑出 exports 之外，但符号链接会。
    # 有人在导出目录里放一个指向别处的链接，glob 照样会匹配到它。
    try:
        resolved.relative_to(exports)
    except ValueError as exc:
        raise HTTPException(400, detail={
            "error": "invalid_archive_path",
            "message": "这个导出件指向了导出目录之外的位置，出于安全考虑不予下载。",
        }) from exc
    return resolved


def build_project_archive_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["project-archive"])

    @router.post("/projects/{project_id}/export")
    def export_project(request: Request, project_id: str) -> dict:
        service = ProjectArchiveService(_db(request))
        try:
            return service.export_project(project_id, _paths(request).exports_dir).model_dump()
        except ArchiveValidationError as exc:
            raise HTTPException(404, detail={"error": "export_failed", "message": str(exc)}) from exc

    @router.get("/exports/{archive_id}/download")
    def download_export(request: Request, archive_id: str) -> FileResponse:
        """把导出件作为文件下载下来。

        ## 为什么需要它

        导出接口只返回一个磁盘路径。桌面模式下够用（去资源管理器打开），
        浏览器模式下点不开——页面拿到一个 `D:\\...` 字符串，用户还得自己
        去开文件管理器找。这个路由让「导出」在浏览器里真的一步到位。

        ## GET 而不是 POST

        纯读取、无副作用、可重复。这也让前端能直接用 `<a href>` 或
        `window.open` 拿文件，不必先 fetch 成 blob 再造一个临时 URL。

        ## 令牌怎么带

        它和其他路由一样过 `LaunchTokenMiddleware`（`PUBLIC_PATHS` 是空集，
        不为下载破例）。所以前端不能用裸 `<a href>`——那样浏览器不会带自定义
        请求头，会吃 401。前端走 fetch 带头拿 blob，见 `archiveClient.ts`。
        """
        path = _exported_archive(archive_id, _paths(request))
        return FileResponse(
            path,
            # ZIP 的标准类型。写 application/octet-stream 也能下载，但那样
            # 浏览器与解压工具都少一条类型线索。
            media_type="application/zip",
            # filename 让 Starlette 生成 `Content-Disposition: attachment`，
            # 浏览器于是下载而不是尝试在标签页里渲染。
            filename=path.name,
        )

    @router.post("/projects/import/upload")
    async def upload_project_archive(request: Request) -> dict:
        """流式暂存浏览器选择的 ZIP，校验成功后才签发暂存编号。

        请求体直接使用浏览器 File，避免把大型归档编码成 JSON，也避免
        multipart 的临时文件写入系统临时目录。上传本身不会创建作品。
        """
        media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type not in {"application/zip", "application/x-zip-compressed", "application/octet-stream"}:
            raise HTTPException(415, detail={"error": "archive_content_type", "message": "请选择 Novel OS 导出的 ZIP 归档文件。"})
        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > MAX_ARCHIVE_BYTES):
            raise HTTPException(413, detail={"error": "archive_too_large", "message": "归档文件不能超过 512 MB。"})
        uploads = None
        upload_id = None
        accepted = False
        try:
            uploads = ProjectArchiveUploads(_paths(request).exports_dir)
            upload_id, partial = uploads.begin()
            total = 0
            async with await anyio.open_file(partial, "xb") as destination:
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > MAX_ARCHIVE_BYTES:
                        raise HTTPException(413, detail={"error": "archive_too_large", "message": "归档文件不能超过 512 MB。"})
                    await destination.write(chunk)
            bundle = await run_in_threadpool(ProjectArchiveService(_db(request)).inspect_archive, partial)
            uploads.publish(upload_id)
            result = {
                "upload_id": upload_id,
                "bytes": total,
                "expires_at": uploads.expires_at(upload_id),
                "manifest": bundle.manifest.model_dump(),
                "message": "归档校验通过。请核对作品与内容，导入后将创建新作品。",
            }
            accepted = True
            return result
        except ArchiveSecurityError as exc:
            raise HTTPException(400, detail={"error": "archive_security_error", "message": str(exc)}) from exc
        except ArchiveValidationError as exc:
            raise HTTPException(422, detail={"error": "archive_validation_error", "message": str(exc)}) from exc
        except OSError as exc:
            raise HTTPException(507, detail={"error": "archive_upload_failed", "message": "归档暂存失败，请检查本机运行数据目录的可用空间后重试。"}) from exc
        finally:
            if not accepted and uploads is not None and upload_id is not None:
                uploads.discard(upload_id)

    @router.post("/projects/import/inspect")
    def inspect_project_archive(request: Request, payload: ImportArchiveRequest) -> dict:
        try:
            bundle = ProjectArchiveService(_db(request)).inspect_archive(_import_path(payload, _paths(request)))
            return {"manifest": bundle.manifest.model_dump(), "message": "导入包校验通过；导入时将创建新项目，不会覆盖既有项目。"}
        except ArchiveSecurityError as exc:
            raise HTTPException(400, detail={"error": "archive_security_error", "message": str(exc)}) from exc
        except ArchiveValidationError as exc:
            raise HTTPException(422, detail={"error": "archive_validation_error", "message": str(exc)}) from exc

    @router.post("/projects/import")
    def import_project_archive(request: Request, payload: ImportArchiveRequest) -> dict:
        try:
            paths = _paths(request)
            result = ProjectArchiveService(_db(request)).import_archive(
                _import_path(payload, paths), title=payload.title, expected_digest=payload.content_digest,
            ).model_dump()
            if payload.upload_id is not None:
                ProjectArchiveUploads(paths.exports_dir).discard(payload.upload_id)
            return result
        except ArchivePreviewChangedError as exc:
            raise HTTPException(409, detail={"error": "archive_preview_changed", "message": str(exc)}) from exc
        except ArchiveSecurityError as exc:
            raise HTTPException(400, detail={"error": "archive_security_error", "message": str(exc)}) from exc
        except ArchiveValidationError as exc:
            raise HTTPException(422, detail={"error": "archive_validation_error", "message": str(exc)}) from exc

    @router.post("/projects/{project_id}/backup")
    def create_restore_point(request: Request, project_id: str, payload: RestorePointRequest) -> dict:
        if _db(request).query_one("SELECT 1 FROM projects WHERE project_id = ?", (project_id,)) is None:
            raise HTTPException(404, detail={"error": "not_found", "message": "项目不存在，无法创建还原点。"})
        return BackupService(_db(request), _paths(request).backups_dir).create_restore_point(label=payload.label)

    @router.post("/backups")
    def create_workspace_restore_point(request: Request, payload: RestorePointRequest) -> dict:
        """没有当前作品时也能为整个工作台保留恢复前快照。"""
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
            executor = getattr(app.state, "job_executor", None)
            if executor is not None and callable(getattr(executor, "has_active_work", None)) and executor.has_active_work():
                raise HTTPException(409, detail={"error": "restore_busy", "message": "后台任务仍在执行，请先暂停并等待当前步骤结束后恢复。"})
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
                    failed_replacement = replacement
                    from database.migrations.runner import init_database
                    replacement = init_database(path)
                    from main import _rebind_runtime_services
                    _rebind_runtime_services(app, failed_replacement or old_db, replacement, _paths(request))
                    replacement.set_maintenance(False)

                def before_rollback() -> None:
                    before_close()
                    if replacement is not None:
                        replacement.close()
                    old_db.close()

                result = backup.restore_active_database(
                    backup_id,
                    active_path=old_db.path,
                    before_close=before_close,
                    after_replace=rebind,
                    after_rollback=rollback,
                    before_rollback=before_rollback,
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
