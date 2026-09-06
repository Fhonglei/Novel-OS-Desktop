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


def _backup_before_migration(db: Database, current_version: int) -> Path:
    """应用 pending 迁移之前留一个还原点。返回备份文件路径。

    ## 为什么这是必需的，而不是「有更好」

    三处迁移用「建新表、搬数据、DROP 旧表、RENAME 新表」改 CHECK 约束
    （009 两处、010、017）。`DROP TABLE` 与 `RENAME` 之间如果断电或进程被杀，
    旧表已经没了、新表还没顶上，那份数据就没有任何其它来源——
    009 与 010 丢 `bible_assets`（设定库本体），017 丢 `jobs`（并按其文件头
    自陈级联影响 8 张引用表）。

    幂等救不了这个间隙：重跑脚本时它要读的旧表已经不存在。包事务也走不通
    （理由见 `migrate` 的文档）。所以只剩备份这一条路。

    009 第 20 行早已写明作者知道这个边界（「DROP TABLE 在 SQLite 里无法
    条件化」），也就是说这是已知取舍而非疏漏——缺的一直是兜底。

    ## 备份目录为什么从 db.path 推导

    没有走 `RuntimePaths.resolve()`：那会把测试库的备份写进真实数据目录
    `D:\\Novel-OS-Desktop-Data\\backups`。用 `db.path.parent / "backups"` 时，
    临时库的备份留在它自己的 tmp 目录里，跟着用例一起清掉。

    对真实应用两者是同一个目录：`RuntimePaths.db_path` 是
    `data_dir/novel_os.db`、`backups_dir` 是 `data_dir/backups`，
    所以 `db_path.parent / "backups"` 就是 `backups_dir`。这不是巧合能省略
    说明的地方——将来若 `db_path` 挪出 `data_dir`，这里要跟着改。
    """
    backups_dir = db.path.parent / "backups"
    # 用本机时间而不是 UTC：这个文件名是给人在还原时读的，与 backups/ 下
    # 既有备份的命名习惯一致。入库的 applied_at 仍是 UTC，两者用途不同。
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = backups_dir / f"pre-migration-v{current_version:03d}-{timestamp}.db"

    try:
        # backup_to 会在整个复制期间持有 Database 的锁。这是取一致快照的
        # 固有代价，在这里也无所谓：迁移发生在启动路径上，此时还没有别的
        # 请求在跑。
        db.backup_to(target)
    except Exception as exc:
        # 备份失败必须中止迁移，不能「尽力而为地继续」：继续就等于在没有
        # 还原点的情况下执行那几个会 DROP 表的脚本，而用户不会知道兜底没生效。
        raise MigrationError(
            f"迁移前的自动备份失败，已中止迁移，数据库未被改动：{exc}\n"
            f"备份目标：{target}\n"
            "请确认该目录可写、磁盘空间足够，然后重新启动。"
            "若要跳过备份，只能手工确认已另有可用副本——"
            "本次涉及的迁移可能重建表，没有还原点时无法回退。"
        ) from exc

    logger.info("迁移前备份已生成：%s", target)
    return target


def migrate(db: Database, *, target_version: int | None = None) -> list[Migration]:
    """把数据库升级到目标版本（默认最新）。返回本次实际应用的迁移。

    ## 没有事务，也没有回滚

    这段文档此前写的是「每个迁移在自己的事务里执行：失败则该迁移回滚」。
    那是假的，而且是最坏的一种假：它让人以为已经有回滚保护，从而不去加
    真正的保护。实际执行走 `db.execute_script()` → `executescript()`，
    后者会隐式 COMMIT（见 `connection.py` 的 `execute_script` 说明）。

    **而且这不是可以顺手修好的疏漏——包事务这条路是走不通的。**
    `PRAGMA foreign_keys` 在事务内是静默空操作（SQLite 的既定行为）。
    迁移 010 与 017 用「建新表、搬数据、DROP 旧表、RENAME」改 CHECK 约束，
    开头必须 `PRAGMA foreign_keys=OFF`——否则 `DROP TABLE` 会触发引用表的
    ON DELETE CASCADE（`jobs` 有 8 张）。实测把这类脚本放进事务后：
    `PRAGMA foreign_keys=OFF` 读回来仍是 1，紧接着的 `DROP TABLE` 直接以
    `FOREIGN KEY constraint failed` 失败。`test_cascade_children_survive_the_rebuild`
    钉住的正是这个依赖。

    所以「无事务」是这套机制的固有形状，不是待办事项。

    ## 失败后数据库停在哪里

    停在**半应用状态**，不是「上一个成功的版本」。一个脚本有十条语句、
    第七条失败时，前六条已经各自提交了；`schema_migrations` 里没有这一版的
    记录，于是下次启动会从头重跑整个脚本。

    两层缓解，都不能省：

    1. **迁移脚本必须幂等**——建表用 `IF NOT EXISTS`、插种子用
       `INSERT OR IGNORE`。重跑窗口不只在失败时存在：脚本成功而版本记录失败
       同样会重跑（见循环里的说明）。
    2. **应用 pending 迁移前自动备份**——见下面 `_backup_before_migration`。
       这是唯一能救「DROP 与 RENAME 之间崩溃」的手段：那两步之间的间隙无法
       靠幂等覆盖，旧表已经没了、新表还没改名。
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

    current_version = max(applied) if applied else 0
    #: 迁移前备份的落点；`None` 表示这次没备份（空库）。失败文案要据此改口径。
    backup_path: Path | None = None
    if current_version > 0:
        backup_path = _backup_before_migration(db, current_version)
    else:
        # 空库（版本 0）不备份：没有可丢的数据，失败了删掉重建即可。
        # 这个分支不只是省事——`make_test_db` 每次都从空库建到最新，
        # 不跳过的话整个测试套件会多做几千次全库复制。
        logger.info("空库首次建表，跳过迁移前备份（无数据可丢）。")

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
            # 不能说「数据库已停在上一个成功的版本」——那是原来的文案，也是假的。
            # executescript 隐式提交，失败脚本里先执行的语句已经落盘，库处于
            # 半应用状态。照着那句话去「直接重启」的用户会带着一个结构不完整的
            # 库继续跑，而这种库的症状出现得很晚、很难追回源头。
            # 规格 23.1：错误信息要说明发生了什么、可以怎么做。
            hint = (
                f"迁移前的备份：{backup_path}\n"
                "确认原因后可用该备份还原：停掉应用，把备份文件复制回原路径"
                "（连同删除同名的 -wal 与 -shm 文件），再重新启动。"
                if backup_path is not None
                else "本次没有产生备份文件（备份发生在应用第一个 pending 迁移之前）。"
            )
            raise MigrationError(
                f"应用迁移 {migration.version:03d}_{migration.name} 失败：{exc}\n"
                f"脚本位置：{migration.path}\n"
                "注意：本迁移脚本可能已部分生效（多语句脚本按语句提交，"
                "无法整体回滚），数据库结构此刻处于半应用状态，不要直接重启使用。\n"
                f"{hint}"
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
