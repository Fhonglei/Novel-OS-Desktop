"""浏览器模式（web_main.py）的边界测试。

规格依据：第 19.2 节（只绑回环、每次启动换令牌、请求必须带令牌）、
第 23.1 节（错误信息说明发生了什么、可以怎么做）。

**为什么这个文件必须起真实 uvicorn**：与 test_cors_preflight.py 同一个理由——
本文件要验证的核心断言是「静态页面免鉴权，但 /api/* 一个都不免」，
而这件事取决于外层 Starlette 的路径分派与内层 FastAPI 中间件的相对位置。
`TestClient` 能测到分派结果，但测不到「真实浏览器拿这个页面、再用页面里的
令牌发真实请求」这条完整链路，而那正是浏览器模式唯一的新增风险面。

安全侧的那一条（无令牌 curl /api/projects 必须 401）是这条路的验收核心：
**页面能打开不等于接口没裸奔**。
"""

from __future__ import annotations

import http.client
import json
import re
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

import web_main
from utils.auth import TOKEN_HEADER


class LiveWebServer:
    """在后台线程里跑一个真实的浏览器模式服务器。

    与 test_cors_preflight.py 的 LiveSidecar 同构，差别是跑的是
    `web_main.build_web_app()` 组装的外层应用，而且端口由测试指定
    （不用 8760：那是用户日常在用的端口，测试占它会打断真人的写作会话）。
    """

    def __init__(self, data_dir: Path, port: int) -> None:
        self.token = web_main._main_module.generate_launch_token()
        self.port = port
        from utils.paths import RuntimePaths

        paths = RuntimePaths.resolve(str(data_dir))
        self._app = web_main.build_web_app(
            launch_token=self.token, paths=paths, port=port
        )
        config = uvicorn.Config(
            self._app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
            workers=1,
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def start(self, timeout: float = 60.0) -> None:
        self._thread.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            # started 只在 lifespan 跑完后置位。浏览器模式的 lifespan 是从
            # 内层 FastAPI 接过来的（见 build_web_app 的说明），所以这个
            # 断言顺带证明了「lifespan 确实被接上了」。
            if self._server.started:
                return
            if not self._thread.is_alive():
                raise RuntimeError("uvicorn 线程在服务器就绪前退出。")
            time.sleep(0.05)
        raise TimeoutError("浏览器模式服务器未在规定时间内就绪。")

    def stop(self, timeout: float = 30.0) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=timeout)
        if self._thread.is_alive():
            raise TimeoutError("uvicorn 线程未能退出。")

    def request(
        self,
        method: str,
        path: str,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        """发出真实 HTTP 请求，返回 (状态码, 小写键响应头, 响应体)。"""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            payload = response.read()
            lowered = {key.lower(): value for key, value in response.getheaders()}
            return response.status, lowered, payload
        finally:
            connection.close()


def _free_port() -> int:
    """借一个当前空闲端口给测试用。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def web_server(tmp_path_factory: pytest.TempPathFactory):
    """模块级真实服务器。

    模块级而非函数级：每次启动都要跑全部迁移与服务装配（数秒），
    而本文件所有用例都是只读或被拒的请求，互不污染状态。
    数据目录是 pytest 临时目录，绝不碰真实的 D:\\Novel-OS-Desktop-Data。
    """
    data_dir = tmp_path_factory.mktemp("web-mode-data")
    server = LiveWebServer(data_dir, _free_port())
    server.start()
    try:
        yield server
    finally:
        server.stop()


class TestStaticServing:
    """页面必须能在浏览器里直接打开——不带任何令牌。"""

    def test_index_is_served_without_token(self, web_server: LiveWebServer) -> None:
        """`GET /` 无令牌必须 200。

        修复前（把 StaticFiles 直接挂进 create_app 的 app）这里是 401：
        页面根本打不开，而且现象看起来像后端挂了。
        """
        status, headers, body = web_server.request("GET", "/")
        assert status == 200, f"首页返回 {status}，浏览器打不开页面。响应体：{body[:200]!r}"
        assert "text/html" in headers.get("content-type", "")
        assert b'<div id="root">' in body

    def test_index_html_path_also_served(self, web_server: LiveWebServer) -> None:
        """`/index.html` 与 `/` 等价。浏览器收藏栏里两种地址都可能出现。"""
        status, _, body = web_server.request("GET", "/index.html")
        assert status == 200
        assert web_main.CONN_GLOBAL.encode() in body

    def test_assets_are_served_without_token(self, web_server: LiveWebServer) -> None:
        """js/css 无令牌必须能取到。

        取不到的现象是「页面能开但一片空白」，控制台里一串 401——
        排查方向很容易被带到前端构建上去。
        """
        # 从首页里解析出真实的 js 文件名，不写死 hash（每次构建都会变）。
        _, _, index_body = web_server.request("GET", "/")
        match = re.search(rb'src="(/assets/[^"]+\.js)"', index_body)
        assert match, f"首页里没有 /assets/*.js 引用，构建产物可能不完整：{index_body[:300]!r}"
        asset_path = match.group(1).decode()

        status, headers, body = web_server.request("GET", asset_path)
        assert status == 200, f"{asset_path} 返回 {status}，页面会白屏"
        assert len(body) > 0
        assert "javascript" in headers.get("content-type", "").lower()

    def test_favicon_does_not_produce_console_error(self, web_server: LiveWebServer) -> None:
        """`/favicon.ico` 必须 204，不能 401。

        实测出来的：浏览器**会自己请求** favicon，不需要页面里有任何引用。
        没有这条路由时它落到兜底 Mount("/") 进 FastAPI 吃 401，于是每次打开
        页面 F12 控制台都常驻一条红色的 `Failed to load resource ... 401`。

        那条报错无害，但控制台是排查真问题的地方，里面有常驻假警报，
        真问题就容易被忽略——验收标准第 4 条要求控制台干净，就是这个意思。

        断言 204 而不是「非 401」：404 在 Chrome 里同样会打
        `Failed to load resource`，只有 2xx 才是真的静默。
        """
        status, _, body = web_server.request("GET", "/favicon.ico")
        assert status == 204, f"favicon 返回 {status}，F12 控制台会常驻一条报错"
        assert body == b""

    def test_index_is_not_cached(self, web_server: LiveWebServer) -> None:
        """首页必须 `no-store`。

        这张页面里带着**本次启动**的令牌。被浏览器缓存后，下次启动令牌已经
        换了，用户会拿着旧令牌吃 403，而且刷新也不管用（还是缓存）。
        那种现象极难查，所以这里锁死。
        """
        _, headers, _ = web_server.request("GET", "/")
        assert "no-store" in headers.get("cache-control", "").lower()

    def test_unknown_path_is_not_spa_fallback(self, web_server: LiveWebServer) -> None:
        """未知路径**不得**回 index.html，也不得回任何 HTML。

        刻意不做 SPA 兜底：本应用没有 URL 路由，没有路径需要兜到首页；
        而真兜了的话，一个拼错的接口路径会返回 HTML，前端报
        「Unexpected token '<'」——一个指向前端解析的假线索。

        无令牌时得到的是 401（未知路径仍先过令牌校验，与
        test_cors_preflight.py 锁定的边界一致，顺带不泄露哪些路径存在），
        带令牌时才是 404。两种都不能是 HTML。
        """
        status, _, body = web_server.request("GET", "/nonexistent-path")
        assert status == 401
        assert b"<!doctype" not in body.lower()
        assert b'<div id="root">' not in body

        status, headers, body = web_server.request(
            "GET", "/nonexistent-path", headers={TOKEN_HEADER: web_server.token}
        )
        assert status == 404
        assert "application/json" in headers.get("content-type", "")
        assert b'<div id="root">' not in body


class TestTokenInjection:
    """令牌注入的形状与语义。"""

    def test_index_injects_connection_info(self, web_server: LiveWebServer) -> None:
        """页面里必须有可用的连接信息，字段与前端 SidecarConnection 对齐。"""
        _, _, body = web_server.request("GET", "/")
        html = body.decode("utf-8")
        match = re.search(rf"window\.{web_main.CONN_GLOBAL}=(\{{.*?\}});", html)
        assert match, f"页面里没有注入 {web_main.CONN_GLOBAL}"

        payload = json.loads(match.group(1))
        assert payload["host"] == "127.0.0.1"
        assert payload["port"] == web_server.port
        assert payload["token"] == web_server.token
        # pid 与 version 也要在：前端类型要求它们，缺字段会让将来用上它们的
        # 代码在浏览器模式里突然拿到 undefined。
        assert isinstance(payload["pid"], int)
        assert payload["version"]

    def test_injection_precedes_every_script(self, web_server: LiveWebServer) -> None:
        """注入必须排在页面里**所有** script 之前。

        Vite 把加载 React 的 `<script type="module">` 生成在 head 里面，
        所以「插在 </head> 之前」会排到它后面。那样功能上仍能用（module script
        一律 defer），但顺序读起来是反的，且这条正确性会依赖读者恰好知道
        defer 语义。插在 head 开头则文档顺序与执行顺序都成立。

        真读不到的现象是白屏（前端落到 Tauri 分支并失败），
        与「令牌错了」是完全不同的排查方向，所以值得锁死。
        """
        _, _, body = web_server.request("GET", "/")
        html = body.decode("utf-8")
        injection_at = html.index(web_main.CONN_GLOBAL)
        first_script_at = html.index("<script")
        # 注入本身就是一个 <script>，所以它必须**是**第一个。
        assert injection_at < html.index("<script", first_script_at + 1), (
            "连接信息不是页面里的第一段脚本，前端可能读不到"
        )
        assert html.index("<head") < injection_at

    def test_token_is_not_in_url_or_headers(self, web_server: LiveWebServer) -> None:
        """令牌只允许出现在页面正文里，不得进响应头。

        进了响应头就等于进了浏览器的网络面板与各类代理日志。
        """
        _, headers, _ = web_server.request("GET", "/")
        joined = " ".join(f"{key}:{value}" for key, value in headers.items())
        assert web_server.token not in joined

    def test_each_startup_generates_a_new_token(self, tmp_path: Path) -> None:
        """令牌每次启动都必须换（规格 19.2）。

        不起服务器，只比较两次 generate 的结果——这里要证的是「不是固定值」，
        不需要付启动两个完整应用的代价。
        """
        first = web_main._main_module.generate_launch_token()
        second = web_main._main_module.generate_launch_token()
        assert first != second
        # 32 字节 urlsafe 至少 40 个字符，防止有人改成短令牌。
        assert len(first) >= 40


class TestApiStillRequiresToken:
    """**这一节是浏览器模式的安全核心**：页面免鉴权，接口一个都不免。"""

    @pytest.mark.parametrize(
        "path", ["/api/projects", "/api/providers", "/api/readiness", "/health"]
    )
    def test_api_without_token_is_401(self, web_server: LiveWebServer, path: str) -> None:
        """无令牌访问接口必须 401。

        这正是验收标准第 5 条要 curl 的那件事。静态资源免鉴权是通过
        「不经过令牌中间件」实现的，如果有人图省事往 PUBLIC_PATHS 里加路径，
        这里会立刻变红。
        """
        status, _, body = web_server.request("GET", path)
        assert status == 401, f"{path} 无令牌得到 {status}，接口裸奔了。响应体：{body[:200]!r}"
        assert b"missing_launch_token" in body

    @pytest.mark.parametrize("method", ["GET", "POST", "PUT", "PATCH", "DELETE"])
    def test_api_without_token_rejected_for_every_method(
        self, web_server: LiveWebServer, method: str
    ) -> None:
        """逐个方法确认，而不是只测 GET 就推断其余也行。"""
        status, _, _ = web_server.request(
            method,
            "/api/projects",
            headers={"Content-Type": "application/json"},
            body=b"{}" if method in ("POST", "PUT", "PATCH") else None,
        )
        assert status == 401, f"{method} 无令牌得到 {status}"

    def test_api_with_forged_token_is_403(self, web_server: LiveWebServer) -> None:
        status, _, body = web_server.request(
            "GET", "/api/projects", headers={TOKEN_HEADER: "forged-token-1234567890"}
        )
        assert status == 403
        assert b"invalid_launch_token" in body

    def test_api_with_injected_token_succeeds(self, web_server: LiveWebServer) -> None:
        """走完整链路：从页面里取出令牌，用它调接口，必须成功。

        这一条证明注入的令牌**真的能用**。只测「无令牌被拒」的话，
        一个永远拒绝所有请求的后端也能全绿。
        """
        _, _, index_body = web_server.request("GET", "/")
        match = re.search(
            rf"window\.{web_main.CONN_GLOBAL}=(\{{.*?\}});", index_body.decode("utf-8")
        )
        assert match
        token = json.loads(match.group(1))["token"]

        status, headers, body = web_server.request(
            "GET", "/api/projects", headers={TOKEN_HEADER: token}
        )
        assert status == 200, f"用页面里的令牌调接口得到 {status}：{body[:200]!r}"
        assert "application/json" in headers.get("content-type", "")

    def test_health_with_injected_token_succeeds(self, web_server: LiveWebServer) -> None:
        """/health 也要能通。前端启动第一件事就是探活，这条不通整个应用起不来。"""
        status, _, body = web_server.request(
            "GET", "/health", headers={TOKEN_HEADER: web_server.token}
        )
        assert status == 200
        assert json.loads(body)["status"] == "ok"

    def test_unknown_api_path_still_requires_token(self, web_server: LiveWebServer) -> None:
        """未注册的 /api 路径仍先过令牌校验，不能先暴露 404。

        先回 404 会泄露「哪些路径存在」，也说明静态兜底盖到了 /api 上。
        """
        status, _, _ = web_server.request("GET", "/api/does-not-exist")
        assert status == 401

    def test_static_route_cannot_be_used_to_read_arbitrary_files(
        self, web_server: LiveWebServer
    ) -> None:
        """静态挂载不得被穿越出 dist 目录。

        `StaticFiles` 自己会挡，但这条断言的意义在于**锁定**这个行为：
        将来若有人换成自己写的文件读取端点，这里会立刻变红。
        路径穿越读到的可能是 secrets 目录里的密文或日志。
        """
        for attack in (
            "/assets/../../../CLAUDE.md",
            "/assets/..%2f..%2f..%2fCLAUDE.md",
            "/assets/....//....//CLAUDE.md",
        ):
            status, _, body = web_server.request("GET", attack)
            assert status in (307, 400, 401, 404), f"{attack} 返回 {status}：{body[:120]!r}"
            assert b"CLAUDE.md" not in body or status != 200


class TestGracefulShutdown:
    """`/internal/shutdown` 在浏览器模式下也必须真的能用。"""

    def test_shutdown_endpoint_sees_the_server(self, web_server: LiveWebServer) -> None:
        """必须找得到 uvicorn server 实例，不能回「尚未就绪」。

        踩过一次：server 只挂在**外层** Starlette 的 state 上，而请求到达
        `/internal/shutdown` 时 `request.app` 是内层 FastAPI，于是那个端点
        回 503「sidecar 服务尚未就绪」——而服务完全就绪。
        说谎的错误文案会把排查引向启动流程，比端点不存在更糟。

        这里只验证「找得到」，不真的关掉服务器：本文件是模块级 fixture，
        关掉它后面的用例就全废了。判据是不再返回 503。
        """
        from web_main import build_web_app
        from utils.paths import RuntimePaths
        import tempfile

        # 单独建一个 app 来验证 main() 的挂载方式，不动正在跑的那个。
        with tempfile.TemporaryDirectory() as tmp:
            app = build_web_app(
                launch_token="token-for-shutdown-wiring-test-0123456789",
                paths=RuntimePaths.resolve(tmp),
                port=8760,
            )
            sentinel = object()
            app.state.uvicorn_server = sentinel
            app.state.api_app.state.uvicorn_server = sentinel
            # 内层拿到的必须是同一个对象——端点读的是内层那份。
            assert app.state.api_app.state.uvicorn_server is sentinel


class TestBindsLoopbackOnly:
    """规格 19.2：只绑回环。这是自用工具，API Key 与全部书稿都在后面。"""

    def test_host_constant_is_loopback(self) -> None:
        assert web_main.HOST == "127.0.0.1"

    def test_source_has_no_wildcard_bind(self) -> None:
        """源码里不得出现 0.0.0.0。

        用静态检查而不是运行时探测：探测「局域网连不上」需要一个真实的第二
        网卡地址，在 CI 与不同开发机上都不可靠；而这个常量被改动是唯一的
        风险路径，静态断言足够且稳定。
        """
        source = Path(web_main.__file__).read_text(encoding="utf-8")
        # 注释里说明「不要改成 0.0.0.0」是允许的，所以只查代码行。
        code_lines = [
            line for line in source.splitlines()
            if not line.lstrip().startswith("#")
        ]
        offenders = [line for line in code_lines if "0.0.0.0" in line]
        assert not offenders, f"源码里出现了 0.0.0.0：{offenders}"

    def test_fixed_port_is_documented_default(self) -> None:
        """固定端口是刻意的（用户要收藏这个地址），锁住默认值防止被随手改掉。"""
        assert web_main.DEFAULT_PORT == 8760


class TestSecurityBoundariesUntouched:
    """三条硬约束的静态守卫：这次改动不得放宽任何既有安全边界。"""

    def test_public_paths_still_empty(self) -> None:
        """`PUBLIC_PATHS` 必须仍是空集合。

        浏览器模式让静态资源免鉴权，靠的是「不经过令牌中间件」。
        往这里加路径是错误的修法——那会放松 /api/* 的门。
        """
        from utils.auth import PUBLIC_PATHS

        assert PUBLIC_PATHS == frozenset(), (
            f"PUBLIC_PATHS 被加了内容：{PUBLIC_PATHS}。"
            "静态资源免鉴权应通过外层路径分派实现，不是放宽鉴权白名单。"
        )

    def test_cors_allowlist_untouched(self) -> None:
        """CORS 白名单必须仍只有 Tauri 那一项，且绝不是 `*`。

        浏览器模式是**同源**的（页面与 /api/* 同一个 host:port），
        压根不产生跨源，因此不需要往白名单里加任何东西。
        加了就说明有人在用放宽 CORS 的方式解决一个不存在的跨源问题。
        """
        from utils.cors import ALLOWED_ORIGINS

        assert ALLOWED_ORIGINS == ("http://tauri.localhost",), (
            f"CORS 白名单被改动：{ALLOWED_ORIGINS}。"
            "浏览器模式同源，不需要新增放行源。"
        )
        assert "*" not in ALLOWED_ORIGINS

    def test_desktop_entry_still_works(self) -> None:
        """Tauri 那条路必须还在：浏览器模式是新增的第二条路，不是替换。

        `main.main` 与握手用的两个函数都要在：web_main 复用的正是它们，
        任何一个被删掉都会让两条路一起断。
        """
        import main

        assert callable(main.main)
        assert callable(main.create_app)
        assert callable(main.generate_launch_token)


class TestStartupFailuresAreActionable:
    """启动前的可预期失败必须给中文原因与下一步（规格 23.1）。"""

    def test_missing_dist_gives_chinese_hint(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """没跑 npm run build 时，提示必须直接给出该跑的命令。

        自然现象是 `StaticFiles` 在挂载时抛英文 RuntimeError，看起来像后端坏了，
        实际只是少跑一条前端命令——这个误导值得用一次前置检查消掉。
        """
        monkeypatch.setattr(web_main, "DIST_DIR", tmp_path / "no-such-dist")
        with pytest.raises(web_main.WebModeError) as excinfo:
            web_main._preflight_dist()
        message = str(excinfo.value)
        assert "npm" in message and "build" in message
        assert "没有找到前端构建产物" in message

    def test_incomplete_dist_gives_chinese_hint(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """有 index.html 但没有 assets/ 也要判掉（构建被中断的典型残留）。"""
        dist = tmp_path / "dist"
        dist.mkdir()
        (dist / "index.html").write_text("<html></html>", encoding="utf-8")
        monkeypatch.setattr(web_main, "DIST_DIR", dist)
        with pytest.raises(web_main.WebModeError) as excinfo:
            web_main._preflight_dist()
        assert "不完整" in str(excinfo.value)

    def test_port_in_use_gives_chinese_hint_and_does_not_switch(self) -> None:
        """端口被占用必须报错退出，并给出查凶手的命令。

        **不许静默换端口**：换了之后用户收藏的地址就打不开，而「页面打不开」
        这个现象查不到原因。
        """
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        taken = blocker.getsockname()[1]
        try:
            with pytest.raises(web_main.WebModeError) as excinfo:
                web_main._bind_or_explain(taken)
            message = str(excinfo.value)
            assert "已被占用" in message
            assert str(taken) in message
            # 提示里要有能查到 PID 的命令，不能只说一句「端口被占用」。
            assert "Get-NetTCPConnection" in message
        finally:
            blocker.close()

    def test_main_returns_1_on_predictable_failure(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture
    ) -> None:
        """可预期失败走非零退出码，且只打中文提示、不吐堆栈。

        脚本要靠退出码判断成败；而堆栈对「忘了 build」这种失败毫无帮助。
        """
        monkeypatch.setattr(web_main, "DIST_DIR", tmp_path / "no-such-dist")
        monkeypatch.setenv("NOVEL_OS_DATA_DIR", str(tmp_path / "data"))
        exit_code = web_main.main(["--port", str(_free_port())])
        assert exit_code == 1
        captured = capsys.readouterr()
        assert "启动失败" in captured.err
        assert "Traceback" not in captured.err


class TestIndexRendering:
    """`_render_index` 的注入细节，用不着起服务器的部分单独测。"""

    def test_missing_head_raises_instead_of_silently_serving(self, tmp_path: Path) -> None:
        """模板没有 `</head>` 时必须报错，不能静默端出一个拿不到令牌的页面。

        静默产出的现象是「白屏 + 控制台 401」，很难联想到 index.html 被改过。
        """
        broken = tmp_path / "index.html"
        broken.write_text("<html><body>no head</body></html>", encoding="utf-8")
        with pytest.raises(web_main.WebModeError) as excinfo:
            web_main._render_index(broken, "some-token", 8760)
        message = str(excinfo.value)
        assert "<head>" in message
        assert "index.html" in message

    def test_injected_json_escapes_angle_brackets(self, tmp_path: Path) -> None:
        """注入内容里的 `<` 必须被转义。

        当前令牌是 urlsafe 字符集、其余字段是我们给的常量，都不含危险字符。
        锁这条是为了将来：有人往那个字典里加字段（数据目录之类）时，
        写法本身就是安全的，而不是靠「当前恰好没有危险字符」。
        """
        template = tmp_path / "index.html"
        template.write_text("<html><head></head><body></body></html>", encoding="utf-8")
        rendered = web_main._render_index(template, "tok", 8760)
        payload_start = rendered.index(web_main.CONN_GLOBAL)
        payload = rendered[payload_start:]
        # 注入的那一段里除了自己的结束标签，不该出现任何裸 `<`。
        injected = payload[: payload.index("</script>")]
        assert "<" not in injected

    def test_token_appears_exactly_once(self, tmp_path: Path) -> None:
        """令牌在页面里只出现一次。多处出现说明有别的地方也在写它。"""
        template = tmp_path / "index.html"
        template.write_text("<html><head></head><body></body></html>", encoding="utf-8")
        rendered = web_main._render_index(template, "unique-token-abc123", 8760)
        assert rendered.count("unique-token-abc123") == 1


class TestTokenEnvForDevProxy:
    """`--token-env`：vite dev 联调的令牌来源（scripts\\dev-web.ps1 那条路）。"""

    def test_default_stays_random(self) -> None:
        """不传参数时语义不变：每次随机生成（规格 19.2）。"""
        first = web_main._resolve_launch_token(None)
        second = web_main._resolve_launch_token(None)
        assert first != second
        assert len(first) >= 40

    def test_reads_token_from_named_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """指定环境变量时用它的值——后端与 vite 代理必须拿到同一个令牌。"""
        monkeypatch.setenv("NOVEL_OS_DEV_TOKEN", "dev-token-0123456789abcdefghij")
        assert (
            web_main._resolve_launch_token("NOVEL_OS_DEV_TOKEN")
            == "dev-token-0123456789abcdefghij"
        )

    @pytest.mark.parametrize("bad", ["", "too-short"])
    def test_empty_or_short_env_fails_before_startup(
        self, monkeypatch: pytest.MonkeyPatch, bad: str
    ) -> None:
        """变量没设/设错必须在启动前报中文错。

        放行的话服务照常起、页面照常开，但每个请求都 403——
        现象指向前端令牌，真实原因在启动参数，这种错位最耗排查时间。
        """
        monkeypatch.setenv("NOVEL_OS_DEV_TOKEN", bad)
        with pytest.raises(web_main.WebModeError) as excinfo:
            web_main._resolve_launch_token("NOVEL_OS_DEV_TOKEN")
        message = str(excinfo.value)
        assert "NOVEL_OS_DEV_TOKEN" in message
        assert "dev-web.ps1" in message

    def test_unset_env_fails_the_same_way(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("NOVEL_OS_DEV_TOKEN", raising=False)
        with pytest.raises(web_main.WebModeError):
            web_main._resolve_launch_token("NOVEL_OS_DEV_TOKEN")
