"""任务与提交后闭环任务的只读访问。

从原 `database/repositories.py` 按领域拆出，行为不变；设计约束见包的 `__init__.py`。
"""

from __future__ import annotations

import json
from typing import Any

from database.connection import Database


class JobRepository:
    """任务只读访问（规格 26.5）。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, job_id: str) -> dict[str, Any] | None:
        row = self._db.query_one("SELECT * FROM jobs WHERE job_id = ?", (job_id,))
        return dict(row) if row else None

    def list(
        self,
        *,
        project_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """分页读取任务及所属作品、章节名称；此类仍然只读。"""
        clauses: list[str] = []
        params: list[Any] = []
        if project_id is not None:
            clauses.append("jobs.project_id = ?")
            params.append(project_id)
        if status is not None:
            clauses.append("jobs.status = ?")
            params.append(status)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        total = int(self._db.query_scalar(f"SELECT COUNT(*) FROM jobs{where}", params) or 0)
        # LEFT JOIN 带出 dismissed_at（迁移 023 的 job_dismissals）。
        # 这个列表不按它过滤——划掉只影响首页待办，运行日志要能翻到所有任务；
        # 但要把值报出来，界面才能标出「这条已经划掉了」。
        # 名称一起读取，避免界面逐行请求；缺失或不属于本作品的章节不应隐藏任务。
        rows = self._db.query_all(
            f"SELECT jobs.*, d.dismissed_at, p.title AS project_title,"
            f" c.title AS chapter_title, c.chapter_number FROM jobs"
            f" LEFT JOIN job_dismissals AS d ON d.job_id = jobs.job_id"
            f" LEFT JOIN projects AS p ON p.project_id = jobs.project_id"
            f" LEFT JOIN chapters AS c ON c.chapter_id = jobs.chapter_id"
            f" AND c.project_id = jobs.project_id"
            f"{where} ORDER BY jobs.created_at DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        )
        return [dict(row) for row in rows], total

    def list_unfinished(self) -> list[dict[str, Any]]:
        """崩溃恢复：列出可续跑任务。

        规格 9.2：应用崩溃或退出后，重启必须能列出未完成任务并支持续跑。
        规格 26.5 `GET /api/jobs/unfinished`。
        """
        rows = self._db.query_all(
            """
            SELECT *
            FROM jobs
            WHERE status IN ('running', 'paused', 'awaiting_user')
            ORDER BY updated_at DESC
            """
        )
        return [dict(row) for row in rows]

    def list_findings(self, job_id: str, *, severity: str | None = None) -> list[dict[str, Any]]:
        sql = ("SELECT f.*, s.superseded_at, s.superseded_reason FROM findings f "
               "LEFT JOIN finding_supersessions s ON s.finding_id = f.finding_id WHERE f.job_id = ?")
        params: list[Any] = [job_id]
        if severity is not None:
            sql += " AND severity = ?"
            params.append(severity)
        sql += """ ORDER BY CASE severity
                     WHEN 'blocker' THEN 0 WHEN 'major' THEN 1 ELSE 2 END, created_at"""
        return [dict(row) for row in self._db.query_all(sql, params)]

    def list_findings_by_chapter(
        self,
        chapter_id: str,
        *,
        category: str | None = None,
        source_agent: str | None = None,
        include_resolved: bool = False,
        revision_round: int | None = None,
        source_candidate_id: str | None = None,
        source_draft_hash: str | None = None,
        unrecorded_version: bool = False,
    ) -> list[dict[str, Any]]:
        """某章的全部 findings，跨 job 汇总（右栏审校面板的数据源）。

        ## 为什么不能只按 job_id 查

        `list_findings` 是工作流内部视角：一次运行产出一批意见。但右栏面板
        的视角是「我现在打开的这一章有哪些待处理意见」——用户不知道也不该
        知道 job_id。一章可能被生成、审校、修订多轮，每轮一个 job，
        只查最后一个 job 会漏掉前几轮尚未解决的意见。

        默认排除已处理或已失效意见。换候选让意见失效，不会改写用户的
        resolved 决定；需要回看全部历史时显式传 `include_resolved=True`。

        `revision_round` 降序在前：同一处问题的最新一轮意见更准，
        旧轮次的表述可能已经被修订过程作废。
        """
        sql = ("SELECT f.*, s.superseded_at, s.superseded_reason, p.review_id, p.review_batch_id, "
               "p.source_candidate_id, p.source_draft_hash FROM findings f "
               "LEFT JOIN finding_supersessions s ON s.finding_id = f.finding_id "
               "LEFT JOIN finding_review_members m ON m.finding_id = f.finding_id "
               "LEFT JOIN finding_review_provenance p ON p.review_id = m.review_id WHERE f.chapter_id = ?")
        params: list[Any] = [chapter_id]
        if not include_resolved:
            sql += " AND f.resolved = 0 AND s.superseded_at IS NULL"
        if category is not None:
            sql += " AND f.category = ?"
            params.append(category)
        if source_agent is not None:
            sql += " AND f.source_agent = ?"
            params.append(source_agent)
        if revision_round is not None:
            sql += " AND f.revision_round = ?"
            params.append(revision_round)
        if source_candidate_id is not None:
            sql += " AND COALESCE(p.source_candidate_id, '') = ?"
            params.append(source_candidate_id)
        if source_draft_hash is not None:
            sql += " AND p.source_draft_hash = ?"
            params.append(source_draft_hash)
        if unrecorded_version:
            sql += " AND p.review_id IS NULL"
        sql += """ ORDER BY CASE f.severity
                     WHEN 'blocker' THEN 0 WHEN 'major' THEN 1 ELSE 2 END,
                   f.revision_round DESC, f.created_at"""
        return [dict(row) for row in self._db.query_all(sql, params)]

    def list_finding_review_rounds(
        self, chapter_id: str, *, include_history: bool = False,
    ) -> list[dict[str, Any]]:
        """返回实际完成轮次，包括零意见轮；不从意见数量推断查验覆盖。"""
        sql = (
            "SELECT r.*, p.review_batch_id, p.source_candidate_id, p.source_draft_hash, "
            "p.revision_round, p.checked_sources, p.superseded_at FROM finding_review_rounds r "
            "LEFT JOIN finding_review_provenance p ON p.review_id = r.review_id "
            "WHERE r.chapter_id = ?"
        )
        if not include_history:
            sql += (
                " AND p.superseded_at IS NULL AND (p.review_id IS NOT NULL OR NOT EXISTS "
                "(SELECT 1 FROM finding_review_rounds newer WHERE newer.job_id = r.job_id "
                "AND newer.completed_at > r.completed_at))"
            )
        sql += " ORDER BY r.completed_at DESC, r.review_id"
        result = []
        for row in self._db.query_all(sql, (chapter_id,)):
            item = dict(row)
            try:
                sources = json.loads(item.get("checked_sources") or "[]")
            except (TypeError, json.JSONDecodeError):
                sources = []
            item["checked_sources"] = [value for value in sources if isinstance(value, str)] if isinstance(sources, list) else []
            result.append(item)
        return result

    def count_blockers(self, job_id: str) -> int:
        """未解决的 blocker 数量。

        规格 17.2：门禁只看 blocker 数量与用户确认，
        不使用无法校准的百分制总分。
        """
        return int(
            self._db.query_scalar(
                """
                SELECT COUNT(*) FROM findings f
                WHERE job_id = ? AND severity = 'blocker' AND resolved = 0
                  AND NOT EXISTS (SELECT 1 FROM finding_supersessions s WHERE s.finding_id = f.finding_id)
                """,
                (job_id,),
            )
            or 0
        )


class PostcommitRepository:
    """提交后闭环任务只读访问（规格第 16 章、26.6）。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def list_for_chapter(self, chapter_id: str) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            "SELECT * FROM postcommit_tasks WHERE chapter_id = ? ORDER BY created_at",
            (chapter_id,),
        )
        return [dict(row) for row in rows]

    def list_pending(self, *, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            """
            SELECT * FROM postcommit_tasks
            WHERE status IN ('pending', 'failed')
            ORDER BY created_at
            LIMIT ?
            """,
            (limit,),
        )
        return [dict(row) for row in rows]

    def list_pending_vector_ops(self, *, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            """
            SELECT * FROM vector_outbox
            WHERE status IN ('pending', 'failed')
            ORDER BY created_at
            LIMIT ?
            """,
            (limit,),
        )
        return [dict(row) for row in rows]
