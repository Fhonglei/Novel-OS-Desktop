# 浏览器模式交接（本机自用）

给接手 AI 的说明。目标：**不装桌面应用，用浏览器打开就能写小说**。
只服务本机一个用户，不放公网、不做多用户。

## 结论先行：这不是移植，是脱壳

前端本来就是网页（React + Vite，构建产物就是 `index.html` + js/css），
后端本来就是 HTTP 服务器（FastAPI + uvicorn）。Tauri 只是外面一层壳。

**全前端 144 个源文件里，只有 1 个文件碰 Tauri**：
`frontend/src/services/sidecarClient.ts` 第 11 行的 import 与第 30 行的
`invoke('get_sidecar_connection')`。除此之外没有任何 Tauri API 调用
（文件对话框、通知都没用到；知识库导入走的是标准 `<input type=file>` + FormData）。

所以工作量集中在两件事：前端换一个拿连接信息的方式，后端多一个能把
静态页面端出去的入口。

## 三条硬约束（违反会出安全问题或让测试变红）

1. **不许改 CORS 白名单，也不许用 `*`**。`backend/utils/cors.py` 的
   `ALLOWED_ORIGINS` 只有 `http://tauri.localhost`。
   `test_cors_preflight.py` 起真实 uvicorn 发真实预检，锁死了
   「不是白名单的源拿不到 `access-control-allow-origin`」与「永远不是 `*`」。
   **正确做法是根本不产生跨源**（见下面的方案），不是去放宽白名单。
2. **不许动 `PUBLIC_PATHS`**。`backend/utils/auth.py` 里它是**空集合**——
   连 `/health` 都要带令牌。那里的注释写明「不要为了让前端连上就把路径
   加进来」。静态资源要免鉴权，靠的是让它**不经过**令牌中间件，
   不是把 `/api/*` 的门放松。
3. **不许绑 `0.0.0.0`**（规格 19.2）。只监听 `127.0.0.1`。这是自用工具，
   API Key、全部书稿都在后面，暴露到局域网没有任何理由。

另外：**Tauri 那条路要留着能跑**。改成「浏览器模式是新增的第二条路」，
不是「把桌面模式拆了」。这样 991 例前端测试与 3078 例后端测试全都不用动，
出问题也随时能退回去对照。

## 推荐方案：后端把前端一起端出去（同源，无 CORS）

浏览器访问 `http://127.0.0.1:8760/`，页面和 `/api/*` 是**同一个源**，
于是：不跨源 → 没有预检 → CORS 那一整套完全不参与 → 相关测试一行不动。

### 1. 后端：新增 `backend/web_main.py`，不改 `main.py`

`main.py` 的 `main()` 是 Tauri 用的（随机端口 + stdout 握手 + 父进程看门狗），
那套逻辑与浏览器模式无关，混在一起会让两边都难读。新开一个入口，
复用已经导出的东西：`create_app()`、`generate_launch_token()`、
`RuntimePaths.resolve()`、`setup_logging()`。

要点：

- **固定端口**（建议 8760）。随机端口的地址没法收藏，而这个 URL 用户每天要开。
- **静态资源不能走令牌中间件**。`create_app()` 返回的 app 上挂着
  `LaunchTokenMiddleware`，它对每个路径生效；直接把 `StaticFiles` 挂进这个
  app，浏览器请求 `/` 会吃 401（页面根本打不开，而且报错看起来像后端挂了）。

  用一个外层 Starlette 做路径分派，让静态资源压根不进那个 app：

  ```python
  api_app = create_app(launch_token=token, paths=paths)
  outer = Starlette(routes=[
      Mount("/assets", StaticFiles(directory=DIST / "assets")),
      Route("/", index_with_token),      # 注入令牌后的 index.html
      Mount("/", api_app),               # 其余全部交给 FastAPI（/api/*、/health）
  ])
  ```

  顺序不能颠倒：`Mount("/")` 是包含一切的兜底，放前面会把 `/assets` 吃掉。

- **令牌注入**：`index_with_token` 读 `frontend/dist/index.html`，
  在 `</head>` 前插一行

  ```html
  <script>window.__NOVEL_OS_CONN__={"host":"127.0.0.1","port":8760,"token":"…"};</script>
  ```

  令牌**只存在于这张页面里**，不写文件、不进 URL、不进 localStorage——
  与 `sidecarClient.ts` 文件头「连接信息只存在闭包里」的既有约定一致。
  每次启动重新生成，与桌面模式同一套语义。

### 2. 前端：只改 `sidecarClient.ts` 的 `connectToSidecar()`

改成先看有没有注入的连接信息，没有再走 Tauri：

```ts
export async function connectToSidecar(): Promise<SidecarConnection> {
  if (connection) return connection;
  const injected = (window as any).__NOVEL_OS_CONN__;
  if (injected) { connection = injected; return connection; }
  connection = await invoke<SidecarConnection>('get_sidecar_connection');
  return connection;
}
```

判断顺序是「注入优先」：`__NOVEL_OS_CONN__` 只在浏览器模式存在，
Tauri 模式下它是 undefined，自然落到 invoke。两条路都留着。

