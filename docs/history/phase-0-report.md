# Phase 0 阶段报告

按开发规格书第 23 章要求的 7 项输出。

- 阶段：Phase 0 项目脚手架与技术验证
- 完成日期：2026-08-13
- 设计记录：`docs\phase-0-design.md`（14 项设计，2233 行）
- 状态：**规格第 22 章 Phase 0 与第 30.3 节的完成标准已全部满足**

---

## 1. 本阶段完成的功能清单

### 1.1 环境与工作区（规格 25.2、30.1 第 1-7 步）

- 校验 D 盘存在且可用空间充足（当前 50.87 GiB，规格要求不少于 15 GiB）
- 核对 vendor 只读源码：两个 commit SHA 与 `ORIGIN.md` 完全一致，
  许可证均为 MIT，规格 9.3 指定的 10 个源码位置全部存在
- 按规格 25.2 创建 `PROJECT_ROOT` 与 `RUNTIME_ROOT` 的全部目录
- `scripts\dev-env.ps1`：设置全部受控环境变量，含 D 盘空间校验与目录自愈
- 规格书已复制为 `docs\Novel-OS-Desktop-开发规格书.md`（SHA256 与桌面源文件一致）
- git 仓库初始化在 `main` 分支，`.gitignore` 生效（未执行 commit，符合 30.1 第 7 条）
- Rust 1.97.1 安装至 D 盘（`--no-modify-path`），C 盘用户目录无 `.cargo` / `.rustup`

### 1.2 Python sidecar（规格 19.2、19.3、26.1）

- FastAPI 应用，`GET /health` 返回版本、PID、启动时间、uptime、数据目录、遥测状态
- 随机端口：`bind 127.0.0.1:0` 由系统分配，硬编码只绑回环地址
- 高熵启动令牌：`secrets.token_urlsafe(32)`，约 256 位熵，每次启动重新生成
- 令牌校验中间件：无豁免路径，常量时间比较，401/403 区分，中文错误提示
- 与 Tauri 的 stdout 单行 JSON 握手协议（令牌不走命令行参数，避免 WMI 读取）
- 父进程看门狗：1 秒轮询，父进程消失后自行退出
- 日志：滚动文件（8 MiB × 5）+ stderr，stdout 保留给握手协议
- 日志脱敏：`mask_api_key()` 只留尾 4 位，`content_digest()` 只记 hash 与长度
- 运行数据路径解析：统一由 `NOVEL_OS_DATA_DIR` 定位，不落 `%APPDATA%`

### 1.3 遥测关闭（规格 9.8、24.3）

- `backend/main.py` 顶部（第 1-34 行，早于所有 import）设置三个 CrewAI 开关
- 主动清除 7 个 LangChain / LangSmith 云端追踪变量
- 四处冗余设置：`main.py`、`tests/conftest.py`、Rust 侧 `.env()`、`dev-env.ps1`
- 三层验证测试，含 mock OTLP exporter 后运行真实 Crew 并断言零调用

### 1.4 Provider 抽象与 Fake Provider（规格 24.1、25.1.1）

- `ModelProvider` 抽象基类：`complete` / `stream_complete` / `test_connection`
- `ProviderError` 分类（8 种），错误信息含实际请求 URL（规格 25.1.1 第 5 条）
- `normalize_base_url()`：去尾斜杠与尾部 `/v1`，防止拼出 `/v1/v1/messages`
- Fake Provider：可预测文本、结构化 JSON、流式切块，
  可模拟超时 / 限流 / 非法 JSON / 空内容 / 404
- 不依赖任何真实 API Key

### 1.5 Tauri 桌面外壳（规格 2、19.2、30.3）

