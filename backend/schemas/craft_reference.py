"""E1 CraftReference 创作基线契约。

CraftReference 是用户手填的创作结构参数，不是模型蒸馏结果；
它与 StyleProfile 的文本统计指纹严格分离（规格 10.1、10.2）。
所有字段允许留空，但字段名和嵌套结构严格拒绝未知值。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


_CONFIG = ConfigDict(extra="forbid", str_strip_whitespace=True, protected_namespaces=())


class _StrictModel(BaseModel):
    model_config = _CONFIG


class GoldenFinger(_StrictModel):
    what: str | None = None
    limits: str | None = None
    first_failure_chapter: int | None = Field(default=None, ge=1, le=100_000)


class ProtagonistArc(_StrictModel):
    wants: str | None = None
    obstacle: str | None = None
    cost_per_volume: str | None = None


class ConflictMix(_StrictModel):
    character: float | None = Field(default=None, ge=0, le=1)
    environment: float | None = Field(default=None, ge=0, le=1)
    self_conflict: float | None = Field(default=None, ge=0, le=1)


class Pacing(_StrictModel):
    payoff_interval_words: int | None = Field(default=None, ge=1, le=1_000_000)
    conflict_mix: ConflictMix = Field(default_factory=ConflictMix)
    volume_length: int | None = Field(default=None, ge=1, le=10_000)


class Cast(_StrictModel):
    female_lead_count: int | None = Field(default=None, ge=0, le=100)
    debut_chapters: list[int] = Field(default_factory=list)
    role_differentiation: list[str] = Field(default_factory=list)


class Foreshadow(_StrictModel):
    typical_span: int | None = Field(default=None, ge=1, le=10_000)
    max_open_count: int | None = Field(default=None, ge=0, le=10_000)


class Hook(_StrictModel):
    type_distribution: dict[str, float] = Field(default_factory=dict)
    max_same_type_streak: int | None = Field(default=None, ge=1, le=100)


class Opening(_StrictModel):
    first_200_words: str | None = Field(default=None, max_length=10_000)


class CraftReference(_StrictModel):
    genre: str | None = None
    core_appeal: str | None = None
    golden_finger: GoldenFinger = Field(default_factory=GoldenFinger)
    protagonist_arc: ProtagonistArc = Field(default_factory=ProtagonistArc)
    pacing: Pacing = Field(default_factory=Pacing)
    cast: Cast = Field(default_factory=Cast)
    foreshadow: Foreshadow = Field(default_factory=Foreshadow)
    hook: Hook = Field(default_factory=Hook)
    opening: Opening = Field(default_factory=Opening)
    hard_constraints: list[str] = Field(default_factory=list)
    version: int | None = Field(default=None, ge=1, le=1_000_000)
    updated_at: datetime | None = None


class CraftReferenceSaveRequest(_StrictModel):
    """CraftReference 专用保存 DTO；Router 不接受额外包装字段。"""

    craft_reference: CraftReference
    reason: str | None = Field(default=None, max_length=1000)


class CraftReferenceResponse(_StrictModel):
    project_id: str
    asset_id: str
    status: str
    craft_reference: CraftReference
    created_at: datetime | None = None
    updated_at: datetime | None = None


DEFAULT_MAX_SAME_HOOK_TYPE_STREAK = 3


DEFAULT_PAYOFF_INTERVAL_WORDS = 2400
DEFAULT_FORESHADOW_TYPICAL_SPAN = 20


class CraftThresholdResolution(_StrictModel):
    value: int
    source: str
    reason: str


class HookThresholdResolution(_StrictModel):
    value: int
    source: str
    reason: str


__all__ = [
    "Cast",
    "ConflictMix",
    "CraftReference",
    "CraftReferenceResponse",
    "CraftReferenceSaveRequest",
    "CraftThresholdResolution",
    "DEFAULT_FORESHADOW_TYPICAL_SPAN",
    "DEFAULT_PAYOFF_INTERVAL_WORDS",
    "CraftThresholdResolution",
    "DEFAULT_FORESHADOW_TYPICAL_SPAN",
    "DEFAULT_PAYOFF_INTERVAL_WORDS",
    "DEFAULT_MAX_SAME_HOOK_TYPE_STREAK",
    "Foreshadow",
    "GoldenFinger",
    "Hook",
    "HookThresholdResolution",
    "Opening",
    "Pacing",
    "ProtagonistArc",
]
