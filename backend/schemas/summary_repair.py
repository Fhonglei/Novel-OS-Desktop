"""前情摘要核验与显式重建的界面契约。"""
from typing import Literal

from pydantic import BaseModel, ConfigDict


class SummaryHealthItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chapter_id: str
    chapter_number: int
    title: str
    reason: Literal["no_data", "unverified_summary", "stale_summary"] | None = None


class SummaryHealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[SummaryHealthItem]
    next_offset: int | None = None


class SummaryRebuildResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chapter_id: str
    task_id: str | None = None
    status: Literal["completed", "failed"]
    idempotent: bool = False
    message: str
