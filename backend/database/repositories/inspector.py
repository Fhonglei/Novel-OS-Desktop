"""右栏检查面板（审校、AI 味、伏笔）要问的几个是/否与计数问题。

原先是 `api/inspector_router.py` 里直接写 SQL 的四个辅助函数。挪到仓储层是
为了让「本章审校过没有」「槽位绑了没有」这类判据只有一处可改：路由层
再各自写一份 SQL，改规则时迟早漏掉一处。函数体与 SQL 原样搬来，行为不变。
"""

from __future__ import annotations

from database.connection import Database


class InspectorRepository:
    """检查面板的只读判据。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def chapter_has_review(self, chapter_id: str) -> bool:
        """这一章是否有可验证的审校结果。

        完整空轮有独立记录；旧数据中的持久化意见也能证明审校曾有结果。
        仅创建任务、仅完成蓝图或中途失败，都不能据此宣称本章已审校。
        """
        return bool(
            self._db.query_scalar(
                "SELECT EXISTS (SELECT 1 FROM finding_review_rounds WHERE chapter_id = ?) "
                "OR EXISTS (SELECT 1 FROM findings WHERE chapter_id = ?)",
                (chapter_id, chapter_id),
            )
        )

    def agent_ran_for_chapter(self, chapter_id: str, agent_id: str) -> bool:
        """这一章某个 Agent 是否成功完成过检查。

        完成检查时可以没有意见，但失败调用不能被当作检查通过。
        因此查 `agent_runs` 的成功结果，与全章是否完成整轮审校分别判断。

        旧式审核报告与 AI 味面板仍使用调用记录；三视角和矩阵已经改用
        审校轮的来源记录，避免把其他候选的成功沿用到当前稿件。
        """
        return (
            self._db.query_scalar(
                """
                SELECT 1 FROM agent_runs AS r
                JOIN jobs AS j ON j.job_id = r.job_id
                WHERE j.chapter_id = ? AND r.agent_id = ? AND r.status = 'ok'
                LIMIT 1
                """,
                (chapter_id, agent_id),
            )
            is not None
        )

    def slot_is_bound(self, slot: str) -> bool:
        """能力槽位是否已绑定模型。

        `ai_style_detection` 是可选槽位（规格 3.1）：未绑定时降级运行并在 UI
        明示，不得静默跳过。面板得知道这件事才能给出正确的空态文案。

        判据与 `ModelResolver.get_readiness` 相同（`model_config_id IS NOT NULL`），
        面板说「已绑定」与生成按钮说「已就绪」必须是同一件事。
        """
        return (
            self._db.query_scalar(
                """
                SELECT 1 FROM capability_bindings
                WHERE capability_slot = ? AND model_config_id IS NOT NULL
                LIMIT 1
                """,
                (slot,),
            )
            is not None
        )

    def current_chapter_number(self, project_id: str) -> int:
        """伏笔到期的基准章号。

        取已提交章节的最大章号：伏笔该不该回收，看的是故事已经推进到哪里，
        而不是用户此刻打开了哪一章（打开旧章回看不该让提醒全变成「已过期」）。
        一章都没提交时返回 1——第 1 章之前没有「已过期」的伏笔。
        """
        value = self._db.query_scalar(
            """
            SELECT MAX(chapter_number) FROM active_chapters
            WHERE project_id = ? AND status = 'committed'
            """,
            (project_id,),
        )
        return int(value) if value else 1
