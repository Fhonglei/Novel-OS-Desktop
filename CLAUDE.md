# CLAUDE.md

面向在本仓库工作的 AI 助手与新加入的开发者。内容限于「不读代码就不会知道、
读错就会返工」的约定。泛用的工程常识不写在这里。

## 项目是什么

Novel OS Desktop：Windows 桌面端的多 Agent 小说编辑部。
Tauri + React + TypeScript 前端，Python FastAPI 作为 sidecar 后端。

规格书是唯一权威来源：`docs/Novel-OS-Desktop-开发规格书.md`。
代码注释里大量出现的「规格 X.Y 节」「最高原则 N」都指向它。
改动涉及架构约定时，先读规格对应条目，不要凭直觉推断。

2026-10-06 作者已决定采用五类创作职责，见规格第 0、7、8 章及
`docs/compact-writing-workflow.md`。新任务默认综合规划、整章写作、综合审稿，
修订按需运行，连续性与红线专项由作者显式选择；不再按旧 31 角色编制或
17 步默认链补齐调用。旧 Agent ID、Crew 与检查点仍需兼容，不能为精简展示删掉。
设定与记忆模型可绑定本机 OpenAI 兼容服务或 API Key 服务；不自动安装模型、
不因本机失败静默切到云端。测试数量与通过情况必须使用本次实际结果。

## 环境：一切固定在 D 盘

这是本项目最容易踩的坑。规格第 25.2 节要求工具链、缓存、构建产物、
运行数据全部落在 D 盘，不允许回退到 C 盘。

每次开发、测试、构建前，在**当前** PowerShell 进程内点号引入环境脚本：

```powershell
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
```

必须用点号（dot-sourcing）。直接执行会让环境变量只在子进程生效，回到当前
会话就丢了。

固定路径分工：

| 路径 | 用途 |
|---|---|
| `D:\Novel-OS-Desktop` | 工作区（本仓库） |
| `D:\Novel-OS-Desktop-Data` | 运行数据：数据库、日志、备份、导出、密钥 |
| `D:\Novel-OS-Desktop-vendor` | vendor 只读源码，在工作区之外 |
| `.tooling/` `.cache/` `.build/` `.tmp/` | 工具链、缓存、构建产物、临时文件 |

后四个目录已在 `.gitignore` 中，不入库。

## 命令

跑起来（浏览器模式，规格 19.5——当前主形态，桌面打包暂缓）：

```powershell
# 日常写作：按需构建前端 + 起后端，入口 http://127.0.0.1:8760
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\serve-web.ps1

# 改前端代码：vite 热更新，入口 http://127.0.0.1:5183（后端自动带起，
# 令牌经环境变量给后端、由 vite 代理注入请求头，不进浏览器）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\dev-web.ps1
```

后端测试默认串行；本地可用 `-n 4`（pytest-xdist）并行，全量约 16 分钟降到 5 分钟。
2026-10-26 起每个 worker 有独立的 basetemp 子目录与 CrewAI 存储目录
（`tests/conftest.py`），此前的「共用临时目录」问题已解决，连续三轮并行全量零失败。
CI 与交付验收仍串行跑；并行下出现**只在并行时**才有的失败，先串行复跑该文件，
确认是隔离缺口再修，别当成被测代码的问题。前端全量另有自己的限并发要求。

```powershell
# 后端全量（在 backend/ 下跑，pytest.ini 的 testpaths 指向 tests/）
cd backend; python -m pytest
# 本地并行（可选）
cd backend; python -m pytest -n 4

# 后端专项
python -m pytest tests/test_real_providers.py tests/test_models_api.py

# 前端
npm --prefix frontend test
npm --prefix frontend run typecheck

# Rust / Tauri
cargo fmt --manifest-path frontend/src-tauri/Cargo.toml -- --check
cargo test --manifest-path frontend/src-tauri/Cargo.toml
```

`backend/pytest.ini` 把 `--basetemp` 写死为 `D:/Novel-OS-Desktop/.tmp/pytest`：
Git Bash 下 Python 的 `tempfile` 读不到 `dev-env.ps1` 导出的 `TEMP`/`TMP`，
不写死就会把临时文件建到 C 盘。该目录每次运行会被清理，别往里放别的东西。

