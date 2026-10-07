"""读取摘要时重新核对正文版本与引文，禁止历史自由摘要进入上下文。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal

from database.connection import Database
from utils.summary_evidence import EVIDENCE_VERSION, render_memory, text_hash, verify_evidence

SummaryMissingReason = Literal["no_data", "unverified_summary", "stale_summary"]


@dataclass(frozen=True)
class SummaryMemory:
    text: str = ""
    reason: SummaryMissingReason | None = None


class SummaryEvidenceRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, chapter_id: str, *, project_id: str | None = None) -> SummaryMemory:
        # 一次查询取得正文与证据快照，避免在两次查询间跨过写入事务。
        row = self._db.query_one(
            """SELECT c.project_id, c.content, c.summary, c.status, e.*
               FROM active_chapters c LEFT JOIN chapter_summary_evidence e
                 ON e.chapter_id = c.chapter_id WHERE c.chapter_id = ?""",
            (chapter_id,),
        )
        if row is None or row["status"] != "committed" or (
            project_id is not None and row["project_id"] != project_id
        ):
            return SummaryMemory(reason="no_data")
        if not str(row["summary"] or "").strip():
            return SummaryMemory(reason="no_data")
        if row["verification_version"] != EVIDENCE_VERSION:
            return SummaryMemory(reason="unverified_summary")
        if (text_hash(row["content"] or "") != row["source_content_hash"]
                or text_hash(row["summary"]) != row["summary_hash"]):
            return SummaryMemory(reason="stale_summary")
        try:
            evidence = verify_evidence(row["content"] or "", json.loads(row["evidence_json"]))
            memory = render_memory(evidence)
        except (ValueError, TypeError):
            return SummaryMemory(reason="stale_summary")
        if memory != row["memory_text"]:
            return SummaryMemory(reason="stale_summary")
        return SummaryMemory(text=memory)

    def list_volume(self, volume_id: str) -> list[dict]:
        """包括未核验章，便于来源清单明确显示记忆缺口。"""
        rows = self._db.query_all(
            "SELECT chapter_id, chapter_number, title FROM active_chapters "
            "WHERE volume_id = ? AND status = 'committed' ORDER BY chapter_number",
            (volume_id,),
        )
        return [{**dict(row), "memory": self.get(row["chapter_id"])} for row in rows]
