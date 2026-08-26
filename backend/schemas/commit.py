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
