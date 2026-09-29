"""RevisionPatch API DTO。"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from schemas.prose_text import ProseText

from schemas.writing import RevisionPatch


class RevisionPatchCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    target_finding_id: str = Field(min_length=1, max_length=200)
    original_text: ProseText = Field(min_length=1, max_length=100_000)
    replacement_text: ProseText = Field(min_length=1, max_length=100_000)
    start_offset: int = Field(ge=0)
    end_offset: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=5000)
    base_draft_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    job_id: str | None = Field(default=None, max_length=200)


class RevisionPatchRejectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str = Field(min_length=1, max_length=2000)


class RevisionPatchListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[RevisionPatch]
    message: str | None = None
