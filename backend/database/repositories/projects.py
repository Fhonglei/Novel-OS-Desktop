"""项目与卷只读访问。

从原 `database/repositories.py` 按领域拆出，行为不变；设计约束见包的 `__init__.py`。
"""

from __future__ import annotations

from typing import Any

from database.connection import Database


class ProjectRepository:
    """项目与卷的只读访问（规格 26.2、29.2）。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, project_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            """SELECT p.*, COALESCE(pv.is_hidden, 0) AS is_hidden
               FROM projects p LEFT JOIN project_visibility pv ON pv.project_id = p.project_id
               WHERE p.project_id = ?""", (project_id,)
        )
        return dict(row) if row else None

    def exists(self, project_id: str) -> bool:
        return (
            self._db.query_one("SELECT 1 FROM projects WHERE project_id = ?", (project_id,))
            is not None
        )

    def list_all(self, *, include_hidden: bool = False) -> list[dict[str, Any]]:
        """项目列表（规格 26.2 `GET /api/projects`）。

        带上卷数、章节数与已提交字数——项目列表页需要这些概览数字，
        让前端对每个项目再查三次是不必要的往返。
        """
        rows = self._db.query_all(
            """
            SELECT p.*, COALESCE(pv.is_hidden, 0) AS is_hidden,
                   (SELECT COUNT(*) FROM volumes WHERE project_id = p.project_id)
                       AS volume_count,
                   (SELECT COUNT(*) FROM active_chapters WHERE project_id = p.project_id)
                       AS chapter_count,
                   (SELECT COUNT(*) FROM active_chapters
                        WHERE project_id = p.project_id AND status = 'committed')
                       AS committed_chapter_count,
                   (SELECT COALESCE(SUM(word_count), 0) FROM active_chapters
                        WHERE project_id = p.project_id AND status = 'committed')
                       AS committed_word_count
            FROM projects AS p
            LEFT JOIN project_visibility pv ON pv.project_id = p.project_id
            WHERE (? OR COALESCE(pv.is_hidden, 0) = 0)
            ORDER BY p.updated_at DESC
            """, (int(include_hidden),)
        )
        return [dict(row) for row in rows]

    def get_stats(self, project_id: str) -> dict[str, Any]:
        """单个项目的概览统计。"""
        row = self._db.query_one(
            """
            SELECT
                (SELECT COUNT(*) FROM volumes WHERE project_id = ?) AS volume_count,
                (SELECT COUNT(*) FROM active_chapters WHERE project_id = ?) AS chapter_count,
                (SELECT COUNT(*) FROM active_chapters WHERE project_id = ? AND status = 'committed')
                    AS committed_chapter_count,
                (SELECT COALESCE(SUM(word_count), 0) FROM active_chapters
                     WHERE project_id = ? AND status = 'committed') AS committed_word_count,
                (SELECT COUNT(*) FROM active_bible_assets WHERE project_id = ?) AS asset_count,
                (SELECT COUNT(*) FROM active_bible_assets
                     WHERE project_id = ? AND status = 'candidate') AS pending_proposal_count
            """,
            (project_id,) * 6,
        )
        return dict(row) if row else {}

    def list_volumes(self, project_id: str) -> list[dict[str, Any]]:
        """卷列表（规格 26.2 `GET /api/projects/{id}/volumes`）。"""
        rows = self._db.query_all(
            """
            SELECT v.*,
                   (SELECT COUNT(*) FROM active_chapters WHERE volume_id = v.volume_id)
                       AS chapter_count,
                   (SELECT COALESCE(SUM(word_count), 0) FROM active_chapters
                        WHERE volume_id = v.volume_id AND status = 'committed')
                       AS committed_word_count
            FROM volumes AS v
            WHERE v.project_id = ?
            ORDER BY v.volume_number
            """,
            (project_id,),
        )
        return [dict(row) for row in rows]

    def get_volume(self, volume_id: str) -> dict[str, Any] | None:
        row = self._db.query_one("SELECT * FROM volumes WHERE volume_id = ?", (volume_id,))
        return dict(row) if row else None

    def get_next_volume_number(self, project_id: str) -> int:
        current = self._db.query_scalar(
            "SELECT COALESCE(MAX(volume_number), 0) FROM volumes WHERE project_id = ?",
            (project_id,),
        )
        return int(current or 0) + 1

    def list_previous_volume_summaries(
        self, project_id: str, *, before_volume_id: str
    ) -> list[dict[str, Any]]:
        """当前卷**之前**各卷的卷摘要，用于规格 11.2 第 9 项的最外层。

        `volumes.summary` 由提交后闭环写入（`postcommit_service._handle_summary`），
        在此之前它有生产端却没有任何读取点——卷一到卷二的内容对第三卷的生成
        完全不可见。

        **必须排除当前卷。** 当前卷的 `volumes.summary` 是本卷已提交章节摘要的
        滚动拼接，与同一次组装里按章注入的本卷摘要内容重复，会白占预算。

        只返回 summary 非空的卷；同时带出该卷已提交章节的章号区间，
        让渲染层能标出「第几卷（第 X-Y 章）」这样的时间标记。

        Args:
            before_volume_id: 当前章所属卷的 volume_id。比它 volume_number 小的
                卷才算「之前各卷」。
        """
        rows = self._db.query_all(
            """
            SELECT v.volume_id, v.volume_number, v.title, v.summary,
                   (SELECT MIN(chapter_number) FROM active_chapters
                        WHERE volume_id = v.volume_id AND status = 'committed')
                       AS first_chapter,
                   (SELECT MAX(chapter_number) FROM active_chapters
                        WHERE volume_id = v.volume_id AND status = 'committed')
                       AS last_chapter
            FROM volumes AS v
            WHERE v.project_id = ?
              AND (TRIM(COALESCE(v.summary, '')) != '' OR EXISTS (
                    SELECT 1 FROM active_chapters c
                    WHERE c.volume_id = v.volume_id AND c.status = 'committed'
              ))
              AND v.volume_number < (
                    SELECT volume_number FROM volumes WHERE volume_id = ?
              )
            ORDER BY v.volume_number DESC
            """,
            (project_id, before_volume_id),
        )
        return [dict(row) for row in rows]
