"""事实级校验契约（规格第 14 章）。

TruthEvent 是草稿阶段 Agent 的结构化产出；candidate 事件只能由服务层
持久化，不能直接进入 ContextPacket 或 Canon。
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class TruthEventType(str, Enum):
    STATE_CHANGE = "state_change"
    RELATION_CHANGE = "relation_change"
    ITEM_GAINED = "item_gained"
    ITEM_LOST = "item_lost"
    INFO_LEARNED = "info_learned"
    DEATH = "death"
    LOCATION_MOVE = "location_move"
    POWER_UP = "power_up"
    OATH = "oath"
    BETRAYAL = "betrayal"


class SourceSpan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: int = Field(ge=0)
    end: int = Field(gt=0)

    @model_validator(mode="after")
    def ordered(self) -> "SourceSpan":
        if self.start >= self.end:
            raise ValueError("source_span 必须是非空字符区间。")
        return self

    def validate_against(self, prose: str) -> None:
        if self.end > len(prose):
            raise ValueError("source_span 超出正文字符范围。")


def locate_quote(text: str, quote: str, span: SourceSpan | None = None) -> SourceSpan:
    """只核对文字位置，不证明引文支持事件含义；重复引文必须提供正确区间。"""
    if not quote or not quote.strip():
        raise ValueError("证据引文不能为空。")
    if span is not None and span.end <= len(text) and text[span.start:span.end] == quote:
        return span
    start = text.find(quote)
    if start < 0:
        raise ValueError("证据引文未出现在指定来源中。")
    if text.find(quote, start + 1) >= 0:
        raise ValueError("证据引文出现多次，缺少能够唯一定位的正确区间。")
    return SourceSpan(start=start, end=start + len(quote))


class FactEvidenceCitation(BaseModel):
    """综合审稿的单侧引用；context 区间指向实际传入模型的上下文文本。"""

    model_config = ConfigDict(extra="forbid")

    source: Literal["prose", "context"]
    source_quote: str = Field(min_length=1)
    source_span: SourceSpan | None = None


class TruthEvent(BaseModel):
    """从正文提取的一条 TruthEvent，不携带任何数据库资源。"""

    model_config = ConfigDict(extra="forbid")

    chapter_id: str = Field(min_length=1)
    scene_index: int | None = Field(default=None, ge=0)
    event_type: TruthEventType
    subject_id: str = Field(min_length=1)
    object_id: str | None = None
    predicate: str = Field(min_length=1)
    value_before: str | None = None
    value_after: str | None = None
    caused_by: list[str] = Field(default_factory=list)
    timeline_position: int | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    source_span: SourceSpan
    # 默认值保留旧检查点；新审稿模板要求提供引文及明确的事实、时间语气。
    source_quote: str | None = Field(default=None, min_length=1)
    subject_mention: str | None = Field(default=None, min_length=1)
    object_mention: str | None = Field(default=None, min_length=1)
    state_attribute: str | None = Field(default=None, min_length=1, max_length=200)
    state_operation: Literal["transition", "observation"] = "transition"
    modality: Literal["asserted", "belief", "reported", "hypothetical", "negated"] = "asserted"
    narrative_mode: Literal["current", "flashback", "future", "unknown"] = "current"
    timeline_scope: str | None = Field(default=None, min_length=1)
    local_id: str | None = Field(default=None, min_length=1, max_length=100)

    def validate_against(self, prose: str) -> "TruthEvent":
        span = (locate_quote(prose, self.source_quote, self.source_span)
                if self.source_quote is not None else self.source_span)
        span.validate_against(prose)
        excerpt = prose[span.start:span.end]
        for mention in (self.subject_mention, self.object_mention):
            if mention is not None and mention not in excerpt:
                raise ValueError("实体提及没有出现在该事件的原文证据中。")
        return self.model_copy(update={"source_span": span})

    def as_row(self, event_id: str, project_id: str, created_at: str) -> dict[str, Any]:
        return {
            "event_id": event_id,
            "project_id": project_id,
            "chapter_id": self.chapter_id,
            "scene_index": self.scene_index,
            "event_type": self.event_type.value,
            "subject_id": self.subject_id,
            "object_id": self.object_id,
            "predicate": self.predicate,
            "value_before": self.value_before,
            "value_after": self.value_after,
            "timeline_position": self.timeline_position,
            "confidence": self.confidence,
            "source_span_start": self.source_span.start,
            "source_span_end": self.source_span.end,
            "status": "candidate",
            "created_at": created_at,
            # 工作流保留提取证据；旧 truth_events 表仍按既有列写入候选事件。
            "source_quote": self.source_quote,
            "state_attribute": self.state_attribute,
            "state_operation": self.state_operation,
            "modality": self.modality,
            "narrative_mode": self.narrative_mode,
            "timeline_scope": self.timeline_scope,
        }


class TruthEventExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    events: list[TruthEvent] = Field(default_factory=list)
    perspective: str = "continuity"
    summary: str = ""


class FactConflictResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    findings: list[dict[str, Any]] = Field(default_factory=list)
    conflicts: list[dict[str, Any]] = Field(default_factory=list)
    events: list[dict[str, Any]] = Field(default_factory=list)
