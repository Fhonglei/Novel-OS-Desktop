"""浏览器归档上传的短期暂存。

文件只写入运行数据的导出目录，使用随机编号，不接受客户端文件名作为路径。
这里不解压文件，也不写入作品数据；归档内容继续交给原有校验服务处理。
"""

from __future__ import annotations

import os
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

from schemas.project_archive import ArchiveSecurityError, ArchiveValidationError

UPLOAD_TTL_SECONDS = 24 * 60 * 60
_UPLOAD_ID = re.compile(r"\A[0-9a-f]{32}\Z")
_OWNED_FILE = re.compile(r"\Anovel-os-upload-[0-9a-f]{32}\.(?:zip|partial)\Z")


class ProjectArchiveUploads:
    def __init__(self, exports_dir: Path) -> None:
        exports = exports_dir.resolve()
        self.directory = (exports / ".imports").resolve()
        try:
            self.directory.relative_to(exports)
        except ValueError as exc:
            raise ArchiveSecurityError("归档暂存目录指向了运行数据目录之外，无法上传。") from exc
        self.directory.mkdir(parents=True, exist_ok=True)

    def _path(self, upload_id: str, suffix: str = "zip") -> Path:
        if _UPLOAD_ID.fullmatch(upload_id) is None:
            raise ArchiveSecurityError("归档暂存编号无效，请重新选择文件并校验。")
        path = self.directory / f"novel-os-upload-{upload_id}.{suffix}"
        try:
            path.resolve().relative_to(self.directory)
        except ValueError as exc:
            raise ArchiveSecurityError("归档暂存文件位置无效，请重新选择文件并校验。") from exc
        if path.is_symlink():
            raise ArchiveSecurityError("归档暂存文件不能是链接，请重新选择文件并校验。")
        return path

    def begin(self) -> tuple[str, Path]:
        self.cleanup_expired()
        upload_id = secrets.token_hex(16)
        return upload_id, self._path(upload_id, "partial")

    def publish(self, upload_id: str) -> Path:
        path = self._path(upload_id)
        os.replace(self._path(upload_id, "partial"), path)
        return path

    def resolve(self, upload_id: str) -> Path:
        path = self._path(upload_id)
        if not path.is_file() or time.time() - path.stat().st_mtime > UPLOAD_TTL_SECONDS:
            raise ArchiveValidationError("归档暂存已过期或不存在，请重新选择文件并校验。")
        return path

    def expires_at(self, upload_id: str) -> str:
        path = self.resolve(upload_id)
        return datetime.fromtimestamp(path.stat().st_mtime + UPLOAD_TTL_SECONDS, timezone.utc).isoformat()

    def discard(self, upload_id: str) -> None:
        for suffix in ("partial", "zip"):
            path = self._path(upload_id, suffix)
            try:
                path.unlink(missing_ok=True)
            except OSError:
                # 清理失败留待过期清理，不能把已经完成的导入显示成失败。
                continue

    def cleanup_expired(self) -> None:
        """只清理由本服务生成且超过一天的暂存，不整理用户的导出文件。"""
        deadline = time.time() - UPLOAD_TTL_SECONDS
        for path in self.directory.iterdir():
            if _OWNED_FILE.fullmatch(path.name) is None or path.is_symlink():
                continue
            try:
                path.resolve().relative_to(self.directory)
                if path.is_file() and path.stat().st_mtime < deadline:
                    path.unlink(missing_ok=True)
            except (OSError, ValueError):
                # 正在被其它请求处理的暂存留待下次清理，不影响本次上传。
                continue
