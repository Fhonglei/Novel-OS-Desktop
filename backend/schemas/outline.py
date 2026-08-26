"""Phase 6 大纲数据契约。

三级大纲严格只有 volume、near_term、chapter；全书主线属于 narrative_line 的 main 类型，
不是第四种大纲层级。所有模型仅表达提案与确定性校验，不执行 Agent 或数据库操作。
"""
from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from schemas.bible import NarrativeLineState, OutlineLevel

_MODEL = ConfigDict(extra="forbid", str_strip_whitespace=True, protected_namespaces=())


class OutlinePatchOperation(str, Enum):
    CREATE = "create"
    UPDATE = "update"


class OutlineWriteStatus(str, Enum):
    """Patch 不可请求直接写 Canon，只能创建 proposal 层。"""
    CANDIDATE = "candidate"
    PLAN = "plan"


class NarrativeLineLinkInput(BaseModel):
    model_config = _MODEL
    line_asset_id: str = Field(min_length=1)
    role: str = Field(default="advance", min_length=1, max_length=64)


class OutlineSnapshot(BaseModel):
    """交给大纲导演的现有大纲只读快照。

    带上 revision 是为了让 Agent 提更新项时能填对 expected_revision——
    它无法查库，只能依赖这份快照。
    """
    model_config = _MODEL
    asset_id: str
    level: OutlineLevel
    name: str
    status: str
    revision: int = Field(ge=1)
    covers_from: int | None = None
    covers_to: int | None = None
    volume_number: int | None = None
    summary: str = ""


class OutlineDraft(BaseModel):
    model_config = _MODEL
    level: OutlineLevel
    name: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1)
    covers_from: int | None = Field(default=None, ge=1)
    covers_to: int | None = Field(default=None, ge=1)
    volume_id: str | None = None
    volume_number: int | None = Field(default=None, ge=1)
    beats: list[str] = Field(default_factory=list)
    narrative_lines: list[NarrativeLineLinkInput] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_scope(self) -> "OutlineDraft":
        if self.covers_from is not None and self.covers_to is not None and self.covers_to < self.covers_from:
            raise ValueError("大纲覆盖范围非法：结束章节不能早于起始章节。")
        if self.level is OutlineLevel.CHAPTER:
            if self.covers_from is None or self.covers_to is None or self.covers_from != self.covers_to:
                raise ValueError("单章纲必须明确且只覆盖一章。")
        if self.level is OutlineLevel.VOLUME and self.volume_number is None and self.volume_id is None:
            raise ValueError("卷纲必须指定 volume_number 或 volume_id。")
        if self.level is OutlineLevel.NEAR_TERM and (self.covers_from is None or self.covers_to is None):
            raise ValueError("近纲必须指定覆盖章节范围。")
        return self


class OutlinePatchItem(BaseModel):
    model_config = _MODEL
    operation: OutlinePatchOperation
    draft: OutlineDraft
    asset_id: str | None = None
    expected_revision: int | None = Field(default=None, ge=1)
    target_status: OutlineWriteStatus = OutlineWriteStatus.PLAN

    @model_validator(mode="after")
    def validate_operation(self) -> "OutlinePatchItem":
        if self.operation is OutlinePatchOperation.CREATE:
            if self.asset_id is not None:
                raise ValueError("新建大纲项不得携带已有 asset_id。")
            # 新建项带 expected_revision 会让 payload 里的 revision 从 2 起算，
            # 而 outlines 与 outline_asset_projections 的 revision 固定从 1 起算，
            # 三处立刻不一致。宁可在契约层拒绝，也不要写进去再靠一致性校验发现。
            if self.expected_revision is not None:
                raise ValueError(
                    "新建大纲项不得携带 expected_revision：新建的 revision 恒为 1。"
                )
        if self.operation is OutlinePatchOperation.UPDATE:
            if not self.asset_id:
                raise ValueError("更新大纲项必须提供 asset_id。")
            if self.expected_revision is None:
                raise ValueError("更新大纲项必须提供 expected_revision，防止覆盖较新的版本。")
        return self


class OutlinePatch(BaseModel):
    """待用户确认的大纲变更集合，不能把 status 指定为 canon。"""
    model_config = _MODEL
    patch_id: str = Field(min_length=1)
    project_id: str = Field(min_length=1)
    items: list[OutlinePatchItem] = Field(min_length=1)
    reason: str = Field(min_length=1)
    requires_user_confirm: Literal[True] = True
    request_id: str | None = None


class OutlinePatchProposal(BaseModel):
    model_config = _MODEL
    patch: OutlinePatch
    summary: str = Field(min_length=1)
    created_asset_ids: list[str] = Field(default_factory=list)


class ManualOutlinePatchRequest(BaseModel):
    """用户手工编辑大纲时提交的待确认变更。

    该请求绝不直接写权威资产或运行态投影；它只会被服务层转换成一条
    ``OutlinePatchOperation.UPDATE`` 提案。revision 是用户看到大纲时的版本，
    不能省略，避免覆盖他人已确认的更新。
    """
    model_config = _MODEL
    draft: OutlineDraft
    expected_revision: int = Field(ge=1)
    target_status: OutlineWriteStatus = OutlineWriteStatus.PLAN
    reason: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="before")
    @classmethod
    def reject_canon_target(cls, value: object) -> object:
        if isinstance(value, dict) and value.get("target_status") == "canon":
            raise ValueError("大纲手工编辑只能生成 Candidate 或 Plan 提案，不能直接写入 Canon。")
        return value


