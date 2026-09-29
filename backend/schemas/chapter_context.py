"""章节聚合上下文的只读 DTO（`GET /api/chapters/{chapter_id}/context`）。

## 为什么是一个聚合端点而不是七八个小端点

左栏资料区、状态线、纸底导航、AI 坞起手信息需要的都是「本章周边」。
分开拉会出现七八个 loading 依次闪烁，更要紧的是切章时的竞态：
旧请求晚到会覆盖新章节的数据。一次请求配一个 AbortController
把这两个问题一起解决。

## 为什么有 unavailable 而不是让字段返回空数组

空数组与「这块功能还没接」是两件事。混成一句「暂无数据」是在陈述一个
错误的事实：用户会以为自己还没写设定，实际是后端没有这个数据源。
所以拿不到的区块各记一条 `ChapterContextUnavailable`，reason 说清
缺什么、需要什么才有（规格 23.1）。

`identity.target_words` 曾经是其中一条：chapters 表没有这一列，只能返回 null。
迁移 027 补了章节级目标（侧表 chapter_word_targets）之后，它只表示「本章
自己设的值」，作品默认另放 `default_target_words`。仍然绝不拿 word_count
冒充目标——那会让状态线显示「本章 2340 / 目标 2340」，用户以为写完了；
也不把作品默认塞进 target_words：两个粒度混成一个数，用户分不清这一章
是定过了还是在跟随默认，改了作品默认也不知道哪些章会跟着变。

## extra="forbid"

字段集与 `frontend/src/features/chapter/chapterContextTypes.ts` 逐字段对齐。
多出一个后端字段前端不会用，少一个前端会读到 undefined，两种都不该静默
发生，所以这里禁止额外字段——写错字段名会在构造 DTO 时立刻抛，
而不是在界面上表现为一块空白。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

#: 与其他 DTO 一致：显式声明 protected_namespaces 为空。
#: extra="forbid" 的理由见模块文档。
_DTO = ConfigDict(protected_namespaces=(), extra="forbid")


class ChapterEntityRef(BaseModel):
    """本章相关的一个实体。

    `source` 必须如实回传：用户需要知道「本章出场角色」是从已确认事实
    反查的，不是有人手工标注的。本轮唯一来源是 truth_events，
    所以恒为 'truth_event'；narrative_line / outline 两个取值是前端类型
    已经预留的位置，后端接上再填。
    """

    model_config = _DTO

    asset_id: str
    asset_type: str
    name: str
    #: 数据来源。truth_event 表示从该章的已确认事实反查。
    source: str
    #: 该实体在本章被提及的次数，用于排序。subject 与 object 各算一次。
    mentions: int


class ChapterForeshadowRef(BaseModel):
    """本章相关的伏笔。过期与待回收要分开——前者需要立刻决定。

    `status` 是资产状态（canon / plan），不是回收状态。回收状态在
    payload.state 里，取值 planned / paid_off / abandoned，而 paid_off
    与 abandoned 已在 SQL 层被 `list_due_foreshadows` 排除，
    根本不会出现在这个响应里。
    """

    model_config = _DTO

    asset_id: str
    name: str
    #: 计划回收章节号（payload 的 expected_payoff_chapter）。未设置时 null。
    due_chapter: int | None
    #: 已过期：计划回收章节早于本章，且仍未回收。
    overdue: bool
    status: str


class ChapterOutlineRef(BaseModel):
    """本章大纲。三级里与本章直接相关的那一条。"""

    model_config = _DTO

    outline_id: str
    level: str
    content: str
    status: str


class ChapterIdentity(BaseModel):
    """章节自身的身份与进度。"""

    model_config = _DTO

    chapter_id: str
    project_id: str
    volume_id: str
    volume_number: int
    volume_title: str
    chapter_number: int
    title: str
    status: str
    word_count: int
    #: 本章单独设定的目标字数；没设过为 null（迁移 027）。
    #: 不拿作品默认填它：两个粒度要分得清，见模块文档。
    target_words: int | None = None
    #: 作品默认的单章目标字数。本章没设时写手与字数判定用的就是它。
    default_target_words: int | None = None
    has_draft: bool


class ChapterNeighbor(BaseModel):
    """相邻章节。纸底「上一章 / 下一章」用它。

    跨卷也算相邻：按项目内 chapter_number 排序，不在卷边界断开——
    写完一卷最后一章，下一步就是下一卷第一章。
    """

    model_config = _DTO

    chapter_id: str
    chapter_number: int
    title: str


class ChapterContextUnavailable(BaseModel):
    """某个区块不可用时的说明。reason 要说清缺什么、需要什么才有。"""

    model_config = _DTO

    block: str
    reason: str


class ChapterContextResponse(BaseModel):
    """聚合响应。字段集与前端 `ChapterContextResponse` 逐字段对齐。"""

    model_config = _DTO

    identity: ChapterIdentity
    #: 本章出场角色等实体。为空数组表示确实没有，不是没接通。
    entities: list[ChapterEntityRef] = Field(default_factory=list)
    foreshadows: list[ChapterForeshadowRef] = Field(default_factory=list)
    outlines: list[ChapterOutlineRef] = Field(default_factory=list)
    #: 本项目生效中的红线条数。UI 只需让用户知道它在生效。
    redline_count: int = 0
    previous: ChapterNeighbor | None = None
    next: ChapterNeighbor | None = None
    #: 未接通或无法计算的区块。前端据此显示「暂不可用」并说明原因。
    unavailable: list[ChapterContextUnavailable] = Field(default_factory=list)
