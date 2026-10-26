"""数据统计（作者视角）的只读聚合。

规格依据：18.1、23.1（空态要说明发生了什么）、最高原则 13（草稿不是事实）。
契约与各字段的取舍理由写在 `schemas/stats.py`，这里只写算法上的坑。

## 只读

本服务只有 SELECT。与 `dashboard_service` 同一条纪律：观察面产生副作用是
很难排查的一类 bug，所以连「顺手更新一下缓存」都不做。

## 为什么不加快照表

日产出用 `chapter_versions` 的相邻版本差分算，不存每日快照。
`dashboard_service` 模块文档给了理由：快照表需要定时任务维护，而这里要的
信息（每次写入的字数）版本表本来就有。同样的理由适用于统计屏。
"""

from __future__ import annotations

import logging
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from database.connection import Database
from schemas.stats import (
    StatsDailyOutput,
    StatsResponse,
    StatsReview,
    StatsRevision,
    StatsUnavailable,
    StatsWriting,
)
from services.bible_service import ProjectMissingError
from services.draft_stats import draft_words_by_project

logger = logging.getLogger("novel_os.stats")

#: 日产出窗口。与 mockup 的「近 30 天」一致。
WINDOW_DAYS = 30

#: 审校意见的三个严重度。三档恒定给出——前端不该靠「键不存在」推断没有 blocker。
_SEVERITIES = ("blocker", "major", "minor")

#: 刻意不提供的指标。理由见 `StatsUnavailable` 的类文档（9a 的决定）。
#:
#: 写成模块级常量而不是每次请求拼字符串：这几句话是对外承诺的口径，
#: 测试要能直接引用它比对，避免界面上的说法与这里各自演化。
UNAVAILABLE_METRICS: tuple[tuple[str, str], ...] = (
    (
        "AI 生成字数 / 人工修改字数",
        "算不出来，而这是一个决定不是遗漏。AI 改写只改草稿、不在版本表留版本，"
        "所以它最终与「用户自己手写完提交」落成同一种记录。让改写也留一版就能区分，"
        "但那会让「回退到某一版」从「回到我确认过的正文」变成「回到某次改写的中途」，"
        "版本表的语义是正文的历史，不该塞进草稿中间态。"
        "改写的价值改用下面的「修订接受率」衡量，那份数据是实的。",
    ),
    (
        "审校通过率",
        "不提供百分制通过率：门禁只看 blocker 数量与用户确认，不用无法校准的总分"
        "（规格 17.2）。下面给的是「已解决比例」，那是确定性计数的除法，不是对质量的评分。",
    ),
    (
        "token / 费用 / 调用次数",
        "不在这一屏。这里回答「我写了多少」，token 与费用回答「我花了多少钱」，"
        "后者在模型配置的「调用统计」里。两件事放一屏会让每次看进度都先看见一堆基础设施数字。",
    ),
)


def _local_today() -> date:
    """本机时区的今天。

    用户在晚上 11 点写的字算今天，按 UTC 切会算到明天去——与
    `dashboard_service._local_day_bounds` 同一处理。
    """
    return datetime.now().astimezone().date()


def _window_start_utc(today: date) -> str:
    """窗口起点，UTC ISO 字符串，用于和库里的时间戳比较。

    库里 `created_at` 是带时区的 ISO 字符串。窗口边界按**本地日界**取，
    再转 UTC，否则窗口的第一天会被切掉一截。

    必须转成 UTC 再 isoformat：比较是字符串比较，而库里存的是 `+00:00` 后缀。
    带本地偏移量的字符串和它比大小，结果会错一整个时区的量。
    """
    tz = datetime.now().astimezone().tzinfo
    start_local = datetime.combine(
        today - timedelta(days=WINDOW_DAYS - 1), datetime.min.time(), tzinfo=tz
    )
    return start_local.astimezone(timezone.utc).isoformat()


