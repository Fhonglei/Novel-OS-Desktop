# ============================================================================
# 浏览器模式入口（本机自用）。
#
# 与 main.py 的关系：main.py 是 Tauri 用的那条路（随机端口 + stdout 握手 +
# 父进程看门狗），本文件是「用浏览器打开就能写小说」的第二条路。两条路
# **并存**，共用 create_app() 组装出来的同一个 FastAPI 应用，所以 177 个端点、
# 31 个 Agent、工作流、DPAPI 密钥、数据目录全都原样复用，一行业务代码不改。
#
# 为什么不把这套逻辑塞进 main.py：那边的随机端口与握手协议是为 Tauri 的
# 生命周期设计的，与浏览器模式没有交集；混在一个 main() 里两边都会变难读，
# 而且改动其中一条路容易误伤另一条。
#
# 遥测关闭与 LiteLLM 离线化的环境变量必须在任何 crewai / litellm 导入之前
# 设好（理由见 main.py 顶部那两段说明）。这里通过 `import main` 复用它——
# main 模块顶部就是那些赋值语句，导入它即完成设置，不必抄一遍。
# ============================================================================
from __future__ import annotations

# 这一行必须在其余 import 之前：导入 main 的副作用就是关遥测、离线化 litellm。
# 不要为了「整理 import 顺序」把它挪到下面去。
import main as _main_module

import argparse
import errno
import json
import logging
import os
import re
import socket
import sys
import webbrowser
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from utils.logging_setup import setup_logging
from utils.paths import RuntimePaths

logger = logging.getLogger("novel_os.web")

# 固定端口。
#
# 与桌面模式的随机端口（规格 19.2）是刻意的差异：随机端口的地址没法收藏，
# 而这个 URL 用户每天都要打开。规格 19.2 的实质约束是「只绑回环 + 每次启动
# 换令牌」，两者在本文件都成立，固定端口不削弱其中任何一条。
#
# 被占用时直接报错退出，不静默换端口——换了之后用户收藏的地址就打不开，
# 而且「页面打不开」这个现象查不到原因。
DEFAULT_PORT = 8760

# 只监听回环（规格 19.2）。不要改成 0.0.0.0：API Key 与全部书稿都在后面，
# 暴露到局域网没有任何理由。命令行也不提供改这个的开关。
HOST = "127.0.0.1"

# 前端构建产物。相对本文件定位，不依赖当前工作目录——用户可能从任何目录
# 启动，写死绝对路径又会让仓库搬家后失效。
DIST_DIR = Path(__file__).resolve().parent.parent / "frontend" / "dist"

# 注入连接信息的全局变量名。必须与 frontend/src/services/sidecarClient.ts
# 里读的那个名字一致，改名要同步改两边。
CONN_GLOBAL = "__NOVEL_OS_CONN__"


class WebModeError(RuntimeError):
    """浏览器模式启动前的可预期失败。

    消息一律中文且要说明「怎么办」（规格 23.1）：这些错误全都发生在用户
    自己敲命令的终端里，堆栈对他没用，下一步动作才有用。
    """


def _preflight_dist() -> Path:
    """确认前端构建产物存在且完整。

    单独检查是因为「忘了 npm run build」是这条路上最常见的失败，而它的
    自然现象极具误导性：`StaticFiles` 目录不存在时 Starlette 在**挂载时**
    抛英文 RuntimeError，看起来像后端坏了，实际只是少跑一条前端命令。
    """
    index = DIST_DIR / "index.html"
    if not index.is_file():
        raise WebModeError(
            f"没有找到前端构建产物 {index}。\n"
            f"请先构建前端：npm --prefix {DIST_DIR.parent} run build\n"
            f"（scripts\\serve-web.ps1 会自动做这件事，直接跑那个脚本也可以。）"
        )
    assets = DIST_DIR / "assets"
    if not assets.is_dir():
        raise WebModeError(
            f"前端构建产物不完整：缺少 {assets}。\n"
            f"请重新构建前端：npm --prefix {DIST_DIR.parent} run build"
        )
    return index


