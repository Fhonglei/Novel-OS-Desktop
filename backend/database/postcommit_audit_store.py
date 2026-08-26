"""提交后任务执行审计的追加写入口（迁移 012、规格第 16 章）。

## 这不是事实源

审计记录的是「那次执行做了什么」，不是「小说里有什么」。三条纪律：

1. **只追加，不更新、不删除。** 没有 UPDATE 也没有 DELETE 方法——
   改写审计等于伪造执行历史。
2. **不参与 Canon 判定，也不进 ContextPacket。** 章节摘要的事实源是
   `chapters.summary`，节奏指标是 `chapter_metrics`，Canon 变更是
   `bible_assets` / `truth_events` / `fact_assertions`。整张审计表删掉，
   这些一个字节都不变。
3. **不写任何 Canon 表。** 本模块只写 `postcommit_task_audits`。

## 为什么与 PostcommitStore 分开

`PostcommitStore` 有一条守卫：它的写语句只允许出现 `postcommit_tasks` 与
`vector_outbox`（tests/test_phase9_architecture_guards.py 的
`test_postcommit_store_only_writes_queue_tables`）。把审计写进那里就得放宽
那条守卫。审计与队列是两件事——队列是「还要做什么」，审计是「做过什么」，
分成两个入口比放宽一条既有边界更合适。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from database.connection import Database

logger = logging.getLogger("novel_os.postcommit_audit")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _encode(payload: dict[str, Any] | None) -> str:
    """结构化载荷编码。

    `sort_keys=True` 让同样的内容得到同样的字节，测试可以直接比较，
    也便于人工 diff 两次尝试的差异。
    """
    return json.dumps(payload or {}, ensure_ascii=False, sort_keys=True, default=str)


@dataclass
class TaskAuditDraft:
    """一次任务执行的审计草稿，由 handler 逐步填充。

    handler 不直接写库：它只往 `summary` 与 `written` 里记录事实，
    由 `PostcommitService` 在任务状态转换的同一时刻落库。这样
    「任务变 completed」与「写出成功审计」不会只发生一半。

    Attributes:
        summary: 结构化执行结果摘要。不是自由文本日志。
        written: 实际写入或更新了什么。键是表名或数据载体名，
            值是受影响的键、条数或摘要——用于回答「这次到底改了什么」。
        started_at: 执行开始时间，构造时即固定。
    """

    summary: dict[str, Any] = field(default_factory=dict)
    written: dict[str, Any] = field(default_factory=dict)
    started_at: str = field(default_factory=_now)

    def note(self, payload: dict[str, Any]) -> None:
        """记录一段结构化结果摘要。"""
        self.summary.update(payload)

    def wrote(self, target: str, detail: Any) -> None:
        """记录一处实际写入。

        `target` 用表名或数据载体名（如 `chapters.summary`），
        `detail` 用受影响的键或条数，不放整段正文——审计不复制正文。
        """
        self.written[target] = detail


class PostcommitAuditStore:
    """`postcommit_task_audits` 的唯一写入口。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def record(
        self,
        *,
        task_id: str,
        task_type: str,
        project_id: str,
        chapter_id: str,
        outcome: str,
        attempt_no: int,
        draft: TaskAuditDraft,
        error_message: str | None = None,
    ) -> str:
        """追加一条执行审计，返回 audit_id。

        与迁移 012 的 CHECK 对齐：成功不带失败原因，失败必须带原因。
        这里先在 Python 侧归一化，让错误信息是中文而不是 SQLite 的约束报错
        （规格 23.1）。

        Args:
            attempt_no: 该次执行时的 `postcommit_tasks.attempt_count`。
                retry 之后 attempt_count 会递增，因此两次执行写出的审计
                天然可区分，而不是互相覆盖。
        """
        if outcome not in ("success", "failed"):
            raise ValueError(f"审计结果只能是 success 或 failed，收到 {outcome}。")
        if outcome == "success" and error_message:
            raise ValueError("成功的任务不得携带失败原因，审计不允许混合状态。")
        if outcome == "failed" and not (error_message or "").strip():
            raise ValueError("失败的任务必须写明原因（规格 23.1 不允许静默失败）。")

        audit_id = uuid4().hex
        with self._db.transaction():
            self._db.execute(
                """
                INSERT INTO postcommit_task_audits
                    (audit_id, task_id, task_type, project_id, chapter_id, outcome,
                     attempt_no, summary_json, written_json, error_message,
                     started_at, finished_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    audit_id,
                    task_id,
                    task_type,
                    project_id,
                    chapter_id,
                    outcome,
                    max(int(attempt_no), 1),
                    _encode(draft.summary),
                    # 失败的任务没有写入，written 一律记空对象——
                    # 留下半截写入记录会让人以为它部分成功了。
                    _encode(draft.written if outcome == "success" else {}),
                    (error_message or "").strip()[:4000] or None,
                    draft.started_at,
                    _now(),
                ),
            )
        logger.info(
            "提交后任务审计已记录：task=%s(%s) 第 %s 次尝试 结果=%s",
            task_id, task_type, attempt_no, outcome,
        )
        return audit_id

    # ---------- 读取（可查询是本表存在的理由） ----------

    def list_audits(
        self,
        *,
        task_id: str | None = None,
        chapter_id: str | None = None,
        project_id: str | None = None,
        task_type: str | None = None,
        outcome: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """按任务、章节、项目、类型、结果查询审计。

        `summary_json` 与 `written_json` 解码成 `summary` / `written` 返回，
        调用方拿到的是结构化对象而不是 JSON 字符串。
        """
        conditions: list[str] = []
        params: list[Any] = []
        for column, value in (
            ("task_id", task_id),
            ("chapter_id", chapter_id),
            ("project_id", project_id),
            ("task_type", task_type),
            ("outcome", outcome),
        ):
            if value is not None:
                conditions.append(f"{column} = ?")
                params.append(value)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        params.append(max(int(limit), 1))
        rows = self._db.query_all(
            f"""
            SELECT * FROM postcommit_task_audits
            {where}
            ORDER BY finished_at DESC, audit_id DESC
            LIMIT ?
            """,
            params,
        )
        results: list[dict[str, Any]] = []
        for row in rows:
            record = dict(row)
            record["summary"] = _decode(record.pop("summary_json"))
            record["written"] = _decode(record.pop("written_json"))
            results.append(record)
        return results

    def latest_audit(self, task_id: str) -> dict[str, Any] | None:
        """该任务最近一次执行的审计。没有执行过则为 None。"""
        found = self.list_audits(task_id=task_id, limit=1)
        return found[0] if found else None


def _decode(raw: Any) -> dict[str, Any]:
    """审计载荷解码。读不出结构就原样带出，绝不静默丢内容。"""
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {"_unparsed": str(raw)}
    return value if isinstance(value, dict) else {"_value": value}


__all__ = ["PostcommitAuditStore", "TaskAuditDraft"]
