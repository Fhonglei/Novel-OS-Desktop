"""CORS 预检与安全边界测试。

规格依据：第 19.2 节（启动令牌、只绑回环）、第 30.3 节（缺少或伪造令牌被拒绝）。

**为什么这个文件不能用 `TestClient`**：`fastapi.testclient.TestClient` 直接构造
ASGI scope 调用应用，它不是浏览器，**不实现同源策略，永远不会自己发出 `OPTIONS`
预检**。`test_launch_token.py` 的 6 个用例全部通过，却完全抓不到「后端没有 CORS
中间件、且令牌中间件拦截预检」这个使安装态整体不可用的缺陷——因为那一层从未被测过。

所以这里起一个**真实的 uvicorn 服务器**（回环 + 随机端口，与生产一致），
用 `http.client` 发出**逐字节真实的 HTTP 请求**，包括 WebView2 会发的预检。
`http.client` 而非 `urllib`：无论状态码是 200 还是 401，都能直接读到响应头，
不需要靠捕获 `HTTPError` 绕一圈。

真实链路的前提（已在 Phase 11 第 11 节确证）：Tauri 2.11.5 在 Windows 上把前端
资源服务在 `http://tauri.localhost`，sidecar 在 `http://127.0.0.1:<随机端口>`，
主机名与端口都不同即跨源；而 `sidecarClient.ts` 每个请求都要带自定义头
`X-Novel-OS-Token`，自定义头不在 CORS 安全列表内，**必然触发预检**。
按 CORS 规范，预检本身不得携带待预检的那个自定义头，因此预检必然是无令牌的。
"""

from __future__ import annotations

import http.client
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from main import create_app, generate_launch_token, pick_free_port
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths

# Tauri 2.11.5 在 Windows 上的真实前端源（未开启 dangerousUseHttpScheme，故为 http）。
TAURI_ORIGIN = "http://tauri.localhost"

# 前端 services/*.ts 实际使用的方法：GET（默认）、POST、PUT、PATCH、DELETE。
#
# PATCH 是补上的。`modelsClient.updateModel()` 走
# `PATCH /api/models/{model_config_id}`（迁移 013 新增的端点），
# 模型设置里每个模型的启停开关都调它。此前 `utils/cors.py` 的方法白名单
# 漏了 PATCH，安装态下这个开关每次点击都会被预检挡掉，
# 而开发态的 TestClient 不做预检，所以测不出来。
FRONTEND_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")

# 一个绝不该被放行的源，用于验证白名单是真白名单而不是放任。
UNTRUSTED_ORIGIN = "http://evil.example"


class LiveSidecar:
    """在后台线程里跑一个真实 uvicorn 服务器。

    只绑 127.0.0.1 + 随机端口，与 `main.main()` 的生产配置一致。
    """

    def __init__(self, data_dir: Path) -> None:
        self.token = generate_launch_token()
        self.port = pick_free_port()
        paths = RuntimePaths.resolve(str(data_dir))
        self._app = create_app(launch_token=self.token, paths=paths)
        config = uvicorn.Config(
            self._app,
            host="127.0.0.1",
            port=self.port,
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
            # started 只有在 lifespan（迁移、密钥存储、执行器注入）跑完后才置位。
            if self._server.started:
                return
            if not self._thread.is_alive():
                raise RuntimeError("uvicorn 线程在服务器就绪前退出。")
            time.sleep(0.05)
        raise TimeoutError("真实 sidecar 未在规定时间内就绪。")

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

    def preflight(
        self,
        path: str,
        request_method: str,
        request_headers: str,
        origin: str = TAURI_ORIGIN,
    ) -> tuple[int, dict[str, str], bytes]:
        """按 CORS 规范原样重放浏览器的预检。

        注意**故意不带** `X-Novel-OS-Token`：规范禁止预检携带待预检的自定义头，
        浏览器也不会带。任何要求预检带令牌的实现都是不可能被满足的。
        """
        return self.request(
            "OPTIONS",
            path,
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": request_method,
                "Access-Control-Request-Headers": request_headers,
            },
        )


@pytest.fixture(scope="module")
def sidecar(tmp_path_factory: pytest.TempPathFactory):
    """模块级真实服务器。

    模块级而非函数级：每次启动都要跑全部迁移与服务装配（约数秒），
    而本文件所有用例都是只读或被拒的请求，互不污染状态。
    数据目录是 pytest 的临时目录，绝不碰真实的 D:\\Novel-OS-Desktop-Data。
    """
    data_dir = tmp_path_factory.mktemp("cors-preflight-data")
    server = LiveSidecar(data_dir)
    server.start()
    try:
        yield server
    finally:
        server.stop()


