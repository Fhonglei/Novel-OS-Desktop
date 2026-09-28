"""Phase 9 提交与闭环 API 契约。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class MemoryPatchUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    entity_id: str = Field(min_length=1, max_length=200)
    field: str = Field(min_length=1, max_length=200)
    old_value: str | None = Field(default=None, max_length=20_000)
    new_value: str | None = Field(default=None, max_length=20_000)
    source: str | None = Field(default=None, max_length=2_000)
    confidence: float | None = Field(default=None, ge=0, le=1)


class MemoryPatchNote(BaseModel):
    """新增 / 移除 / 冲突里的一条。

    ## 为什么这三类的结构比 `updates` 松

    `updates` 会被 `commit_service` 投影成可勾选的 Canon 变更行，勾上就写
    `fact_assertions`——所以它的每个字段都有确定去处，缺一个就写不进去。

    这三类不进那条路：新增实体要用户到 Story Bible 里建（`entity_id` 还不
    存在），移除与冲突是给用户看的提示。它们的用途是「让作者知道本章还牵动了
    什么」，因此只要求说得清楚，不要求可直接写库。

    仍然给出显式模型而不是任由 `dict`：Agent 拿到的是这个 schema，字段名不
    固定的话每次输出的键都可能不同，界面就没法稳定显示。
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    #: 这条讲的是什么实体。新增时可能库里还没有，所以用名字而不是 id。
    entity_name: str = Field(min_length=1, max_length=200)
    #: 已登记实体才有 id；新增的留空。填了就必须是真实 `bible_assets.asset_id`。
    entity_id: str | None = Field(default=None, max_length=200)
    #: 一句话说清是什么事。中文，面向作者（规格 23.1）。
    description: str = Field(min_length=1, max_length=2_000)
    #: 正文里的依据。作者要能回去核对，所以要求引原文而不是概述。
    source: str | None = Field(default=None, max_length=2_000)


class MemoryPatchProposal(BaseModel):
    """Memory Extractor 的产出（规格 5.4、17.3、18.4）。

    ## 这是候选，不是 Canon

    落库止于 `memory_patches` 表。哪几条真的写进正式设定，由用户在设定变更
    确认界面逐条勾（最高原则 12、13）。Agent 无从、也不该决定这件事。

    ## `updates` 的 `entity_id` 必须是已登记资产

    `commit_service` 应用一条更新时会先查 `bible_assets`，查不到就整条拒绝并
    提示「请先在 Story Bible 中创建该实体」。因此 prompt 里给了实体清单，
    要求只在清单内选——凭名字编一个 id 的结果是那条更新永远写不进去，而
    用户在界面上看到的是一条可勾选的行，勾了才报错。
    """

    model_config = ConfigDict(extra="forbid")

    #: 新出现的实体或事实。用户需自行到 Story Bible 建条目，不自动创建。
    adds: list[MemoryPatchNote] = Field(default_factory=list, max_length=50)
    #: 既有实体的字段级变化。只有这一类会被投影成可勾选的 Canon 变更行。
    updates: list[MemoryPatchUpdate] = Field(default_factory=list, max_length=50)
    #: 本章明确不再成立的事实（角色死亡、物品损毁、关系断绝等）。
    removes: list[MemoryPatchNote] = Field(default_factory=list, max_length=50)
    #: 与既有设定相抵触之处。带冲突的更新行在界面上默认不勾选。
    conflicts: list[MemoryPatchNote] = Field(default_factory=list, max_length=50)


class MemoryPatchView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patch_id: str
    job_id: str | None
    chapter_id: str
    adds: list[dict[str, object]]
    updates: list[MemoryPatchUpdate]
    removes: list[dict[str, object]]
    conflicts: list[dict[str, object]]
    requires_user_confirm: bool
    applied: bool
    created_at: str


