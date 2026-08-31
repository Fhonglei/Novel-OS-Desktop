"""AI 编辑部面板接口。

    GET /api/editorial/status?project_id=...   31 个 Agent 的实时状态

## 为什么是轮询而不是 SSE

已经有 `GET /api/jobs/{job_id}/stream` 推送任务事件。这个面板要的是
「31 个 Agent 各自什么状态」的完整快照，而 Agent 状态由 `jobs.current_node`
决定——节点切换本来就会走那条 SSE。前端可以在收到节点切换事件时重拉一次
快照，平时低频轮询兜底。

再为面板加一条 SSE 会有两条流描述同一件事，两者不一致时无从判断谁对。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request

from database.connection import Database
from schemas.editorial import EditorialStatus
from services.editorial_service import EditorialService

logger = logging.getLogger("novel_os.api.editorial")


def _db(request: Request) -> Database:
    database = getattr(request.app.state, "db", None)
    if database is None:
        raise HTTPException(
            status_code=503,
            detail={"error": "database_not_ready", "message": "数据库尚未初始化，请稍后重试。"},
        )
    return database


def build_editorial_router() -> APIRouter:
    router = APIRouter(prefix="/api/editorial", tags=["editorial"])

    @router.get("/status", response_model=EditorialStatus)
    def get_status(request: Request, project_id: str | None = None) -> EditorialStatus:
        """编辑部状态。

        `project_id` 给定时只看该项目的活动任务；不给则看全局最近一个。

        没有任何绑定时不返回错误：那是全新安装的正常状态，
        响应的 `message` 会引导用户去配置模型。
        """
        return EditorialService(_db(request)).status(project_id=project_id)

    return router
