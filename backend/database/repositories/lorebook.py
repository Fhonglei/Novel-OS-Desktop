"""Lorebook 只读访问。

从原 `database/repositories.py` 按领域拆出，行为不变；设计约束见包的 `__init__.py`。
"""

from __future__ import annotations

from typing import Any

from database.connection import Database


class LorebookRepository:
    """Lorebook 只读访问（规格 11.1、11.2）。

    规格 11.2 给了两条注入路径，第 3 项「标签命中的 Lorebook 按 weight 降序」
    与第 4 项「always_on 的 Lorebook 按 weight 降序」。两者都在这里，
    且都按 weight 降序返回——Context Builder 直接按返回顺序注入。
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    def _to_dict(self, row: Any) -> dict[str, Any]:
        entry = dict(row)
        tags = self._db.query_all(
            "SELECT tag FROM lorebook_tags WHERE entry_id = ? ORDER BY tag",
            (row["entry_id"],),
        )
        entry["tags"] = [t["tag"] for t in tags]
        entry["always_on"] = bool(entry["always_on"])
        entry["enabled"] = bool(entry["enabled"])
        return entry

    def get(self, entry_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            "SELECT * FROM lorebook_entries WHERE entry_id = ?", (entry_id,)
        )
        return self._to_dict(row) if row else None

    def list_by_project(
        self, project_id: str, *, enabled_only: bool = False
    ) -> list[dict[str, Any]]:
        """项目内全部条目，按 weight 降序。

        管理界面要看到禁用的条目（否则用户找不到自己停用过什么），
        所以 `enabled_only` 默认 False。Context Builder 传 True。
        """
        sql = "SELECT * FROM lorebook_entries WHERE project_id = ?"
        params: list[Any] = [project_id]
        if enabled_only:
            sql += " AND enabled = 1"
        # 末位按 title 排序让同权重条目的顺序稳定——否则两次组装可能
        # 产生不同的 content_hash，缓存与复现都会失效。
        sql += " ORDER BY weight DESC, title"
        return [self._to_dict(row) for row in self._db.query_all(sql, params)]

    def find_by_tags(
        self,
        project_id: str,
        tags: list[str],
        *,
        enabled_only: bool = True,
    ) -> list[dict[str, Any]]:
        """标签命中的条目，按 weight 降序（规格 11.2 第 3 项）。

        命中任一标签即返回（OR 语义）：本章出场角色的标签是并集，
        要求全部命中会让绝大多数条目落空。
        """
        cleaned = sorted({t.strip() for t in tags if t and t.strip()})
        if not cleaned:
            return []

        placeholders = ",".join("?" for _ in cleaned)
        sql = f"""
            SELECT e.* FROM lorebook_entries AS e
            JOIN lorebook_tags AS t ON t.entry_id = e.entry_id
            WHERE e.project_id = ? AND t.tag IN ({placeholders})
        """
        params: list[Any] = [project_id, *cleaned]
        if enabled_only:
            sql += " AND e.enabled = 1"
        sql += " GROUP BY e.entry_id ORDER BY e.weight DESC, e.title"

        return [self._to_dict(row) for row in self._db.query_all(sql, params)]

    def list_always_on(
        self, project_id: str, *, enabled_only: bool = True
    ) -> list[dict[str, Any]]:
        """常驻注入的条目，按 weight 降序（规格 11.2 第 4 项）。"""
        sql = "SELECT * FROM lorebook_entries WHERE project_id = ? AND always_on = 1"
        params: list[Any] = [project_id]
        if enabled_only:
            sql += " AND enabled = 1"
        sql += " ORDER BY weight DESC, title"
        return [self._to_dict(row) for row in self._db.query_all(sql, params)]

    def list_tags(self, project_id: str) -> list[dict[str, Any]]:
        """项目内的 Lorebook 标签及使用次数。"""
        rows = self._db.query_all(
            """
            SELECT t.tag AS tag, COUNT(*) AS entry_count
            FROM lorebook_tags AS t
            JOIN lorebook_entries AS e ON e.entry_id = t.entry_id
            WHERE e.project_id = ?
            GROUP BY t.tag
            ORDER BY entry_count DESC, t.tag
            """,
            (project_id,),
        )
        return [dict(row) for row in rows]

    def count_by_project(self, project_id: str) -> dict[str, int]:
        row = self._db.query_one(
            """
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN enabled = 1 THEN 1 ELSE 0 END) AS enabled_count,
                   SUM(CASE WHEN always_on = 1 AND enabled = 1 THEN 1 ELSE 0 END)
                       AS always_on_count
            FROM lorebook_entries WHERE project_id = ?
            """,
            (project_id,),
        )
        return {
            "total": int(row["total"] or 0),
            "enabled": int(row["enabled_count"] or 0),
            "always_on": int(row["always_on_count"] or 0),
        }
