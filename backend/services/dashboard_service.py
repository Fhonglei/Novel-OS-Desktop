"""首页驾驶舱的只读聚合。

规格依据：18.1（首屏）、18.5（未就绪时按钮置灰）、最高原则 13（草稿不是事实）。

## 只读，且不写任何东西

本服务只有 SELECT。驾驶舱是一屏观察面，不做任何状态变更——包括不「顺手」
把过期伏笔标记成已提醒。观察面产生副作用是很难排查的一类 bug。

## 今日新增字数怎么算

用 `chapter_versions` 的相邻版本差分：把今天创建的每个版本，与该章上一个
版本（不论哪天创建）的字数相减，负数也计入（今天删了字就是负增长）。
章节的第一个版本没有前值，整篇计为新增。

为什么不用 `chapters.word_count` 的当前值减去某个快照：那需要每天存一份
快照，而我们没有这张表，硬加一张会变成需要定时任务维护的状态——
驾驶舱不值得引入定时任务。版本表本来就有每次写入的字数，差分是现成信息。

为什么不算草稿：草稿不进 `chapter_versions`（`save_chapter_content` 只在
传 content 时写版本）。所以这个数字的含义是「今天真正落到正文的字数」，
与「今天在编辑器里敲了多少」不同。UI 文案必须说清楚是前者。
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

from database.connection import Database
from schemas.dashboard import (
    DashboardProjectCard,
    DashboardReadiness,
    DashboardResponse,
    DashboardTask,
)

logger = logging.getLogger("novel_os.dashboard")

#: 待办列表最多给多少条。首屏放不下更多，也不该让用户在首页翻页。
MAX_TASKS = 8
"""首屏待办列表的上限行数。超过此数时只取最新的若干条，避免把整屏撑满。"""

DETAIL_TRUNCATE_LEN = 60
"""
错误详情与进度提示在首屏卡片里的截断长度。完整内容在运行日志里，首屏只给一句。
真实的失败原因常在 60 字上被切在词中间（「missing 1 required positional arg」），
所以截断时必须留省略号，否则用户会把半句话当成后端给出的完整信息。
"""

#: 需要用户动手的 job 状态。与 `/api/jobs/unfinished` 的口径一致。
_NEEDS_USER_STATUSES = ("awaiting_user", "paused", "failed")

#: 章节状态到中文的映射。用于待办文案。
_CHAPTER_STATUS_LABELS = {
    "planned": "已排计划",
    "drafting": "正在写",
    "reviewing": "正在审校",
    "revising": "正在修订",
    "awaiting_confirm": "等你确认提交",
}

#: 哪些章节状态算「等用户处理」。`awaiting_confirm` 是最该提醒的一档：
#: 正文已经写完审完，只差用户点确认，卡在这里最容易被忘掉。
_CHAPTER_NEEDS_USER = frozenset({"awaiting_confirm", "revising"})

_JOB_STATUS_LABELS = {
    "pending": "排队中",
    "running": "正在运行",
    "paused": "已暂停",
    "awaiting_user": "等你处理",
    "failed": "已失败",
}

#: 能力槽位的中文名。前端 `features/settings/slots.ts` 有同一份，
#: 但这里的用途不同：驾驶舱的就绪度结论是一句**后端生成的中文句子**
#: （规格 23.1 要求错误与空态说明「发生了什么」），拼句子需要在后端拿到名字。
#: 两边措辞必须一致，改一处要改两处——有一条测试断言这九个键齐全。
_SLOT_LABELS = {
    "conversation_reasoning": "对话与剧情讨论",
    "setting_structuring": "设定整理",
    "creative_longform": "正文生成与精修",
    "planning_reasoning": "规划推理",
    "review_reasoning": "审校推理",
    "extraction_structured": "结构化提取",
    "continuity_check": "连续性检查",
    "ai_style_detection": "AI 味检测",
    "embedding": "向量检索",
}

_JOB_TYPE_LABELS = {
    "chapter_generate": "章节生成",
    "chapter_review": "章节审校",
    "chapter_revise": "章节修订",
    "selection_polish": "选区润色",
    "selection_rewrite": "选区改写",
    "selection_expand": "选区扩写",
    "chat_message": "对话",
    "memory_extract": "记忆提取",
    "import": "导入",
    "chapter_continue": "续写",
    "chapter_summarize": "总结",
}


def _local_day_bounds() -> tuple[str, str]:
    """今天的起止时刻，ISO 字符串，UTC。

    库里的时间戳是带时区的 ISO 字符串（`'1970-01-01T00:00:00+00:00'` 那种格式）。
    「今天」按**本机时区**判断——用户在晚上 11 点写的字算今天，
    按 UTC 切会把它算到明天去。所以先取本地日界，再转成 UTC 比较。
    """
    now = datetime.now().astimezone()
    start_local = datetime.combine(now.date(), datetime.min.time(), tzinfo=now.tzinfo)
    end_local = start_local + timedelta(days=1)
    return (
        start_local.astimezone(timezone.utc).isoformat(),
        end_local.astimezone(timezone.utc).isoformat(),
    )


class DashboardService:
    """驾驶舱聚合。只读。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    # ------------------------------------------------------------------
    # 对外入口
    # ------------------------------------------------------------------

    def build(self) -> DashboardResponse:
        day_start, day_end = _local_day_bounds()

        projects = self._project_cards(day_start, day_end)
        tasks = self._tasks()
        readiness = self._readiness()
        runs = self._today_runs(day_start, day_end)

        # 各项目今日新增的合计。全部为 None（都没有版本记录）时给 None，
        # 而不是 0——「今天没写」和「算不出来」不是一回事。
        deltas = [card.today_words for card in projects if card.today_words is not None]
        today_total = sum(deltas) if deltas else None

        suggested = self._suggest(projects)

        return DashboardResponse(
            projects=projects,
            suggested_project_id=suggested[0],
            suggested_chapter_id=suggested[1],
            suggested_chapter_label=suggested[2],
            tasks=tasks,
            readiness=readiness,
            today_words_total=today_total,
            today_run_count=int(runs["run_count"]),
            today_cost=float(runs["cost"]),
            today_cost_is_partial=bool(runs["partial"]),
            message=self._message(projects, tasks, readiness),
        )

    # ------------------------------------------------------------------
    # 项目卡
    # ------------------------------------------------------------------

    def _project_cards(self, day_start: str, day_end: str) -> list[DashboardProjectCard]:
        rows = self._db.query_all(
            """
            SELECT p.project_id, p.title, p.genre, p.target_total_words, p.updated_at,
                   (SELECT COUNT(*) FROM volumes v WHERE v.project_id = p.project_id)
                       AS volume_count,
                   (SELECT COUNT(*) FROM active_chapters c WHERE c.project_id = p.project_id)
                       AS chapter_count,
                   (SELECT COUNT(*) FROM active_chapters c
                     WHERE c.project_id = p.project_id AND c.status = 'committed')
                       AS committed_chapter_count,
                   (SELECT COALESCE(SUM(c.word_count), 0) FROM active_chapters c
                     WHERE c.project_id = p.project_id AND c.status = 'committed')
                       AS committed_words,
                   (SELECT MAX(c.updated_at) FROM active_chapters c
                     WHERE c.project_id = p.project_id)
                       AS last_chapter_at
              FROM projects p
              LEFT JOIN project_visibility pv ON pv.project_id = p.project_id
             WHERE COALESCE(pv.is_hidden, 0) = 0
             ORDER BY p.updated_at DESC
            """
        )

        from services.draft_stats import draft_words_by_project

        drafts = draft_words_by_project(self._db)
        today = self._today_words_by_project(day_start, day_end)
        foreshadows = self._foreshadow_counts()
        proposals = self._pending_proposal_counts()
        unapplied_patches = self._unapplied_memory_patch_counts()
        findings = self._unresolved_finding_counts()

        cards: list[DashboardProjectCard] = []
        for row in rows:
            project_id = row["project_id"]
            committed_words = int(row["committed_words"] or 0)
            target = row["target_total_words"]

            ratio: float | None = None
            if target:
                ratio = min(1.0, committed_words / int(target))

            delta, note = today.get(project_id, (None, "这个项目还没有正文版本记录，算不出今日新增。"))
            overdue, pending = foreshadows.get(project_id, (0, 0))

            last_chapter_at = row["last_chapter_at"]
            cards.append(
                DashboardProjectCard(
                    project_id=project_id,
                    title=row["title"],
                    genre=row["genre"],
                    committed_words=committed_words,
                    draft_words=drafts.get(project_id, 0),
                    target_total_words=int(target) if target else None,
                    progress_ratio=ratio,
                    chapter_count=int(row["chapter_count"] or 0),
                    committed_chapter_count=int(row["committed_chapter_count"] or 0),
                    volume_count=int(row["volume_count"] or 0),
                    today_words=delta,
                    today_words_note=note,
                    overdue_foreshadow_count=overdue,
                    pending_foreshadow_count=pending,
                    pending_proposal_count=proposals.get(project_id, 0),
                    unapplied_memory_patch_count=unapplied_patches.get(project_id, 0),
                    unresolved_findings=findings.get(project_id, {"blocker": 0, "major": 0, "minor": 0}),
                    last_activity_at=last_chapter_at,
                    updated_at=row["updated_at"],
                )
            )
        return cards

    def _today_words_by_project(
        self, day_start: str, day_end: str
    ) -> dict[str, tuple[int | None, str | None]]:
        """按项目算今日新增字数。

        相邻版本差分，见模块文档。用窗口函数取前一版本的字数：
        SQLite 3.25+ 支持 LAG，Python 3.11 自带的 sqlite3 远高于这个版本。
        """
        rows = self._db.query_all(
            """
            WITH versioned AS (
                SELECT cv.chapter_id,
                       c.project_id,
                       cv.created_at,
                       cv.word_count,
                       LAG(cv.word_count) OVER (
                           PARTITION BY cv.chapter_id ORDER BY cv.version_number
                       ) AS prev_words
                  FROM chapter_versions cv
                  JOIN chapters c ON c.chapter_id = cv.chapter_id
            )
            SELECT project_id,
                   SUM(word_count - COALESCE(prev_words, 0)) AS delta
              FROM versioned
             WHERE created_at >= ? AND created_at < ?
             GROUP BY project_id
            """,
            (day_start, day_end),
        )
        today = {row["project_id"]: (int(row["delta"] or 0), None) for row in rows}

        # 有版本记录但今天没写的项目，today_words 应该是 0 而不是「算不出」。
        # 这两者的区别就是这个查询存在的理由。
        has_versions = self._db.query_all(
            """
            SELECT DISTINCT c.project_id
              FROM chapter_versions cv
              JOIN chapters c ON c.chapter_id = cv.chapter_id
            """
        )
        for row in has_versions:
            today.setdefault(row["project_id"], (0, None))
        return today

    def _foreshadow_counts(self) -> dict[str, tuple[int, int]]:
        """每个项目的（已过期, 未回收）伏笔数。

        与 `FactRepository.list_due_foreshadows` 同一判定：state 不在
        已回收/已废弃里，且 `expected_payoff_chapter` 早于当前进度即为过期。
        「当前进度」取该项目已提交的最大章号。
        """
        rows = self._db.query_all(
            """
            WITH progress AS (
                SELECT project_id, COALESCE(MAX(chapter_number), 0) AS current_chapter
                  FROM active_chapters
                 WHERE status = 'committed'
                 GROUP BY project_id
            )
            SELECT a.project_id,
                   SUM(CASE
                         WHEN json_extract(a.payload, '$.expected_payoff_chapter') IS NOT NULL
                          AND json_extract(a.payload, '$.expected_payoff_chapter')
                              < COALESCE(pr.current_chapter, 0)
                         THEN 1 ELSE 0
                       END) AS overdue,
                   COUNT(*) AS pending
              FROM bible_assets a
              LEFT JOIN progress pr ON pr.project_id = a.project_id
             WHERE a.asset_type = 'foreshadow'
               AND a.status = 'canon'
               AND COALESCE(json_extract(a.payload, '$.state'), 'planted')
                   NOT IN ('paid_off', 'abandoned')
             GROUP BY a.project_id
            """
        )
        return {
            row["project_id"]: (int(row["overdue"] or 0), int(row["pending"] or 0))
            for row in rows
        }

    def _pending_proposal_counts(self) -> dict[str, int]:
        """等确认的 Canon 提案数（candidate 状态的资产）。"""
        rows = self._db.query_all(
            """
            SELECT project_id, COUNT(*) AS n
              FROM bible_assets
             WHERE status = 'candidate'
             GROUP BY project_id
            """
        )
        return {row["project_id"]: int(row["n"] or 0) for row in rows}

    def _unapplied_memory_patch_counts(self) -> dict[str, int]:
        """未应用的 MemoryPatch 数，按项目。

        `memory_patches` 没有 project_id 列，要经 chapters 关联——补丁挂在章上。

        只数 `applied = 0`：已应用的补丁是历史记录，不需要用户再做什么。
        不过滤 `requires_user_confirm`：闭环写入时那一列恒为 1
        （`postcommit_service` 里写死），按它过滤等于没过滤，但会让这句 SQL
        在将来那个默认值变了之后悄悄少数一批。
        """
        rows = self._db.query_all(
            """
            SELECT c.project_id AS project_id, COUNT(*) AS n
              FROM memory_patches p
              JOIN chapters c ON c.chapter_id = p.chapter_id
             WHERE p.applied = 0
             GROUP BY c.project_id
            """
        )
        return {row["project_id"]: int(row["n"] or 0) for row in rows}

    def _unresolved_finding_counts(self) -> dict[str, dict[str, int]]:
        """未解决审校意见，按项目再按严重度。

        含为 0 的档位：前端不该靠「键不存在」推断「没有 blocker」。
        """
        rows = self._db.query_all(
            """
            SELECT c.project_id, f.severity, COUNT(*) AS n
              FROM findings f
              JOIN chapters c ON c.chapter_id = f.chapter_id
             WHERE f.resolved = 0
               AND NOT EXISTS (SELECT 1 FROM finding_supersessions s WHERE s.finding_id = f.finding_id)
             GROUP BY c.project_id, f.severity
            """
        )
        result: dict[str, dict[str, int]] = {}
        for row in rows:
            bucket = result.setdefault(
                row["project_id"], {"blocker": 0, "major": 0, "minor": 0}
            )
            bucket[row["severity"]] = int(row["n"] or 0)
        return result

    # ------------------------------------------------------------------
    # 待办
    # ------------------------------------------------------------------

    def _tasks(self) -> list[DashboardTask]:
        """未完成任务 + 卡在非提交状态的章节，需要用户处理的排前面。"""
        tasks: list[DashboardTask] = []

        job_rows = self._db.query_all(
            """
            SELECT job_id, project_id, chapter_id, job_type, status,
                   progress_note, error_detail, updated_at
              FROM jobs
             WHERE status IN ('pending','running','paused','awaiting_user','failed')
               -- 用户划掉过的任务不再占待办格子（迁移 023 的 job_dismissals）。
               -- failed 是终态，不会自己走掉：没有这一条，一次调试留下的失败会
               -- 永久占着 MAX_TASKS 的名额，把后来真正要处理的事挤出列表。
               -- 记录本身留着（运行日志、记账、项目归档都还要用），只是不再催人。
               AND NOT EXISTS (
                     SELECT 1 FROM job_dismissals AS d WHERE d.job_id = jobs.job_id
                   )
             ORDER BY updated_at DESC
             LIMIT ?
            """,
            (MAX_TASKS,),
        )
        for row in job_rows:
            type_label = _JOB_TYPE_LABELS.get(row["job_type"], row["job_type"])
            status_label = _JOB_STATUS_LABELS.get(row["status"], row["status"])
            # 失败时必须优先取 error_detail：终态迁移只写 error_detail，
            # progress_note 是 COALESCE 保留下来的**旧值**（`database/job_store.py`
            # 的 transition），通常还停在启动时那句「任务已开始执行」。
            # 反过来取的话，最需要看失败原因的这一行会显示一句过期的进度提示，
            # 而且看起来自相矛盾：「已失败 · 任务已开始执行」。
            if row["status"] == "failed":
                detail = row["error_detail"] or row["progress_note"]
            else:
                detail = row["progress_note"] or row["error_detail"]
            label = f"{type_label} · {status_label}"
            if detail:
                # 错误详情可能很长，首屏只给一句。完整内容在运行日志里。
                # 截断长度由 DETAIL_TRUNCATE_LEN 控制，便于后续调整。
                text = str(detail)
                if len(text) > DETAIL_TRUNCATE_LEN:
                    label = f"{label} · {text[:DETAIL_TRUNCATE_LEN]}…"
                else:
                    label = f"{label} · {text}"
            tasks.append(
                DashboardTask(
                    kind="job",
                    ref_id=row["job_id"],
                    project_id=row["project_id"],
                    chapter_id=row["chapter_id"],
                    label=label,
                    status=row["status"],
                    needs_user=row["status"] in _NEEDS_USER_STATUSES,
                    updated_at=row["updated_at"],
                )
            )

        chapter_rows = self._db.query_all(
            """
            SELECT chapter_id, project_id, chapter_number, title, status, updated_at
              FROM active_chapters
             WHERE status IN ('drafting','reviewing','revising','awaiting_confirm')
             ORDER BY CASE status
                        WHEN 'awaiting_confirm' THEN 0
                        WHEN 'revising' THEN 1
                        ELSE 2
                      END,
                      updated_at DESC
             LIMIT ?
            """,
            (MAX_TASKS,),
        )
        for row in chapter_rows:
            status_label = _CHAPTER_STATUS_LABELS.get(row["status"], row["status"])
            tasks.append(
                DashboardTask(
                    kind="chapter",
                    ref_id=row["chapter_id"],
                    project_id=row["project_id"],
                    chapter_id=row["chapter_id"],
                    label=f"第 {row['chapter_number']} 章 {row['title']} · {status_label}",
                    status=row["status"],
                    needs_user=row["status"] in _CHAPTER_NEEDS_USER,
                    updated_at=row["updated_at"],
                )
            )

        # 需要用户处理的排前面，同组内按时间倒序。首屏的作用是「告诉我该干什么」。
        #
        # 原先也是两趟，但方向错了：第一趟按 `updated_at` **升序**，第二趟只按
        # needs_user 重排，稳定排序把升序保了下来，于是同组内成了「由旧到新」——
        # 上面两个 SQL 刚 `ORDER BY updated_at DESC` 取回最新的若干条，这里又翻
        # 回去，两处自相矛盾。配上 MAX_TASKS 的截断，一批很久以前的失败任务会把
        # 今天刚写完、正等确认的章节挤出首屏。
        #
        # awaiting_confirm 单独抬一级：正文已经写完审完，只差点一下确认，卡在
        # 这里最容易被忘掉（与 `_CHAPTER_NEEDS_USER` 的说明同一个理由）。只按
        # 时间排的话，它会被几条更晚的失败任务压下去。
        #
        # 必须先排时间、后排分组：字符串没法取负，倒序只能靠 reverse=True 单独
        # 一趟，而稳定排序保证后一趟不会打乱同组内已排好的时间序。顺序不能颠倒。
        tasks.sort(key=lambda item: item.updated_at or "", reverse=True)
        tasks.sort(
            key=lambda item: (
                not item.needs_user,
                item.status != "awaiting_confirm",
            ),
        )
        return tasks[:MAX_TASKS]

    # ------------------------------------------------------------------
    # 就绪度与用量
    # ------------------------------------------------------------------

    def _readiness(self) -> DashboardReadiness:
        """能不能开写。

        判定只看必需槽位有没有绑定到一个**启用**的模型配置。
        与 `ModelResolver` 的完整就绪报告口径一致：可选槽位
        （ai_style_detection / embedding）未绑不阻塞开写，只降级。
        """
        from schemas.model_config import REQUIRED_SLOTS, CapabilitySlot

        rows = self._db.query_all(
            """
            SELECT cb.capability_slot, cb.model_config_id, mc.enabled
              FROM capability_bindings cb
              LEFT JOIN model_configs mc ON mc.model_config_id = cb.model_config_id
            """
        )
        bound: set[str] = set()
        for row in rows:
            if row["model_config_id"] is not None and bool(row["enabled"]):
                bound.add(row["capability_slot"])

        required = {slot.value for slot in REQUIRED_SLOTS}
        all_slots = {slot.value for slot in CapabilitySlot}
        optional = all_slots - required

        missing_required = sorted(required - bound)
        missing_optional = sorted(optional - bound)

        if missing_required:
            names = "、".join(
                _SLOT_LABELS.get(slot, slot) for slot in missing_required
            )
            message = f"还差 {len(missing_required)} 个必需能力没配模型：{names}。配好才能开始生成。"
        elif missing_optional:
            message = f"必需能力已配齐，可以开写。{len(missing_optional)} 个可选能力未配，相关功能会降级运行。"
        else:
            message = "全部能力已配齐，可以开写。"

        return DashboardReadiness(
            ready=not missing_required,
            unbound_required_count=len(missing_required),
            unbound_optional_count=len(missing_optional),
            message=message,
        )

    def _today_runs(self, day_start: str, day_end: str) -> dict[str, Any]:
        """今日调用次数与花费。

        `partial` 为真表示有调用产生了 token 却算不出金额——
        用户没给那个模型填价格。金额偏低时必须说出来（与 UsageTab 同口径）。
        """
        row = self._db.query_one(
            """
            SELECT COUNT(*) AS run_count,
                   COALESCE(SUM(cost), 0) AS cost,
                   SUM(CASE WHEN COALESCE(cost, 0) = 0
                             AND COALESCE(input_tokens, 0) + COALESCE(output_tokens, 0) > 0
                            THEN 1 ELSE 0 END) AS no_cost
              FROM agent_runs
             WHERE created_at >= ? AND created_at < ?
            """,
            (day_start, day_end),
        )
        if row is None:
            return {"run_count": 0, "cost": 0.0, "partial": False}
        return {
            "run_count": int(row["run_count"] or 0),
            "cost": float(row["cost"] or 0.0),
            "partial": int(row["no_cost"] or 0) > 0,
        }

    # ------------------------------------------------------------------
    # 建议入口与总结文案
    # ------------------------------------------------------------------

    def _suggest(
        self, projects: list[DashboardProjectCard]
    ) -> tuple[str | None, str | None, str | None]:
        """「继续写」该跳到哪。

        项目取最近有章节活动的那个（没有活动就取最近更新的）。
        章节优先取在写/在修的，其次取最后一个已提交章节的下一章——
        没有下一章时返回 None，让 UI 显示「新建章节」而不是猜一个。
        """
        if not projects:
            return None, None, None

        ranked = sorted(
            projects,
            key=lambda card: (card.last_activity_at or "", card.updated_at),
            reverse=True,
        )
        project = ranked[0]

        row = self._db.query_one(
            """
            SELECT chapter_id, chapter_number, title, status
              FROM active_chapters
             WHERE project_id = ?
               AND status IN ('drafting','revising','reviewing','awaiting_confirm','planned')
             ORDER BY CASE status
                        WHEN 'drafting' THEN 0
                        WHEN 'revising' THEN 1
                        WHEN 'awaiting_confirm' THEN 2
                        WHEN 'reviewing' THEN 3
                        ELSE 4
                      END,
                      chapter_number
             LIMIT 1
            """,
            (project.project_id,),
        )
        if row is None:
            return project.project_id, None, None

        status_label = _CHAPTER_STATUS_LABELS.get(row["status"], row["status"])
        return (
            project.project_id,
            row["chapter_id"],
            f"第 {row['chapter_number']} 章 {row['title']} · {status_label}",
        )

    def _message(
        self,
        projects: list[DashboardProjectCard],
        tasks: list[DashboardTask],
        readiness: DashboardReadiness,
    ) -> str:
        if not projects:
            return "还没有项目。新建一个项目就可以开始。"

        # 「等你处理」排在就绪度之前。
        #
        # 这两句话的紧急程度不能按「配置在前、使用在后」排：等确认提交的章节
        # 是**现在就能处理**的（提交不需要模型），而未配模型只影响下一次生成。
        # 先报未就绪会把已经写完只差点确认的章节压在下面，那一章最容易被忘掉。
        waiting = sum(1 for task in tasks if task.needs_user)
        if waiting:
            return f"有 {waiting} 项在等你处理。"

        if not readiness.ready:
            return readiness.message
        running = sum(1 for task in tasks if task.status == "running")
        if running:
            return f"{running} 项正在运行，可以先去写别的。"
        return "没有待处理事项。"
