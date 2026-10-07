"""token 与费用用量的只读聚合。

从原 `database/repositories.py` 按领域拆出，行为不变；设计约束见包的 `__init__.py`。
"""

from __future__ import annotations

from typing import Any

from database.connection import Database


class UsageRepository:
    """token 与费用用量的只读聚合（`agent_runs` 的真实 usage）。

    ## 数据来自哪里，以及为什么这件事必须说清楚

    `agent_runs` 的 `input_tokens` / `output_tokens` / `cached_tokens` / `cost`
    由 BaseAgent 在每次调用后写入，值来自 Provider 返回的真实 usage，
    不是本地估算。所以这里的数字可以直接给用户看。

    但反过来也成立：**没有 run 记录就没有用量**。未接线的能力槽位、
    纯本地计算的节点都不会产生行，聚合结果自然为 0。UI 必须把「统计到 0」
    与「功能没接」区分开——前者是事实，后者是缺陷，混在一起会让用户
    以为自己没花钱。

    `cost` 依赖 model_configs 上的价格配置。用户没填价格时 Provider 算不出
    金额，`cost` 会是 0 而 token 数正常。因此聚合额外返回
    `runs_without_cost`：它大于 0 就说明金额被低估了，UI 得如实说明，
    不能把一个偏低的数字当成账单。
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    #: 与 jobs 关联的过滤条件。agent_runs 自身没有 project_id
    #: （迁移 002 的形态），只能经 job_id 反查——因此没有 job 的 run
    #: （例如对话模式里的意图分发）在按项目过滤时不会被计入。
    _PROJECT_JOIN = """
        LEFT JOIN jobs AS j ON j.job_id = r.job_id
    """

    def _scope(
        self, project_id: str | None, since: str | None
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if project_id is not None:
            clauses.append("j.project_id = ?")
            params.append(project_id)
        if since is not None:
            clauses.append("r.created_at >= ?")
            params.append(since)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def summarize_totals(
        self, *, project_id: str | None = None, since: str | None = None
    ) -> dict[str, Any]:
        """总量：token、费用、调用次数、失败次数。"""
        where, params = self._scope(project_id, since)
        row = self._db.query_one(
            f"""
            SELECT
                COUNT(*)                                   AS run_count,
                COALESCE(SUM(r.input_tokens), 0)           AS input_tokens,
                COALESCE(SUM(r.output_tokens), 0)          AS output_tokens,
                COALESCE(SUM(r.cached_tokens), 0)          AS cached_tokens,
                COALESCE(SUM(r.cost), 0)                   AS cost,
                COALESCE(SUM(r.retry_count), 0)            AS retry_count,
                SUM(CASE WHEN r.status != 'ok' THEN 1 ELSE 0 END) AS failed_runs,
                SUM(CASE WHEN r.cost = 0 AND (r.input_tokens > 0 OR r.output_tokens > 0)
                         THEN 1 ELSE 0 END)                AS runs_without_cost,
                MIN(r.created_at)                          AS first_run_at,
                MAX(r.created_at)                          AS last_run_at
            FROM agent_runs AS r
            {self._PROJECT_JOIN}
            {where}
            """,
            params,
        )
        return dict(row) if row is not None else {}

    def summarize_by_agent(
        self, *, project_id: str | None = None, since: str | None = None
    ) -> list[dict[str, Any]]:
        """按 Agent 分组。用户想知道钱花在哪个环节上。

        同时带出 `capability_slot` 与 `model_name`：定位「哪个槽位在烧钱」
        比只看 agent_id 更直接。`model_name` 取最近一次运行的值——
        历史上换过模型时，显示当前在用的那个更有意义。
        """
        where, params = self._scope(project_id, since)
        rows = self._db.query_all(
            f"""
            SELECT
                r.agent_id,
                r.capability_slot,
                COUNT(*)                          AS run_count,
                COALESCE(SUM(r.input_tokens), 0)  AS input_tokens,
                COALESCE(SUM(r.output_tokens), 0) AS output_tokens,
                COALESCE(SUM(r.cached_tokens), 0) AS cached_tokens,
                COALESCE(SUM(r.cost), 0)          AS cost,
                SUM(CASE WHEN r.status != 'ok' THEN 1 ELSE 0 END) AS failed_runs,
                COALESCE(AVG(r.latency_ms), 0)    AS avg_latency_ms,
                MAX(r.created_at)                 AS last_run_at,
                (SELECT r2.model_name FROM agent_runs AS r2
                   WHERE r2.agent_id = r.agent_id
                   ORDER BY r2.created_at DESC LIMIT 1) AS model_name
            FROM agent_runs AS r
            {self._PROJECT_JOIN}
            {where}
            GROUP BY r.agent_id, r.capability_slot
            ORDER BY cost DESC, input_tokens + output_tokens DESC, r.agent_id
            """,
            params,
        )
        return [dict(row) for row in rows]

    def summarize_by_day(
        self, *, project_id: str | None = None, since: str | None = None, limit: int = 30
    ) -> list[dict[str, Any]]:
        """按天分组，最近的在前。

        `created_at` 是 ISO 8601 文本，取前 10 位就是日期——
        比 `date()` 函数更稳：后者对带时区偏移的串会做 UTC 归一化，
        导致本地深夜的调用被算到前一天。
        """
        where, params = self._scope(project_id, since)
        rows = self._db.query_all(
            f"""
            SELECT
                substr(r.created_at, 1, 10)       AS day,
                COUNT(*)                          AS run_count,
                COALESCE(SUM(r.input_tokens), 0)  AS input_tokens,
                COALESCE(SUM(r.output_tokens), 0) AS output_tokens,
                COALESCE(SUM(r.cost), 0)          AS cost
            FROM agent_runs AS r
            {self._PROJECT_JOIN}
            {where}
            GROUP BY day
            ORDER BY day DESC
            LIMIT ?
            """,
            [*params, limit],
        )
        return [dict(row) for row in rows]

    def list_runs_by_chapter(
        self, chapter_id: str, *, limit: int = 100, status: str | None = None
    ) -> list[dict[str, Any]]:
        """某一章的调用记录，倒序，带上 Agent 的中文名与分组。

        ## 与 `list_recent_runs` 的分工

        那个按**项目**过滤，服务于控制台的用量账单，显示的是原始 `agent_id`。
        这个按**章节**过滤并 JOIN `agents` 取中文名，服务于创作日志——
        用户在写第 35 章时想知道「刚才这一章都发生了什么」，
        而不是「这个项目一共花了多少钱」。

        `agent_runs` 自身没有 chapter_id（迁移 002 的形态），只能经 job_id
        反查 `jobs.chapter_id`。因此**没有 job 的 run 不会出现在这里**——
        对话模式里的意图分发就属于这一类。这不是遗漏：那些调用不属于
        某一章的创作过程。

        不返回 `output_payload` 与 `evidence`：它们可能有几万字，
        而这是个列表接口（规格 19.3 也要求不记录完整 prompt）。
        """
        clauses = ["j.chapter_id = ?"]
        params: list[Any] = [chapter_id]
        if status is not None:
            clauses.append("r.status = ?")
            params.append(status)

        rows = self._db.query_all(
            f"""
            SELECT
                r.run_id, r.job_id, r.agent_id, r.node_name, r.capability_slot, r.prompt_version,
                r.provider, r.model_name, r.input_tokens, r.output_tokens,
                r.cached_tokens, r.cost, r.latency_ms, r.status,
                r.error_type, r.error_detail, r.retry_count, r.created_at,
                j.project_id, j.job_type,
                a.agent_name, a.agent_group
            FROM agent_runs AS r
            JOIN jobs AS j ON j.job_id = r.job_id
            LEFT JOIN agents AS a ON a.agent_id = r.agent_id
            WHERE {' AND '.join(clauses)}
            ORDER BY r.created_at DESC, r.rowid DESC
            LIMIT ?
            """,
            [*params, limit],
        )
        return [dict(row) for row in rows]

    def list_runs_by_job(self, job_id: str, *, limit: int = 200) -> list[dict[str, Any]]:
        """一次任务的调用记录，**正序**，带 Agent 中文名与分组。

        与 `list_runs_by_chapter` 的分工：那个按章节倒序，回答「这一章
        最近发生了什么」；这个按任务正序，服务于工作流时间线——
        时间线是从头到尾读的（总编先跑、审校后跑），倒序会把因果读反。

        只返回**确实发生过的调用**。还没跑到的节点这里没有，也不该有：
        后端没有「计划节点清单」，编一份等待中的节点列表出来是交接文档
        明令禁止的（设计稿旁注也写了「不显示百分比，后端只给阶段与耗时」）。

        不返回 `output_payload` 与 `evidence`：可能有几万字，列表接口
        不带（规格 19.3）。
        """
        rows = self._db.query_all(
            """
            SELECT
                r.run_id, r.job_id, r.agent_id, r.node_name, r.capability_slot, r.prompt_version,
                r.provider, r.model_name, r.input_tokens, r.output_tokens,
                r.cached_tokens, r.cost, r.latency_ms, r.status,
                r.error_type, r.error_detail, r.retry_count, r.created_at,
                j.project_id, j.job_type,
                a.agent_name, a.agent_group
            FROM agent_runs AS r
            JOIN jobs AS j ON j.job_id = r.job_id
            LEFT JOIN agents AS a ON a.agent_id = r.agent_id
            WHERE r.job_id = ?
            ORDER BY r.created_at ASC, r.rowid ASC
            LIMIT ?
            """,
            (job_id, limit),
        )
        return [dict(row) for row in rows]

    def count_runs_by_job(self, job_id: str) -> int:
        """一次任务的调用总条数，不受 limit 影响，给截断判断用。"""
        value = self._db.query_scalar(
            "SELECT COUNT(*) FROM agent_runs WHERE job_id = ?", (job_id,)
        )
        return int(value or 0)

    def count_runs_by_chapter_status(self, chapter_id: str) -> dict[str, int]:
        """某一章各状态的条数。

        给筛选器上的计数用。前端不能拿已截断的列表去数——
        `limit` 之外还有记录时，数出来的是「这一页有几条」而不是「一共有几条」，
        而筛选器上的数字必须是后者。
        """
        rows = self._db.query_all(
            """
            SELECT r.status, COUNT(*) AS count
            FROM agent_runs AS r
            JOIN jobs AS j ON j.job_id = r.job_id
            WHERE j.chapter_id = ?
            GROUP BY r.status
            """,
            (chapter_id,),
        )
        return {str(row["status"]): int(row["count"]) for row in rows}

    def list_recent_runs(
        self, *, project_id: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        """最近的调用明细。

        **不返回 `output_payload` 与 `evidence`**：它们可能有几万字，
        而这个接口是给控制台列表用的。需要详情时另查单条。
        规格 19.3 也要求不记录完整 prompt，只留 hash。
        """
        where, params = self._scope(project_id, None)
        rows = self._db.query_all(
            f"""
            SELECT
                r.run_id, r.job_id, r.agent_id, r.node_name, r.capability_slot, r.prompt_version,
                r.provider, r.model_name, r.input_tokens, r.output_tokens,
                r.cached_tokens, r.cost, r.latency_ms, r.status,
                r.error_type, r.error_detail, r.retry_count, r.created_at,
                j.project_id
            FROM agent_runs AS r
            {self._PROJECT_JOIN}
            {where}
            ORDER BY r.created_at DESC
            LIMIT ?
            """,
            [*params, limit],
        )
        return [dict(row) for row in rows]
