"""数据统计（作者视角）的只读聚合契约。

规格依据：18.1（首屏与统计口径）、23.1（空态也要说明发生了什么）、
最高原则 13（草稿不是事实）。

## 为什么这一屏不含 token 与费用

`layouts/navDestinations.ts` 的边界 3：**数据统计 ≠ 调用统计**。这一屏回答
「我写了多少」，token / 费用 / 调用次数回答「我花了多少钱」，后者已经在模型
中心的调用统计页（`/api/usage/summary`）。两者使用时机完全不同，放一屏会让
作者每次想看进度都先看见一堆基础设施数字。

## 字数的口径只有一个，必须写在界面上

所有字数都来自 `chapter_versions`，而草稿不进版本表（原则 13）。所以这里的
「字数」一律是**已经落到正文的字数**，不是「今天在编辑器里敲了多少」。
`dashboard_service` 的模块文档要求 UI 文案说清这一点，本接口同样适用——
所以口径不靠前端硬编码，由 `note` 字段随数据一起下发。

## 为什么有 unavailable 这个列表

「AI 生成字数 / 人工修改字数」算不出来，而这**不是遗漏，是一个决定**：
补丁应用刻意不在 `chapter_versions` 留版本（见 `StatsUnavailable` 的说明），
所以 AI 改写的字数无法与手工编辑区分。

把它做成一个带原因的数据项而不是前端写死的一句话，是因为「为什么没有这个数」
本身是用户会问的问题，答案要跟着数据走。规格 23.1 的口径：不编造指标，
但也不留一个没有解释的空白。

## 为什么比率是 None 而不是 0

「没有目标总字数」与「进度 0%」不是一回事，「还没有任何审校」与「通过率 0%」
更不是。除数为零时给 None，让界面显示「还没有数据」而不是一个看着像事实的 0。
这与 `DashboardProjectCard.today_words` 同一理由。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

_DTO = ConfigDict(protected_namespaces=())


class StatsDailyOutput(BaseModel):
    """某一天真正落到正文的字数。

    可以是负数：那天删的字比加的多。负数照实给出——把它截到 0 会让
    「今天在精简」看起来像「今天没写」。
    """

    model_config = _DTO

    day: str = Field(description="本地日期，YYYY-MM-DD")
    words: int = Field(description="当日相邻版本差分之和，可为负")


class StatsWriting(BaseModel):
    """写作链路。全部来自 chapters 与 chapter_versions。"""

    model_config = _DTO

    committed_words: int
    draft_words: int = 0
    committed_chapter_count: int
    chapter_count: int
    target_total_words: int | None
    #: 已提交字数 / 用户自己填的目标总字数。没填目标时为 None，不假装 0%。
    progress_ratio: float | None
    #: 已提交章节 / 全部章节。一章都没有时为 None。
    chapter_completion_ratio: float | None
    avg_chapter_words: int | None
    #: 统计窗口内每一天的产出，**只含有产出记录的那些天**。
    #:
    #: 不补零：「那天净写了 0 字」（改了又删回去）与「那天没碰过正文」在库里是
    #: 两件事，补零会把后者伪装成前者。前端要画满窗口的话，用下面两个端点
    #: 自己铺格子。
    daily_output: list[StatsDailyOutput]
    window_days: int
    #: 窗口的两端（本地日期，YYYY-MM-DD，含首含尾）。
    #:
    #: 为什么必须由后端给：窗口是拿**服务端的本地今天**算的，前端自己算
    #: `new Date()` 在跨零点或时区不一致时会错开一天，于是柱子对不上轴标。
    #:
    #: 也是柱图能正确表达「缺一根就是那天没写」的前提——只画 daily_output
    #: 里存在的那些天，缺口永远不会出现（实测：只有一天有产出时，那一根
    #: 柱子被 flex 撑满整幅，画面上是一个通幅的紫色实心块）。
    window_start: str
    window_end: str
    #: 窗口内日均。除数是**有产出的天数**而不是窗口长度——见 service 里的说明。
    avg_daily_words: int | None
    active_day_count: int
    streak_days: int
    #: 连续天数的判定方式，随数据下发，避免前端自己解释错。
    streak_note: str
    #: 字数口径。必须显示。
    note: str


class StatsReview(BaseModel):
    """审校链路。来自 findings。

    没有「通过率」这一项：门禁只看 blocker 数量与用户确认，不用百分制总分
    （见 `findings` 表注释与 schemas/inspector.py 文件头）。所以这里给
    「已解决比例」——它是确定性计数的除法，不是对质量的评价。
    """

    model_config = _DTO

    finding_total: int
    #: 三档齐全，值为 0 也给。前端不该靠「键不存在」推断「没有 blocker」。
    by_severity: dict[str, int]
    by_category: dict[str, int]
    resolved_count: int
    unresolved_count: int
    resolved_ratio: float | None
    unresolved_blocker_count: int
    review_run_count: int = 0
    reviewed_chapter_count: int
    max_revision_round: int
    avg_revision_round: float | None
    note: str


class StatsRevision(BaseModel):
    """修订链路：AI 提出的改写被接受了多少。

    数据源是 `revision_patches` 而不是版本表——见 `StatsUnavailable`。
    `partial` 算进接受：用户接受了其中一部分编辑，那次改写是有价值的。
    分开给出计数，让界面能把「全接受」与「部分接受」显示成两档。
    """

    model_config = _DTO

    patch_total: int
    accepted_count: int
    partial_count: int
    rejected_count: int
    pending_count: int
    #: (accepted + partial) / 已决定数。一条都还没决定时为 None。
    acceptance_ratio: float | None
    decided_count: int
    note: str


class StatsUnavailable(BaseModel):
    """一个刻意不提供的指标，与不提供的原因。

    ## 为什么「AI 生成字数」永远在这个列表里

    补丁应用只改 `draft_content`，不在 `chapter_versions` 留版本
    （`revision_patch_service` 模块文档），所以 AI 写的正文最终以
    `source='commit'` 落进版本表，与「用户自己手写完提交」的记录长得一样。

    让补丁也留一版就能区分，但那样「回退到 v2」会从「回到我确认过的正文」
    变成「回到某次改写的中途」——版本表的语义是正文的历史，塞进草稿中间态
    会让回退这个救命功能的含义变模糊。字数归属的价值不如版本表语义清楚重要，
    所以这是一个**决定**而不是待办。接受率改从 `revision_patches` 算，
    那张表本来就记着每次改写的处置结果。
    """

    model_config = _DTO

    metric: str
    reason: str


class StatsResponse(BaseModel):
    """一个项目的作者视角统计。只读，不产生任何副作用。"""

    model_config = _DTO

    project_id: str
    project_title: str
    writing: StatsWriting
    review: StatsReview
    revision: StatsRevision
    unavailable: list[StatsUnavailable]
    #: 一句总结。空项目时说明为什么没有数，而不是给一屏 0。
    message: str
