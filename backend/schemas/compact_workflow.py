"""精简创作流程的单次规划与综合审稿输出契约。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from schemas.facts import FactEvidenceCitation, TruthEvent
from schemas.writing import (
    ChapterBlueprint,
    ConstraintItem,
    Finding,
    ForeshadowPlan,
    PacingPlan,
    ReviewReport,
)


class ChapterPlanBundle(BaseModel):
    """一次规划同时给出写手所需的五份依据，缺项不能静默变为空计划。"""

    model_config = ConfigDict(extra="forbid")

    chapter_blueprint: ChapterBlueprint
    pacing_plan: PacingPlan
    foreshadow_plan: ForeshadowPlan
    character_constraints: list[ConstraintItem]
    worldbuilding_constraints: list[ConstraintItem]


class ComprehensiveFinding(Finding):
    """旧意见仍可读取；新综合审稿给明确矛盾提供两侧可定位证据。"""

    evidence_pair: list[FactEvidenceCitation] = Field(default_factory=list, max_length=2)


class ComprehensiveReviewReport(ReviewReport):
    """审稿与候选事实一起输出；明确空数组与漏做事实提取必须可区分。"""

    perspective: Literal["comprehensive"] = "comprehensive"
    findings: list[ComprehensiveFinding] = Field(...)
    truth_events: list[TruthEvent] = Field(...)
