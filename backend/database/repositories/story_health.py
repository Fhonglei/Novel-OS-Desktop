"""故事健康的确定性统计。

从原 `database/repositories.py` 按领域拆出，行为不变；设计约束见包的 `__init__.py`。
"""

from __future__ import annotations

from typing import Any

from database.connection import Database


class StoryHealthRepository:
    """故事健康的确定性统计（右栏健康报告的数据源）。

    ## 这里给的是计数，不是诊断

    规格第 16 章第 8 项要求「更新故事健康报告」，但迁移 001-013 没有健康
    报告载体，本轮也不新增表——`postcommit_service._handle_health_report`
    已经为此写下判断：产出确定性快照，并用 `is_model_generated=False`
    标注它不是模型评估。这个仓储沿用同一口径与同一批计数项，
    让面板显示的数字与提交后闭环审计里的数字对得上。

    绝不把计数包装成「健康分」：一个无法校准的百分制总分会被用户当作
    可信结论（规格 17.2 已经为 findings 拒绝过同样的东西）。
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    def summarize(self, project_id: str) -> dict[str, Any]:
        """项目级确定性快照。

        与 postcommit 健康快照相同的四项在前（未处理冲突、blocker 冲突、
        已提交章节、有效事实断言），后面几项是面板额外需要的规模信息。
        """
        row = self._db.query_one(
            """
            SELECT
                (SELECT COUNT(*) FROM active_fact_conflicts
                   WHERE project_id = ? AND resolution = 'open') AS open_conflicts,
                (SELECT COUNT(*) FROM active_fact_conflicts
                   WHERE project_id = ? AND resolution = 'open'
                     AND severity = 'blocker') AS open_blocker_conflicts,
                (SELECT COUNT(*) FROM active_chapters
                   WHERE project_id = ? AND status = 'committed') AS committed_chapters,
                (SELECT COUNT(*) FROM fact_assertions
                   WHERE project_id = ? AND status = 'canon'
                     AND valid_to_chapter IS NULL) AS active_assertions,
                (SELECT COUNT(*) FROM active_chapters WHERE project_id = ?) AS total_chapters,
                (SELECT COALESCE(SUM(word_count), 0) FROM active_chapters
                   WHERE project_id = ? AND status = 'committed') AS committed_words
            """,
            (project_id,) * 6,
        )
        return dict(row) if row is not None else {}

    def count_unresolved_findings(self, project_id: str) -> dict[str, int]:
        """按严重度统计未解决意见。

        经 jobs 反查项目：findings 自身只有 job_id 与 chapter_id。
        """
        rows = self._db.query_all(
            """
            SELECT f.severity, COUNT(*) AS count
            FROM findings AS f
            JOIN jobs AS j ON j.job_id = f.job_id
            WHERE j.project_id = ? AND f.resolved = 0
              AND NOT EXISTS (SELECT 1 FROM finding_supersessions s WHERE s.finding_id = f.finding_id)
            GROUP BY f.severity
            """,
            (project_id,),
        )
        return {str(row["severity"]): int(row["count"]) for row in rows}

    def count_pending_proposals(self, project_id: str) -> int:
        """待确认的设定提案数（`candidate` 层）。

        走 `active_bible_assets` 视图：已拒绝与已删除的不该算成待办
        （架构守卫 `test_active_asset_reads_go_through_the_view` 钉住了这条）。
        """
        return int(
            self._db.query_scalar(
                """
                SELECT COUNT(*) FROM active_bible_assets
                WHERE project_id = ? AND status = 'candidate'
                """,
                (project_id,),
            )
            or 0
        )

    def latest_chapter_metrics(self, project_id: str, *, limit: int = 5) -> list[dict[str, Any]]:
        """最近几章的确定性文本指标（`chapter_metrics`）。

        这些是统计量而非评价：字数、场景数、是否有钩子、句长方差等。
        面板用它们展示趋势，不做好坏判断。
        """
        rows = self._db.query_all(
            """
            SELECT c.chapter_number, c.title, m.*
            FROM chapter_metrics AS m
            JOIN chapters AS c ON c.chapter_id = m.chapter_id
            WHERE c.project_id = ?
            ORDER BY c.chapter_number DESC
            LIMIT ?
            """,
            (project_id, limit),
        )
        return [dict(row) for row in rows]
