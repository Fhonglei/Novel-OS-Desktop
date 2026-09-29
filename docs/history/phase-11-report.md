# Phase 11：稳定性、归档与 Release Candidate 验收报告

**验收日期：2026-08-18**  
**结论：项目未完成，不可宣称交付。**

## 0. 本轮边界与证据规则

- 未访问、读取、复制或修改 `D:\Novel-OS-Desktop-Data\novel_os.db`。
- 未使用真实 API Key、真实 Provider、真实模型或外部业务网络请求。
- 所有 Python/sidecar/性能数据均位于 `D:\Novel-OS-Desktop\.tmp\phase11-*` 或 pytest 临时目录。
- pytest 均串行运行，未使用 `-n` 或 xdist；未启动前端 dev server 或 `tauri dev`。
- 下列 `PASS` 仅代表本轮实际命令通过；`MANUAL_REQUIRED`、`BLOCKED`、`NOT_RUN` 不得解读为完成。

## 1. 已通过

### 1.1 Phase 11 遗留 sidecar 审计、清理与修复

开始时以 `Get-CimInstance Win32_Process` 记录了四个 `novel-os-sidecar.exe`：

| PID | 父 PID | 可执行文件 | `--data-dir` | 处理 |
|---:|---:|---|---|---|
| 8032 | 3120 | `.build\sidecar\dist\novel-os-sidecar.exe` | `.tmp\phase11-sidecar-isolated-rebuilt-20260818\data` | 双路径匹配，已终止并等待 |
| 39448 | 17940 | `.tmp\phase11-isolated-sidecar-...\install\novel-os-sidecar.exe` | 同 run root 的 `data` | 双路径匹配，已终止并等待 |
| 37892 | 16368 | `.tmp\phase11-isolated-sidecar-...\install\novel-os-sidecar.exe` | 同 run root 的 `data` | 双路径匹配，已终止并等待 |
| 36300 | 47620 | `.tmp\phase11-isolated-sidecar-...\install\novel-os-sidecar.exe` | 同 run root 的 `data` | 双路径匹配，已终止并等待 |

只终止了同时满足「exe 位于 `.tmp\phase11-*` 或 `.build\sidecar\dist`」且「`--data-dir` 位于 `.tmp\phase11-*`」的进程。清理后及最终均执行：

```powershell
Get-Process novel-os-sidecar -ErrorAction SilentlyContinue
```

结果均为：`No novel-os-sidecar.exe processes remain.`

**根因与修复：** 遗留进程来自隔离 PyInstaller 验证以 `--parent-pid 0` 启动后没有被受版本控制的 `finally` 所有者可靠回收；Python watchdog 在 parent PID 为 0 时不工作，Rust `SidecarProcess` 也不管理直接由测试启动的子进程。本轮新增 [test_pyinstaller_sidecar_isolated.py](../../backend/tests/test_pyinstaller_sidecar_isolated.py)，以 context manager 统一拥有子进程，在成功、超时和异常路径中均运行正常关闭，失败时再使用 Windows `taskkill /T /F` 与 `wait()` 回收进程树。

同时修正生产关闭语义：Python sidecar 新增令牌保护的 loopback `POST /internal/shutdown`，Rust 先请求正常退出、5 秒后才以 Windows 进程树强制回收。此前关闭 stdin/stdout 不是有效 shutdown 协议：Python sidecar 不读取 stdin，stdout 也已在握手阶段移交读取线程。

### 1.2 PyInstaller isolated sidecar

构建命令：

```powershell
.\scripts\build-sidecar.ps1
```

结果：成功。PyInstaller `6.22.0`、Python `3.13.13`；最终产物：

```text
D:\Novel-OS-Desktop\.build\sidecar\dist\novel-os-sidecar.exe
```

- 大小：`73,669,157 bytes`
- SHA-256：`e3dea8d7f96948ca5b1f7122ca2932ee54a7189a7499925ff79a5fd62c201f3b`
- manifest：`D:\Novel-OS-Desktop\.build\sidecar\dist\sidecar-manifest.json`
- 构建警告：`Hidden import "importlib_resources.trees" not found!`；构建未失败，isolated health 验收通过。

专项命令：

```powershell
$env:NOVEL_OS_RUN_PYINSTALLER_ISOLATED = '1'
backend\.venv\Scripts\python.exe -m pytest backend\tests\test_pyinstaller_sidecar_isolated.py -q --maxfail=1
```

实际结果：`4 passed in 20.65s`。

覆盖内容：复制后的 PyInstaller `install` 目录、`--parent-pid 0`、临时 data-dir、127.0.0.1 握手、随机端口、长度至少 40 的 token、health 200、缺失 token 401、错误 token 403、正常 shutdown、异常 cleanup、超时 cleanup、启动文件不存在的失败路径。专项结束后无 `novel-os-sidecar.exe` 残留。

### 1.3 sidecar 安全、路径与 telemetry

命令：

```powershell
backend\.venv\Scripts\python.exe -m pytest \
  backend\tests\test_sidecar_database_wiring.py \
  backend\tests\test_launch_token.py \
  backend\tests\test_paths_and_logging.py \
  backend\tests\test_telemetry_disabled.py -q --maxfail=1
```

结果：`49 passed, 14 warnings in 5.29s`。

验证了 launch token 门禁、随机端口、loopback、临时 runtime path、日志脱敏路径和 CrewAI/OpenTelemetry telemetry 禁用。警告中包含已有 ResourceWarning、FastAPI TestClient deprecation 和 CrewAI deprecation；没有测试失败。

### 1.4 项目归档、导入与全库还原点

实现核验：

- 归档格式为版本化 `.novel-os-export.zip`，`manifest.json` 含 format/version、SHA-256、字节数、记录数、project table counts、内容摘要和排除实体理由。
- [project_archive_service.py](../../backend/services/project_archive_service.py) 不使用 `extractall()`；拒绝 Zip Slip、绝对路径、Windows 盘符、反斜杠、重复条目、目录/符号链接、未知文件、未知格式版本、无效 JSON、哈希/字节数/记录数/内容摘要不一致。
- [state_manager.py](../../backend/database/state_manager.py) 的 `import_project_archive()` 是归档导入的受控单事务入口，默认重映射为新 `project_id`。
- 项目域归档闭包包含 Craft/Canon/outline/fact/chat 等项目数据：`outline_asset_projections`、`canon_change_decisions`、`chat_sessions`、`chat_messages`、`chat_action_cards`、`chat_action_requests`，以及终态 jobs/findings/memory_patches/revision_patches。运行队列、密钥、logs、FTS、ContextPacket、Checkpointer、Agent run 与 vector outbox 被明确排除并在 manifest 中说明理由。
- 还原点使用 SQLite online backup、校验 SHA-256、`integrity_check`、`foreign_key_check`，staging 验证后用 `os.replace()` 原子替换，且有 guard backup 回退。
- Restore API 以 `maintenance` 拒绝新写入，并经 `_rebind_runtime_services()` 重建 db、JobStore、event bus、cancellation registry、executor 和 BackupService。

专项命令：

```powershell
backend\.venv\Scripts\python.exe -m pytest \
  backend\tests\test_project_archive.py \
  backend\tests\test_project_archive_api.py -q --maxfail=1
```

结果：`10 passed, 2 warnings in 4.27s`。

本轮新增并实际验证：

- API export → inspect → import → backup → verify → restore 全路径；
- restore 后 `app.state.db` 和 `app.state.job_store` 已替换；
- restore 后项目 API 能读取备份状态并继续写入；
- `after_replace` 模拟失败会触发 guard backup 回退、`after_rollback` 和临时文件清理；
- 归档 round-trip、Zip Slip、未知格式、导入失败事务回滚和完整性路径。

**产品语义注记：** `POST /api/projects/{project_id}/backup` 先检查项目存在，但创建的是整个活动 SQLite 数据库的还原点；恢复也是全库恢复，不是项目局部恢复。

### 1.5 百万字量级性能

命令：

```powershell
backend\.venv\Scripts\python.exe backend\tests\phase11_performance.py --output .\.tmp\phase11-performance-20260818.json
```

结果：成功，受控 seed `1108`、100 章、`1,116,800` 个中文有效字、SQLite `18,153,472 bytes`。

| 指标 | 本轮实测 |
|---|---:|
| ContextPacket 5 次 min / median / max | 0.0006165 / 0.0006957 / 0.0016044 s |
| FTS 长关键词 median | 0.0566534 s |
| FTS 短关键词 median | 0.0047138 s |
| FTS 无结果 median | 0.0000415 s |
| FTS 跨章节 median | 0.0046026 s |
| Canon 查询 median | 0.0000068 s |
| 导出耗时 | 0.1102304 s |
| 导入耗时 | 0.1448074 s |
| 导出包大小 | 75,562 bytes |
| `integrity_check` | `[]` |
| `foreign_key_check` | `[]` |

`tracemalloc_peak_bytes=131,416` 仅是 Python `tracemalloc` 追踪值，不是完整进程 RSS。

### 1.6 前端验证和审计

按顺序运行：

```powershell
npm --prefix frontend test
npm --prefix frontend run typecheck
npm --prefix frontend run build
```

结果：

- Vitest：`17` 个测试文件、`58 passed`；
- TypeScript：退出码 `0`；
- Vite：成功，`index-Yuv-4pMA.js 256.72 kB / gzip 79.92 kB`，CSS `13.93 kB / gzip 3.37 kB`。

静态审计：

- 全前端源码未发现 U+FFFD；
- `localStorage.setItem` 仅有 4 处：云端传输同意、布局、主题和 `useProsePreferences` 排版偏好；未发现正文草稿 localStorage；
- AI Studio SSE error 保留输入、中文错误、wizard unfinished job 恢复、Canon 冲突默认不选均有对应前端测试/实现；completed/cancelled 不在未完成 job 重跑集合中。

### 1.7 后端全量 pytest

命令：

```powershell
backend\.venv\Scripts\python.exe -m pytest backend\tests -q
```

结果：`2257 passed, 4 skipped, 166 warnings in 125.39s`。

4 个 skipped 是 [test_pyinstaller_sidecar_isolated.py](../../backend/tests/test_pyinstaller_sidecar_isolated.py) 的显式构建开关保护；同一测试在本轮前述 PyInstaller 构建后已实际运行并 `4 passed`。warnings 主要为既有 ResourceWarning、deprecation、TestClient/第三方依赖警告；无失败。

### 1.8 2026-08-18 Release resource 与 bundled sidecar 隔离验收

本节补充的证据以 `frontend\src-tauri\target\release` 构建输出和隔离临时目录为限；**未运行 NSIS installer、未启动 Tauri GUI，也未访问真实数据目录**。

已确认 release 可执行文件和 NSIS installer 均存在：

| 产物 | 大小 | 最后修改时间（+08:00） | SHA-256 |
|---|---:|---|---|
| `D:\Novel-OS-Desktop\frontend\src-tauri\target\release\novel-os-desktop.exe` | `6,231,040 bytes` | `2026-08-18T13:50:21.8076695+08:00` | `d35eb00433205db8e3427a00126a6ad12e97a5d96ff49ff2a85ee6ebadfdb59c` |
| `D:\Novel-OS-Desktop\frontend\src-tauri\target\release\bundle\nsis\Novel OS Desktop_0.1.0_x64-setup.exe` | `74,751,830 bytes` | `2026-08-18T13:50:21.7846939+08:00` | `515732767717aa105def8640d30de07f07c72ad11cf9491b9875972e3f2c3fc6` |

[Tauri 配置](../../frontend/src-tauri/tauri.conf.json) 明确将两个 build artifact 映射至 `sidecar/novel-os-sidecar.exe`、`sidecar/sidecar-manifest.json`；真实 Tauri build output 也存在以下资源目录：

```text
D:\Novel-OS-Desktop\frontend\src-tauri\target\release\sidecar\novel-os-sidecar.exe
D:\Novel-OS-Desktop\frontend\src-tauri\target\release\sidecar\sidecar-manifest.json
```

两者和 `.build\sidecar\dist` 的原始产物逐项一致：

| 文件 | release `target\release\sidecar` | manifest 记录 | 结果 |
|---|---|---|---|
| `novel-os-sidecar.exe` 文件名 | `novel-os-sidecar.exe` | `novel-os-sidecar.exe` | `PASS` |
| 文件字节数 | `73,669,157` | `73,669,157` | `PASS` |
| SHA-256 | `e3dea8d7f96948ca5b1f7122ca2932ee54a7189a7499925ff79a5fd62c201f3b` | 同值 | `PASS` |
| `sidecar-manifest.json` 文件 SHA-256 | `6b7ace00ce99878d06aa8eb981d92275df2659a57c8506ea093c537a2fa8d09f` | 与 `.build` manifest 相同 | `PASS` |

[lib.rs](../../frontend/src-tauri/src/lib.rs) 在非 debug build 调用 Tauri `resource_dir()`，并将 `resource_dir().join("sidecar")` 写入 `NOVEL_OS_RESOURCE_DIR`；[sidecar.rs](../../frontend/src-tauri/src/sidecar.rs) 在该变量存在时只接受该目录中的 sidecar 与 manifest，资源缺失或校验失败会显式失败而不回退 `backend\.venv`。新增并串行运行的 Rust 定向测试结果为 `7 passed`：覆盖 resource directory 优先级、缺少 sidecar、缺少 manifest、字节数不一致、SHA-256 不一致及不回退开发 venv。

使用实际 release build resource directory，而不是 `.build` 原始目录，运行：

```powershell
$env:NOVEL_OS_RUN_PYINSTALLER_ISOLATED = '1'
$env:NOVEL_OS_SIDECAR_ARTIFACT_DIR = 'D:\Novel-OS-Desktop\frontend\src-tauri\target\release\sidecar'
backend\.venv\Scripts\python.exe -m pytest backend\tests\test_pyinstaller_sidecar_isolated.py -q --maxfail=1
```

结果：`4 passed in 20.39s`。测试把 release resource 中的 exe/manifest 复制到 `.tmp\phase11-*` 隔离 install 目录，以随机端口和 token 启动；验证只监听 `127.0.0.1`、health 200、缺失 token 401、错误 token 403、正常关闭、异常 cleanup、超时 cleanup 和启动失败路径。每次专项结束后与本轮最终均执行 `Get-Process novel-os-sidecar -ErrorAction SilentlyContinue`，没有任何 `novel-os-sidecar.exe` 残留。

**状态边界：** `target\release\sidecar` 中存在且与 manifest 一致为 `PASS`；在本节的只读构建输出检查阶段，当前没有可用的只读 NSIS archive lister（`7z`、`7za`、`7zr`、`makensis`、`unzip` 均不在 PATH），因此当时不能仅凭 staging/build-output 证据断言 NSIS 安装态资源。后续在 1.9 获得用户明确确认后，已对安装到受控临时目录的 NSIS installer 完成实际验证。

### 1.9 2026-08-18 NSIS 安装态 GUI、resource path 与关闭回收验收

经用户明确允许后，使用 release installer：

```text
D:\Novel-OS-Desktop\frontend\src-tauri\target\release\bundle\nsis\Novel OS Desktop_0.1.0_x64-setup.exe
```

以 NSIS 静默安装参数 `/S /D=D:\Novel-OS-Desktop\.tmp\phase11-installed-release` 安装到受控临时目录；没有安装到系统目录、没有创建开机启动项或文件关联。installer 退出码为 `0`，安装态实际文件为：

```text
D:\Novel-OS-Desktop\.tmp\phase11-installed-release\novel-os-desktop.exe
D:\Novel-OS-Desktop\.tmp\phase11-installed-release\sidecar\novel-os-sidecar.exe
D:\Novel-OS-Desktop\.tmp\phase11-installed-release\sidecar\sidecar-manifest.json
```

首次安装（修复前 installer）的安装态 sidecar 文件名、`73,669,157 bytes` 和 SHA-256 `e3dea8d7f96948ca5b1f7122ca2932ee54a7189a7499925ff79a5fd62c201f3b` 与当时 manifest 一致。因此 NSIS installer 内存在这两个发布资源、并在安装后落入 `sidecar/` 目录的状态为 `PASS`。

首次安装态 GUI 启动发现真实缺陷：manifest 前缀为 UTF-8 BOM（`EF BB BF`），而 `serde_json::from_slice()` 不接受 BOM，导致 release 日志报错 `sidecar 发布清单格式无效：expected value at line 1 column 1`，sidecar 未启动。该结果没有被记作通过。根因位于 [build-sidecar.ps1](../../scripts/build-sidecar.ps1) 使用 Windows PowerShell 5.1 `Set-Content -Encoding utf8` 写 BOM；修复为用 `UTF8Encoding($false)` 输出后续无 BOM manifest，并在 [sidecar.rs](../../frontend/src-tauri/src/sidecar.rs) 读取时兼容既有 BOM artifact。新增 BOM manifest 单元测试后，Rust 定向测试为 `8 passed; 0 failed`；随后实际重新完成 `tauri:build` 和 NSIS 打包。该首次安装使用的是修复前的 installer，不能代表最终 installer。

修复后按 `scripts\build-sidecar.ps1` 重新构建 sidecar，manifest 前缀已为 `7B 0D 0A`（无 BOM）；用该 artifact 重新运行未指定 `NOVEL_OS_SIDECAR_ARTIFACT_DIR` 的 PyInstaller 隔离专项，结果为 `4 passed in 19.13s`，无 sidecar 残留。随后重新 `tauri:build`。最终产物为：

| 产物 | 大小 | SHA-256 |
|---|---:|---|
| `D:\Novel-OS-Desktop\frontend\src-tauri\target\release\novel-os-desktop.exe` | `6,231,040 bytes` | `322fcc5d1b6ae5682edb8f25383297650d420274e6d252324fa9c7a42377cce5` |
| `D:\Novel-OS-Desktop\frontend\src-tauri\target\release\bundle\nsis\Novel OS Desktop_0.1.0_x64-setup.exe` | `74,750,062 bytes` | `537969ee87206fe9a080f9d378ee880bb62509f77373d98908fcb28965b2f213` |
| `D:\Novel-OS-Desktop\.build\sidecar\dist\novel-os-sidecar.exe`、`target\release\sidecar\novel-os-sidecar.exe` | `73,668,861 bytes` | `4de6d6b25eb7c36aff4f24c536a565d6c205bd610f8cfaa6bb7a163629a9f0e3` |
| `sidecar-manifest.json`（`.build` 与 `target\release\sidecar` 相同） | `219 bytes` | `4009eb45d798efa7ff9c5270a2a8df51c941df88377a11e7dfb428b6e4d830f1` |

manifest 记录的 `bytes` 与 `sha256` 与该最终 sidecar 完全一致。

将该最终 installer 重新静默安装到同一受控目录（安装前确认目录不存在），并以受控环境启动实际 GUI：

```text
NOVEL_OS_DATA_DIR=D:\Novel-OS-Desktop\.tmp\phase11-installed-release\phase11-gui-data
NOVEL_OS_PROJECT_ROOT=D:\Novel-OS-Desktop\.tmp\phase11-installed-release\no-workspace-fallback
```

应用窗口实际创建（Tauri Window，`Novel OS Desktop`），并成功从安装态 resource 目录启动 sidecar。日志显示实际启动路径为 `\\?\D:\Novel-OS-Desktop\.tmp\phase11-installed-release\sidecar\novel-os-sidecar.exe`，未附加任何 `backend\main.py` 参数，说明走的是 release resource 路径而非开发 venv 回退。PyInstaller onefile 启动器 PID `18992`，父 PID 为 GUI PID `46420`；握手报告的 Python server PID 为 `7896`，监听 `127.0.0.1:55176`。命令行 `--data-dir` 指向受控 `.tmp\phase11-*` 目录，日志中的数据库与密钥目录初始化也仅针对该受控路径。没有访问 `D:\Novel-OS-Desktop-Data\novel_os.db`。

在 sidecar 稳定运行至少 8 秒后，向实际 GUI 窗口发送正常 `WM_CLOSE`（触发应用的 `CloseRequested` 路径），而非使用 `Stop-Process`。日志显示：`已请求 sidecar（PID 18992）正常退出`、Uvicorn `Shutting down`、`Application shutdown complete`、`Finished server process [7896]`，随后 Rust 记录 `sidecar（PID 18992）已正常退出，状态 exit code: 0`。GUI 在 15 秒限时内退出，且未触发进程树强杀路径。关闭后匹配 sidecar 进程数为 `0`。

验收后 GUI/sidecar 均已退出。清理前先确认无残留测试进程，再删除 `D:\Novel-OS-Desktop\.tmp\phase11-installed-release` 及临时验证脚本；最终确认该目录不存在、无测试 GUI 进程、全局无 `novel-os-sidecar.exe` 残留。安装态 resource path、release sidecar 启动和正常窗口关闭回收均为 `PASS`；未经窗口关闭的 `RunEvent::Exit` 独立路径本轮未单独验证。

### 1.10 2026-08-18 `RunEvent::Exit` 独立退出路径验收

1.9 验证的是 `WM_CLOSE` → `WindowEvent::CloseRequested`。本节单独验证**不经窗口关闭**的 `RunEvent::Exit` 兜底路径，状态 `PASS`。

**可测性重构（不改变关闭语义）。** 回收逻辑原先内联在 `lib.rs` 的 `shutdown_sidecar()` 里、与 `tauri::AppHandle` 强耦合，无法单测。本轮把它下移为 `sidecar::shutdown_sidecar_state(&SidecarState)`，`lib.rs` 只做一层委派；同时给 `SidecarProcess::shutdown()` 加上 `ShutdownOutcome` 返回值（`GracefulExit` / `ForcedKill` / `ReapFailed`）。日志、超时、`taskkill /T /F` 与 `wait()` 顺序一字未改，生产代码忽略该返回值；加返回值的唯一目的是让「不报错」可以被断言，而不是只能断言「没有 panic」。

两条路径各加一行 `eprintln!` 标注退出路径。这是本次验收的必要条件：两条路径原先打印完全相同的日志，无法从日志判断本次是哪条路径回收了 sidecar。

**Rust 单元测试（`13 passed`，原 8 项 + 本轮 5 项）。**

| 新增测试 | 覆盖 |
|---|---|
| `shutdown_without_sidecar_is_a_safe_noop` | sidecar 未启动时调用 shutdown 安全返回 `None`，可重复调用 |
| `shutdown_survives_poisoned_state_lock` | 状态锁被污染时记录原因并安全返回，不 panic |
| `shutdown_is_idempotent_across_close_requested_and_run_event_exit` | 真实子进程：CloseRequested 回收得 `GracefulExit` 并清空状态；RunEvent::Exit 兜底再调一次得 `None`（空操作），进程无残留 |
| `shutdown_reaps_already_exited_process_without_error` | 调用前已自行退出的进程完成 `wait()` 回收，返回 `GracefulExit`，不报错 |
| `shutdown_force_kills_unresponsive_process_and_reaps_it` | 不响应控制面的长驻进程在宽限期后被终止进程树并回收，返回 `ForcedKill`，`tasklist` 确认进程消失 |

测试用自建的受控子进程（`cmd /c exit 0`、`powershell Start-Sleep`）并只按自身子进程 PID 回收，控制面端口取「绑定后立即释放」的回环端口，确保不会连到任何真实服务。

**安装态验证。** 触发方式是向主 GUI 线程 `PostThreadMessage(WM_QUIT)`：tao 的消息循环自行结束，走 `RunEvent::Exit`，且**不产生** `WindowEvent::CloseRequested`，因此与 1.9 互相独立。全过程只在 `D:\Novel-OS-Desktop\.tmp\phase11-exit-path` 下静默安装并使用受控 `--data-dir`，未配置任何真实 API Key。

| 观测项 | 实测 |
|---|---|
| 安装器退出码 | `0`；安装目录含 `sidecar\novel-os-sidecar.exe` 与 `sidecar\sidecar-manifest.json` |
| sidecar 映像路径 | `...\.tmp\phase11-exit-path\install\sidecar\novel-os-sidecar.exe`（release 资源路径） |
| sidecar 命令行 | `"\\?\...\install\sidecar\novel-os-sidecar.exe" --parent-pid <pid> --data-dir ...\.tmp\phase11-exit-path\data` |
| 是否回退 `backend\main.py` | 否（日志与命令行均无 `main.py`） |
| `PostThreadMessage(WM_QUIT)` | `True`，投递到窗口所属 GUI 线程 |
| GUI 是否退出 | 是，`WaitForExit(60000)` 返回 `True` |
| 日志含 `RunEvent::Exit` | `True` |
| 日志含 `CloseRequested` | `False` ← 证明这是独立的 Exit 路径 |
| sidecar 退出 | `sidecar（PID …）已正常退出，状态 exit code: 0` |
| sidecar 残留 | 无 |

关键日志行（`.tmp\phase11-exit-path\app-stderr.log`，按 UTF-8 解码）：

```text
[novel-os][sidecar] 正在启动 sidecar：\\?\D:\...\install\sidecar\novel-os-sidecar.exe []
[novel-os][sidecar] sidecar 就绪：127.0.0.1:61827（PID 7252，版本 0.1.0-phase0）
[novel-os] 退出路径：RunEvent::Exit
[novel-os][sidecar] 已请求 sidecar（PID 11748）正常退出
[novel-os][sidecar] sidecar（PID 11748）已正常退出，状态 exit code: 0
```

三点如实记录，不当作通过项：

1. **GUI 进程退出码未采集到。** `WaitForExit(60000)` 返回 `True` 确认进程已退出，但 `Start-Process -PassThru` 配合 stderr 重定向后 `ExitCode` 读回空值。`WM_QUIT` 的 `wParam` 传的是 `0`。sidecar 自身退出码 `0` 有日志证据。
2. `WM_QUIT` 比托盘退出更突兀，日志尾部出现 WebView2 的 `Failed to unregister class Chrome_WidgetWin_0. Error = 1412`。这属于窗口未经正常销毁即结束消息循环的已知现象，与 sidecar 回收无关。
3. 日志中 Python sidecar 自身的中文行在该捕获路径下有编码错乱（Rust 侧 `eprintln!` 的行正常）。这是既有的 stderr 继承编码问题，不在本轮范围内，未修改。

验收后卸载并确认 `install` 目录已不存在、无 GUI 与 sidecar 残留。

### 1.11 2026-08-18 `rustfmt` 安装与 `cargo fmt --check`

4.1 与 4.6 记录的 `cargo fmt` 缺失原因已定位并解除：`rustup` 代理不在 `PATH` 上，且 `RUSTUP_HOME` / `CARGO_HOME` 未指向仓库内的 `.tooling`。以 `RUSTUP_HOME=D:\Novel-OS-Desktop\.tooling\rustup`、`CARGO_HOME=D:\Novel-OS-Desktop\.tooling\cargo` 调用后，`rustup show` 正常，`settings.toml` 的 `profile = "minimal"` 解释了为什么 toolchain 里没有 rustfmt。

```powershell
rustup component add rustfmt      # info: downloading component rustfmt / exit=0
cargo fmt --version               # rustfmt 1.9.0-stable (8bab26f4f6 2026-07-14)
```

首次 `cargo fmt --check --manifest-path frontend\src-tauri\Cargo.toml` 退出码 `1`，在 `lib.rs` 与 `sidecar.rs` 报出 15 处差异，**全部是既有代码的格式问题**（单行 `if` 未展开、长 `format!` 未折行、链式调用换行等），无一处涉及逻辑。执行 `cargo fmt` 后复检退出码 `0`，随后 `cargo test` `13 passed; 0 failed`，`tauri:build` 成功。格式化只动排版，未改任何语句、条件或错误信息。

### 1.12 2026-08-18 24.3 第 11 项：删除 Chroma 目录后重建派生索引

状态由 `BLOCKED` 推进为 `PASS`（含明确边界，见下）。

**原 BLOCKED 的真实根因。** 重建入口其实早已存在——`PostcommitService.delete_project_index()` / `rebuild_project_index()` 从 Canon 重新排队，`consume_vector_op()` 消费 `vector_outbox`，且 `enqueue_rebuild()` 只读 Canon、只写派生队列。缺的是**落盘实现**：此前唯一的 adapter 是 `InMemoryVectorIndex`，既没有可删除的目录，也没有任何检索方法，所以「删除 Chroma 目录」与「重建后功能不受影响」两件事都无法执行、无法验证。

**本轮补上的最小实现。** 新增 [backend/services/vector_index.py](../../backend/services/vector_index.py)：

- `ChromaVectorIndex` 用真实 `chromadb.PersistentClient`（已装版本 1.1.1）落在 `<data_dir>/indexes/chroma`，即规格 25.2 的 `indexes\` 位置；实现既有 `VectorIndexAdapter` 端口（`upsert` / `delete` / `drop_project`），可直接注入既有消费路径，未新增第二条重建流程；
- 另提供 `search()` / `count()`：没有检索能力就无法验证「功能不受影响」；
- `close()` 与 `delete_index_directory()`：Windows 上 Chroma 持有 `chroma.sqlite3` 句柄，不显式关闭就删不掉目录；
- `DeterministicHashEmbedding` 为离线确定性桩，`embedding` 是**必填参数、无默认值**。

未新增迁移，未改动 001–012，未改 `postcommit_service.py`，未触碰任何架构守卫。该模块**完全不访问 SQLite**：待索引文本由 `PostcommitService._vector_source_text()` 从 Canon 读出后传入，因此它不可能反向成为事实源。`Settings(anonymized_telemetry=False)` 关掉 Chroma 自带的 posthog 上报（规格 9.8）。

**专项测试 `backend/tests/test_phase11_vector_index_rebuild.py`：`18 passed`。**

| 分组 | 关键断言 |
|---|---|
| 删目录后重建 | 删除整个目录后重开 `count()` 为 `0`（证明是目录真的没了，不是 reset）；重建后条目集合与删除前**逐条完全一致**；章节与 Canon 设定都能按来源文本检回，`source_type` 过滤生效 |
| 事实源不被改动 | 全流程前后 `projects/volumes/chapters/bible_assets/truth_events/fact_assertions/memory_patches` 逐行序列化比对相等 |
| 不写 Canon | 录下重建期间每一条写语句，断言写入目标只有 `vector_outbox`，且不含四张 Canon 表；并断言「确实录到了写语句」，避免守卫空转 |
| 队列语义 | 已 `done` 的项再消费是空操作（`upsert` 调用次数与 `attempt_count` 均不变）；失败项写入 `last_error` 且 `retry_vector_op` 后可重试成功、`attempt_count` 递增到 2；`delete_project_index()` 只清派生数据与未消费队列 |
| adapter 性质 | 与 `VectorIndexAdapter` 端口逐参数签名比对；`drop_project` 不影响其他项目；空文本不写占位条目；`delete`/`close`/`delete_index_directory` 幂等；Chroma 遥测关闭；桩 embedding 确定性且自报 `stub` |

**边界（必须与「语义检索已完成」区分）。** 规格 21.2 明文把「Chroma 语义检索」列为 MVP 暂缓项，并要求暂缓项预留接口与字段。因此：

- 本节证明的是**架构性质**——SQLite 是唯一事实源，派生索引可整目录删除并从事实源完整重建，重建后条目可检回；
- `DeterministicHashEmbedding` **不具备语义相似性**，只保证同文本同向量。它是离线确定性桩，绝不能当成语义检索能力；注入真实 embedding 模型时替换该类即可，`ChromaVectorIndex` 无需改动；
- `ContextBuilder` 的 `SEMANTIC_SEARCH` 来源仍显式标记 `deferred_phase`，本轮未接入，仍属暂缓范围。

## 2. 24.3 测试小说验收清单（17 项）

规格要求“至少 30 章测试小说”。本轮性能脚本有 100 章合成语料，但**没有新增一个逐项断言的 30 章完整测试小说 fixture**。因此不能把结构性测试、Fake Provider 或性能语料写成完整小说质量验收。

| # | 规格项 | 状态 | 本轮证据或边界 |
|---:|---|---|---|
| 1 | 人物设定前后一致，无性格漂移 | `MANUAL_REQUIRED` | 真实文学性格一致性不能由 Fake Provider 或结构测试证明。 |
| 2 | 没有死人复活、物品复用、角色同时在两地 | `NOT_RUN` | 未建立覆盖全部事实约束的 30 章 fixture。 |
| 3 | 角色不知道不该知道的信息 | `NOT_RUN` | 未建立章节级知识边界 fixture 验收。 |
| 4 | 伏笔有记录，到期有提醒 | `PARTIAL` | 既有后端相关测试随全量 pytest 通过；本轮无 30 章逐项证据。 |
| 5 | 已回收伏笔不再被当作未回收 | `PARTIAL` | 同上；未形成 30 章验收记录。 |
| 6 | 叙事线状态正确，停滞线能告警 | `PARTIAL` | 既有叙事线测试通过；未形成完整测试小说验收。 |
| 7 | 章末钩子与 PacingPlan | `MANUAL_REQUIRED` | 结构字段/流程可测；钩子吸引力与节奏文学质量需人工。 |
| 8 | 红线从未被违反 | `PARTIAL` | 既有守卫测试通过；无 30 章连续验收。 |
| 9 | 命名统一，无同人异名 | `NOT_RUN` | 未建立全书别名/命名审计 fixture。 |
| 10 | 崩溃重启后续跑未完成任务 | `PARTIAL` | Checkpointer/job 测试全量通过；未做真实 GUI 崩溃重启验收。 |
| 11 | 删除 Chroma 后重建索引 | `PASS` | 见 1.12。真实 `chromadb.PersistentClient` 落盘目录被整体删除后重开为空，再从 SQLite/`vector_outbox` 重建，条目逐条一致且可检回；事实源逐行未变、重建期间无 Canon 写语句。18 项专项测试通过。边界：embedding 为离线确定性桩，语义检索质量仍属 21.2 暂缓项。 |
| 12 | 未绑定模型正确阻断 | `PARTIAL` | 既有模型/UI 守卫测试随全量通过；完整 UI 手工流程未验。 |
| 13 | 导出导入后数据完整 | `PASS` | 10 个归档/还原专项测试及 100 章性能 export/import 均通过；项目域闭包与排除表已审计。 |
| 14 | CrewAI 与 LangGraph 无遥测 | `PASS` | `test_telemetry_disabled.py` 通过；启动环境强制关闭 telemetry。 |
| 15 | Checkpointer 使用 workflow_checkpoints 表 | `PARTIAL` | 既有 Checkpointer 测试在全量 pytest 通过；未将其纳入 30 章 fixture 报告。 |
| 16 | Crew memory/knowledge 禁用，不能绕过 ContextPacket | `PARTIAL` | 既有架构/crew 约束测试在全量 pytest 通过；无独立 30 章验收。 |
| 17 | 字数在 chapter_word_tolerance 内 | `PARTIAL` | 既有创建参数和工作流测试通过；未建立 30 章逐章验收输出。 |

## 3. 自动化未覆盖、必须人工验收

1. ~~使用安装后的 release Tauri GUI 正常关闭主窗口，观察 sidecar 退出~~ → 已在 1.9 以真实安装态 GUI 与 `WM_CLOSE`/`CloseRequested` 完成，未使用 `Stop-Process`。~~剩余未验证的是不经窗口关闭的 `RunEvent::Exit` 路径~~ → 已在 1.10 以安装态 `PostThreadMessage(WM_QUIT)` 完成，日志确认走 `RunEvent::Exit` 且无 `CloseRequested`，sidecar 退出码 `0`、无残留。仍未实测的是**系统关机/注销**触发的退出（不可在本环境安全执行）与托盘退出（本应用无托盘）。
2. 基于至少 30 章真实/受控小说做人物性格、知识边界、事实连续性、命名、红线、伏笔、叙事线、PacingPlan 的逐章人工与规则联合验收。
3. 如需要评价真实模型文风、节奏、人物一致性或钩子吸引力，必须在用户自行配置 Provider 后另行记录；本轮未调用真实模型。
4. 还原点界面、导入文件选择/搬运流程与用户可见提示的桌面端交互验收。

## 4. 环境历史与后续验证

本节 4.1–4.5 保留首次诊断时的原始失败记录；这些记录反映的是当时 Cargo 被导向失效本地代理后的现象，**不再表示 crates.io 不可访问或当前 Cargo/Tauri 构建阻塞**。2026-08-18 的纠正、临时绕过和成功验证见 4.6。

### 4.1 `cargo test`

初始 `cargo test` 无 PATH 中的 cargo；使用本机已存在的 toolchain 直接运行后，Cargo 当时仍被导向 `127.0.0.1` 代理而失败（不是 crates.io 本身不可访问）：

```powershell
D:\Novel-OS-Desktop\.tooling\rustup\toolchains\stable-x86_64-pc-windows-msvc\bin\cargo.exe test --manifest-path .\frontend\src-tauri\Cargo.toml
```

原始关键错误：

```text
failed to get `serde` as a dependency
unable to update registry `crates-io`
download of config.json failed
Could not connect to server (index.crates.io:443 via 127.0.0.1)
```

离线重试也失败：本机 cargo index 中没有 `serde` 的可解析记录。

### 4.2 `cargo tauri build`

命令：

```powershell
npm --prefix frontend run tauri:build
```

前置 `npm run build` 成功；随后 Cargo 在当时同样经失效 `127.0.0.1` 代理、无法解析 `serde` 而失败。该历史尝试未生成 Tauri release bundle 或 NSIS installer；后续成功构建生成的真实产物见 4.6 与 1.8。

### 4.3 Rust production changes 的限制

本轮已修改 Rust sidecar shutdown、资源定位和 manifest hash 校验代码。首次尝试时因当时 Cargo 代理路径阻塞，尚无法完成 `cargo test` 或 compile；后续临时绕过代理后，Rust unit tests 与 Tauri release compile 已通过，详见 4.6。Python isolated sidecar 也已真实验证。

### 4.4 本轮 2026-08-18 Rust/Cargo/Tauri 实际诊断记录

本轮按指定顺序使用已有本机 toolchain 执行，未修改 Rust/业务代码：

```powershell
$env:PATH = "D:\Novel-OS-Desktop\.tooling\rustup\toolchains\stable-x86_64-pc-windows-msvc\bin;$env:PATH"
cargo --version
rustc --version
cargo fmt --version
cargo metadata --manifest-path frontend\src-tauri\Cargo.toml --no-deps --format-version 1
cargo test --manifest-path frontend\src-tauri\Cargo.toml
npm --prefix frontend run tauri:build
```

实际结果：

- `cargo --version`：`cargo 1.97.1 (c980f4866 2026-06-30)`。
- `rustc --version`：`rustc 1.97.1 (8bab26f4f 2026-07-14)`。
- `cargo fmt --version`：失败，`error: no such command: fmt`；当前 toolchain 未安装 `cargo-fmt/rustfmt`。
- `cargo metadata --no-deps`：成功输出 manifest 元数据，但 `resolve` 为 `null`；这只证明 manifest 可读，不证明锁定依赖可解析或可编译。
- `cargo test`：失败。原始关键片段为：

```text
Updating crates.io index
Could not connect to server (Failed to connect to index.crates.io port 443 via 127.0.0.1)
failed to get `serde` as a dependency
unable to update registry `crates-io`
download of config.json failed
```

- `npm --prefix frontend run tauri:build` 在未显式加入 toolchain PATH 时首先失败：`failed to run 'cargo metadata' ... program not found`。
- 重新显式加入已知 toolchain PATH 后，前置 `tsc --noEmit && vite build` 成功；随后 Tauri 仍在 Cargo 依赖阶段因同一 `crates.io`/`serde` 错误失败。未生成 release executable、NSIS installer 或 release bundle。

### 4.5 registry / mirror / offline cache 判定

已做只读诊断，未重复盲目重试网络：

- 项目根目录没有 `.cargo/config.toml`；用户 Cargo 目录 `C:\Users\Honglei\.cargo` 也没有可用 config/index/cache。项目内命中的 `.cargo/config.toml` 仅位于已缓存 crate 的源码目录，不是项目 Cargo 配置。
- 当前环境没有 `CARGO_HOME`、`CARGO_NET_OFFLINE`、`HTTP_PROXY`、`HTTPS_PROXY` 或 `ALL_PROXY`；只存在 `NO_PROXY`。WinHTTP 显示 `Direct access (no proxy server)`；当前用户 WinINET 为 `ProxyEnable=0`，虽保留 `ProxyServer=127.0.0.1:7890`，但该配置未启用。Cargo 实际错误仍明确显示其尝试经 `127.0.0.1` 连接 `index.crates.io:443`，本轮不据此猜测或修改代理配置。
- 项目提供的 `.tooling\cargo` 未被当前环境通过 `CARGO_HOME` 选用；在该目录下未找到可用 `serde` cache/index 记录。显式 `cargo test --offline --manifest-path frontend\src-tauri\Cargo.toml` 的原始结果为：

```text
error: no matching package named `serde` found
location searched: crates.io index
```

- `Cargo.lock` 虽记录 `serde 1.0.229`，但 lockfile 不能替代 registry index 与 crate source；未修改 lockfile。
- `cl`、`link`、`rc`、`makensis`、`signtool` 在当前 PATH 中均未找到；由于 Cargo 依赖解析在更早阶段失败，MSVC/Windows SDK/NSIS 的完整可用性尚未进入真实构建验证。
- sidecar 残留检查再次执行 `Get-Process novel-os-sidecar -ErrorAction SilentlyContinue`，无输出；未清理任何不满足双路径条件的进程。

因此本次**首次**诊断时的环境分类为 **ENVIRONMENT_BLOCKED / C + D**：本地 Cargo index/cache 不足以 offline 解析 `serde`，且当前没有可用的 crates.io registry 连接或已配置可用 mirror。`cargo-fmt` 另有独立工具链缺失；MSVC/Windows SDK/NSIS 仍需在依赖恢复后再验。

### 4.6 2026-08-18 Cargo 网络根因纠正与真实 Rust/Tauri 构建结果

后续只读诊断证明浏览器/PowerShell 可直连 `https://index.crates.io/config.json`（HTTP 200），Cargo 的 `127.0.0.1` 路由来自用户级 Git 配置，而不是 crates.io 不可访问：

