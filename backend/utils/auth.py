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
#
# 注意：不要为了让前端连上而把业务路径加进来。跨源连不上的正确修法是
# CORS 预检（见下面 is_cors_preflight），不是放宽鉴权白名单。
PUBLIC_PATHS: frozenset[str] = frozenset()

# CORS 预检的判别头。浏览器发预检时必带此头，普通 OPTIONS 请求没有。
PREFLIGHT_MARKER_HEADER = "Access-Control-Request-Method"


def is_cors_preflight(request: Request) -> bool:
    """判断是否是浏览器的 CORS 预检请求。

    三个条件必须同时成立：方法是 `OPTIONS`、带 `Origin`、带
    `Access-Control-Request-Method`。这是 Fetch 规范对预检的定义
    （见 CORSMiddleware 同样的判别方式）。

    **为什么不能简单地「方法是 OPTIONS 就放行」**：那会把 `OPTIONS`
    变成一条免鉴权通道。虽然本项目所有路由都不响应 `OPTIONS`（会得到 405），
    但鉴权边界不应依赖「恰好没有 OPTIONS 路由」这种巧合。
    绑定到预检三要素，放行范围就严格等于「浏览器必须先问的那一次」。
    """
    return (
        request.method == "OPTIONS"
        and "origin" in request.headers
        and PREFLIGHT_MARKER_HEADER.lower() in request.headers
    )


class LaunchTokenMiddleware(BaseHTTPMiddleware):
    """校验每个请求的启动令牌。

    比较用 hmac.compare_digest 做常量时间比较，避免计时侧信道。
    本项目只监听回环地址、令牌每次启动即变，风险本来极低，
    但这是一行的成本，没有理由不做。

    唯一的例外是 CORS 预检。按 CORS 规范，预检**不得携带**待预检的自定义头
    （`X-Novel-OS-Token` 正是待预检的那个头），浏览器也不会带。
    因此要求预检带令牌是一个永远无法被满足的条件：预检被 401 拒绝后，
    浏览器直接中止真实请求，前端连一次业务调用都发不出去。
    这不是安全削弱——预检本身不读写任何业务数据，紧随其后的真实请求
    仍然逐个校验令牌（见 tests/test_cors_preflight.py 的安全侧断言）。
    """

    def __init__(self, app: ASGIApp, launch_token: str) -> None:
        super().__init__(app)
        if not launch_token:
            raise ValueError("启动令牌为空，拒绝启动。这是编程错误，不是配置问题。")
        self._launch_token = launch_token

    async def dispatch(self, request: Request, call_next):
        if request.url.path in PUBLIC_PATHS:
            return await call_next(request)

        # 预检放行。正常情况下外层的 CORSMiddleware 已经把预检截住并直接应答，
        # 走不到这里；这一条是防御性的，保证即使中间件顺序被改动，
        # 预检也不会被令牌校验挡死。
        if is_cors_preflight(request):
            return await call_next(request)

        provided = request.headers.get(TOKEN_HEADER)

        if provided is None:
            logger.warning("请求缺少启动令牌：%s %s", request.method, request.url.path)
            return JSONResponse(
                status_code=401,
                content={
                    "error": "missing_launch_token",
                    # 与 invalid 那条分开措辞：完全没带头，说明请求不是本应用的前端
                    # 发出的（手写 curl、外部脚本），或者浏览器模式下令牌注入没生效
                    # （构建产物过期、index.html 模板被改）。这两种成因都不是「刷新
                    # 就好」，所以这里不写刷新，只说清缺什么、什么情况下会缺。
                    "message": (
                        f"请求缺少启动令牌请求头 {TOKEN_HEADER}。"
                        "本应用的前端会自动携带它；如果这是浏览器模式下打开页面就报的错，"
                        "说明令牌没注入进页面，重新运行 scripts\\serve-web.ps1 让它重建前端产物。"
                    ),
                },
            )

        if not hmac.compare_digest(provided, self._launch_token):
            logger.warning("请求携带无效启动令牌：%s %s", request.method, request.url.path)
            return JSONResponse(
                status_code=403,
                content={
                    "error": "invalid_launch_token",
                    # 后半句必须是用户**自己能执行**的动作。
                    #
                    # 原文是「请确认前端使用的是本次启动下发的令牌」——那是给开发者
                    # 看的：浏览器模式下用户既看不到令牌，也无从「确认」。而这个错误
                    # 在浏览器模式下最常见的成因恰恰不是伪造，是**服务器重启过而标签页
                    # 还开着**（令牌每次启动都换），此时刷新页面就会拿到新令牌。
                    # 桌面模式没有「刷新」，对应动作是重开应用，所以两条都写。
                    "message": (
                        "启动令牌无效。令牌每次启动都会更换，"
                        "多半是服务重启过而这个页面还是上一次的：请刷新本页重新取一次。"
                        "（桌面版则是退出后重新打开应用。）"
                    ),
                },
            )

        return await call_next(request)
