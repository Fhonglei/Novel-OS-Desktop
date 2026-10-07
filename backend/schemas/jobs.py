"""Jobs 控制面的稳定 DTO。"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


_DTO = ConfigDict(extra="forbid", protected_namespaces=())


class JobType(str, Enum):
    """任务类型。

    这一组值受 `jobs.job_type` 的 CHECK 约束限制，加值必须同步改迁移——
    SQLite 改不了 CHECK，所以那是一次整表重建（见迁移 017）。
    `test_phase9_architecture_guards.py` 锁住这两侧一致。
    """

    CHAPTER_GENERATE = "chapter_generate"
    CHAPTER_REVIEW = "chapter_review"
    CHAPTER_REVISE = "chapter_revise"
    SELECTION_POLISH = "selection_polish"
    SELECTION_REWRITE = "selection_rewrite"
    SELECTION_EXPAND = "selection_expand"
    CHAT_MESSAGE = "chat_message"
    MEMORY_EXTRACT = "memory_extract"
    IMPORT = "import"
    # 迁移 017 新增。命名跟着操作对象走：续写吃的是光标之前的上下文，
    # 不是一段选区，所以不叫 selection_continue。
    CHAPTER_CONTINUE = "chapter_continue"
    CHAPTER_SUMMARIZE = "chapter_summarize"


class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    AWAITING_USER = "awaiting_user"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self in {self.COMPLETED, self.FAILED, self.CANCELLED}


class JobView(BaseModel):
    model_config = _DTO

    job_id: str
    project_id: str
    chapter_id: str | None = None
    # 列表只读补充名称；单条任务、控制响应和历史记录可不带这些字段。
    project_title: str | None = None
    chapter_title: str | None = None
    chapter_number: int | None = None
    job_type: JobType
    status: JobStatus
    current_node: str | None = None
    thread_id: str
    progress_note: str | None = None
    error_type: str | None = None
    error_detail: str | None = None
    tokens_used: int = 0
    cost_used: float = 0.0
    revision_round: int = 0
    created_at: str
    updated_at: str
    finished_at: str | None = None
    dismissed_at: str | None = None
    """用户把这条任务从首页待办里划掉的时刻，None 表示还在待办里（迁移 023）。

    要回传给前端：划掉之后那一行得当场消失或改样式，否则用户不知道刚点的那下
    有没有生效，只会再点一次。
    """


class JobListResponse(BaseModel):
    model_config = _DTO

    items: list[JobView]
    total: int
    limit: int
    offset: int


class JobControlRequest(BaseModel):
    model_config = _DTO

    reason: str | None = Field(default=None, max_length=500)


class RerunNodeRequest(BaseModel):
    model_config = _DTO

    node_name: str | None = Field(default=None, min_length=1, max_length=200)


class ResolveInterruptRequest(BaseModel):
    model_config = _DTO

    decision: str = Field(min_length=1, max_length=100)
    payload: dict[str, Any] = Field(default_factory=dict)


class ResumeCheckpointRequest(BaseModel):
    model_config = _DTO

    checkpoint_id: str | None = Field(default=None, min_length=1, max_length=200)


class BlueprintResponse(BaseModel):
    """检查点里的章节蓝图，供向导第 3 步核对产物。

    `blueprint` 为 None 时 `message` 一定有话说明为什么没有——
    「置灰不给原因」是这类界面最不该有的东西（规格 23.1）。
    """

    model_config = _DTO

    blueprint: dict[str, Any] | None = None
    message: str | None = None


class JobWorkflowSnapshot(BaseModel):
    """只读工作流产物，让向导按真实结果恢复步骤，不暴露原始上下文。"""

    model_config = _DTO

    job_id: str
    operation: str | None = None
    instruction: str | None = None
    blueprint: dict[str, Any] | None = None
    blueprint_hash: str | None = None
    blueprint_source_job_id: str | None = None
    specialist_checks: list[str] = Field(default_factory=list)
    pacing_plan: dict[str, Any] | None = None
    foreshadow_plan: dict[str, Any] | None = None
    generation_params: dict[str, Any] = Field(default_factory=dict)
    completed_nodes: list[str] = Field(default_factory=list)
    prose_draft: str | None = None
    draft_hash: str | None = None
    #: 本任务稿件与已确认且未被新草稿替换的保存正文一致；仅用于展示。
    prose_committed: bool = False
    selected_candidate_id: str | None = None
    revision_round: int = 0
    human_review_decision: str | None = None
    awaiting_explicit_commit: bool = False


class JobEventType(str, Enum):
    STATUS_CHANGED = "status_changed"
    NODE_ENTERED = "node_entered"
    NODE_LEFT = "node_left"
    PROGRESS = "progress"
    TOKENS = "tokens"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self in {
            self.COMPLETED,
            self.FAILED,
            self.CANCELLED,
        }


class JobEvent(BaseModel):
    model_config = _DTO

    job_id: str
    event_type: JobEventType
    sequence: int
    created_at: str
    status: JobStatus | None = None
    node_name: str | None = None
    progress_note: str | None = None
    tokens_delta: int | None = None
    cost_delta: float | None = None
    error_type: str | None = None
    error_detail: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class JobControlResponse(BaseModel):
    model_config = _DTO

    job: JobView
    message: str


class ExecutionUnavailableResponse(BaseModel):
    model_config = _DTO

    detail: str


class JobCandidateView(BaseModel):
    """Jobs 控制面的草稿候选投影。

    候选权威数据在 workflow checkpoint state；本 DTO 只暴露可序列化的
    job/thread 绑定快照，绝不把候选提升为章节正文或 Canon。
    """

    model_config = _DTO

    candidate_id: str
    ordinal: int = Field(ge=1)
    source_node: str
    content: str
    content_hash: str
    revision_round: int = Field(ge=0)
    status: str
    selected: bool = False


class CandidateSelectionRequest(BaseModel):
    model_config = _DTO

    candidate_id: str = Field(min_length=1, max_length=200)


class CandidateListResponse(BaseModel):
    model_config = _DTO

    items: list[JobCandidateView] = Field(default_factory=list)
    message: str | None = None


class FindingListResponse(BaseModel):
    model_config = _DTO

    items: list[dict[str, Any]]


class ContextPacketResponse(BaseModel):
    model_config = _DTO

    packet: dict[str, Any] | None


class ChapterSummaryResponse(BaseModel):
    """一次总结任务的结果。

    `summary` 为 None 表示任务还没跑到出摘要那一步，或者它不是总结任务。
    内容形状见 `schemas.writing.ChapterSummary`——这里用 dict 而不是那个类型，
    是为了让「还没出结果」与「结果是空的」在响应里可区分。
    """

    model_config = _DTO

    summary: dict[str, Any] | None


class JobAcceptedResponse(BaseModel):
    model_config = _DTO

    job: JobView
    stream_url: str


# ============================================================================
# 备用模型确认闸门（迁移 015 的运行时那一半）
# ============================================================================


class FailedRunView(BaseModel):
    """任务里最近一次未成功的调用。数据取自 `agent_runs`。"""

    model_config = _DTO

    run_id: str
    agent_id: str
    agent_name: str | None = None
    node_name: str | None = None
    capability_slot: str
    #: 失败时用的 wire model ID。用户要能看出「换之前是哪个」。
    model_name: str
    provider: str
    status: str
    error_type: str | None = None
    #: 上游错误原文。必须给出来——「配置错了」与「上游临时故障」表现相同，
    #: 但前者该改配置、后者该重试。只说「调用失败」会把配置错误引向无穷重试。
    error_detail: str | None = None
    retry_count: int = 0
    created_at: str


class FallbackOptionView(BaseModel):
    """闸门上可选的一个候选。"""

    model_config = _DTO

    fallback_id: str
    model_config_id: str
    wire_model_id: str
    display_name: str | None = None
    provider_display_name: str
    priority: int
    note: str | None = None


class FallbackOfferResponse(BaseModel):
    """「要不要换模型重试」的待确认信息。

    `can_retry` 为假时一定伴随 `message` 说清为什么。闸门最容易出的错不是
    取不到数，而是给出一个点了没用的按钮。
    """

    model_config = _DTO

    job_id: str
    can_retry: bool
    failure: FailedRunView | None = None
    candidates: list[FallbackOptionView] = Field(default_factory=list)
    message: str


class FallbackRetryRequest(BaseModel):
    model_config = _DTO

    fallback_id: str = Field(min_length=1, max_length=200)


class FallbackRetryResponse(BaseModel):
    model_config = _DTO

    job: JobView
    agent_id: str
    node_name: str | None = None
    #: 这次重试实际会用的 wire model ID。
    wire_model_id: str
    message: str