改了 backend 生产代码后，安装态验证前必须先重建 sidecar，否则验的还是旧产物：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build-sidecar.ps1 -Clean
cd frontend; npm run tauri:build
```

## 架构红线

这几条由 `backend/tests/test_architecture_guards.py` 在每次 pytest 时静态强制，
不是口头约定。违反会直接测试失败。

**`backend/agents/` 与 `backend/workflows/crews/` 下的代码不得访问数据库。**
禁止导入 `sqlite3`、`database.*`、`models.resolver`、`services.secret_store`、
`providers.registry`，也禁止出现 `StateManager`、`SecretStore`、`build_provider`
等名字。Agent 只读节点在外部组装好的 `ContextPacket`。

原因值得记住：这类违规不会立刻报错，会在几十章之后表现为「设定莫名其妙变了」，
届时极难追查。所以用测试守住，比 code review 可靠。

其余来自规格第 1 章最高原则、同样不可绕过的约定：

- **State Manager 是唯一 Canon 写入口**（原则 11）。Agent 只输出结构化结果、
  审稿意见或变更提案，不能直接改正式数据库的 Canon（原则 12）。
- **草稿不是事实**：只有用户确认后的章节修订才能成为 Canon（原则 13）。
- **SQLite 是唯一事实源**，向量库只是可删除、可重建的检索索引（原则 14）。
- **LangGraph 是唯一全局编排器**；新任务的规划与综合审稿不经过 CrewAI。
  保留的 Crew 只在旧流程兼容等特定节点内部工作（原则 9、10）。
- 对话、头脑风暴、圆桌讨论、自然语言设定输入都不能自动污染小说记忆（原则 17）。

## 模型配置：wire ID 与显示名必须分开

原则 15、16：不允许硬编码 API Key、供应商或具体模型。所有模型信息由用户在
UI 填写。代码里不应出现任何真实模型名。

`ModelConfig`（`backend/schemas/model_config.py`）的两个字段职责完全不同，
混用会导致上游报「模型不存在」或渠道路由失败：

- `model_name` —— **发给上游的 wire model ID**，原样进请求体的 `model` 字段。
  必须是服务商 API 要求的精确 ID（形如 `claude-opus-5`）。
- `display_name` —— 仅供 UI 展示，永不参与请求。

不要实现「显示名自动映射成模型 ID」这类隐式转换：显示名不保证唯一，不同
Provider 可以用相同显示名对应不同 wire ID，自动替换会掩盖配置错误，还可能
让用户调到意外的模型。

## Base URL 只存协议加主机

规格 25.1.1。存库前经 `normalize_base_url()`（`backend/providers/base.py`）
剥掉尾斜杠、`/v1`、`/chat/completions`、`/messages`；请求时由适配器补全路径。

两边都带 `/v1` 会拼出 `/v1/v1/messages`，上游返回 404，然后被误诊成
「模型不存在」。这是高频误诊来源，所以 404 的错误文案必须同时给出实际请求
URL 与 `/v1` 提示，`test_real_providers.py` 锁定了这条断言。

所有模型调用都经 `backend/providers/litellm_provider.py`（它取代了早先手写的
`anthropic.py` 与 `openai_compatible.py`）。路径补全规则在该文件头的表里：

| provider_type | 最终 URL | 鉴权头 |
|---|---|---|
| `anthropic` | `<base>/v1/messages` | `x-api-key` |
| `openai` / `openai_compatible` / `deepseek` | `<base>/v1/chat/completions` | `Authorization: Bearer` |

后三种协议一致，差异只在 Base URL 与模型名，而这两者都由用户配置。`deepseek`
刻意走 litellm 的 `openai/` 前缀而不是 `deepseek/`：后者会读环境变量并硬编码
默认域名，静默覆盖用户填的 Base URL。

用户填的「额外请求体参数」（如关闭思考模式）在 `_RecordingTransport` 发送前
合并，不交给 litellm 的 `extra_body`——anthropic 那条路会把它原样当成一个叫
`extra_body` 的字段发出去。验证这类改动要断言**线上真正收到的请求体**。

## 密钥处理

规格 19.1：明文 Key 绝不进入任何 Pydantic 模型，也绝不入库、进日志、回传前端。

唯一允许出现明文 Key 的地方是 `ProviderCreateRequest.api_key` / 
`ProviderUpdateRequest.api_key`：请求体进来后立刻 DPAPI 加密落盘，之后一律用
`api_key_ref` 引用。UI 只能看到 `has_api_key` 与 `api_key_last4`。

上游错误文本可能回显凭据或请求正文，所以 `providers/base.py` 的
`redact_error_detail()` 会在检测到
`authorization` / `bearer` / `messages` / `prompt` 字样时整段替换为脱敏提示。
新增 Provider 适配器时别忘了这一层。

## 代码约定

- **注释与用户可见文案一律中文。** 规格 23.1 要求错误信息说明「发生了什么、
  可以怎么做」，不能只抛英文异常或状态码。
- **注释写「为什么」，不写「是什么」。** 现有代码里大量注释记录的是决策理由和
  踩过的坑（例如为什么 basetemp 要写死、为什么字段不能叫 `model_config`），
  保持这个风格。涉及规格约束的地方标注规格章节号。
- **依赖版本精确锁定**，不用 `^` 或 `~`（规格 9.10）。`frontend/package.json`
  的版本号是实测存在后写死的。
- **Pydantic v2 禁止用 `model_config` 作字段名**——它是 `BaseModel` 的配置属性，
  用作字段名会直接报 `PydanticUserError`。所以 `ModelResolution` 里该字段叫
  `resolved_model`。模型类统一设 `protected_namespaces=()` 显式声明意图。
- **能力槽位有 9 个**（`CapabilitySlot`）。新增槽位必须同步改三处：规格 3.1
  表格、`001_initial_schema.sql` 的 CHECK 约束、`003_seed_agents.sql` 的种子行。
  其中 `ai_style_detection` 与 `embedding` 刻意是可选槽位，未绑定时降级运行并在
  UI 明示，不得静默跳过。

## 交付纪律

- 未绑定必需槽位时，相关功能按钮置灰并提示需要先配置，**不得静默失败或回退到
  任何内置模型**（规格 18.5、3.2）。
- 连接测试不能只探测主机可达，必须真发一次最小请求并断言响应有内容
  （规格 25.1.1 第 4 条）。
- 不通过删断言、跳测试或放宽安全校验来制造通过。
- 「请求发出去了」不等于「配置正确」；上游 5xx 不等于「服务商的问题」，
  先证明本地请求构造无差异再下结论。
