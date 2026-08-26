"""前端源白名单与 CORS 配置。

规格依据：第 19.2 节「sidecar 只绑定 127.0.0.1 随机端口」，只服务本机自用前端。

**为什么需要 CORS**：Tauri 2.11.5 在 Windows 上把打包后的前端资源服务在
`http://tauri.localhost`（`tauri` crate 的 `tauri_protocol_url`：`cfg!(windows)`
分支返回 `{scheme}://tauri.localhost`；本项目未开启 `dangerousUseHttpScheme`，
故 scheme 为 `http`）。sidecar 监听 `http://127.0.0.1:<随机端口>`。
**主机名与端口都不同，这是跨源**，WebView2 会施加同源策略。

再加上 `sidecarClient.ts` 每个请求都带自定义头 `X-Novel-OS-Token`，
自定义头不在 CORS 安全列表内，**每个请求都会先发预检**。
后端若不应答预检，前端一个业务请求都发不出去。

**为什么 allow_origins 必须显式列举、绝不能用 `*`**：`*` 会让任意网页
（包括用户在普通浏览器里打开的任意站点）都能读取本机 sidecar 的响应。
虽然还有启动令牌兜底，但没有理由把第一道门直接拆掉。列表短、明确、
可审计，比通配符安全，也比 regex 好读。
"""

from __future__ import annotations

# 本轮 Windows 安装态实际观测到的源只有 `http://tauri.localhost`，因此只列
# 这一项。不要凭猜测预先放行其他 scheme；若未来明确支持其他平台或改变
# dangerousUseHttpScheme，应在对应平台真实观测后再单独加入并补测试。
TAURI_ORIGINS: tuple[str, ...] = ("http://tauri.localhost",)

ALLOWED_ORIGINS: tuple[str, ...] = TAURI_ORIGINS

# 允许的请求头。
#
# `X-Novel-OS-Token` 是必须的：它就是触发预检的那个头，不放行则真实请求发不出去。
# `Content-Type` 是必须的：写接口发 `application/json`；虽然 `Content-Type`
# 本身在 CORS 安全列表里，但只有 `application/x-www-form-urlencoded`、
# `multipart/form-data`、`text/plain` 三种值算安全，`application/json` 不算，
# 所以仍需显式放行。
ALLOWED_HEADERS: tuple[str, ...] = ("X-Novel-OS-Token", "Content-Type")

# 允许的方法。以前端 `services/*.ts` 实际使用的为准：
# GET（fetch 默认）、POST、PUT、PATCH、DELETE。加上 OPTIONS 本身。
#
# PATCH 是后加的，原因值得记住：迁移 013 引入
# `PATCH /api/models/{model_config_id}` 之后，这里的注释仍写着「全库没有任何
# PATCH 路由」，于是模型设置里「每个模型独立启停」的开关在安装态每次点击
# 都会栽在预检上——路由存在、令牌正确、后端无异常，只是浏览器压根没把
# 真实请求发出去。这类缺陷在开发态测不出来（`TestClient` 不做预检），
# 只在安装态暴露，且现象是「点了没反应」，极易被误诊成前端状态没刷新。
#
# 教训：新增任何一种 HTTP 方法的路由时，必须同步检查这个列表。
# `test_cors_preflight.py` 的 `FRONTEND_METHODS` 逐方法验证预检，是这条的守卫。
ALLOWED_METHODS: tuple[str, ...] = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
