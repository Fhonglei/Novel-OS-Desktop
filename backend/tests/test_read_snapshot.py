"""`Database.read_snapshot()` 的一致性与并发性质。

## 这个文件在守什么

项目导出要一次读几十张表，且这些表之间必须互相一致——否则会导出「章节是
新的、事实是旧的」这种自相矛盾的归档，而那份归档导入后就是一个坏项目。

原实现用 `with db.lock:` 取得一致性。锁是有效的，但那把锁同时管着**所有**
读写与 LangGraph 检查点写入，于是导出期间整个应用停住：前端轮询、编辑器
自动保存、正在跑的生成任务一起排队。用户看到的是「点了导出界面就全死了」，
且不报错——排队发生在 Python 层，SQLite 的 `busy_timeout` 不参与，最后由
前端 fetch 超时报成「后端连接失败」，指向完全错误的方向。浏览器模式下用户
会开多个标签页，每页三四个轮询器，线程池打满后连 SSE 都停。

`read_snapshot()` 换成「独立连接 + BEGIN DEFERRED」，靠 WAL 的读写互不阻塞
拿到同样牢固的快照。这里钉住的是**两个性质必须同时成立**：快照真的一致，
且真的不阻塞写。只钉一个都会退化——只钉一致性，退回持锁也能通过；
只钉不阻塞，去掉 BEGIN DEFERRED 也能通过。
"""

from __future__ import annotations

import sqlite3
import threading
import time

import pytest

from database.connection import Database


@pytest.fixture
def db(tmp_path) -> Database:
    database = Database(tmp_path / "snapshot.db")
    database.execute("CREATE TABLE a (id INTEGER PRIMARY KEY, v TEXT)")
    database.execute("CREATE TABLE b (id INTEGER PRIMARY KEY, v TEXT)")
    with database.transaction():
        database.execute("INSERT INTO a (id, v) VALUES (1, 'old')")
        database.execute("INSERT INTO b (id, v) VALUES (1, 'old')")
    try:
        yield database
    finally:
        database.close()


class TestSnapshotConsistency:
    def test_snapshot_is_not_polluted_by_later_commits(self, db: Database) -> None:
        """快照定住之后，别人的提交不得穿透进来。

        构造的正是导出最怕的时序：读完 a、还没读 b 的时候有人把两张表都改了。
        没有快照时会读到 a=old / b=new，导出一份自相矛盾的归档。
        """
        with db.read_snapshot() as snapshot:
            first = snapshot.execute("SELECT v FROM a WHERE id=1").fetchone()["v"]
            assert first == "old"

            with db.transaction():
                db.execute("UPDATE a SET v='new' WHERE id=1")
                db.execute("UPDATE b SET v='new' WHERE id=1")

            assert snapshot.execute("SELECT v FROM a WHERE id=1").fetchone()["v"] == "old", (
                "快照被后续提交污染了——BEGIN DEFERRED 可能没生效。"
            )
            assert snapshot.execute("SELECT v FROM b WHERE id=1").fetchone()["v"] == "old", (
                "快照跨表不一致：a 读到旧值而 b 读到新值。"
                "这正是导出「章节是新的、事实是旧的」那类坏归档的成因。"
            )

        # 快照关闭后，主连接必须看得到那次提交（证明上面读到 old 是快照效果，
        # 不是那次 UPDATE 根本没写进去）。
        assert db.query_all("SELECT v FROM a")[0]["v"] == "new"