class TestCorsPreflight:
    """浏览器预检必须能被应答。这是安装态前后端能否连通的总闸。"""

    def test_preflight_health_succeeds_without_token(self, sidecar: LiveSidecar) -> None:
        """WebView2 对 `/health` 的预检：无令牌也必须成功。

        修复前实际返回 401 `missing_launch_token` 且响应头无任何 `access-control-*`。
        """
        status, headers, body = sidecar.preflight("/health", "GET", TOKEN_HEADER.lower())
        assert status in (200, 204), (
            f"预检返回 {status}，浏览器会中止真实请求。响应体：{body[:200]!r}"
        )
        assert headers.get("access-control-allow-origin") == TAURI_ORIGIN

    def test_preflight_allows_token_header(self, sidecar: LiveSidecar) -> None:
        """`Access-Control-Allow-Headers` 必须放行令牌头，否则真实请求发不出去。"""
        _, headers, _ = sidecar.preflight("/health", "GET", TOKEN_HEADER.lower())
        allowed = headers.get("access-control-allow-headers", "").lower()
        assert TOKEN_HEADER.lower() in allowed, f"实际放行的头：{allowed!r}"

    def test_preflight_allows_content_type_header(self, sidecar: LiveSidecar) -> None:
        """写接口发 JSON，必须放行 `Content-Type`。"""
        _, headers, _ = sidecar.preflight(
            "/api/projects", "POST", f"content-type,{TOKEN_HEADER.lower()}"
        )
        allowed = headers.get("access-control-allow-headers", "").lower()
        assert "content-type" in allowed, f"实际放行的头：{allowed!r}"

    def test_preflight_allows_all_frontend_methods(self, sidecar: LiveSidecar) -> None:
        """`Access-Control-Allow-Methods` 必须覆盖前端真实使用的全部方法。"""
        _, headers, _ = sidecar.preflight("/api/projects", "POST", TOKEN_HEADER.lower())
        allowed = headers.get("access-control-allow-methods", "").upper()
        missing = [method for method in FRONTEND_METHODS if method not in allowed]
        assert not missing, f"缺少方法 {missing}，实际放行：{allowed!r}"

    @pytest.mark.parametrize("method", FRONTEND_METHODS)
    def test_preflight_succeeds_for_each_frontend_method(
        self, sidecar: LiveSidecar, method: str
    ) -> None:
        """逐个方法确认预检可通过，而不是只测 GET 就推断其余也行。"""
        status, headers, _ = sidecar.preflight(
            "/api/projects", method, f"content-type,{TOKEN_HEADER.lower()}"
        )
        assert status in (200, 204)
        assert headers.get("access-control-allow-origin") == TAURI_ORIGIN

    def test_preflight_on_business_path_succeeds(self, sidecar: LiveSidecar) -> None:
        """业务路径（非 `/health`）的预检同样要能过，否则只修好探活没有意义。"""
        for path in ("/api/readiness", "/api/projects", "/api/providers"):
            status, headers, _ = sidecar.preflight(path, "GET", TOKEN_HEADER.lower())
            assert status in (200, 204), f"{path} 预检返回 {status}"
            assert headers.get("access-control-allow-origin") == TAURI_ORIGIN, path


