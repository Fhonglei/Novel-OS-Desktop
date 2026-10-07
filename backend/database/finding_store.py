"""审校意见的有效性记录；不写正文、设定或用户处理结论。"""

import json
from datetime import datetime, timezone
from typing import Any

from database.connection import Database


class FindingStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def active_for_draft(self, *, project_id: str, chapter_id: str,
                         draft_hash: str, finding_ids: list[str]) -> list[dict[str, Any]]:
        """读取当前正文的未处理意见，拒绝跨章、旧稿与已作废轮次混入修订。"""
        if not finding_ids:
            return []
        placeholders = ",".join("?" for _ in finding_ids)
        rows = self._db.query_all(
            "SELECT DISTINCT f.* FROM findings f "
            "JOIN jobs j ON j.job_id = f.job_id "
            "JOIN finding_review_members m ON m.finding_id = f.finding_id "
            "JOIN finding_review_provenance p ON p.review_id = m.review_id "
            "LEFT JOIN finding_supersessions s ON s.finding_id = f.finding_id "
            "WHERE j.project_id = ? AND f.chapter_id = ? AND p.source_draft_hash = ? "
            "AND p.superseded_at IS NULL AND s.finding_id IS NULL AND f.resolved = 0 "
            f"AND f.finding_id IN ({placeholders})",
            (project_id, chapter_id, draft_hash, *finding_ids),
        )
        by_id = {row["finding_id"]: dict(row) for row in rows}
        return [by_id[key] for key in dict.fromkeys(finding_ids) if key in by_id]

    def record_review(
        self,
        *,
        project_id: str,
        chapter_id: str | None,
        job_id: str,
        review_id: str,
        findings: list[dict[str, Any]],
        review_provenance: dict[str, Any] | None = None,
    ) -> None:
        """完整轮次原子落库；包括零意见轮次，普通重放不改作者决定或后续轮次。"""
        if not review_id:
            raise ValueError("审校轮次标识不能为空，未更新意见。")
        with self._db.transaction():
            job = self._db.query_one(
                "SELECT project_id, chapter_id FROM jobs WHERE job_id = ?", (job_id,),
            )
            if job is None or job["project_id"] != project_id:
                raise ValueError("审校任务与目标项目不匹配，未更新意见。")
            previous_ids = {
                row["finding_id"] for row in self._db.query_all(
                    "SELECT finding_id FROM findings WHERE job_id = ?", (job_id,),
                )
            }
            # 兼容尚未建章的纯规划图：没有任何意见时无需生成章节审阅数据。
            if not chapter_id or job["chapter_id"] != chapter_id:
                if not findings and not previous_ids and job["chapter_id"] is None:
                    return
                raise ValueError("审校任务与目标章节不匹配，未更新意见。")
            chapter = self._db.query_one(
                "SELECT project_id FROM chapters WHERE chapter_id = ?", (chapter_id,),
            )
            if chapter is None or chapter["project_id"] != project_id:
                raise ValueError("审校章节不属于当前项目，未更新意见。")
            completed = self._db.query_one(
                "SELECT job_id, chapter_id FROM finding_review_rounds WHERE review_id = ?", (review_id,),
            )
            if completed is not None:
                if completed["job_id"] != job_id or completed["chapter_id"] != chapter_id:
                    raise ValueError("审校轮次标识与任务不匹配，未更新意见。")
                return

            current_ids = {item["finding_id"] for item in findings}
            if len(current_ids) != len(findings) or any(not item for item in current_ids):
                raise ValueError("审校意见标识为空或重复，未更新意见。")
            for item in findings:
                if item.get("job_id") != job_id or item.get("chapter_id") != chapter_id:
                    raise ValueError("审校意见与任务或章节不匹配，未更新意见。")
                existing = self._db.query_one(
                    "SELECT job_id, chapter_id FROM findings WHERE finding_id = ?", (item["finding_id"],),
                )
                if existing is not None and (
                    existing["job_id"] != job_id or existing["chapter_id"] != chapter_id
                ):
                    raise ValueError("审校意见标识属于其他任务，未更新意见。")
            for source in {item["source_agent"] for item in findings}:
                if self._db.query_one("SELECT 1 FROM agents WHERE agent_id = ?", (source,)) is None:
                    raise ValueError(f"审校来源「{source}」未注册，未更新意见。")

            now = datetime.now(timezone.utc).isoformat()
            self._db.execute_many(
                "INSERT INTO findings (finding_id, job_id, chapter_id, source_agent, category, severity, "
                "finding_kind, span_start, span_end, description, evidence, suggestion, auto_fixable, "
                "resolved, revision_round, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?) "
                "ON CONFLICT(finding_id) DO NOTHING",
                [(
                    item["finding_id"], job_id, chapter_id, item["source_agent"], item["category"],
                    item["severity"], item["finding_kind"], item.get("span_start"), item.get("span_end"),
                    item["description"], item.get("evidence"), item.get("suggestion"),
                    int(item["auto_fixable"]), item["revision_round"], now,
                ) for item in findings],
            )
            self._db.execute_many(
                "INSERT OR IGNORE INTO finding_supersessions (finding_id, superseded_at, superseded_reason) "
                "VALUES (?, ?, ?)",
                [(finding_id, now, "新一轮审校已完成，本轮意见仅保留为历史。")
                 for finding_id in previous_ids.difference(current_ids)],
            )
            self._db.execute(
                "INSERT INTO finding_review_rounds (review_id, job_id, chapter_id, completed_at) VALUES (?, ?, ?, ?)",
                (review_id, job_id, chapter_id, now),
            )
            self._db.execute(
                "UPDATE finding_review_provenance SET superseded_at = ? "
                "WHERE superseded_at IS NULL AND review_id IN "
                "(SELECT review_id FROM finding_review_rounds WHERE job_id = ? AND review_id != ?)",
                (now, job_id, review_id),
            )
            if review_provenance is not None:
                self._db.execute(
                    "INSERT INTO finding_review_provenance "
                    "(review_id, review_batch_id, source_candidate_id, source_draft_hash, revision_round, checked_sources) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (review_id, review_provenance["review_batch_id"], review_provenance.get("source_candidate_id"),
                     review_provenance["source_draft_hash"], review_provenance["revision_round"],
                     json.dumps(review_provenance.get("checked_sources", []), ensure_ascii=False)),
                )
                self._db.execute_many(
                    "INSERT OR IGNORE INTO finding_review_members (finding_id, review_id) VALUES (?, ?)",
                    [(item["finding_id"], review_id) for item in findings],
                )

    def supersede_for_job(self, job_id: str, *, reason: str) -> None:
        """候选切换后保留历史意见，停止把旧稿问题当作当前稿待办。"""
        with self._db.transaction():
            now = datetime.now(timezone.utc).isoformat()
            self._db.execute(
                "INSERT OR IGNORE INTO finding_supersessions (finding_id, superseded_at, superseded_reason) "
                "SELECT finding_id, ?, ? FROM findings WHERE job_id = ?",
                (now, reason, job_id),
            )
            self._db.execute(
                "UPDATE finding_review_provenance SET superseded_at = ? "
                "WHERE superseded_at IS NULL AND review_id IN "
                "(SELECT review_id FROM finding_review_rounds WHERE job_id = ?)",
                (now, job_id),
            )
