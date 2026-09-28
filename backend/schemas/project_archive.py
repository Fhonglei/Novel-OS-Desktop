"""本地项目归档的数据契约。

归档只包含可移植的项目数据；密钥、启动令牌、日志、全局模型配置和
机器相关索引绝不属于此格式。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

ARCHIVE_FORMAT = "novel-os-project-archive"
ARCHIVE_FORMAT_VERSION = 2


class ArchiveFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    sha256: str
    bytes: int = Field(ge=0)
    records: int = Field(ge=0)


class ArchiveManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: str = ARCHIVE_FORMAT
    format_version: int = ARCHIVE_FORMAT_VERSION
    created_at: str
    app_version: str
    project_id: str
    project_title: str
    archive_id: str
    table_counts: dict[str, int]
    files: list[ArchiveFile]
    content_digest: str
    optional_entities: list[str] = Field(default_factory=list)
    excluded_entities: dict[str, str] = Field(default_factory=dict)


class ProjectArchiveBundle(BaseModel):
    """已通过 archive 安全和内容验证、尚未写入数据库的项目包。"""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    manifest: ArchiveManifest
    tables: dict[str, list[dict[str, Any]]]


class ProjectExportResult(BaseModel):
    path: str
    archive_id: str
    bytes: int
    table_counts: dict[str, int]
    content_digest: str


class ProjectImportResult(BaseModel):
    project_id: str
    title: str
    imported_counts: dict[str, int]


class ArchiveValidationError(ValueError):
    """归档格式或业务数据不合法，消息可直接显示给用户。"""


class ArchiveSecurityError(ArchiveValidationError):
    """归档含有路径穿越、未知条目或超出资源限制的内容。"""


class ArchivePreviewChangedError(ArchiveValidationError):
    """导入内容与作者已经预览的归档不同，需要重新确认。"""
