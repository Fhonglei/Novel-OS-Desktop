"""导入旧稿（按章节切分）的端点（规格 5.3、29.1 第 2 步 c）。

    POST /api/projects/{id}/manuscript-imports/preview   预览分章结果，不写库
    POST /api/projects/{id}/manuscript-imports           确认写入（全成功或全不写）

## 为什么走 multipart 而不是 JSON 文本

设定导入那边收的是字符串（前端 `file.text()` 读出来），那只认 UTF-8。
旧稿 txt 大量是 GBK——十几年前的网文下载站几乎全是。解码必须在拿得到
原始字节的地方做，所以这里收文件本体。

## 为什么写入要再传一次文件

预览不落库（见 `manuscript_import_service` 模块文档）。写入时服务端重切一遍，
并用预览给的 `fingerprint` 核对两次是同一份内容。

## 不调用任何模型

两个端点都是确定性计算。导入的章落草稿，不是 Canon（最高原则 13）。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile

from database.connection import Database
from schemas.manuscript_import import ManuscriptImportPreview, ManuscriptImportResult
from services.manuscript_import_service import (
    ManuscriptImportConflictError,
    ManuscriptImportError,
    ManuscriptImportNotFoundError,
    ManuscriptImportService,
)
from services.manuscript_splitter import MAX_MANUSCRIPT_BYTES

logger = logging.getLogger("novel_os.api.manuscript_import")


def _db(request: Request) -> Database:
    database = getattr(request.app.state, "db", None)
    if database is None:
        raise HTTPException(
            status_code=503,
            detail={"error": "database_not_ready", "message": "数据库尚未初始化，请稍后重试。"},
        )
    return database


def _map(exc: ManuscriptImportError) -> HTTPException:
    if isinstance(exc, ManuscriptImportNotFoundError):
        return HTTPException(status_code=404, detail={"error": "not_found", "message": str(exc)})
    if isinstance(exc, ManuscriptImportConflictError):
        return HTTPException(status_code=409, detail={"error": "conflict", "message": str(exc)})
    return HTTPException(status_code=400, detail={"error": "invalid_request", "message": str(exc)})


def _reject_oversized(request: Request) -> None:
    """读之前先按声明的长度拒掉明显过大的请求。真正的判定在读完之后按实际字节做。"""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_MANUSCRIPT_BYTES * 2:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_request",
                "message": (
                    f"文件超过 {MAX_MANUSCRIPT_BYTES // 1024 // 1024} MB 的单份上限，"
                    "已拒绝读取。请拆成几份分别导入。"
                ),
            },
        )


def _parse_excluded(raw: str) -> list[int]:
    """`excluded` 是逗号分隔的段号。表单字段传列表各家写法不一，逗号串最不容易出错。"""
    values: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if not part.isdigit():
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_request", "message": f"排除的段号「{part}」不是数字。"},
            )
        values.append(int(part))
    return values


def build_manuscript_import_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["manuscript-import"])

    @router.post(
        "/projects/{project_id}/manuscript-imports/preview",
        response_model=ManuscriptImportPreview,
    )
    async def preview(
        request: Request, project_id: str, file: UploadFile = File(...)
    ) -> ManuscriptImportPreview:
        """预览分章结果。**不写库，不调模型。**"""
        _reject_oversized(request)
        raw = await file.read()
        try:
            return ManuscriptImportService(_db(request)).preview(
                project_id, filename=file.filename or "", raw=raw
            )
        except ManuscriptImportError as exc:
            raise _map(exc) from exc

    @router.post(
        "/projects/{project_id}/manuscript-imports",
        response_model=ManuscriptImportResult,
        status_code=201,
    )
    async def commit(
        request: Request,
        project_id: str,
        file: UploadFile = File(...),
        fingerprint: str = Form(...),
        volume_id: str = Form(""),
        new_volume_title: str = Form(""),
        excluded: str = Form(""),
    ) -> ManuscriptImportResult:
        """确认导入。整次导入在一个事务里，任何一章失败都不写。

        `volume_id` 为空表示新建卷（原文有卷标题就按卷标题分卷）。
        """
        _reject_oversized(request)
        raw = await file.read()
        try:
            return ManuscriptImportService(_db(request)).commit(
                project_id,
                filename=file.filename or "",
                raw=raw,
                expected_fingerprint=fingerprint.strip(),
                volume_id=volume_id.strip() or None,
                new_volume_title=new_volume_title.strip() or None,
                excluded=_parse_excluded(excluded),
            )
        except ManuscriptImportError as exc:
            raise _map(exc) from exc

    return router
