"""旧稿导入（按章节切分）的对外视图（规格 5.3、29.1 第 2 步 c）。

与 `schemas/setting_import.py` 是两件事：那边把设定文档切块交给模型抽取
设定提案；这边把旧文按章节标题切开、写成草稿章节，全程不调模型。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

_DTO = ConfigDict(extra="forbid", protected_namespaces=())


class ManuscriptIssueView(BaseModel):
    model_config = _DTO

    code: str
    severity: Literal["warning", "info"]
    message: str


class ManuscriptChapterPreview(BaseModel):
    """预览里的一段。`index` 是写入时 `excluded` 引用的编号。"""

    model_config = _DTO

    index: int
    kind: Literal["chapter", "prologue", "epilogue", "extra", "note", "preface", "heading"]
    kind_label: str
    heading: str | None
    title: str
    detected_number: int | None
    #: 属于预览里第几卷（`volumes` 的下标）；标题前没有卷标题时为 None。
    volume_index: int | None
    line: int
    word_count: int
    #: 开头几行，给用户判断「切得对不对」。
    excerpt: str
    #: 预览里复选框的初始状态。前言与作者的话默认不导入。
    default_included: bool
    issues: list[ManuscriptIssueView]


class ManuscriptVolumePreview(BaseModel):
    model_config = _DTO

    index: int
    heading: str
    title: str
    detected_number: int | None
    line: int


class ManuscriptAppendTarget(BaseModel):
    """可以追加到的已有卷。不能追加的也列出来，并说明为什么。"""

    model_config = _DTO

    volume_id: str
    volume_number: int
    title: str
    chapter_count: int
    allowed: bool
    reason: str | None


class ManuscriptImportPreview(BaseModel):
    model_config = _DTO

    project_id: str
    filename: str
    encoding: str
    heading_style: Literal["numbered", "markdown", "none"]
    #: 与写入请求一起回传；服务端重切一遍比对，对不上就拒绝写入。
    fingerprint: str
    total_words: int
    chapters: list[ManuscriptChapterPreview]
    volumes: list[ManuscriptVolumePreview]
    issues: list[ManuscriptIssueView]
    notes: list[str]
    append_targets: list[ManuscriptAppendTarget]
    #: 导入的第一章将编为第几章（项目现有最大章号 + 1）。
    start_chapter_number: int
    message: str


class ManuscriptImportResult(BaseModel):
    model_config = _DTO

    project_id: str
    created_volume_ids: list[str]
    target_volume_id: str | None
    chapter_ids: list[str]
    chapter_count: int
    first_chapter_number: int
    last_chapter_number: int
    drafted_count: int
    empty_count: int
    #: 导入后状态：一律是草稿，不是 Canon。前端照这个字段写说明，不自己编。
    chapter_status: Literal["drafting"]
    message: str
    next_steps: list[str]
