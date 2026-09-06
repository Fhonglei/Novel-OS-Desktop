"""迁移前自动备份（`runner._backup_before_migration`）。

## 这个文件在守什么

三处迁移用「建新表、搬数据、DROP 旧表、RENAME 新表」改 CHECK 约束
（009 两处、010、017）。`DROP TABLE` 与 `RENAME` 之间断电或进程被杀，
旧表已经没了、新表还没顶上——那份数据没有任何其它来源。

这个缺陷平时**完全没有现象**：迁移一路成功时备份文件只是躺在那里，
没人会注意到它在不在。所以没有测试就等于没修：删掉备份调用，
其余 3900 条测试一条都不会红。

无法用「真的在 DROP 与 RENAME 之间杀进程」来构造（时序不可控），
所以这里换一个等价的观察点：**让迁移在应用阶段失败，然后证明备份已经
落盘、能打开、且数据完整**。备份发生在任何脚本执行之前，因此「失败时
备份可用」与「崩溃时备份可用」是同一件事。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from database.connection import Database
from database.migrations.runner import (
    MigrationError,
    discover_migrations,
    get_current_version,
    migrate,
)
from tests.conftest_db import make_test_db, make_project


def _backup_files(db_path: Path) -> list[Path]:
    """备份落点：与 `_backup_before_migration` 同一套推导（db 同级的 backups/）。"""
    return sorted((db_path.parent / "backups").glob("pre-migration-v*.db"))


def _db_at_version(tmp_path: Path, version: int, name: str = "staged.db") -> Database:
    """建一个停在指定版本的库，用来模拟「用户现有的旧库」。"""
    db = Database(tmp_path / name)
    migrate(db, target_version=version)
    assert get_current_version(db) == version
    return db


class TestBackupIsCreatedWhenMigrationsArePending:
    def test_backup_exists_and_opens_after_a_failed_migration(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """迁移失败时备份文件存在、能打开、bible_assets 数据完整。

        这是本文件的主断言。构造方式：把库停在 008，写入设定库数据，
        然后让 009（第一个会 DROP bible_assets 的迁移）执行时抛错。
        """
        db = _db_at_version(tmp_path, 8)
        try:
            project_id = make_project(db, title="备份验证项目")
            db.execute(
                """
                INSERT INTO bible_assets
                    (asset_id, project_id, asset_type, name, payload, status,
                     created_at, updated_at)
                VALUES ('asset-keep', ?, 'character', '林烬', '{"role":"主角"}',
                        'canon', '2026-01-01', '2026-01-01')
                """,
                (project_id,),
            )
            assert db.query_scalar("SELECT COUNT(*) FROM bible_assets") == 1

            # 让 009 的脚本执行失败。改的是 Database.execute_script 而不是
            # 迁移文件本身：动文件会撞 checksum 校验，且会污染工作区。
            original = Database.execute_script

            def failing_script(self: Database, script: str) -> None:
                if "bible_assets" in script:
                    raise sqlite3.OperationalError("模拟迁移脚本执行到一半失败")
                return original(self, script)

            monkeypatch.setattr(Database, "execute_script", failing_script)

            with pytest.raises(MigrationError) as excinfo:
                migrate(db)
        finally:
            db.close()

        backups = _backup_files(tmp_path / "staged.db")
        assert len(backups) == 1, (
            f"迁移失败后应恰好留下一个还原点，实际 {len(backups)} 个：{backups}"
        )

        # 报错必须把备份位置告诉用户（规格 23.1：说明可以怎么做）。
        message = str(excinfo.value)
        assert backups[0].name in message, (
            f"错误信息里没有备份路径，用户不知道去哪找还原点：{message}"
        )

        # 备份能独立打开、完整、且带着那条设定数据。
        conn = sqlite3.connect(backups[0])
        try:
            assert [row[0] for row in conn.execute("PRAGMA integrity_check")] == ["ok"]
            rows = conn.execute(
                "SELECT name, status FROM bible_assets WHERE asset_id = 'asset-keep'"
            ).fetchall()
            assert rows == [("林烬", "canon")], f"备份里的设定库数据不完整：{rows}"
        finally:
            conn.close()

    def test_backup_filename_records_the_pre_migration_version(
        self, tmp_path: Path
    ) -> None:
        """文件名要带迁移前的版本号。

        还原时得先知道这份副本是哪个结构版本的；只有时间戳的话，
        面对 backups/ 里一排文件无法判断该用哪个。
        """
        db = _db_at_version(tmp_path, 8)
        try:
            migrate(db, target_version=9)
        finally:
            db.close()

        backups = _backup_files(tmp_path / "staged.db")
        assert len(backups) == 1
        assert backups[0].name.startswith("pre-migration-v008-"), (
            f"备份文件名没有记录迁移前版本 008：{backups[0].name}"
        )

    def test_backup_lands_next_to_the_database_not_in_the_real_data_dir(
        self, tmp_path: Path
    ) -> None:
        """备份目录必须由 db.path 推导，不能走 RuntimePaths。

        走 RuntimePaths 的话，每个建库的测试都会往真实的
        D:\\Novel-OS-Desktop-Data\\backups 里写文件——测试污染真实数据目录，
        而且现象很晚才会被发现（那个目录平时没人看）。
        """
        db = _db_at_version(tmp_path, 8)
        try:
            migrate(db, target_version=9)
        finally:
            db.close()

        assert _backup_files(tmp_path / "staged.db"), "备份没落在库文件同级的 backups/"


class TestNoBackupWhenNothingToDo:
    def test_no_backup_when_pending_is_empty(self, tmp_path: Path) -> None:
        """已是最新版时不产生备份文件。

        每次启动都备份会让 backups/ 无限增长（真实库 1.6 MB 起步），
        而且启动要多等一次全库复制。备份的触发条件是「真的要改结构」。
        """
        db = make_test_db(tmp_path)
        try:
            before = _backup_files(tmp_path / "test.db")
            assert migrate(db) == []
            after = _backup_files(tmp_path / "test.db")
        finally:
            db.close()

        assert after == before, f"pending 为空时不该产生备份，却多了：{set(after) - set(before)}"

    def test_no_backup_for_a_fresh_empty_database(self, tmp_path: Path) -> None:
        """空库首次建表不备份：没有可丢的数据。

        顺带也是性能约束——`make_test_db` 每次都从空库建到最新，
        不跳过的话整个测试套件要多做几千次全库复制。
        """
        db = Database(tmp_path / "fresh.db")
        try:
            migrate(db)
            assert get_current_version(db) > 0
        finally:
            db.close()

        assert _backup_files(tmp_path / "fresh.db") == [], (
            "空库不该产生迁移前备份"
        )


class TestBackupFailureAbortsMigration:
    def test_migration_does_not_proceed_when_backup_fails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """备份本身失败时迁移不继续，且库结构未被改动。

        「尽力而为地继续」是这里最危险的选项：它会在没有还原点的情况下
        执行那几个 DROP 表的脚本，而用户不会知道兜底没生效。
        """
        db = _db_at_version(tmp_path, 8)
        try:
            def failing_backup(self: Database, destination: object) -> None:
                raise OSError("模拟磁盘写满")

            monkeypatch.setattr(Database, "backup_to", failing_backup)

            with pytest.raises(MigrationError, match="迁移前的自动备份失败"):
                migrate(db)

            # 关键断言：版本没动，009 的表重建没有发生。
            assert get_current_version(db) == 8, "备份失败后迁移仍然执行了"
        finally:
            db.close()

    def test_backup_failure_message_says_database_is_untouched(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """报错要说清「库没被改」，否则用户会先去找还原点。

        规格 23.1：错误信息要说明发生了什么、可以怎么做。备份失败与迁移
        失败的处置完全不同——前者什么都不用还原，直接修盘再启动即可。
        """
        db = _db_at_version(tmp_path, 8)
        try:
            monkeypatch.setattr(
                Database, "backup_to",
                lambda self, destination: (_ for _ in ()).throw(OSError("模拟磁盘写满")),
            )
            with pytest.raises(MigrationError) as excinfo:
                migrate(db)
        finally:
            db.close()

        message = str(excinfo.value)
        assert "数据库未被改动" in message, f"没说清库的状态：{message}"


class TestMigrationFailureMessageIsHonest:
    """B1：说谎的注释比没有注释更危险，报错文案同理。

    原文案是「数据库已停在上一个成功的版本，修复脚本后可重新启动」。
    照这句话直接重启的用户会带着一个半应用结构的库继续跑。
    """

    def test_failure_message_does_not_claim_a_clean_rollback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db_at_version(tmp_path, 8)
        try:
            original = Database.execute_script

            def failing_script(self: Database, script: str) -> None:
                if "bible_assets" in script:
                    raise sqlite3.OperationalError("模拟脚本执行到一半失败")
                return original(self, script)

            monkeypatch.setattr(Database, "execute_script", failing_script)
            with pytest.raises(MigrationError) as excinfo:
                migrate(db)
        finally:
            db.close()

        message = str(excinfo.value)
        assert "已停在上一个成功的版本" not in message, (
            "这句话是假的：executescript 隐式提交，失败脚本里先执行的语句已经落盘。"
        )
        assert "半应用" in message, f"没有说明库处于半应用状态：{message}"

    def test_migration_scripts_do_not_run_inside_a_transaction(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """迁移脚本执行的那一刻，不能处于事务中。

        这条替代了「检查 docstring 里没有那句谎话」的写法——按子串查文档
        分不清「声称有事务」与「引用那句旧文案来解释它为什么是假的」，
        而正确的文档恰恰需要引用它。

        改成钉行为就精确了：真正要防的是有人「顺手把迁移包进事务」。
        那样做的后果见 `TestPragmaForeignKeysIsNoOpInsideTransaction`——
        `PRAGMA foreign_keys=OFF` 变成空操作，010/017 的表重建随之失效。
        """
        db = _db_at_version(tmp_path, 8)
        observed: list[bool] = []
        try:
            original = Database.execute_script

            def recording_script(self: Database, script: str) -> None:
                observed.append(self.in_transaction)
                return original(self, script)

            monkeypatch.setattr(Database, "execute_script", recording_script)
            migrate(db, target_version=9)
        finally:
            db.close()

        assert observed, "没有观察到任何脚本执行，测试构造失效了"
        assert not any(observed), (
            "迁移脚本在事务内执行了。executescript 会隐式提交，包事务不仅无效，"
            "还会让 PRAGMA foreign_keys=OFF 静默失效——010/017 的表重建依赖它。"
        )


class TestPragmaForeignKeysIsNoOpInsideTransaction:
    """把「为什么不能包事务」这件事钉成可执行的证据。

    这不是在测 SQLite，而是在锁住一条设计前提。将来有人想「顺手给迁移加上
    事务」时，这条测试会直接展示后果：`PRAGMA foreign_keys=OFF` 变成空操作，
    紧接着的 `DROP TABLE` 以外键失败告终。
    """

    @staticmethod
    def _fixture(on_delete: str) -> sqlite3.Connection:
        conn = sqlite3.connect(":memory:", isolation_level=None)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("CREATE TABLE parent(id INTEGER PRIMARY KEY)")
        conn.execute(
            f"CREATE TABLE child(id INTEGER PRIMARY KEY, "
            f"pid INTEGER REFERENCES parent(id) {on_delete})"
        )
        conn.execute("INSERT INTO parent VALUES (1)")
        conn.execute("INSERT INTO child VALUES (1, 1)")
        return conn

    def test_pragma_is_a_no_op_inside_a_transaction(self) -> None:
        """同一句 `PRAGMA foreign_keys=OFF`：事务外生效，事务内被忽略。"""
        conn = self._fixture("ON DELETE CASCADE")
        try:
            conn.execute("PRAGMA foreign_keys=OFF")
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 0
            conn.execute("PRAGMA foreign_keys=ON")

            conn.execute("BEGIN IMMEDIATE")
            conn.execute("PRAGMA foreign_keys=OFF")
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1, (
                "PRAGMA foreign_keys 在事务内竟然生效了——"
                "若 SQLite 改了这个行为，migrate 的无事务设计可以重新评估。"
            )
            conn.execute("ROLLBACK")
        finally:
            conn.close()

    def test_cascade_children_vanish_silently_when_the_pragma_is_ignored(self) -> None:
        """带 CASCADE 的子表在 DROP 父表时被静默清空——不报错。

        这是比「DROP 直接失败」更危险的一半，也是本项目的实际形状：
        `bible_assets` 有 7 张 CASCADE 子表、`jobs` 有 8 张。报错会让人立刻
        发现，静默删除不会——而事后 `PRAGMA foreign_key_check` 报干净，
        因为子表的行已经没了，也就没有违规可报。
        """
        conn = self._fixture("ON DELETE CASCADE")
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("PRAGMA foreign_keys=OFF")  # 空操作
            conn.execute("DROP TABLE parent")
            assert conn.execute("SELECT COUNT(*) FROM child").fetchone()[0] == 0, (
                "CASCADE 子表的行竟然留下了——这条测试的前提变了"
            )
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == [], (
                "foreign_key_check 报出了违规——说明它能发现这种丢失，"
                "那么本项目对这条风险的判断需要重新评估"
            )
            conn.execute("ROLLBACK")
        finally:
            conn.close()

    def test_drop_fails_outright_without_cascade(self) -> None:
        """没有 CASCADE 时 DROP 直接失败。

        与上一条配对，说明「包进事务」的两种结局都不可接受：
        要么静默丢子表行，要么迁移当场失败。
        """
        conn = self._fixture("")
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("PRAGMA foreign_keys=OFF")  # 空操作
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("DROP TABLE parent")
            conn.execute("ROLLBACK")
        finally:
            conn.close()


class TestTableRebuildMigrationsStillNeedTheBackup:
    """确认「哪些迁移会 DROP 表」这份清单没有静默变长。

    备份是为这类迁移加的。若将来有人新写一个重建表的迁移而不知道这条风险，
    这条测试会把它列出来——不是拦住它，是让它被看见。
    """

    #: 已知会 DROP + RENAME 的迁移。新增一项时要同时确认备份仍然覆盖它。
    KNOWN_REBUILD_MIGRATIONS = {9, 10, 17}

    def test_known_rebuild_set_is_still_accurate(self) -> None:
        rebuilds: set[int] = set()
        for migration in discover_migrations():
            sql = migration.sql
            # 只看语句，不看注释：009 的注释里就写着 DROP TABLE 这个词。
            statements = "\n".join(
                line for line in sql.splitlines() if not line.lstrip().startswith("--")
            )
            if "DROP TABLE" in statements.upper() and "RENAME TO" in statements.upper():
                rebuilds.add(migration.version)

        assert rebuilds == self.KNOWN_REBUILD_MIGRATIONS, (
            f"会重建表的迁移集合变成了 {sorted(rebuilds)}。"
            "新增的那一个同样存在「DROP 与 RENAME 之间崩溃即丢数据」的窗口，"
            "确认 migrate() 的迁移前备份覆盖到它，然后更新本清单。"
        )

    #: 重建表**且**已先关外键的迁移。009 不在其中——它是这套模式的第一次
    #: 使用，写在项目学到这条教训（017 的文件头）之前。
    #:
    #: 009 缺 `PRAGMA foreign_keys=OFF` 是一个真实缺口，已实测：库停在 008、
    #: 写入一个 asset 与一条 asset_tags，再升到 009 之后 `asset_tags` 归零，
    #: 而 `PRAGMA foreign_key_check` 报干净（见
    #: `test_009_silently_drops_cascade_children`）。
    #:
    #: 为什么不直接给 009 补上那一行：009 已经在现有库里应用过，改内容会撞
    #: `_verify_applied_unchanged()` 的 checksum 校验，应用会直接起不来。
    #: 正确的做法是新增一个迁移，而那牵扯到现有库的状态，需要先与用户确认。
    #: 在那之前，这条风险由 `migrate()` 的迁移前备份兜底。
    REBUILDS_WITH_FOREIGN_KEYS_OFF = {10, 17}

    def test_rebuild_migrations_that_disable_foreign_keys_are_exactly_the_known_set(
        self,
    ) -> None:
        """哪些重建迁移先关了外键——如实记录，不许静默变化。

        与备份是两道独立的防线：关外键防「正常执行时静默丢子表行」，
        备份防「执行到一半崩溃」。009 只有后一道，这条测试把它标出来。
        """
        by_version = {m.version: m for m in discover_migrations()}
        with_pragma: set[int] = set()
        for version in sorted(self.KNOWN_REBUILD_MIGRATIONS):
            statements = "\n".join(
                line
                for line in by_version[version].sql.splitlines()
                if not line.lstrip().startswith("--")
            )
            if "PRAGMA FOREIGN_KEYS=OFF" in statements.upper().replace(" ", "").replace(
                "PRAGMAFOREIGN_KEYS=OFF", "PRAGMA FOREIGN_KEYS=OFF"
            ):
                with_pragma.add(version)

        assert with_pragma == self.REBUILDS_WITH_FOREIGN_KEYS_OFF, (
            f"先关外键的重建迁移集合变成了 {sorted(with_pragma)}，"
            f"预期 {sorted(self.REBUILDS_WITH_FOREIGN_KEYS_OFF)}。"
            "新写的重建迁移必须先关外键；009 的缺口是历史遗留，"
            "改它会撞 checksum 校验，只能靠新增迁移修。"
        )

    def test_009_silently_drops_cascade_children(self, tmp_path: Path) -> None:
        """把 009 的缺口钉成可执行的事实，而不是留在注释里。

        这条**不是**在断言「这样是对的」。它记录当前真实行为，好处有两个：
        一是将来新增迁移修掉它时，这条测试会失败并提示更新——那正是我们
        想要的信号；二是任何人怀疑这个缺口是否真实存在时，跑它就有答案。

        测试套件此前照不出这个问题，因为 `make_test_db` 每次都从空库一路
        建到最新：009 执行时库里没有任何 asset，也就没有子表行可丢。
        """
        db = _db_at_version(tmp_path, 8, name="cascade_probe.db")
        try:
            project_id = make_project(db, title="级联缺口验证")
            db.execute(
                """
                INSERT INTO bible_assets
                    (asset_id, project_id, asset_type, name, payload, status,
                     created_at, updated_at)
                VALUES ('a1', ?, 'character', '林烬', '{}', 'canon',
                        '2026-01-01', '2026-01-01')
                """,
                (project_id,),
            )
            db.execute("INSERT INTO asset_tags (asset_id, tag) VALUES ('a1', '主角')")
            assert db.query_scalar("SELECT COUNT(*) FROM asset_tags") == 1

            migrate(db, target_version=9)

            # 资产本身被脚本复制过去了，子表行没有。
            assert db.query_scalar("SELECT COUNT(*) FROM bible_assets") == 1
            assert db.query_scalar("SELECT COUNT(*) FROM asset_tags") == 0, (
                "asset_tags 竟然保住了——009 可能已被修好，"
                "请更新 REBUILDS_WITH_FOREIGN_KEYS_OFF 与本测试。"
            )
            # 事后自检报干净，这正是它难以发现的原因。
            assert db.query_all("PRAGMA foreign_key_check") == []
        finally:
            db.close()

    def test_backup_covers_the_009_gap(self, tmp_path: Path) -> None:
        """009 的缺口目前靠迁移前备份兜底——备份里必须能找回子表行。

        这条把「备份确实解决了这个具体问题」连起来。缺了它，上面那条
        只是记录了一个缺陷，没有说明缺陷已被缓解到什么程度。
        """
        db = _db_at_version(tmp_path, 8, name="cascade_probe.db")
        try:
            project_id = make_project(db, title="级联缺口兜底")
            db.execute(
                """
                INSERT INTO bible_assets
                    (asset_id, project_id, asset_type, name, payload, status,
                     created_at, updated_at)
                VALUES ('a1', ?, 'character', '林烬', '{}', 'canon',
                        '2026-01-01', '2026-01-01')
                """,
                (project_id,),
            )
            db.execute("INSERT INTO asset_tags (asset_id, tag) VALUES ('a1', '主角')")
            migrate(db, target_version=9)
            assert db.query_scalar("SELECT COUNT(*) FROM asset_tags") == 0
        finally:
            db.close()

        backups = _backup_files(tmp_path / "cascade_probe.db")
        assert len(backups) == 1, "升级到 009 应当留下一个还原点"
        conn = sqlite3.connect(backups[0])
        try:
            rows = conn.execute(
                "SELECT tag FROM asset_tags WHERE asset_id = 'a1'"
            ).fetchall()
            assert rows == [("主角",)], (
                f"备份里也没有那条 asset_tags，兜底没生效：{rows}"
            )
        finally:
            conn.close()
