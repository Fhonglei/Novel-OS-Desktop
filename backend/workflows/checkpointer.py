"""自定义 Checkpointer：把 LangGraph 检查点写入本项目的表。

规格依据：第 9.6 节（硬性要求）。

> 不直接使用 `langgraph-checkpoint-sqlite` 的默认表结构。
> 实现自己的 Checkpointer 类，继承 LangGraph 的 checkpoint 基类接口，
> 内部读写本项目的 `workflow_checkpoints` 表。
> 理由：检查点必须和章节、任务、运行日志在同一个 SQLite 文件、同一套事务里，
> 否则崩溃恢复会出现检查点与业务数据不一致。

基类位于 vendor 源码
`langgraph\\libs\\checkpoint\\langgraph\\checkpoint\\base\\__init__.py:176`，
在独立子包 `libs/checkpoint` 内，不在 `libs/langgraph` 里——
这也是 requirements.txt 必须显式声明 `langgraph-checkpoint==4.2.0` 的原因。

## 同步实现 + 线程包装

本项目的 Database 是同步的（见 connection.py 的设计说明）。
LangGraph 需要 async 方法，因此异步版本用 `asyncio.to_thread` 包装同步实现。

单次检查点读写是一条 SQL，微秒级，放线程池没有额外开销。
关键收益是：同步实现能被 State Manager 的事务直接包住，
这正是规格 9.6 要求的「同一套事务」。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator, Sequence
from datetime import datetime, timezone
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
    get_serializable_checkpoint_metadata,
)

from database.connection import Database

logger = logging.getLogger("novel_os.checkpointer")


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class NovelOSCheckpointer(BaseCheckpointSaver[int]):
    """读写 `workflow_checkpoints` 与 `workflow_checkpoint_writes` 的 Checkpointer。

    泛型参数是 `int`：沿用基类默认的整数版本号自增
    （`get_next_version` 不覆写）。
    """

    def __init__(self, db: Database, *, job_id: str | None = None) -> None:
        # 基类的 __init__ 会包装 serde（maybe_add_typed_methods）。
        super().__init__()
        self._db = db
        self._job_id = job_id

    # ========================================================================
    # 内部工具
    # ========================================================================

    @staticmethod
    def _thread_id(config: RunnableConfig) -> str:
        thread_id = config.get("configurable", {}).get("thread_id")
        if not thread_id:
            raise ValueError(
                "config 缺少 configurable.thread_id。"
                "调用图时必须传 {'configurable': {'thread_id': ...}}，"
                "否则检查点无法定位。"
            )
        return str(thread_id)

    @staticmethod
    def _checkpoint_ns(config: RunnableConfig) -> str:
        return config.get("configurable", {}).get("checkpoint_ns", "") or ""

    def _make_config(
        self, thread_id: str, checkpoint_ns: str, checkpoint_id: str
    ) -> RunnableConfig:
        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint_id,
            }
        }

    def _load_pending_writes(
        self, thread_id: str, checkpoint_ns: str, checkpoint_id: str
    ) -> list[tuple[str, str, Any]]:
        """读取某个检查点的 pending writes。

        返回 PendingWrite 三元组列表：(task_id, channel, value)。
        按 (task_id, idx) 排序，保证重放顺序稳定。
        """
        rows = self._db.query_all(
            """
            SELECT task_id, channel, value_type, value_blob
            FROM workflow_checkpoint_writes
            WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?
            ORDER BY task_id, idx
            """,
            (thread_id, checkpoint_ns, checkpoint_id),
        )
        return [
            (
                row["task_id"],
                row["channel"],
                self.serde.loads_typed((row["value_type"], row["value_blob"])),
            )
            for row in rows
        ]

    def _row_to_tuple(self, row: Any) -> CheckpointTuple:
        """把数据库行还原成 CheckpointTuple。"""
        thread_id = row["thread_id"]
        checkpoint_ns = row["checkpoint_ns"]
        checkpoint_id = row["checkpoint_id"]

        checkpoint: Checkpoint = self.serde.loads_typed(
            (row["checkpoint_type"], row["checkpoint_blob"])
        )
        metadata: CheckpointMetadata = self.serde.loads_typed(
            (row["metadata_type"], row["metadata_blob"])
        )

        parent_config = (
            self._make_config(thread_id, checkpoint_ns, row["parent_checkpoint_id"])
            if row["parent_checkpoint_id"]
            else None
        )

        return CheckpointTuple(
            config=self._make_config(thread_id, checkpoint_ns, checkpoint_id),
            checkpoint=checkpoint,
            metadata=metadata,
            parent_config=parent_config,
            pending_writes=self._load_pending_writes(thread_id, checkpoint_ns, checkpoint_id),
        )

    # ========================================================================
    # 同步接口
    # ========================================================================

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        """取检查点。

        config 里给了 checkpoint_id 就取指定的，没给就取该 thread 最新的。

        checkpoint_id 是 uuid6，单调递增（基类 Checkpoint.id 的文档明确保证），
        所以 ORDER BY checkpoint_id DESC 就是按时间倒序。
        """
        thread_id = self._thread_id(config)
        checkpoint_ns = self._checkpoint_ns(config)
        checkpoint_id = get_checkpoint_id(config)

        if checkpoint_id:
            row = self._db.query_one(
                """
                SELECT * FROM workflow_checkpoints
                WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?
                """,
                (thread_id, checkpoint_ns, checkpoint_id),
            )
        else:
            row = self._db.query_one(
                """
                SELECT * FROM workflow_checkpoints
                WHERE thread_id = ? AND checkpoint_ns = ?
                ORDER BY checkpoint_id DESC
                LIMIT 1
                """,
                (thread_id, checkpoint_ns),
            )

        return self._row_to_tuple(row) if row is not None else None

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,  # noqa: A002 - 基类签名
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        """列检查点，按 checkpoint_id 倒序（最新在前）。

        filter 按 metadata 字段过滤。这里在 Python 侧过滤而不是用
        SQL 的 json_extract：metadata 是 msgpack 二进制，SQL 读不了。
        自用单机场景下检查点数量有限，可接受。
        """
        conditions: list[str] = []
        params: list[Any] = []

        if config is not None:
            conditions.append("thread_id = ?")
            params.append(self._thread_id(config))
            conditions.append("checkpoint_ns = ?")
            params.append(self._checkpoint_ns(config))

        if before is not None:
            before_id = get_checkpoint_id(before)
            if before_id:
                conditions.append("checkpoint_id < ?")
                params.append(before_id)

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        sql = f"SELECT * FROM workflow_checkpoints {where} ORDER BY checkpoint_id DESC"

        rows = self._db.query_all(sql, params)

        yielded = 0
        for row in rows:
            candidate = self._row_to_tuple(row)

            if filter:
                metadata = candidate.metadata or {}
                if any(metadata.get(key) != value for key, value in filter.items()):
                    continue

            yield candidate
            yielded += 1
            if limit is not None and yielded >= limit:
                return

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        """写检查点。

        父检查点取自传入 config 的 checkpoint_id——LangGraph 在推进一步时
        传的 config 指向上一个检查点，新检查点的 id 在 checkpoint["id"] 里。
        """
        thread_id = self._thread_id(config)
        checkpoint_ns = self._checkpoint_ns(config)
        checkpoint_id = checkpoint["id"]
        parent_checkpoint_id = get_checkpoint_id(config)

        checkpoint_type, checkpoint_blob = self.serde.dumps_typed(checkpoint)

        # 用 get_serializable_checkpoint_metadata 而不是直接 dumps metadata：
        # 它会剥掉 metadata["writes"]（体积大且可从 writes 表重建）、
        # 合并 config 里的附加字段、清掉 NUL 字符。
        # 基类在 base/__init__.py:778 提供。
        serializable_metadata = get_serializable_checkpoint_metadata(config, metadata)
        metadata_type, metadata_blob = self.serde.dumps_typed(serializable_metadata)

        with self._db.transaction():
            self._db.execute(
                """
                INSERT OR REPLACE INTO workflow_checkpoints
                    (thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                     checkpoint_type, checkpoint_blob, metadata_type, metadata_blob,
                     job_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                 checkpoint_type, checkpoint_blob, metadata_type, metadata_blob,
                 self._job_id, _utcnow_iso()),
            )

        return self._make_config(thread_id, checkpoint_ns, checkpoint_id)

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        """写中间结果。

        关键细节：特殊写入的 idx 必须取 WRITES_IDX_MAP 里的负值，不能用列表下标。
        映射是 {'__error__': -1, '__scheduled__': -2, '__interrupt__': -3, '__resume__': -4}
        （基类 base/__init__.py:795）。

        若用下标，`__interrupt__` 写入会和普通 channel 的第 0 条撞主键，
        人审网关的中断状态就会被覆盖——这正是规格 9.5 要求的
        「interrupt / 中断恢复」能否工作的关键。
        """
        if not writes:
            return

        thread_id = self._thread_id(config)
        checkpoint_ns = self._checkpoint_ns(config)
        checkpoint_id = get_checkpoint_id(config)
        if not checkpoint_id:
            raise ValueError(
                "put_writes 的 config 缺少 checkpoint_id。"
                "这是 LangGraph 内部调用错误，不应由业务代码触发。"
            )

        now = _utcnow_iso()
        rows: list[tuple[Any, ...]] = []
        for index, (channel, value) in enumerate(writes):
            value_type, value_blob = self.serde.dumps_typed(value)
            rows.append(
                (
                    thread_id, checkpoint_ns, checkpoint_id, task_id,
                    WRITES_IDX_MAP.get(channel, index),
                    channel, value_type, value_blob, task_path, now,
                )
            )

        with self._db.transaction():
            self._db.execute_many(
                """
                INSERT OR REPLACE INTO workflow_checkpoint_writes
                    (thread_id, checkpoint_ns, checkpoint_id, task_id, idx,
                     channel, value_type, value_blob, task_path, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )

    def delete_thread(self, thread_id: str) -> None:
        """删除某个 thread 的全部检查点与写入。

        用于放弃一次生成任务后清理。业务数据（章节草稿、Findings）
        不在这里删——那是 State Manager 的职责，且规格第 6 章要求
        「取消任务后保留草稿和运行日志」。
        """
        with self._db.transaction():
            self._db.execute(
                "DELETE FROM workflow_checkpoint_writes WHERE thread_id = ?", (thread_id,)
            )
            self._db.execute(
                "DELETE FROM workflow_checkpoints WHERE thread_id = ?", (thread_id,)
            )

    # ========================================================================
    # 异步接口：包装同步实现
    # ========================================================================

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await asyncio.to_thread(self.get_tuple, config)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,  # noqa: A002 - 基类签名
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        """异步列检查点。

        同步 list() 是生成器，逐条查 pending_writes。这里一次性物化成列表
        再逐个 yield：避免在 to_thread 与事件循环之间反复切换。
        检查点数量有限，内存代价可忽略。
        """
        def _collect() -> list[CheckpointTuple]:
            return list(self.list(config, filter=filter, before=before, limit=limit))

        for item in await asyncio.to_thread(_collect):
            yield item

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id: str) -> None:
        await asyncio.to_thread(self.delete_thread, thread_id)
