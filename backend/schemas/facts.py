"""事实级校验契约（规格第 14 章）。

TruthEvent 是草稿阶段 Agent 的结构化产出；candidate 事件只能由服务层
持久化，不能直接进入 ContextPacket 或 Canon。
"""

from __future__ import annotations

from enum import Enum
from typing import Any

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

    def validate_against(self, prose: str) -> "TruthEvent":
        self.source_span.validate_against(prose)
        return self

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