class CanonChangeProposal(BaseModel):
    """用户可勾选的一条 Canon 变更投影，非 Canon 写入 payload。"""

    model_config = ConfigDict(extra="forbid")

    proposal_id: str = Field(min_length=1, max_length=200)
    kind: Literal["asset", "truth_event", "fact_assertion", "memory_patch"]
    project_id: str
    chapter_id: str
    source_id: str
    entity_label: str | None = Field(default=None, max_length=500)
    attribute: str | None = Field(default=None, max_length=500)
    old_value: str | None = Field(default=None, max_length=20_000)
    new_value: str | None = Field(default=None, max_length=20_000)
    source: str | None = Field(default=None, max_length=2_000)
    conflict_id: str | None = None
    conflict_status: Literal["none", "open", "intentional", "fixed", "ignored"] = "none"
    status: Literal["candidate", "proposed", "confirmed", "rejected", "applied"]
    created_at: str
    selected_by_default: bool


class ConflictView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conflict_id: str
    project_id: str
    chapter_id: str
    conflict_type: str
    severity: Literal["blocker", "major", "minor"]
    description: str
    resolution: Literal["open", "intentional", "fixed", "ignored"]
    resolution_reason: str | None = None
    created_at: str


class PrepareCommitResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chapter_id: str
    project_id: str
    job_id: str | None = None
    draft_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    chapter_status: str
    awaiting_explicit_commit: bool
    proposals: list[CanonChangeProposal]
    conflicts: list[ConflictView]
    blocker_count: int = Field(ge=0)
    message: str | None = None


class CommitChapterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    base_draft_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    selected_proposal_ids: list[str] = Field(default_factory=list, max_length=2_000)
    explicit_confirmation: bool
    #: 提交成功后立刻在同一请求里跑本章的提交后闭环（规格第 16 章）。
    #:
    #: ## 为什么默认开启
    #:
    #: 闭环第 1 项写 `chapters.summary`，而它是 `ContextBuilder` 第 9b 档的
    #: 唯一数据源。漏跑一次的代价不是当场报错，是那一章从此在后续章节的上下文里
    #: 只剩一条 `no_data` —— 写到第几十章才会表现为「AI 忘了中间那些章」，
    #: 届时极难追查。
    #:
    #: 原先唯一的触发点是确认面板上的一个按钮（前端 `runPending()`）。
    #: 「用户记得点」不是记忆链该依赖的前提。
    #:
    #: 关掉它的正当用途：测试要断言任务停在 pending，或用户想手动逐项看结果。
    auto_run_postcommit: bool = True

    @model_validator(mode="after")
    def require_confirmation(self) -> "CommitChapterRequest":
        if not self.explicit_confirmation:
            raise ValueError("必须明确确认后才能提交 Canon。")
        if len(set(self.selected_proposal_ids)) != len(self.selected_proposal_ids):
            raise ValueError("不能重复提交同一条 Canon 变更。")
        return self


class CommitChapterResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chapter_id: str
    word_count: int
    version_number: int
    assets_updated: int
    truth_events_written: int
    fact_assertions_written: int
    assertions_closed: int
    postcommit_tasks_scheduled: int
    idempotent: bool = False
    message: str | None = None
    #: 随本次提交自动执行的闭环结果。`None` 表示没跑（请求关掉了，或本次是
    #: 幂等重复提交）。
    #:
    #: 内嵌完整结果而不是只给个计数：闭环里有失败项时，用户需要当场知道**哪一项**
    #: 失败了才能决定是重试还是去配模型。只回一个「2 项失败」等于把人赶去另一个
    #: 界面重新查一遍。
    postcommit: "PostcommitRunResponse | None" = None


class UnappliedMemoryUpdate(BaseModel):
    """一笔未应用的 MemoryPatch 字段更新，带它所在的章。"""

    model_config = ConfigDict(extra="forbid")

    patch_id: str
    chapter_id: str
    #: 章号。界面要显示「第 12 章」而不是一串 id，用户也靠它决定去哪一章处理。
    chapter_number: int
    field: str
    old_value: str | None = None
    new_value: str | None = None
    source: str | None = None
    created_at: str


class UnappliedEntityUpdates(BaseModel):
    """某个实体名下全部未应用的更新。

    按实体聚合而不是按章：用户关心的是「林烬的修为到底是哪个值」，
    而那笔更新可能散在第 12、40、97 章。
    """

    model_config = ConfigDict(extra="forbid")

    entity_id: str
    #: 实体展示名。id 对用户没有意义（规格 18.4 的示例显示的是「林烬」）。
    entity_label: str
    updates: list[UnappliedMemoryUpdate]
    #: 名下最早那一笔更新的章号。越早没处理的越该先看——它被后续章节引用得最多。
    earliest_chapter: int