`buildUrl()` **不用改**：注入的 host/port 就是当前页面的 host/port，
拼出来的绝对地址与页面同源。

`@tauri-apps/api` 的 import 保留——浏览器里加载这个模块不会报错，
只有真正 `invoke()` 才会失败，而那条分支在浏览器模式走不到。

### 3. 启动脚本 `scripts/serve-web.ps1`

一条命令搞定：点号引入 `dev-env.ps1` → 需要时 `npm run build` →
起 `web_main` → 打开浏览器到 `http://127.0.0.1:8760`。

注意 `dev-env.ps1` 不把 Python 放进 PATH，裸写 `python` 会命中 Windows Store
的占位 stub（退出码 9009，症状是「一行输出都没有」）。必须写全路径：
`& D:\Novel-OS-Desktop\backend\.venv\Scripts\python.exe`。

## 不受影响的东西（不用重做）

- **API Key 照常能解**。DPAPI 加密绑的是当前 Windows 用户，而这里还是
  同一台机器、同一个用户在跑。模型配置原样可用。
- **全部书稿、项目、设定照常**。数据仍在 `D:\Novel-OS-Desktop-Data`，
  换个入口不动数据。
- **177 个端点、31 个 Agent、工作流** 一行不用改。
- **SSE 流式**（`/api/jobs/{id}/stream`）在浏览器里比在 WebView2 里更正常。

## 浏览器模式补做的两处（2026-08-29）

这两条不是「移植」的一部分，是脱壳之后才暴露出来的差异。

**1. 导出件可以下载了。** `POST /projects/{id}/export` 只返回磁盘路径——桌面
模式下去资源管理器打开就行，浏览器里那串 `D:\...` 点不开。新增
`GET /api/exports/{archive_id}/download`（`project_archive_router.py`）。

两个要点，改动它时别踩：

- **按 `archive_id` 反查文件，不接收客户端给的路径。** 导入接口收路径是因为
  用户要指定自己放好的文件（那里靠 `_archive_path()` 的 `relative_to` 兜住）；
  下载没这个需要。少一个能从外部注入的路径入参，就少一类路径穿越——而导出
  目录旁边放着全部书稿、备份和 DPAPI 加密的密钥。`archive_id` 先过
  `_ARCHIVE_ID_RE`（32 位十六进制）才拼进 glob，否则 `..`、`/`、`*`、`?`
  都能进去，glob 就成了枚举目录外文件的工具。
- **前端不能用 `<a href>` 或 `window.open` 下载。** 那样浏览器发导航请求，
  不带自定义头，没有 `X-Novel-OS-Token`，一律 401。而 `PUBLIC_PATHS` 是空集，
  下载路由不为此破例。所以走 `sidecarClient.downloadFile()`：fetch 带头取
  blob，解 RFC 5987 的 `filename*=` 拿中文文件名，再 revoke object URL。

**2. 令牌失效的文案改成用户能执行的动作。** 原文是「请确认前端使用的是本次
启动下发的令牌」——浏览器模式下用户既看不到令牌也无从确认。而这个 403 在
浏览器模式下最常见的成因不是伪造，是**服务器重启过而标签页还开着**（令牌每次
启动都换），此时刷新页面即可。桌面模式没有「刷新」，所以两条动作都写在
`utils/auth.py` 的消息里。

## 验收标准

做完必须逐条实测，不能只看测试绿：

1. `npm --prefix frontend run typecheck` 退出 0。
2. 前端 **≥ 991 例**、后端 **≥ 3078 例**全绿。**测试数只增不减**——
   掉了就是有守卫被删或被跳过，尤其注意 `test_cors_preflight.py`
   与 `test_launch_token.py` 一例都不能少。
3. 浏览器打开 `http://127.0.0.1:8760`：能选项目、左栏出设定树、
   中栏能打字并自动保存、右坞五个标签都能开。
4. **F12 控制台干净**：没有 CORS 报错、没有 401、没有未捕获异常。
5. 不带令牌直接 `curl http://127.0.0.1:8760/api/projects` **必须 401**。
   这条是核心安全断言：页面能开 ≠ 接口裸奔。
6. 关掉服务器再刷新页面，报错是中文且说明「怎么办」（规格 23.1），
   不是一个白屏或英文堆栈。
7. 导出一个项目后点「下载」，浏览器真的存下一个能解压的 ZIP，
   且文件名里的中文没变成 `%E4%B8%AD` 或下划线。
8. 不带令牌 `curl` 那个下载地址**必须 401**；把 `archive_id` 换成
   `../../../../Windows/win.ini` 或 `*` 必须 400/404，绝不能 200。

## 已知的坑

- **路由顺序**：SPA 兜底不能盖住 `/api/*` 与 `/health`。盖住的症状是
  接口返回 HTML 而不是 JSON，前端报「Unexpected token '<'」——
  看起来像前端解析错，实际是路由写反了。
- **构建产物是否最新**：改了前端不重新 `npm run build`，浏览器看到的
  还是旧页面。桌面模式那条「改后端要重建 sidecar」在这里变成
  「改前端要重新 build」。
- **端口占用**：8760 被占时要直接报错退出，不要静默换端口——
  换了之后用户收藏的地址就打不开了，而报错信息里得写清是端口占用。
