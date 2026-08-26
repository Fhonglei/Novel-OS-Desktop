"""数据统计（作者视角）API。

    GET /api/projects/{project_id}/stats    一屏所需的全部数据

## 为什么是一个聚合端点而不是让前端拉四五个

字数在 chapters、日产出在 chapter_versions、审校意见在 findings、
改写处置在 revision_patches。让前端各拉一次再自己拼，会出现四个 loading
依次闪烁，且切项目时容易把 A 项目的字数配上 B 项目的审校数——
与 `schemas/dashboard.py` 文件头同一理由。

## 只有 GET

统计是算出来的，不存储，所以这里没有任何写入口。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from database.connection import Database
from schemas.stats import StatsResponse
from services.bible_service import ProjectMissingError
from services.stats_service import StatsService


def build_stats_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["stats"])

    def service(request: Request) -> StatsService:
        db = getattr(request.app.state, "db", None)
        if not isinstance(db, Database):
            raise HTTPException(
                status_code=503,
                detail={
                    "error": "database_not_ready",
                    "message": "数据库尚未初始化，统计暂时读不出来。稍后重试即可，数据没有丢。",
                },
            )
        return StatsService(db)

    @router.get("/projects/{project_id}/stats", response_model=StatsResponse)
    def get_project_stats(request: Request, project_id: str) -> StatsResponse:
        try:
            return service(request).build(project_id)
        except ProjectMissingError as exc:
            raise HTTPException(
                status_code=404,
                detail={"error": "not_found", "message": str(exc)},
            ) from exc

    return router
