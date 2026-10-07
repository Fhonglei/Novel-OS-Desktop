"""postcommit_tasks 与 vector_outbox 的唯一生产写入口（规格第 16 章、26.6）。

## 为什么这里不经 StateManager

这两张表都不是 Canon：

- `postcommit_tasks` 是提交后闭环的任务队列状态，规格第 16 章明文要求
  「每一项都要独立容错，单项失败不得回滚已提交的章节」——它的写入
  必须能在章节提交事务之外独立发生，否则失败一项就得回滚整章。
- `vector_outbox` 是派生索引的待办队列。规格第 2 章把 Chroma 定为
  可删除、可重建的派生索引，不是事实源。

因此参照 `database/job_store.py` 的做法：运行控制事实自己有写入口，
刻意不依赖 StateManager。**唯一入队点是例外**——`postcommit_tasks` 与
章节 `vector_outbox` 的初次入队发生在 `StateManager.commit_chapter()`
的提交事务内（规格第 16 章「同一事务内写入 Canon，然后异步执行后处理」），
这里只负责入队之后的状态推进与重建。

本模块绝不写章节 Canon：不碰 chapters.content、bible_assets、
truth_events、fact_assertions。架构守卫测试钉住这一点。
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from database.connection import Database

logger = logging.getLogger("novel_os.postcommit")


class PostcommitStoreError(RuntimeError):
    """闭环任务队列的领域错误。面向用户的信息必须是中文（规格 23.1）。"""


class PostcommitTaskNotFoundError(PostcommitStoreError):
    def __init__(self, task_id: str) -> None:
        super().__init__(f"提交后闭环任务不存在：{task_id}")
        self.task_id = task_id


class PostcommitTaskStateError(PostcommitStoreError):
    """状态机拒绝的转换，例如重跑一个已成功的任务。"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class PostcommitStore:
    """闭环任务与派生索引队列的状态推进。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    # ---------- postcommit_tasks 读 ----------

    def get(self, task_id: str) -> dict[str, Any]:
        row = self._db.query_one(
            """
            SELECT t.*, c.project_id AS project_id
            FROM postcommit_tasks AS t
            JOIN chapters AS c ON c.chapter_id = t.chapter_id
            WHERE t.task_id = ?
            """,
            (task_id,),
        )
        if row is None:
            raise PostcommitTaskNotFoundError(task_id)
        return dict(row)

    def list_tasks(
        self,
        *,
        chapter_id: str | None = None,
        project_id: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """按章节、项目、状态过滤任务列表（规格 26.6 `GET /api/postcommit-tasks`）。"""
        conditions: list[str] = []
        params: list[Any] = []
        if chapter_id is not None:
            conditions.append("t.chapter_id = ?")
            params.append(chapter_id)
        if project_id is not None:
            conditions.append("c.project_id = ?")
            params.append(project_id)
        if status is not None:
            conditions.append("t.status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        rows = self._db.query_all(
            f"""
            SELECT t.*, c.project_id AS project_id
            FROM postcommit_tasks AS t
            JOIN chapters AS c ON c.chapter_id = t.chapter_id
            {where}
            ORDER BY t.created_at, t.task_id
            """,
            params,
        )
        return [dict(row) for row in rows]

    # ---------- postcommit_tasks 状态机 ----------

    def request_summary_rebuild(self, chapter_id: str) -> dict[str, Any] | None:
        """显式修复摘要证据；不重跑已核验摘要，不触碰其他九类任务。

        导入的已提交章节可能没有历史队列，所以允许只补建 summary 任务。
        校验与状态推进处于同一写事务，另一请求不能重置 running 任务。
        """
        from database.repositories.summary_evidence import SummaryEvidenceRepository

        with self._db.transaction():
            chapter = self._db.query_one(
                "SELECT status FROM active_chapters WHERE chapter_id = ?", (chapter_id,)
            )
            if chapter is None:
                raise PostcommitTaskNotFoundError(chapter_id)
            if chapter["status"] != "committed":
                raise PostcommitTaskStateError("请先确认提交正文，再生成供后续章节使用的摘要。")
            current = self._db.query_one(
                "SELECT task_id, status FROM postcommit_tasks WHERE chapter_id = ? AND task_type = 'summary'",
                (chapter_id,),
            )
            if current is not None and current["status"] == "running":
                raise PostcommitTaskStateError("这章的摘要正在重建，请等待完成。")
            if SummaryEvidenceRepository(self._db).get(chapter_id).reason is None:
                return None
            now = _now()
            if current is None:
                task_id = uuid4().hex
                self._db.execute(
                    "INSERT INTO postcommit_tasks (task_id, chapter_id, task_type, status, created_at, updated_at) "
                    "VALUES (?, ?, 'summary', 'pending', ?, ?)", (task_id, chapter_id, now, now),
                )
            else:
                task_id = current["task_id"]
                self._db.execute(
                    "UPDATE postcommit_tasks SET status = 'pending', updated_at = ? WHERE task_id = ?",
                    (now, task_id),
                )
            return self.get(task_id)

    def claim(self, task_id: str) -> bool:
        """pending/failed → running，并递增尝试次数。

        用带状态条件的 UPDATE 而非「先读后写」：条件写在 SQL 里，
        两个 worker 同时抢同一任务时只有一个能把 rowcount 变成 1，
        另一个拿到 0。读写分离的版本会让两个 worker 都看到 pending
        然后双双执行同一项后处理。
        """
        with self._db.transaction():
            affected = self._db.execute(
                """
                UPDATE postcommit_tasks
                SET status = 'running', attempt_count = attempt_count + 1, updated_at = ?
                WHERE task_id = ? AND status IN ('pending', 'failed')
                """,
                (_now(), task_id),
            )
        if affected == 0 and not self._exists(task_id):
            raise PostcommitTaskNotFoundError(task_id)
        return affected == 1

    def complete(self, task_id: str) -> None:
        """running → completed，并清除上一次的失败原因。"""
        with self._db.transaction():
            affected = self._db.execute(
                """
                UPDATE postcommit_tasks
                SET status = 'completed', last_error = NULL, updated_at = ?
                WHERE task_id = ? AND status = 'running'
                """,
                (_now(), task_id),
            )
        if affected == 0:
            current = self.get(task_id)
            raise PostcommitTaskStateError(
                f"任务当前状态为「{current['status']}」，只有正在执行的任务能标记为成功。"
            )

    def fail(self, task_id: str, error: str) -> None:
        """running → failed，保留失败原因供 UI 后台任务面板显示（规格 961 行）。"""
        message = error.strip() or "未提供失败原因。"
        with self._db.transaction():
            affected = self._db.execute(
                """
                UPDATE postcommit_tasks
                SET status = 'failed', last_error = ?, updated_at = ?
                WHERE task_id = ? AND status = 'running'
                """,
                (message[:4000], _now(), task_id),
            )
        if affected == 0:
            current = self.get(task_id)
            raise PostcommitTaskStateError(
                f"任务当前状态为「{current['status']}」，只有正在执行的任务能标记为失败。"
            )

    def request_retry(self, task_id: str) -> dict[str, Any]:
        """failed → pending（规格 26.6 `POST /api/postcommit-tasks/{id}/retry`）。

        已成功的任务不允许重跑：那会把一次成功的后处理重新变成待办，
        重复执行摘要或事实投影。正在执行的任务也不允许，避免并发双跑。
        `attempt_count` 刻意保留——它是「这一项试了几次」的审计信息。
        """
        current = self.get(task_id)
        if current["status"] == "completed":
            raise PostcommitTaskStateError(
                f"任务「{current['task_type']}」已经执行成功，不需要也不允许重跑。"
            )
        if current["status"] == "running":
            raise PostcommitTaskStateError(
                f"任务「{current['task_type']}」正在执行，请等它结束后再决定是否重跑。"
            )
        with self._db.transaction():
            self._db.execute(
                """
                UPDATE postcommit_tasks
                SET status = 'pending', updated_at = ?
                WHERE task_id = ? AND status IN ('pending', 'failed')
                """,
                (_now(), task_id),
            )
        return self.get(task_id)

    def _exists(self, task_id: str) -> bool:
        return (
            self._db.query_scalar(
                "SELECT 1 FROM postcommit_tasks WHERE task_id = ?", (task_id,)
            )
            is not None
        )

    # ---------- vector_outbox ----------

    def list_vector_ops(
        self,
        *,
        project_id: str | None = None,
        status: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        conditions: list[str] = []
        params: list[Any] = []
        if project_id is not None:
            conditions.append("project_id = ?")
            params.append(project_id)
        if status is not None:
            conditions.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        params.append(limit)
        rows = self._db.query_all(
            f"SELECT * FROM vector_outbox {where} ORDER BY created_at, outbox_id LIMIT ?",
            params,
        )
        return [dict(row) for row in rows]

    def claim_vector_op(self, outbox_id: str) -> bool:
        """pending/failed → processing，递增尝试次数。"""
        with self._db.transaction():
            affected = self._db.execute(
                """
                UPDATE vector_outbox
                SET status = 'processing', attempt_count = attempt_count + 1, updated_at = ?
                WHERE outbox_id = ? AND status IN ('pending', 'failed')
                """,
                (_now(), outbox_id),
            )
        return affected == 1

    def complete_vector_op(self, outbox_id: str) -> None:
        with self._db.transaction():
            self._db.execute(
                """
                UPDATE vector_outbox
                SET status = 'done', last_error = NULL, updated_at = ?
                WHERE outbox_id = ? AND status = 'processing'
                """,
                (_now(), outbox_id),
            )

    def fail_vector_op(self, outbox_id: str, error: str) -> None:
        message = (error.strip() or "未提供失败原因。")[:4000]
        with self._db.transaction():
            self._db.execute(
                """
                UPDATE vector_outbox
                SET status = 'failed', last_error = ?, updated_at = ?
                WHERE outbox_id = ? AND status = 'processing'
                """,
                (message, _now(), outbox_id),
            )

    def retry_vector_op(self, outbox_id: str) -> None:
        with self._db.transaction():
            self._db.execute(
                """
                UPDATE vector_outbox
                SET status = 'pending', updated_at = ?
                WHERE outbox_id = ? AND status = 'failed'
                """,
                (_now(), outbox_id),
            )

    def enqueue_vector_op(
        self,
        *,
        project_id: str,
        source_type: str,
        source_id: str,
        operation: str,
        now: str | None = None,
    ) -> str:
        """把一个向量索引意图排入队列，并合并同来源的 pending 意图。

        去重键是 `(project_id, source_type, source_id)`，故不会跨项目或跨来源
        合并。只替换尚未被消费的 `pending` 行：`done` 是执行历史，`failed`
        是可重试的失败记录，`processing` 已被执行器抢到，三者都绝不能删除。

        实现不用历史迁移里不存在的唯一索引：在同一 SQLite 写事务里先删除
        同键 pending 行，再插入一条新行。SQLite 的单 writer 与 BEGIN IMMEDIATE
        保证并发入队不会留下两个 pending 行。先删再插还让最后一次调用的
        `operation` 成为唯一待消费意图：upsert→delete 得 delete，delete→upsert
        得 upsert。
        """
        if operation not in ("upsert", "delete"):
            raise ValueError(f"向量队列操作只能是 upsert 或 delete，收到 {operation}。")
        timestamp = now or _now()
        with self._db.transaction():
            self._db.execute(
                """
                DELETE FROM vector_outbox
                WHERE project_id = ? AND source_type = ? AND source_id = ?
                  AND status = 'pending'
                """,
                (project_id, source_type, source_id),
            )
            outbox_id = uuid4().hex
            self._db.execute(
                """
                INSERT INTO vector_outbox
                    (outbox_id, project_id, source_type, source_id, operation,
                     status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (outbox_id, project_id, source_type, source_id, operation, timestamp, timestamp),
            )
        return outbox_id

    def enqueue_rebuild(self, project_id: str, sources: list[tuple[str, str]]) -> int:
        """为整库重建排入 upsert 任务（规格第 2 章：Chroma 可重建）。

        `sources` 是 (source_type, source_id) 列表，由调用方从 Canon 读出。
        每个来源都经 `enqueue_vector_op()`，所以与尚未消费的旧意图合并，
        重建不会无界累积 pending 行。重建只读 Canon、只写派生队列。
        """
        for source_type, source_id in sources:
            self.enqueue_vector_op(
                project_id=project_id,
                source_type=source_type,
                source_id=source_id,
                operation="upsert",
            )
        logger.info("项目 %s 排入或合并 %s 条向量重建任务", project_id, len(sources))
        return len(sources)

    def drop_pending_ops(self, project_id: str) -> int:
        """清掉一个项目尚未消费的队列项。

        删除派生索引时用：残留的 pending upsert 指向已被删掉的 collection，
        消费时只会反复失败。已 done 的历史记录保留作审计。
        """
        with self._db.transaction():
            return self._db.execute(
                """
                DELETE FROM vector_outbox
                WHERE project_id = ? AND status IN ('pending', 'failed', 'processing')
                """,
                (project_id,),
            )


__all__ = [
    "PostcommitStore",
    "PostcommitStoreError",
    "PostcommitTaskNotFoundError",
    "PostcommitTaskStateError",
]