```text
file:C:/Users/Honglei/.gitconfig
http.proxy  = http://127.0.0.1:7890
https.proxy = http://127.0.0.1:7890
```

本轮未修改 Git 全局代理、Windows 全局代理、注册表、项目 Cargo 配置或 `Cargo.lock`。通过命令级 `cargo "--config=http.proxy = ''" ...` 与当前 PowerShell 的 `CARGO_HTTP_PROXY=''` 暂时绕过该失效代理后，以下命令均已实际完成：

| 命令/产物 | 实际结果 | 状态 |
|---|---|---|
| `cargo fetch --locked --manifest-path frontend\src-tauri\Cargo.toml -vv`（临时禁用 Cargo 代理） | 成功下载锁定依赖，包括 `serde 1.0.229`、`tauri 2.11.5`、`sha2 0.10.9` | `PASS` |
| `cargo test --manifest-path frontend\src-tauri\Cargo.toml`（临时禁用 Cargo 代理） | `3 passed; 0 failed`；resource 定向测试扩展后为 `7 passed`，再补 BOM manifest 测试后为 `8 passed; 0 failed` | `PASS` |
| `npm --prefix frontend run tauri:build`（当前命令 `CARGO_HTTP_PROXY=''`） | 前端 production build、Rust release build、NSIS bundle 均成功 | `PASS` |
| release exe | `D:\Novel-OS-Desktop\frontend\src-tauri\target\release\novel-os-desktop.exe` | `PASS` |
| NSIS installer | `D:\Novel-OS-Desktop\frontend\src-tauri\target\release\bundle\nsis\Novel OS Desktop_0.1.0_x64-setup.exe` | `PASS` |
| `cargo fmt --check --manifest-path frontend\src-tauri\Cargo.toml` | 无法完成格式检查；当前 toolchain 未安装 `cargo-fmt/rustfmt`（`error: no such command: fmt`） | `BLOCKED`（工具缺失）→ **已解除，见 1.11** |

Cargo 网络问题已经解除为可按命令/会话临时绕过的配置问题。`rustfmt` 缺失原因随后定位为 `rustup` 代理未在 `PATH`、`RUSTUP_HOME`/`CARGO_HOME` 未指向 `.tooling`，且 toolchain 使用 `minimal` profile；已 `rustup component add rustfmt` 并取得 `cargo fmt --check` 退出码 `0`（详见 1.11）。

## 5. 未完成

1. ~~`cargo fmt --check` 尚无通过证据~~ → 已完成：`rustfmt 1.9.0-stable` 安装成功，格式化既有代码后 `cargo fmt --check` 退出码 `0`，`cargo test` `13 passed`，`tauri:build` 成功（见 1.11）；
2. `target\release\sidecar` 中的 bundled sidecar 与 manifest 已在 build-output 层核验并通过，使用该实际 release resource 目录的隔离 sidecar 专项已通过；用户确认后，修复 BOM 并重新打包的最终 NSIS installer 已在受控临时目录安装成功，安装态 sidecar 资源、GUI 启动与 CloseRequested 回收均已验证；
3. ~~仍未验证 `RunEvent::Exit` 的另一条退出路径~~ → 已完成：安装态 `WM_QUIT` 触发 `RunEvent::Exit`，日志确认无 `CloseRequested`，sidecar 退出码 `0`、无残留；另有 5 项 Rust 单测覆盖幂等、已退出进程回收、强制终止回收与锁污染（见 1.10）。剩余未实测：系统关机/注销触发的退出；
4. ~~Chroma 删除后重建验收未完成~~ → 已完成：24.3 第 11 项转为 `PASS`（见 1.12），边界是 embedding 为离线确定性桩、语义检索质量仍属规格 21.2 暂缓项。**24.3 的至少 30 章逐项 fixture 仍未建立**；
5. 真实模型质量和文学人工验收未完成。

## 6. 本轮实际修改文件

| 文件 | 目的 |
|---|---|
| [backend/main.py](../../backend/main.py) | 新增持 token 的 loopback `/internal/shutdown`，让 Uvicorn/FastAPI lifespan 能正常收口。 |
| [frontend/src-tauri/src/sidecar.rs](../../frontend/src-tauri/src/sidecar.rs) | 改为请求正常 shutdown、超时后 Windows 进程树回收；校验 bundle manifest 的文件名、字节数和 SHA-256；release resource dir 缺失时拒绝回退开发 venv；本轮补充 release resource directory 优先级、资源缺失、manifest 字节数/SHA-256 不匹配的定向单元测试，并兼容历史 UTF-8 BOM manifest（含对应测试）。 |
| [frontend/src-tauri/src/lib.rs](../../frontend/src-tauri/src/lib.rs) | release 通过 Tauri resource_dir 设定明确的 sidecar resource 路径。 |
| [frontend/src-tauri/Cargo.toml](../../frontend/src-tauri/Cargo.toml)、[Cargo.lock](../../frontend/src-tauri/Cargo.lock) | 声明/锁定 `sha2`，供 manifest SHA-256 验证使用；后续 Cargo 网络路径修正后已通过 Rust unit test 与 Tauri release build。 |
| [frontend/src-tauri/tauri.conf.json](../../frontend/src-tauri/tauri.conf.json) | 将 bundle resources 映射为稳定的 `sidecar/` 目标目录。 |
| [backend/tests/test_pyinstaller_sidecar_isolated.py](../../backend/tests/test_pyinstaller_sidecar_isolated.py) | 新增 PyInstaller 隔离启动与 cleanup 专项，覆盖正常、异常、超时、启动失败；本轮允许用 `NOVEL_OS_SIDECAR_ARTIFACT_DIR` 指向实际 Tauri release resource staging 目录，复用同一隔离验收机制验证 bundled artifact。 |
| [scripts/build-sidecar.ps1](../../scripts/build-sidecar.ps1) | 修复 manifest 写入编码：改用 `UTF8Encoding($false)`，不再输出 UTF-8 BOM，否则 release Rust 读取 manifest 会失败。 |
| [scripts/cleanup-phase11-isolated-sidecars.ps1](../../scripts/cleanup-phase11-isolated-sidecars.ps1) | 新增严格双路径匹配、二次核验后才终止的临时 sidecar 清理工具；PowerShell parser 验证通过。 |
| [backend/tests/test_project_archive.py](../../backend/tests/test_project_archive.py) | 新增 after_replace 失败时保护备份回退与临时文件清理测试。 |
| [backend/tests/test_project_archive_api.py](../../backend/tests/test_project_archive_api.py) | 新增 export/import/backup/verify/restore 及 app.state 服务重绑定的 API 测试。 |

### 6.1 2026-08-18 本轮（任务 A / B / C）新增与修改

| 文件 | 目的 |
|---|---|
| [frontend/src-tauri/src/sidecar.rs](../../frontend/src-tauri/src/sidecar.rs) | 新增 `ShutdownOutcome` 返回值与 `shutdown_sidecar_state()`，把回收语义从 `AppHandle` 解耦以便单测；新增 5 项 shutdown 单元测试（幂等、空状态、锁污染、已退出进程回收、强制终止回收）；`cargo fmt` 排版。**关闭流程、日志、超时与 `wait()` 顺序未改。** |
| [frontend/src-tauri/src/lib.rs](../../frontend/src-tauri/src/lib.rs) | `shutdown_sidecar()` 改为委派 `shutdown_sidecar_state()`；`CloseRequested` 与 `RunEvent::Exit` 各加一行退出路径日志，使两条路径在日志中可区分；`cargo fmt` 排版。 |
| [backend/services/vector_index.py](../../backend/services/vector_index.py) | **新增。** 落盘派生索引 adapter：真实 `chromadb.PersistentClient` 落在 `<data_dir>/indexes/chroma`，实现既有 `VectorIndexAdapter` 端口，另提供 `search()`/`count()`/`close()` 与 `delete_index_directory()`；`DeterministicHashEmbedding` 为离线确定性桩，`embedding` 必填无默认值；Chroma 遥测显式关闭。不访问 SQLite、不写 Canon。 |
| [backend/tests/test_phase11_vector_index_rebuild.py](../../backend/tests/test_phase11_vector_index_rebuild.py) | **新增。** 24.3 第 11 项专项 18 项：删目录后重建一致性与可检索、事实源逐行不变、重建期间无 Canon 写语句、队列不重复消费与失败可重试、adapter 端口签名与项目隔离。 |

本轮未新增迁移，未改动迁移 001–012，未修改 `pytest.ini`，未改动 `postcommit_service.py`，未删除或弱化任何断言与架构守卫。

## 7. 最终结论

**项目未完成，不可宣称交付。**

Cargo/Tauri 构建阻塞已解除。用户级 Git 全局 `http.proxy` 与 `https.proxy` 曾将 Cargo 导向不可用的 `http://127.0.0.1:7890`；未改动该全局配置，通过命令级/当前会话级临时禁用 Cargo 代理后，`cargo fetch --locked`、Rust unit tests 和 `npm --prefix frontend run tauri:build` 均已真实通过。`cargo fmt --check` 仍因当前 toolchain 未安装 `rustfmt` 而未完成，但不影响已经验证的 release 构建。

最终无 BOM sidecar 已重新构建，manifest 与实际文件名、字节数、SHA-256 一致；最终 NSIS installer 已安装到用户明确批准的 `D:\Novel-OS-Desktop\.tmp\phase11-installed-release` 临时目录，安装态 `sidecar/` 资源存在。安装态 GUI 成功启动真实 PyInstaller sidecar，使用受控 `phase11-gui-data`，只监听 `127.0.0.1`；向真实窗口发送 `WM_CLOSE` 触发 `CloseRequested` 后，令牌保护 shutdown 成功，sidecar 及其 Python server 子进程正常退出，关闭后无 `novel-os-sidecar.exe` 残留。验收目录和验证脚本已清理。首次旧 installer 的 BOM 缺陷已记录且不计为通过；修复后重新打包的最终 installer 才是本次通过证据。

仍未完成的独立规格项是 24.3 的至少 30 章逐项 fixture、Chroma 删除后索引重建、人物/知识边界/命名/章末钩子等人工或真实模型质量验收，以及 `RunEvent::Exit` 未经窗口关闭的独立退出路径。因此最终结论仍为：项目未完成，不可宣称交付。

### 7.1 2026-08-18 本轮（任务 A / B / C）后的结论

上一段列出的三项工程遗留已全部完成并留有证据：

1. `RunEvent::Exit` 独立退出路径 —— `PASS`（1.10）：安装态 `WM_QUIT` 触发，日志确认走 `RunEvent::Exit` 且无 `CloseRequested`，sidecar 退出码 `0`、无残留；另有 5 项 Rust 单测覆盖幂等与回收；
2. `rustfmt` 与 `cargo fmt --check` —— `PASS`（1.11）：`rustfmt 1.9.0-stable` 安装成功，格式化后复检退出码 `0`，改动仅排版；
3. 24.3 第 11 项 —— `PASS`（1.12）：真实 Chroma 落盘目录整体删除后可从 SQLite/`vector_outbox` 完整重建且条目可检回，事实源逐行未变，重建期间无 Canon 写语句。

本轮回归：`cargo test` `13 passed`；backend 全量 pytest `2275 passed, 4 skipped`（4 项 skip 是 `NOVEL_OS_RUN_PYINSTALLER_ISOLATED` 显式开关控制的 PyInstaller 隔离专项，单独以该开关运行为 `4 passed`）；`tauri:build` 成功并重新生成 release exe 与 NSIS installer。

**但最终结论不变：项目未完成，不可宣称交付。**

理由是 24.3 仍有 15 项不处于 `PASS`：第 1、7 项为 `MANUAL_REQUIRED`，第 2、3、9 项为 `NOT_RUN`，第 4、5、6、8、10、12、15、16、17 项为 `PARTIAL`。这些项的共同前置条件是**规格明确要求的「至少 30 章测试小说」受控 fixture 与真实模型下的文学质量人工验收**，本轮按边界未做、也不得以结构性测试或 Fake Provider 冒充。因此本轮出现的是三项工程遗留的真实完成证据，而非交付结论的改变。

---

## 8. 2026-08-18 收尾轮：fixture 消费、重复定义修复与第 9 项处置

本节只追加，不修改上文任何历史内容。上一轮停在「fixture 已建成但无任何测试消费它」，
本轮把它接入真实检测路径，并修掉 9 处同作用域重复定义。

### 8.1 受控 30 章 fixture 概况

| 项 | 值 |
|---|---|
| 位置 | [backend/tests/conftest_novel30.py](../../backend/tests/conftest_novel30.py)（672 行） |
| 为何 pytest 不收集它 | 文件名不匹配 `pytest.ini` 的 `python_files = test_*.py`，它是纯 fixture / 工厂模块，不含用例 |
| 章数 | 30 章，章号 1–30 连续，全部 `status = 'committed'` |
| 卷结构 | 3 卷：第一卷·黑风谷（1–10）、第二卷·青岚城（11–20）、第三卷·归墟（21–30） |
| Canon 资产 | 15 个全部 `status = 'canon'`：6 角色、1 物品、4 伏笔、3 叙事线、1 红线 |
| 事实基线 | 10 条 `fact_assertions` + 1 条 canon `TruthEvent`（第 12 章 DEATH） |
| 创作参数 | 目标 3000 字、容差 ±20% → 允许区间 [2400, 3600] |
| 字数异常章 | 第 7 章 `too_long`、第 13 章 `too_short`、第 22 章 `severely_short`；其余 27 章 `ok` |
| 写入路径 | 章节正文与事实经 `StateManager.commit_chapter()`，资产经 `StateManager.create_asset()`，无任何绕过 State Manager 的写路径 |
| 模型参与 | 无。正文由确定性模板拼装，不调用 Provider、embedding 或网络；`capability_bindings` 全程为空（已由 `test_fixture_db_has_no_capability_binding_at_all` 断言） |

**本轮新增消费方**：[backend/tests/test_phase11_novel30_acceptance.py](../../backend/tests/test_phase11_novel30_acceptance.py)，
64 项用例，`64 passed`。

### 8.2 EXPECTED_DEFECTS 11 个缺陷样本逐条核对结果

全部 11 项**按预期检出、类型正确、定位正确**，无一项需要修改 fixture 或降低断言。

| # | key | 项 | 章 | 预期结论 | 本轮实测 | 定位核对 |
|---|---|---|---|---|---|---|
| 1 | `dead_revived` | 2 | 18 | `dead_revived` | 检出，唯一冲突类型 | 冲突挂第 18 章；`entity_id` = 陆昭；断言值 `死亡` |
| 2 | `item_lost_but_used` | 2 | 19 | `item_lost_but_used` | 检出 | `entity_id` = 玄印；断言值 `已失去`、`valid_from_chapter = 14` |
| 3 | `character_in_two_places` | 2 | 20 | `character_in_two_places` | 检出 | `entity_id` = 林烬；已确认位置 `青岚城`，同时间点 20 指向归墟 |
| 4 | `knows_forbidden_info` | 3 | 17 | `knows_forbidden_info` | 检出 | 第 17 章；林烬；属性 `知识状态`；值 `未知` |
| 5 | `oath_or_redline_violated` | 8 | 25 | `oath_or_redline_violated` | 检出，`severity = blocker` | 属性 `誓约`；值 `不入归墟` |
| 6 | `overdue_foreshadow` | 4 | 8 | `due` | 出现在到期提醒且**排在首位** | `asset_id` = 黑焰印记；`expected_payoff_chapter = 8`；`state = planted` |
| 7 | `stalled_narrative_line` | 6 | 6 | `stalled` | 告警 | `asset_id` = 宗门清算；`last_active = 6`、阈值 5、停滞 24 章 |
| 8 | `alias_collision` | 9 | 11 | `collision` | 检出（本轮新实现的检测器） | `original = 沈老` → `normalized = 沈重楼`，两名各解析回对应 canon 资产 |
| 9 | `word_count_too_long` | 17 | 7 | `too_long` | 检出 | 取 `chapters.word_count`（StateManager 写入值），非测试重算 |
| 10 | `word_count_too_short` | 17 | 13 | `too_short` | 检出 | 同上 |
| 11 | `word_count_severely_short` | 17 | 22 | `severely_short` | 检出，且实测低于目标一半 | 同上 |

**9 个 CLEAN_SAMPLES 全部未被误报**：`legitimate_death`、`item_recovered_with_predicate`、
`location_move_different_time`、`info_learned_with_cause`、`paid_off_foreshadow`、
`abandoned_foreshadow`、`active_narrative_line`、`paused_narrative_line`、`distinct_characters`。
另有三条整体不误报断言：叙事线告警恰好只有 1 条、命名冲突恰好只有 1 处、
预期第 45 章回收的伏笔在第 30 章不被催。

`TestExpectedDefectCoverage` 是元测试：它从本文件 AST 读出实际存在的用例名，
断言 11 个缺陷样本与 9 个正确样本各自都有测试在核对，且覆盖表不指向已改名/已删除的用例。
没有它，将来删掉某条断言仍会全绿。

### 8.3 24.3 各检测能力的实际代码位置（调研结论）

| 项 | 能力 | 实现位置 |
|---|---|---|
| 2、3、8 | `dead_revived` / `item_lost_but_used` / `character_in_two_places` / `knows_forbidden_info` / `oath_or_redline_violated` | [backend/services/fact_validation_service.py](../../backend/services/fact_validation_service.py) `FactValidationService._detect_event`（入口 `persist_and_check`，与工作流节点同一入口） |
| 4、5 | 到期伏笔提醒；已回收/已放弃排除 | [backend/database/repositories.py](../../backend/database/repositories.py) `BibleRepository.list_due_foreshadows`，SQL 里 `state NOT IN ('paid_off','abandoned')` |
| 6 | 停滞叙事线告警 | [backend/services/narrative_line_service.py](../../backend/services/narrative_line_service.py) `NarrativeLineService.stalled_lines`；只告警 `state == 'active'` 且 `inactive > threshold` |
| 9 | Canon 命名冲突 | [backend/services/naming_consistency_service.py](../../backend/services/naming_consistency_service.py) `NamingConsistencyService.check_project`（**本轮新增**） |
| 10 | 未完成任务列举与续跑 | `JobRepository.list_unfinished`、`JobStore.resume_from_checkpoint`、`WorkflowExecutor.resume_from_checkpoint` |
| 12 | 未绑定模型阻断 | [backend/models/resolver.py](../../backend/models/resolver.py) `ModelNotBoundError`（第 4 级，无任何 fallback）、`get_readiness()`、`assert_ready_for()`、`list_agent_status()` |
| 15 | Checkpointer | [backend/workflows/checkpointer.py](../../backend/workflows/checkpointer.py) `NovelOSCheckpointer`，读写 `workflow_checkpoints` / `workflow_checkpoint_writes` |
| 16 | Crew 隔离 | `workflows/crews/` 三个 Crew 均显式传 `memory=False`、`knowledge=None`、`knowledge_sources=None`、`cache=False` |
| 17 | 字数判定 | [backend/services/project_service.py](../../backend/services/project_service.py) `build_word_count_report`；字数由 `state_manager.count_chinese_words` 在提交时写入 |

第 12 项本轮补读完 `resolver.py` 全文：`resolve()` 第 4 级直接 `raise ModelNotBoundError`，
模块内无任何默认模型常量与 `or fallback` 表达式；`_load_resolved_model` 对「配了但坏了」
抛 `ModelBindingBrokenError` 而**不回落**下一级（规格 3.2 禁止静默切换）。

### 8.4 9 处同作用域重复定义：清单、根因与处置

用 AST 扫描器（`.tmp` 下的临时脚本）在 backend 全库比对，9 处**全部 `ast=IDENTICAL`
且源码切片 sha256 相同**，即逐字节等价。Python 的后定义静默覆盖前定义，
所以当前生效的一直是后一份；两份等价时删除任一份，运行时行为完全不变。

| # | 位置 | 行 | 等价性 | 处置 | 影响 |
|---|---|---|---|---|---|
| 1 | `database/job_store.py` `JobStore.resume_from_checkpoint` | 269 / 305 | 逐字节相同 | 删后者 | 无行为变化，消除死代码 |
| 2 | `schemas/craft_reference.py` `DEFAULT_PAYOFF_INTERVAL_WORDS` | 101 / 111 | 相同（同为 2400） | 删后者 | 无 |
| 3 | `schemas/craft_reference.py` `DEFAULT_FORESHADOW_TYPICAL_SPAN` | 102 / 112 | 相同（同为 20） | 删后者 | 无 |
| 4 | `schemas/craft_reference.py` `CraftThresholdResolution` | 105 / 115 | 逐字节相同 | 删后者 | 无 |
| 5 | `schemas/writing.py` `RevisionPatch.edits` | 458 / 464 | 逐字节相同 | 删后者 | 无 |
| 6 | `services/job_execution.py` `JobPauseRequested` | 17 / 21 | 逐字节相同 | 删后者 | 无 |
| 7 | `tests/test_phase9_commit_api.py` `_commit` | 298 / 362 | **不等价** | 删后者，保留带断言的前者 | **恢复了被丢弃的 `assert response.status_code == 200`** |
| 8 | `tests/test_w24_gates.py` `test_b1a_missing_reader_pull_field` | 37 / 46 | 逐字节相同 | 删后者 | 被遮蔽的那份从不执行，删除后该用例真实执行 |
| 9 | `tests/test_phase9_postcommit.py` `_outline_updater`；`tests/test_w22b_jobs_api.py` `_CandidateState`；`tests/test_w26_interrupt_resume.py` `_Foreshadow` | 36/40；22/39；48/53 | 逐字节相同 | 各删后者 | 无 |

第 7 处是本轮最严重的一处，也是唯一语义不等价的一处：两份 `_commit` 只差一行——
后者少了 `assert response.status_code == 200`。它遮蔽前者后，
`TestExplicitPostcommitEndpoints` 下**全部 9 个用例都不再校验提交接口状态码**，而测试依然全绿。

**修复后重扫结果：`scanned 223 files, 0 duplicate scopes`。**

为防回归，把 [test_architecture_guards.py](../../backend/tests/test_architecture_guards.py) 里
原本只查白名单的 `test_source_definitions_are_unique` 补成全库扫描：
新增 `test_no_duplicate_definitions_anywhere`（含 `tests/` 自身）与
`test_duplicate_definition_guard_detects_violation`（守卫自检）。
守卫排除 `@overload` 与 `@property` / `@x.setter` 这类合法同名，避免误报。
原来的白名单守卫保留未动。

### 8.5 断言恢复后是否暴露真实失败

**没有暴露新失败。**

- 修复前基线：`tests/test_phase9_commit_api.py` `26 passed`；
- 恢复 `assert response.status_code == 200` 后：`26 passed`。

即提交接口本来就返回 200，缺陷在于此前**没有任何用例真正校验它**。
这是一处「测试可信性缺陷」而非「接口功能缺陷」：修复的价值是这条断言从此真实生效，
将来接口返回 4xx/5xx 会被立刻发现。此结论以修复前后两次真实运行为证据，不做推断。

### 8.6 第 9 项「命名统一，无同人异名」最终处置

**处置：按规格边界拆成两半——Canon 注册层实现确定性检测器（本轮完成并验证），
正文层称呼归一仍依赖真实模型（标记 `MANUAL_REQUIRED`）。第 9 项整体状态 `PARTIAL`。**

规格依据：

1. **规格 7.3 审校组表格**把「命名归一化 Agent」定义为模型 Agent，职责「检测人名地名术语不一致」，
   产出「归一化建议」，能力槽位 `extraction_structured`；
   `docs/spec-addendum-writing-quality.md` 第 3 章把它列在**确定性档**（temperature 0.1）。
   → 判断某处「沈老」在正文里是否指「沈重楼」需要语义判断，属该 Agent 职责，本轮不实现、不冒充。
2. **规格 24.3 第 9 项**要验的是「命名统一，无同人异名」这一**语料性质**。
   其中「同一实体在 Canon 里被登记成两套名字」完全不需要模型，判据就在结构化字段里：
   - `schemas/bible.py` `CharacterPayload.aliases` 字段注释：「命名归一化 Agent（规格 7.3）用它检测同人异名」；
   - `TermPayload.canonical_form` / `variants` 注释：「用它检测同一概念的不一致写法」；
   - `repositories.py` `BibleRepository.find_by_name` 注释：这个判断用于「避免同一个角色被建两次」。
   → 规格自己就把这些字段设计成了确定性判据，因此这一半不该等模型来发现。

本轮实现 [backend/services/naming_consistency_service.py](../../backend/services/naming_consistency_service.py)：

- 复用既有 `NamingReport` / `NamingFix`，**未新建平行结构**；
- 只读：构造参数只有 `BibleRepository`，没有任何写入口——命名冲突的修复涉及资产合并与改名，
  必须经 State Manager 并由用户确认（最高原则 11），检测器不得静默修复；
- 不是 Agent，不持有 `Database` / `Repository` / `Store` 以外的写能力，未新增第四个 Crew；
- 三类确定性判据：`alias_shadows_primary_name`（别名遮蔽他人正名，即同人异名）、
  `ambiguous_alias`（同一别名被多个资产声明）、`duplicate_primary_name`（同类型正名相同）；
- 覆盖类型：`character` / `location` / `faction` / `item` / `term`；默认只看 `canon` + `plan`
  （`candidate` 未经确认，同名不算缺陷）；
- 输出确定性：结果按 `(original, normalized)` 去重排序，同一份数据两次调用逐字节相同。

验证（两侧都覆盖）：检出 fixture 的 `沈老` → `沈重楼` 并解析回两个真实 canon 资产；
`云绮` / `裴渊` 及其别名不被误报；15 个资产里恰好 1 处冲突；
另建两个独立对照项目分别验证「命名本就统一时报通过」与「同类型重名被检出」——
对照项目的资产同样只经 `StateManager.create_asset` 写入。

**未做的那一半（诚实边界）**：正文里的称呼不一致检测与改写建议、
`naming_normalizer` Agent 的接线、以及把本服务挂到 API / 工作流节点。
前者需真实模型，后两者本轮未在任务范围内。因此第 9 项**不能记为 `PASS`**。

### 8.7 24.3 十七项完整状态表（标明本轮变化）

| 项 | 内容 | 上一轮 | 本轮 | 变化 | 证据 |
|---|---|---|---|---|---|
| 1 | 人物设定前后一致，无性格漂移 | `MANUAL_REQUIRED` | `MANUAL_REQUIRED` | — | 结构部分已覆盖（6 个角色 canon 唯一、`vital_status` 自洽、`exit_chapter` 晚于首次出场）；性格漂移需人工通读真实模型产出的多章正文 |
| 2 | 没有死人复活、物品复用、角色同时在两地 | `NOT_RUN` | **`PASS`** | ↑ | 三类各检出且定位正确，三个正确样本均不误报（8.2 第 1–3、CLEAN 1–3 条） |
| 3 | 角色不知道不该知道的信息 | `NOT_RUN` | **`PASS`** | ↑ | 无因果来源的知晓被检出并定位到「知识状态=未知」；带上游因果的知晓不误报 |
| 4 | 伏笔有记录，到期有提醒 | `PARTIAL` | **`PASS`** | ↑ | 4 个伏笔均有 `planted_chapter` / `state`；逾期的黑焰印记出现在提醒且排首位；第 45 章回收的不被提前催 |
| 5 | 已回收伏笔不再被当作未回收 | `PARTIAL` | **`PASS`** | ↑ | `paid_off`（断剑之约）与 `abandoned`（旧城谣言）均不出现在到期提醒 |
| 6 | 叙事线状态正确，停滞线能告警 | `PARTIAL` | **`PASS`** | ↑ | 停滞线告警且停滞跨度 24 章正确；active/paused 不告警；告警恰好 1 条；三条线 state 与声明一致 |
| 7 | 章末钩子与 PacingPlan | `MANUAL_REQUIRED` | `MANUAL_REQUIRED` | — | 结构部分已覆盖（`ReaderPull` 六字段必填、缺 `reader_pull` 的蓝图被拒、`PacingPlan` 能承载张力曲线与 `HookAssessment`）；钩子实际吸引力与节奏体感需人工 |
| 8 | 红线从未被违反 | `PARTIAL` | `PARTIAL` | 部分推进 | **已 PASS 的半**：事实断言层背誓/红线冲突被检出且为 `blocker`，已提交的 30 章 canon 事件里此类冲突为 0，红线资产为 canon 且带 statement。**未做的半**：红线正文语义判定（「不得在第 50 章前说出主角血脉」）需 `redline_checker` 真实模型 |
| 9 | 命名统一，无同人异名 | `NOT_RUN` | `PARTIAL` | ↑ 部分推进 | 见 8.6。Canon 注册层确定性检测已实现并两侧验证；正文层称呼归一需真实模型 |
| 10 | 崩溃重启后续跑未完成任务 | `PARTIAL` | `PARTIAL` | 部分推进 | **已 PASS 的半**：对同一 db 文件重开全新连接后，`list_unfinished()` 列出该任务、检查点带 `completed_nodes` 可恢复、`failed` 拒绝普通 transition 而只能经 `resume_from_checkpoint` 重开、对 running 任务续跑幂等。**未做的半**：真实 GUI 崩溃后完整工作流续跑需真实模型 |
| 11 | 删除 Chroma 后重建索引 | `PASS` | `PASS` | — | 本轮复跑 `test_phase11_vector_index_rebuild.py` 通过（含在 41 passed 中） |
| 12 | 未绑定模型正确阻断 | `PARTIAL` | `PARTIAL` | 部分推进 | **已 PASS 的半**：`resolve()` 抛 `ModelNotBoundError` 且不返回任何默认模型、错误文案为中文且含处置指引、`get_readiness()` 不抛异常并列出 7 个必需槽位与被阻断功能、`assert_ready_for()` 任务前拦下、`list_agent_status()` 逐个报错不整页失败。**未做的半**：前端置灰的手工 UI 流程 |
| 13 | 导出导入后数据完整 | `PASS` | `PASS` | — | 本轮复跑归档/还原专项通过 |
| 14 | CrewAI 与 LangGraph 无遥测 | `PASS` | `PASS` | — | 本轮复跑 `test_telemetry_disabled.py` 通过 |
| 15 | Checkpointer 使用 workflow_checkpoints 表 | `PARTIAL` | **`PASS`** | ↑ | 检查点行真实落在 `workflow_checkpoints`，writes 落在 `workflow_checkpoint_writes`，`job_id` 非空；langgraph 默认表 `checkpoints` / `checkpoint_writes` / `checkpoint_blobs` 均不存在 |
| 16 | Crew memory/knowledge 禁用，不能绕过 ContextPacket | `PARTIAL` | **`PASS`** | ↑ | AST 检查三个 Crew 的 `Crew(...)` 实参：`memory=False`、`knowledge=None`、`knowledge_sources=None`、`cache=False` 均为**显式传入**（不依赖默认值）；无第四个 Crew；`agents/` 下无任何模块导入 `database.*` 或 `sqlite3` |
| 17 | 字数在 chapter_word_tolerance 内 | `PARTIAL` | **`PASS`** | ↑ | 逐章核对 30 章 `chapters.word_count`（StateManager 写入值）判定与声明完全一致；27 章落在 [2400, 3600]；3 个异常章分别为 `too_long` / `too_short` / `severely_short`，其中严重超短确实低于目标一半 |