class TestCorsSecurityBoundary:
    """预检放行不等于业务放行。修连通性不得开出授权缺口。"""

    def test_untrusted_origin_gets_no_allow_origin_header(self, sidecar: LiveSidecar) -> None:
        """非白名单源的预检不得拿到 `Access-Control-Allow-Origin`。"""
        _, headers, _ = sidecar.preflight(
            "/health", "GET", TOKEN_HEADER.lower(), origin=UNTRUSTED_ORIGIN
        )
        assert "access-control-allow-origin" not in headers, (
            f"非白名单源 {UNTRUSTED_ORIGIN} 拿到了放行头：{headers!r}"
        )

    def test_allow_origin_is_never_wildcard(self, sidecar: LiveSidecar) -> None:
        """规格 19.2 只允许回环自用，`*` 会把后端放给任意页面。"""
        _, headers, _ = sidecar.preflight("/health", "GET", TOKEN_HEADER.lower())
        assert headers.get("access-control-allow-origin") != "*"

    def test_untrusted_origin_simple_request_gets_no_allow_origin(
        self, sidecar: LiveSidecar
    ) -> None:
        """非预检的真实请求也不得给非白名单源回放行头。"""
        _, headers, _ = sidecar.request(
            "GET",
            "/health",
            headers={"Origin": UNTRUSTED_ORIGIN, TOKEN_HEADER: sidecar.token},
        )
        assert "access-control-allow-origin" not in headers

    @pytest.mark.parametrize("method", FRONTEND_METHODS)
    def test_business_request_without_token_still_rejected(
        self, sidecar: LiveSidecar, method: str
    ) -> None:
        """**核心安全断言**：预检放行后，真实业务请求缺令牌仍必须 401。"""
        status, _, _ = sidecar.request(
            method,
            "/api/projects",
            headers={"Origin": TAURI_ORIGIN, "Content-Type": "application/json"},
            body=b"{}" if method in ("POST", "PUT") else None,
        )
        assert status == 401, f"{method} 无令牌却得到 {status}，令牌校验被绕过了"

    @pytest.mark.parametrize("method", FRONTEND_METHODS)
    def test_business_request_with_forged_token_still_rejected(
        self, sidecar: LiveSidecar, method: str
    ) -> None:
        """伪造令牌仍必须 403。"""
        status, _, _ = sidecar.request(
            method,
            "/api/projects",
            headers={
                "Origin": TAURI_ORIGIN,
                "Content-Type": "application/json",
                TOKEN_HEADER: "forged-token-1234567890",
            },
            body=b"{}" if method in ("POST", "PUT") else None,
        )
        assert status == 403, f"{method} 伪造令牌却得到 {status}"

    def test_successful_preflight_does_not_authorize_the_real_request(
        self, sidecar: LiveSidecar
    ) -> None:
        """按浏览器的真实顺序走一遍：预检通过，紧随其后的无令牌请求仍被拒。"""
        preflight_status, _, _ = sidecar.preflight("/health", "GET", TOKEN_HEADER.lower())
        assert preflight_status in (200, 204)
        real_status, _, real_body = sidecar.request(
            "GET", "/health", headers={"Origin": TAURI_ORIGIN}
        )
        assert real_status == 401
        assert b"missing_launch_token" in real_body

    def test_unknown_path_still_requires_token(self, sidecar: LiveSidecar) -> None:
        """未注册路径仍先过令牌校验，不因 CORS 改动而先暴露 404。"""
        status, _, _ = sidecar.request(
            "GET", "/api/does-not-exist", headers={"Origin": TAURI_ORIGIN}
        )
        assert status == 401

    def test_options_on_business_path_without_cors_headers_still_needs_token(
        self, sidecar: LiveSidecar
    ) -> None:
        """裸 `OPTIONS`（无 `Access-Control-Request-Method`）不是预检，不得白拿放行。

        真浏览器预检必带该头。放行条件必须绑定「这是预检」，
        不能宽松成「方法是 OPTIONS 就放过」——否则 `OPTIONS` 成了免鉴权通道。
        """
        status, _, _ = sidecar.request("OPTIONS", "/api/projects")
        assert status == 401, f"裸 OPTIONS 得到 {status}，OPTIONS 成了免鉴权通道"


