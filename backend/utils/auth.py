"""启动令牌校验。

规格依据：第 19.2 节。每次启动生成高熵启动令牌，前端所有请求必须携带该令牌。
缺少或伪造令牌的请求必须被拒绝。
"""

from __future__ import annotations

import hmac
import logging

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp

logger = logging.getLogger("novel_os.auth")

# 令牌请求头。用自定义头而非 Authorization，避免与将来可能接入的
# 其他鉴权方式混淆。
TOKEN_HEADER = "X-Novel-OS-Token"

# 无需令牌的路径。保持为空集合是最安全的默认。
# /health 也要校验令牌——它会返回版本与数据目录，属于内部信息。
# Tauri 拿到握手行时就已经有令牌，探活时带上没有额外成本。
PUBLIC_PATHS: frozenset[str] = frozenset()


class LaunchTokenMiddleware(BaseHTTPMiddleware):
    """校验每个请求的启动令牌。

    比较用 hmac.compare_digest 做常量时间比较，避免计时侧信道。
    本项目只监听回环地址、令牌每次启动即变，风险本来极低，
    但这是一行的成本，没有理由不做。
    """

    def __init__(self, app: ASGIApp, launch_token: str) -> None:
        super().__init__(app)
        if not launch_token:
            raise ValueError("启动令牌为空，拒绝启动。这是编程错误，不是配置问题。")
        self._launch_token = launch_token

    async def dispatch(self, request: Request, call_next):
        if request.url.path in PUBLIC_PATHS:
            return await call_next(request)

        provided = request.headers.get(TOKEN_HEADER)

        if provided is None:
            logger.warning("请求缺少启动令牌：%s %s", request.method, request.url.path)
            return JSONResponse(
                status_code=401,
                content={
                    "error": "missing_launch_token",
                    "message": f"请求缺少启动令牌请求头 {TOKEN_HEADER}。前端必须携带启动时由后端下发的令牌。",
                },
            )

        if not hmac.compare_digest(provided, self._launch_token):
            logger.warning("请求携带无效启动令牌：%s %s", request.method, request.url.path)
            return JSONResponse(
                status_code=403,
                content={
                    "error": "invalid_launch_token",
                    "message": "启动令牌无效。令牌每次启动都会更换，请确认前端使用的是本次启动下发的令牌。",
                },
            )

        return await call_next(request)
