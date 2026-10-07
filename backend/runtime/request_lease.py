"""数据库还原与在途 HTTP 操作互斥，不排队、不强行终止模型请求。"""

from __future__ import annotations

import re
import threading

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette._utils import get_route_path


class RuntimeLeaseMiddleware:
    """响应结束前保留运行时租约，异常及取消通过 finally 释放。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._lock = threading.Lock()
        self._active = 0
        self._restoring = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # 与 Starlette 路由使用同一规则剥离挂载前缀；URL 解码由 ASGI 服务器完成。
        path = get_route_path(scope)
        restore = scope.get("method") == "POST" and re.fullmatch(r"/api/backups/[^/]+/restore", path) is not None
        jobs_stream = scope.get("method") == "GET" and re.fullmatch(r"/api/jobs/[^/]+/stream", path) is not None
        with self._lock:
            if self._restoring:
                status, message = 503, "数据库正在安全恢复，请稍后重试。"
            elif restore and self._active:
                status, message = 409, "仍有请求正在执行，请等对话、导入或提交操作结束后再还原。"
            else:
                status, message = 0, ""
                if restore:
                    self._restoring = True
                else:
                    self._active += 1

        if status:
            response = JSONResponse(
                {"detail": {"error": "restore_busy", "message": message}}, status_code=status,
            )
            await response(scope, receive, send)
            return

        released = False

        def release() -> None:
            nonlocal released
            with self._lock:
                if released:
                    return
                released = True
                if restore:
                    self._restoring = False
                else:
                    self._active -= 1

        async def send_response(message) -> None:
            # jobs SSE 在响应前已读完数据库，之后只消费总线与初始快照。
            # 对话 SSE 仍会落库，所以必须保留租约直到整个响应结束。
            if jobs_stream and message["type"] == "http.response.start":
                release()
            await send(message)

        try:
            await self.app(scope, receive, send_response)
        finally:
            release()
