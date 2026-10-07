"""本地 SQLite 还原点服务。

还原点是完整数据库灾备，和可移植的项目 ZIP 归档是两条不同能力。此服务
不复制 secrets 目录、不写项目工作区，也不把恢复成功伪装为已验证。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from database.connection import Database
from database.state_manager import new_id


class BackupError(RuntimeError):
    pass


class BackupService:
    def __init__(self, db: Database, backups_dir: Path) -> None:
        self._db = db
        self._backups_dir = backups_dir

    def create_restore_point(self, *, label: str = "手动还原点") -> dict[str, str | int]:
        self._backups_dir.mkdir(parents=True, exist_ok=True)
        backup_id = new_id()
        created_at = datetime.now(timezone.utc).isoformat()
        stem = f"novel-os-{created_at[:10]}-{backup_id[:8]}"
        path = self._backups_dir / f"{stem}.db"
        self._db.backup_to(path)
        digest = self._sha256(path)
        metadata = {
            "backup_id": backup_id,
            "created_at": created_at,
            "label": label,
            "filename": path.name,
            "bytes": path.stat().st_size,
            "sha256": digest,
            "integrity_check": "ok",
        }
        metadata_path = path.with_suffix(".json")
        partial = metadata_path.with_suffix(".json.partial")
        partial.write_text(json.dumps(metadata, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        partial.replace(metadata_path)
        return metadata

    def list_restore_points(self) -> list[dict[str, str | int]]:
        points: list[dict[str, str | int]] = []
        for path in sorted(self._backups_dir.glob("*.json"), reverse=True):
            try:
                metadata = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(metadata, dict):
                    points.append(metadata)
            except (OSError, json.JSONDecodeError):
                continue
        return points

    def verify_restore_point(self, backup_id: str) -> dict[str, str | int]:
        for metadata in self.list_restore_points():
            if metadata.get("backup_id") != backup_id:
                continue
            path = self._backups_dir / str(metadata["filename"])
            if not path.is_file() or self._sha256(path) != metadata.get("sha256"):
                raise BackupError("还原点校验失败：文件不存在或摘要不匹配。")
            snapshot = Database(path)
            try:
                if snapshot.integrity_check() or snapshot.foreign_key_check():
                    raise BackupError("还原点校验失败：数据库完整性检查未通过。")
            finally:
                snapshot.close()
            return metadata
        raise BackupError("指定的还原点不存在。")

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()

    def restore_active_database(
        self,
        backup_id: str,
        *,
        active_path: Path | None = None,
        before_close: Callable[[], None] | None = None,
        after_replace: Callable[[Path], None] | None = None,
        after_rollback: Callable[[Path], None] | None = None,
        before_rollback: Callable[[], None] | None = None,
    ) -> dict[str, str | int]:
        """安全恢复活动数据库，绝不在活动文件上半写入。

        ``before_close`` 由应用生命周期负责停止执行器并关闭活动连接；
        ``after_replace`` 负责用新文件重新建立应用服务连接。两个回调都在
        原子替换边界附近执行，测试可注入异常验证保护备份回退。
        """
        target_meta = self.verify_restore_point(backup_id)
        active = Path(active_path or self._db.path).resolve()
        self._backups_dir.mkdir(parents=True, exist_ok=True)
        guard = self._backups_dir / f"restore-guard-{uuid.uuid4().hex}.db"
        temp = active.with_name(f".{active.name}.{uuid.uuid4().hex}.restore")
        replaced = False
        closing_started = False
        recovery_failed = False
        try:
            self._db.backup_to(guard)
            source = self._backups_dir / str(target_meta["filename"])
            snapshot = Database(source)
            try:
                if snapshot.integrity_check() or snapshot.foreign_key_check():
                    raise BackupError("还原点校验失败：完整性或外键检查未通过。")
                snapshot.backup_to(temp)
            finally:
                snapshot.close()
            staged = Database(temp)
            try:
                if staged.integrity_check() or staged.foreign_key_check():
                    raise BackupError("临时恢复数据库校验失败，未替换活动数据库。")
            finally:
                staged.close()
            closing_started = True
            if before_close is not None:
                before_close()
            self._db.close()
            os.replace(temp, active)
            replaced = True
            if after_replace is not None:
                after_replace(active)
            return {**target_meta, "status": "completed", "guard_filename": guard.name}
        except Exception as exc:
            if closing_started:
                try:
                    if before_rollback is not None:
                        before_rollback()
                    if replaced:
                        # 保护副本不能作为 replace 的源：重新接线也可能失败，
                        # 此时必须仍有一份独立、完整的恢复前数据库可供人工恢复。
                        shutil.copyfile(guard, temp)
                        os.replace(temp, active)
                    if after_rollback is not None:
                        after_rollback(active)
                except Exception as rollback_exc:
                    recovery_failed = True
                    raise BackupError(
                        f"恢复失败且保护备份回退失败：{rollback_exc}。"
                        f"恢复前数据库已保留在 {guard}，请保留此文件并重启后恢复。"
                    ) from exc
            raise BackupError(f"恢复失败，已保留活动数据库或回退保护备份：{exc}") from exc
        finally:
            temp.unlink(missing_ok=True)
            if not recovery_failed:
                guard.unlink(missing_ok=True)
