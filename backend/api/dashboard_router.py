"""首页驾驶舱聚合接口。

    GET /api/dashboard    一屏所需的全部数据

只有一个端点，且只读。理由见 `services/dashboard_service.py` 文件头：
驾驶舱的数据横跨五张表，拆成多个接口会让前端出现多个 loading 与拼错数据的风险。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request

from database.connection import Database
from schemas.dashboard import DashboardResponse
from services.dashboard_service import DashboardService

logger = logging.getLogger("novel_os.api.dashboard")


def _db(request: Request) -> Database:
    database = getattr(request.app.state, "db", None)
    if database is None:
        raise HTTPException(
            status_code=503,
            detail={"error": "database_not_ready", "message": "数据库尚未初始化，请稍后重试。"},
        )
    return database


def build_dashboard_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["dashboard"])

    @router.get("/dashboard", response_model=DashboardResponse)
    def get_dashboard(request: Request) -> DashboardResponse:
        """驾驶舱数据。

        没有项目时返回空列表 + 一句说明，不返回 404——首页在没有项目时
        也要能打开，并引导用户新建项目。
        """
        return DashboardService(_db(request)).build()

    return router
