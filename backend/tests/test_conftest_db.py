"""测试台架自己的测试。

为什么值得测：`make_test_db` 被 1100 多处调用，它的行为是全套测试的地基。
它出错的表现不是「这个函数的测试红了」，而是几十个不相关的测试以离谱的理由
失败——排查方向会一路指向被测代码。

它默认从一个模板库复制（省掉每次重跑 23 个迁移脚本的开销），所以这里要钉住
「复制品与真跑一遍迁移完全等价」，以及「不会覆盖已存在的库」。
"""

from __future__ import annotations

from pathlib import Path

from database.connection import Database
from tests.conftest_db import make_project, make_test_db


def _shape(db: Database) -> tuple[list[str], list[str], int, dict[int, str]]:
    """库的结构指纹：表、索引、Agent 种子行数、迁移记录。"""
    tables = [
        row[0] for row in db.query_all(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        )
    ]
    indexes = [
        row[0] for row in db.query_all(
            "SELECT name FROM sqlite_master WHERE type='index' ORDER BY name"
        )
    ]
    agents = db.query_scalar("SELECT COUNT(*) FROM agents")
    migrations = {
        row["version"]: row["name"]
        for row in db.query_all("SELECT version, name FROM schema_migrations")
    }
    return tables, indexes, agents, migrations


def test_copied_database_is_equivalent_to_a_fresh_migration_run(tmp_path: Path) -> None:
    """复制出来的库与真跑一遍迁移的库结构一致。

    不一致会让「测试通过」失去意义：被测代码依赖的表或种子数据可能压根不在。
    """
    fresh = make_test_db(tmp_path / "a", fresh=True)
    copied = make_test_db(tmp_path / "b")
    try:
        assert _shape(fresh) == _shape(copied)
        # 外键与完整性也要干净，否则复制漏了 WAL 里的内容这类问题看不出来。
        assert copied.foreign_key_check() == []
        assert copied.integrity_check() == []
    finally:
        fresh.close()
        copied.close()


def test_reopening_an_existing_database_keeps_its_data(tmp_path: Path) -> None:
    """对已存在的库调用它 = 打开，不是重建。

    这个函数一直兼着「打开一个已有的库」用（备份恢复的测试拿它重开刚替换出来
    的库）。改成从模板复制时，这条路径会把那个库整个覆盖掉——表现是数据莫名
    其妙没了，而没人会怀疑一个叫「建测试库」的函数。
    """
    db = make_test_db(tmp_path)
    project_id = make_project(db, title="不许被覆盖")
    db.close()

    reopened = make_test_db(tmp_path)
    try:
        assert reopened.query_scalar(
            "SELECT title FROM projects WHERE project_id = ?", (project_id,)
        ) == "不许被覆盖"
    finally:
        reopened.close()


def test_custom_name_lands_on_that_file(tmp_path: Path) -> None:
    """自定义文件名要真的用上——恢复测试靠它重开指定路径的库。"""
    db = make_test_db(tmp_path, name="custom.db")
    try:
        assert db.path == tmp_path / "custom.db"
        assert (tmp_path / "custom.db").is_file()
    finally:
        db.close()


def test_two_databases_do_not_share_state(tmp_path: Path) -> None:
    """两个库互不影响。复制自同一个模板，但必须是各自独立的文件。"""
    first = make_test_db(tmp_path / "one")
    second = make_test_db(tmp_path / "two")
    try:
        make_project(first, title="只在第一个库里")
        assert first.query_scalar("SELECT COUNT(*) FROM projects") == 1
        assert second.query_scalar("SELECT COUNT(*) FROM projects") == 0
    finally:
        first.close()
        second.close()
