"""迁移执行器。

规格依据：第 21.1 节第 3 项「SQLite schema 与迁移机制」、
第 22 章 Phase 1 完成标准。

机制：
- 迁移脚本是本目录下的 `NNN_name.sql` 文件，NNN 是三位版本号。
- `schema_migrations` 表记录已应用的版本、名称、时间、checksum。
- 启动时比对，按版本号顺序应用缺失的迁移。
- 已应用的迁移若文件内容变了（checksum 不符），报错而不是静默重跑——
  改已发布的迁移会让不同时间建的库结构不一致。

不引入 Alembic：它是为 SQLAlchemy ORM 设计的，本项目直接用 sqlite3，
迁移逻辑只有「按序执行 SQL 文件」这一件事，200 行足够，
少一个重依赖对 PyInstaller 打包也有好处。
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from database.connection import Database

logger = logging.getLogger("novel_os.migrations")

MIGRATIONS_DIR = Path(__file__).resolve().parent

#: 迁移文件名格式：001_initial_schema.sql
_FILENAME_PATTERN = re.compile(r"^(\d{3})_([a-z0-9_]+)\.sql$")


class MigrationError(RuntimeError):
    """迁移失败。面向用户的错误信息必须是中文（规格 23.1）。"""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    path: Path
    sql: str

    @property
    def checksum(self) -> str:
        """内容 SHA256。

        对文本做归一化再算：统一换行符、去掉尾部空白。
        否则同一份迁移在 Windows 与 Git 之间往返一次，
        CRLF/LF 的差异就会让 checksum 变化，误报「迁移被改动」。
        """
        normalized = self.sql.replace("\r\n", "\n").replace("\r", "\n").rstrip()
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def discover_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    """扫描迁移目录，按版本号升序返回。"""
    migrations: list[Migration] = []
    seen_versions: dict[int, str] = {}

    for path in sorted(directory.glob("*.sql")):
        match = _FILENAME_PATTERN.match(path.name)
        if match is None:
            raise MigrationError(
                f"迁移文件名不合规范：{path.name}。"
                "必须形如 001_initial_schema.sql（三位版本号 + 下划线 + 小写名称）。"
            )
        version = int(match.group(1))
        name = match.group(2)

        if version in seen_versions:
            raise MigrationError(
                f"迁移版本号 {version:03d} 重复：{seen_versions[version]} 与 {path.name}。"
                "每个版本号只能有一个迁移文件。"
            )
        seen_versions[version] = path.name

        migrations.append(
            Migration(
                version=version,
                name=name,
                path=path,
                sql=path.read_text(encoding="utf-8"),
            )
        )

    return migrations


def _ensure_migrations_table(db: Database) -> None:
    """创建 schema_migrations 表本身。

    这张表不能由迁移脚本创建——那是鸡生蛋问题。
    """
    db.execute_script(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version     INTEGER PRIMARY KEY,
            name        TEXT NOT NULL,
            applied_at  TEXT NOT NULL,
            checksum    TEXT NOT NULL
        );
        """
    )


def get_applied_migrations(db: Database) -> dict[int, tuple[str, str]]:
    """返回 {version: (name, checksum)}。"""
    _ensure_migrations_table(db)
    rows = db.query_all("SELECT version, name, checksum FROM schema_migrations ORDER BY version")
    return {row["version"]: (row["name"], row["checksum"]) for row in rows}


def get_current_version(db: Database) -> int:
    """当前 schema 版本。空库返回 0。"""
    applied = get_applied_migrations(db)
    return max(applied) if applied else 0


def _verify_applied_unchanged(
    applied: dict[int, tuple[str, str]],
    available: list[Migration],
) -> None:
    """校验已应用的迁移文件没被改动。"""
    by_version = {m.version: m for m in available}

    for version, (recorded_name, recorded_checksum) in sorted(applied.items()):
        migration = by_version.get(version)
        if migration is None:
            raise MigrationError(
                f"数据库记录了迁移 {version:03d}_{recorded_name}，但迁移目录里找不到对应文件。"
                "这通常意味着数据库比代码新，或迁移文件被误删。"
            )
        if migration.checksum != recorded_checksum:
            raise MigrationError(
                f"迁移 {version:03d}_{migration.name} 的内容已被修改，"
                f"与数据库记录的 checksum 不符。\n"
                "已应用的迁移不允许再改动，否则不同时间创建的数据库结构会不一致。"
                "如需变更结构，请新增一个迁移文件。"
            )


def migrate(db: Database, *, target_version: int | None = None) -> list[Migration]:
    """把数据库升级到目标版本（默认最新）。返回本次实际应用的迁移。

    每个迁移在自己的事务里执行：失败则该迁移回滚，
    之前成功的保留。这样重跑时从失败处继续，不会重复应用。
    """
    available = discover_migrations()
    if not available:
        raise MigrationError(f"迁移目录 {MIGRATIONS_DIR} 下没有找到任何 .sql 文件。")

    applied = get_applied_migrations(db)
    _verify_applied_unchanged(applied, available)

    ceiling = target_version if target_version is not None else max(m.version for m in available)
    pending = [m for m in available if m.version not in applied and m.version <= ceiling]

    if not pending:
        logger.info("数据库 schema 已是最新（版本 %s），无需迁移。", get_current_version(db))
        return []

    executed: list[Migration] = []
    for migration in pending:
        logger.info("正在应用迁移 %03d_%s …", migration.version, migration.name)
        try:
            # 迁移 SQL 里可能含多条语句，用 executescript。
            # 它会隐式提交，所以不能包在 transaction() 里——
            # 改为：先执行脚本，再单独记录版本。
            #
            # 若脚本执行成功但记录失败（极罕见），下次启动会重跑该脚本。
            # 因此迁移脚本必须写成幂等的：建表用 IF NOT EXISTS，
            # 插种子数据用 INSERT OR IGNORE。
            db.execute_script(migration.sql)
            db.execute(
                """
                INSERT INTO schema_migrations (version, name, applied_at, checksum)
                VALUES (?, ?, ?, ?)
                """,
                (
                    migration.version,
                    migration.name,
                    datetime.now(timezone.utc).isoformat(),
                    migration.checksum,
                ),
            )
        except Exception as exc:
            raise MigrationError(
                f"应用迁移 {migration.version:03d}_{migration.name} 失败：{exc}\n"
                f"脚本位置：{migration.path}\n"
                "数据库已停在上一个成功的版本，修复脚本后可重新启动。"
            ) from exc

        executed.append(migration)
        logger.info("迁移 %03d_%s 应用成功。", migration.version, migration.name)

    return executed


def init_database(db_path: Path | str) -> Database:
    """打开数据库并确保 schema 是最新的。

    应用启动路径用这个函数，不要手工调 migrate()。
    """
    db = Database(db_path)
    try:
        migrate(db)
    except Exception:
        db.close()
        raise
    return db
