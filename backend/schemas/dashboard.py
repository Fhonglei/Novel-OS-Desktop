"""首页驾驶舱的只读聚合契约。

## 为什么单独一个接口

驾驶舱一屏要显示：项目卡（字数、章节、进度）、今日产出、待办任务、
系统就绪度。这些数分散在 projects / chapters / chapter_versions / jobs /
capability_bindings 五张表里。让前端拉五个接口再自己拼，会出现
五个 loading 依次闪烁，且切项目时容易出现「项目 A 的字数配 项目 B 的任务」。

## 为什么今日产出可以为 null

「今日新增 0 字」与「算不出今日新增」在界面上必须分开：前者是事实，
后者说明这个项目还没有任何版本记录可供对比。规格 23.1 的口径——
空态也要说明发生了什么。所以 `today_words` 是 `int | None`，
`today_words_note` 给出算不出来时的原因。

## 为什么没有「完成度评分」

与 `StoryHealthReport` 同一理由（见 schemas/inspector.py 文件头）：
只给确定性计数。进度条用的是「已提交字数 / 用户自己填的目标总字数」，
是除法而不是评价，且目标没填时不显示进度条而不是假装 0%。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

_DTO = ConfigDict(protected_namespaces=())


class DashboardProjectCard(BaseModel):
    """项目卡。一个项目在驾驶舱上的全部数字。"""

    model_config = _DTO

    project_id: str
    title: str
    genre: str
    #: 已提交章节的字数合计。草稿不计（规格最高原则 13）。
    committed_words: int = 0
    draft_words: int = 0
    target_total_words: int | None = None
    #: 已提交字数占目标的比例，0 到 1。目标未填时为 None，UI 不画进度条。
    progress_ratio: float | None = None
    chapter_count: int = 0
    committed_chapter_count: int = 0
    volume_count: int = 0
    #: 今日新增字数。算不出来时为 None，理由见 `today_words_note`。
    today_words: int | None = None
    today_words_note: str | None = None
    #: 未回收且已过期的伏笔数。这是本产品的差异点，必须出现在首屏。
    overdue_foreshadow_count: int = 0
    #: 未回收（含未到期）的伏笔总数。
    pending_foreshadow_count: int = 0
    #: 等用户确认的 Canon 提案数。
    pending_proposal_count: int = 0
    #: 未应用的 MemoryPatch 数（`memory_patches.applied = 0`）。
    #:
    #: ## 为什么单列一个计数
    #:
    #: MemoryPatch 由提交后闭环提取，写库止于候选，必须用户显式确认才落 Canon
    #: （最高原则 12、13）。这条纪律不能放宽。
    #:
    #: 但确认入口只有一个：**提交某一章时**的确认面板，而它只列该章的提案。
    #: 提交第 5 章时没勾的更新，此后再没有任何界面会提到它——补丁在库里静静累积，
    #: 而角色的修为、存活状态就停在旧值，正文继续往前写。
    #:
    #: 所以这个计数的作用是把「悄悄累积」变成「首屏可见」。它不替用户做决定，
    #: 只保证他知道有多少笔没决定。
    unapplied_memory_patch_count: int = 0
    #: 未解决的审校意见，按严重度。含为 0 的档位，UI 不必自己聚合。
    unresolved_findings: dict[str, int] = Field(default_factory=dict)
    #: 最近一次有内容变动的时间（章节或版本）。从未写过时为 None。
    last_activity_at: str | None = None
    updated_at: str


class DashboardTask(BaseModel):
    """一条待办或最近任务。

    `kind` 区分两类来源：`job` 是工作流任务，`chapter` 是停在某个
    非提交状态的章节。两者都需要用户回去处理，但入口不同。
    """

    model_config = _DTO

    kind: Literal["job", "chapter"]
    #: job 时是 job_id，chapter 时是 chapter_id。
    ref_id: str
    project_id: str | None = None
    chapter_id: str | None = None
    #: 面向用户的一句中文描述。
    label: str
    status: str
    #: 是否需要用户动手。用来决定用 --needs 还是 --auto 配色。
    needs_user: bool = False
    updated_at: str | None = None


class DashboardReadiness(BaseModel):
    """开写前的配置就绪度摘要。

    驾驶舱不重复整个 ReadinessReport，只给「能不能开写」与一句话原因。
    未就绪时首屏的主操作按钮必须置灰并说明缺什么（规格 18.5、3.2）。
    """

    model_config = _DTO

    ready: bool = False
    unbound_required_count: int = 0
    unbound_optional_count: int = 0
    #: 一句中文结论。就绪时说「可以开写」，否则说缺哪几个槽位。
    message: str = ""


class DashboardResponse(BaseModel):
    """驾驶舱一屏所需的全部数据。"""

    model_config = _DTO

    projects: list[DashboardProjectCard] = Field(default_factory=list)
    #: 建议「继续写」的项目。取最近活动的那个；没有项目时为 None。
    suggested_project_id: str | None = None
    #: 该项目里建议继续写的章节。没有在写的章节时为 None。
    suggested_chapter_id: str | None = None
    suggested_chapter_label: str | None = None
    tasks: list[DashboardTask] = Field(default_factory=list)
    readiness: DashboardReadiness
    #: 全部项目合计的今日新增字数。各项目都算不出时为 None。
    today_words_total: int | None = None
    #: 今日调用与花费。取自 agent_runs，与控制台用量同源。
    today_run_count: int = 0
    today_cost: float = 0.0
    #: 今日有 token 但没算出金额的调用数。大于 0 说明金额被低估。
    today_cost_is_partial: bool = False
    message: str
