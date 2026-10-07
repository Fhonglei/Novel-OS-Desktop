"""章节生成与选区操作的稳定 DTO。"""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from schemas.writing import ChapterBlueprint


_DTO = ConfigDict(extra="forbid", protected_namespaces=())
SpecialistCheck = Literal["continuity", "redline"]


class ReviewScope(str, Enum):
    FULL = "full"
    QUICK = "quick"


class SelectionOperation(str, Enum):
    POLISH = "polish"
    REWRITE = "rewrite"
    EXPAND = "expand"


class GenerationOptions(BaseModel):
    """本轮生成的显式覆盖；与作品默认参数分开保存。"""

    model_config = _DTO

    candidate_count: int = Field(ge=1, le=5)
    revision_max_rounds: int = Field(ge=0, le=10)
    chapter_target_words: int = Field(ge=200, le=50_000)
    chapter_word_tolerance: float = Field(gt=0, le=1)
    chapter_token_budget: int | None = Field(default=None, ge=1000)


class GenerateChapterRequest(BaseModel):
    model_config = _DTO

    project_id: str = Field(min_length=1)
    outline_reference: str | None = Field(default=None, max_length=200)
    instruction: str | None = Field(default=None, max_length=5000)
    blueprint_job_id: str | None = Field(default=None, min_length=1)
    blueprint_hash: str | None = Field(default=None, min_length=64, max_length=64)
    generation_params: GenerationOptions | None = None
    specialist_checks: list[SpecialistCheck] = Field(default_factory=list)


class GenerateBlueprintRequest(BaseModel):
    model_config = _DTO

    project_id: str = Field(min_length=1)
    force_regenerate: bool = False
    instruction: str | None = Field(default=None, max_length=5000)
    blueprint_job_id: str | None = Field(default=None, min_length=1)
    blueprint_hash: str | None = Field(default=None, min_length=64, max_length=64)


class UpdateBlueprintRequest(BaseModel):
    model_config = _DTO

    project_id: str = Field(min_length=1)
    job_id: str = Field(min_length=1)
    blueprint: ChapterBlueprint


class BlueprintUpdatedResponse(BaseModel):
    model_config = _DTO

    job_id: str
    chapter_id: str
    blueprint: ChapterBlueprint
    message: str


class ReviewChapterRequest(BaseModel):
    model_config = _DTO

    project_id: str = Field(min_length=1)
    scope: ReviewScope = ReviewScope.FULL
    instruction: str | None = Field(default=None, max_length=5000)
    specialist_checks: list[SpecialistCheck] = Field(default_factory=list)


class ReviseChapterRequest(BaseModel):
    model_config = _DTO

    project_id: str = Field(min_length=1)
    finding_ids: list[str] = Field(min_length=1)
    instruction: str | None = Field(default=None, max_length=5000)
    specialist_checks: list[SpecialistCheck] = Field(default_factory=list)


class SelectionOperationRequest(BaseModel):
    model_config = _DTO
    cloud_consented: bool | None = None

    project_id: str = Field(min_length=1)
    chapter_id: str = Field(min_length=1)
    selection_start: int = Field(ge=0)
    selection_end: int = Field(ge=0)
    instruction: str | None = Field(default=None, max_length=5000)

    @model_validator(mode="after")
    def validate_range(self) -> SelectionOperationRequest:
        if self.selection_end <= self.selection_start:
            raise ValueError("选区结束位置必须大于起始位置")
        return self


class ContinueProseRequest(BaseModel):
    """从光标处续写（规格 6：创作模式的入口之一）。

    ## 为什么不复用 `SelectionOperationRequest`

    那个 DTO 的 `validate_range` 硬要求 `selection_end > selection_start`
    ——它描述的是一段选区。续写的对象是**光标位置**，start == end。

    放宽那个校验会让「选区操作收到了一个空选区」变成合法请求，而那对
    改写 / 扩写 / 润色都是错的（没有选中文字就没有可改的东西）。
    所以另立一个 DTO：字段少一个约束，语义清楚一层。
    """

    model_config = _DTO
    cloud_consented: bool | None = None

    project_id: str = Field(min_length=1)
    chapter_id: str = Field(min_length=1)
    #: 光标位置，按纯字符串字符偏移量。与 RevisionPatch 同一口径。
    cursor_offset: int = Field(ge=0)
    instruction: str | None = Field(default=None, max_length=5000)


class SummarizeChapterRequest(BaseModel):
    """总结整章或一段选区（规格 7.4 摘要 Agent）。

    不给选区就总结整章。两个 offset 要么都给要么都不给——只给一个是
    「想总结选区但漏了一半」，静默按整章处理会让用户拿到一份他没要的摘要。
    """

    model_config = _DTO
    cloud_consented: bool | None = None

    project_id: str = Field(min_length=1)
    chapter_id: str = Field(min_length=1)
    selection_start: int | None = Field(default=None, ge=0)
    selection_end: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_range(self) -> SummarizeChapterRequest:
        given = (self.selection_start is not None, self.selection_end is not None)
        if any(given) and not all(given):
            raise ValueError("要总结选区就要同时给起止位置，只给一个无法确定范围")
        if all(given) and self.selection_end <= self.selection_start:  # type: ignore[operator]
            raise ValueError("选区结束位置必须大于起始位置")
        return self


class ChapterOperationIntent(BaseModel):
    """写入工作流首个检查点的完整操作输入。"""

    model_config = _DTO

    operation: str
    payload: dict[str, Any]
