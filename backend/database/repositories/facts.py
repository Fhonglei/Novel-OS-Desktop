"""事实断言与事件访问（含 W27 candidate 事实受控端口）。

从原 `database/repositories.py` 按领域拆出，行为不变；设计约束见包的 `__init__.py`。
"""

from __future__ import annotations

from typing import Any

from database.connection import Database


class FactRepository:
    """事实断言与事件的只读访问（规格第 14 章）。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def get_active_facts(
        self, project_id: str, entity_id: str, *, as_of_chapter: int | None = None
    ) -> list[dict[str, Any]]:
        """取实体在指定章节时点的有效事实。

        规格 26.3 `GET /api/characters/{id}/facts`。

        时间旅行查询：valid_from <= N AND (valid_to IS NULL OR valid_to > N)。
        as_of_chapter 为 None 表示取当前最新状态。
        """
        if as_of_chapter is None:
            rows = self._db.query_all(
                """
                SELECT assertion_id, attribute, value, valid_from_chapter
                FROM fact_assertions
                WHERE project_id = ? AND entity_id = ? AND status = 'canon'
                  AND valid_to_chapter IS NULL
                ORDER BY attribute
                """,
                (project_id, entity_id),
            )
        else:
            rows = self._db.query_all(
                """
                SELECT assertion_id, attribute, value, valid_from_chapter
                FROM fact_assertions
                WHERE project_id = ? AND entity_id = ? AND status = 'canon'
                  AND valid_from_chapter <= ?
                  AND (valid_to_chapter IS NULL OR valid_to_chapter > ?)
                ORDER BY attribute
                """,
                (project_id, entity_id, as_of_chapter, as_of_chapter),
            )
        return [dict(row) for row in rows]

    def get_fact_value(
        self, project_id: str, entity_id: str, attribute: str, *, as_of_chapter: int | None = None
    ) -> str | None:
        """取单个属性的值。连续性检查的主要查询形态。"""
        facts = self.get_active_facts(project_id, entity_id, as_of_chapter=as_of_chapter)
        for fact in facts:
            if fact["attribute"] == attribute:
                return fact["value"]
        return None

    def list_events_for_chapter(self, chapter_id: str) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            """
            SELECT * FROM truth_events
            WHERE chapter_id = ?
            ORDER BY scene_index, created_at
            """,
            (chapter_id,),
        )
        return [dict(row) for row in rows]

    def list_open_conflicts(self, project_id: str) -> list[dict[str, Any]]:
        """未处理的冲突。

        规格 14.4：blocker 必须阻断提交。事实网关查这个。
        标记为 intentional 的不再返回。
        """
        rows = self._db.query_all(
            """
            SELECT * FROM fact_conflicts
            WHERE project_id = ? AND resolution = 'open'
            ORDER BY CASE severity
                       WHEN 'blocker' THEN 0 WHEN 'major' THEN 1 ELSE 2 END,
                     created_at
            """,
            (project_id,),
        )
        return [dict(row) for row in rows]
    def asset_refs(self, project_id: str) -> tuple[set[str], dict[str, str]]:
        """本项目有效设定的 (全部 asset_id, 唯一名字 → asset_id)。

        走 active_bible_assets 视图：事实不该挂到回收站里或已拒绝的设定上。

        重名的名字不进映射：两个「青岚宗」对应哪一个没有唯一答案，
        猜错会把事实挂到另一个实体上，比丢掉这条更难发现。
        """
        rows = self._db.query_all(
            "SELECT asset_id, name FROM active_bible_assets WHERE project_id = ?", (project_id,)
        )
        ids = {row["asset_id"] for row in rows}
        seen: dict[str, list[str]] = {}
        for row in rows:
            name = (row["name"] or "").strip()
            if name:
                seen.setdefault(name, []).append(row["asset_id"])
        return ids, {name: found[0] for name, found in seen.items() if len(found) == 1}

    def existing_event_ids(self, event_ids: list[str]) -> set[str]:
        if not event_ids:
            return set()
        placeholders = ", ".join("?" for _ in event_ids)
        return {
            row["event_id"]
            for row in self._db.query_all(
                f"SELECT event_id FROM truth_events WHERE event_id IN ({placeholders})",
                list(event_ids),
            )
        }

    def insert_candidate_events(
        self, *, events: list[dict[str, Any]], causes: list[tuple[str, str]]
    ) -> None:
        """写入草稿事件；status 固定为 candidate，绝不提升 Canon。"""
        with self._db.transaction():
            if events:
                self._db.execute_many(
                    """
                    INSERT OR IGNORE INTO truth_events
                        (event_id, project_id, chapter_id, scene_index, event_type,
                         subject_id, object_id, predicate, value_before, value_after,
                         timeline_position, confidence, source_span_start, source_span_end,
                         status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'candidate', ?)
                    """,
                    [
                        (
                            item["event_id"], item["project_id"], item["chapter_id"],
                            item.get("scene_index"), item["event_type"], item["subject_id"],
                            item.get("object_id"), item["predicate"], item.get("value_before"),
                            item.get("value_after"), item.get("timeline_position"),
                            item["confidence"], item["source_span_start"],
                            item["source_span_end"], item["created_at"],
                        )
                        for item in events
                    ],
                )
            if causes:
                self._db.execute_many(
                    """
                    INSERT OR IGNORE INTO truth_event_causes (event_id, caused_by_id)
                    VALUES (?, ?)
                    """,
                    causes,
                )

    def list_effective_assertions(self, project_id: str, chapter_number: int) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            """
            SELECT * FROM fact_assertions
            WHERE project_id = ? AND status = 'canon'
              AND valid_from_chapter <= ?
              AND (valid_to_chapter IS NULL OR valid_to_chapter > ?)
            ORDER BY entity_id, attribute
            """,
            (project_id, chapter_number, chapter_number),
        )
        return [dict(row) for row in rows]

    def list_assertion_sources(self, assertion_id: str) -> list[str]:
        rows = self._db.query_all(
            "SELECT event_id FROM fact_assertion_sources WHERE assertion_id = ? ORDER BY event_id",
            (assertion_id,),
        )
        return [row["event_id"] for row in rows]

    def create_conflict(self, conflict: dict[str, Any]) -> str:
        self._db.execute(
            """
            INSERT INTO fact_conflicts
                (conflict_id, project_id, chapter_id, conflict_type, severity,
                 description, new_event_id, existing_assertion_id, resolution,
                 resolution_reason, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', NULL, ?)
            """,
            (
                conflict["conflict_id"], conflict["project_id"], conflict["chapter_id"],
                conflict["conflict_type"], conflict["severity"], conflict["description"],
                conflict.get("new_event_id"), conflict.get("existing_assertion_id"),
                conflict["created_at"],
            ),
        )
        return conflict["conflict_id"]

    def find_conflict(self, *, project_id: str, chapter_id: str, conflict_type: str,
                      new_event_id: str | None, existing_assertion_id: str | None) -> dict[str, Any] | None:
        row = self._db.query_one(
            """
            SELECT * FROM fact_conflicts
            WHERE project_id = ? AND chapter_id = ? AND conflict_type = ?
              AND (new_event_id IS ? OR new_event_id = ?)
              AND (existing_assertion_id IS ? OR existing_assertion_id = ?)
            ORDER BY created_at DESC LIMIT 1
            """,
            (project_id, chapter_id, conflict_type, new_event_id, new_event_id,
             existing_assertion_id, existing_assertion_id),
        )
        return dict(row) if row else None

    def mark_conflict_intentional(self, conflict_id: str, reason: str, resolved_at: str) -> None:
        if not reason.strip():
            raise ValueError("有意为之例外必须记录原因。")
        affected = self._db.execute(
            """
            UPDATE fact_conflicts
            SET resolution = 'intentional', resolution_reason = ?, resolved_at = ?
            WHERE conflict_id = ? AND resolution = 'open'
            """,
            (reason, resolved_at, conflict_id),
        )
        if affected != 1:
            raise ValueError("冲突不存在或已处理，无法标记有意为之。")
