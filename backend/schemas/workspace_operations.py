"""工作台操作的稳定契约；权限和完成证据不由 HTTP 方法推断。"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


CHAPTER_CONTRACT_FIELDS = ("title", "content", "draft_content", "volume_id")


class WorkspacePathValidationError(ValueError):
    """请求尚未派发就被路径校验拒绝，可作为参数纠错的确定性证据。"""


class WorkspaceOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation_key: str
    schema_version: int = 1
    route: str
    name: str
    category: str
    aliases: list[str] = Field(default_factory=list)
    effect: Literal["read", "create", "update", "delete", "start_job", "configuration", "derived_write", "control"]
    scope: Literal["project", "session", "global"]
    confirmation: Literal["automatic", "confirm", "interface", "excluded"]
    reason: str = ""
    verification: str = "not_verified"
    recovery: str = "核实结果后人工继续；尚未接通持久化恢复"


class OperationVerification(BaseModel):
    state: Literal["verified", "not_verified", "pending", "failed"]
    message: str
    evidence: list[dict[str, Any]] = Field(default_factory=list)


class TaskAcceptanceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: str
    requirement: str
    kind: Literal["result", "invariant", "human_review"]
    object_refs: list[dict[str, Any]] = Field(default_factory=list)
    verification: OperationVerification | None = None


class WorkspaceTaskContract(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(default=1, ge=1)
    original_request: str
    project_id: str
    goals: list[str] = Field(default_factory=list)
    prohibitions: list[str] = Field(default_factory=list)
    acceptance: list[TaskAcceptanceItem] = Field(default_factory=list)