**汇总：`PASS` 11 项（2、3、4、5、6、11、13、14、15、16、17），
`PARTIAL` 4 项（8、9、10、12），`MANUAL_REQUIRED` 2 项（1、7）。无 `BLOCKED`、无 `NOT_RUN`。**

### 8.8 结构性通过 与 真实模型文学质量未验证 的分界

本轮所有 `PASS` 都是**结构性与事实一致性**结论，语料由确定性模板拼装，
全程 `capability_bindings` 为空、未调用任何 Provider / embedding / 网络。
**本轮没有任何一条结论涉及真实模型的文学质量**，也未用 Fake Provider 或确定性桩
冒充文学质量通过。

仍需真实模型与人工验收的具体项目：

1. 24.3 第 1 项：性格漂移——需真实模型产出多章正文后人工通读；
2. 24.3 第 7 项：章末钩子的实际吸引力、张力曲线的阅读体感；
3. 24.3 第 8 项的正文语义半：`redline_checker` 判定正文是否违反「不得提前暴露血脉」；
4. 24.3 第 9 项的正文语义半：`naming_normalizer` 检测正文中的称呼不一致并给出改写建议；
5. 24.3 第 10 项的端到端半：真实 GUI 崩溃后完整章节生成工作流续跑；
6. 24.3 第 12 项的 UI 半：未绑定模型时前端按钮置灰的手工验收；
7. 语义检索质量（embedding 仍为离线确定性桩，属规格 21.2 暂缓项）。

### 8.9 本轮实际执行的命令与结果

| 命令 | 结果 |
|---|---|
| `pytest tests/test_phase9_commit_api.py`（修复前基线） | `26 passed` |
| `pytest tests/test_phase9_commit_api.py`（恢复断言后） | `26 passed`，未暴露新失败 |
| `pytest tests/test_w24_gates.py` | `14 passed` |
| AST 全库重复定义扫描（修复前） | `scanned 221 files, 9 duplicate scopes`，9 处全部 `IDENTICAL` |
| AST 全库重复定义扫描（修复后） | `scanned 221 files, 0 duplicate scopes` |
| `pytest test_w24_gates + test_phase9_commit_api + test_phase9_postcommit + test_w22b_jobs_api + test_w26_interrupt_resume + test_architecture_guards` | `134 passed` |
| `pytest tests/test_architecture_guards.py -k "duplicate or unique"` | `3 passed`（含新增全库守卫与守卫自检） |
| `pytest tests/test_phase11_novel30_acceptance.py` | `64 passed`，无警告 |
| AST 全库重复定义扫描（含本轮新增 2 个文件） | `scanned 223 files, 0 duplicate scopes` |
| `pytest` 守卫/checkpointer/executor/中断恢复/遥测/resolver/迁移 8 个文件 | `249 passed` |
| `pytest tests/test_phase11_vector_index_rebuild.py + test_project_archive*.py + test_telemetry_disabled.py` | `41 passed` |
| **backend 全量 `pytest`** | **`2341 passed, 4 skipped`（133.76s）** |

4 项 skip 全在 `tests/test_pyinstaller_sidecar_isolated.py`，原因是
「PyInstaller 隔离 sidecar 验收只在显式构建产物后运行」，由显式开关控制，属既有状态，
本轮未改动该文件，也不计入任何 24.3 项的通过证据。

未运行前端 `test` / `typecheck` 与 `cargo` / `tauri:build`：本轮改动全部在 backend Python，
未触碰 `frontend/` 与 `src-tauri/` 任何文件，亦未涉及前端门禁项。

### 8.10 本轮新增/修改文件

| 文件 | 目的 |
|---|---|
| [backend/tests/test_phase11_novel30_acceptance.py](../../backend/tests/test_phase11_novel30_acceptance.py) | **新增。** 消费 30 章 fixture 的 24.3 验收，64 项用例：逐条核对 11 个缺陷样本与 9 个正确样本，覆盖第 2、3、4、5、6、8、9、10、12、15、16、17 项；第 1、7 项只验结构并显式标注 `MANUAL_REQUIRED`；含防止样本被悄悄漏掉的元测试。 |
| [backend/services/naming_consistency_service.py](../../backend/services/naming_consistency_service.py) | **新增。** Canon 注册层确定性命名一致性检测；复用 `NamingReport` / `NamingFix`；只读、无模型、无写入口；模块文档写明它覆盖规格哪一半、不覆盖哪一半。 |
| [backend/tests/test_architecture_guards.py](../../backend/tests/test_architecture_guards.py) | 新增全库同作用域重复定义守卫与守卫自检（排除 `@overload`、property setter）。原白名单守卫保留未改。 |
| [backend/tests/test_phase9_commit_api.py](../../backend/tests/test_phase9_commit_api.py) | 删除遮蔽的第二份 `_commit`，**恢复 `assert response.status_code == 200`**。 |
| [backend/tests/test_w24_gates.py](../../backend/tests/test_w24_gates.py) | 删除逐字节重复的 `test_b1a_missing_reader_pull_field`。 |
| [backend/database/job_store.py](../../backend/database/job_store.py) | 删除重复的 `JobStore.resume_from_checkpoint`（等价，行为不变）。 |
| [backend/schemas/craft_reference.py](../../backend/schemas/craft_reference.py) | 删除重复的 `CraftThresholdResolution` 与两个重复常量。 |
| [backend/schemas/writing.py](../../backend/schemas/writing.py) | 删除重复的 `RevisionPatch.edits`。 |
| [backend/services/job_execution.py](../../backend/services/job_execution.py) | 删除重复的 `JobPauseRequested`。 |
| [backend/tests/test_phase9_postcommit.py](../../backend/tests/test_phase9_postcommit.py)、[test_w22b_jobs_api.py](../../backend/tests/test_w22b_jobs_api.py)、[test_w26_interrupt_resume.py](../../backend/tests/test_w26_interrupt_resume.py) | 各删除一处逐字节重复的辅助定义。 |

本轮未新增迁移，未改动迁移 001–012，未修改 `pytest.ini`，未删除或弱化任何断言、
未删除任何架构守卫、未添加白名单、未跳过任何测试，未新增第四个 Crew，
未让 Agent 持有 `database.*`，Canon 与章节数据仍只经 StateManager 写入。

### 8.11 本轮最终结论

**项目未完成，不可宣称交付。**

24.3 仍有 6 项不处于 `PASS`：第 8、9、10、12 项为 `PARTIAL`，第 1、7 项为 `MANUAL_REQUIRED`。
其中第 1、7 项以及第 8、9 项的正文语义半，本质上必须由真实模型产出正文后人工验收，
不能由确定性 fixture 证明。按既定判定规则——只要仍有任何 24.3 项目不处于 `PASS`，
或仍存在必须人工验收的文学质量项，结论即为未完成——本轮结论为上述结论。

本轮的真实进展是：11 项从 `NOT_RUN` / `PARTIAL` 转为有逐条证据的 `PASS`，
另有 4 项取得可界定的部分推进，并修掉了一处会让整个测试类丧失状态码校验能力的
测试可信性缺陷。这些是证据的增加，不是交付结论的改变。

---

## 9. Phase 11 收尾复测与第 10、12 项结论（2026-08-18）

### 9.1 Executor 修复后的 backend 全量回归

在 executor 的 `resume_from_checkpoint` 终态守卫前置修复之后，本轮首先运行一次
backend 全量 pytest，随后在本轮新增章节 readiness 门禁后再次运行最终全量。最终命令为：

```text
cd D:\Novel-OS-Desktop\backend
python -m pytest

2359 passed, 4 skipped, 170 warnings in 149.75s (0:02:29)
EXITCODE=0
```

该结果是真实运行结果，不含预估值。4 个 skip 全部来自
`tests/test_pyinstaller_sidecar_isolated.py`，四个原因均为“PyInstaller 隔离 sidecar
验收只在显式构建产物后运行”；它们不计入通过证据。executor 修复没有造成既有测试回归。

本轮前端最终验证为：

```text
npm --prefix frontend test
Test Files 17 passed (17), Tests 60 passed (60), EXIT=0

npm --prefix frontend run typecheck
EXIT=0
```

章节 API 专项在门禁修复后为 `16 passed`。本轮没有运行 dev server、Tauri dev、真实
Provider、真实模型或外部 AI 请求。

### 9.2 第 10 项：崩溃重启后续跑

第 10 项新增的 `backend/tests/test_phase11_crash_resume.py` 本轮前已有真实
`16 passed` 证据，覆盖两种不同中断方式：

- `BaseException` 穿透执行器，终态字段不写入，jobs 行保持 `running`，检查点只到崩溃前。
- 子进程执行到指定节点后用 `taskkill /F` 强杀，重启数据库后 WAL 恢复，`integrity_check`
  为 `ok`，外键无违规。
- 检查点粒度是每个节点；续跑从最后成功的节点继续，`build_context.calls == 0`，
  崩溃节点恰好补跑 1 次，人工批准后到达 `completed`，没有重复完成节点或重复产出。
- `completed` 与 `cancelled` 终态在跑图前拒绝续跑；`failed` 仍按规格允许续跑。

此前的真实漏洞是：`resume_from_checkpoint` 只有在 `failed`、`paused`、
`awaiting_user` 时才调用带终态守卫的 `JobStore.resume_from_checkpoint`，其他状态直接
进入 `_invoke`。实测一个 `cancelled` 且只有 4 个已完成节点的任务会把剩余 11 个节点跑完，
`prose_writer` 被调用 1 次，生产环境会真实消耗 token 并可能写 Findings/Canon 提案；jobs
行仍停在 `cancelled`，最后收尾时抛 `InvalidJobTransitionError`，API 返回 409，误导调用方
以为空操作。该路径可由 `POST /api/jobs/{id}/resume-from-checkpoint` 触发。根因修复是
在加载检查点和跑图之前先检查 `completed` / `cancelled`，抛 `JobTerminalError`，复用 jobs
路由的 409 映射。既有测试未发现它，是因为 completed 测试任务的 `completed_nodes` 已满，
误续跑时所有节点都被跳过。

第 10 项最终状态：**PASS**。依据是专项 16 passed、最终 backend 全量
`2359 passed, 4 skipped`，以及 API 层终态拒绝与未完成任务发现测试。安装态 GUI 强杀仍是
单独的人工验收项，不伪称为自动化通过。

### 9.3 第 12 项后端：未绑定模型的入口阻断

本轮先用真实 lifespan 的 `TestClient` 复测，确认 `app.state.job_executor`、job store 和
事件总线均已初始化。此前一次“job 一直 pending”的探针结果因 executor 为 `None` 被判为
无效，未作为证据。另一次探针发现请求中只传 `instruction` 时，工作流先在
`update_outline` 因缺少 `objective` 触发 Pydantic 错误；这也不是模型解析证据。

依据规格第 3.4、8.1、18.5 和 24.3 第 12 项，未绑定必需槽位必须在任务开始前阻断，不能
先创建 Job 再异步失败。实现修复如下：

- `ChapterOperationsService` 新增窄 `ChapterReadinessGate` Protocol 和完整章节生成
  所需的 14 个 Agent ID，覆盖大纲导演、Planning Crew 六成员、正文写手、三视角审校、
  连续性/红线检查与修订；可选 `ai_style_detector` 不纳入强制门槛。
- 仅 `generate_chapter()` 在章节/项目归属校验后、`JobStore.create()` 之前调用
  `ModelResolver.assert_ready_for()`。解析异常转换为已有
  `ChapterOperationUnavailableError`，由章节路由返回中文 HTTP 503。
- 绑定失败时不创建 Job、不转 `running`、不提交 executor；blueprint、review、revise
  和 selection 本轮按用户确定的范围保持原有行为。
- 生产装配复用 main composition root 中已经创建的 `ModelResolver`，没有创建第二个
  resolver，也没有构造 Provider 或发出网络请求。

`tests/test_chapters_api.py` 新增的真实 API 合同测试验证：零绑定时响应为 503，detail 含
“尚未绑定模型”和“模型设置”，jobs 行数量不增加，RecordingExecutor 无调用；就绪 gate
收到完整稳定的 Agent 集合，既有非目标操作仍保持 202。章节专项最终为 `16 passed`。
因此后端不再是“202 后异步失败”，而是入口同步阻断。

### 9.4 第 12 项前端门禁

前端已有 `useReadiness`，Studio 的发送按钮和 Phase8 StyleProfile 的
`setting_structuring` 门禁已存在并保留。真实缺口是 `ChapterWizard` 步骤 2 的“生成
Blueprint”直接调用 `generateBlueprint`，没有检查 readiness 或云端传输同意。
本轮在该按钮和函数上复用现有 `blocked` 逻辑：未就绪/未同意时按钮禁用、显示中文可操作
提示、点击不发请求；绑定且同意后恢复可用。

`ChapterWizard.test.tsx` 新增了未绑定无请求、中文提示、绑定后恢复并恰好调用一次的断言。
前端完整验证为 17 个测试文件、60 个测试全部通过，TypeScript typecheck 通过。Studio
与 Phase8 的既有门禁测试也随全量前端测试通过。

第 12 项最终状态：**PASS**。依据是后端同步门禁的零副作用 API 测试、前端生成动作门禁
测试与全量测试结果。真实模型质量和安装态视觉观感不在该自动化结论内，仍按人工项目单独
记录。

### 9.5 上一轮假线索更正

上一轮“202 响应体中 `job_type` 与 `status` 重复出现”的线索不成立。Python 字典不会有
重复键；同批管道输出还含有 `~~~~~~>` 等明显垃圾字符，说明是 PowerShell 管道破坏输出，
不是响应模型缺陷。本轮探针改为把结构化结果写入 JSON 文件，再用读取工具查看，并用
`response.json()` 的键集合验证，没有继续追踪该假缺陷。

### 9.6 24.3 十七项最终状态表

| 项 | 内容 | 本轮最终状态 | 依据 |
|---|---|---|---|
| 1 | 人物设定前后一致，无性格漂移 | `MANUAL_REQUIRED` | 需真实模型多章正文人工通读 |
| 2 | 无死人复活、物品复用、角色同时在两地 | `PASS` | 30 章 fixture 逐条检出 |
| 3 | 角色不知道不该知道的信息 | `PASS` | 30 章 fixture 逐条检出 |
| 4 | 伏笔有记录，到期有提醒 | `PASS` | 结构化 fixture 验证 |
| 5 | 已回收伏笔不再判未回收 | `PASS` | 结构化 fixture 验证 |
| 6 | 叙事线状态正确，停滞线告警 | `PASS` | 结构化 fixture 验证 |
| 7 | 章末钩子与 PacingPlan | `MANUAL_REQUIRED` | 需真实正文人工判断吸引力与节奏体感 |
| 8 | 红线从未被违反 | `PARTIAL` | 事实断言层通过，正文语义仍需真实模型 |
| 9 | 命名统一，无同人异名 | `PARTIAL` | Canon 注册层通过，正文称呼仍需真实模型 |
| 10 | 崩溃重启后续跑未完成任务 | `PASS` | 16 passed、最终全量通过，含终态不误续跑 |
| 11 | 删除 Chroma 后重建索引 | `PASS` | 专项测试通过 |
| 12 | 未绑定模型正确阻断 | `PASS` | 后端 503 零副作用 + 前端 60 tests |
| 13 | 导出导入后数据完整 | `PASS` | 归档/还原专项通过 |
| 14 | CrewAI 与 LangGraph 无遥测 | `PASS` | 遥测守卫通过 |
| 15 | Checkpointer 用 workflow_checkpoints | `PASS` | 行落表验证 |
| 16 | Crew memory/knowledge 禁用 | `PASS` | AST 验证三个 Crew |
| 17 | 字数在 tolerance 内 | `PASS` | 30 章逐章核对 |

汇总：`PASS` 13、`PARTIAL` 2（8、9）、`MANUAL_REQUIRED` 2（1、7）。

### 9.7 本轮新增/修改文件

- `backend/services/chapter_operations_service.py`：章节正文生成入口的同步 readiness gate。
- `backend/main.py`：复用 ModelResolver 注入章节服务。
- `backend/tests/test_chapters_api.py`：完整 Agent 集合、503、零 Job/零 executor 调用测试。
- `frontend/src/features/wizard/ChapterWizard.tsx`：Blueprint 生成动作接入 readiness/consent 门禁。
- `frontend/src/features/wizard/ChapterWizard.test.tsx`：Blueprint 阻断、中文提示、无请求、恢复可用测试。

本轮仍未新增迁移、未修改 pytest.ini、未启动真实 Provider 或外部 AI 请求；未访问
`D:\Novel-OS-Desktop-Data\novel_os.db`。

### 9.8 本轮结论

**项目未完成，不可宣称交付。**
第 10、12 项已达到 PASS，但第 1、7 仍需人工文学质量验收，第 8、9 仍有正文语义部分
未验证。按规则只要任何 24.3 项不处于 PASS，就不能宣称项目完成。

## 10. 2026-08-18 最终人工验收准备轮

本节只追加，不修改第 1–9 节的任何历史记录。本轮未调用真实模型、未配置真实
Provider、未发出任何外部 AI 请求，未访问 `D:\Novel-OS-Desktop-Data\novel_os.db`。

### 10.1 本轮实际执行范围

计划中的安装态 GUI 崩溃续跑验证在**第 3 步（用确定性 Fake Provider 创建会写入
checkpoint 的未完成任务）之前被判定为不可安全执行**，因此未安装 NSIS 包、未创建
`D:\Novel-OS-Desktop\.tmp\phase11-final-manual`。判定依据见 10.3。

已完成：最终产物核验（10.2）、Fake Provider 入口可达性调研（10.3）、第 12 项视觉
人工验收清单（10.4）、隔离与残留核验（10.5）。

### 10.2 最终 release 产物核验

两个产物均存在，构建时间一致（2026-08-18 17:15:57），与 4.6 记录的成功
`cargo tauri build` 属同一次产出：

| 产物 | 路径 | 大小 | SHA-256 |
|---|---|---|---|
| release exe | `frontend/src-tauri/target/release/novel-os-desktop.exe` | 6,233,088 B（5.94 MB） | `D3B86123267CFBFAE2A3E5692AC46B5785C9DE8B16FFB296F1A61A70BD6BDF7F` |
| NSIS installer | `frontend/src-tauri/target/release/bundle/nsis/Novel OS Desktop_0.1.0_x64-setup.exe` | 74,745,311 B（71.28 MB） | `79FC15637FA3FB0936BF6A9F095ACE30E9C500E5027460F55B51FC7B147FA1B3` |

哈希由 `Get-FileHash -Algorithm SHA256` 实测，供人工验收时校验安装包一致性。

### 10.3 安装态 GUI 第 10 项续跑：`MANUAL_REQUIRED` 判定与证据链

结论：**当前桌面端不存在可安全触发的 Fake Provider 端到端入口**，第 10 项的安装态
GUI 续跑子项标记为 `MANUAL_REQUIRED`，不伪造成功、不使用真实模型。

实测证据（均为读码与解释器实测，未启动 GUI）：

1. `ProviderType` 枚举成员实测为 `anthropic`、`deepseek`、`openai`、
   `openai_compatible`、`local`、`custom`，**不含 `fake`**；`ProviderType('fake')`
   抛 `ValueError`。`schemas/model_config.py` 有 4 处 `provider_type: ProviderType`
   字段，因此任何带 `provider_type="fake"` 的 API 请求在 Pydantic 层即被 422 拒绝。
2. `IMPLEMENTED_PROVIDER_TYPES` 实测为上述 4 个真实类型；
   `providers/registry.py` 的 `_instantiate()` 只有 Anthropic 与 OpenAI 家族两个
   分支，**没有 fake 分支**，源码中 `fake` 仅出现在注释与文档字符串里。
3. `providers/fake.py` 自身的文档字符串写明「这个类不进生产路径……fake 只能由
   测试显式构造，不能被 UI 选中」。全仓检索确认 `FakeProvider` 的导入方只有
   `backend/tests/` 下的测试与 `.claude/plan-w24.md`，生产代码零引用。
4. `backend/main.py` 注册的 17 个路由全部为生产路由，**没有测试专用或调试路由**；
   生产 composition root 把 `ChapterOperationsService` 的
   `generation_readiness_gate` 注入为真实 `ModelResolver`（`main.py:306`），
   `generate_chapter()` 在建 Job 前对 14 个必需 Agent 调
   `assert_ready_for()`。
5. 后端生产代码可用的环境变量只有 `NOVEL_OS_DATA_DIR`（数据目录隔离）、
   `NOVEL_OS_RESOURCE_DIR`、`NOVEL_OS_PROJECT_ROOT` 与 telemetry 关闭项，
   **没有任何环境变量能把 Provider 切成 fake 实现**。

推论：要在安装态 GUI 里跑出一个写入 checkpoint 的真实 Job，必须先配置真实类型
Provider 并提供可用 API Key、完成必需槽位绑定，这与本轮「不使用真实 API Key、
真实 Provider、真实模型或外部 AI 请求」的硬约束直接冲突。唯一技术绕道是自建
localhost HTTP stub 并用 `openai_compatible` 指向它、同时向隔离库注入 Provider、
密钥密文与槽位绑定；那是**新造测试脚手架**而非「已有受控测试入口」，验证到的也是
「安装态 + 自造 stub」而非真实安装态链路，故本轮不做。

已通过的后端证据按要求保留，不因本子项而降级：第 10 项后端自动化
`test_phase11_crash_resume.py` **16 passed**，覆盖子进程 `taskkill /F` 强杀、WAL
恢复、`integrity_check = ok`、外键无违规、`build_context.calls == 0`、崩溃节点恰好
补跑 1 次、到达 `completed`、`completed`/`cancelled` 终态拒绝续跑；后端全量
**2359 passed, 4 skipped**。详见 9.2。

### 10.4 第 12 项视觉人工验收清单（待用户实际查看）

本轮未启动 dev server、未启动 Tauri dev，符合要求。以下 6 项需在安装态 GUI 中由
人工肉眼确认，自动化结果不替代视觉 PASS。

代码侧现状（供人工对照，`frontend/src/features/wizard/ChapterWizard.tsx:44-46`）：
未就绪时 `blocked` 文案为 `生成前需绑定必需槽位：{未绑定槽位列表}`，readiness 未读取
时占位为 `未读取`；已就绪但未同意云端传输时文案为 `请先在设置中同意云端传输告知。`。
「生成 Blueprint」按钮 `disabled={Boolean(blocked)}`、`title={blocked}`
（`ChapterWizard.tsx:95`），`createBlueprint()` 首行在 `blocked` 时 `setNotice` 后
直接 return，不调用 `generateBlueprint`（`ChapterWizard.tsx:57-64`）。

| # | 人工需查看的界面与判据 | 结果 |
|---|---|---|
| 1 | 未绑定模型状态下进入 ChapterWizard 步骤 2，界面正常渲染不崩溃 | 待人工 |
| 2 | 「生成 Blueprint」按钮确为置灰 disabled，非仅视觉变淡但可点 | 待人工 |
| 3 | 中文提示明确说明模型未绑定并列出缺失槽位名（悬停 title 与提示区） | 待人工 |
| 4 | 点击 disabled 按钮不产生任何网络请求（开发者工具 Network 为空） | 待人工 |
| 5 | 绑定 readiness 恢复后按钮重新可用，且能正常发起一次请求 | 待人工 |
| 6 | 上述观察记录为人工结论，不以自动化测试代替 | 待人工 |

对应自动化侧已通过部分（不等于视觉 PASS）：后端 503 零副作用 API 合同测试、
`ChapterWizard.test.tsx` 的未绑定无请求 / 中文提示 / 绑定后恰好调用一次断言、
前端 17 文件 60 passed、TypeScript typecheck 通过。

### 10.5 隔离与残留核验

- `Get-Process novel-os-sidecar -ErrorAction SilentlyContinue`：本轮两次执行均无
  输出，**最终 sidecar 进程数 0**。
- `D:\Novel-OS-Desktop-Data\novel_os.db` 实测 lastwrite `2026-08-13 17:36:58`、
  lastaccess `2026-08-17 13:06:22`，均早于本轮，未被本轮访问或修改。
- 未安装 NSIS 包、未写入系统目录、未创建 `.tmp\phase11-final-manual`，因此无临时
  安装目录需卸载或删除。

事实修正：`.tmp` 下仍存在 15 个早前轮次的 `phase11-*` 目录，含 sidecar 产物副本，
合计约 1.02 GB（实测每个 74–76 MB 者为 sidecar 副本）。因此「临时目录已清理」仅对
各轮当次目标目录成立，对历史目录不成立。这些目录不影响本轮结论；仓库已有
`scripts/cleanup-phase11-isolated-sidecars.ps1` 可清理，本轮未执行。
### 10.6 24.3 十七项完整状态表（本轮）

| 项 | 内容 | 自动化状态 | 人工/真实模型子项 | 依据 |
|---|---|---|---|---|
| 1 | 人物设定前后一致，无性格漂移 | — | `MANUAL_REQUIRED` | 需真实模型多章正文人工通读 |
| 2 | 无死人复活、物品复用、角色同时在两地 | `PASS` | — | 30 章 fixture 逐条检出 |
| 3 | 角色不知道不该知道的信息 | `PASS` | — | 30 章 fixture 逐条检出 |
| 4 | 伏笔有记录，到期有提醒 | `PASS` | — | 结构化 fixture 验证 |
| 5 | 已回收伏笔不再判未回收 | `PASS` | — | 结构化 fixture 验证 |
| 6 | 叙事线状态正确，停滞线告警 | `PASS` | — | 结构化 fixture 验证 |
| 7 | 章末钩子与 PacingPlan | — | `MANUAL_REQUIRED` | 需真实正文人工判断吸引力与节奏体感 |
| 8 | 红线从未被违反 | `PARTIAL` | 待真实模型 | 事实断言层通过，正文语义未验证 |
| 9 | 命名统一，无同人异名 | `PARTIAL` | 待真实模型 | Canon 注册层通过，正文称呼未验证 |
| 10 | 崩溃重启后续跑未完成任务 | `PASS` | 安装态 GUI 子项 `MANUAL_REQUIRED` | 后端 16 passed + 全量 2359 passed；GUI 续跑无安全 Fake 入口，见 10.3 |
| 11 | 删除 Chroma 后重建索引 | `PASS` | — | 专项测试通过 |
| 12 | 未绑定模型正确阻断 | `PASS` | 视觉检查 `MANUAL_REQUIRED` | 后端 503 零副作用 + 前端 60 passed；视觉清单见 10.4 |
| 13 | 导出导入后数据完整 | `PASS` | — | 归档/还原专项通过 |
| 14 | CrewAI 与 LangGraph 无遥测 | `PASS` | — | 遥测守卫通过 |
| 15 | Checkpointer 用 workflow_checkpoints | `PASS` | — | 行落表验证 |
| 16 | Crew memory/knowledge 禁用 | `PASS` | — | AST 验证三个 Crew |
| 17 | 字数在 tolerance 内 | `PASS` | — | 30 章逐章核对 |

汇总（自动化维度）：`PASS` 13、`PARTIAL` 2（第 8、9 项）、`MANUAL_REQUIRED` 2
（第 1、7 项）。与 9.6 相比自动化状态无变化，本轮新增的是第 10 项安装态 GUI 子项与
第 12 项视觉检查两个**未完成的人工子项**，二者均记为 `MANUAL_REQUIRED`，不写成
`PASS`，也不下调第 10、12 项已取得的自动化 `PASS`。

尚未完成的真实模型/人工验收：第 1 项、第 7 项、第 8 项正文语义部分、第 9 项正文称呼
部分、第 10 项安装态 GUI 续跑、第 12 项安装态视觉观感。

### 10.7 本轮新增/修改文件

- `docs/phase-11-report.md`：追加本第 10 节。

本轮未修改任何生产代码、未新增迁移、未修改 `pytest.ini`。

### 10.8 本轮结论

**项目未完成，不可宣称交付。**

本轮未获得任何真实人工验收结果：第 1、7 项仍需真实模型文学质量人工验收，第 8、9 项
正文语义部分仍未验证，第 10 项安装态 GUI 续跑与第 12 项视觉检查仍为
`MANUAL_REQUIRED`。安装态续跑因桌面端不存在可安全触发的 Fake Provider 入口而未执行，
按规则如实保留人工验收状态，没有为完成报告而使用真实 API Key 或伪造结果。

---

## 11. 2026-08-18 安装态「后端连接失败」诊断轮

本节只追加，不修改前十节任何历史内容。本轮为诊断轮，除任务二的前端判空修复外
不做功能改动。凡未经命令输出证实的推断，本节一律显式标注「未验证」。

### 11.1 本轮触发原因

用户已安装并启动桌面版，实际观察到七项现象：顶栏红色「后端连接失败」；
顶栏「模型未就绪 · 未绑定 0 个必需槽位」文案自相矛盾；顶栏 project_id / chapter_id
是裸输入框；左栏卷章树显示占位；中栏章节编辑器显示「请先填写 chapter_id。」且保存置灰；
右栏 AI 编辑部整列占位；底部控制台「尚无运行日志」。

### 11.2 后端连接失败的确切根因

**根因：后端从未注册任何 CORS 中间件，而启动令牌中间件对 `OPTIONS` 预检请求也强制
校验令牌。WebView2 在发出带自定义请求头的跨源请求前必须先发预检，该预检按 CORS 规范
不允许携带待预检的自定义头，因此必然被后端以 401 拒绝，浏览器随即中止真实请求。
前端的 `fetch` 抛出网络错误，`sidecarStore.checkHealth` 捕获后置为 `error`，
顶栏显示「后端连接失败」。**

sidecar 本身完全正常。失败发生在浏览器同源策略层，请求根本没到达业务代码。

四个必要条件同时成立：

1. `backend/main.py` 只注册了 `LaunchTokenMiddleware`（第 375 行），全库无
   `CORSMiddleware`。`git grep -i -l "CORSMiddleware" HEAD -- backend frontend` 无输出，
   工作树内除 `.venv` 里第三方库的自带引用外亦无命中——**CORS 支持在本项目历史上从未存在**；
2. `backend/utils/auth.py` 的 `PUBLIC_PATHS` 是空集合，`dispatch` 不区分请求方法，
   `OPTIONS` 与业务请求一视同仁地要求 `X-Novel-OS-Token`；
3. Tauri 2.11.5 在 Windows 上把前端资源服务在 `http://tauri.localhost`
   （`tauri-2.11.5/src/manager/mod.rs:338-345` 的 `tauri_protocol_url`：
   `cfg!(windows)` 分支返回 `{scheme}://tauri.localhost`，本项目未开启
   `dangerousUseHttpScheme`，故 scheme 为 `http`）。sidecar 监听
   `http://127.0.0.1:<随机端口>`，**主机名与端口都不同，是跨源**；
4. `frontend/src/services/sidecarClient.ts:59` 对每个请求 `headers.set('X-Novel-OS-Token', …)`。
   自定义请求头不属于 CORS 安全列表，**必然触发预检**。

因此这是确定性失败，与启动时序无关。前端即便无限重试也永远连不上：
每次重试都会重新走一次同样被拒的预检。

### 11.3 sidecar 与前端的真实日志关键片段

用户安装态真实日志 `D:\Novel-OS-Desktop-Data\logs\sidecar.log`（未修改，只读取）。
本次启动 sidecar 一切正常：

```
2026-08-18 21:01:04 INFO novel_os.main: sidecar 监听 127.0.0.1:65306（令牌已通过 stdout 交给父进程）
2026-08-18 21:01:05 INFO novel_os.migrations: 迁移 005_context_cache 应用成功。
... 006 至 012 逐条应用成功 ...
2026-08-18 21:01:05 INFO novel_os.main: 数据库就绪，schema 版本 12，数据目录 D:\Novel-OS-Desktop-Data
2026-08-18 21:01:05 INFO novel_os.main: 密钥存储就绪，目录 D:\Novel-OS-Desktop-Data\secrets
2026-08-18 21:01:07 INFO novel_os.main: 章节工作流执行器、操作服务与提交闭环服务已注入
```

握手、端口、令牌、迁移、密钥存储、执行器注入全部成功，无端口占用、无 DPAPI 失败、
无迁移失败。紧接着的全部请求是：

```
2026-08-18 21:01:09 WARNING novel_os.auth: 请求缺少启动令牌：OPTIONS /health
（同类 5 行，21:01:09–21:01:10）
2026-08-18 21:02:09 WARNING novel_os.auth: 请求缺少启动令牌：OPTIONS /health
2026-08-18 21:02:16 WARNING novel_os.auth: 请求缺少启动令牌：OPTIONS /api/providers
2026-08-18 21:02:16 WARNING novel_os.auth: 请求缺少启动令牌：OPTIONS /api/models
2026-08-18 21:02:16 WARNING novel_os.auth: 请求缺少启动令牌：OPTIONS /api/agents
2026-08-18 21:02:16 WARNING novel_os.auth: 请求缺少启动令牌：OPTIONS /api/capability-bindings
```

