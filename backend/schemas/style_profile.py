"""C1 StyleProfile 统计指纹契约。

字段只描述本人文本的可解释统计，不包含 CraftReference 的创作结构参数。
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


_CONFIG = ConfigDict(extra="forbid", str_strip_whitespace=True, protected_namespaces=())


class StyleSourceType(str, Enum):
    SELF_WRITTEN = "self_written"
    REVISED_FROM_AI = "revised_from_ai"
    PRESET = "preset"


class SentenceLengthStats(BaseModel):
    model_config = _CONFIG
    mean: float = Field(default=0, ge=0)
    variance: float = Field(default=0, ge=0)
    p10: float = Field(default=0, ge=0)
    p50: float = Field(default=0, ge=0)
    p90: float = Field(default=0, ge=0)


class ParagraphLengthStats(BaseModel):
    model_config = _CONFIG
    mean: float = Field(default=0, ge=0)
    variance: float = Field(default=0, ge=0)


class VocabularyStats(BaseModel):
    model_config = _CONFIG
    richness: float = Field(default=0, ge=0, le=1)
    idiom_density: float = Field(default=0, ge=0, le=1)
    modifier_density: float = Field(default=0, ge=0, le=1)


class SyntaxStats(BaseModel):
    model_config = _CONFIG
    dialogue_ratio: float = Field(default=0, ge=0, le=1)
    parallel_freq: float = Field(default=0, ge=0, le=1)
    summary_sentence_freq: float = Field(default=0, ge=0, le=1)
    rhetorical_freq: float = Field(default=0, ge=0, le=1)


class EmotionStats(BaseModel):
    model_config = _CONFIG
    direct_naming_ratio: float = Field(default=0, ge=0, le=1)
    show_vs_tell: float = Field(default=0, ge=0, le=1)


class StyleProfile(BaseModel):
    model_config = _CONFIG
    source_type: StyleSourceType = StyleSourceType.PRESET
    sample_word_count: int = Field(default=0, ge=0, le=10_000_000)
    sentence_length: SentenceLengthStats = Field(default_factory=SentenceLengthStats)
    paragraph_length: ParagraphLengthStats = Field(default_factory=ParagraphLengthStats)
    vocabulary: VocabularyStats = Field(default_factory=VocabularyStats)
    syntax: SyntaxStats = Field(default_factory=SyntaxStats)
    emotion: EmotionStats = Field(default_factory=EmotionStats)
    tolerance: dict[str, float] = Field(default_factory=dict)
    distilled_at: datetime | None = None
    version: int = Field(default=1, ge=1, le=1_000_000)
    algorithm_version: str = Field(default="w28-v1", min_length=1, max_length=50)
    source_note: str | None = Field(default=None, max_length=500)


__all__ = [
    "EmotionStats",
    "ParagraphLengthStats",
    "SentenceLengthStats",
    "StyleProfile",
    "StyleSourceType",
    "SyntaxStats",
    "VocabularyStats",
]