def _resolve_launch_token(token_env: str | None) -> str:
    """定启动令牌。默认每次启动随机生成（规格 19.2）。

    `--token-env` 是给 vite dev 联调（scripts\\dev-web.ps1）的：vite 代理要把
    同一个令牌注进每个转发请求，后端与代理只能约在环境变量里。代价是令牌
    对本机同用户的其他进程可见——比「只存在于一次 HTML 响应里」弱一档，
    所以仅限联调脚本使用，自用生产路径（serve-web.ps1）不传，语义不变。

    长度下限挡的是「变量设了但设错」（空串、复制了半截）：那种情况下服务
    照常起来、页面照常打开，但每个请求都 403，排查方向会指向前端。
    """
    if token_env is None:
        return _main_module.generate_launch_token()
    token = os.environ.get(token_env, "")
    if len(token) < 24:
        raise WebModeError(
            f"环境变量 {token_env} 里没有可用的启动令牌（为空或短于 24 字符）。\n"
            f"--token-env 应由 scripts\\dev-web.ps1 这类联调脚本设置；"
            f"手工使用请先在本会话设好该变量再启动。"
        )
    return token


def _bind_or_explain(port: int) -> socket.socket:
    """绑定固定端口并进入 listen，把 socket 交给调用方。

    与 main.bind_loopback_listener() 同样是「不释放」的做法：socket 一直握在
    手里直接交给 uvicorn，所以不存在「读出端口号再重新绑定」之间被抢走的窗口。
    差别只在端口是固定值，因此要处理「已被占用」。

    占用时给出中文诊断与查凶手的命令。最常见的凶手是上一次没关干净的自己，
    所以提示里直接给出能看到 PID 的命令，而不是只说一句「端口被占用」。
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((HOST, port))
    except OSError as exc:
        sock.close()
        # WSAEADDRINUSE(10048) 是 Windows 的「地址已被使用」，
        # errno.EADDRINUSE 覆盖其他平台。两个都判，不依赖平台。
        if exc.errno in (errno.EADDRINUSE, 10048):
            raise WebModeError(
                f"端口 {port} 已被占用，浏览器模式无法启动。\n"
                f"多半是上一次的服务器没退干净。查是谁占着：\n"
                f"  Get-NetTCPConnection -LocalPort {port} -State Listen | "
                f"Select-Object OwningProcess\n"
                f"确认是旧的 Novel OS 进程后结束它，再重新启动。\n"
                f"（不会自动改用别的端口：换了端口，你收藏的地址就打不开了。）"
            ) from exc
        raise
    # backlog 给 128：冷启动时前端会连着发好几个请求，而 uvicorn 还没开始
    # accept，队列太浅会让多出来的连接直接被拒。与 main.py 同一考量。
    sock.listen(128)
    return sock


def _render_index(index_path: Path, token: str, port: int) -> str:
    """把连接信息注入 index.html。

    ## 令牌为什么走页面注入

    浏览器模式没有 Tauri 那条 stdout 管道可用，前端必须从别处拿到令牌。
    可选项里只有这一条不留痕迹：**不写文件、不进 URL、不进 localStorage**，
    令牌只存在于这一次响应的 HTML 正文里，页面一关就没了。这与
    sidecarClient.ts 文件头「连接信息只存在闭包里」的既有约定一致。

    URL 尤其不行：地址栏内容会进浏览器历史、进收藏、被截图带走。

    每次启动重新生成令牌，与桌面模式同一套语义（规格 19.2）。

    ## 为什么用 json.dumps 而不是 f-string 拼

    令牌是 `secrets.token_urlsafe` 的产物（`[A-Za-z0-9_-]`），本身不含需要
    转义的字符。但注入点在 `<script>` 里，用 JSON 序列化是这里唯一正确的
    默认做法——将来若有人往这个字典里加字段（数据目录、版本号之类），
    手写拼接就会变成一个注入口。让安全性由写法保证，而不是由「当前恰好
    没有危险字符」保证。
    """
    html = index_path.read_text(encoding="utf-8")
    # 字段与前端 types/sidecar.ts 的 SidecarConnection 逐一对应（含 pid 与
    # version，虽然当前前端只用 host/port/token）：让两条路拿到的连接对象
    # 形状完全一致，将来有人用上 pid 时浏览器模式不会突然缺字段。
    payload = json.dumps(
        {
            "host": HOST,
            "port": port,
            "token": token,
            "pid": os.getpid(),
            "version": _main_module.APP_VERSION,
        },
        ensure_ascii=False,
    )
    # `</script>` 不可能出现在 JSON 里（token 只含 urlsafe 字符，其余字段是
    # 我们自己给的常量），但仍按 XSS 防护惯例转义 `<`，让这段代码在字段
    # 增加后依然安全。
    payload = payload.replace("<", "\\u003c")
    snippet = f"<script>window.{CONN_GLOBAL}={payload};</script>"

    # 插在 <head> **之后**，而不是 </head> 之前。
    #
    # 差别是实测出来的：Vite 把加载 React 的 `<script type="module">` 生成在
    # head **里面**，所以「</head> 之前」这个位置在它后面。功能上仍然能用
    # （module script 一律 defer，执行晚于内联脚本），但代码读起来是反的，
    # 而「注入必须早于前端代码」这件事不该依赖读者恰好知道 defer 语义。
    # 插在 head 开头则在文档顺序与执行顺序上都成立。
    match = re.search(r"<head[^>]*>", html)
    if match:
        return html[: match.end()] + f"\n    {snippet}" + html[match.end() :]
    # 兜底：index.html 模板被改得没有 <head> 时也不要静默产出一个
    # 拿不到令牌的页面（那样的现象是「页面白屏 + 控制台 401」，很难查）。
    raise WebModeError(
        f"{index_path} 里找不到 <head>，无法注入连接信息。\n"
        f"请检查 frontend/index.html 是否被改动过。"
    )


def build_web_app(launch_token: str, paths: RuntimePaths, port: int) -> Starlette:
    """组装浏览器模式的外层应用。

    ## 为什么要有「外层」这一层

    `create_app()` 返回的 FastAPI 上挂着 `LaunchTokenMiddleware`，它对**每个**
    路径生效（`PUBLIC_PATHS` 是空集合，连 /health 都要令牌）。直接把
    `StaticFiles` 挂进那个 app，浏览器请求 `/` 会吃 401——页面根本打不开，
    而且现象看起来像后端挂了。

    正确的修法不是往 `PUBLIC_PATHS` 里加路径（那会放松 /api/* 的门），
    而是让静态资源**压根不进**那个 app：外层 Starlette 先按路径分派，
    静态资源在外层就被应答掉，只有 /api/* 与 /health 才进 FastAPI，
    在里面照常逐个校验令牌。鉴权边界一点没动。

    ## 路由顺序

    `Mount("/")` 是包含一切的兜底，必须放最后。放前面会把 /assets 与 /
    一起吃掉，现象是页面能开但所有 js 请求都 401。
    """
    index_path = _preflight_dist()

    api_app = _main_module.create_app(launch_token=launch_token, paths=paths)

    async def favicon(request):  # noqa: ANN001, ANN202
        """站点图标。返回 204，表示「没有图标，这是正常的」。

        必须有这条路由，理由是实测出来的：**浏览器会自己请求
        `/favicon.ico`**，不需要页面里有任何引用。没有这条路由时它落到最后
        那个 `Mount("/")`，进 FastAPI 吃 401，于是每次打开页面 F12 控制台
        都有一条红色的
        `Failed to load resource: the server responded with a status of 401`。

        那条报错完全无害，却会持续污染控制台——而控制台是排查真问题的地方，
        里面常驻一条假警报，真问题就容易被忽略。

        桌面模式没有这个问题（Tauri 的 WebView 不这么请求），所以它只出现在
        浏览器模式，也只在这一层修。

        为什么是 204 而不是 404：404 在 Chrome 里同样会打
        `Failed to load resource`。204 是明确的「无内容且成功」，浏览器静默接受。
        `dist/` 里将来若真放了 favicon.ico，把这条改成返回那个文件即可。
        """
        return Response(status_code=204)

    async def index(request):  # noqa: ANN001, ANN202 - Starlette 端点签名
        """首页。每次请求都重新读文件并注入。

        不缓存渲染结果是刻意的：开发时改完前端 `npm run build`，刷新浏览器
        就能看到新页面，不用重启后端。这个入口每次启动只被访问几次，
        读一个几百字节的文件不值得为它引入缓存与失效逻辑。

        `Cache-Control: no-store` 是必须的：这张页面里带着本次启动的令牌，
        被浏览器缓存后，下次启动令牌已经换了，用户会拿着旧令牌吃 403，
        且刷新也不管用（还是缓存）——那种现象非常难查。
        """
        return HTMLResponse(
            _render_index(index_path, launch_token, port),
            headers={"Cache-Control": "no-store"},
        )

    # 刻意**不加** SPA 兜底（把未知路径都回 index.html）。
    #
    # 两个理由，都实测踩过：
    #
    # 1. 本应用不引路由库、没有 URL 路由（见 frontend/src/app/App.tsx 的说明），
    #    所有位置切换都在前端内存里，所以没有任何路径需要被兜到首页。
    # 2. 真做了兜底，一个拼错的接口路径会返回 HTML，前端报
    #    「Unexpected token '<'」——一个指向前端解析的假线索，实际是路由写反了。
    #
    # 未知路径因此落到最后那个 Mount("/")，由 FastAPI 处理：无令牌先得 401，
    # 带令牌才得 404。这与 test_cors_preflight.py 锁定的既有边界一致
    # （「未注册路径仍先过令牌校验，不因改动而先暴露 404」），
    # 顺带不泄露「哪些路径存在」。不要在这里加一个 404 兜底把它改掉。

    outer = Starlette(
        routes=[
            # 静态资源。只挂 assets/ 这一个子目录，不挂整个 dist——
            # 挂整个 dist 会把 index.html 也交给 StaticFiles 直接端出去，
            # 那份**没有注入令牌**，前端会白屏。首页必须走下面的 index 端点。
            Mount("/assets", app=StaticFiles(directory=DIST_DIR / "assets"), name="assets"),
            Route("/", index, methods=["GET"]),
            Route("/index.html", index, methods=["GET"]),
            Route("/favicon.ico", favicon, methods=["GET"]),
            # 其余全部交给 FastAPI：/api/*、/health、/internal/shutdown。
            # 令牌校验在这一层里面照常生效。
            Mount("/", app=api_app, name="api"),
        ],
        # api_app 是 Mount 的子应用，Starlette 不会替它跑 lifespan——
        # 数据库、密钥存储、工作流执行器全在 FastAPI 的 lifespan 里装配，
        # 不把它接过来的话，所有接口都会因为 app.state 空而 500。
        # 这是这套「外层分派」写法唯一容易漏的地方。
        lifespan=lambda _: api_app.router.lifespan_context(api_app),
    )

    # 把内层 app 挂到外层 state 上，让 main() 能给**两个** app 都设
    # uvicorn_server。
    #
    # 为什么需要这一步：`/internal/shutdown` 读的是
    # `request.app.state.uvicorn_server`，而请求到达那个端点时 `request.app`
    # 是内层 FastAPI，不是外层 Starlette。只设外层的话，那个端点会回一句
    # 「sidecar 服务尚未就绪」——而服务其实完全就绪。一个说谎的错误文案
    # 比没有这个端点更糟：它会把排查引向启动流程。
    outer.state.api_app = api_app
    return outer


def _log_startup(port: int, paths: RuntimePaths) -> None:
    """把访问地址打到终端。

    这是用户在这条路上唯一能看到的信息，所以要给完整可点的 URL，
    不要只说「服务已启动」。令牌**不打印**——它在页面里，日志里不该有。
    """
    banner = (
        f"\n  Novel OS 浏览器模式已启动\n"
        f"    打开这个地址开始写：http://{HOST}:{port}\n"
        f"    数据目录：{paths.data_dir}\n"
        f"    只监听 {HOST}，局域网内其他设备访问不到（规格 19.2）。\n"
        f"    停止服务：在这个窗口按 Ctrl+C\n"
    )
    # 用 print 而不是 logger：这是给人看的启动提示，不是运行记录，
    # 混进滚动日志文件里没有价值。
    print(banner, flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="novel-os-web",
        description="Novel OS 浏览器模式：用浏览器打开就能写小说（只监听 127.0.0.1）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"监听端口，默认 {DEFAULT_PORT}。被占用时直接报错，不会自动改用别的端口。",
    )
    parser.add_argument(
        "--data-dir",
        type=str,
        default=None,
        help="运行数据根目录。默认读环境变量 NOVEL_OS_DATA_DIR。",
    )
    parser.add_argument(
        "--log-level",
        type=str,
        default="INFO",
        help="日志级别，默认 INFO。",
    )
    parser.add_argument(
        "--open-browser",
        action="store_true",
        help="启动后自动打开默认浏览器。",
    )
    parser.add_argument(
        "--token-env",
        type=str,
        default=None,
        help=(
            "从指定环境变量读启动令牌，替代随机生成。"
            "仅供 vite dev 联调（scripts\\dev-web.ps1）：代理要把同一个令牌"
            "注进每个转发请求，双方只能约在环境变量里。日常使用不要传。"
        ),
    )
    args = parser.parse_args(argv)

    paths = RuntimePaths.resolve(args.data_dir)
    setup_logging(paths.logs_dir, level=args.log_level)

    # 与 main.py 同理：顶部导入 main 时按环境变量设过一次，此刻 --data-dir 才生效。
    # 外部显式设过就不动（标记的由来见 main.py 那处注释）。
    if not _main_module.CREWAI_STORAGE_DIR_IS_EXTERNAL:
        os.environ["CREWAI_STORAGE_DIR"] = _main_module._crewai_storage_dir(
            paths.data_dir
        )

    listener: socket.socket | None = None
    try:
        # 先占端口再建应用：create_app() 要跑数据库迁移，首次启动最慢，
        # 端口在那之后才占上的话，用户按着 URL 刷新会吃「连接被拒」。
        listener = _bind_or_explain(args.port)
        launch_token = _resolve_launch_token(args.token_env)
        app = build_web_app(launch_token=launch_token, paths=paths, port=args.port)
    except WebModeError as exc:
        # 已经绑上的 socket 必须显式关掉。
        #
        # 进程随后就退出，看起来关不关都一样——但 main() 也会被在进程内直接
        # 调用（测试就是这么做的），那时不关就等于把端口一直占着，
        # 下一次启动会撞上一个「被自己占用」的端口，报错还指向别处。
        if listener is not None:
            listener.close()
        # 可预期失败：只给中文原因与下一步，不给堆栈（规格 23.1）。
        print(f"\n启动失败：{exc}\n", file=sys.stderr, flush=True)
        return 1

    _log_startup(args.port, paths)

    if args.open_browser:
        # new=2 请求新标签页。打不开浏览器不该让服务器起不来——
        # 用户完全可以自己点地址，所以这里只警告。
        try:
            webbrowser.open(f"http://{HOST}:{args.port}", new=2)
        except Exception as exc:  # noqa: BLE001
            logger.warning("自动打开浏览器失败（不影响使用，请手动访问）：%s", exc)

    config = uvicorn.Config(
        app,
        host=HOST,
        port=args.port,
        log_level=args.log_level.lower(),
        access_log=False,
        workers=1,
        # log_config=None：保留 setup_logging 建好的根 logger，
        # 否则 uvicorn 会给自己挂 handler 且 propagate=False，
        # 未捕获异常的堆栈会无处可去（详见 main.py 里同一处的说明）。
        log_config=None,
    )
    server = uvicorn.Server(config)
    app.state.uvicorn_server = server
    # 内层也要设：/internal/shutdown 在内层 FastAPI 上，它读的是自己的 state
    # （理由见 build_web_app 末尾的说明）。
    app.state.api_app.state.uvicorn_server = server
    server.run(sockets=[listener])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