def _to_local_day(stamp: str) -> date | None:
    """把库里的 ISO 时间戳转成本地日期。

    容错而不是抛异常：一条时间戳格式异常的版本记录不该让整屏统计打不开。
    返回 None 让调用方跳过它。
    """
    try:
        return datetime.fromisoformat(stamp).astimezone().date()
    except (TypeError, ValueError):
        logger.warning("版本记录的时间戳无法解析，已跳过：%r", stamp)
        return None


class StatsService:
    """作者视角统计。只读。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    # ------------------------------------------------------------------
    # 对外入口
    # ------------------------------------------------------------------

    def build(self, project_id: str) -> StatsResponse:
        project = self._db.query_one(
            "SELECT project_id, title, target_total_words FROM projects WHERE project_id = ?",
            (project_id,),
        )
        if project is None:
            raise ProjectMissingError(f"项目 {project_id} 不存在，无法统计。")

        writing = self._writing(project_id, project["target_total_words"])
        review = self._review(project_id)
        revision = self._revision(project_id)

        return StatsResponse(
            project_id=project_id,
            project_title=project["title"],
            writing=writing,
            review=review,
            revision=revision,
            unavailable=[
                StatsUnavailable(metric=metric, reason=reason)
                for metric, reason in UNAVAILABLE_METRICS
            ],
            message=self._message(writing, review, revision),
        )

    # ------------------------------------------------------------------
    # 写作链路
    # ------------------------------------------------------------------

    def _writing(self, project_id: str, target: object) -> StatsWriting:
        row = self._db.query_one(
            """
            SELECT COUNT(*) AS chapter_count,
                   SUM(CASE WHEN status = 'committed' THEN 1 ELSE 0 END)
                       AS committed_chapter_count,
                   COALESCE(SUM(CASE WHEN status = 'committed'
                                     THEN word_count ELSE 0 END), 0) AS committed_words
              FROM active_chapters
             WHERE project_id = ?
            """,
            (project_id,),
        )
        chapter_count = int(row["chapter_count"] or 0) if row else 0
        committed_chapters = int(row["committed_chapter_count"] or 0) if row else 0
        committed_words = int(row["committed_words"] or 0) if row else 0

        target_words = int(target) if target else None
        progress = (
            min(1.0, committed_words / target_words)
            if target_words
            else None
        )
        completion = (
            committed_chapters / chapter_count if chapter_count else None
        )
        avg_chapter = (
            round(committed_words / committed_chapters) if committed_chapters else None
        )

        daily, active_days, streak, win_start, win_end = self._daily_output(project_id)
        window_total = sum(item.words for item in daily)
        avg_daily = round(window_total / active_days) if active_days else None

        return StatsWriting(
            committed_words=committed_words,
            draft_words=draft_words_by_project(self._db, project_id).get(project_id, 0),
            committed_chapter_count=committed_chapters,
            chapter_count=chapter_count,
            target_total_words=target_words,
            progress_ratio=progress,
            chapter_completion_ratio=completion,
            avg_chapter_words=avg_chapter,
            daily_output=daily,
            window_days=WINDOW_DAYS,
            window_start=win_start.isoformat(),
            window_end=win_end.isoformat(),
            avg_daily_words=avg_daily,
            active_day_count=active_days,
            streak_days=streak,
            streak_note=(
                "连续天数按「当天有正文落库」计算，从今天往前数；"
                "今天还没写不算断，从昨天起算。"
            ),
            note=(
                # 不写 markdown 星号。这个字段前端按**纯文本**渲染（没有也不该有
                # markdown 解析器），星号会原样显示在屏幕上——实测可见
                # 「字数一律指**已经落到正文的字数**」。强调一律用「」。
                "草稿字数为当前已保存草稿的快照，正式正文只统计已提交章节，二者不相加。"
                "日产出为正文版本的净增字数，不代表当天在编辑器输入的工作量。"
            ),
        )

    def _daily_output(
        self, project_id: str
    ) -> tuple[list[StatsDailyOutput], int, int, date, date]:
        """窗口内每天的净产出、有产出的天数、当前连续天数、窗口两端。

        ## 差分必须在窗口过滤之前算

        `LAG` 要在该章**全部**版本上取前一版字数，然后才按窗口筛。倒过来做的话，
        窗口第一天那条版本会因为拿不到前值而被整篇计为新增——一章几千字会凭空
        算成那天写的。所以窗口条件写在外层 SELECT。
        """
        today = _local_today()
        rows = self._db.query_all(
            """
            WITH versioned AS (
                SELECT cv.created_at,
                       cv.word_count,
                       LAG(cv.word_count) OVER (
                           PARTITION BY cv.chapter_id ORDER BY cv.version_number
                       ) AS prev_words
                  FROM chapter_versions cv
                  JOIN chapters c ON c.chapter_id = cv.chapter_id
                 WHERE c.project_id = ?
            )
            SELECT created_at,
                   word_count - COALESCE(prev_words, 0) AS delta
              FROM versioned
             WHERE created_at >= ?
            """,
            (project_id, _window_start_utc(today)),
        )

        per_day: Counter[date] = Counter()
        seen_days: set[date] = set()
        for row in rows:
            day = _to_local_day(row["created_at"])
            if day is None:
                continue
            per_day[day] += int(row["delta"] or 0)
            # 「那天有正文落库」用版本条数判定，不看差值正负：
            # 精简掉一千字的那天也是在写，不该算成断更。
            seen_days.add(day)

        daily = [
            StatsDailyOutput(day=day.isoformat(), words=per_day[day])
            for day in sorted(seen_days)
        ]

        # 连续天数：从今天往前数。今天还没写不算断——一天写作日还没过完。
        streak = 0
        cursor = today if today in seen_days else today - timedelta(days=1)
        while cursor in seen_days:
            streak += 1
            cursor -= timedelta(days=1)

        # 窗口两端与 `_window_start_utc` 用的是同一个算式（含首含尾），
        # 前端靠它铺满 30 个格子。
        window_start = today - timedelta(days=WINDOW_DAYS - 1)
        return daily, len(seen_days), streak, window_start, today

    # ------------------------------------------------------------------
    # 审校链路
    # ------------------------------------------------------------------

    def _review(self, project_id: str) -> StatsReview:
        rows = self._db.query_all(
            """
            SELECT f.severity, f.category, f.resolved, f.revision_round, f.chapter_id
              FROM findings f
              JOIN chapters c ON c.chapter_id = f.chapter_id
             WHERE c.project_id = ?
               AND NOT EXISTS (SELECT 1 FROM finding_supersessions s WHERE s.finding_id = f.finding_id)
            """,
            (project_id,),
        )

        by_severity = {name: 0 for name in _SEVERITIES}
        # 类别只给出现过的档：它是分布而不是门禁，八档全列会让一屏挤满 0。
        # 严重度相反——那三档参与门禁判断，缺键会被误读成「没有 blocker」。
        by_category: Counter[str] = Counter()
        resolved = 0
        unresolved_blockers = 0
        rounds: list[int] = []
        chapters: set[str] = set()

        for row in rows:
            severity = row["severity"]
            if severity in by_severity:
                by_severity[severity] += 1
            by_category[row["category"]] += 1
            if int(row["resolved"] or 0):
                resolved += 1
            elif severity == "blocker":
                unresolved_blockers += 1
            rounds.append(int(row["revision_round"] or 0))
            if row["chapter_id"]:
                chapters.add(row["chapter_id"])

        # 完整审稿轮即使没有意见也保留记录；这里统计历史覆盖，不验证当前稿哈希。
        # 手动改稿不一定标记旧轮失效，因此不可把计数用作当前稿审阅或提交门禁。
        review_runs = self._db.query_all(
            """SELECT r.chapter_id FROM finding_review_rounds r
                 JOIN chapters c ON c.chapter_id = r.chapter_id
                 LEFT JOIN finding_review_provenance p ON p.review_id = r.review_id
                WHERE c.project_id = ? AND p.superseded_at IS NULL""",
            (project_id,),
        )
        chapters.update(row["chapter_id"] for row in review_runs)
        total = len(rows)
        return StatsReview(
            review_run_count=len(review_runs),
            finding_total=total,
            by_severity=by_severity,
            by_category=dict(by_category.most_common()),
            resolved_count=resolved,
            unresolved_count=total - resolved,
            resolved_ratio=(resolved / total) if total else None,
            unresolved_blocker_count=unresolved_blockers,
            reviewed_chapter_count=len(chapters),
            max_revision_round=max(rounds) if rounds else 0,
            avg_revision_round=(sum(rounds) / len(rounds)) if rounds else None,
            note=(
                "这里统计未标记失效的历史审校记录，不代表当前稿已经审过。改稿后请到审阅面板确认当前稿状态。"
                "审校次数取完整审稿记录，零意见也计入；覆盖章节兼容历史意见。意见含已解决的，排除换稿后标记失效的历史意见。修订轮次是同一章反复审校的次数，"
                "轮次高说明那一章改了很多遍，不代表质量差。"
            ),
        )

    # ------------------------------------------------------------------
    # 修订链路（接受率）
    # ------------------------------------------------------------------

    def _revision(self, project_id: str) -> StatsRevision:
        """AI 改写的处置结果。

        数据源是 `revision_patches.user_decision`——四档 CHECK 约束
        （pending / accepted / rejected / partial）本来就在表里，所以接受率
        不需要新增任何字段，也不需要往版本表塞草稿中间态。
        """
        rows = self._db.query_all(
            """
            SELECT rp.user_decision, COUNT(*) AS n
              FROM revision_patches rp
              JOIN chapters c ON c.chapter_id = rp.chapter_id
             WHERE c.project_id = ?
               AND NOT (rp.user_decision = 'pending' AND EXISTS (
                   SELECT 1 FROM json_each(rp.based_on_findings) linked
                   JOIN finding_supersessions s ON s.finding_id = linked.value
               ))
             GROUP BY rp.user_decision
            """,
            (project_id,),
        )
        counts = {row["user_decision"]: int(row["n"] or 0) for row in rows}
        accepted = counts.get("accepted", 0)
        partial = counts.get("partial", 0)
        rejected = counts.get("rejected", 0)
        pending = counts.get("pending", 0)
        decided = accepted + partial + rejected

        return StatsRevision(
            patch_total=accepted + partial + rejected + pending,
            accepted_count=accepted,
            partial_count=partial,
            rejected_count=rejected,
            pending_count=pending,
            # 部分接受算接受：用户留下了其中一些编辑，那次改写起了作用。
            acceptance_ratio=((accepted + partial) / decided) if decided else None,
            decided_count=decided,
            note=(
                "接受率 =（全部接受 + 部分接受）÷ 已处置的改写数，"
                "还没处置的不进分母，换稿后失效的待应用补丁不计入当前待办。"
            ),
        )

    # ------------------------------------------------------------------
    # 总结文案
    # ------------------------------------------------------------------

    def _message(
        self, writing: StatsWriting, review: StatsReview, revision: StatsRevision
    ) -> str:
        """一句总结。空态说明为什么没有数，而不是让用户对着一屏 0 猜。"""
        if writing.chapter_count == 0:
            return "这个项目还没有章节，所以字数、完成率、产出趋势都无从计算。写下第一章之后这里就有数了。"
        if writing.committed_chapter_count == 0:
            return (
                f"有 {writing.chapter_count} 章，但还没有任何一章提交入库。"
                "字数统计只算已落到正文的内容，所以现在还是 0。"
            )
        if review.unresolved_blocker_count:
            return (
                f"已写 {writing.committed_words:,} 字。"
                f"历史记录有 {review.unresolved_blocker_count} 条未解决的阻断级审校意见，请到审阅面板核对当前稿。"
            )
        if writing.streak_days >= 2:
            return f"已写 {writing.committed_words:,} 字，连续 {writing.streak_days} 天有产出。"
        return f"已写 {writing.committed_words:,} 字，共 {writing.committed_chapter_count} 章入库。"