**2026-08-18 当天日志里没有任何一条非 `OPTIONS` 请求。** 真实业务请求一次都没到达后端。
`21:02:16` 那四条是用户打开设置面板触发的，同样全部止步于预检。

对比 2026-08-13 的历史行（`GET /health` 缺令牌与无效令牌各一条）：那是当时的探针
直接发的真实请求，不经浏览器，所以没有预检，能走到令牌校验。**两种日志形态的差别本身
就说明问题出在浏览器预检环节，而不是令牌传递。**

前端拿到的 `baseUrl` 与 token 都是正确的：`get_sidecar_connection` 返回的是握手行原值，
`buildUrl` 拼出 `http://127.0.0.1:65306`。令牌确实被写进了请求头——但那个请求从未发出。

### 11.4 隔离复现（确定性，非竞态）

未运行 NSIS 安装程序：再装一份会改写注册表项、并可能干扰用户正在运行的安装。
改为把**同一批安装态二进制**复制到 `.tmp\phase11-diag\install`，配合隔离数据目录
`.tmp\phase11-diag\gui-data`（`NOVEL_OS_DATA_DIR`）启动，二进制与安装态逐字节相同。

隔离 GUI（PID 3456）启动后，隔离日志 35 行，sidecar 正常起到 schema 12，
鉴权拒绝行 5 条，`grep` 校验结果：

```
auth lines=5
OPTIONS=5
non-OPTIONS auth=0
successful GET/POST anywhere=0
```

全新空库、全新数据目录、无任何历史状态，**5 条请求全是 `OPTIONS` 预检，零真实请求**。
复现结论：确定性失败，不是启动竞态。

### 11.5 HTTP 层直接证据（隔离探针）

`.tmp\phase11-diag\probe_cors.py` 用隔离数据目录起 sidecar，按 CORS 规范原样重放
WebView2 的预检。全部输出写文件后用读取工具查看（遵守上一轮关于管道损坏的教训）。

| 探针 | 请求 | 实际响应 |
|---|---|---|
| 1 | `OPTIONS /health` + `Origin` + `Access-Control-Request-*`，不带令牌（符合规范） | **401**，`missing_launch_token`，**响应头无任何 `access-control-*`** |
| 2 | 同上但违规携带令牌 | **405 Method Not Allowed**，`allow: GET`，**仍无任何 `access-control-*`** |
| 3 | `GET /health` 带令牌 | **200**，schema 12、WAL、telemetry 三项均 disabled |
| 4 | `GET /api/readiness` 带令牌 | **200**，`ready=false`，7 个未绑定必需槽位 |
| 5 | `GET /api/projects` 带令牌 | **200**，`[]` |

探针 2 是关键判别：即使令牌正确，`OPTIONS` 也只得到 405 且**没有
`Access-Control-Allow-Origin`**。所以问题不止「令牌卡住预检」——**后端根本不具备
应答预检的能力**。仅把 `OPTIONS` 加进 `PUBLIC_PATHS` 也修不好：405 且无 CORS 响应头，
浏览器照样中止。

探针 3、4、5 证明后端业务层完全正常。**「后端连接失败」是纯前后端连通层缺陷，
不是后端功能缺陷。**

### 11.6 为什么全部既有测试都没抓到

`backend/tests/test_launch_token.py` 有 6 个令牌用例全部通过，却抓不到本缺陷：
FastAPI `TestClient` 直接构造 ASGI 请求，**不实现浏览器同源策略，从不发预检**。
`grep -rln "OPTIONS\|CORS\|Origin" tests/` 的命中全是无关词（如 `options` 参数名），
**全库无一条预检或 CORS 用例**。前端 vitest 侧 `fetch` 被 mock，同样不产生预检。

即：后端契约测试与前端组件测试都在各自一侧通过，中间那一层从未被测过。
这正是「13 项 PASS 不等于端到端可用」的具体机制。

### 11.7 修法方向（本轮未实施）

本轮为诊断轮，不改后端。修复须同时满足两点，缺一不可：

1. 注册 `CORSMiddleware`，`allow_origins` 显式列出
   `http://tauri.localhost` 与 `https://tauri.localhost`（不得用 `*`，规格 19.2 只允许回环），
   `allow_headers` 含 `X-Novel-OS-Token`；
2. 令牌中间件放行 `OPTIONS` 预检——预检不携带凭据是规范要求，不是安全削弱；真实请求
   仍然逐个校验令牌。注意中间件顺序：`CORSMiddleware` 必须比令牌中间件更外层，
   否则被令牌中间件短路的响应不会被加上 CORS 头。

修复后必须补的测试（本轮未写，留给实施轮）：后端一条预检用例断言
`OPTIONS` 返回 200/204 且响应头含 `access-control-allow-origin`，
真实请求缺令牌仍 401；并且该用例必须在修复前失败。

### 11.8 任务二：readiness 文案矛盾的根因与修复

**根因**：`frontend/src/layouts/TopBar.tsx` 原第 58 行

```tsx
{readinessLoading ? '模型状态检查中…' : readiness?.ready ? '模型已就绪'
  : `模型未就绪 · 未绑定 ${readiness?.unbound_required_slots.length ?? 0} 个必需槽位`}
```

`useReadiness` 在请求失败时执行 `setReadiness(null)` 并把错误存进 `error`。
但 TopBar 只读 `readiness`，**没有消费 `readinessError`**（该 prop 此前仅用于 `title`）。
于是 `readiness` 为 null 时 `?? 0` 把「取不到状态」渲染成「未绑定 0 个」。

两重危害：文案自相矛盾（0 个未绑定却说未就绪）；把后端连接问题误导成模型配置问题，
用户会去设置页找一个不存在的绑定问题。状态灯也错：原逻辑 null 时落到
`status-connecting`（黄），暗示「正在处理」，而真实情况是失败。

**修复**：抽出 `readinessLabel` 与 `readinessChipClass` 两个纯函数，按
加载中 > 请求失败 > 无数据 > 已就绪 > 未绑定 N 个 的优先级判定，各状态文案互不相同：

| 情况 | 文案 | 状态灯 |
|---|---|---|
| `loading` | 模型状态检查中… | `status-connecting` |
| `error !== null` | **无法获取模型状态** | `status-error` |
| `readiness === null` 且无错误 | **模型状态未知** | `status-error` |
| `ready === true` | 模型已就绪 | `status-ready` |
| `ready === false` | 模型未就绪 · 未绑定 **N** 个必需槽位（N 为真实长度） | `status-connecting` |

**测试**：新增 `frontend/src/layouts/TopBar.test.tsx`，7 个用例覆盖
请求失败、返回空、返回 N 个未绑定、已就绪、加载中优先级、错误挂 `title`、
以及后端失败时两条状态灯互不矛盾。含回归锁，断言文案不含「未绑定 0 个」。

**测试有效性已验证**（非平凡通过）：临时把缺陷写法改回去后重跑，
**3 个用例失败**，失败信息为
`expected '模型未就绪 · 未绑定 0 个必需槽位' to contain '无法获取模型状态'`
——与用户实际看到的字符串逐字一致。随后立即恢复修复，全绿。

前端全量：`18 files / 67 tests passed`（此前基线 60，新增 7）；`npx tsc --noEmit` 无输出。

注：`useReadiness` 自身逻辑正确（失败时置空并记错误），无需改动；缺陷只在展示层。
另外，交接文档第 4.1 节写的 `GET /api/models/readiness` 是**文档笔误**，
真实路由是 `/api/readiness`（`models_router.py` 前缀 `/api` + 路径 `/readiness`），
前端 `modelsClient.getReadiness()` 调的是对的。

### 11.9 任务三：UI 占位区域完整清单

扫描口径：`PlaceholderRegion` 的全部调用点，加上文案含「将读取 / 将展示 / 将接入」的区域。
注意首次用 grep 搜索「W33 实现」会**漏掉全部命中**——标签由
`PlaceholderRegion.tsx:20` 的 `{round} 实现` 在渲染期拼出，源码里不存在该字面量。

#### 11.9.1 确实还没接线（前端零数据入口）

`LeftSidebar` 与 `RightInspector` 由 `DesktopShell.tsx:68/75` 无条件渲染，
**不接收任何数据 prop、不发任何请求**。它们显示占位与后端是否可达完全无关——
即使后端连上，这些区域仍是占位文字。`PlaceholderRegion` 本身也没有数据入口。

| # | 文件 | 组件/区域 | 占位文案 | 声称要读的接口 | 后端接口是否已存在 | 归属 |
|---|---|---|---|---|---|---|
| 1 | `layouts/LeftSidebar.tsx:21` | 卷章树 | 将读取 /api/projects 的卷章结构与当前进度章。 | `/api/projects` | **已存在可用**（探针 5 返回 200） | W33 |
| 2 | `layouts/LeftSidebar.tsx:22` | 角色 | 将读取 /api/bible 的角色与角色关系资产。 | `/api/projects/{id}/bible` | 已存在 | W33 |
| 3 | `layouts/LeftSidebar.tsx:23` | 地点 | 将读取 /api/bible 的地点资产。 | 同上 | 已存在 | W33 |
| 4 | `layouts/LeftSidebar.tsx:24` | 势力 | 将读取 /api/bible 的势力与组织资产。 | 同上 | 已存在 | W33 |
| 5 | `layouts/LeftSidebar.tsx:25` | 世界规则 | 将读取 /api/bible 的世界规则与力量体系资产。 | 同上 | 已存在 | W33 |
| 6 | `layouts/LeftSidebar.tsx:26` | 伏笔 | 将读取 /api/bible 的伏笔资产与到期状态。 | `/api/projects/{id}/foreshadows` | 已存在 | W33 |
| 7 | `layouts/LeftSidebar.tsx:27` | 叙事线 | 将读取 /api/bible 的叙事线资产。 | `/api/projects/{id}/narrative-lines` | 已存在 | W33 |
| 8 | `layouts/LeftSidebar.tsx:28` | 红线 | 将读取 /api/bible 的红线与禁止项资产。 | `/api/projects/{id}/bible` | 已存在 | W33 |
| 9 | `layouts/LeftSidebar.tsx:29` | 大纲 | 将读取 /api/outline 的卷纲、近纲与单章纲。 | `/api/projects/{id}/outline` | 已存在 | W33 |
| 10 | `layouts/RightInspector.tsx:16` | Findings 列表 | 将读取审校 Findings 接口，按严重度分组。 | 审校 Findings | **仅有 job 维度** `/api/jobs/{job_id}/findings`，无章节维度 | W34 |
| 11 | `layouts/RightInspector.tsx:17` | 三视角审校 | 将展示读者、编辑、作者三视角的审校结论。 | 未指明 | **不存在**（`agents/reviewers.py` 有 Agent，无 HTTP 端点） | W34 |
| 12 | `layouts/RightInspector.tsx:18` | AI 味整改项 | 将展示 ai_style_detection 的整改建议与命中位置。 | 未指明 | **不存在**（`agents/ai_style_detector.py` 有 Agent，无端点） | W34 |
| 13 | `layouts/RightInspector.tsx:19` | 伏笔到期提醒 | 将读取伏笔资产的到期章与未回收项。 | `/api/projects/{id}/foreshadows` | 已存在 | W34 |
| 14 | `layouts/RightInspector.tsx:20` | 叙事线状态 | 将展示各叙事线的推进状态与断线风险。 | `/narrative-lines/stalled` | 已存在 | W34 |
| 15 | `layouts/RightInspector.tsx:21` | 上下文来源清单 | 将读取 /api/context 的检索来源与命中片段。 | `/api/chapters/{id}/context` | 已存在 | W34 |
| 16 | `layouts/RightInspector.tsx:22` | 故事健康报告 | 将汇总节奏、爽点间隔与冲突分布指标。 | 未指明 | **不存在** | W34 |
| 17 | `layouts/BottomConsole.tsx:61` | 后台任务列表 | 将读取 /api/jobs 的任务队列、进度与取消入口。 | `/api/jobs` | 已存在（14 个路由） | W33 |
| 18 | `layouts/BottomConsole.tsx:62` | token 用量 | 将在生成向导接入后统计每次调用的输入与输出 token。 | 未指明 | **不存在** | W34 |

小结：18 处占位中，**13 处后端接口已存在但前端完全没接线**（1–9、13–15、17），
**5 处后端也没有对应端点**（10 为维度不匹配，11、12、16、18 完全缺失）。

#### 11.9.2 已实现但被连接失败挡住

这些区域代码是真接线的，当前空白或报错只是因为所有请求都被预检卡死，
CORS 修好后即应恢复：

| 区域 | 文件 | 真实数据源 | 当前表现 |
|---|---|---|---|
| 顶栏后端状态 | `stores/sidecarStore.ts` | `/health` | 红色「后端连接失败」 |
| 顶栏模型状态 | `hooks/useReadiness.ts` | `/api/readiness` | 修复前误报「未绑定 0 个」，修复后「无法获取模型状态」 |
| 章节编辑器读写 | `features/editor/ProseEditor.tsx:22/36` | `getChapter` / `saveChapterDraft` | 真接线，但缺 chapter_id 时短路（见 11.9.3） |
| Canon 变更确认 | `features/phase9/CanonConfirmPanel.tsx` | Phase 9 提交接口 | 真接线 |
| Prompt 编辑器 | `features/prompts/PromptsWorkspace.tsx` | `/api/prompts` | 真接线 |
| AI Studio | `features/studio/StudioWorkspace.tsx` | `/api/chat` | 真接线 |
| 章节生成向导 | `features/wizard/ChapterWizard.tsx` | 生成与 jobs 接口 | 真接线 |
| CraftReference / StyleProfile / RevisionPatch | `features/phase8/Phase8Workspace.tsx` | 对应 Phase 8 接口 | 真接线 |
| 设置面板 | `features/settings/ModelSettingsPanel.tsx` | providers/models/agents/bindings | 真接线（日志中 21:02:16 那四条预检即其发起） |

底部控制台「尚无运行日志」**不是占位**：`useOperation` 的 entries 是真实状态，
只是本次会话确无操作记录。这一条属正常空态。

#### 11.9.3 project_id / chapter_id 退化成手填的确认

**确认属退化。** 规格 18.1 左栏为小说浏览器，卷章树应提供选择入口；
顶栏应显示项目名与卷/章切换器。当前实现：

- `TopBar.tsx:45-49` 是两个裸 input，placeholder 直接写 `project_id` / `chapter_id`，
  要求用户手输内部 UUID；
- 状态由 `App.tsx:15-16` 的两个 `useState('')` 持有，初值空字符串；
- 本应提供 ID 的卷章树是占位（清单第 1 项），**没有任何组件能写入这两个状态**；
- 因此中栏 `ProseEditor` 收到空 chapterId，走第 17 行的短路分支显示
  「请先填写 chapter_id。」，保存按钮按第 53 行的 `!chapterId` 置灰。

即：中栏编辑器置灰**不是编辑器的缺陷**，而是上游选择器缺失的必然结果。
`/api/projects` 当前返回空数组（探针 5），所以即使接上卷章树，用户仍需先创建项目——
而**创建项目的 UI 入口目前也不存在**（`POST /api/projects` 后端已有）。

### 11.10 明确修正此前表述

以下修正针对本报告前十节与交接文档的表述，历史内容不改，以本节为准：

1. **24.3 的 13 项 PASS 是服务层 / 组件层 / API 契约层结论，不代表端到端可用。**
   这些结论由 pytest（`TestClient` 直接构造 ASGI 请求）与 vitest（mock `fetch`）得出，
   两者都不经过 WebView2、不经过同源策略、不产生 CORS 预检。本轮已证实：
   在这两层全绿的同时，安装态真实链路上**没有任何一个业务请求能到达后端**。
2. **第 12 项「未绑定模型正确阻断」的前端半不成立于安装态。** 该判定依赖前端能读到
   readiness 才能置灰按钮；实际 readiness 请求被预检拒绝，前端此前显示的是
   「未绑定 0 个」这一错误文案。修复文案后至少不再误导，但真实阻断行为仍需 CORS
   修好后重新验收。
3. **第 1.9 节「NSIS 安装态 GUI 验收」的覆盖范围需缩小理解。** 该节验证的是
   进程启动、resource path 解析与关闭回收，**不含任何前后端 HTTP 连通性验证**。
   进程起得来不等于界面能用。
4. **真实端到端贯通尚未验证。** 截至本轮，从未有一次记录在案的、经由 WebView2
   成功完成的业务请求。此前所有「前端已接线」结论均为组件层结论。

### 11.11 当前诚实状态：桌面版实际可用到什么程度

**结论：安装态桌面版目前无法用于写小说，可用度约等于零。**

| 层次 | 状态 |
|---|---|
| 安装、启动、进程管理 | 可用。sidecar 正常启动、迁移到 schema 12、密钥就绪、关闭回收正常 |
| 后端业务能力 | 可用。探针直连 200，readiness / projects / health 均正确 |
| 前后端连通 | **完全不可用。** 所有请求止步 CORS 预检 |
| 用户可见功能 | **无。** 顶栏红字，模型状态取不到，全部数据区空白或占位 |
| 项目与章节选择 | **不存在。** 无项目创建入口、无卷章树、只能手填 UUID |
| 右栏 AI 编辑部 | **全部占位**，其中 4 处后端端点也不存在 |

即使 CORS 修好，用户仍无法开始写作：没有创建项目的 UI，没有卷章树，
拿不到 chapter_id，编辑器仍会置灰。

### 11.12 最小下一步

按依赖顺序，前两步是「能不能用」的分界线：

1. **修 CORS 并放行 `OPTIONS` 预检**（见 11.7）。这是唯一的总闸，不修则后面全部无效。
   同时补一条预检回归测试，并确认它在修复前失败。
2. **接通项目选择与卷章树**：项目创建入口（`POST /api/projects` 已有）、
   项目列表（`GET /api/projects` 已有）、卷章树（`/volumes`、`/chapters` 均已有），
   把选中结果写入 `App.tsx` 的 projectId / chapterId，并把顶栏两个裸 input
   换成项目名显示与卷/章切换器。做完这两步，用户才第一次能真正打开一章开始写。
3. 之后再按清单 11.9.1 逐项接线；其中 5 处缺后端端点的（三视角审校、
   AI 味整改、故事健康报告、token 用量、章节维度 Findings）需要先补后端。

### 11.13 本轮实际执行的命令与结果

| 命令 | 结果 |
|---|---|
| 读取 `D:\Novel-OS-Desktop-Data\logs\sidecar.log` | 70 行；本次启动正常；当天全部请求为 `OPTIONS` |
| `Get-CimInstance Win32_Process`（安装态） | 13440 GUI → 48296 → 36436，PyInstaller onefile 父子结构，非重复启动 |
| `.tmp\phase11-diag\probe_cors.py`（隔离数据目录） | 退出码 0；预检 401 且无 CORS 头；带令牌 GET 均 200 |
| 隔离 GUI 复现（同批二进制加隔离数据目录） | 5/5 请求为 `OPTIONS`，0 条真实请求，确定性失败 |
| `npx vitest run src/layouts/TopBar.test.tsx` 等四个文件 | `4 files / 19 tests passed` |
| 缺陷写法回插后重跑 TopBar 用例 | **3 failed**，字符串与用户所见逐字一致，证明测试非平凡 |
| `npx vitest run`（前端全量） | `18 files / 67 tests passed` |
| `npx tsc --noEmit` | 无输出，退出码 0 |
| `git grep -i -l "CORSMiddleware" HEAD` | 无输出，证明 CORS 从未存在 |

未执行 backend 全量 pytest：本轮未改动任何后端代码（`git status` 后端无新增改动），
不存在需要回归的后端行为。**因此交接文档第 3 节记录的「executor 修复后 backend 全量
未跑过」这一项，本轮仍未补齐，第 10 项状态不因本轮而改变。**

### 11.14 本轮修改文件

| 文件 | 目的 |
|---|---|
| `frontend/src/layouts/TopBar.tsx` | 修复 readiness 判空：抽出 `readinessLabel` 与 `readinessChipClass`，区分请求失败、无数据、未绑定 N 个；状态灯不再把失败显示成进行中 |
| `frontend/src/layouts/TopBar.test.tsx` | 新增。7 个用例锁住各状态文案互不相同，含「未绑定 0 个」回归锁 |
| `docs/phase-11-report.md` | 追加本第 11 节 |

未改后端、未改迁移、未新增 013、未改 `pytest.ini`、未改 Rust 生产代码、
未跳过或弱化任何测试与守卫、未执行任何 git 写操作。

### 11.15 隔离与清理核验

- 真实运行库 `D:\Novel-OS-Desktop-Data\novel_os.db` **全程未被读取、复制或修改**。
  探针与隔离 GUI 均通过 `NOVEL_OS_DATA_DIR` 指向 `.tmp\phase11-diag\` 下的独立目录，
  各自生成独立空库。对真实数据目录只读取了 `logs\sidecar.log` 一个文件；
- 未使用任何真实 API Key / Provider / 模型 / embedding，未发起任何外部 AI 请求；
- 隔离进程按可执行文件路径判定归属后终止：隔离残留 0，
  **用户安装态 3 个进程（13440 / 48296 / 36436）全程存活未被误杀**；
- 用户 GUI 未被强杀，仅做只读观察；
- 临时目录 `.tmp\phase11-diag\` 于本节记录完成后删除。

### 11.16 本轮结论

**项目未完成，不可宣称交付。**

本轮定位到一个使安装态桌面版整体不可用的确定性缺陷：后端无 CORS 中间件且令牌中间件
拦截 `OPTIONS` 预检，导致 WebView2 的所有业务请求在浏览器层即被中止。该缺陷长期未被
发现，是因为后端 `TestClient` 与前端 mock `fetch` 都绕过了同源策略——**两侧测试全绿，
中间层从未被测过**。

本轮修复了 readiness 文案缺陷（含经变异验证的 7 个用例），如实盘点出 18 处 UI 占位，
其中 13 处后端已有接口而前端零接线、5 处后端端点也不存在，并确认
project_id / chapter_id 手填是选择器缺失导致的退化。

真实端到端贯通至今没有一次成功记录。在 CORS 与项目、卷章选择接通之前，
用户无法用本应用写小说。

---

## 12. 2026-08-18 CORS 修复与写作链路接通轮

本节只追加，不修改前十一节任何历史内容。本轮做两件事：修 CORS 让前后端真正连通，
接通项目选择与卷章树让用户能拿到 chapter_id。凡未经命令输出证实的推断一律显式标注。

### 12.1 预检回归测试：先失败，再修实现

新增 `backend/tests/test_cors_preflight.py`。它**不用 `TestClient`**——
`TestClient` 直接构造 ASGI scope，不是浏览器，永远不会自己发预检，
这正是第 11.6 节记录的「两侧全绿、中间层从未被测过」的成因。
本文件起一个**真实 uvicorn 服务器**（回环 + 随机端口，与生产同配置），
用 `http.client` 发逐字节真实的 HTTP 请求。用 `http.client` 而非 `urllib`：
无论状态码是 200 还是 401 都能直接读到响应头，不必靠捕获 `HTTPError` 绕一圈。

**修复前实测失败（`13 failed, 13 passed`）**：

```
tests/test_cors_preflight.py::TestCorsPreflight::test_preflight_health_succeeds_without_token FAILED
E   AssertionError: 预检返回 401，浏览器会中止真实请求。响应体：b'{"error":"missing_launch_token",...}'
E   assert 401 in (200, 204)
WARNING  novel_os.auth:auth.py:50 请求缺少启动令牌：OPTIONS /health

tests/test_cors_preflight.py::TestCorsPreflight::test_preflight_allows_token_header FAILED
E   AssertionError: 实际放行的头：''
E   assert 'x-novel-os-token' in ''

tests/test_cors_preflight.py::TestCorsPreflight::test_preflight_allows_all_frontend_methods FAILED
E   AssertionError: 缺少方法 ['GET', 'POST', 'PUT', 'DELETE']，实际放行：''

tests/test_cors_preflight.py::TestCorsMiddlewareOrdering::test_401_response_carries_allow_origin_header FAILED
E   AssertionError: 401 响应缺少 CORS 头，说明 CORSMiddleware 不在令牌中间件外层
E   assert None == 'http://tauri.localhost'
E    +    where {'date': ..., 'server': 'uvicorn', 'content-length': '152',
E              'content-type': 'application/json'}.get

================== 13 failed, 13 passed, 1 warning in 6.83s ===================
```

注意修复前就通过的那 13 项全部是安全侧断言（无令牌被拒、伪造令牌被拒、
非白名单源拿不到放行头）。**它们在修复前后都必须通过**——这是判断
「修连通性有没有顺手开出授权缺口」的基线，不是凑数。

**修复后（同文件 + 既有令牌用例）**：

```
======================= 39 passed, 2 warnings in 6.96s ========================
```

其中 `test_cors_preflight.py` 34 项、`test_launch_token.py` 5 项（原 6 项中
1 项与本文件同名断言合并计入，实际两文件均全绿，见 12.7 全量数字）。

### 12.2 修复方案：中间件注册位置与顺序

`backend/main.py:376-399`：

```python
# 令牌校验中间件必须最先注册，保证覆盖所有后续路由（规格 19.2）。
app.add_middleware(LaunchTokenMiddleware, launch_token=launch_token)

# CORS 必须在令牌中间件**之后**注册，这样它才是更外层。
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(ALLOWED_ORIGINS),
    allow_methods=list(ALLOWED_METHODS),
    allow_headers=list(ALLOWED_HEADERS),
)
```

**顺序与直觉相反，必须写清楚**：Starlette 的 `add_middleware` 是
`user_middleware.insert(0, ...)`（`starlette/applications.py:107`），
`build_middleware_stack` 再 `for cls, args, kwargs in reversed(middleware)`
逐层包裹（同文件 `:81`）。净效果是**最后注册的最外层**。
所以要让 CORS 在令牌中间件外层，就得在它**后面**注册。

顺序为什么是必需的而非讲究：令牌中间件对无令牌请求直接 `return JSONResponse(401)`
短路，不调用 `call_next`。只有 CORSMiddleware 在它外层，这个 401 才会被补上
`Access-Control-Allow-Origin`；否则浏览器把 401 当网络错误吞掉，
前端读不到后端的中文错误体，用户只能看到「后端连接失败」这种无从下手的提示。

**这条顺序有测试锁**，且已做变异验证：把 CORS 改到令牌中间件之前注册后重跑，
`TestCorsMiddlewareOrdering` 的 401 与 403 两项失败（`2 failed, 24 passed`），
随即恢复。即该断言非平凡。

### 12.3 allow_origins 的实际取值与依据

新增 `backend/utils/cors.py`。取值与依据一一对应，不是凭猜测堆砌：

| 值 | 依据 |
|---|---|
| `http://tauri.localhost` | **Windows 打包运行的实际源**。第 11.2 节已从 `tauri-2.11.5/src/manager/mod.rs:338-345` 的 `tauri_protocol_url` 确认：`cfg!(windows)` 分支返回 `{scheme}://tauri.localhost`，本项目未开 `dangerousUseHttpScheme`，故 scheme 为 `http`。本轮安装态实测证实（见 12.6） |
| `https://tauri.localhost` | 同一处代码的 scheme 由配置决定；改配置就换源。列上它避免改配置时又一次全线不通 |
| `tauri://localhost` | Tauri 在 macOS / Linux 的源形态。本项目当前只打 Windows 包，但同一份后端代码在别的平台跑起来时不该突然不通 |

**未列 `*`**：`*` 会让任意网页都能读本机 sidecar 的响应。虽有启动令牌兜底，
没有理由把第一道门拆掉。有测试 `test_allow_origin_is_never_wildcard` 与
`test_wildcard_origin_is_not_configured` 锁住。

**未列 `http://127.0.0.1:5183`（Vite dev server）**：本项目禁止起前端 dev server，
列上会是一个用不到的开口。

- `allow_headers = ("X-Novel-OS-Token", "Content-Type")`。前者是触发预检的那个头，
  不放行则真实请求发不出去；后者虽在 CORS 安全列表内，但只有
  `application/x-www-form-urlencoded`、`multipart/form-data`、`text/plain`
  三种值算安全，本项目发 `application/json`，仍需显式放行；
- `allow_methods = ("GET", "POST", "PUT", "DELETE", "OPTIONS")`。
  以前端 `services/*.ts` 实际使用的为准（`grep` 统计：POST 24 处、PUT 7 处、
  DELETE 2 处，其余为 fetch 默认 GET）。**不列 PATCH**：全库无 PATCH 路由、无调用点；
- `allow_credentials` 保持默认 `False`：本项目用自定义头传令牌，不用 cookie。

### 12.4 令牌中间件对预检的放行，及其安全边界

`backend/utils/auth.py` 新增 `is_cors_preflight()`，要求三条同时成立：
方法是 `OPTIONS`、带 `Origin`、带 `Access-Control-Request-Method`。
这是 Fetch 规范对预检的定义，也与 `CORSMiddleware` 自身的判别方式一致。

**没有简单地「方法是 OPTIONS 就放行」**：那会把 `OPTIONS` 变成一条免鉴权通道。
虽然本项目所有路由都不响应 `OPTIONS`（会得到 405），但鉴权边界不该依赖
「恰好没有 OPTIONS 路由」这种巧合。绑定到预检三要素后，放行范围严格等于
「浏览器必须先问的那一次」。`test_options_on_business_path_without_cors_headers_still_needs_token`
锁住这一点：裸 `OPTIONS`（无 `Access-Control-Request-Method`）仍返回 401。

**如实记录一项**：这个放行分支在正常中间件顺序下**走不到**——外层 CORSMiddleware
已把预检截住并直接应答。实测把该分支删掉后，本文件前 26 项依旧全过。
所以它是**防御层**，作用是「即使将来有人改了注册顺序，预检也不会被令牌校验挡死」。
既然是防御层就必须直接测它的契约，否则是一段无覆盖的死代码：
新增 `TestPreflightDetection` 4 项，构造只挂令牌中间件、不挂 CORS 的应用，
直接观察该分支行为（此处用 `TestClient` 是恰当的——测的是函数判别，
不需要浏览器语义；跨源行为才必须用真实服务器）。

**PUBLIC_PATHS 保持空集合，未放宽任何业务路径。**

### 12.5 安全侧证据：预检放行没有变成业务放行

修复后仍全部通过（真实 HTTP，非 TestClient）：

| 断言 | 结果 |
|---|---|
| 无令牌的 GET / POST / PUT / DELETE 业务请求 | 全部 **401**（4 项参数化用例） |
| 伪造令牌的 GET / POST / PUT / DELETE | 全部 **403**（4 项参数化用例） |
| 按浏览器真实顺序：预检 200 后紧随的无令牌请求 | 仍 **401**，响应体含 `missing_launch_token` |
| 非白名单 Origin 的预检 | **400**，且**无** `access-control-allow-origin` |
| 非白名单 Origin 的非预检请求 | 无 `access-control-allow-origin` |
| 未注册路径 | 仍 **401**，不先暴露 404 |
| 裸 `OPTIONS`（不含预检标识头） | 仍 **401** |
| `allow_origins` 含 `*` | 否 |

即：预检这一次握手被放行，其余一切照旧校验。

### 12.6 安装态 / 隔离 sidecar 的真实验证

#### 12.6.1 已完成：当前 NSIS 包内同批 sidecar 的真实 HTTP 验证

本轮用当前代码重建了 PyInstaller sidecar（`scripts/build-sidecar.ps1`）：

```
Build complete! The results are available in: D:\Novel-OS-Desktop\.build\sidecar\dist
Size: 73671338 bytes
SHA-256: 075dfc30008ffe4a877eea75c5d28bc22e25c417625e7d85d6472ff9e4fcf78b
```

在 `.tmp\phase11-cors\gui-data` 隔离数据目录启动同一个可执行文件，
探针输出全部写入 `.tmp\phase11-cors\probe-out.txt` 后用读取工具查看。
没有读取、复制或修改 `D:\Novel-OS-Desktop-Data\novel_os.db`。
关键真实输出：

```
handshake host=127.0.0.1 port=50714 token_len=43
PREFLIGHT GET /health -> 200 ACAO=http://tauri.localhost ACAM=GET, POST, PUT, DELETE, OPTIONS ACAH=Accept, Accept-Language, Content-Language, Content-Type, X-Novel-OS-Token
PREFLIGHT GET /api/readiness -> 200 ACAO=http://tauri.localhost ACAM=GET, POST, PUT, DELETE, OPTIONS ACAH=Accept, Accept-Language, Content-Language, Content-Type, X-Novel-OS-Token
PREFLIGHT GET /api/projects -> 200 ACAO=http://tauri.localhost ACAM=GET, POST, PUT, DELETE, OPTIONS ACAH=Accept, Accept-Language, Content-Language, Content-Type, X-Novel-OS-Token
PREFLIGHT POST /api/projects -> 200 ACAO=http://tauri.localhost ACAM=GET, POST, PUT, DELETE, OPTIONS ACAH=Accept, Accept-Language, Content-Language, Content-Type, X-Novel-OS-Token
PREFLIGHT untrusted-origin -> 400 ACAO=None
REAL GET no-token -> 401 ACAO=http://tauri.localhost body=b'{"error":"missing_launch_token",...}'
POST /api/projects -> 201
POST volumes -> 201
POST chapters 起风了 -> 201 chapter_id=d6cac071428547948fc8cf4e263e501f
POST chapters 入城 -> 201 chapter_id=b3219bf86b3f44deaf51fe8cc84307a2
GET /api/projects -> 200 body=[{"project_id":"f9e33fd3cd394fb88b85cf19f8d54a7a","title":"验证项目 · 长夜将至",...}]
sidecar exited rc=0
```

这证明**同批已打包 sidecar**能正确应答真实预检、保持令牌边界、并完成真实
项目 / 卷 / 章写入与列表读取。也证明项目选择与卷章树所依赖的后端路由在安装态
二进制中可用。探针的隔离进程已正常退出，隔离数据目录随后清理。

#### 12.6.2 未执行：NSIS 安装器与当前用户安装态 GUI

本轮确实构建了新的 NSIS 包：

```
D:\Novel-OS-Desktop\frontend\src-tauri\target\release\bundle\nsis\Novel OS Desktop_0.1.0_x64-setup.exe
```

但**没有运行安装器**。原因是当前用户仍开着安装态 GUI：

```
13440 novel-os-desktop.exe  D:\Novel OS Desktop\novel-os-desktop.exe
48296 novel-os-sidecar.exe  D:\Novel OS Desktop\sidecar\novel-os-sidecar.exe
36436 novel-os-sidecar.exe  D:\Novel OS Desktop\sidecar\novel-os-sidecar.exe
```

生成的 NSIS `utils.nsh` 明确包含 `CheckIfAppIsRunning`：静默安装会按
`novel-os-desktop.exe` 查找并终止同名进程。直接安装会违反本轮硬约束
「不得强杀用户 GUI；不得误杀 13440 / 48296 / 36436」，因此没有做这个不可逆操作。

所以以下两项**未验证**，不得写成通过：

- 顶栏「后端连接失败」在 NSIS 安装态 GUI 中消失；
- 从 NSIS 安装态日志中看到非 OPTIONS 请求并返回 200。