class ApplyMemoryUpdatesRequest(BaseModel):
    """已提交章节补应用记忆更新（见 `StateManager.apply_memory_updates`）。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    selected_proposal_ids: list[str] = Field(min_length=1, max_length=2_000)
    #: 与章提交一致：必须由界面上的显式确认发起，不接受静默调用。
    explicit_confirmation: bool

    @model_validator(mode="after")
    def require_confirmation(self) -> "ApplyMemoryUpdatesRequest":
        if not self.explicit_confirmation:
            raise ValueError("必须明确确认后才能写入 Canon。")
        if len(set(self.selected_proposal_ids)) != len(self.selected_proposal_ids):
            raise ValueError("不能重复应用同一笔记忆更新。")
        return self


class ApplyMemoryUpdatesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chapter_id: str
    fact_assertions_written: int = Field(ge=0)
    assertions_closed: int = Field(ge=0)
    message: str


class UnappliedMemoryUpdatesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[UnappliedEntityUpdates]
    #: 全部未应用更新的笔数（不是实体数）。
    total_updates: int = Field(ge=0)
    message: str


class MarkConflictIntentionalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str = Field(min_length=1, max_length=2_000)


class PostcommitTaskView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    chapter_id: str
    project_id: str
    task_type: str
    status: Literal["pending", "running", "completed", "failed"]
    attempt_count: int = Field(ge=0)
    last_error: str | None = None
    created_at: str
    updated_at: str


class PostcommitTaskListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[PostcommitTaskView]
    #: 尚未成功完成的任务数（pending + failed）。
    #:
    #: 独立给一个计数而不是让前端数 `items`：列表可能被 status 过滤，
    #: 数出来的结果会把「只看 completed」误读成「已无待办」。界面必须能
    #: 明确知道还剩多少，否则用户会以为闭环已经完成（规格第 16 章要求
    #: 失败项在后台任务面板可见）。
    pending_count: int = Field(default=0, ge=0)
    message: str | None = None


class PostcommitRetryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task: PostcommitTaskView
    message: str


class PostcommitRunRequest(BaseModel):
    """受控的前台批量执行请求（规格第 16 章）。

    桌面单机场景不引入常驻 worker，后处理由前台显式触发。`limit` 有硬上限，
    不接受无界执行。
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    chapter_id: str | None = Field(default=None, max_length=200)
    project_id: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=10, ge=1, le=50)


class PostcommitRunResultView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    task_type: str
    status: str
    attempt_no: int | None = None
    audit_id: str | None = None
    error: str | None = None


class PostcommitRunResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    executed: list[PostcommitRunResultView]
    completed: int = Field(ge=0)
    failed: int = Field(ge=0)
    #: 本次执行之后仍未完成的任务数。
    pending_remaining: int = Field(ge=0)
    limit: int = Field(ge=1)
    message: str


class PostcommitTaskAuditView(BaseModel):
    """一次任务执行的结构化审计（迁移 012）。不是事实源。"""

    model_config = ConfigDict(extra="forbid")

    audit_id: str
    task_id: str
    task_type: str
    project_id: str
    chapter_id: str
    outcome: Literal["success", "failed"]
    attempt_no: int = Field(ge=1)
    summary: dict[str, object]
    written: dict[str, object]
    error_message: str | None = None
    started_at: str
    finished_at: str


class PostcommitTaskAuditListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[PostcommitTaskAuditView]
    message: str | None = None


# `CommitChapterResponse.postcommit` 前向引用了下面才定义的
# `PostcommitRunResponse`。不 rebuild 的话，第一次校验该字段时抛
# `PydanticUndefinedAnnotation`，而那个报错发生在**提交成功之后**的响应序列化里
# —— Canon 已经写进库，用户看到的却是 500。所以这一行不是整洁问题。
#
# 为什么不把 PostcommitRunResponse 挪到前面：它与
# PostcommitRunRequest/ResultView 是一组，拆开会让「闭环那一组 schema」在文件里
# 断成两截。前向引用加 rebuild 是更小的代价。
CommitChapterResponse.model_rebuild()