class VolumeOutlineRevisionRequest(BaseModel):
    """请求大纲导演修订一条既有 Plan 卷纲。"""
    model_config = _MODEL
    asset_id: str | None = Field(default=None, min_length=1)
    volume_number: int | None = Field(default=None, ge=1)
    reason: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def require_exactly_one_selector(self) -> "VolumeOutlineRevisionRequest":
        if (self.asset_id is None) == (self.volume_number is None):
            raise ValueError("卷纲修订必须且只能指定 asset_id 或 volume_number。")
        return self


class AffectedDownstreamOutline(BaseModel):
    """卷纲修订可能影响、但本轮不会自动级联修改的下游大纲。"""
    model_config = _MODEL
    asset_id: str
    outline_id: str
    level: OutlineLevel
    covers_from: int | None = None
    covers_to: int | None = None
    revision: int = Field(ge=1)
    #: 该条下游大纲的覆盖范围里是否已有提交成正文的章节。
    #: 前端拿不到章节状态，这个判断只能由后端给：已写成正文的章节被卷纲
    #: 改动波及，与「还没动笔」的严重性完全不同。
    covers_committed_chapters: bool
    committed_chapters: list[int] = Field(default_factory=list)
    message: str


class VolumeRevisionProposal(BaseModel):
    """卷纲修订提案 + 下游影响告警。

    `proposal` 本身与其他大纲提案完全同构（同一条确认通路）；额外的下游清单
    只是**告警**，本轮不做任何自动级联修改（见 `OutlineDirectorService`
    的 `propose_volume_outline_revision` 说明）。
    """
    model_config = _MODEL
    proposal: OutlinePatchProposal
    volume_asset_id: str
    volume_outline_id: str
    volume_number: int | None = None
    expected_revision: int = Field(ge=1)
    affected_downstream_outlines: list[AffectedDownstreamOutline] = Field(default_factory=list)
    downstream_notice: str


class OutlineQueryResponse(BaseModel):
    """三级大纲查询的稳定 API 响应契约。"""
    model_config = _MODEL
    project_id: str
    outlines: list[dict] = Field(default_factory=list)
    by_level: dict[str, list[dict]] = Field(default_factory=dict)
    message: str


class NarrativeLineStallAlert(BaseModel):
    model_config = _MODEL
    line_asset_id: str
    title: str
    last_active_chapter: int | None
    current_chapter: int
    stall_threshold: int = Field(ge=1)
    inactive_chapters: int = Field(ge=0)
    state: NarrativeLineState
    message: str
    suggested_action: str = "请在后续近纲中安排推进这条叙事线。"


class NarrativeLineHealthReport(BaseModel):
    model_config = _MODEL
    project_id: str
    current_chapter: int
    alerts: list[NarrativeLineStallAlert] = Field(default_factory=list)
    message: str


class ProjectionMismatchKind(str, Enum):
    """投影与权威资产不一致的类型。分类而不是一句话，便于 UI 分别引导。"""
    MISSING_PROJECTION = "missing_projection"
    ORPHAN_PROJECTION = "orphan_projection"
    FIELD_DIVERGED = "field_diverged"
    REVISION_DIVERGED = "revision_diverged"


class ProjectionMismatch(BaseModel):
    model_config = _MODEL
    kind: ProjectionMismatchKind
    asset_id: str
    field: str | None = None
    authoritative: str | None = None
    projected: str | None = None
    message: str


class ProjectionConsistencyReport(BaseModel):
    """只读比对结果。consistent=False 时必须阻止大纲导演上下文编排。"""
    model_config = _MODEL
    project_id: str
    consistent: bool
    checked_lines: int = Field(ge=0)
    mismatches: list[ProjectionMismatch] = Field(default_factory=list)
    message: str


class OutlineDirectorTask(BaseModel):
    """交给大纲导演的结构化任务。

    卷号、章节范围这类确定性约束由服务层算好填进来，不让 Agent 自己决定
    （规格 7.5：确定性任务用普通代码）。
    """
    model_config = _MODEL
    project_id: str = Field(min_length=1)
    patch_id: str = Field(min_length=1)
    objective: str = Field(min_length=1)
    required_level: OutlineLevel
    target_status: OutlineWriteStatus = OutlineWriteStatus.PLAN
    volume_number: int | None = Field(default=None, ge=1)
    covers_from: int | None = Field(default=None, ge=1)
    covers_to: int | None = Field(default=None, ge=1)
    completed_chapters: list[int] = Field(default_factory=list)
    existing_outlines: list[OutlineSnapshot] = Field(default_factory=list)
    narrative_lines: list[NarrativeLineLinkInput] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_scope(self) -> "OutlineDirectorTask":
        if self.covers_from is not None and self.covers_to is not None and self.covers_to < self.covers_from:
            raise ValueError("任务覆盖范围非法：结束章节不能早于起始章节。")
        if self.required_level is OutlineLevel.NEAR_TERM and (
            self.covers_from is None or self.covers_to is None
        ):
            raise ValueError("近纲任务必须由服务层给定覆盖章节范围，不能交给 Agent 决定。")
        return self


class OutlineDirectorInput(BaseModel):
    """workflow 交给 OutlineDirectorAgent 的完整、可序列化输入。

    ContextPacket 正文由 workflow/service 层读取并以只读快照传入；Agent 不接触
    packet ID 后自行查库。任务与告警都保留为 Pydantic 模型，序列化边界明确。
    """

    model_config = _MODEL
    task: OutlineDirectorTask
    context_packet: str
    stall_alerts: list[NarrativeLineStallAlert] = Field(default_factory=list)

    def model_dump_json_for_agent(self) -> str:
        """稳定序列化，供 provider prompt 使用。"""
        return self.model_dump_json(indent=2)