- Tauri 2.x + React 19 + TypeScript 5.9.3（strict）+ Vite 8 + Zustand
- Rust 侧 sidecar 生命周期管理：启动、握手解析（60 秒超时）、防御性校验、终止
- 三重退出保障：`CloseRequested` 事件、`RunEvent::Exit` 兜底、Python 侧看门狗
- 终止流程：关管道 → 5 秒宽限轮询 → `kill()` → `wait()` 回收，不留僵尸
- 前端 `sidecarClient.ts` 作为唯一后端调用出口，自动附带令牌；
  令牌只存模块闭包，不进 Zustand store
- Phase 0 验证界面：显示连接状态、健康信息、遥测状态，深色主题
- `capabilities/default.json` 只开 `core:default`，未引入 shell / fs 插件

### 1.6 测试与验证

- 67 项 pytest 全部通过
- `scripts\verify-phase0.ps1`：21 项端到端验证全部通过
- 前端 `tsc --noEmit` 与 `vite build` 通过
- `cargo build` 通过，零 warning
- Tauri 窗口实际启动验证，进程树与清理行为已实测

---

## 2. 新增或修改的文件清单

### 2.1 文档

| 路径 | 说明 |
| --- | --- |
| `docs\Novel-OS-Desktop-开发规格书.md` | 规格书工作区副本，SHA256 与源文件一致 |
| `docs\phase-0-design.md` | 30.2 节要求的 14 项设计，2233 行 |
| `docs\phase-0-report.md` | 本文件 |

### 2.2 脚本

| 路径 | 说明 |
| --- | --- |
| `scripts\dev-env.ps1` | 开发环境入口。D 盘空间校验、目录自愈、全部受控环境变量 |
| `scripts\verify-phase0.ps1` | Phase 0 端到端验证，21 项检查 |

两个脚本均为 **UTF-8 with BOM**（见第 6 项已知限制）。

### 2.3 后端

| 路径 | 说明 |
| --- | --- |
| `backend\main.py` | 入口。顶部关遥测、随机端口、令牌生成、握手、看门狗 |
| `backend\requirements.txt` | 精确锁定 12 个直接依赖 |
| `backend\pytest.ini` | 测试配置，asyncio strict 模式 |
| `backend\api\health.py` | `GET /health` |
| `backend\utils\auth.py` | `LaunchTokenMiddleware` |
| `backend\utils\paths.py` | `RuntimePaths` 运行数据路径解析 |
| `backend\utils\logging_setup.py` | 日志配置、`mask_api_key`、`content_digest` |
| `backend\providers\base.py` | Provider 抽象、错误分类、`normalize_base_url` |
| `backend\providers\fake.py` | Fake Provider |
| `backend\tests\conftest.py` | 最早期关遥测、`sys.path` 注入、临时数据目录 fixture |
| `backend\tests\support\fake_llm.py` | CrewAI 用假 LLM（继承 `BaseLLM`） |
| `backend\tests\test_telemetry_disabled.py` | 遥测三层验证 |
| `backend\tests\test_launch_token.py` | 令牌拦截、端口、健康检查 |
| `backend\tests\test_fake_provider.py` | Fake Provider 与 Base URL 规范化 |
| `backend\tests\test_paths_and_logging.py` | 路径解析与日志脱敏 |

另有各包的 `__init__.py`（`api`、`agents`、`workflows`、`database`、`models`、
`memory`、`providers`、`schemas`、`services`、`tests`、`utils`）与空目录
`prompts\shared`、`config\genre_profiles`（后续阶段填充）。

### 2.4 前端

| 路径 | 说明 |
| --- | --- |
| `frontend\package.json` | 精确锁版本，含 `package-lock.json` |
| `frontend\tsconfig.json` / `tsconfig.node.json` | strict + `noUncheckedIndexedAccess` |
| `frontend\vite.config.ts` | 固定 dev 端口 5183，`strictPort` |
| `frontend\index.html` | `lang="zh-CN"` |
| `frontend\src\main.tsx` | 挂载点 |
| `frontend\src\app\App.tsx` | Phase 0 验证界面 |
| `frontend\src\services\sidecarClient.ts` | 唯一后端调用出口 |
| `frontend\src\stores\sidecarStore.ts` | Zustand 连接状态（不含令牌） |
| `frontend\src\types\sidecar.ts` | 类型定义 |
| `frontend\src\styles\global.css` | 深色主题基础样式 |

