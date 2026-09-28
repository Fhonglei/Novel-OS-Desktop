"""批量导入设定文档的请求与结果。

## 这条链路补的是哪个缺口

`setting_structuring` 槽位、`SettingStructurerAgent`、`AssetExtractionService`、
「candidate → 用户确认 → Canon」这道闸门全部早就存在。缺的只有**从一份
markdown 文件到结构化设定的入口**：在此之前唯一的触发点读的是已确认章节
正文（最高原则 13），所以「我手上有八份写好的设定文档」这件事没有任何一条
路能处理。

## 为什么分成「先出计划、再逐块跑」两步

实测用户的四份设定文档（22k–98k 字符）切出 75 块，一块一次模型调用。
三件事各自要求这个形状：

1. **计划要先给用户看。**「这份文件会花 35 次模型调用」是他有权在开跑之前
   知道的事，尤其按量计费的模型。所以 `plan` 端点不调任何模型。
2. **进度必须可见。** 十二分钟里没有反馈，用户会以为卡死了。
3. **第 60 块失败不能让前 59 块白费。** 模型输出不合结构是常态，
   重试粒度必须是**块**。

## 这里的产物一律是 candidate

抽出来的每一条都落待确认层，由用户在设定库的待确认列表里逐条拍板
（最高原则 12、13、17）。这一层没有任何字段能表达「直接写 Canon」，
这是刻意的。
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field

from schemas.bible import AssetType, AssetView
from schemas.extraction import ExtractionSkip

_DTO = ConfigDict(extra="forbid", protected_namespaces=(), str_strip_whitespace=True)


class SettingImportStatus(str, Enum):
    """会话状态。

    没有 `failed`：一次导入里有的块成功有的失败是**常态**
    （见 `schemas/extraction.py`），把整次标成失败会让用户以为
    已经抽出来的那些提案也没了。
    """

    PLANNING = "planning"    # 算好了计划，还没开跑
    RUNNING = "running"      # 至少跑了一块
    DONE = "done"            # 所有块都不再是 pending
    CANCELLED = "cancelled"  # 用户中途停了，剩下的块可以继续


class SettingImportChunkStatus(str, Enum):
    """单块状态。

    `SKIPPED` 与 `DONE` 分开：一块里确实没有可结构化的设定（索引表、
    卷首编辑说明）是正常结果，不是失败。合成一个会让用户去反复重跑
    那些永远抽不出东西的块。
    """

    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


class SettingImportPlanRequest(BaseModel):
    """建一次导入会话并算出切块计划。**不调模型。**"""

    model_config = _DTO

    #: 用户看到的名字。留空时由服务端取文件名。
    title: str = Field(default="", max_length=200)
    #: 文档全文。前端把用户选的文件读成文本后传进来。
    #:
    #: 为什么是 JSON 里的字符串而不是 multipart：这一层要的是**文本**，
    #: 而不是文件。用户也可能是从别处粘贴一段设定过来（没有文件），
    #: 两种来源在这里应当走同一条路。知识库那边导入是 multipart，
    #: 因为它要把原始文件落盘留档（规格 25.2）——这条链路不留档，
    #: 源文本存在会话里，抽完就可以删。
    source_text: str = Field(min_length=1)
    #: 原始扩展名，小写不带点。粘贴文本时给 `text`。只用来在界面上标记。
    source_format: str = Field(default="md", max_length=16)
    #: 限定只抽这一类。留空 = 不限定。
    #:
    #: 对整份文档用得不多（一份文明档案里同时有角色、势力、世界规则），
    #: 但「我这份文件全是角色」时能显著提高准确率。
    target_asset_type: AssetType | None = None
    #: 切块目标大小。留空用默认值。
    #:
    #: 暴露给调用方是因为它直接决定要花多少次模型调用，而用户在看到
    #: 「35 次」之后的第一反应就是想调这个数。
    target_chars: int | None = Field(default=None, ge=200, le=40000)


class SettingImportChunkView(BaseModel):
    """一块的计划与状态。列表接口用它，不返回块的正文（规格 19.3）。"""

    model_config = _DTO

    chunk_id: str
    seq: int
    #: 标题面包屑，从最外层到本块所属的那一级。文档开头无标题段是空列表。
    heading_path: list[str] = Field(default_factory=list)
    char_count: int
    #: 这一块是不是因为超硬上限、又没有更深的标题而被按段落硬切的。
    #: 硬切块的抽取结果更可能残缺，界面要标出来让用户优先复核。
    was_force_split: bool = False
    status: SettingImportChunkStatus = SettingImportChunkStatus.PENDING
    created_count: int = 0
    #: 已落库的设定编号。用于从导入历史准确定位本批候选，处理后仍保留来源。
    created_asset_ids: list[str] = Field(default_factory=list)
    skipped_count: int = 0
    error: str | None = None
    open_questions: list[str] = Field(default_factory=list)


class SettingImportSessionView(BaseModel):
    """一次导入会话的全貌。"""

    model_config = _DTO

    session_id: str
    project_id: str
    title: str
    source_format: str
    char_count: int
    target_asset_type: AssetType | None = None
    status: SettingImportStatus
    target_chars: int
    hard_chars: int
    #: 切块计划。按 seq 排序。
    chunks: list[SettingImportChunkView] = Field(default_factory=list)
    #: 已经落成 candidate 的提案总数。
    created_total: int = 0
    #: 抽出来但没能存下的总数。
    skipped_total: int = 0
    #: 还没跑的块数。前端据它决定「继续」按钮的可用性与文案。
    pending_count: int = 0
    failed_count: int = 0
    created_at: datetime
    updated_at: datetime
    #: 一句给用户看的总结。前端直接显示，不自己拼——
    #: 拼在前端会和后端的口径分叉。
    message: str = ""


class SettingImportChunkResult(BaseModel):
    """跑完一块的结果。

    `created` 带完整 `AssetView` 而不只给个数：用户在推进过程中就要能看到
    抽出了什么，等全部跑完再看 75 块的产物已经太晚——那时他没法判断
    是从哪一块开始抽错的。
    """

    model_config = _DTO

    session_id: str
    chunk: SettingImportChunkView
    created: list[AssetView] = Field(default_factory=list)
    skipped: list[ExtractionSkip] = Field(default_factory=list)
    #: 整个会话的最新状态摘要，省掉前端每跑一块就再拉一次列表。
    session_status: SettingImportStatus = SettingImportStatus.RUNNING
    pending_count: int = 0
    message: str = ""


class SettingImportSummary(BaseModel):
    """会话列表里的一行。不含切块明细。"""

    model_config = _DTO

    session_id: str
    title: str
    source_format: str
    char_count: int
    status: SettingImportStatus
    chunk_count: int
    pending_count: int
    created_total: int
    created_at: datetime
    updated_at: datetime
