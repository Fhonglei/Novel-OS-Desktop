"""健康检查端点。

规格依据：第 26.1 节 `GET /health`，返回版本与启动时间。
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Request

from utils.paths import RuntimePaths

# 进程启动时刻。模块导入时确定，作为 uptime 基准。
_STARTED_AT = time.time()


def build_health_router(version: str, paths: RuntimePaths) -> APIRouter:
    router = APIRouter()

    @router.get("/health")
    async def health(request: Request) -> dict:
        """健康检查。

        校验启动令牌（中间件统一处理），所以能拿到这个响应本身
        就证明前端持有正确令牌。
        """
        # 数据库状态。Phase 1 起 lifespan 会把 Database 挂在 app.state 上；
        # 测试里直接构造 app 时可能没有，因此用 getattr 兜底。
        database = getattr(request.app.state, "db", None)
        db_info: dict[str, object]
        if database is None:
            db_info = {"ready": False, "reason": "数据库尚未初始化"}
        else:
            from database.migrations.runner import get_current_version

            db_info = {
                "ready": True,
                "path": str(database.path),
                "schema_version": get_current_version(database),
                "journal_mode": database.query_scalar("PRAGMA journal_mode"),
                "foreign_keys": bool(database.query_scalar("PRAGMA foreign_keys")),
            }

        return {
            "status": "ok",
            "version": version,
            "pid": os.getpid(),
            "started_at": datetime.fromtimestamp(_STARTED_AT, tz=timezone.utc).isoformat(),
            "uptime_seconds": round(time.time() - _STARTED_AT, 3),
            "data_dir": str(paths.data_dir),
            "database": db_info,
            # 遥测状态一并暴露，便于前端与测试直接确认（规格 9.8）。
            "telemetry": {
                "crewai_disabled": os.environ.get("CREWAI_DISABLE_TELEMETRY"),
                "otel_sdk_disabled": os.environ.get("OTEL_SDK_DISABLED"),
                "crewai_tracking_disabled": os.environ.get("CREWAI_DISABLE_TRACKING"),
            },
        }

    return router