### 2.5 Tauri（Rust）

| 路径 | 说明 |
| --- | --- |
| `frontend\src-tauri\Cargo.toml` / `Cargo.lock` | 依赖：tauri 2、serde、serde_json |
| `frontend\src-tauri\build.rs` | `tauri_build::build()` |
| `frontend\src-tauri\tauri.conf.json` | 窗口 1440×900、深色、CSP 限制 connect-src |
| `frontend\src-tauri\capabilities\default.json` | 仅 `core:default` |
| `frontend\src-tauri\src\main.rs` | 入口 |
| `frontend\src-tauri\src\lib.rs` | 应用装配、Tauri command、退出清理 |
| `frontend\src-tauri\src\sidecar.rs` | sidecar 启动、握手、防御性校验、终止 |
| `frontend\src-tauri\icons\` | 仅 Windows 所需图标（已删除 iOS / Android 资源） |

### 2.6 其他

| 路径 | 说明 |
| --- | --- |
| `.gitignore` | 排除工具链、缓存、构建产物、venv、依赖、运行数据、vendor |

---

## 3. 数据库变更与迁移脚本说明

**Phase 0 未创建任何数据库，无迁移脚本。**

规格第 22 章把「SQLite schema、迁移、FTS5、State Manager」列在 Phase 1，
Phase 0 只负责设计。因此：

- `D:\Novel-OS-Desktop-Data\novel_os.db` 尚不存在
- `RuntimePaths.db_path` 已定义指向该位置，供 Phase 1 使用
- 完整表结构设计见 `docs\phase-0-design.md` 第 3 项，含 37 张表
  （36 张业务表 + `schema_migrations`）、索引、外键与级联策略、
  FTS5 虚拟表与触发器
  <!-- 本行原写「30 张表」，是撰写本报告时的计数错误；
       设计文档第 3 项从头到尾定义的都是 37 张，Phase 1 已按实际数量核对更正。 -->

Phase 1 落地时的关键约定（已在设计文档中确定）：

- `PRAGMA journal_mode=WAL`、`foreign_keys=ON`、`synchronous=NORMAL`
- 主键统一 `TEXT`（UUID），时间统一 ISO 8601 UTC 字符串
- `schema_migrations` 表记录版本与 checksum
- `workflow_checkpoints` 与 `workflow_checkpoint_writes` 是本项目自己的表，
  不用 `langgraph-checkpoint-sqlite` 的默认结构（规格 9.6）

---

## 4. 如何运行与如何验证

### 4.1 首次准备

```powershell
# 必须用点号 dot-source，否则环境变量只在子进程生效
. D:\Novel-OS-Desktop\scripts\dev-env.ps1

D:\Novel-OS-Desktop\backend\.venv\Scripts\python.exe -m pip install -r D:\Novel-OS-Desktop\backend\requirements.txt

cd D:\Novel-OS-Desktop\frontend
npm install
```

### 4.2 启动应用

```bash
cd /d/Novel-OS-Desktop/frontend
npx tauri dev
```

预期：窗口打开，显示「后端已连接，启动令牌校验通过。」，
运行数据目录为 `D:\Novel-OS-Desktop-Data`，遥测三项均显示「已关闭」。

### 4.3 验证

```bash
# 后端测试（用 Bash，不用 PowerShell，理由见第 6 项）
cd /d/Novel-OS-Desktop/backend
./.venv/Scripts/python.exe -m pytest
```

```powershell
# 端到端环境与安全验证
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
D:\Novel-OS-Desktop\scripts\verify-phase0.ps1
```

```bash
# 前端与 Rust
cd /d/Novel-OS-Desktop/frontend && npx tsc --noEmit && npm run build
cd src-tauri && cargo build
```

### 4.4 手动验证进程清理

```powershell
# 应用运行中查进程树
Get-CimInstance Win32_Process -Filter "Name='novel-os-desktop.exe' OR Name='python.exe'" |
  Select-Object ProcessId, ParentProcessId, Name