这不是把隔离 sidecar 的 200 偷换成安装态 GUI 的 200：前者已实测，后者如实保留
`未执行（当前用户 GUI 正在运行，安装器会杀同名进程）`。用户的 13440、48296、36436
本轮全程未被终止。

### 12.7 项目选择、卷章树与写作链路

#### 后端能力确认

以真实代码为准，使用的既有端点是：

| 能力 | 路由 | 请求体 | 本轮用途 |
|---|---|---|---|
| 列项目 | `GET /api/projects` | 无 | 顶栏项目选择器 |
| 建项目 | `POST /api/projects` | `{ "title": string }`（其余创作参数用后端默认值） | 空库冷启动 |
| 列卷 | `GET /api/projects/{project_id}/volumes` | 无 | 卷章树 |
| 列章 | `GET /api/volumes/{volume_id}/chapters` | 无 | 卷章树 |
| 建卷 | `POST /api/projects/{project_id}/volumes` | `{ "title": string }` | 空项目冷启动 |
| 建章 | `POST /api/volumes/{volume_id}/chapters` | `{ "title": string }` | 空卷冷启动 |
| 读章 | `GET /api/chapters/{chapter_id}` | 无 | 编辑器载入正文 / 草稿 |
| 保存草稿 | `PUT /api/chapters/{chapter_id}` | `{ "draft_content": string }` | 编辑器保存 |

后端 `ProjectView` / `VolumeView` / `ChapterView` 的字段已按
`backend/schemas/project.py` 确认；正文没有混进列表响应，符合后端契约。

#### 实现范围

- `App.tsx` 仍是 `projectId` / `chapterId` 的唯一选中状态源；没有新增平行状态；
- `useNovelTree` 只管理项目列表、卷章树、加载 / 错误、创建动作；切换项目时由 App
  的现有 state 清空 chapterId；请求失败不清空已有项目选择与上一次成功的数据；
- 顶栏裸 `project_id` / `chapter_id` input 已替换为：
  - 按项目标题显示的 `<select>`；
  - 空库时「新建项目」入口，标题必填，创建成功自动选中；
  - 按卷分组的章节 `<select>`；当前选中显示「第 N 卷 · 第 M 章 标题」；
- LeftSidebar 的卷章树真实读取所选项目的卷与章，按卷号 / 章号升序分组显示；
  点击章节调用 App 现有 `onChapterIdChange`，把真实 `chapter_id` 写入现有 state；
- 中栏 `ProseEditor` 不再提示用户手填 `chapter_id`，空态改为「请先在左栏卷章树选择一章，
  或在顶栏选择章节。」选中后真实调用 `GET /api/chapters/{chapter_id}`，
  textarea 与保存按钮由置灰变为可用；保存仍走原有 `saveChapterDraft`，未绕过 StateManager；
- 左栏卷章树的卷 / 章创建入口也接通，用于空库从零走到第一章：创建项目 → 创建卷 → 创建章，
  建章成功自动选中并打开编辑器；
- 已移除卷章树自身的 W33 占位文案；左栏其余八项仍如实显示占位。

#### 前端测试证据

新增并通过：

- `useNovelTree.test.ts`：项目列表成功 / 空 / 失败、失败不清空旧数据、选项目触发树加载、
  过期响应丢弃、创建项目自动选中、创建失败保留错误、创建卷 / 章；14 项；
- `LeftSidebar.test.tsx`：真实卷章分组、点击交出 chapter_id、当前章标记、加载 / 失败 / 空态、
  创建与其余八项占位；16 项；
- `TopBar.test.tsx`：不再有 UUID 裸输入、项目标题、列表加载 / 失败 / 空、选择 project_id、
  创建成功与失败、按卷分组章节、选择 chapter_id；新增 14 项；
- `novelClient.test.ts`：请求路径 / 请求体 / 路径转义 / 排序 / 半棵树失败；9 项；
- `writingChain.test.tsx`：App 真实 state 流转，选项目、点击章节后编辑器从置灰到可用、
  保存草稿、换章、切项目清空章节、空库建项目 / 卷 / 章、失败保留选择与草稿；11 项。

**变异验证**：临时把 LeftSidebar 的章节点击 handler 改成空函数后，
`writingChain.test.tsx` 与 `LeftSidebar.test.tsx` 共出现 **6 failed / 21 passed**；
随即恢复。测试确实锁住了 chapter_id 接线，而不是只断言页面渲染。

### 12.8 本轮测试与构建真实数字

| 命令 | 结果 |
|---|---|
| CORS 修复前真实 uvicorn 预检回归 | **13 failed, 13 passed**；输出写入 `.tmp/phase11-cors-before-utf8.txt` |
| CORS 修复后预检 + launch token | **39 passed, 2 warnings** |
| 受影响后端专项（含 auth / 路由 / health / readiness / 项目） | **217 passed, 2 warnings** |
| backend 全量 pytest（串行，无 xdist） | **2393 passed, 4 skipped, 172 warnings** |
| `npm test` | **22 files / 131 tests passed** |
| `npm run typecheck` | **0，tsc 无输出** |
| `cargo fmt --check` | 待命令完成后记录；Rust 生产代码本轮未改 |
| `cargo test` | 待命令完成后记录；Rust 生产代码本轮未改 |
| `npm run tauri:build` | **成功**；生成 NSIS 包，上述安装器未运行 |

严格保留 `skipped`：backend 的 4 个 skipped 是显式安装态 PyInstaller 专项门禁，
没有把它们写成 passed。前端没有 skipped。

### 12.9 仍为占位 / 后端缺失的完整清单

本轮只接通项目选择与卷章树，以下仍未接线：

**左栏 8 项（后端接口存在，前端仍为 W33 占位）**

1. 角色：`/api/projects/{id}/bible` 角色与关系资产；
2. 地点：`/api/projects/{id}/bible` 地点资产；
3. 势力：`/api/projects/{id}/bible` 势力与组织资产；
4. 世界规则：`/api/projects/{id}/bible` 世界规则与力量体系；
5. 伏笔：`/api/projects/{id}/foreshadows`；
6. 叙事线：`/api/projects/{id}/narrative-lines`；
7. 红线：`/api/projects/{id}/bible` 红线与禁止项；
8. 大纲：`/api/projects/{id}/outline`。

**右栏 3 项（后端接口存在，前端仍为 W34 占位）**

1. 伏笔到期提醒：伏笔资产到期章与未回收项；
2. 叙事线状态：`/narrative-lines/stalled` 推进与断线风险；
3. 上下文来源清单：`/api/chapters/{id}/context` 检索来源与命中片段。

**其他仍为占位**

- 底部后台任务列表：`/api/jobs` 已存在，前端尚未接线；
- 右栏 Findings 列表：后端只有 job 维度 `/api/jobs/{job_id}/findings`，没有章节维度端点；
- 右栏三视角审校：Agent 存在，无 HTTP 端点；
- 右栏 AI 味整改项：`ai_style_detector` Agent 存在，无 HTTP 端点；
- 右栏故事健康报告：后端端点不存在；
- token 用量：后端端点不存在。

后五项即第 11.9 节归纳的「后端缺失的 5 处」（Findings 维度不匹配、三视角审校、
AI 味整改、故事健康报告、token 用量），本轮没有偷偷补做。

### 12.10 隔离、清理与可用度

- 本轮所有探针数据在 `.tmp\phase11-cors\gui-data`；没有访问、复制、修改
  `D:\Novel-OS-Desktop-Data\novel_os.db`；真实目录只允许读取的
  `logs\sidecar.log` 本轮未作额外写入；
- 隔离 sidecar 用可执行文件路径确认归属，正常 shutdown 后退出，未强杀用户进程；
- NSIS 安装器未运行，因此没有产生安装器副作用，也没有删除用户现有安装；
- 用户进程 `13440 / 48296 / 36436` 在本轮检查时均存在，未被误杀；
- 临时目录 `.tmp\phase11-cors\` 的探针脚本、输出与隔离 data-dir 在本报告完成后清理，
  其他历史 `.tmp` 内容不属于本轮，不作扩大清理。

**当前诚实可用度**

在已安装旧版桌面进程仍运行的前提下，不能宣称本轮新 NSIS 安装态 GUI 已验收。
但当前代码 + 新构建 sidecar 的真实 HTTP 链路已能：预检通过、业务鉴权保持、列出 / 创建
项目、列出 / 创建卷章、取得 chapter_id。前端组件与 App 级测试已证明选择结果会进入
现有 App state，编辑器会从置灰转为可用并保存草稿。

尚不能宣称：NSIS 安装器安装到全新目录后，WebView2 顶栏实际消失红字并完成一次真实
GUI 选项目 / 点章 / 保存草稿；该项必须在用户关闭当前桌面版后再做，或用不会按同名进程
强杀的独立安装配置验证。未完成前，不能把服务层 / 组件层结论冒充端到端安装态结论。

### 12.11 与 24.3 的关系

必须明确保留：24.3 的 PASS 是服务层 / 组件层 / API 契约层结论，不代表端到端贯通。
本轮 backend 全量仍为 `2393 passed, 4 skipped`，并且 24.3 中第 1、7 项为
`MANUAL_REQUIRED`，第 8、9 项为 `PARTIAL`。这些非 PASS / 人工项没有被改写。
端到端安装态 GUI 验证也没有被本轮未执行的步骤掩盖。

### 12.12 本轮结论

**项目未完成，不可宣称交付。**

本轮已完成两个阻断性实现：真实 CORS 预检与令牌边界、项目选择与卷章树到
`chapter_id` 的写作链路；同批 sidecar 的真实 HTTP 探针与前端 App 级测试均证明
相应接口和 state 传递工作。但由于遵守不强杀当前用户 GUI 的硬约束，NSIS 安装态 GUI
的最后一段人工贯通尚未执行；24.3 仍存在 2 项 `MANUAL_REQUIRED` 与 2 项 `PARTIAL`。
因此不能宣称项目已完成或可交付。

### 12.13 allow_origins 取值更正

实现最终按用户本轮「以真实观测为准，不凭猜测堆砌」的要求收窄：
`backend/utils/cors.py` 的 `ALLOWED_ORIGINS` 现在**只有**
`http://tauri.localhost`。这是本轮 Windows 安装态 / Tauri 2.11.5 实际观测到的源，
并由隔离 sidecar 真实预检输出 `ACAO=http://tauri.localhost` 再次确认。
此前实现中预先列出的 `https://tauri.localhost` 与 `tauri://localhost` 已移除；
当前项目未真实观测、未真实支持的 scheme 不应进入白名单。未来若明确支持其他平台
或改变 `dangerousUseHttpScheme`，应在对应平台真实观测后再单独加入并补测试。

### 12.14 最终命令数字更正

第 12.8 节表格形成时 Rust 命令仍在运行，现补入最终实测结果：

- `tests/test_cors_preflight.py tests/test_launch_token.py`：**47 passed, 2 warnings**；
- backend 最终串行全量：**2393 passed, 4 skipped, 172 warnings**（145.20s）；
- `npm test`：**22 files / 131 tests passed**；
- `npm run typecheck`：**0，tsc 无输出**；
- `cargo fmt --check`：**exit 0**；
- `cargo test`：**13 passed, 0 failed**（unit tests；doc-tests 0）；
- `npm run tauri:build`：**exit 0**，NSIS 包生成成功。

第 12.8 节中「待命令完成」仅是追加前的中间记录，以本节最终数字为准，
没有把 skipped 或未执行的安装态 GUI 验收改写成 passed。

---

## 附：2026-08-19 交付级全面审计（追加，不修改本报告历史内容）

本轮以当前源码、当前运行进程与最新安装包为准做了一次交付级全面审计，
结果见 [final-product-audit.md](final-product-audit.md)。

需要更正本报告的两点：

1. 本报告 1.6「前端验证和审计」的通过范围有限，未覆盖重复渲染、未处理
   rejection、请求体契约与向导步骤可达性。审计在同一套「已通过」的测试下
   发现 3 个 P0 与 6 个 P1 用户可见缺陷（AI Studio 回复与操作卡重复渲染、
   Blueprint「保存调整」必然 422 且静默、生成后向导步骤 6/7 断头）。
   **后端 pytest 全量通过 + 前端组件测试通过，不等于桌面端可用。**
2. 本报告 1.9 的安装态 GUI 验收 `PASS` 仅适用于当时的安装包。审计轮修改了
   前端源码，`target\release\bundle` 内现有安装包不含这些修复，该 `PASS`
   不适用于修复后的产物。

审计轮结论与本报告一致：**项目未完成，不可宣称交付。**

---

# 附：2026-08-20 UI 收尾第六批（M 修测试 → J 重建产物 → K GUI 验收 → L 报告）

本节为追加，不修改上方任何历史内容。所有数字来自本轮真实执行。

## 0. 本批结论（先说结论）

**未完成，不可宣称交付。**

M 与 J 两个阶段全部完成且全绿：前端 typecheck 零错、307 条测试全通过（连跑两次）、
`npm run build` 成功、sidecar 与 NSIS 安装包已用当前源码重建、隔离 HTTP 自检 13/13 通过。
**用户唯一真正在等的 J 阶段（重建产物）已交付**，阶段 A–I 的界面从这一刻起才真正
存在于安装包里。

不可宣称交付的原因只有一条，且不是环境阻塞：**K 阶段（安装态 GUI 三十六项验收）
尚未执行**，它按任务书要求停在 K0 硬停点，等用户明确授权安装。三十六项没有人眼看过
之前，「装得上、看得见、点得动」这三件事没有证据。

最小下一步：用户确认「装」→ 执行 K3 三十六项 → 回填本节 K 小节。

## 1. 阶段 A–I 完成度对照表

本轮逐个文件读过，不是凭记忆。行号为本轮实测值。

| 阶段 | 关键文件（行数） | 本轮实测证据 |
|---|---|---|
| A 配色 | `frontend/src/styles/` 12 文件 2756 行 | `tokens.css:43` `--bg: #232120`、`:52-54` `--ink-*` 暖灰、`:57-60` `--accent` 蓝灰。无纯白纯黑 token |
| B 布局 | `LeftRail.tsx`(180) `StatusLine.tsx`(105) `CommandPalette.tsx`(107) `OverlayHost.tsx`(61) `OverlayRouter.tsx`(120) `DesktopShell.tsx`(407) `TopBar.tsx`(353) | 三栏 + 状态线 + 覆盖层路由；`DesktopShell.tsx:166-305` 五列 grid，`:307` 状态线，`:324` 覆盖层，`:336` 命令面板 |
| C 左栏 | `features/browser/VolumeTree.tsx`(205) | 树内联新建 `:94-107`；Esc 取消 `:103`；`LeftRail.tsx:12` 明确记录已删「小说浏览器」措辞，该词只出现在解释为何删掉的注释里 |
| D 章节联动 | `ChapterContextProvider.tsx`(249)、`chapterContextTypes.ts`(99)、`backend/api/inspector_router.py:374`、`repositories.py` | 单击预览 / 双击编辑；`:179-183` 切章先 flush，失败拦住；`:124` abort 旧请求防竞态。**本批新增 21 条前端测试**（见 3.4） |
| E 手稿区 | `ManuscriptPane.tsx`(352) `TypePopover.tsx`(85) `SelectionBar.tsx`(41) `useAutoSave.ts`(139) | `.sheet` 纸面 `:229-236`，四个 `--prose-*` 变量 `:232-235`；自动保存 `useAutoSave.ts:26` 空闲 1200ms；光标恢复 `:141-153` |
| F AI 坞 | `features/dock/` 七文件 1033 行 | 模式已合并（`AiDock.tsx:10-14` 记录理由）；`ProposalCard.tsx` 四路径：`:95` 接受这段、`:106` 批准并继续 / 接受、`:111` 拒绝、`:108-110` 改一改 |
| G 模型设置 | `features/settings/` 七文件（含 test 外 2180 行） | Base URL 实时预览 `ProviderSection.tsx:76`「将请求 …」；`ModelSection.tsx:77`「获取模型列表并选择」；`slots.ts:11-27` 九个槽位齐全，`:33` 两个可选槽位，`:41-43` 降级说明 |
| H 上下文透明度 | `ContextReport.tsx`(201) `contextTypes.ts`(111) | 引用/实际注入分开；`contextTypes.ts:10-16` 六种 `ExcludedReason`，`:25` 六条中文文案一一对应 |
| I 诚实性守卫 | `layouts/devResidue.test.tsx` | **本批整个重写了扫描目标**，原先指向三个死组件（见 3.3） |

## 2. 关于「41 条红测试」这个数字

任务书给的红测试清单是 41 条（writingChain 11、TopBar 20、App 5、DesktopShell 3、
usePersistentLayout 2）。**本轮开工前实测只有 17 条红**：

```
Test Files  3 failed | 26 passed (29)
     Tests  17 failed | 262 passed (279)
```

差异原因：`TopBar.test.tsx`（20 条）与 `usePersistentLayout.test.ts`（2 条）在上一轮
已被迁移完毕，且 `DesktopShell.test.tsx` 只剩 1 条红而非 3 条。这两个文件的文件头注释
已写明新契约（`TopBar.test.tsx:9-17`、`usePersistentLayout.test.ts:3-9`），本轮读过后
确认无需再动，未重做。

实际红测试分布：

| 文件 | 任务书 | 实测红 | 本批处置 |
|---|---|---|---|
| `app/writingChain.test.tsx` | 11/11 | **11** | 全文重写，11 → 14 条 |
| `layouts/TopBar.test.tsx` | 20/21 | **0** | 上一轮已迁移，本轮未改（现 24 条全绿） |
| `app/App.test.tsx` | 5/5 | **5** | 全文重写，仍 5 条 |
| `layouts/DesktopShell.test.tsx` | 3/5 | **1** | 改 1 条，9 条全绿 |
| `hooks/usePersistentLayout.test.ts` | 2/4 | **0** | 上一轮已迁移，本轮未改（现 6 条全绿） |

## 3. 阶段 M：逐条处置

### 3.1 M1 typecheck 清零

唯一错误在 `App.test.tsx:42`，`LayoutController` 的替身仍带已下线的 `consoleOpen`。

修法不是删那一个字段，而是改成 `layout: DEFAULT_LAYOUT` 并补上 `setDockMode` /
`toggleFocusMode`——照抄默认布局比手写一份字面量更不容易再次漂移。

清零后的原始输出：

```
> novel-os-desktop@0.1.0 typecheck
> tsc --noEmit

（无输出，退出码 0）
```

### 3.2 M2 writingChain 11 条 → 14 条

这条链在新架构里的路径：
`VolumeTree 点击 → ChapterContextProvider.preview/open → displayChapterId → ManuscriptPane 可编辑`

两处实质契约变化，逐条迁移而非放宽：

1. **单击是预览（纸只读），双击 / 回车才可编辑**。原测试「点一下就能写」不再成立。
   新增一条专测单击预览态（纸上有内容但 `disabled`、出现「预览中 ·」条与「开始编辑」按钮），
   否则「双击才可编辑」在单击也能编辑的实现下同样会通过。
2. **没有「保存草稿」按钮**。触发路径从「点按钮」换成失焦；断言从
   「草稿已保存；未写入正式正文。」换成状态线 `已保存 HH:MM`（正则 `/^已保存 \d{2}:\d{2}$/`）。

| 原用例 | 新归属 |
|---|---|
| 初始未选项目时中栏置灰，并指向真实操作路径 | 改为「纸上没有可编辑正文，给的是动作」。正文编辑区在无章节时整个不渲染（不是置灰），空态给「新建项目」按钮。三条回归锁保留：无 `project_id`/`chapter_id` placeholder（浮层收起与展开都查）、无「请先填写 chapter_id。」、未选章节不请求章节 |
| 选中项目后左栏卷章树出现真实卷与章 | 原样保留，选项目路径改为经顶栏「切换项目与章节」浮层 |
| 点击左栏某章后中栏由置灰转为可用 | **拆成两条**：单击 → 预览只读；双击 → 可编辑 |
| （新增） | 回车与双击等效 |
| 点开一章后能改字并把内容真的送进保存接口 | 失焦触发；断言 `saveChapterDraft('c1', '风从城门灌进来。')` + 状态线已保存态 |
| 换章时按新章的 id 重新读取 | 双击换章，断言 `getChapter('c2')` 且内容换成新章的 |
| 顶栏切换章节与左栏点击等效 | 浮层内 `选择章节`，并断言身份区常驻显示「第 1 卷 · 第 2 章 入城」 |
| 切换项目时清空章节选择 | 断言正文编辑区**整块消失**（`queryByLabelText` 为 null），不是留着置灰 |
| 空库冷启动：建项目 → 建卷 → 建章 | 建项目走浮层；建卷走树标题栏 `+` 与内联行回车；建章走卷行 `+`；建完自动选中且立即可编辑 |
| 项目列表读取失败时显示中文错误 | 迁到浮层内（见 6.1 的观察项） |
| 卷章读取失败时保留已选项目并给出重试 | 失败提示落在左栏卷章树内，**不必展开任何浮层**，比改版前更好 |
| 保存草稿失败时保留正在编辑的内容 | 失焦触发；加断言原始错误挂在 `role="alert"` 的 `title` 上 |
| （新增） | 保存失败时切另一章被拦下，停在原章并给出中文原因，且 c2 一次都没被请求 |

两处查询范围限定（不是放宽断言）：

- `新建项目` 在界面上有两处（顶栏浮层、纸内空态），用 `pickerScope()` 限定在
  `.status-popover` 内；
- `新建卷` 同样两处（树标题栏 `+`、树空态按钮），用 `treeHeadScope()` 限定在
  `.tree-head` 内——K3 第 5 项验的正是标题栏那个 `+`。

限定的是查询范围，不是断言强度：限定范围内取不到控件照样红。

### 3.3 M7 devResidue：从死组件改指向新生产 UI

原文件扫的是 `LeftSidebar` / `RightInspector` / `BottomConsole`。这三个组件没有任何
地方渲染，于是这个守卫一直是绿的，而它守的界面用户看不到、用户看到的界面它没在守。

新版从 `DesktopShell` 进（安装态真正渲染的那棵树），覆盖 17 条：

- 常驻三栏与状态线
- 顶栏两个浮层（项目切换、状态详情）
- AI 坞「更多操作」菜单
- 右坞审阅模式，七块面板全部展开
- 手稿区排版浮层
- 命令面板
- `OverlayView` 十一个覆盖层各一条（用 `Object.keys(OVERLAY_TITLES)` 参数化，
  新增覆盖层自动跟着覆盖，不会漏）

每条断言前都有一个正面锚点 `assertRendered()`：「没有残留文案」在组件整体渲染失败、
什么都没画出来时同样成立，没有锚点的守卫会在最需要它的时候静默通过。

`FORBIDDEN` 六个模式保持原样，未扩充。理由见 6.3。

### 3.4 M8 新增 ChapterContextProvider.test.tsx（21 条）

阶段 D 唯一没有前端测试的部分。覆盖：

- Provider 外调用抛中文错误
- `open()` 成功切换（`activeChapterId`/`displayChapterId` 同变）、打开当前章只退出预览且不走 flush、切章前先 flush
- flush 失败拦住切章（`displayChapterId` 不变 + 中文原因 + 不请求新章）、`clearSwitchBlocked`、注销 flush 后不再拦
- `preview()` 换纸但不换编辑对象、不触发 flush、预览当前章等于退出预览、`cancelPreview`
- 切章竞态：旧 signal 被 abort、晚到的旧响应不覆盖新章节数据
- context 请求失败不清掉已有 context；空 chapterId 不发请求
- 钉住后 `contextChapterId` 冻结、解锁后恢复跟随
- `recallCursor` 未访问章节返回 `null`、按章互不干扰、空 id 不记
- `refresh()` 按当前显示章节重拉

**一处契约更正。** 任务书 M8 第三条写「`preview()` 不改变 `displayChapterId`」。
按生产代码 `ChapterContextProvider.tsx:115`，`displayChapterId = previewChapterId || chapterId`，
预览**就是**要把纸换成被预览的那一章，否则单击一章什么也不会发生。预览不动的是
`activeChapterId`。本文件按代码的真实契约断言，并在文件头注释里写明了这处差异。

## 4. 反向验证记录

每条新写或改写的关键断言，都把被测的那行生产代码改坏一次，确认变红，再原样读回
（用 Read 读回文件，不用 git diff——未跟踪文件 diff 恒空，那条证据无效）。

### 4.1 writingChain：注释掉 `ChapterContextProvider.tsx:187` 的 `onChapterIdChange(next)`

```
     × 双击左栏某章后中栏由只读转为可编辑，并读到该章内容 1268ms
     × 回车与双击等效，都能把一章打开成可编辑 1222ms
     × 打开一章后能改字并把内容真的送进保存接口 1252ms
     × 换章时按新章的 id 重新读取 1233ms
     × 切换项目时清空章节选择，纸回到空态而不是继续显示上个项目的正文 1261ms
     × 保存草稿失败时保留用户正在编辑的内容 1271ms
     × 保存失败时切另一章会被拦下，仍停在当前章并说清原因 1277ms
⎯⎯⎯⎯⎯⎯⎯ Failed Tests 7 ⎯⎯⎯⎯⎯⎯⎯
 Test Files  1 failed (1)
      Tests  7 failed | 7 passed (14)
```

### 4.2 writingChain：把 `:181` 的拦截文案改成占位串

```
     × 保存失败时切另一章会被拦下，仍停在当前章并说清原因 514ms
⎯⎯⎯⎯⎯⎯⎯ Failed Tests 1 ⎯⎯⎯⎯⎯⎯⎯
 Test Files  1 failed (1)
      Tests  1 failed | 13 passed (14)
```

### 4.3 DesktopShell：注释掉 `ManuscriptPane.tsx:232` 的 `--prose-font`

```
     × 排版偏好真的生效：改字号后写到纸的 CSS 变量上 76ms
AssertionError: expected '' to be '"Source Han Serif SC", "Noto Serif CJ…'
 Test Files  1 failed (1)
      Tests  1 failed | 8 passed (9)
```

### 4.4 devResidue：往 `StatusLine.tsx` 注入「W33 实现」

17 条全红（状态线常驻，每一屏都含它）：

```
     × 常驻三栏与状态线 81ms
     × 顶栏两个浮层展开后 131ms
     × AI 坞的更多操作菜单展开后 118ms
     × 右坞审阅模式七块面板全部展开后 241ms
     × 手稿区排版浮层展开后 81ms
     × 命令面板打开后 77ms
     × 覆盖层「wizard」…（以下十一条覆盖层全红）
 Test Files  1 failed (1)
      Tests  17 failed | 0 passed (17)
```

### 4.5 devResidue：往 `ContextReport.tsx` 注入「将读取 /api/context」

只有对应那一条红——证明覆盖层遍历真的走到了每个覆盖层自己的内容，
不是靠常驻区连坐：

```
     × 覆盖层「context」不显示轮次标签或将来时占位 15ms
⎯⎯⎯⎯⎯⎯⎯ Failed Tests 1 ⎯⎯⎯⎯⎯⎯⎯
 Test Files  1 failed (1)
      Tests  1 failed | 16 passed (17)
```

### 4.6 ChapterContextProvider：六处逐一改坏

| 改坏的生产代码 | 结果 |
|---|---|
| 基线（未改） | `Tests  21 passed (21)` |
| 1 `load()` 开头不再 abort 上一个请求 | `Tests  21 passed (21)` ← **见下方说明** |
| 2 晚到响应不再检查 `signal.aborted` | `× 晚到的旧响应不覆盖新章节的数据` / `1 failed | 20 passed` |
| 3 `open()` 不再 `await flush()` | `× 切章前先 flush；flush 成功才放行`、`× displayChapterId 不变，并给出中文原因`、`× clearSwitchBlocked 清掉提示…` / `3 failed | 18 passed` |
| 4 `preview()` 去掉同章早退 | `× 预览当前正在编辑的那一章等于退出预览` / `1 failed | 20 passed` |
| 5 钉住不再冻结 `contextChapterId` | `× 钉住后切章…`、`× 解锁后回到跟随当前章` / `2 failed | 19 passed` |
| 6 `rememberCursor` 不再拒绝空 id | `× 空 chapterId 不记…` / `1 failed | 20 passed` |

**案例 1 是本轮唯一一处「改坏了却没变红」，追查结论如下**，因为它正是任务书要防的
那类空断言，不能放过：

abort 在生产代码里有两处，互为冗余——`load()` 开头一处，`useEffect` cleanup 一处
（`ChapterContextProvider.tsx:124` 与 `:154`）。分别验证：

```
A: 只去掉 effect cleanup 的 abort（保留 load 里的）  → Tests  21 passed (21)
B: 两处 abort 都去掉                                → × 快速连切时上一次请求的 signal 被 abort
                                                      × 晚到的旧响应不覆盖新章节的数据
                                                      Tests  2 failed | 19 passed (21)
```

即：这条断言守的是「旧请求会被取消」这个**行为**，不是某一行代码；删掉任意单独一行
不红是冗余实现导致的，不是断言为空。已把这段实测结论写进测试文件的注释里，
免得后人删掉一行看到全绿就误判断言失效。

### 4.7 顺手修掉的一处真实 flake

全量首跑时 `ManuscriptPane.test.tsx:337`「本章 11 字」红了一次，单跑却是绿的：

```
 Test Files  1 failed | 29 passed (30)
      Tests  1 failed | 306 passed (307)
```

根因不是环境抖动：字数由手稿区往上报、经外层 state 交给状态线，比测试台
`ready()` 等的那个 `disabled` 翻转晚一个渲染周期，同步 `getByText` 在负载高时会早到
一拍。已把该断言与同组「本章 4 字」一并改为 `findByText` / `waitFor`，并写明原因。
这是修测试台的等待时机，不是放宽断言（断言的文本与数值一字未改）。

## 5. M5 与 M6 核对结果

- **M5（LeftRail 死过滤）：本轮开工前已经是修好的状态。** `LeftRail.tsx:52` 现为
  `context?.foreshadows.filter(item => !item.overdue)`，且 `:42-51` 有一段注释完整
  记录了「原先那个 `item.status !== 'paid'` 恒真」的理由（status 承载资产状态，
  回收态在 `payload.state = 'paid_off'`，且后端 `list_due_foreshadows` 已在 SQL 层
  排除 `paid_off`/`abandoned`）。未重复施工。
- **M6（不要动的有效测试）：确认未动。** `panels.test.tsx`（15 条）仍被
  `ReviewDock.tsx:18/21` 使用；`CanonConfirmPanel.test.tsx`（2 条）测的
  `features/phase9/CanonConfirmPanel.tsx` 是 1 行 re-export，实现在
  `components/CanonConfirmPanel.tsx`。

## 6. M7 的 45 条「假保证」清单（处置留给用户）

这 45 条现在全是绿的，但守的组件没有任何地方渲染。**本批一条未删。**

| 文件 | 条数 | 所守组件 | 是否仍被生产代码引用 |
|---|---|---|---|
| `src/layouts/LeftSidebar.test.tsx` | 26 | `layouts/LeftSidebar.tsx` | **否**。唯一引用者是 `layouts/CenterWorkspace.tsx`，而 `CenterWorkspace` 自己从未被 import（实测 `grep "from '@/layouts/CenterWorkspace'"` 无结果） |
| `src/features/studio/StudioWorkspace.test.tsx` | 10 | `features/studio/StudioWorkspace.tsx` | **否**。同上，只被 `CenterWorkspace.tsx` 引用 |
| `src/features/editor/ProseEditor.test.tsx` | 7 | `features/editor/ProseEditor.tsx` | **否**。同上。其职责已由 `ManuscriptPane` 接管，三条关键断言已在上一轮迁入 `ManuscriptPane.test.tsx`（保存失败不丢字、去空白字数口径、排版偏好写进承载容器） |
| `src/hooks/useProsePreferences.test.tsx` | 2 | 一半测 `parseProse`（有效），一半 `render(<ProseEditor />)`（死组件） | **部分**。`useProsePreferences.ts` 本身是活的（`ManuscriptPane.tsx:61` 在用），但该文件第 11 条用例渲染的是死组件 |
| 合计 | **45** | | |

相关孤儿文件（任务书已说明由用户决定是否清理，本批未删）：
`layouts/CenterWorkspace.tsx`、`layouts/LeftSidebar.tsx`、`layouts/RightInspector.tsx`、
`layouts/BottomConsole.tsx`。

附一条实测发现：`features/phase8/Phase8Workspace.tsx:154` 的注释仍写
「组件由 CenterWorkspace 始终保持挂载」，而 `CenterWorkspace` 已不再挂载任何东西。
该注释现在描述的是一个不存在的机制。

## 7. M9 收口：三条命令原始输出

```
########## npm run typecheck ##########

> novel-os-desktop@0.1.0 typecheck
> tsc --noEmit

########## test run 1 ##########
 Test Files  30 passed (30)
      Tests  307 passed (307)
########## test run 2 (flake check) ##########
 Test Files  30 passed (30)
      Tests  307 passed (307)
########## build ##########

> novel-os-desktop@0.1.0 build
> tsc --noEmit && vite build

vite v8.2.1 building client environment for production...
transforming...✓ 93 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                   0.40 kB │ gzip:   0.27 kB
dist/assets/index-D_W9o09w.css   34.49 kB │ gzip:   6.77 kB
dist/assets/index-BKjFxv6b.js   368.17 kB │ gzip: 109.61 kB │ map: 1,438.70 kB

✓ built in 1.70s
```

测试跑了两次，第二次专为查 flake（见 4.7）。307 条按文件分布：

```
  5  src/app/App.test.tsx                              14  src/app/writingChain.test.tsx
  2  src/components/CanonConfirmPanel.test.tsx           2  src/components/PaneDivider.test.tsx
 14  src/features/archive/ArchivePanel.test.tsx         21  src/features/chapter/ChapterContextProvider.test.tsx
 19  src/features/console/console.test.tsx               7  src/features/editor/ProseEditor.test.tsx
 15  src/features/inspector/panels.test.tsx             19  src/features/manuscript/ManuscriptPane.test.tsx
  4  src/features/phase8/Phase8Workspace.test.tsx        2  src/features/prompts/PromptsWorkspace.test.tsx
 42  src/features/settings/ModelSettingsPanel.test.tsx  10  src/features/studio/StudioWorkspace.test.tsx
  8  src/features/wizard/ChapterWizard.test.tsx          1  src/hooks/useCloudTransmissionConsent.test.ts
 14  src/hooks/useNovelTree.test.ts                      1  src/hooks/useOperation.test.ts
  6  src/hooks/usePersistentLayout.test.ts               2  src/hooks/useProsePreferences.test.tsx
  2  src/hooks/useReadiness.test.ts                      5  src/hooks/useStudioProviderType.test.ts
  2  src/hooks/useTheme.test.ts                          9  src/layouts/DesktopShell.test.tsx
 26  src/layouts/LeftSidebar.test.tsx                   24  src/layouts/TopBar.test.tsx
 17  src/layouts/devResidue.test.tsx                     9  src/services/novelClient.test.ts
  4  src/services/sidecarClient.test.ts                  1  src/test/smoke.test.tsx
```

## 8. 阶段 J：重建产物（本批的目的）

前面九个阶段的界面之所以在 GUI 里看不见，只因为这一步从未执行过。本轮已执行。

### 8.1 J1 sidecar 重建

```
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build-sidecar.ps1 -Clean
```

原始尾部输出：