class TestPreflightDetection:
    """`is_cors_preflight` 的判别边界。

    这一层是**防御性**的：正常情况下外层 `CORSMiddleware` 先把预检截住并直接
    应答，令牌中间件里的放行分支根本走不到（已实测：删掉那个分支，本文件
    上面 26 个用例依旧全过）。既然它是防御层，就必须直接测它的契约，
    否则它是一段没有覆盖的死代码，将来中间件顺序被改动时也没人知道它是否还对。

    用 `TestClient` 在这里是**恰当**的：这些用例测的是「给定这样一个请求，
    函数如何判定」，不需要浏览器语义。上面那些跨源用例才必须用真实服务器。
    """

    @staticmethod
    def _token_only_app(token: str):
        """只挂令牌中间件、不挂 CORS 的应用，用来单独观察防御层行为。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from utils.auth import LaunchTokenMiddleware

        app = FastAPI()

        @app.api_route("/probe", methods=["GET", "OPTIONS"])
        def probe() -> dict[str, str]:
            return {"reached": "yes"}

        app.add_middleware(LaunchTokenMiddleware, launch_token=token)
        return TestClient(app)

    def test_preflight_shaped_request_passes_token_middleware(self) -> None:
        """预检形状的请求即使无令牌也能穿过令牌中间件到达路由。"""
        client = self._token_only_app("token-for-detection-test-0123456789")
        response = client.options(
            "/probe",
            headers={
                "Origin": TAURI_ORIGIN,
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": TOKEN_HEADER.lower(),
            },
        )
        assert response.status_code == 200
        assert response.json() == {"reached": "yes"}

    def test_options_without_origin_is_not_preflight(self) -> None:
        """缺 `Origin` 不是预检，仍须校验令牌。"""
        client = self._token_only_app("token-for-detection-test-0123456789")
        response = client.options(
            "/probe", headers={"Access-Control-Request-Method": "GET"}
        )
        assert response.status_code == 401

    def test_options_without_request_method_is_not_preflight(self) -> None:
        """缺 `Access-Control-Request-Method` 不是预检，仍须校验令牌。"""
        client = self._token_only_app("token-for-detection-test-0123456789")
        response = client.options("/probe", headers={"Origin": TAURI_ORIGIN})
        assert response.status_code == 401

    def test_get_with_preflight_headers_is_not_preflight(self) -> None:
        """方法不是 `OPTIONS` 就不是预检——不能靠伪造头骗过令牌校验。"""
        client = self._token_only_app("token-for-detection-test-0123456789")
        response = client.get(
            "/probe",
            headers={
                "Origin": TAURI_ORIGIN,
                "Access-Control-Request-Method": "GET",
            },
        )
        assert response.status_code == 401


class TestCorsConfiguration:
    """白名单本身的约束。防止将来「为了方便」被改宽。"""

    def test_wildcard_origin_is_not_configured(self) -> None:
        from utils.cors import ALLOWED_ORIGINS

        assert "*" not in ALLOWED_ORIGINS, "规格 19.2 只允许本机自用，不得放通配符"

    def test_token_and_content_type_headers_allowed(self) -> None:
        from utils.cors import ALLOWED_HEADERS

        lowered = {header.lower() for header in ALLOWED_HEADERS}
        assert TOKEN_HEADER.lower() in lowered
        assert "content-type" in lowered

    def test_frontend_methods_allowed(self) -> None:
        from utils.cors import ALLOWED_METHODS

        assert set(FRONTEND_METHODS) <= set(ALLOWED_METHODS)

    def test_windows_tauri_origin_is_allowed(self) -> None:
        """安装态真实源必须在列。这是整条链路能否连通的判据。"""
        from utils.cors import ALLOWED_ORIGINS

        assert TAURI_ORIGIN in ALLOWED_ORIGINS


class TestCorsMiddlewareOrdering:
    """CORS 必须比令牌中间件更外层，否则被令牌短路的响应不带 CORS 头。"""

    def test_401_response_carries_allow_origin_header(self, sidecar: LiveSidecar) -> None:
        """令牌中间件短路的 401 也必须带 `Access-Control-Allow-Origin`。

        否则浏览器会把 401 当成网络错误，前端读不到中文错误信息，
        用户只能看到「后端连接失败」这类无从下手的提示。
        """
        status, headers, _ = sidecar.request(
            "GET", "/health", headers={"Origin": TAURI_ORIGIN}
        )
        assert status == 401
        assert headers.get("access-control-allow-origin") == TAURI_ORIGIN, (
            "401 响应缺少 CORS 头，说明 CORSMiddleware 不在令牌中间件外层"
        )

    def test_403_response_carries_allow_origin_header(self, sidecar: LiveSidecar) -> None:
        status, headers, _ = sidecar.request(
            "GET",
            "/health",
            headers={"Origin": TAURI_ORIGIN, TOKEN_HEADER: "forged-token-1234567890"},
        )
        assert status == 403
        assert headers.get("access-control-allow-origin") == TAURI_ORIGIN

    def test_success_response_carries_allow_origin_header(self, sidecar: LiveSidecar) -> None:
        """带正确令牌的真实请求，响应也要带 CORS 头，否则浏览器不让前端读。"""
        status, headers, _ = sidecar.request(
            "GET", "/health", headers={"Origin": TAURI_ORIGIN, TOKEN_HEADER: sidecar.token}
        )
        assert status == 200
        assert headers.get("access-control-allow-origin") == TAURI_ORIGIN