# 关闭窗口后确认无残留（预期无输出）
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like '*Novel-OS-Desktop*main.py*' }
```

---

## 5. 已通过的测试与测试命令

### 5.1 pytest：67 项通过

```bash
cd /d/Novel-OS-Desktop/backend
./.venv/Scripts/python.exe -m pytest
# 结果：67 passed, 14 warnings in 3.04s
```

| 测试文件 | 项数 | 覆盖内容 |
| --- | --- | --- |
| `test_telemetry_disabled.py` | 15 | 环境变量、CrewAI 判定逻辑、mock OTLP 断言零调用 |
| `test_launch_token.py` | 15 | 401/403 拦截、前缀不通过、未注册路径也校验、端口随机性、健康检查载荷 |
| `test_fake_provider.py` | 21 | 可预测输出、结构化 JSON、四类失败模拟、流式切块、Base URL 规范化 |
| `test_paths_and_logging.py` | 16 | 路径优先级、子目录创建、Key 脱敏、内容摘要、stdout 不作日志槽 |

关键测试说明：

- `test_otlp_exporter_never_called_on_crew_kickoff`：monkeypatch
  `OTLPSpanExporter.export` 后构造真实 Crew 并 `kickoff()`，
  断言 export 零调用。被 patch 的实现里直接 `raise AssertionError`，
  即使列表断言失效也会立刻炸。
- `test_crewai_reports_telemetry_disabled`：直接调用 CrewAI 的
  `Telemetry._is_telemetry_disabled()`。CrewAI 升级若改了变量名，
  这条会立刻失败而非静默恢复上报。
- `test_unknown_path_also_requires_token`：未注册路径返回 401 而非 404，
  避免向未授权调用者暴露路径存在性。
- `test_token_prefix_not_accepted`：防止将来有人把比较改成 `startswith`。

14 条 warning 全部来自 CrewAI 依赖树（`crewai/crew.py` 的 DeprecationWarning、
`inspect.py` 的 sqlite ResourceWarning），不是本项目代码。

### 5.2 verify-phase0.ps1：21 项通过

```powershell
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
D:\Novel-OS-Desktop\scripts\verify-phase0.ps1
# 结果：通过 21 项，失败 0 项，退出码 0
```

| 分组 | 项数 | 内容 |
| --- | --- | --- |
| 开发环境与磁盘规则 | 9 | 四个环境变量指向 D 盘、Rust 工具链位置、C 盘无 `.cargo`/`.rustup`、编译产物位置、`src-tauri` 无本地 target、node_modules 与 npm 缓存、venv 位置 |
| sidecar 启动与安全 | 11 | 握手行、只绑 127.0.0.1、非固定高位端口、令牌熵、200/401/403、遥测状态、数据目录、无非回环监听 |
| 进程清理 | 1 | sidecar 可终止且不残留 |
| git 卫生 | 1 | `git status` 不含 venv / node_modules / 缓存 / 构建产物 / 运行数据 / vendor |

### 5.3 构建验证

| 命令 | 结果 |
| --- | --- |
| `npx tsc --noEmit` | 通过，退出码 0，无错误 |
| `npm run build` | 通过，127ms，产物 194.90 kB（gzip 62.03 kB） |
| `cargo build` | 通过，**零 warning** |

### 5.4 手动端到端验证

已实测并记录：

- Tauri 窗口启动，进程树：`novel-os-desktop.exe`(17308) →
  `python.exe`(29420, `--parent-pid 17308`) → `python.exe`(34548, uvicorn worker)
- sidecar 监听 `127.0.0.1:50494`，`Get-NetTCPConnection` 确认无非回环监听
- 运行中实例的无令牌请求返回 401
- `CloseMainWindow()` 后 Tauri 与两个 Python 进程全部退出，全局扫描无残留

---

## 6. 已知问题与限制

### 6.1 环境相关

**PowerShell 脚本必须存为 UTF-8 with BOM。**
本机是 Windows PowerShell 5.1，对无 BOM 的 `.ps1` 按系统 ANSI 代码页（GBK）解码。
规格要求所有面向用户文案用中文，脚本里的中文注释在 GBK 解码下字节错位，
会吞掉后续代码的换行，报出一串与真实原因无关的 `Unexpected token` /
`Missing closing '}'`。两个脚本已确认带 BOM（前三字节 `EF BB BF`）。
**后续新增 `.ps1` 必须照做。**

**跑 pytest 用 Bash 工具，不用 PowerShell。**
PowerShell 5.1 会把原生 exe 写到 stderr 的内容包装成 `NativeCommandError`
并把 `$?` 置为 false，即使退出码是 0。CrewAI 稳定产出 14 条警告，
会导致 PowerShell 侧输出截断在警告处，看不到 `N passed` 汇总行，容易误判为失败。

**MSVC 安装路径含空格与拼音目录**（`D:\xue xi\visual studio\huan chuan`）。
当前 Rust 链接正常，`cargo build` 通过。若将来出现链接失败，
优先怀疑这个路径。

### 6.2 依赖体积（规格 9.9 要求实测的数字）

| 项 | 实测 |
| --- | --- |
| `backend\.venv` | **754.2 MB**，166 个包 |
| Rust 工具链 `.tooling\` | 762.1 MB |
| 前端 `node_modules` | 27 个包，0 漏洞 |

754.2 MB 主要来自 CrewAI 依赖树（`chromadb`、`lancedb`、`tokenizers`、
`pdfplumber`、`openpyxl`、`opentelemetry` 全套），其中 `chromadb` 与
`lancedb` 本项目完全不用。规格 9.9 预估的「数百 MB」成立。

规格 25.1 已明确自用项目对打包体积不敏感，因此不触发 9.9 的三步收窄流程。
但已提前采取两项降耦措施：Crew 构造工厂用函数内延迟导入 CrewAI；
三个 Crew 的输入输出契约与轮数控制都在本项目手里，
使 9.9 第 3 条的退路（换自研轻量圆桌循环）只需替换节点内部实现。

### 6.3 实现层面的已知限制

**端口分配存在极小竞争窗口。**
`bind(0)` 读出端口后释放，到 uvicorn 重新绑定之间，理论上端口可能被抢。
单机自用可接受；uvicorn 绑定失败会直接报错退出，不会静默换端口，
因此不会出现「前端连到别的服务」这种更坏的情况。

**握手超时设为 60 秒。**
Python 加载 FastAPI + CrewAI 依赖树需要数秒，60 秒是宽裕值。
若机器负载极高导致超时，Tauri 会 kill 子进程并显示中文错误，窗口照常打开。

**uvicorn 起了一个子进程。**
实测进程树是 Tauri → sidecar → uvicorn worker（三层）。
两个 Python 进程的祖先都是 Tauri，关窗后一并退出，已验证无残留。

**`GET /health` 也需要令牌。**
它返回版本、PID、数据目录，属于内部信息。这意味着任何探活都必须先完成握手。
若将来需要一个无令牌的存活探针，要显式加入 `PUBLIC_PATHS` 并评估暴露面。

**CrewAI 会读 `C:\Users\Honglei\.config\crewai\settings.json`。**
这是 CrewAI 自身的配置路径，只读不写业务数据。
不违反规格 25.2 规则 6（该规则约束的是本项目的数据库、索引、日志、备份、
导出与密钥），且规则 7 明确允许第三方程序不可避免的系统级小文件留在 C 盘。

### 6.4 尚未实现（按规格属后续阶段）

| 项 | 落地阶段 |
| --- | --- |
| SQLite 建库、迁移、FTS5、State Manager | Phase 1 |
| 自定义 Checkpointer 实现（接口设计已完成） | Phase 1 |
| 真实 Provider 适配器（Anthropic / DeepSeek / OpenAI / 兼容） | Phase 2 |
| 能力槽位四级解析的代码实现（数据模型已设计） | Phase 2 |
| 30 个 Agent、Prompt 文件、LangGraph 状态图 | Phase 5 起 |
| 编辑器选型（CodeMirror 6 / Tiptap） | Phase 10 |
| 三栏工作台完整 UI | Phase 10 |
| PyInstaller 打包 | Phase 11 |

### 6.5 git 状态

仓库已初始化在 `main` 分支，**未执行任何 commit**（符合规格 30.1 第 7 条：
除非用户明确要求，不执行 commit、push 或创建远程仓库）。

`git status` 当前有 73 个待跟踪文件，全部是应入库的源码、配置、文档、锁文件。
已确认 0 条禁止项（无 `.venv`、`node_modules`、`.cache/`、`.build/`、
`.tmp/`、`.tooling/`、`novel_os.db`、vendor 源码）。

---

## 7. 下一阶段计划

### Phase 1：数据层

规格第 22 章的完成标准：「SQLite schema、迁移、FTS5、State Manager 可用、
自定义 Checkpointer 通过 LangGraph 接口测试」。

输入是 `docs\phase-0-design.md` 的第 3、4、8 项。

计划任务：

1. **迁移机制**：`backend/database/migrations/`，版本化 SQL 脚本 +
   `schema_migrations` 表记录版本与 checksum。支持从空库建到最新版。
2. **建表**：落地设计文档第 3 项的 37 张表、索引、外键。
   开 WAL、`foreign_keys=ON`。预置 30 个 `agent_id`（规格第 27 章）
   与 9 个能力槽位行。
   <!-- 本行原写「30 张表」，同上，是计数错误，非设计变更。 -->
3. **FTS5**：`chapters_fts` 虚拟表 + 三个同步触发器，trigram 分词。
   写测试验证中文子串检索（搜「林烬」能命中「林烬睁开眼」）。
4. **State Manager**：唯一 Canon 写入口。
   - 原子提交接口（章节 + TruthEvent + FactAssertion + 资产变更在同一事务）
   - Canon 写入强制同时写 `bible_asset_history`
   - Repository 类只暴露读方法
5. **自定义 Checkpointer**：`NovelOSCheckpointer(BaseCheckpointSaver[int])`。
   实现 `get_tuple` / `list` / `put` / `put_writes` / `delete_thread` 与异步版本。
   用 `WRITES_IDX_MAP` 处理特殊写入的负数索引。
   **必须跑 LangGraph 的接口测试**：构造一个最小 StateGraph，
   验证 put/get 往返、中断恢复、`workflow_checkpoints` 表确实被读写。
6. **架构守卫测试**（设计文档第 14 项风险 3 的应对）：
   用 `ast` 解析 `backend/agents/` 与 `backend/workflows/crews/` 下所有文件，
   断言未导入 `state_manager` 或 `sqlite3`。
7. **事务与回滚测试**：断言提交失败时草稿保留、Canon 未变更
   （规格 23.1「数据库写入必须用事务，失败回滚并保留草稿」）。

预期交付：迁移脚本、`backend/database/` 完整实现、Checkpointer 接口测试通过、
按规格第 23 章输出 `docs\phase-1-report.md`。

### 需要用户确认的事项

无阻断项。规格 30.4 列出的六类阻断条件均未触发。

按规格 30.1 第 11 条，**Phase 0 在此停止，等待明确确认后才进入 Phase 1**。

若对设计文档第 3 项的表结构有意见（尤其是 Story Bible 用单表 +
类型化 JSON 载荷、而非 16 张独立表这个决定），请在 Phase 1 开始前提出——
建库之后再改表结构成本明显更高。
