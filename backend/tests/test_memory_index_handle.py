"""读向量索引条目数不得留下文件句柄。

## 这条测试守的是一个删不掉的目录

`MemoryService._count_index_entries()` 直接打开 Chroma 自己的 `chroma.sqlite3`
数条目——刻意不走 `chromadb.PersistentClient`，因为构造它会拉起 numpy 与
onnxruntime，而这个接口会被界面频繁轮询。

代价是要自己管连接，而这里踩过一次：原先写的是

    with sqlite3.connect(uri, uri=True) as conn:

`sqlite3.Connection` 的上下文管理器**只管提交或回滚事务，不关连接**。所以每
轮询一次就多留一个指向 `chroma.sqlite3` 的句柄。Windows 上打开的文件删不掉，
于是「重建索引」与「还原点恢复」这两条都会失败——而它们都要先删掉索引目录
（`main.py` 退出时显式关索引句柄是同一个坑的另一面）。

`mode=ro` 不豁免这一条：只读连接一样占句柄。

## 为什么断言「目录能删掉」而不是「连接已关闭」

「连接已关闭」要么去数 `gc` 里的对象，要么 mock 掉 `sqlite3`——两种都在测实现。
而「读完之后这个目录还能删掉」正是用户实际会撞上的那件事，也是唯一真正要保证
的性质。它在 Windows 上会因为句柄未关而直接抛 `PermissionError`。
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from database.connection import Database
from services.memory_service import MemoryService
from services.vector_index import CHROMA_SUBDIR
from tests.conftest_db import make_test_db


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = make_test_db(tmp_path)
    try:
        yield database
    finally:
        database.close()


def _fake_chroma(indexes_dir: Path, *, entries: int) -> Path:
    """造一个形状足够像的 chroma.sqlite3。

    只建 `embeddings` 表：`_count_index_entries` 只 SELECT COUNT(*) 这一张。
    真起 Chroma 会拉起 onnxruntime，而这条测试与 embedding 模型无关。
    """
    chroma_dir = indexes_dir / CHROMA_SUBDIR
    chroma_dir.mkdir(parents=True, exist_ok=True)
    path = chroma_dir / "chroma.sqlite3"
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE embeddings (id INTEGER PRIMARY KEY)")
        conn.executemany(
            "INSERT INTO embeddings (id) VALUES (?)",
            [(number,) for number in range(1, entries + 1)],
        )
        conn.commit()
    finally:
        conn.close()
    return chroma_dir


class TestIndexEntryCountReleasesHandle:
    def test_project_count_uses_exact_prefix_and_keeps_other_projects_out(self, tmp_path: Path) -> None:
        from contextlib import closing

        path = tmp_path / "chroma.sqlite3"
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("CREATE TABLE embeddings (embedding_id TEXT)")
            conn.executemany("INSERT INTO embeddings VALUES (?)", [(value,) for value in (
                "p1:chapter:c1", "p1:bible_asset:a1", "p10:chapter:c2", "p2:chapter:c3",
            )])
            conn.commit()
        assert MemoryService._count_index_entries(path, "p1") == 2
        assert MemoryService._count_index_entries(path, "empty") == 0
        assert MemoryService._count_index_entries(path) == 4

    def test_count_is_read_correctly(self, tmp_path: Path) -> None:
        chroma_dir = _fake_chroma(tmp_path / "indexes", entries=7)
        assert MemoryService._count_index_entries(chroma_dir / "chroma.sqlite3") == 7

    def test_directory_is_deletable_after_reading_the_count(
        self, tmp_path: Path
    ) -> None:
        """读完条目数之后索引目录必须能删掉。

        这是重建索引与还原点恢复的前提。句柄没关时这一行在 Windows 上抛
        `PermissionError: [WinError 32] 另一个程序正在使用此文件`。
        """
        indexes_dir = tmp_path / "indexes"
        chroma_dir = _fake_chroma(indexes_dir, entries=3)

        assert MemoryService._count_index_entries(chroma_dir / "chroma.sqlite3") == 3

        shutil.rmtree(chroma_dir)
        assert not chroma_dir.exists()

    def test_repeated_polling_does_not_accumulate_handles(
        self, tmp_path: Path
    ) -> None:
        """反复轮询之后仍然能删。

        单次读不关也可能撞巧删得掉（句柄被 GC 回收）。这个接口被界面频繁轮询，
        所以按轮询的用法来测：连读二十次，再要求目录能删。
        """
        indexes_dir = tmp_path / "indexes"
        chroma_dir = _fake_chroma(indexes_dir, entries=1)
        sqlite_path = chroma_dir / "chroma.sqlite3"

        for _ in range(20):
            assert MemoryService._count_index_entries(sqlite_path) == 1

        shutil.rmtree(chroma_dir)
        assert not chroma_dir.exists()

    def test_unreadable_index_reports_none_instead_of_guessing(
        self, tmp_path: Path
    ) -> None:
        """schema 不认识时返回 None，不猜一个数字。

        `chroma.sqlite3` 是别人的文件，表结构可能随 Chroma 版本变。读不到就如实
        说读不到——界面据此提示「条目数读不出来，可以重建索引」，而一个猜出来的
        数字会让用户以为索引是好的。
        """
        chroma_dir = tmp_path / "indexes" / CHROMA_SUBDIR
        chroma_dir.mkdir(parents=True)
        path = chroma_dir / "chroma.sqlite3"
        conn = sqlite3.connect(path)
        try:
            conn.execute("CREATE TABLE something_else (id INTEGER)")
            conn.commit()
        finally:
            conn.close()

        assert MemoryService._count_index_entries(path) is None
        # 失败路径同样不许留句柄。
        shutil.rmtree(chroma_dir)
        assert not chroma_dir.exists()

    def test_service_status_path_also_releases_the_handle(
        self, db: Database, tmp_path: Path
    ) -> None:
        """走公开入口 `status()` 也一样。

        私有方法干净不代表调用它的那条路干净——`status()` 还会读指纹文件。
        """
        indexes_dir = tmp_path / "indexes"
        chroma_dir = _fake_chroma(indexes_dir, entries=2)

        status = MemoryService(db, indexes_dir=indexes_dir).status()
        assert status.vector_index.entry_count == 2

        shutil.rmtree(chroma_dir)
        assert not chroma_dir.exists()
