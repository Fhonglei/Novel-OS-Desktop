"""SQLite 连接管理。

规格依据：
- 最高原则 14：SQLite 是唯一事实源。
- 第 25 章：启用 WAL 模式与 FTS5。
- 第 23.1 节：数据库写入必须用事务，失败回滚并保留草稿。
- 第 9.6 节：检查点必须和章节、任务、运行日志在同一个 SQLite 文件、同一套事务里。

设计选择：**同步 sqlite3 + 单连接 + 可重入锁**，不用 aiosqlite。

理由：
1. 规格 9.6 要求检查点与业务数据同事务。跨 async/sync 边界维护一个事务
   会让代码难以推理，而这里的正确性比并发吞吐重要得多。
2. 自用单机桌面应用，只有一个用户在操作。本地 SQLite 的单次读写是微秒级，
   短暂占用事件循环可以接受。
3. FastAPI 对普通 `def` 端点会自动放进线程池执行，服务层不必写成 async。
4. LangGraph 的 Checkpointer 需要 async 方法，用 `asyncio.to_thread`
   包装同步实现即可（见 checkpointer.py）。

单连接而非连接池：SQLite 的写操作本来就是串行的（一个 writer），
连接池只在多读场景有意义。单连接 + 锁让事务边界清晰，也避免
「不同 to_thread 调用落到不同线程、拿到不同连接」导致事务被拆散。
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

logger = logging.getLogger("novel_os.database")


class Database:
    """本项目唯一的 SQLite 访问入口。

    不要在别处 `import sqlite3` 直连数据库。写操作只允许经 State Manager
    （规格最高原则 11），读操作经 Repository。
    """

    def __init__(self, db_path: Path | str) -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)

        # check_same_thread=False：FastAPI 的线程池与 asyncio.to_thread
        # 会在不同线程上调用同一个连接。安全性由下面的 _lock 保证。
        self._conn = sqlite3.connect(
            self._db_path,
            check_same_thread=False,
            # 关掉 Python 层的隐式事务管理，自己用 BEGIN 控制。
            # 默认的 isolation_level 会在 INSERT 前偷偷 BEGIN，
            # 让嵌套事务的行为难以预测。
            isolation_level=None,
            timeout=30.0,
        )
        # 可重入锁：transaction() 允许嵌套调用（外层已开事务时内层复用）。
        self._lock = threading.RLock()
        self._tx_depth = 0
        #: 正持有事务的线程 id。只给 `read_snapshot()` 的防误用检查用，
        #: 见那里的说明——它必须能区分「本线程在事务里」与「别的线程在事务里」。
        self._tx_thread: int | None = None
        self._maintenance = False

        self._configure()

    # ---------- 初始化配置 ----------

    def _configure(self) -> None:
        """连接级 PRAGMA 设置。每个新连接都要设，不会持久化到文件。"""
        cur = self._conn.cursor()

        # WAL 是持久化设置，写进数据库文件头，但重复设置无害。
        cur.execute("PRAGMA journal_mode=WAL")
        # 外键约束默认关闭，必须每个连接显式开。忘了开会让 ON DELETE CASCADE
        # 静默失效，留下悬空引用——这类错误极难排查。
        cur.execute("PRAGMA foreign_keys=ON")
        # NORMAL：崩溃时可能丢最后几个事务，但不会损坏数据库。
        # 自用单机场景下比 FULL 快得多（规格第 3 项设计记录已确定）。
        cur.execute("PRAGMA synchronous=NORMAL")
        # 让 SQLite 用内存做临时表与排序，避免在 C 盘临时目录落文件。
        cur.execute("PRAGMA temp_store=MEMORY")
        # 64 MiB 页缓存。负数表示 KiB 单位。
        cur.execute("PRAGMA cache_size=-65536")
        # busy_timeout 与 connect(timeout=) 等价，双写确保生效。
        cur.execute("PRAGMA busy_timeout=30000")

        cur.close()

        # 行以 sqlite3.Row 返回，支持按列名访问，比元组下标可读。
        self._conn.row_factory = sqlite3.Row

    # ---------- 属性 ----------

    @property
    def path(self) -> Path:
        return self._db_path

    @property
    def raw_connection(self) -> sqlite3.Connection:
        """原始连接。

        仅供迁移执行器与需要 executescript 的场景使用。
        业务代码用下面的 execute / query 方法。
        """
        return self._conn

    @property
    def lock(self) -> threading.RLock:
        """连接锁。

        迁移执行器需要在锁内做多步操作，因此暴露出来。
        业务代码不应直接用它——用 transaction()。
        """
        return self._lock

    # ---------- 事务 ----------

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """事务上下文。成功提交，异常回滚。

        可嵌套：内层不会真的开新事务（SQLite 不支持嵌套事务），
        而是复用外层的。只有最外层退出时才 COMMIT。

        这个设计让 State Manager 的原子提交可以调用多个内部方法，
        每个方法自己写 `with db.transaction():`，整体仍是一个事务
        （规格 9.6 要求检查点与业务数据同事务的关键）。

        用 IMMEDIATE 而非 DEFERRED：立刻取写锁，避免事务中途升级
        锁失败导致的 SQLITE_BUSY。自用单机没有并发争抢，代价为零。
        """
        with self._lock:
            if self._maintenance:
                raise RuntimeError("数据库正在安全恢复，暂不接受新的写入，请稍后重试。")
            outermost = self._tx_depth == 0
            if outermost:
                self._conn.execute("BEGIN IMMEDIATE")
                self._tx_thread = threading.get_ident()
            self._tx_depth += 1
            try:
                yield self._conn
            except Exception:
                self._tx_depth -= 1
                if outermost:
                    self._tx_thread = None
                    self._conn.execute("ROLLBACK")
                    logger.warning("事务已回滚")
                raise
            else:
                self._tx_depth -= 1
                if outermost:
                    self._tx_thread = None
                    self._conn.execute("COMMIT")

    @property
    def in_transaction(self) -> bool:
        """当前是否处于本类管理的事务中。"""
        return self._tx_depth > 0

    # ---------- 一致性快照读 ----------

    @contextmanager
    def read_snapshot(self) -> Iterator[sqlite3.Connection]:
        """开一条**独立只读连接**，在其上取一个一致性快照。

        ## 什么时候用它

        只用于「一次要读很多张表、且这些表之间必须互相一致」的场景，
        目前就是项目导出。普通读走 `query_all` / `query_one`。

        ## 为什么需要它

        原先导出的做法是 `with self._db.lock:` 然后在锁内跑几十条全表
        SELECT。锁是对的（要一致快照），但代价是**整个应用停住**：
        `transaction()`、`execute()`、`query_all()` 全都要同一把锁，于是
        导出期间前端所有轮询、编辑器自动保存、以及生成任务的检查点写入
        一起排队。用户看到的是「点了导出，界面全死了」，而且不报错——
        SQLite 的 `busy_timeout` 在这里完全不参与，因为排队发生在 Python
        层，最后由前端 fetch 超时报成「后端连接失败」，指向完全错误的方向。

        浏览器模式让这件事更糟：用户会开多个标签页，每页至少三四个轮询器。
        导出一独占锁，这些请求全堵在 FastAPI 的同步线程池里；线程池打满
        之后连异步端点（含 SSE）都拿不到调度，表现是「导出的时候连别的
        标签页也一起死」。

        WAL 的意义正在这里：**读不阻塞写，写不阻塞读**，前提是读用的是
        另一条连接。所以这里开新连接，而不是共用那条带锁的。

        ## 为什么用 BEGIN DEFERRED 而不是裸读

        不开事务时，每条 SELECT 各自看一个快照，几十条读之间可能夹着别人
        的提交——那正是导出最不能出的错（导出的章节是新的，事实是旧的）。
        `BEGIN DEFERRED` 在第一条 SELECT 时把快照定住，之后所有读都看同一
        个版本，且不取写锁、不阻塞 writer。

        ## 不许在事务里调用它

        独立连接看不到本线程外层事务里**尚未提交**的写入，会读到旧数据。
        这种错不会报错，只会静默产出一份不含刚写内容的归档，事后极难反查，
        所以这里直接拦掉——宁可抛异常。

        注意判断的是「**本线程**是否在事务中」：别的线程正在写是完全正常的，
        那恰恰是这个方法要支持的情形。
        """
        if self._tx_depth > 0 and self._tx_thread == threading.get_ident():
            raise RuntimeError(
                "read_snapshot() 不能在事务内调用：独立连接看不到本线程"
                "未提交的写入，会静默读到旧数据。请把快照读移到事务之外。"
            )

        conn = sqlite3.connect(
            self._db_path,
            check_same_thread=False,
            isolation_level=None,
            timeout=30.0,
        )
        try:
            # query_only 让「只读」由 SQLite 强制，不靠调用方自觉：
            # 这条连接不在 _lock 保护下，一旦有人在这里写就绕过了
            # 「State Manager 是唯一 Canon 写入口」（最高原则 11）。
            #
            # 不用 URI 的 mode=ro：WAL 需要能写 -shm/-wal 文件，
            # 真只读打开会在某些情形下直接失败。query_only 达到同样效果
            # 而不影响 WAL 自身的记账。
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA temp_store=MEMORY")
            conn.execute("PRAGMA busy_timeout=30000")
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN DEFERRED")
            try:
                yield conn
            finally:
                # 只读事务，COMMIT 与 ROLLBACK 等价；用 ROLLBACK 是因为
                # 它对「什么都没改」这件事更诚实，也不会因 query_only 报错。
                conn.execute("ROLLBACK")
        finally:
            # 必须关：读事务会把 WAL 钉在快照那一刻，不关会让 -wal 文件
            # 一直长下去（checkpoint 无法推进到比它更新的位置）。
            conn.close()

    @property
    def maintenance(self) -> bool:
        return self._maintenance

    def set_maintenance(self, enabled: bool) -> None:
        with self._lock:
            self._maintenance = enabled

    # ---------- 查询 ----------    # ---------- 查询 ----------

    def query_all(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            cur = self._conn.execute(sql, params)
            try:
                return cur.fetchall()
            finally:
                cur.close()

    def query_one(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> sqlite3.Row | None:
        with self._lock:
            cur = self._conn.execute(sql, params)
            try:
                return cur.fetchone()
            finally:
                cur.close()

    def query_scalar(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> Any:
        """取单行第一列。用于 COUNT(*)、EXISTS 之类。"""
        row = self.query_one(sql, params)
        return None if row is None else row[0]

    # ---------- 写入 ----------

    def execute(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> int:
        """执行单条写语句，返回受影响行数。"""
        with self._lock:
            # 检查放在锁内：`set_maintenance` 也在锁内改这个标志，锁外读会留
            # 一个窗口——恢复流程刚置位、而一条写入已经过了检查还没执行，
            # 于是那条写会落到正在被替换的库上。`transaction()` 一直是锁内查的，
            # 这两个入口的行为必须一致。
            if self._maintenance:
                raise RuntimeError("数据库正在安全恢复，暂不接受新的写入，请稍后重试。")
            cur = self._conn.execute(sql, params)
            try:
                return cur.rowcount
            finally:
                cur.close()

    def execute_many(self, sql: str, seq_params: Sequence[Sequence[Any]]) -> int:
        with self._lock:
            # 同 execute()：检查必须在锁内，理由见那里。
            if self._maintenance:
                raise RuntimeError("数据库正在安全恢复，暂不接受新的写入，请稍后重试。")
            cur = self._conn.executemany(sql, seq_params)
            try:
                return cur.rowcount
            finally:
                cur.close()

    def execute_script(self, script: str) -> None:
        """执行多语句脚本。

        注意 executescript 会隐式 COMMIT 当前事务，
        所以只在迁移场景用，不要在业务事务里调用。
        """
        with self._lock:
            self._conn.executescript(script)

    # ---------- 维护 ----------

    def backup_to(self, destination: Path | str) -> None:
        """用 SQLite online backup API 创建一致的数据库副本。

        不能直接复制 WAL 模式中的主 ``.db`` 文件：活动页可能仍在 ``-wal``。
        目标先写到 partial 路径、在副本上验证完整性后原子替换，失败不会留下
        看似可用的还原点。
        """
        target = Path(destination)
        partial = target.with_suffix(target.suffix + ".partial")
        target.parent.mkdir(parents=True, exist_ok=True)
        partial.unlink(missing_ok=True)
        with self._lock:
            # sqlite3.Connection.backup 能在 WAL 下创建一致快照；不必也不应
            # 在活跃事务中 checkpoint 后裸复制。
            destination_conn = sqlite3.connect(partial)
            try:
                self._conn.backup(destination_conn)
                result = destination_conn.execute("PRAGMA integrity_check").fetchall()
                if [row[0] for row in result] != ["ok"]:
                    raise RuntimeError("备份文件完整性校验失败。")
            finally:
                destination_conn.close()
        os.replace(partial, target)

    def foreign_key_check(self) -> list[str]:
        """检查所有外键约束，返回违规说明；空列表表示健康。"""
        rows = self.query_all("PRAGMA foreign_key_check")
        return ["|".join(str(value) for value in row) for row in rows]

    def checkpoint_wal(self) -> None:
        """把 WAL 内容合并回主库文件。"""
        with self._lock:
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def vacuum(self) -> None:
        """整理数据库文件。删除大量数据后回收空间。"""
        with self._lock:
            self._conn.execute("VACUUM")

    def integrity_check(self) -> list[str]:
        """完整性检查。返回问题列表，空列表表示健康。"""
        rows = self.query_all("PRAGMA integrity_check")
        results = [row[0] for row in rows]
        return [] if results == ["ok"] else results

    def close(self) -> None:
        with self._lock:
            if self._tx_depth != 0:
                logger.error(
                    "关闭数据库时仍有 %s 层未结束的事务，数据可能未提交。这是编程错误。",
                    self._tx_depth,
                )
            self._conn.close()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