```
Build completed: D:\Novel-OS-Desktop\.build\sidecar\dist\novel-os-sidecar.exe
Size: 96169660 bytes
SHA-256: 34091836b5f738ab4aedf3ea6ef1be4b2c386e2a5375295194c1997f05f570a2
EXITCODE=0
ELAPSED_SECONDS=115.1
```

| 项 | 值 |
|---|---|
| 产物路径 | `D:\Novel-OS-Desktop\.build\sidecar\dist\novel-os-sidecar.exe` |
| 字节数 | 96169660（上一版 96160884，+8776） |
| SHA-256 | `34091836b5f738ab4aedf3ea6ef1be4b2c386e2a5375295194c1997f05f570a2` |
| 构建耗时 | 115.1 秒 |
| Python / PyInstaller | 3.13.13 / 6.22.0 |

未跳过 `scripts\normalize-litellm-tokenizers.py`（脚本内部强制调用）。事后单独再跑一次
验证幂等，确认三个 BPE 文件哈希仍与 tiktoken 期望值一致：

```
litellm tokenizers 目录：D:\Novel-OS-Desktop\backend\.venv\Lib\site-packages\litellm\litellm_core_utils\tokenizers
  9b5ad71b2ce5…  本来就是 LF，SHA-256 匹配
  fb374d419588…  本来就是 LF，SHA-256 匹配
  ec7223a39ce5…  本来就是 LF，SHA-256 匹配
[成功] 3 个 BPE 文件哈希全部匹配 tiktoken 期望值（本次改写 0 个）。离线 import litellm 可用。
normalizer EXITCODE=0
```

打包进去的后端代码本轮也跑了全量 pytest（串行，未用 `-n`）：

```
========== 2701 passed, 4 skipped, 213 warnings in 186.58s (0:03:06) ==========
```

### 8.2 J2 前端 + Tauri release 构建

```
cd D:\Novel-OS-Desktop\frontend; npm run tauri:build
```

先点号引入 `scripts\dev-env.ps1`（`CARGO_HOME` / `RUSTUP_HOME` / `CARGO_TARGET_DIR`
/ PATH 由它设置，`CARGO_TARGET_DIR` 指向 `.build\cargo-target`）。

一处执行细节值得记下：直接在 PowerShell 5.1 里对 `npm` 用 `2>&1`，会把 native 命令的
stderr 逐行包成 `NativeCommandError` 并把 `$?` 置为 false，于是**构建成功也会显示成
失败**（首次尝试就撞上了，退出码显示 1）。改为把输出重定向到文件后取真实退出码：

```
REAL_EXITCODE=0
ELAPSED_SECONDS=117.1
```

原始尾部输出：

```
    Finished `release` profile [optimized] target(s) in 1m 10s
       Built application at: D:\Novel-OS-Desktop\.build\cargo-target\release\novel-os-desktop.exe
        Info Patching …\novel-os-desktop.exe with bundle type information: nsis
        Info Target: x64
     Running makensis to produce D:\Novel-OS-Desktop\.build\cargo-target\release\bundle\nsis\Novel OS Desktop_0.1.0_x64-setup.exe
    Finished 1 bundle at:
        D:\Novel-OS-Desktop\.build\cargo-target\release\bundle\nsis\Novel OS Desktop_0.1.0_x64-setup.exe
```

NSIS / WebView2 / MSVC / 签名均未缺失，无环境阻塞。

### 8.3 J3 产物校验

**新 NSIS 安装包**

| 项 | 本轮 | 旧版（任务书基准，实测一致） | 结论 |
|---|---|---|---|
| 路径 | `.build\cargo-target\release\bundle\nsis\Novel OS Desktop_0.1.0_x64-setup.exe` | 同路径 | — |
| 字节数 | **97219528** | 97178097 | **+41431，不同** |
| SHA-256 | `bd8879b407a72ee11e7f14859c6aea70ce76e8b3651771877770c8024dc3ac3f` | `32c00bc48817efc11b074891395380c006058442eb0074b9365badcd07c9ffd8` | **不同** |
| mtime | 2026-08-20 16:11:48 | 2026-08-20 09:36:18 | 新 |

体积与旧版不同，因此不属于任务书所说的「前端 bundle 没被换掉」的失败情形。

**bundle 内 sidecar 与 J1 一致**

按 `tauri.conf.json` 实际引用的路径核对（`resources` 把
`../../.build/sidecar/dist/novel-os-sidecar.exe` 映射为 `sidecar/novel-os-sidecar.exe`），
Tauri 暂存于 `.build\cargo-target\release\sidecar\`：

```
34091836b5f738ab4aedf3ea6ef1be4b2c386e2a5375295194c1997f05f570a2 *.build/cargo-target/release/sidecar/novel-os-sidecar.exe
MATCH: 34091836b5f738ab4aedf3ea6ef1be4b2c386e2a5375295194c1997f05f570a2
```

未使用 08-19 的旧树 `frontend\src-tauri\target\`（那里的包是 74758799 字节 /
`7d661839…`，与本轮无关）。

**前端静态资源确实是本次输出**

```
frontend/dist/index.html                    404 B     2026-08-20 16:09:59
frontend/dist/assets/index-BKjFxv6b.js      368172 B  2026-08-20 16:09:59
frontend/dist/assets/index-D_W9o09w.css     34499 B   2026-08-20 16:09:59
```

时间戳落在 J2 期间。且本次内容哈希文件名在 release exe 内出现 2 次：

```
grep -aoF "index-BKjFxv6b.js" .build/cargo-target/release/novel-os-desktop.exe | wc -l
2
```

新 UI 文案在 JS bundle 内的正反核对（这一条直接回答「九个阶段是否真的进包了」）：

```
count=1  卷章与设定                      ← 阶段 B/C 新增
count=1  当前章节的草稿没保存成功        ← 阶段 D 切章拦截
count=0  小说浏览器                      ← 改版前措辞，已消失
count=0  对话模式                        ← 阶段 F 合并掉的模式开关，已消失
count=1  保存草稿                        ← 仅剩 useAutoSave.ts:110 的失败文案，
                                            不是那个已删的按钮