class TestSnapshotDoesNotBlockWrites:
    def test_writer_proceeds_during_snapshot_read(self, db: Database) -> None:
        """快照读期间写入必须照常完成。

        这是换掉 `db.lock` 的**全部理由**。这条不通过说明改动没有解决任何
        问题——快照仍然把应用停住，只是换了个写法。
        """
        done = threading.Event()
        elapsed: list[float] = []
        errors: list[BaseException] = []

        def writer() -> None:
            start = time.monotonic()
            try:
                with db.transaction():
                    db.execute("UPDATE a SET v='written' WHERE id=1")
            except BaseException as exc:  # noqa: BLE001 - 要把异常带回主线程
                errors.append(exc)
            finally:
                elapsed.append(time.monotonic() - start)
                done.set()

        with db.read_snapshot() as snapshot:
            snapshot.execute("SELECT v FROM a").fetchall()  # 定住快照
            thread = threading.Thread(target=writer)
            thread.start()
            finished = done.wait(timeout=10.0)
            during = snapshot.execute("SELECT v FROM a WHERE id=1").fetchone()["v"]
        thread.join(timeout=10.0)

        assert not errors, f"写线程报错：{errors[0]!r}"
        assert finished, (
            "快照读期间写入被阻塞了。WAL 下读不该阻塞写——"
            "说明快照仍在占用那把全局锁，导出照旧会把应用停住。"
        )
        assert during == "old", f"写入穿透了快照：{during}"
        assert elapsed[0] < 5.0, (
            f"写入耗时 {elapsed[0]:.3f}s，明显在等锁。"
        )

    def test_snapshot_works_while_another_thread_holds_a_transaction(
        self, db: Database
    ) -> None:
        """别的线程正在写事务时，快照读必须照常可用。

        与下面「本线程在事务里要被拦」配对：拦的判据必须是「**本**线程」。
        写成「有任何事务就拦」时这条会红，而那种实现会让导出在后台任务
        写入的瞬间随机失败。
        """
        entered = threading.Event()
        release = threading.Event()
        seen: list[str] = []

        def holder() -> None:
            with db.transaction():
                db.execute("UPDATE b SET v='held' WHERE id=1")
                entered.set()
                release.wait(timeout=10.0)

        thread = threading.Thread(target=holder)
        thread.start()
        try:
            assert entered.wait(timeout=10.0), "写线程没能进入事务"
            with db.read_snapshot() as snapshot:
                seen.append(snapshot.execute("SELECT v FROM b WHERE id=1").fetchone()["v"])
        finally:
            release.set()
            thread.join(timeout=10.0)

        assert seen and seen[0] == "old", (
            f"快照读到了别的线程未提交的写入：{seen}。"
        )


class TestSnapshotMisuseIsRejected:
    def test_calling_inside_transaction_raises(self, db: Database) -> None:
        """事务内调用必须抛异常，不能静默返回旧数据。

        独立连接看不到本线程未提交的写入。放过去的话，导出会产出一份不含
        刚写内容的归档——不报错、事后极难反查。所以宁可抛。
        """
        with db.transaction():
            db.execute("UPDATE a SET v='uncommitted' WHERE id=1")
            with pytest.raises(RuntimeError, match="不能在事务内调用"):
                with db.read_snapshot():
                    pass

    def test_snapshot_connection_cannot_write(self, db: Database) -> None:
        """快照连接必须写不进去。

        它不在 `_lock` 保护下，如果能写就绕过了「State Manager 是唯一
        Canon 写入口」（最高原则 11）。靠 `PRAGMA query_only` 由 SQLite
        强制，不靠调用方自觉。
        """
        with db.read_snapshot() as snapshot:
            with pytest.raises(sqlite3.OperationalError):
                snapshot.execute("UPDATE a SET v='hacked' WHERE id=1")

        assert db.query_all("SELECT v FROM a")[0]["v"] == "old"

    def test_repeated_snapshots_do_not_leak_connections(self, db: Database) -> None:
        """反复取快照不得泄漏连接。

        读事务会把 WAL 钉在快照那一刻，不关连接会让 `-wal` 文件一直长下去
        （checkpoint 无法推进）。表现是磁盘慢慢被吃掉，与导出这个动作
        看不出关联。
        """
        for _ in range(60):
            with db.read_snapshot() as snapshot:
                snapshot.execute("SELECT 1").fetchall()

        # 还能正常读写就说明没有耗尽句柄，也没有把库钉住。
        with db.transaction():
            db.execute("UPDATE a SET v='after' WHERE id=1")
        assert db.query_all("SELECT v FROM a")[0]["v"] == "after"

    def test_exception_inside_snapshot_still_closes(self, db: Database) -> None:
        """快照体内抛异常时也必须关连接并放掉读事务。"""
        with pytest.raises(ValueError):
            with db.read_snapshot() as snapshot:
                snapshot.execute("SELECT 1").fetchall()
                raise ValueError("模拟导出中途失败")

        # 读事务没放掉的话，下面这次写会被钉住或超时。
        with db.transaction():
            db.execute("UPDATE a SET v='recovered' WHERE id=1")
        assert db.query_all("SELECT v FROM a")[0]["v"] == "recovered"