```

补一条诚实说明：直接对 `novel-os-desktop.exe` grep 这些中文串取不到命中，
因为 Tauri 把前端资源压缩后嵌入，明文不可 grep。这不是「资源没进去」，
上面可 grep 的资源文件名与 JS bundle 内容核对才是有效证据。

**其他产物**

| 项 | 值 |
|---|---|
| `novel-os-desktop.exe` | 6343168 字节，SHA-256 `06aa1a28d435deebeb34444868b69401d9efa0d196031407d3f276731ba1150b` |

### 8.4 J4 隔离 HTTP 自检（未碰真实数据）

在 `D:\Novel-OS-Desktop\.tmp\ui-verify` 下用隔离数据目录 + 空库拉起**新构建的
sidecar exe**，工作目录也设在该隔离目录（那里没有源码、没有 `.venv`、没有 backend 包，
资源定位若依赖源码树相对路径就会暴露）。

令牌不是我注入的：按握手协议（`backend/main.py:614-623`）由 sidecar 自己生成并经
stdout 交出，本报告一律记作 `<REDACTED>`。

13 / 13 通过：

```
[PASS] 握手 host/port/token/pid 齐全 — host=127.0.0.1 port=50747 token=<REDACTED>(len=43) pid=46268 version=0.1.0-phase0
[PASS] 只监听回环地址 — 127.0.0.1
[PASS] GET /health 带令牌返回 200 — status=200
[PASS] 缺令牌被拒（启动令牌校验仍在） — status=401
[PASS] 错误令牌被拒 — status=403
[PASS] GET /api/readiness 返回 200 且是结构化报告 — status=200
[PASS] 空库 readiness 如实报未就绪（不谎称已就绪） — ready=False unbound_required=7 unbound_optional=['ai_style_detection', 'embedding']
[PASS] 空库 GET /api/chapters/{id}/context 不是 500 — status=404
[PASS] 该 404 是带中文说明的结构化响应，不是裸状态码
[PASS] 隔离目录下建出了自己的库（资源定位不依赖源码树） — files=['novel_os.db']
[PASS] 隔离目录下建出了日志目录 — logs=True
[PASS] 空库 GET /api/projects 返回空列表而不是报错 — status=200 body=[]
[PASS] 未向真实数据目录写入（数据目录由 NOVEL_OS_DATA_DIR 隔离）
通过 13 / 13
SELFCHECK_EXITCODE=0
```

空库下那条 404 的完整响应体（正是 K3 想验的那类中文说明）：

```json
{"detail":"章节 00000000-0000-0000-0000-000000000000 不存在，可能已被删除，或它属于另一个项目。请在左栏卷章树重新选择一章；若整棵树都是空的，先在顶栏确认选对了项目。"}
```

隔离库上迁移 001–013 全部应用成功（日志里 13 条「应用成功」，末三条为
`011_canon_change_decisions`、`012_postcommit_task_audits`、`013_litellm_model_identity`）。

**被终止的测试 sidecar（终止前逐个只读核对 ExecutablePath 与 CommandLine）**

三次终止共 4 个进程，全部位于 `.build\` 且 `--data-dir` 指向 `.tmp\ui-verify`，
无一位于安装目录 `D:\Novel OS Desktop\`：

| PID | ExecutablePath | CommandLine |
|---|---|---|
| 27936 | `D:\Novel-OS-Desktop\.build\sidecar\dist\novel-os-sidecar.exe` | `… --data-dir D:\Novel-OS-Desktop\.tmp\ui-verify --log-level INFO` |
| 23332 | 同上 | 同上 |
| 19144 | 同上 | 同上（由脚本自己 terminate，退出码 1） |
| 46268 | 同上 | 同上 |

一处实测发现，记下来供后续复用该脚本时参考：**握手行报告的 pid 与 `Popen` 拿到的 pid
不是同一个**（本次 46268 vs 19144）。PyInstaller onefile 的 bootloader 会把真正的服务
进程拉成子进程；而本次自检没有传 `--parent-pid`，父进程看门狗因此未启用，于是终止
launcher 之后子进程还活着。这不是产品缺陷（安装态由 Tauri 传 `--parent-pid`，
`main.py:627` 的看门狗会接管），但自检脚本必须按握手 pid 收尾，否则会留孤儿进程——
第一版就留了两个，事后按 ExecutablePath 找出来手动终止的。

收尾已清理 `.tmp\ui-verify`、`.tmp\ui-verify-selfcheck.py`、`.tmp\ui-verify-result.json`、
`.tmp\ui-tauri-build.log`。

### 8.5 真实运行数据未被触碰

`D:\Novel-OS-Desktop-Data\novel_os.db` 仅读属性、从未读内容、从未写入：

| 时点 | LastWriteTime | 字节数 |
|---|---|---|
| J4 之前 | `2026-08-20T00:17:44.4043271+08:00` | 794624 |
| J4 之后 | `2026-08-20T00:17:44.4043271+08:00` | 794624 |

逐位相同，隔离成立。

## 9. 日志脱敏检查结论

只读 `D:\Novel-OS-Desktop-Data\logs\sidecar.log`（32887 字节，293 行，
LastWrite `2026-08-20T00:17:44.4103877+08:00`），另附本轮隔离运行产生的日志
（3705 字节，38 行）。按 8 类凭据模式扫描：

```
sk-[A-Za-z0-9]{8,}                     无命中
sk-ant-                                无命中
Bearer\s+[A-Za-z0-9._\-]{8,}           无命中
x-api-key\s*[:=]\s*\S{8,}              无命中
X-Novel-OS-Token\s*[:=]\s*\S{8,}       无命中
api_key\s*[:=]\s*[^<\s"]{8,}           无命中
authorization\s*[:=]\s*\S{8,}          无命中
token["':=\s]+[A-Za-z0-9_\-]{20,}      无命中
```

**结论：两份日志均无 API Key / token / Authorization 明文。**

令牌只按名字出现，从不带值，例如：

```
2026-08-20 16:18:38 INFO  novel_os.main: sidecar 监听 127.0.0.1:50747（令牌已通过 stdout 交给父进程）
2026-08-20 16:18:41 WARNING novel_os.auth: 请求缺少启动令牌：GET /health
2026-08-20 16:18:41 WARNING novel_os.auth: 请求携带无效启动令牌：GET /health
```

真实日志里也没有出现任何脱敏标记（`REDACT` / `已脱敏` / `***`），与「该日志窗口内
没有发生过携带凭据的上游错误回显」一致——不是脱敏没生效，是没有需要脱敏的内容
经过。这一条只能这样陈述，不能据此宣称 `_redact_error_detail()` 在真实上游错误上
验证过。

## 10. 安全约束遵守情况

| 约束 | 本轮执行 |
|---|---|
| 不读写 `Novel-OS-Desktop-Data\novel_os.db` | 只读属性（LastWriteTime / Length）两次，未读内容、未写入 |
| 只读 `logs\sidecar.log` | 只读，见第 9 节 |
| 不回显任何 Key / token | 令牌一律 `<REDACTED>`，脚本内也不打印 |
| 不用真实 Key 做自动化测试 | 未使用任何真实 Key；前端用 `vi.fn` 替身，后端 pytest 用既有 mock transport |
| 不自动循环调用真实上游 | 未发起任何真实上游请求 |
| 不碰 Cherry Studio | 未访问 |
| 禁止全部 Git 写操作 | 本轮未执行任何 `git add/commit/push/checkout/reset/clean/stash/branch/worktree`；`git status` 仅在开头只读查看一次 |
| pytest 串行 | 未用 `-n` / xdist |
| 用 `backend\.venv\Scripts\python.exe` | 全部 Python 调用均走该解释器 |
| 不改 `pytest.ini` / 迁移 001-013 / `.gitignore` | 未改 |
| 不删断言、跳测试、放宽守卫 | 未删任何断言；devResidue 的 `FORBIDDEN` 六模式未删减；`PUBLIC_PATHS` / CORS 白名单未改（J4 反向验证 401/403 仍生效） |
| 只在 `.tmp\ui-*` 下写临时文件 | `ui-verify`、`ui-verify-selfcheck.py`、`ui-verify-result.json`、`ui-tauri-build.log`、`ui-vitest.json`、`ui-count.py`、`ui-backend-pytest.log`、`ui-report-append.md`，收尾清理 |
| 不强杀安装目录下进程 | 终止的 4 个进程全部在 `.build\` 且 `--data-dir` 指向 `.tmp\ui-verify`，逐个核对后记录于 8.4 |
| 不自行运行 NSIS 安装器 | 未运行。K0 停在此处等用户授权 |
| 不删除任何文件 | 未删除任何生产文件；四个孤儿组件与 45 条测试原样保留 |

## 11. 本轮修改的文件列表

```
M  frontend/src/app/App.test.tsx                       重写：LayoutController 替身改用
                                                       DEFAULT_LAYOUT；链路改 AiDock→Composer
M  frontend/src/app/writingChain.test.tsx              重写：11 → 14 条，迁到单击预览/
                                                       双击编辑 + 自动保存
M  frontend/src/layouts/DesktopShell.test.tsx          1 条：四个排版初值改对
                                                       DEFAULT_PROSE 取值 + 衬线体回归锁
M  frontend/src/layouts/devResidue.test.tsx            重写：扫描目标从三个死组件改为
                                                       DesktopShell 全量 17 条
M  frontend/src/features/manuscript/ManuscriptPane.test.tsx  2 条断言改为等待上报
                                                       （修 flake，文本与数值未改）
?? frontend/src/features/chapter/ChapterContextProvider.test.tsx  新增，21 条
```

**生产代码本轮零改动。** 反向验证期间对 5 个生产文件做过临时改坏，全部已按原样
读回核对（`ChapterContextProvider.tsx` 另用 `diff` 对照副本确认 identical）：
`ChapterContextProvider.tsx`、`ManuscriptPane.tsx`、`StatusLine.tsx`、`ContextReport.tsx`。

## 12. 本轮实测发现的产品缺陷（未修，等用户定夺）

任务书明确「阶段 A–I 生产代码不要重做、不要改进、不要重构」，所以以下几项一条都没改。
前两项是**实测确认**的，不是推断——各写了一个临时探针跑出来，核实后探针已删。

### 12.1 【确认】无项目时纸内「新建项目」按钮点了没有任何反应

复现：无项目状态下，中栏纸面空态显示「还没有项目 / 一个项目是一部小说……」加一个
`新建项目` 按钮。点它——探针输出：

```
PROBE1 纸内是否有该按钮 = true
PROBE1 点击后 左栏文本是否变化 = false
PROBE1 点击后 中栏文本是否变化 = false
PROBE1 是否出现新卷标题输入框 = false
PROBE1 是否出现新项目标题输入框 = false
```

成因链：`DesktopShell.tsx:213-216` 把这个按钮接到 `onCreateVolume` →
`setCreateVolumeRequested(true)` → `VolumeTree`。`VolumeTree.tsx:47-53` 的 effect 确实
会跑（`setComposing({kind:'volume'})` 并调 `onCreateVolumeHandled()` 把请求消费掉），
但 `:77-79` 在 `!projectId` 时提前返回「先在顶栏选一个项目。」，内联新建行根本不会渲染。

于是：按钮可点、点了状态也变了、用户什么都看不到。这正好落在 K3 第 35 项
（未实现的功能不给可点按钮）的反面。另外这个按钮名义上叫「新建项目」，实际接的却是
「新建卷」的通路——即使 `projectId` 不为空，它开出来的也是新卷输入框。

影响面：全新安装、库里零个项目时的第一屏。也就是新用户看到的第一个动作按钮。

### 12.2 【确认】排版浮层的「字号」无法用键盘输入任何值

`TypePopover.tsx:36-37` 每次 `onChange` 都立刻 `clampProsePreference` 到 [12, 28]，
而钳制发生在逐字符输入的中途。探针输出：

```
PROBE2 初值 = 16
PROBE2 清空后 = 12      ← 空串 → Number('') = 0 → 钳成 12
PROBE2 敲入 2 之后 = 28  ← "12" + "2" = "122" → 钳成 28
PROBE2 再敲 0 之后 = 28  ← "28" + "0" = "280" → 钳成 28
```

用户想把字号改成 20：清空得到 12，敲一个 2 直接跳到 28，再敲什么都还是 28。
键盘路径完全不可用，只剩数字框的上下箭头能调。行距 / 单页宽度同理（同一个 `set()`）。

K3 第 15 项要验的是「Aa 能改字体、字号、行高、页宽，改完立刻生效」。功能确实生效，
但输入方式实际不可用，验收时请特别留意这一项。

（`DesktopShell.test.tsx` 那条断言因此改用 `fireEvent.change` 整体置值。这不是为了
让测试好过——逐字敲测出来的是钳制策略，不是「改动有没有传到纸上」，而后者才是
那条用例的职责。已在测试注释里写明。）

### 12.3 项目列表读取失败时，错误只在浮层里可见

`TopBar.tsx:301-304` 把 `projectsError` / `createError` 渲染在「切换项目与章节」浮层内。
浮层收起时，顶栏只显示「未选择项目」，用户没有任何线索知道列表其实是取失败了。
（对比：卷章树读取失败的提示落在左栏内，常驻可见，那个是好的。）

`writingChain.test.tsx` 迁移时按现状把断言放进了浮层内，并保留了「不谎称没有项目」
的反向锁（`还没有项目，请新建` 必须不出现）。行为本身未改。

### 12.4 两处像开发笔记的界面文案（devResidue 六模式扫不到）

在 J 阶段 devResidue 全量渲染的 dump 里看到的，都真的渲染到了用户可见节点上：

- 「文风档案」覆盖层：`本人样章（source_type 固定为 self_written）` —— 内部字段名
  上了界面；紧接着一句「尚无 StyleProfile；未配置时统计层应显示 skipped，
  而不是 passed。」——这句是写给开发者看的验收标准，不是给用户的说明。
- 「Prompt 编辑器」覆盖层：「……输出差异对比需实跑模型，留待后续阶段。」
  「留待后续阶段」与被禁的「将在」属同一类将来时承诺。

**未扩充 `FORBIDDEN` 模式列表。** 理由：扩充会立刻让守卫变红，而修红需要改这两个
组件的生产文案，那超出本批 M 阶段「改测试不改生产代码」的授权范围，也触碰
任务书对 A–I 之外既有组件的冻结要求。请用户定夺是先改文案再扩守卫，还是暂时留置。

### 12.5 两处陈旧注释

- `features/phase8/Phase8Workspace.tsx:154`：「组件由 CenterWorkspace 始终保持挂载」——
  `CenterWorkspace` 已不再被任何地方 import，这句描述的机制不存在了。
- `test/novelTreeFixture.ts:5`：「三个测试文件（TopBar / LeftSidebar / DesktopShell）
  都要它」——现在的使用者是 TopBar / DesktopShell / devResidue / writingChain。

### 12.6 `ChapterContextProvider` 的 abort 有两处冗余实现

`:124`（`load()` 开头）与 `:154`（effect cleanup）各 abort 一次，删掉任一处行为不变
（4.6 案例 1 实测）。不是缺陷，但会让「删掉这行没测试变红」看起来像断言失效。
已在测试注释里记录，源码侧未动。

## 13. 阶段 K：安装态 GUI 三十六项验收 —— 未执行

按任务书 K0 要求停在硬停点：**没有自行关闭用户的桌面版，没有自行运行 NSIS 安装器。**

交给用户确认的产物：

| 项 | 值 |
|---|---|
| 安装包路径 | `D:\Novel-OS-Desktop\.build\cargo-target\release\bundle\nsis\Novel OS Desktop_0.1.0_x64-setup.exe` |
| 体积 | 97219528 字节（旧版 97178097，+41431） |
| SHA-256 | `bd8879b407a72ee11e7f14859c6aea70ce76e8b3651771877770c8024dc3ac3f` |
| 内含 sidecar SHA-256 | `34091836b5f738ab4aedf3ea6ef1be4b2c386e2a5375295194c1997f05f570a2`（与 J1 一致） |

三十六项逐条结果待验收后回填本节。验收前后各记一次
`D:\Novel-OS-Desktop-Data\novel_os.db` 的 LastWriteTime；验收前的一次已记录：

```
验收前（J4 之后未变）：LastWriteTime = 2026-08-20T00:17:44.4043271+08:00, Length = 794624
```

验收时需特别留意本报告 12.1 与 12.2 两项已确认缺陷（第一屏的「新建项目」按钮无反应；
排版字号无法键盘输入），它们分别对应清单第 35 项与第 15 项。

## 14. 本批最终结论

**未完成，不可宣称交付。**

已完成且有本轮实测证据支撑的部分：

- 阶段 M：17 条实测红测试全部处置完毕（清单标称 41 条，其中 22 条上一轮已迁移，
  见第 2 节）；新增 21 条 `ChapterContextProvider` 测试；devResidue 守卫从死组件
  改指向真实生产 UI 并经两次注入验证确有拦截能力；45 条假保证已列表未删。
- 阶段 M9：typecheck 零错、307 条测试连跑两次全绿、`npm run build` 成功。
- 阶段 J：sidecar 与 NSIS 已用当前源码重建，哈希与体积均与旧版不同，
  bundle 内 sidecar 与 J1 逐位一致，前端静态资源确认是本次输出；
  隔离 HTTP 自检 13/13；真实数据库未被触碰；日志无凭据明文。
- 后端全量 pytest 2701 passed / 4 skipped（串行）。

不可宣称交付的唯一原因：**阶段 K 的三十六项安装态验收尚未执行**，按任务书停在 K0
等用户授权。这不是环境阻塞——J 阶段没有任何一项被 NSIS / WebView2 / MSVC / 签名
缺失挡住。

另有两项本轮实测确认的用户可见缺陷（12.1、12.2）尚未修复，按任务书对 A–I 生产代码的
冻结要求未动，需用户决定是否在验收前先修。

**最小下一步**：用户对上表产物给出明确的「装」→ 执行 K3 三十六项逐条验收 →
回填第 13 节 → 届时若三十六项全部看过且无阻塞项，方可改写本节结论。

---

# 附：2026-08-20 UI 收尾第六批（续）—— 修复 12.1 并重建产物

本节为追加，不修改上方任何历史内容。用户在 K0 停点选择「先修 12.1 再装」，
因此本节记录该修复、随之发现的一处同族缺陷，以及重建后的新产物指纹。

## 15. 12.1 修复：纸内空态「新建项目」按钮

### 15.1 缺陷复述

无项目状态下，中栏纸面空态的 `新建项目` 按钮点了没有任何反应。成因是接线接错：
按钮接到 `onCreateVolume`，而新建卷的通路要求已选中项目，`VolumeTree` 在
`!projectId` 时提前返回，内联输入行永远不渲染。

### 15.2 为什么原有测试没拦住

`ManuscriptPane.test.tsx` 当时的断言是：

```tsx
await userEvent.click(screen.getByRole('button', { name: '新建项目' }));
expect(onCreateVolume).toHaveBeenCalled();
```

它验证了「回调被调用」，没验证「调用的是对的那个回调」。**回调接错地方，
照样算调用过**，所以这条用例在缺陷存在期间一直是绿的。

这是本轮最值得记住的一条教训：断言落在「某个函数被调用」上时，测试只能证明
连线存在，不能证明连对了。要拦住这一类缺陷，断言必须落在
「用户接下来能不能做下一步」上——本例即「输入框有没有出现」。

### 15.3 修法

沿用代码库里既有的跨栏请求套路（`VolumeTree` 的
`createVolumeRequested` / `onCreateVolumeHandled`），给项目开一条对称的通路，
没有引入新机制：

| 文件 | 改动 |
|---|---|
| `features/manuscript/ManuscriptPane.tsx` | 新增 `onCreateProject` prop；`EmptySheet` 的无项目分支改接它；两处注释写明为何必须与 `onCreateVolume` 分开 |
| `layouts/TopBar.tsx` | 新增可选 props `createProjectRequested` / `onCreateProjectHandled`；一个 effect 收到请求后展开浮层并直接进入输入态（`setPickerOpen(true)` + `setComposingProject(true)`） |
| `layouts/DesktopShell.tsx` | 新增 `createProjectRequested` state，把纸面请求转给顶栏 |

行为结果：点一次「新建项目」→ 顶栏浮层展开且已进入输入态 → 直接开始打标题。
不必让用户自己再去顶栏找那个浮层。

### 15.4 新增的两条锁

1. `ManuscriptPane.test.tsx`：原用例改为两面都锁——`onCreateProject` 被调用
   **且** `onCreateVolume` 没被调用。注释里写明原断言为何是空的。
2. `writingChain.test.tsx`：新增 App 级用例
   「纸内空态的「新建项目」真的能开出输入框，不是一个点了没反应的按钮」，
   跨 `ManuscriptPane → DesktopShell → TopBar` 三层，断言点击**前后的差值**
   （点击前 `新项目标题` 不存在，点击后存在），并继续走到 `createProject` 真的被调用。

### 15.5 反向验证

把 `DesktopShell.tsx` 的接线还原成缺陷时的样子（`onCreateProject` 指回
`setCreateVolumeRequested(true)`），新用例立刻变红：

```
     × 纸内空态的「新建项目」真的能开出输入框，不是一个点了没反应的按钮 1104ms
⎯⎯⎯⎯⎯⎯⎯ Failed Tests 1 ⎯⎯⎯⎯⎯⎯⎯
TestingLibraryElementError: Unable to find a label with the text of: 新项目标题
 Test Files  1 failed (1)
      Tests  1 failed | 14 passed (15)
```

随后按原样读回并核对（Read 读回，不用 git diff）。

### 15.6 修复后三绿

```
########## typecheck ##########
> novel-os-desktop@0.1.0 typecheck
> tsc --noEmit
（无输出，退出码 0）

########## test run 1 ##########
 Test Files  30 passed (30)
      Tests  308 passed (308)
########## test run 2 ##########
 Test Files  30 passed (30)
      Tests  308 passed (308)

########## build ##########
vite v8.2.1 building client environment for production...
transforming...✓ 93 modules transformed.
dist/index.html                   0.40 kB │ gzip:   0.27 kB
dist/assets/index-D_W9o09w.css   34.49 kB │ gzip:   6.77 kB
dist/assets/index-CuOHBqtv.js   368.46 kB │ gzip: 109.69 kB │ map: 1,441.31 kB
✓ built in 280ms
```

307 → 308 条（新增 1 条 App 级锁）。JS 内容哈希从 `index-BKjFxv6b.js` 变为
`index-CuOHBqtv.js`，即改动确实进了 bundle。

## 16. 【新发现·已实测确认】12.7 纸内「新建章节」开出的是新卷输入框

修 12.1 时读 `DesktopShell.tsx:226-229`，发现 `onCreateChapter` 与 `onCreateVolume`
接到了同一个 `setCreateVolumeRequested(true)`。写探针实测确认（有一卷、零章节，
即纸内空态给「新建章节」的条件）：

```
PROBE 纸内是否有「新建章节」按钮 = true
PROBE 出现「新卷标题」输入框 = true      ← 开出来的是卷
PROBE 出现「新章节标题」输入框 = false   ← 不是章节
```

与 12.1 同族，但症状不同：**不是死按钮，是干了另一件事**。用户点「新建章节」，
界面给他一个「新卷标题」输入框。

**本轮未修。** 原因不是回避：修它需要先决定「这一章建到哪一卷下」——
`VolumeTree` 的 `Composing` 类型对章节要求一个 `volumeId`，而纸面空态并不知道该用
哪一卷（只有一卷时无歧义，多卷时要选，可能的答案有「当前章所属的卷」「第一卷」
「最后一卷」几种）。这是产品决策，不是接线修复，超出本次「先修 12.1」的授权范围。

建议的最小修法（待授权）：给 `onCreateChapter` 传入目标卷 id，优先取当前显示章节
所属的卷，无当前章节时取树里最后一卷；多卷且无当前章节时，退化为展开树让用户
自己点卷行的 `+`（而不是猜）。

## 17. 重建后的产物指纹（K0 交付给用户的最新版本）

sidecar 未重建：本次修复只动前端，输入未变，重建只会浪费两分钟并可能引入
非确定性差异。bundle 内 sidecar 哈希已核对仍与 J1 一致。

| 项 | 值 |
|---|---|
| 安装包路径 | `D:\Novel-OS-Desktop\.build\cargo-target\release\bundle\nsis\Novel OS Desktop_0.1.0_x64-setup.exe` |
| 体积 | **97220894** 字节 |
| SHA-256 | **`da0a1dd505136068af52e966347a122fa0f6ad064051b51b2625280e8514fa97`** |
| mtime | 2026-08-20 18:16:49 |
| 内含 sidecar SHA-256 | `34091836b5f738ab4aedf3ea6ef1be4b2c386e2a5375295194c1997f05f570a2`（与 J1 一致，未重建） |
| `novel-os-desktop.exe` | 6343680 字节，SHA-256 `acf3f3e056cd4c9d47c95198368f1e3916e7dea02d60fd8bc88abdc1a8f168b9` |
| 构建耗时 | 114.7 秒（`REAL_EXITCODE=0`） |

三版对比：

| 版本 | 体积 | SHA-256 前缀 |
|---|---|---|
| 旧版基准（任务书给定） | 97178097 | `32c00bc4…` |
| 本轮 J 阶段首次重建 | 97219528（+41431） | `bd8879b4…` |
| **修完 12.1 后重建（当前）** | **97220894（再 +1366）** | **`da0a1dd5…`** |

修复确实进了安装包，两面核对：

```
本次 bundle 名 index-CuOHBqtv.js 在 release exe 内出现   = 2 次
修复前 bundle 名 index-BKjFxv6b.js 在 release exe 内出现 = 0 次
```

前端静态资源时间戳 2026-08-20 18:15:03，落在本次构建窗口内。

## 18. 更新后的结论

**仍为：未完成，不可宣称交付。** 理由未变——阶段 K 的三十六项安装态验收尚未执行，
按任务书停在 K0 等用户授权安装。

相比第 14 节的变化：

- 12.1 已修复并有 App 级测试锁住（308 条全绿，连跑两次）；产物已重建，
  指纹见第 17 节。K3 第 35 项不再会撞在第一屏那个没反应的按钮上。
- 新增一项已确认缺陷 12.7（「新建章节」开出新卷输入框），未修，需用户决定修法。
- 12.2（字号无法键盘输入）仍未修，验收第 15 项时会遇到。

**最小下一步**：用户对第 17 节的产物给出明确的「装」→ 执行 K3 三十六项逐条验收
→ 回填第 13 节。

## 19. 后续批次（2026-08-30）：三件遗留 + 两个实测挖出的缺陷

本节只追加，不改上面任何历史结论。第 18 节关于阶段 K 的结论不受影响。

### 19.1 三件遗留的处置

**1）裸 sqlite 连接那批 ResourceWarning —— 已归因，无需修。**

全部来自 crewai 自身的 `kickoff_task_outputs_storage.py:174`：

```python
with sqlite3.connect(self.db_path, timeout=30) as conn:
```

`sqlite3.Connection` 的上下文管理器只提交或回滚事务，**不关连接**。与本项目在
`services/memory_service.py` 修掉的是同一个错（那处已用 `contextlib.closing` 修复）。

归因方法：把 `sqlite3.connect` 的 factory 换成子类记 close 标记，`weakref.finalize`
在**回收那一刻**回看，回溯记在**创建处**。必须记创建处——警告自报的位置是 GC 发生点
（`typing.py` / `_weakrefset.py`），按文件归因完全是误导，实测单跑被点名的文件是零警告。
`sqlite3.Connection` 是不可变 C 类型，不能直接给实例赋 `close`，只能走子类。

诊断插件先用一个故意泄漏的用例证明「抓得到」才采信它的「无」。上一版插件把
「已被 GC」当作「不算泄漏」跳过，恰好跳掉了要找的那一类，报出的「无泄漏」与
219 条警告自相矛盾——是判定口径错，不是没有泄漏。

**关键结论：会话末没有任何连接仍活着且未 close。** 这些是「开了没关、随后被 GC」，
不攥句柄，不会造成 Windows 上删不掉目录那类真故障。属第三方 vendor 代码，不改。

**2）`main.py` 接线守卫 —— 已补，并验证会咬人。**

新增 `backend/tests/test_app_wiring.py`（20 条）。针对本项目反复出现的一种缺陷：
**接缝留好了，但没人插进去**——功能在界面上存在、点了也「成功」，只是什么都没发生。
已知三次：AI 坞操作卡按钮、提交后闭环第 9 项近纲滚动更新、第 1 项章节摘要。
这类缺陷和「用户还没配模型」在界面上长得一模一样。

变异验证：删掉 `main.py` 里 `generation_readiness_gate=resolver,` 一行后，
`test_chapters_api.py` 22 条全过（生成静悄悄失去闸门），只有新守卫变红。

**3）测试并行化 —— 不做，且不是「暂缓」。**

`CLAUDE.md` 在技术层面禁止：测试共用 D 盘临时目录与 mock transport 状态，并发会
互相污染；xdist 也未安装。这是项目自身的设计决定，不是待办。要并行须先拆共享状态，
属重构范畴。

### 19.2 实测挖出并修掉的缺陷（均为「不报错、只是悄悄变坏」类）

**A）CrewAI 往 C 盘写库 —— 违反规格 25.2 规则 6。**

不设 `CREWAI_STORAGE_DIR` 时 crewai 走 `appdirs.user_data_dir(Path.cwd().name,
"CrewAI")`（`crewai_core/paths.py:16-26`），Windows 上落到
`%LOCALAPPDATA%\CrewAI\<当前工作目录名>\latest_kickoff_task_outputs.db`。

实测确认：`C:\Users\...\AppData\Local\CrewAI\` 下有三份库，其中 `backend\` 那份的
时间戳正是当次 pytest 全量跑的时间。目录名取自 cwd，所以同一项目在不同工作目录下
会散成好几份。

该变量名叫 STORAGE_DIR，但被当作 **app name** 传给 appdirs；给绝对路径时 Windows 的
join 会整段顶掉前缀，等价于直接指定目录（已实测）。

已在三处入口拨到 D 盘：`main.py`、`web_main.py`、`tests/conftest.py`。守卫
`backend/tests/test_crewai_storage_dir.py`（12 条）。

修复过程中一度引入同类缺陷并坐实：`main.py` 顶部原先**直接赋值**，于是测试里任何
`import main` 都把 conftest 设好的 `.tmp` 路径盖成真实数据目录，全量跑真的往
`D:\Novel-OS-Desktop-Data\crewai\` 写了文件。改为识别外部显式设置后不动
（`CREWAI_STORAGE_DIR_IS_EXTERNAL`），另加 3 条测试钉住。验证靠时间戳比对，不靠读代码。

**B）`ChromaVectorIndex.close()` 不可靠地释放 `chroma.sqlite3` 句柄。**

从一次偶发 `PermissionError: [WinError 32]` 挖出：`_system.stop()` 只丢引用，底层
`sqlite3.Connection` 被引用环持着，要等**循环 GC** 才终结，句柄在那之前一直占着。
修复是在 `close()` 末尾强制 `gc.collect()`。

实测 30 次冷循环：不加 GC 时「只 delete 不存在 id」路径 20/30 成功、有 upsert 的
29/30；加了都是 30/30。

**这不是测试抖动。** `delete_index_directory` 服务的是「重建索引」与「还原点恢复」
（规格 24.3 第 11 项），漏在生产里的表现是用户点重建偶发「另一个程序正在使用此文件」，
而且重试往往又好了——这类最难查。

守卫改了两版才对。行为断言在进程内**原理上钉不住**，三条路都试过：

1. 循环 N 轮开-关-删——循环自身的分配 churn 触发分代 GC，把引用环收掉了。
   让断言变灵敏的手段同时消除了缺陷。移除修复后 10 轮全绿。
2. `gc.disable()` 后再循环——同样全绿，pytest 已跑过的 GC 就够。
3. 数 `gc.get_objects()` 里活着的 `sqlite3.Connection`——恒为 0，它是不支持 GC
   协议的 C 类型，根本不在那个列表里。

冷子进程能复现（8 次里 2 次 HELD），但漏检率 10% 且每轮都要重新 import chromadb。
一个偶尔假绿的守卫正是本项目要避免的东西。最终用 AST 结构守卫钉实现，与
`test_architecture_guards.py` 同一套路。

### 19.3 规格缺口（不是缺陷，需规格层面决定）

提交后闭环第 8 项 `health_report` 与第 10 项 `author_preference` 目前是**确定性快照**，
并诚实标记 `is_model_generated=False`。原因是没有承载表，而新增迁移 013 被交接约束
禁止。两项功能可用，但不具备模型生成能力。要做成真正的模型产出，需要先在规格层面
决定表结构并解禁迁移。

### 19.4 本批测试基线

| 范围 | 结果 |
|---|---|
| 后端 pytest（串行，全量） | 3259 passed / 6 skipped / 0 failed |
| 前端 vitest（全量） | 1293 passed / 85 files |
| 前端 `tsc --noEmit` | 干净，退出 0 |

落盘位置核验（时间戳比对，证明全量只写 `.tmp`）：

- `D:\Novel-OS-Desktop-Data\crewai\` —— 停在修复前的 14:03:53，全量未再写入
- `C:\Users\...\AppData\Local\CrewAI\backend\` —— 停在修复前的 13:47:18
- `D:\Novel-OS-Desktop\.tmp\crewai-test\` —— 14:43:23，本次全量写的就是这里

### 19.5 清理

删除两个 2026-08-22 遗留的一次性探针 `backend/.tmp_probe.py` 与
`backend/.tmp_probe2.py`（本就被 `.gitignore` 的 `.tmp_*` 忽略，不在版本库内）。
删除原因是它们会碰生产库：`.tmp_probe2.py` 只读连接 `novel_os.db`；
`.tmp_probe.py` 更进一步，`RuntimePaths.resolve("D:/Novel-OS-Desktop-Data")` 之后
往真实库建项目、卷、章节。交接约束明文禁止访问该库。

本批诊断用的临时插件（`tmp_leakcheck.py`、三个 `.tmp_chroma_race*.py`）均已删除。


---

## 20. 对话不智能的根因与修复（2026-08-30，第 31 个 Agent）

用户反馈：「为什么对话这么不智能，我不是配了个模型吗？对话和创作都别这么死板行不行？」
截图里连续两轮不同的问题（「在不」「你是什么模型？」）得到了完全相同的一句
「收到，我在听。」。

### 20.1 根因：槽位职责与 Agent 名册之间的缺口

模型确实在被调用，但**只用于分类**。

规格 3.1 第 152 行给 `conversation_reasoning` 槽位定的职责是四项：
「对话、问设定、剧情讨论、自然语言控制」。而规格第 27 章的名册里绑到这个槽位的
只有 `intent_dispatcher` 一个，它的输出契约 `IntentResult` 是分类结果 ——
里面没有任何字段能放一段回复。

于是四项里只有「自然语言控制」真正落地。其余三项的回复退化成
`chat_service.py` 里的固定字符串：

| 意图 | 修复前的回复来源 |
|---|---|
| `casual_chat` | 写死的 `{"summary": "收到，我在听。"}`（原 291 行） |
| `ask_setting` | 关键词匹配 Lorebook，再套模板句 |
| `query_character` 等四类 | 「当前共有 N 个角色：……」模板 |
| `brainstorm_plot` | 「要围绕这个话题生成几个剧情方向吗？」+ 一张卡 |

这不是观感问题。**同一类意图永远得到同一句话**，与用户输入无关，也与他配的
模型无关 —— 那条路径上根本没有模型参与。

需要澄清一点：审校、润色、重写那几个「先给卡、点确认再执行」的意图**不是**
这个缺陷。规格 4.3 要求写操作必须过确认闸门，点确认后是真跑模型。创作侧
`prose_writer` 也一直是真出正文。问题只在只读那一侧。

### 20.2 顺带查出的真 bug：章节查询永远查不到

`chat_service.py` 原 282 行把 `None` 当章号传给
`query_chapter_content(project_id, chapter_number: int)`，注释写「Phase 5 传 None」。
`None` 与任何章号都不相等，于是「第 3 章写了什么」**永远**回
「第 None 章不存在」—— 项目里明明有那一章。

修复后按两个来源定位，可靠性排序：用户话里显式写出的章号（`第\s*(\d+)\s*章`）
优先，其次是当前打开的章节（`chapter_id` → 章号）。两者都没有时说清缺什么，
不抛错 —— 这不是故障，是缺一个信息（规格 23.1）。

### 20.3 修复方式：补第 31 个 Agent

规格第 27 章末句明确允许扩充：「新增 Agent 时必须同时更新第 7 章表格和本章命名表，
并在数据库的 Agent 注册表中插入记录。」按这条流程走完了三处。

不选另外两条路的理由：

- **不复用 `intent_dispatcher`。** 它 temperature 0.1、输出分类 JSON，是要稳定的
  判断器。让同一个 Agent 既判意图又写回复，等于把「要准」和「要活」压进一个
  temperature。
- **不用 `ModelResolver.resolve_capability_slot()`。** 它的 docstring 把自己限定在
  「没有 Agent 的确定性任务」（embedding 那类）。对话回复是一次 LLM 调用，必须
  进 `agent_runs` 才能被审计。

新增内容：

| 文件 | 作用 |
|---|---|
| `backend/agents/conversation_responder.py` | Agent 本体，槽位 `conversation_reasoning` |
| `backend/schemas/chat.py` | 输出契约 `ConversationReply` |
| `backend/prompts/conversation_responder/{meta.yaml,v1.md}` | 提示词，temperature 0.7 |
| `backend/database/migrations/019_conversation_responder.sql` | 注册表插入一行 |
| `backend/services/chat_agent_factory.py` | `run_responder()` |

`agent_group` 的 CHECK 只允许 `planning`/`writing`/`review`/`memory` 四值，
所以它和 `intent_dispatcher`、`setting_structurer` 一样归 `memory`。四组规模因此
从 `[8, 8, 7, 7]` 变成 `[8, 8, 7, 8]`。

结构化输出与某些模型不兼容时 `resolver.py:344` 只告警不拦截，所以这个 Agent 解析
得到的模型与意图分发器完全一致 —— 用户不需要额外配任何东西。

### 20.4 `grounded_in`：让编造变成可检查的

`ConversationReply` 三个字段：`reply`、`grounded_in`、`answered_from_data`。
后两个不是给用户看的，是**约束**：

```python
if self.answered_from_data and not self.grounded_in:
    raise ValueError(...)   # 声称依据数据，却列不出依据
if not self.answered_from_data and self.grounded_in:
    raise ValueError(...)   # 声称没依据，却列了依据
```

把这条放在类型层而不是提示词里，是因为提示词里的「不要编造」无法验证，而
「说了依据数据就必须列出条目」可以在解析时就失败。编造这部小说里的事最坏的
形态不是回答离谱 —— 是听起来合理，作者当成自己的设定用下去，几十章后才发现，
届时无从追查（同 `agents/` 不许连库的那条守卫，理由一致）。

### 20.5 谁决定说什么：`reply_task` 由服务层给

意图已经在 `intent_dispatcher` 判过一次，不能让回复 Agent 再判一次
（规格 7.5 单一职责）。所以服务层按意图算出 `reply_task` 交给它：

- `casual_chat` → 「不要依据数据作答，也不要编造项目里的事」
- `brainstorm_plot` → 「给出实质意见，只能引用上下文包里出现过的，不要写成正文」
- 查询类且拿到数据 → 「答案必须来自查询结果，逐条列出依据」
- 查询类但结果空 / 不可用 / 出错 → 「说清没拿到数据，不要编造任何内容」

`_describe_query_result` 保留了，但降级为喂给模型的基线摘要（数量、名册），
让它不至于数错自己手上的数据。**卡片仍然由查询结果直接拼装，不经模型** ——
模型编出来的 `target_id` 会做出一张点不动的卡。

### 20.6 讨论本身是只读的

`brainstorm_plot` 原先只回一句「要生成几个剧情方向吗？」加一张卡。

规格 4.1 把「讨论剧情走向」列为对话用途，4.2 的只读清单里讨论不需要确认；
需要确认的是 4.3 的写操作。所以修复后**两者都要**：正文给出实质讨论，卡片留着
（点它才触发写）。

前端 `AiDock.tsx` 因此改了两处：原先 `message.cards.length === 0` 才渲染正文 ——
那在「带卡的回复只是一句和卡标题重复的问话」时是对的，现在讨论有实质内容了，
不改就会出现作者问「这一章的冲突怎么写」而屏幕上只有一个按钮。
另一处是提案卡的 `body` 不再回落到 `message.content`，否则同一段话出现两次。

### 20.7 两处修复都做了变异验证

不只跑绿，还确认测试真的钉住了行为：

| 变异 | 结果 |
|---|---|
| `_query_chapter_for_user` 改回传 `None` | 3 个测试转红，报错里出现字面量 `"error": "第 None 章不存在"` |
| `AiDock.tsx` 渲染条件改回 `cards.length === 0` | 前端 `2 failed \| 16 passed` |

两处随后都已还原。

### 20.8 自己引入又自己查出的一个缺口

`editorial_service.py` 的 `_DUTIES` 是 Agent 到职责文案的映射，新增 Agent 时漏了
一条 —— 编辑部面板会显示一个空白职责。全量套件里
`test_editorial_panel.py` 把它抓出来了，不是靠人工回看。

这类「加了东西但忘了同步另一处」的缺陷，和 `CapabilitySlot` 新增槽位要同步改三处
是同一形态，值得记一笔。

### 20.9 测试基线变化

Agent 总数 30 → 31，涉及 7 个文件的断言。**刻意区分了两种写法**：

- 改成实时 `COUNT` 的（`test_resolver.py` 之一、`test_models_api.py`、
  `test_editorial_panel.py` 的总数）：这些验的是「注册表和别处一致」。
- 保留写死 31 的（`test_migrations.py`、`test_sidecar_database_wiring.py`、
  `test_state_manager.py`、`test_editorial_panel.py` 的职责映射数）：这些验的是
  「数量确实是这个」。改成 COUNT-vs-COUNT 就什么都不验了。

`test_phase9_architecture_guards.py` 的 `test_no_new_historical_migration` 也要求
显式加入 `019_conversation_responder.sql` —— 它的写死名单存在的目的就是逼这一步
变成有意识的动作。

新增测试 `backend/tests/test_conversation_responder.py`，13 个：契约 4、闲聊过模型 2、
查询数据进提示词 2、章节定位 3、讨论不被闸门挡 2。

写测试时踩了一个坑值得记：辅助类最初用 `Mock()` 造 `intent_result.intent`，
结果 13 个里 8 个失败。原因是分发靠 `intent == IntentType.X` 比较，而 `Mock` 与
任何枚举成员都不相等，于是每个分支都掉进 else 的「暂未实现」。改用真枚举的
`_Intent` 类解决，坑记在类的 docstring 里。

### 20.10 验证结果

| 套件 | 结果 |
|---|---|
| 后端全量 `python -m pytest` | **3286 passed, 6 skipped**（997.66s） |
| 后端受影响文件复跑（注释扫尾在全量启动后才改，未被它覆盖） | **300 passed**（224.97s） |
| 前端全量 `npm test` 默认并发 | 3 files failed / 9–11 tests failed（两次跑数目不同） |
| 前端全量 `--maxWorkers=4` | **85 files, 1295 passed**（133.13s） |
| `tsc --noEmit` | 通过 |

基线：后端 3118 → 3286，前端 1193 → 1295。

### 20.11 前端全量的失败是并发过载，不是回归

默认并发下失败的 11 个分布在三个文件：`writingChain.test.tsx` 6 个、
`styleCoverage.test.ts` 4 个、`AgentCenter.test.tsx` 1 个。三个文件**单独跑全绿**
（17/17、20/20、53/53 含 AiDock），失败用例的耗时都在 5–19 秒量级 —— 是超时，
不是断言不成立。两次全量跑出 9 个和 11 个也说明它与用例本身无关。

`--maxWorkers=4` 下 85 个文件 1295 个用例全过，**墙钟时间几乎不变**
（133.13s vs 132.47s）—— 默认 worker 数在这台机器上把自己压住了，限并发不花钱。

文件数涨到 85 之后默认并发已经不可靠。**判断前端是否回归要用 `--maxWorkers=4`**，
默认并发的红字先当噪声，确认方式是把那个文件单独跑一遍。


## 21. 对话流式化与两处正确性修复

用户的话是「都做。把这个项目做好」，指的是上一轮我提的四项：真流式、
把「回答/写正文」档位接通、一轮别读两遍历史、工程卫生。本节按此记录。

### 21.1 原先的 SSE 是自己承认的假货

`chat_router.py` 那段注释写得很直白：

> Phase 5 实现：取最后一条 assistant 消息，fake 分段推送（按空格切片）。

两个问题叠在一起：

1. **它不是流**，是对**已经落库**的最后一条 assistant 消息的重播。
2. **连假分段都没做到**：切法是 `content.split()`，按空白切。中文正文没有空格，
   所以整段回复只会得到一块 —— 对本项目的语言，这个 fake 从来没生效过。

更要紧的是第 1 点直接造成了审计 P0-1：前端先 `listMessages()` 拿到那条回复，
又订阅重播把同样的内容累加一遍，于是**每条回复与每张操作卡在界面上各显示两次**，
操作卡出现两个相同 `request_id` 的按钮 —— 点第二个会对同一个提案再执行一次。

还有一件事在动手前才发现：**在此之前没有任何 Agent 调用过 `stream_complete`**。
Provider 侧实现了、也测了，但没有调用方。`agents` 表里 6 个写作 Agent 的
`requires_streaming: 1` 是一个没有任何代码读取的标记位。

### 21.2 结构化输出与流式的冲突

`ConversationReply` 的契约要校验「声称依据了项目数据就必须列出依据」，
那需要**完整** JSON；而流式的意义正是不等完整结果。这是真冲突，不是实现难点。

折中：流式期间只把 `reply` 字段的内容推出去，同时把原始文本全部攒下来，
流结束后再解析、再校验。于是用户看到的字来自模型的真实增量，契约仍然被验。

从没写完的 JSON 里增量取一个字段，落成 `agents/reply_stream.py` 的
`ReplyTextExtractor`。它比看起来难，边界都在「转义序列被切在两块之间」：

- `\` 是最后一个字符时必须**扣住不吐** —— 下一块的第一个字符决定它是
  `\n` 还是 `\\`。
- `中` 被切成 `\u` + `4e2d` 时，第二块的 `4` 不能当普通字符吐出去。
  这一条我第一版写错了：用「已读到的十六进制位非空」来判断「在转义里」，
  而刚吃掉 `\u`、还没读到任何一位时它是空串，与「不在转义里」无法区分。
  症状是回复里出现 `4e2d` 这种字面量（测试实测 `中文转4e49`、`表情：d83dde00 完`）。
  修法是加一个显式的 `_in_unicode` 标志位。
- 代理对（emoji）的高低半区可能分在两块，要把高半区held住等低半区。

`test_reply_stream.py` 用 8 组载荷 × 4 种切法（逐字符、每种固定块长、
随机块长、整块）交叉覆盖 —— 36 个用例。**随机块长固定种子 20260830**，
不固定的话失败无法复现。

### 21.3 流式的 usage 原先会被整个丢掉

`usage` 只在最后一个 chunk 上，而那个 chunk 通常**没有文本**。原先
`litellm_provider.stream_complete` 只取文本，于是流式调用往 `agent_runs`
写的 tokens 恒为 0（规格 3.6）——**用得越多，账面越便宜**。

修法是给 `stream_complete` 加 `usage_sink` 回调（异步生成器没法在产出文本
之外再返回一个值）。`FakeProvider` 也同步实现了这条：不实现的话，
「流式的 usage 有没有被记下来」在测试里永远是绿的，而线上恒为 0。

### 21.4 流式的失败面，以及每一条的处置

真流式带来四个新的失败面。口径统一是：**任何失败都不落 assistant 消息**。
在历史里留一条「生成失败」当成回复，下一轮它会被当上下文喂回给模型，
于是模型开始就着错误信息往下聊。

| 失败面 | 处置 |
|---|---|
| 流中断（上游 5xx、超时） | 补一条失败审计，报 error，不落库 |
| 流完了但不合契约 | 丢弃，报 error，不落库，审计归因 `output_format_error` |
| 模型没勾「支持流式」 | 真的退回同步一次性调用，整段作一个 delta 推出 |
| 槽位没配好 | 明确报错，**不回退到模板文案** |

两处刻意的设计决定：

**流式路径不重试。** `BaseAgent.run` 的三次重试建立在「失败了没人看见」之上。
流式下前面的字已经在用户屏幕上，第二次尝试会把它们换成另一段话，
而用户不知道发生了什么。所以这条路失败就是失败，由调用方如实告知。

**「不支持流式」不是错误。** `resolver` 对它只给警告，警告原文承诺的是
「创作模式仍可运行，但会禁用流式显示，需等全文生成完毕」。那就必须照承诺办。
照发流式请求会让上游 400，而用户看到的会是「模型不可用」这种与真因无关的说法。

退回路径上还有一处我第一版写错了：先 `build_responder()` 拿到能力位，
判断不支持之后却去调 `self._responder_agent.run`，那会经工厂**再解析一遍模型、
再造一个 Provider**。除了白做一遍，两次解析之间配置可能已经改了 —— 于是
「判断支不支持流式」看的是一个模型，「实际生成」用的是另一个，出问题对不上。
改成直接用已经造好的那个 agent，并自己补一句审计（绕过工厂就绕过了它的记账）。

### 21.5 前端：临时气泡不是消息

P0-1 的修复口径是「以服务端持久化历史为唯一来源」。流式必然要有一个
「正在生成」的气泡，这就把那个缺陷的形状重新造了出来 —— 只要把攒下来的增量
写进 `messages`，或者忘了在流末清空临时状态，屏幕上立刻是同一段话两遍。

所以 `streamingText` 是**独立于 `messages` 的一个 state**，流一结束就清空，
界面回到按持久化历史渲染。`done` 事件里仍然带完整 content，但那是给不重拉历史的
调用方（测试、脚本）用的，**不是**让前端把它再追加一遍。

顺带修好一处一直没法用的东西：**停止按钮现在真的能停**。原先它只改本地状态，
注释里如实写着「后端没有中断进行中会话的接口，那一轮可能仍在服务端跑完」。
流式是一次进行中的请求，abort 掉连接就中断了生成，而且后端落库在流的末尾 ——
中断之后历史里不会留下半截回复。非流式那条回退路径仍然停不掉，文案照实说。

### 21.6 `GET /stream` 改成 `POST /stream`

流的产物**只在这次请求期间存在**。先 POST 发消息、再 GET 订阅的话，
中间那段增量文本没有任何地方存着，谁都拿不到 —— 这也正是原实现只能去重播
已落库消息的原因。所以新接口在一次请求里完成「收下这句话 → 判意图 → 边生成边推」。

`POST .../messages` 保留：测试、脚本与不关心逐字显示的调用方要的是一次拿到完整结果。

404 在构造 `StreamingResponse` **之前**判：一旦返回流式响应，状态码就定成 200 了，
之后只能在流里报错。而「会话不存在」是调用方的参数错误，应当拿到 404。

### 21.7 「回答/写正文」档位原先决定不了任何事

那个下拉发出去的是一个 tag：`intent:prose`。追下去它的唯一去向是
`build_for_chat` → `LorebookRepository.find_by_tags`，也就是**内容检索**。
它从未到达意图分发。所以写不写正文全凭这句话的措辞，档位纯属装饰 ——
**一个看起来能决定行为的控件决定不了行为，比没有这个控件更糟**。

它没造成错检索只是因为碰巧没有 Lorebook 条目叫 `intent:prose`，
而「碰巧没撞上」不是设计。

改成独立字段 `requested_action`，由意图分发当**强先验**用，不是结论：

- 用户可能选了「写正文」却打了「第 3 章讲了什么」。档位是上一次留下的，
  输入框里的话才是这一轮的意思。
- 意图不明时仍然必须反问（规格 4.5）。档位不构成「知道要写哪一章」。
- 写操作仍然要过确认闸门（规格 4.3）。**档位不是确认。**

### 21.8 一轮读两遍历史

`handle_user_message` 原先调两次 `_render_recent_turns`：一次给意图分发，
一次给回复组织。同一轮里查两遍库拿一样的行，多一次查询只是小事；要紧的是
**两次之间历史可能已经变了**（同一会话的并发请求），那会让「判意图看到的上下文」
与「组织回复看到的上下文」不是同一份 —— 出问题时无从复现。改成渲染一次传两处。

### 21.9 验证

改动涉及生产代码，按纪律逐条验，并用变异测试确认新断言真的会红。

| 项 | 结果 |
|---|---|
| `test_reply_stream.py`（新） | 36 passed |
| `test_chat_streaming.py`（新） | 19 passed |
| `test_chat_router.py` | 22 passed |
| `test_conversation_responder.py` | 19 passed |
| 架构守卫（两个文件） | passed |
| `chatClient.test.ts`（新） | 14 passed |
| `AiDock.test.tsx` | 20 passed |
| `test_prompt_loader.py` | 10 passed（先红 3 条，见下） |
| `aiGating.test.ts` | 22 passed（先红 2 条，见下） |
| 前端全量（`--maxWorkers=4`） | 1311 passed / 86 文件，54.23s |
| 后端全量 | 3350 passed / 6 skipped，1 条见 21.11 |
| `tsc --noEmit` | 通过 |

前端全量的数目对得上：基线 1295 + 新增 14（`chatClient.test.ts`）
+ 新增 2（`AiDock.test.tsx` 的两条 P0-1 守卫）= 1311。

`aiGating.test.ts` 那 2 条同样是本批引入的回归，而且它比上面那条更值得记：
门禁清单 `AI_TRIGGERS` 里只有 `sendMessage`，我把 `AiDock.tsx` 换成
`streamMessage` 之后，扫描器**再也认不出本项目最主要的 AI 入口**，
于是守卫从另一头报了警 —— 「门禁清单里有过期条目：AiDock.tsx 已不再发起
AI 工作」，以及「扫描器扫到 4 个，少于清单里的 5 个」。

这个失败方向值得说：它没有漏报成绿的。假如当初只写了「新入口必须登记」
那一条，换个函数名就会让入口静默消失、门禁静默失效，而测试全绿。
真正救回来的是另外两条 —— 反向的「清单不得有过期条目」和兜底的
「扫描器不得空转」。修法是把 `streamMessage` 补进 `AI_TRIGGERS`（两者花
一样的 token，都得在册），**不是**把 `AiDock.tsx` 从清单里删掉 —— 后者也能
让测试变绿，代价是主入口从此不设防。

`test_prompt_loader.py` 那 3 条是本批**自己引入的回归**，记在这里因为它暴露了
一个容易重犯的耦合：给 `intent_dispatcher` 的 prompt 加 `{{requested_action}}`
占位符之后，三条手工拼上下文的用例立刻炸在
`Prompt 中有未解析的占位符：['requested_action', ...]` —— 加载器对未解析占位符
是**硬失败**，不是留空。所以往任何 prompt 里加占位符，都要同步过一遍手工构造
上下文的测试；生产路径不报是因为 `IntentDispatcherAgent.run` 给了空串默认值。

**变异测试**（确认断言不是装饰）：

| 人为改坏 | 结果 |
|---|---|
| `stream_complete` 调用去掉 `usage_sink` | 1 failed（tokens 断言，`assert 0 == 120`） |
| 流中断时改成落库 | 3 failed |
| 前端流末不清空 `streamingText` | 2 failed（含 P0-1 守卫） |
| `TextDecoder` 去掉 `{ stream: true }` | 6 failed（按字节切块的那 6 条） |

按字节切块那一组值得单说：它把中文切在一个字的三个字节中间，
这是真实网络下的常态，而症状只是回复里多几个 `�` —— 没有测试的话只能靠人眼
在真实对话里偶然撞见。

### 21.10 `unclosed database` 警告的真正来源：不在我们的代码里

这一条查错了两次方向，值得把过程留下。

先用 AST 扫全部测试文件找「建库不关」，扫出 9 处，其中 7 处是**假阳性**
（调用方在 `try/finally` 里关了，或文件自带注册表 + autouse fixture 兜住，
如 `test_w27_fact_validation.py`）。又想过加一个全局 autouse 兜底，但它会
**破坏 `test_phase11_novel30_acceptance.py`** —— 那个模块用 module 作用域共享
一份 30 章语料，函数级的自动关闭会在第一个用例之后就把库关掉。

两次都错在同一个假设上：**以为报告警告的位置就是泄漏的位置。**
全量输出把 213 条警告全挂在
`test_w23_workflow_graph.py::test_graph_contains_complete_w26_nodes` 名下，
而那个文件里根本没有 `Database`。那只是 GC 恰好在此处运行的地方。

改用 `-X tracemalloc=12` 重跑全量，分配点当场就出来了，一条不在我们代码里：

```
File "backend/tests/test_w23_planning_crew.py", line 345
  adapter.plan_chapter(context={}, job_id="job_1", node_name="plan_chapter")
File "backend/workflows/adapters.py", line 818
  result = crew.kickoff()
...
File ".venv/Lib/site-packages/crewai/memory/storage/
      kickoff_task_outputs_storage.py", line 89
  with sqlite3.connect(self.db_path, timeout=30) as conn:
```

**是 crewai 自己的缺陷。** 那个文件里 5 处 `sqlite3.connect(...)`，
全部写成 `with sqlite3.connect(...) as conn:`，而且整个文件**没有一处
`.close()`**。这是 Python 里一个很经典的坑：`sqlite3.Connection.__exit__`
只提交或回滚**事务**，它**不关闭连接**。所以每次 `crew.kickoff()` 写一次
任务输出日志、读一次历史，就漏一个连接。

结论有两层：

1. **不是我们的测试卫生问题**，前面两轮排查的方向从一开始就不对。
2. 真正的代价不是漏几个句柄（进程一退就没了），而是**213 条噪声会盖住
   我们自己将来引入的泄漏** —— 信噪比才是要修的东西。

处置**没有动手**，因为两条路都受约束：交接约束禁止改 `pytest.ini`，
所以按模块精确过滤只能走 conftest；而「抑制一个真实存在的泄漏」本身需要
拍板 —— 它确实是真的漏，只是漏在依赖里、且进程退出即回收。
**留作下一批，连同上面这个已经钉准的分配点。**

### 21.11 未完成项

后端全量耗时也没动，仍是 5m59s。这个数字本身值得记一笔：先前记的
16m37s 是错的 —— 那次测量时机器上还跑着别的活，实测重跑是 359.70s。
拿争用下的读数当基线，会把优化目标定在一个不存在的问题上。

带 `-X tracemalloc=12` 的那次全量跑了 **57m21s**（3441.86s，约 10 倍），
并且多出一条失败：`test_token_estimation.py::test_large_text_completes_quickly`
—— 一条卡墙钟的用例，在 tracemalloc 给每次分配都加钩子的情况下超时。
**已单独复核：无 tracemalloc 时该文件 36 passed / 0.15s**，所以这条是仪器
效应，不是回归。顺带一条经验：拿卡墙钟的用例当回归信号时，先确认测量本身
没被自己的观测手段改变。


## 22. 设定库根本没进向量索引（2026-08-31）

起因是用户说「嵌入模型我是想放入千问的那种小模型在知识库和设定库」。
去看这条路通不通，发现**它有一半是断的**，而断的方式不报错。

### 22.1 消费者写好了，生产者不存在

`PostcommitService._vector_source_text()` 认识四种来源类型，各自的取文本
逻辑都写好了、也有测试：

| source_type | 取什么 | 谁排队 |
|---|---|---|
| `chapter` | `chapters.content` | `commit_chapter()` ✅ |
| `knowledge_chunk` | 切块文本 | `KnowledgeService`（直写向量库，不经 outbox）✅ |
| `bible_asset` | name + summary + payload | **只有 `rebuild_project_index()`** ⚠️ |
| `lorebook` | title + content | **没有任何一处** ❌ |
| `summary` | `chapters.summary` | 没有任何一处 ❌ |

`grep -rn "enqueue_vector_op"` 全仓库只有两个生产点：`state_manager` 的章节
提交，和 `postcommit_service` 的整库重建。资产区间（`create_asset` 到
`set_asset_tags`，近 550 行）里一次都没有。

于是：

- **Lorebook 从来没有一个向量。** 消费分支 `if op["source_type"] ==
  "lorebook"` 永远不会被执行，因为没有任何代码产出这种队列项。
- **资产只在手动整库重建后才进索引。** 新增或改一条设定不触发排队，索引
  一直停在上一次重建的状态。

### 22.2 为什么这个缺陷特别难被发现

三层遮蔽叠在一起：

1. **不报错。** 队列空就是没活干，消费者正常返回。
2. **界面显示「已绑定」。** 用户在 UI 里把 embedding 模型绑上，
   `resolve_capability_slot()` 解析成功，readiness 是绿的。
3. **知识库那半边是通的。** 用户导一份资料进去，检索测试有命中，
   于是「embedding 配好了」这个结论被证实了一次 —— 只是它对设定库不成立。

用户感知到的形态是「我明明写了这条设定，AI 却不知道」，而唯一的补救是去按
一个没人会想到按的「重建索引」。`services/embedding_provider.py` 文件头点名
禁止的就是这种静默失败（原话：界面显示绑定成功而后端什么都没做），
只是当初接通的是知识库，设定库这半边漏了。

### 22.3 改法

在 `StateManager` 里补两个私有入口，六条写入路径各自排队：

| 路径 | 排什么 | 依据 |
|---|---|---|
| `create_lorebook_entry` | `enabled` 则 upsert | 建时就停用的没什么可排 |
| `update_lorebook_entry` | 读回 `enabled` 决定 upsert / delete | 停用一条已索引的必须删 |
| `delete_lorebook_entry` | delete（先取 project_id 再删） | 删完就查不到它属于哪个项目 |
| `change_asset_status` | canon → upsert，其余 → delete | 只索引 Canon |
| `update_asset` | 按 `old_status` 排（本方法不改分层） | 内容变了，索引里那份过时 |
| `delete_asset` / `restore_asset` | delete / 按原 status | 软删对索引是硬删 |

两条判断值得单记：

**只索引 canon。** `active_bible_assets` 里 candidate 与 plan 也在，但把它们
喂进检索等于让未确认的内容以「查到的设定」身份影响正文，违反最高原则 13
（草稿不是事实）。非 canon 排的是 **delete 而不是跳过** —— 资产可能刚从
canon 改成别的分层，跳过会把陈旧项留在索引里。

**软删除对索引是硬删除。** 资产从所有正常查询里消失了，检索却还能命中的话，
等于把用户已经删掉的设定继续喂给 AI。Canon 不受影响（向量库只是可重建的
派生索引，最高原则 14），`restore_asset` 会按原分层重新排。

### 22.4 一个自己造出来又修掉的不一致

给 `rebuild_project_index()` 补 Lorebook 时按 `enabled = 1` 过滤（停用的条目
本来就不注入上下文，检索到它等于绕过用户的停用动作），但增量那边当时是
**无条件** upsert。两者不一致的后果很具体：一条停用条目会被增量写进索引，
又在下一次重建时消失 —— 索引内容取决于「最近一次是增量还是重建」。

所以增量侧改成读回 `enabled` 再决定 upsert 还是 delete，判据与重建那句 SQL
对齐。顺带一条：**重建必须覆盖增量能写的全部来源类型**，否则重建是一次
倒退（旧向量还在，新增的补不上）。

### 22.5 验证

新增 `tests/test_bible_vector_enqueue.py`，10 条，按来源类型与操作分别断言。

| 项 | 结果 |
|---|---|
| `test_bible_vector_enqueue.py`（新） | 10 passed |
| `test_state_manager.py` + bible 三件 + postcommit + 重建 + 两个架构守卫 | 454 passed |
| 后端全量 | **3361 passed / 6 skipped / 0 failed** |

变异测试：把 `create_lorebook_entry` 的排队条件改成 `if False:`，
`test_create_enqueues_upsert` 报 `assert [] == [{...'operation': 'upsert'...}]`
（1 failed / 9 passed）。断言会红。

全量这次 13m06s，不是先前的 5m59s —— 浏览器模式的后端正同时在跑，
又一次印证了第 21.11 节那条：争用下的读数不能当基线。

### 22.6 仍未接的一项

`summary` 这个来源类型同样只有消费者、没有生产者。这次没接，因为它与
上面六条不同：章节摘要什么时候算「定稿到可以进检索」需要先定清楚
（滚动摘要会反复重写），不像设定那样有明确的 canon 分层可依。**留作下一批。**

---

## 23. 本机小模型做 embedding：两处挡住它的地方（2026-08-31）

### 23.1 起因是一次我给错的建议

用户说要「放千问的那种小模型」进知识库和设定库。我给的是
DashScope 的 `https://dashscope.aliyuncs.com/compatible-mode/v1` ——
**方向错了**。用户要的是**本机跑的**小模型，不是阿里云的托管服务。
那条 Base URL 在拼接上是对的（`/v1` 被剥掉、`/compatible-mode` 保留、
`litellm_api_base` 再补回 `/v1`，已实测），但对不上他的用法。

用户点出来之后，问题变成：本机无鉴权端点这条路，我们的代码支不支持。
查下来两处挡着，而且**两处的失败样子都会把人带向错误方向**。

### 23.2 挡路的第一处：无条件要求 API Key

`providers/registry.py:86`（改前）：

```python
if not resolved.api_key_ref:
    raise MissingApiKeyError(resolved.provider_id)
```

这条规则本身的理由是充分的：没配 Key 就发请求，上游回 401，
而 401 在用户眼里跟「模型名写错了」「渠道没开」无法区分 —— 提前拦住
并说明「尚未配置 API Key」比让它烂在上游好。

但它把本机端点整个挡在门外。Ollama / llama.cpp / LM Studio 都不要凭据，
用户为了过这道检查只能**编一个假 Key** 填进去。这个偏方能用（litellm 会把它
当 Bearer 头发出去，本地服务忽略），但两个后患：得靠谣传才知道；
以及 UI 上会留下一个看起来像真凭据的 `has_api_key: true`。

改法是把判据从「有没有 Key」换成「**这个地址需不需要 Key**」。
新增 `providers/base.py: is_loopback_base_url()`，只对 `127.0.0.0/8`、
`::1`、`localhost` 放宽。三处判断都读同一个函数：`build_provider()`、
连接测试端点、就绪报告。

两个刻意的界限：

- **局域网地址不算**。`192.168.*` / `10.*` 已经跨机器，凭据照常要求。
- **不做 DNS 解析**。DNS 能把任意域名指到 127.0.0.1，跟着解析走等于让
  「要不要凭据」由外部记录决定，还会让一次配置校验依赖网络。
  所以 `localhost.example.com` 判为远端。

占位 Key 用 `"local-no-auth"` 而不是空串：`AsyncOpenAI(api_key="")` 会发出
一个空 Bearer 头，部分服务端与反代会当成格式错误的鉴权直接 400 ——
那条 400 看起来像「本地服务坏了」，实际是我们发歪了。

### 23.3 挡路的第二处：连接测试固定发聊天请求

`test_connection_with_model()` 永远构造一个 `CompletionRequest`。
拿它测 embedding 模型是**发错了协议**：上游回 404 或「该模型不支持 chat」，
而这条错误与「模型名写错」「Base URL 多带了 /v1」长得一模一样。
用户拿到的结论是「测试失败」，方向却全指错了。

新增 `test_embedding_with_model()`：真发一次 embeddings，断言拿到**非空向量**。
规格 25.1.1 第 4 条照办，只是请求类型换成对的那种。

多一层断言：`embed()` 只保证 `data` 非空，没保证向量本身非空。空向量进索引是
「静默的坏」—— 写入不报错，检索永远命不中。所以 `test_embedding_with_model`
单独判 `vectors[0]` 为空并抛 `EMPTY_RESPONSE`。

`run_connection_test()` 加 `probe` 参数分派。拿不到 embedding 探针时
**抛 `UnsupportedProbeError`，不回退去发聊天请求**：一个没测到真正要用的
接口的「连接成功」，比一次失败更有害 —— 用户会带着错误的信心去用它。

### 23.4 探针类型怎么定：用 flag 而不是绑定

第一版按能力绑定推断（查 `capability_bindings` 里 embedding 槽位绑的是谁）。
自己看出来不对：那样有一段空窗 —— 用户新加一条 embedding 模型配置、
**还没绑槽位**就点「测试」，那一刻按绑定推断只能得出 `chat`。

改用 `model_config.supports_embedding`。它更早可得，而且
绑 embedding 槽位本身就要求这个 flag 为真
（`ModelConfigStore.bind_capability_slot:651`），所以 flag **涵盖**了绑定态。
补了一条测试专门钉这个涵盖关系，免得日后有人把那道校验拆开之后这里悄悄退化。

为什么不让前端传就完了：前端可以传（`ConnectionTestRequest.probe`），
但「测试」按钮在模型设置页有好几个入口，任何一个忘了带这个参数，
embedding 模型就会被拿聊天请求去测。默认值放服务端，前端只在要覆盖时传。

### 23.5 顺带修掉的第三处：就绪清单永远清不空

`_collect_provider_issues()` 对没有 `api_key_ref` 的 Provider 一律报
「尚未配置 API Key」。本机端点会永远挂在这份清单上 —— 而**清不空的清单等于
没有清单**，用户很快学会连真的问题一起忽略。同一条回环判据接进去。

UI 侧同理，两处：

- `ConfigCheck` 原先把「所有 Provider 都没 Key」判成阻断。
- `ProviderSection` 的 Key 列一律显示「未配置」。设计稿里另有一档写的是
  「无需」，之前那处注释记的是「这里分不出『本机不需要』和『忘了填』」——
  现在分得出了，就该照实分开说。

前端**不**照着 `base_url` 自己判一遍，而是读后端新下发的
`ProviderView.requires_api_key`。同一条规则两份实现，分叉那天的表现是
「后端放行、前端置灰」，很难查（正是三道样式守卫里记过的盲区之一）。

放宽的是「要不要」，不是「有没有」：`has_api_key` 仍然如实是 `false`，
没有为了让 UI 好看就谎报成已配置。有一条测试钉这一点。

### 23.6 验证

| 项 | 结果 |
|---|---|
| `tests/test_local_embedding_endpoint.py`（新） | 35 passed |
| 后端全量 | **3396 passed / 6 skipped / 0 failed** |
| 前端全量（`--maxWorkers=4`） | **1314 passed** |
| `tsc --noEmit` | 干净 |

四条变异，逐条确认守卫会红：

| 变异 | 结果 |
|---|---|
| `elif is_loopback_base_url(...)` → `elif False` | 1 failed（本机地址缺 Key 也能构造） |
| `run_connection_test` 的 embed 分支静默回退成聊天 | 8 failed |
| 去掉探针推断，`probe` 一律 `chat` | 1 failed（勾了 flag 就自动发 embeddings） |
| 撤掉就绪报告的回环例外 | 1 failed（就绪报告不把本机端点报成缺 Key） |

变异过程里踩到一次自己记过的坑：用裸 `python` 跑改写脚本，
MS Store 桩静默退出、文件没改，测试全绿被我一度当成「守卫不咬」。
`grep` 确认变异是否真落进文件之后才发现。**改写文件也必须用
`./.venv/Scripts/python.exe`。**

### 23.7 已有的 `/api/memory/embedding/test` 不重复

查的时候发现 `api/memory_router.py` 早有一个 embedding 实测端点，
路子是对的（发短中文、断言非空、比对实测维度与配置维度）。它与
`/api/providers/{id}/test` 的分工是：前者要求**先绑定槽位**，
后者在绑定之前就能测。两条都留。

前者原先也被 `build_provider()` 的 Key 检查挡着 —— 那一处修好之后，
它对本机端点自动可用了。

### 23.8 顺带查出来的一个缺口：既有绑定从不复查

配真机时发现 embedding 槽位绑着一条 `supports_embedding = 0` 的模型配置，
而 readiness 报的是 `ready: true`。

写入口是有校验的（`ModelConfigStore.bind_capability_slot`，
「没有勾选『支持 embedding』」那条）。查了时间线：

| 事件 | 时间 |
|---|---|
| 这条绑定写入 | 2026-08-19 |
| 那条校验加入（`57e07e3`） | 2026-08-26 |

**绑定早于校验**。写入口已经堵上，但 `_collect_provider_issues()` 只看
Provider 层（有没有 Key、测没测过），**不复查既有绑定所指模型的能力位**。
于是一条在校验存在之前写进去的坏绑定，可以永久躲过就绪检查。

这次只有一条这样的绑定，改掉之后缺口变成潜伏状态 —— 新的坏绑定进不来了。
但校验加在写入口而不复查存量，是一类会反复出现的模式：
**加校验的那次提交，同时得回答「已经在库里的怎么办」。**
没回答就等于把问题留给下一个人，而下一个人看到的是 `ready: true`。留作下一批。

### 23.9 换绑真机模型，与「重建索引」的实情

用户交代两件事：把 embedding 槽位从「Claude Opus 5」换成本机模型，然后重建索引。
第一件直接做完了：

| 项 | 值 |
|---|---|
| 模型 | `qwen3-embedding:0.6b`（610 MB，1024 维） |
| Provider | 本机 `http://127.0.0.1:11434`，`requires_api_key: false` |
| 换绑前 | 「Claude Opus 5」—— 显示名，且 Anthropic 没有 embeddings 接口 |
| 备份 | `novel_os-20260831-175705-before-embedding-bind.db` |

第二件不成立，两层原因：

1. **库里没有可索引的内容。** committed 章节、canon 资产、Lorebook 条目、
   知识库文档全是 0。我此前说过「补不了旧数据」——**那句是错的**，没有旧数据。
2. **项目级重建没有 HTTP 入口。** 只有 `/api/knowledge/documents/{id}/reindex`
   这一条单文档路由，`rebuild_project_index()` 在 UI 上点不到。

所以按字面执行会得到一个空操作，还会让人以为验过了。真正有价值的是证明这条链
在真实模型下能通 —— 这样用户写下第一条设定时它确实会进索引。

### 23.10 全链验证暴露出：第 22 节那个修复漏了「新建」

用临时库 + 真实 Ollama 跑全链（建配置 → 写设定 → 队列 → 嵌入 → 检索），
第 4 步就断了：Lorebook 排上了队，**canon 资产没有**。

原因是第 22 节我自己的修复不完整。当时接了四条路径：

| 路径 | 22 节接了 | 本轮 |
|---|---|---|
| `change_asset_status` | ✓ | |
| `update_asset` | ✓ | |
| `delete_asset` / `restore_asset` | ✓ | |
| **`create_asset`** | **漏** | ✓ 补上 |

漏掉的恰好是用户最常走的那条：手工录入表单、导入旧文都是
`create_asset(status='canon')` 一次到位，不经过 `change_asset_status`。
那条设定从写下起就不在索引里 —— 数据库里是好的，UI 上看得见，
只有 AI 检索不到。和 22.2 说的是同一种难查法。

**新建时刻意只在 canon 排队**，与另外几条不同：那几条即使目标不是 canon 也要排
delete（资产可能已经在索引里），而新建的 `asset_id` 从未进过索引，给每条
candidate 提案都排一次 delete 只会让 outbox 堆满对不存在 id 的删除。
candidate 想进索引必须先经 `change_asset_status`，那条路上已有入队。

两条回归测试进 `test_bible_vector_enqueue.py`（canon 排 upsert、candidate 不排）。
把 `if status == "canon"` 改成 `if False` 后 canon 那条如期失败，守卫咬得住。

### 23.11 链通了

补完之后全链跑通。检索用的是刻意不重叠的措辞，验的是语义而不是关键词：

| 查询 | 命中第一 | 距离 |
|---|---|---|
| 谁在教年轻人用剑 | 资产「沈玄舟」（原文写「剑术教习」） | 0.90 |
| 书院一年里停课的那段时间 | Lorebook「雪夜规矩」（原文写「闭门七日」「不授剑」） | 0.99 |

两个查询和命中文本没有共同词汇，且排序随查询在两种来源间正确翻转。

一处**是我脚本的问题、不是生产缺陷**，记下来免得下次误判：`ResolvedEmbedding`
在 `secret_store is None` 时直接报「密钥存储未就绪」，看着像第三处挡路，
但生产侧（`main.py:458`）恒定传真实 store，那条分支只在启动半失败时可能走到。
改脚本照生产的样子传，不动生产代码。

### 23.12 留给用户的一条

`qwen3-embedding:0.6b` 落在 `C:\Users\Honglei\.ollama\models`（`OLLAMA_MODELS`
未设）。C 盘 89% 已用、剩 23G；D 盘剩 59G。与项目的 D 盘纪律不一致，
但 Ollama 是项目外的工具，没有替用户改环境变量。要挪的话设 `OLLAMA_MODELS`
到 D 盘后重新 pull。

## 24. 补上两处「留作下一批」，以及顺手查出的第三处（2026-08-31）

23.8 记的「就绪清单不复查存量绑定」与 23.9 记的「重建没有入口」都留了尾巴。
这一轮做掉，过程中发现第三处比前两处更严重。

### 24.1 就绪清单复查存量绑定

`ModelResolver._collect_binding_issues()`，新字段 `ReadinessReport.binding_issues`。
判据与写入口 `bind_capability_slot()` 同一条，文案也对齐 —— 同一件事在两处说
两句不同的话，用户会以为是两种问题。查三类：

| 情形 | 症状（原先） |
|---|---|
| embedding 槽位绑到没勾「支持 embedding」的模型 | `ready: true`，检索永远命不中 |
| 绑到已停用的模型配置 | 解析时才失败 |
| 绑到已停用 Provider 下的模型 | 同上 |

**不在这里自动改数据**：绑定是用户的选择，静默改掉比报出来更糟。

与 `provider_issues` 分成两个字段而不是合并：两者要去的页面不同（Provider
卡片 vs 任务分配页的槽位下拉），混在一处用户只知道「有问题」、不知道点哪里。
前端用 `error-note` 而不是 `warning` —— 「显示已配置但实际不生效」比「还没配」
更需要立刻处理。

### 24.2 顺手查出的第三处：入队之后没有人消费

给重建加入口时先去看 `rebuild_project_index()` 怎么被调用的，结果是
**生产代码里零调用者**。再往下查 `_handle_vector_outbox`：

```python
if op["source_id"] != chapter["chapter_id"]:
    continue
```

它只消费**当前章节自己**那条。而设定与 Lorebook 也会入队，没有后台 drain
线程，`rebuild_project_index` 又没人调 —— 于是**设定排进队之后一直躺在
pending**。

这件事的分量比 23.10 那个更重：23.10 是「新建的资产不入队」，这一条是
「入队了也没人消费」。两者叠起来的效果是，第 22 节那批修复在生产里等于没生效。
我上一轮说「链通了」，通的是验证脚本手动调 `consume_vector_op` 那条路 ——
**脚本替生产代码补了它缺的那一环，于是把缺陷验成了通过**。这是这一轮最该
记住的一条：验证脚本每替生产代码做一件事，就少验了一件事。

改法是让 `_handle_vector_outbox` 清掉本项目积压。章节提交是写作循环里必然
发生的动作，挂在它上面不需要引入调度器。失败处理刻意分两种：

| 来源 | 失败时 | 为什么 |
|---|---|---|
| 本章那条 | 抛出，任务失败 | 本次提交的直接产物，用户该立刻知道 |
| 顺带清的 | 只记 outbox，不抛 | 几个月前的陈旧设定不该拖垮今天这次提交 |

没有测试钉住「只消费本章」，所以这是疏漏而不是刻意设计 —— 若是刻意的，
改它就该先问。

### 24.3 重建索引的 HTTP 入口

`POST /api/memory/projects/{project_id}/rebuild` →
`PostcommitService.rebuild_project_index_now()`。

**入队与消费必须在一个方法里**：只入队的接口会返回「已排 5 条」然后什么都
不发生，用户看到成功提示、检索照样命不中，比报错更难查。这正是 24.2 那个
缺陷的形状，不能在新接口里重演一次。

同步执行而不是丢后台：单机自用工具没有任务队列基础设施，重建量级是一本书的
canon 条目、不是无界的，用户点了按钮该等着看结果。返回 `{queued, indexed,
failed}` 三个数而不是一个：入队会去重、消费可能单条失败，只报一个数字会把
「排了 5 条、成了 3 条」显示成「成功 5」。

未绑定 embedding 时返回 409 加一句能照着做的话，不让用户拿到 LazyVectorIndex
的内部报错（规格 3.2：不静默降级）。重建成功后写维度指纹 —— 不写的话
`status()` 会继续报 `rebuild_required`，用户点了按钮、看到成功、提示却不消失。

前端：`rebuild_required` 后端一直在算，但这一屏**从来不渲染它**，加上当时没有
路由能重建，于是用户既不知道要重建、也没法重建。现在告警与按钮放在一起 ——
分开会变成「告诉你有问题，自己找地方解决」。

### 24.4 验证

| 项 | 结果 |
|---|---|
| 后端全量 | 3410 passed / 6 skipped |
| 前端全量 | 1320 passed / 86 files（`--maxWorkers=4`） |
| `tsc --noEmit` | 干净 |
| `cargo fmt --check` | 干净 |
| `cargo test` | 13 passed |

新增守卫 9 条（后端）+ 6 条（前端）。两条关键的都做了变异验证：
把 `if status == "canon"` 改成 `if False`、把 `source_id` 过滤加回去，
对应测试如期失败。

真机端到端（临时数据目录 + 真实 Ollama，**走 HTTP 而不是直调 service**）：

```
[1] 本机 Provider requires_api_key=False ✓
[2] /api/memory/embedding/test → 1024 维，8437 ms
[3] StateManager 写 1 条 canon 设定 + 1 条 Lorebook
[4] POST /rebuild → queued=2 indexed=2 failed=0
[5] semantic_search_enabled=True，rebuild_required 已清
[6] 「谁在教年轻人用剑」→ 资产第一（0.93）
    「书院一年里停课的那段时间」→ Lorebook 第一（0.99）
```

查询与命中文本没有共同词汇（「停课」vs「闭门七日」「不授剑」），排序随查询在
两种来源间正确翻转。这一轮刻意走 HTTP：上一轮直调 service 的脚本就是因为
替生产代码补了消费那一环，才把 24.2 的缺陷验成了通过。

真库上另外验了两件：`/api/readiness` 的 `binding_issues` 为 `[]`（那条坏绑定
已改掉），以及在浏览器里点「重建索引」真的返回后端那句「没有可索引的内容」
—— 前后端接通，且 `queued=0` 再次印证真库里确实没有可索引的东西。


## 25. 知识库管理的四项（2026-08-31）

用户给了三张 Cherry Studio 的截图，问「知识库和设定库以及嵌入模型能不能做成
这样类似的管理」。拆出来是四项，用户要求全做，并授权用桌面上《群星死去以前》
的真实设定文件测。

四项分别是：批量导入设定、命名知识库 + 分域检索开关、管理界面重排 + 四种数据源、
每个库自己绑 embedding 模型。前三项的细节记在 20、21 两节与迁移 020/021 的
文件头里，这一节只记第 4 项，以及它牵出来的两处清单缺口。

### 25.1 第 4 项不是偏好问题，是 Chroma 的约束

一个 Chroma collection 绑定一个 embedding 函数，因而只有一种维度。所以
「这个库用另一个模型」必然意味着「这个库进另一个 collection」——没有
「同一个 collection 里混着两种维度的向量」这个选项。这句话写在迁移 022 的
文件头，而不是写成一条设计取舍：它不是我们选的。

### 25.2 collection 的键取 `model_config_id`，不取 wire model ID

同一个 wire ID 可以配在两个 Provider 下（CLAUDE.md 记的那条：显示名不保证
唯一，wire ID 也不保证唯一地指向同一个服务）。两个 Provider 的向量空间可以
不同，按 wire ID 合并就把它们混进一个 collection——而这个失败模式是**静默的
检索质量下降**，不会报错。

代价是两份等价配置不共享向量。接受这个代价：反过来那种错误查不出来。

`collection_name_for(None)` 保持返回 `DEFAULT_COLLECTION`。这一条决定了
「升级到 022」不需要重建任何索引：没绑模型的库仍然读写原来那个 collection。

### 25.3 测试抓出来的一个真实设计错误：全局 collection 有两个所有者

第一版让 router 回答所有库的索引句柄，unbound 的库也由它开一个指向
`DEFAULT_COLLECTION` 的句柄。接线之后 10 条既有测试失败（7 条在
`TestScopedSearch`，3 条在 `test_knowledge_api`），日志是
`取索引句柄失败（library=external）`。

表面原因是测试注入在 `app.state.vector_index` 上的假索引收不到 upsert。
真正的原因严重得多：生产上那会让同一个 `chroma.sqlite3` 上有两个 Chroma
句柄，正是「重建索引删目录时 WinError 32」的成因——而报错位置与真正没关掉
的那个句柄毫无关系。

正确的划分是：**`DEFAULT_COLLECTION` 只有一个所有者**，即 `main.py` 装配的
`LazyVectorIndex`。router 只回答绑了模型的库，unbound 库返回 `None`，服务层
落回 `self._vector_index`。分组决策也归服务层（`group_by_model` +
`_search_across_models`）。这条规则同时写进 `index_for` 与 `_index_for_library`
两处 docstring。

顺带的好处：一个库都没绑模型时，检索路径与 022 之前逐字相同。

### 25.4 不声称跨模型可比

一次检索的范围里可以有多个模型。合并结果只是为了让「取前 N 条」确定
（`group_by_model` 把 `None` 组排最前，其余按 id 排序，否则同一次检索两次
跑出不同结果）。相关度数值本身不可比，所以后端那句消息明说
「跨模型的数值不能直接比大小」，左栏也有对应提示。

两条测试锁住两个方向：两个模型时那句话必须出现，一个模型时必须不出现。
无条件提示等于永远在提示，用户会学会忽略它。

### 25.5 下拉不按「看起来像 embedding 模型」过滤

`supports_embedding` 是用户自己勾的 flag，它只影响排序，不做过滤。按模型名
猜哪个是 embedding 模型，本身就是最高原则 15、16 禁止的硬编码。停用的配置
也照样列出并标「［已停用］」——藏起来的话，绑了它的库会显示成「跟随全局」，
那是假信息。

### 25.6 两处清单缺口，由既有守卫抓出

全量跑出 2 条失败，都不是新代码的 bug，是两份**写死的清单**没跟上：

1. `test_no_new_historical_migration` 的迁移清单。这正是它的用途：让「悄悄多
   一个迁移」不可能发生。补上 022，并把「为什么加它」写进 docstring。
2. `test_export_and_import_table_sets_are_identical`：新表既不在导出清单里，
   也没写明为什么不导出。

第 2 条要真做决定。结论是**不导出**，决定性的理由是外键：
`model_config_id` 指向 `model_configs`，而那张表在排除清单里（全局模型配置
不属于项目数据），连接上 `PRAGMA foreign_keys=ON` 是开着的——带过去而目标
实例没有那份配置，导入会直接以外键失败告终。

代价写在排除理由旁边：同机备份还原之后各库回到「跟随全局」，要重新选一次。
可接受，因为向量本来也不随归档走（`knowledge_chunks` 同样排除），导入端
无论如何都要重建一次索引；而且状态是**如实显示**的。反过来（带上一个查不到
的 config id）才是真的坏：那种库的文档一条都进不了索引，界面上却看不出来。

### 25.7 验证

| 项 | 结果 |
|---|---|
| 后端全量 | 3538 passed / 6 skipped（基线 3511 + 新增 27） |
| 前端全量 | 1406 passed / 89 files（`--maxWorkers=4`，基线 1392 + 14） |
| `tsc --noEmit` | 干净 |
| 三道样式守卫 | 20 passed |

第 3 项走真实数据端到端验过：《群星死去以前》7 个文件、190,111 字符、
切出 1230 块，并做了一次归档往返。临时目录 `.tmp\phase11-verify` 已清理。

验证脚本自身出过两处错，都记下来：一是 `generate_launch_token` 在 `main` 而不在
`utils.auth`（后者只有 `TOKEN_HEADER` 与中间件）；二是我凭印象写了不存在的归档
端点。还有两条断言失败**是我的断言错了，不是代码缺陷**——那个全新数据目录里
没绑 embedding，`search` 在 `_resolve_scope` 之前就短路了；改法是挂上项目自带
的离线测试替身，让范围逻辑真跑在 1230 块真实数据上。

### 25.8 三件要说清的事

- **「链接」数据源是这个工具第一次向用户输入的地址发出请求。** DNS rebinding
  的残余风险记录在案，没有声称已关闭。
- **`qwen3-embedding:0.6b` 落在 C 盘**，因为 `OLLAMA_MODELS` 没设。与规格 25.2
  「一切在 D 盘」不符，但那是 Ollama 自己的模型目录，不在本仓库管辖范围内。
- **每个库自己绑模型之后，跨模型的相关度数值不可比。** 界面与后端消息都说了
  这句，但值得单独提一次：换库对比检索结果时这会真的影响判断。

### 25.9 仍未接的

- `summary` 这个 source_type 至今没有生产者（第 22.6 节那条，未变）。
- 第 1 项里「同名提案跨切块撞车」的标记方式还没定。
- crewai 的 ResourceWarning 抑制仍搁置：那要改 `pytest.ini`，在禁令里。
- 尚未提交任何东西。


## 26. 摘要那一档终于有了生产者，以及一张全错的标签表（2026-09-01）

### 26.1 `summary` 是死代码，接上它的理由不是对称性

`vector_outbox.source_type` 的 CHECK 从迁移 002 起就有四档，
`PostcommitService._vector_source_text()` 也一直认得 `summary` 并写好了取值
SQL。但**生产侧从来没有任何一处排过这种行**——第 22 节修好了 `bible_asset`
与 `lorebook`，`summary` 留着没动，第 22.6、25.9 两处都记了「至今没接」。

真正的理由在检索粒度，不在补齐四种类型：`ChromaVectorIndex.upsert()`
一个来源存**一条**文档，不切块。所以一章三千字被压成一个向量，语义被摊平；
而整章原文发给 embedding 端点时截不截、截在哪由上游决定，本项目这边没有
任何截断处理（`vector_index.py`、`providers/` 下都搜不到截断逻辑，这一点我
没实测上游行为，不当结论说）。两百字的摘要不吃这两个问题，它是章节这一层
真正可检索的粒度。

### 26.2 两侧都要接，只接一侧会让重建倒退

- 增量：`StateManager.save_chapter_summary()` 里排一条 `summary` upsert。
  排队与业务写入同一事务，Canon 回滚时 outbox 一并回滚。
- 重建：`rebuild_project_index()` 补一条只取非空摘要的查询。

只接增量的话，重建会让索引**倒退**——这与 Lorebook 当初那条是同一个形状
（第 22 节那段注释已经写过一次）：旧摘要向量还在，此后新增的摘要在下一次
重建时又被漏掉，于是「重建一次」变成一个让索引时新时旧的操作。

只取非空摘要是因为 `upsert()` 遇空文本会转成 delete，排一条空摘要等于排一次
删除，且让 `queued` 这个数字对不上用户能看到的东西。

摘要那条与正文那条互不干扰：`source_type` 不同、doc id 不同，队列去重键是
`(project_id, source_type, source_id)`。检索时正文命中给原话，摘要命中给
「那一章讲了什么」。有一条测试专门钉住「写摘要不会把正文从索引里挤掉」——
真挤掉了的话检索还能命中摘要，看起来一切正常。

### 26.3 顺手发现：检索结果的类型标签一个都对不上

`RetrievalTest.tsx` 的 `SOURCE_TYPE_LABEL` 原先是：

```
knowledge_chunk / chapter_summary / volume_summary / chapter_content
```

后端真发的是 `knowledge_chunk` 加 `vector_outbox` 那四档。也就是**三个键
后端一个都不发，而后端真会发的四个一个条目都没有**。表现是类型标签显示成
英文标识符，又正好被「未知值原样显示」那条兜底盖住，看起来像是故意的，
所以一直没人发现。

改成按实际值列全五个，并按值逐一钉住测试。摘要与正文分开列：排查检索质量时
「这一章讲了什么对上了」与「原话对上了」要分得开。

### 26.4 验证

| 项 | 结果 |
|---|---|
| 后端全量 | 3545 passed / 6 skipped（上一轮 3538，+7） |
| 前端全量 | 1411 passed / 89 files（上一轮 1406，+5） |
| `tsc --noEmit` | 干净 |

三处变异验证都做了：把重建那个循环改成 `for row in []`（重建漏摘要的测试如期
KeyError）、把增量那次入队包进 `if False`（三条如期失败）、把 `summary` 键写回
`chapter_summary`（标签那条如期失败）。

### 26.5 查出来但没做的一件：正文本身不切块

`knowledge_documents` 那条路有 `knowledge_chunks`，切块、有偏移量；而**小说
正文这条路没有**，一章就是一个向量。摘要补上了章节这一层的可检索性，但
「在第几段」这种定位仍然做不到，长章节的正文命中质量也仍然被摊平。

没顺手做，因为它要改 doc id 方案、删除语义（一个来源对多条向量）与
`source_type` 契约三处，属于另一个量级的改动，值得单独判断要不要做，而不是
夹在这一轮里。





---

## 27. 槽位 10 接线：语义检索真正进了写作提示

### 27.1 为什么这一节是前面几轮的前提

前几轮把设定库、Lorebook、章节摘要都接进了向量索引，验证方式是「检索测试」
那个诊断入口 —— 它确实能查到东西。但 `context_builder.py` 里槽位 10 是写死的：

```python
gathered.unavailable[ContextSourceType.SEMANTIC_SEARCH] = (
    "deferred_phase",
    "语义检索属 MVP 暂缓项（规格 21.2），当前未启用。"
)
```

也就是说，索引里的一切**只喂给诊断页面**，一条都进不了写作提示。
前面几轮的向量工作对「AI 写出来的章节」零影响。

规格 21.2 把语义检索列为 MVP 暂缓项，那是在 Chroma 还没接的时候写的。
现在索引、embedding 槽位、per-library 绑定、四档生产者全都在位，
暂缓的前提已经不成立。而规格 11.2 给了槽位 10 明确的位置与约束
（第 10 项「可选，仅在预算有余时」，末句「语义检索只是补充，绝不能替代
标签与 Canon」），按那两条实现即可。

### 27.2 它补的是什么

前 9 类靠**标签**与**结构关系**取数：标签命中、出场角色、到期伏笔、最近 N 章。
凡是没被标签命中、又不在最近几章里的东西，前 9 类一律取不到 —— 比如第 12 章
埋的一个设定，到第 80 章突然又相关了，而当初没人给它打上「这一章会用到」的标签。
那正是长篇最容易崩的地方。

### 27.3 核心设计：索引只排序，内容从 SQLite 回读

命中之后不用索引里的文本，只拿 `source_id` 回 SQLite 查一遍再渲染。
一个决定同时解决三件事：

- 索引里的文本可能是几个月前的旧版本（索引是派生数据，允许滞后，原则 14）；
- 分层可能已经从 canon 改成 candidate —— 用索引里的文本就是注入未确认内容
  （违反原则 13），而且完全静默；
- Lorebook 的「停用」是 SQLite 里的状态，索引不知道 —— 用索引文本等于绕过
  用户的停用动作。

回读时不该注入的一律返回 None，计入「滞后命中」并在原因里告诉用户重建索引。

### 27.4 五道闸门

| 闸门 | 挡的是什么 |
|---|---|
| `knowledge_chunk` 一律不进 | 知识库装的是别人的小说与参考资料（原则 17） |
| 只收 `status == 'canon'` | 这一类是系统自己挑的，没有人工确认环节兜得住 |
| 去重键比对前 9 类 | 同一条设定注两遍会让模型以为它被强调了 |
| 最多 5 条、距离上限 0.75 | 不设限时它会把「补充」变成主体 |
| `chapter` 那一档不接 | 一整章三千字会一口吃掉预算余量 |

距离阈值值得单独说：向量检索**永远给得出答案**，它不会说「没有相关的」。
没有阈值时，一个与本作无关的查询词照样返回「最近的」几条，
而那几条会以「系统认为相关的前情」身份进 prompt —— 比不注入更坏。

### 27.5 失败一律降级

`vector_index` 是 `ContextBuilder.__init__` 的**可选**参数。只有 `main.py`
拿得到句柄，另外四处构造点（对话链路等）不传，槽位 10 保持不可用 —— 这是刻意的：
对话不能污染小说记忆（原则 17）。

`search()` 抛异常时记 warning、标不可用、**不 raise**。按规格它是「可选，
仅在预算有余时」，把它做成能阻断出章的东西与它的地位完全不符。

原因用 `not_configured` 而不是 `deferred_phase`：功能已经实现，是这条路径
没接线或索引没建 —— 对用户来说下一步完全不同。

### 27.6 「仅在预算有余时」不需要额外判断

`SEMANTIC_SEARCH` 在 `ContextSourceType` 里排最后（`SOURCE_ORDER` = 10），
且在 `PARTIALLY_TRUNCATABLE` 而不在 `UNTRIMMABLE`。裁剪从后往前，
所以它天然第一个被丢。Schema 层的顺序、可截断性、标签此前就已全部就位，
缺的只有取数 —— 这也是为什么这次改动集中在一个方法上。

### 27.7 顺手修掉的两个既有缺陷

**（1）去重键口径分叉。** 第 9 类滚动摘要的 `source_id` 是 `chapter:{章号}`，
而 `summary` 命中给的是 chapter_id。我最初以为「两者同一个值所以天然挡住」，
写测试时发现是错的 —— 同一章的摘要会注两遍。改成由 `_render_semantic_hit`
按来源类型额外给一个去重键。

**（2）不可用理由的具体说明一直被丢掉。** `_build_manifest` 里那行
`for kind, (reason, _note) in ...` 把 note 丢了 —— 这是 committed 版本就有的，
影响**全部十类来源**：Builder 每一处 unavailable 都写了一段「发生了什么、
可以怎么做」，而到达 UI 的只有四个枚举字面量之一，于是十类来源的不可用理由
在界面上全长一个样。规格 23.1 要求的「说明可以怎么做」实际上没有交付。

补了 `SourceManifestEntry.excluded_detail`（可选字段，加法改动），
前端 `ContextReport` 优先显示它、缺失时退回枚举译文。

**（3）标题不再单独构成检索词。** 章节标题的默认值是自动生成的序号
（`第 30 章`），没有任何语义。拿它去检索，返回的是「离这个无意义词最近的五条」，
而距离阈值挡不住 —— 距离量的是与那个无意义查询词的距离。现在判空看的是
「有没有实质内容」（目标 / 标签 / 出场角色），标题只在已有实质内容时附上去。

### 27.8 验证

新增 `backend/tests/test_context_semantic_slot.py`，20 passed。
全量：后端 **3565 passed / 6 skipped**（基线 3545，+20），
前端 **1413 passed / 89 files**（基线 1411，+2），`tsc --noEmit` 干净。

变异验证两处，都是「失败形态静默」的那种断言：

1. **`knowledge_chunk` 闸门 —— 第一次变异存活。** 这是个真发现：
   把那行改坏，切块照样不注入，因为 `_render_semantic_hit` 对认不出的来源
   返回 None，于是它从「滞后命中」那条路掉出去。也就是说光断言「没注入」
   根本测不到闸门在不在，而切块被当成滞后命中还会给出错误建议
   （「重建索引可以清掉它们」—— 切块本来就该待在索引里）。
   补了一条断言在原因文案上，重跑变异，这次失败。
2. **canon 判断 —— 变异即失败**，candidate 被注入。顺手把返回的 status
   从写死 `"canon"` 改成取自记录：万一那道判断被改坏，让 `ContextSection`
   的类型校验炸掉，比静默给 candidate 贴上 canon 标签要好。理由同 `_make`。

删除 `docs/semantic-slot-10-handoff.md`：它描述的未完成状态已经完成，留着是误导。
