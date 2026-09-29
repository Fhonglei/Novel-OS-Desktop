# Phase 2 阶段报告

按开发规格书第 23 章要求的 7 项输出。

- 阶段：Phase 2 模型层
- 完成日期：2026-08-13
- 设计依据：`docs\phase-0-design.md` 第 5 项（能力槽位与模型解析的数据模型）
- 状态：**规格第 22 章 Phase 2 的完成标准已全部满足**

规格第 22 章 Phase 2 完成标准逐条核对：

| 标准 | 状态 |
| --- | --- |
| Provider 管理 | 5 个接口，Base URL 规范化 + 保存后回读校验，DPAPI 密钥存储 |
| 能力槽位 | 9 槽位，7 必需 / 2 可选，未绑定必需槽位时功能阻断 |
| 4 级解析 | 四级优先级，第 4 级抛异常不回退；额外禁止「绑定坏了就静默降级」 |
| 连接测试 | 真发 `POST /v1/messages` 并断言返回体有 `content`，404 带实际请求 URL |
| Crew Agent 的 llm 显式注入可用 | `NovelOSCrewLLM` 继承 CrewAI `BaseLLM`，走四级解析构造 |

---

## 1. 本阶段完成的功能清单

### 1.1 模型配置契约

`backend/schemas/model_config.py`（453 行）

- `CapabilitySlot`：规格 3.1 的 9 个槽位
- `REQUIRED_SLOTS`（7 个）与 `OPTIONAL_SLOTS`（2 个），并集覆盖全部 9 个且互不重叠
  - `ai_style_detection` 与 `embedding` 刻意可留空：规格 15.2 要求前者未绑定时
    降级到规则层 + 统计层并在 UI 提示；规格 11.2 说明后者未绑定时标签检索仍工作
- `ProviderType`：6 种类型，其中 `local` / `custom` 是规格中的「预留」项
- `IMPLEMENTED_PROVIDER_TYPES`：Phase 2 已实现的 4 种
- `ModelConfig` / `ResolvedModel` / `ModelResolution` / `ReadinessReport` /
  `AgentModelStatus` / `ConnectionTestResult` 及 API 请求体

**`ProviderConfig` 与 `ResolvedModel` 都没有明文 Key 字段** —— 只有
`api_key_ref` 与 `api_key_last4`（规格 19.1）。

### 1.2 DPAPI 密钥存储

`backend/services/secret_store.py`（337 行）

- 经 ctypes 调 `CryptProtectData` / `CryptUnprotectData`，不引入额外依赖
- 密文落 `D:\Novel-OS-Desktop-Data\secrets\<随机ref>.bin`
- 附加 entropy 让密文与本项目绑定：同一 Windows 用户下的其他程序也解不开
- **构造函数硬性校验目录不在 `%APPDATA%` / `%LOCALAPPDATA%` 之下**
  （规格 25.2 规则 6）。路径配错时启动即失败，而不是悄悄把密钥写到 C 盘
- 用随机文件名而非 `provider_id`：看到目录也无法推断哪个密文属于哪个 Provider
- 先写临时文件再原子替换：避免写入中途崩溃留下半个密文文件
- 更新 Key 时复用已有 ref，不产生新文件
- `prune_orphans()` 清理孤儿密文

**明文 Key 只在两个瞬间存在**：`store_key()` 的参数与 `load_key()` 的返回值。
其他任何地方（数据库、日志、API 响应、Pydantic 模型）都只有 ref 与 tail4。

### 1.3 模型配置写入层

`backend/database/model_config_store.py`（620 行）

**独立于 State Manager**（已获用户确认）。理由：

- State Manager 是 **Canon**（小说事实）的唯一写入口，要求 `confirmed_by`、
  强制写变更历史
- 模型配置是**应用设置**：没有 `status` 列、不参与 Canon/Plan/Candidate 分层、
  不进 ContextPacket
- 混在一起会让「只有 State Manager 能写 Canon」这条边界变模糊

能力：Provider / ModelConfig / capability_bindings / agent_model_bindings /
agent_run_overrides / model_test_results 的 CRUD。

两处值得注意的实现：

1. **Base URL 写入前规范化，保存后立即回读校验**（规格 25.1.1 第 3 条）。
   回读值与写入值不一致就抛错，而不是假定写成功了。
2. **embedding 维度变化时自动排入向量索引重建任务**（规格 3.4）。
   扫已提交章节 + Canon 资产 + 启用的 Lorebook 条目，全部写 `vector_outbox`。

### 1.4 四级模型解析

`backend/models/resolver.py`（526 行）

```text
第 1 级  agent_run_overrides   本次任务临时指定
第 2 级  agent_model_bindings  Agent 独立绑定
第 3 级  capability_bindings   Agent 所属能力槽位绑定
第 4 级  ——                    抛异常，阻断运行
```

异常层级（三种失败形态对用户意味着不同动作）：

| 异常 | 含义 | 用户该做什么 |
| --- | --- | --- |
| `AgentNotRegisteredError` | agent_id 不在注册表 | 这是代码 bug，查规格第 27 章命名表 |
| `ModelNotBoundError` | 四级全未命中 | 去绑一个模型 |
| `ModelBindingBrokenError` | 绑定指向已删/已禁用的模型 | 查那个模型为什么不可用 |

三者共同基类 `ModelResolutionError`，API 层捕获基类即可。

**关键设计：绑定坏了不回落到下一级。**
规格 3.2 禁止「静默切换模型」——用户显式把某个 Agent 绑到某个模型，
那个模型后来被禁用了，此时偷偷改用能力槽位的模型属于静默切换，
用户会拿到非预期结果而不知情。因此改为报错，并在错误文案里明确说
「按规格 3.2 禁止静默切换模型，因此不会自动改用其他模型」。

兼容性校验（规格 3.4）产出 6 类结构化警告，不阻断运行但必须在 UI 显示：
结构化输出不支持、流式不支持、上下文窗口不足、embedding 维度变化、
Provider 从未测试、Provider 最近一次测试失败。

`get_readiness()` 给出 UI 置灰依据（规格 18.5）：未绑定的必需/可选槽位、
被阻断的功能、降级运行的功能、Provider 层面的问题，全部中文描述。

`list_agent_status()` 列出 30 个 Agent 的解析状态。**单个 Agent 解析失败
不影响其他** —— 失败原因放进各自的 `error` 字段，接口仍返回 200。
这个接口的用途正是让用户看到「哪些没配好」。

### 1.5 真实 Provider 适配器

`backend/providers/anthropic.py`（389 行）与
`backend/providers/openai_compatible.py`（409 行）

两套协议的差异全部在适配器内消化：

| 项 | Anthropic | OpenAI 兼容 |
| --- | --- | --- |
| 鉴权头 | `x-api-key` | `Authorization: Bearer` |
| system | 顶层字段 | messages 里 role=system 的一条 |
| 端点 | `/v1/messages` | `/v1/chat/completions` |
| 正文位置 | `content[].text` | `choices[0].message.content` |
| 流式增量 | `content_block_delta.delta.text` | `choices[0].delta.content` |
| 结构化输出 | 无原生参数（靠 prompt + Pydantic 校验） | `response_format` |

`openai_compatible` 覆盖 `openai` / `openai_compatible` / `deepseek` 三种类型——
协议一致，差异只在 Base URL 与模型名，而这两者都由用户配置。

错误分类（规格 23.1）：401/403 → `auth_failed`，404 → `not_found`，
429 → `rate_limited`，5xx → `network`，超时 → `timeout`，
响应格式不对 → `invalid_response`，空内容 → `empty_response`。
**全部文案为中文，说明发生了什么与可以怎么做。**

流式实现要点：SSE 逐行解析，畸形行跳过而不中断整个流；
超时与网络错误的文案明确提到「已生成的部分会保留为草稿」（规格 23.1）。

### 1.6 Provider 工厂

`backend/providers/registry.py`（186 行）

**唯一的解密点。** 所有 Provider 实例都必须经这里构造，
因此明文 Key 的解密只发生在一处——上层代码拿到的是已构造好的实例。

- `build_provider()`：从 `ResolvedModel` + `SecretStore` 构造
- `build_provider_for_test()`：用明文参数直接构造，用于「用户填了 Key
  但还没保存就点连接测试」的场景。不把 Key 存到任何地方
- `run_connection_test()`：统一入口，兼容真实适配器与 Fake Provider
- `local` / `custom` 类型给出明确中文提示，不静默失败

### 1.7 CrewAI LLM 显式注入

`backend/providers/crew_llm.py`（275 行）

`NovelOSCrewLLM(BaseLLM)` 把本项目的 `ModelProvider` 包装成 CrewAI 可用的 LLM，
落实规格 9.7 第 6 条。

- `build_crew_llm(agent_id=...)` 是 Crew 节点获取 LLM 的**唯一**入口，
  强制走四级解析，因此不可能出现 CrewAI 读环境变量自选模型
- `supports_function_calling()` 返回 False（规格 9.7 第 3 条禁止 Tools 查库）；
  传入 `tools` 会被忽略并留 warning 日志
- 累计 token 用量（`call_count` / `total_input_tokens` 等），
  供节点在 Crew 跑完后写 `agent_runs`（规格 3.6）
- 同步 `call()` 与异步 Provider 的桥接：无运行中事件循环时直接 `asyncio.run()`，
  已有循环时丢到独立线程跑。Crew 内部本来串行执行，阻塞不损失并发度

### 1.8 模型管理 API

`backend/api/models_router.py`（482 行）

规格 26.1 的 12 个接口全部落地：

```text
GET    /api/providers                   列出（含 model_count 与最近测试结论）
POST   /api/providers                   新增（明文 Key 立即加密）
PUT    /api/providers/{id}              修改（clear_api_key 区分「清除」与「不改」）
DELETE /api/providers/{id}              删除（同步删密文文件）
POST   /api/providers/{id}/test         连接测试（支持临时 Key）
GET    /api/models                      列出（可按 provider_id 过滤）
POST   /api/models                      新增
GET    /api/capability-bindings         列出 9 个槽位
PUT    /api/capability-bindings/{slot}  绑定 / 解绑
GET    /api/agents                      30 个 Agent 及解析结果
PUT    /api/agents/{agent_id}/binding   Agent 级覆盖
GET    /api/readiness                   置灰依据
```

额外加了 `GET /api/agents/{agent_id}/resolution`：解析单个 Agent 实际会用的模型
以及是哪一级定的，回答「为什么这个 Agent 用了这个模型」。

`main.py` 的 lifespan 增加 `SecretStore` 初始化并挂到 `app.state`。

---

## 2. 新增或修改的文件清单

### 2.1 新增（9 个源码文件，共 3677 行）

| 路径 | 行数 | 说明 |
| --- | --- | --- |
| `backend\schemas\model_config.py` | 453 | 契约与 API DTO |
| `backend\services\secret_store.py` | 337 | DPAPI 密钥存储 |
| `backend\database\model_config_store.py` | 620 | 模型配置写入层 |
| `backend\models\resolver.py` | 526 | 四级解析与就绪状态 |
| `backend\providers\anthropic.py` | 389 | Anthropic 适配器 |
| `backend\providers\openai_compatible.py` | 409 | OpenAI 兼容适配器 |
| `backend\providers\registry.py` | 186 | Provider 工厂，唯一解密点 |
| `backend\providers\crew_llm.py` | 275 | CrewAI LLM 适配器 |
| `backend\api\models_router.py` | 482 | 12 个接口 |

### 2.2 新增测试（5 个文件，232 项）

| 路径 | 项数 |
| --- | --- |
| `backend\tests\test_real_providers.py` | 68 |
| `backend\tests\test_models_api.py` | 58 |
| `backend\tests\test_resolver.py` | 48 |
| `backend\tests\test_secret_store.py` | 35 |
| `backend\tests\test_crew_llm.py` | 23 |

### 2.3 修改

| 路径 | 改动 |
| --- | --- |
| `backend\main.py` | lifespan 增加 SecretStore；注册 models_router |
| `backend\pytest.ini` | 增加 `--basetemp` 把测试临时文件钉在 D 盘（见 6.1） |
| `backend\tests\test_architecture_guards.py` | 两个 Canon 守卫改用 ast 扫 SQL 字符串常量；新增 2 项反向测试 |

### 2.4 未改动

Phase 1 的数据层（`connection.py`、`state_manager.py`、`repositories.py`、
`search.py`、迁移脚本）全部未动。**Phase 2 没有新增数据库迁移**——
模型配置表在 Phase 1 的 `001_initial_schema.sql` 里就建好了。

前端与 Tauri 侧未动。`D:\Novel-OS-Desktop-vendor` 全程只读。

---

## 3. 数据库变更与迁移脚本说明

**Phase 2 没有任何数据库变更，没有新增迁移脚本。**

规格 3.5 列出的 6 张模型配置表 + `agents` 注册表已在 Phase 1 建好：

```text
model_providers        Provider 配置（含 api_key_ref、api_key_last4）
model_configs          模型配置
capability_bindings     9 个槽位（003 迁移预置，model_config_id 全为 NULL）
agent_model_bindings    Agent 级覆盖
agent_run_overrides     任务级临时指定
model_test_results      连接测试结果（含 request_url）
agents                  30 个 Agent（003 迁移预置）
```

schema 版本仍是 **3**。Phase 2 只是往这些表里读写数据。

这验证了 Phase 1 的表设计是够用的——设计文档第 3.1 节的字段清单
（尤其 `api_key_ref` / `api_key_last4` 的拆分与 `model_test_results.request_url`）
在实现时没有需要补列的地方。

---

## 4. 如何运行与如何验证

### 4.1 运行

前置与 Phase 0/1 相同，无新增依赖（`httpx` 已在 Phase 0 的
`requirements.txt` 里）。

```powershell
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
```

```bash
cd /d/Novel-OS-Desktop/frontend
npx tauri dev
```

### 4.2 手动验证：配置一个 Provider 并解析模型

应用运行中，用界面显示的端口与令牌：

```powershell
$H = @{ 'X-Novel-OS-Token' = '<token>' }
$base = 'http://127.0.0.1:<port>'

# 1 初始状态：未就绪，7 个必需槽位未绑定
Invoke-RestMethod -Uri "$base/api/readiness" -Headers $H | ConvertTo-Json -Depth 3

# 2 新增 Provider（Base URL 故意多写 /v1，验证自动去掉）
$body = @{
  display_name = '我的中转站'
  provider_type = 'anthropic'
  base_url = 'https://你的中转站域名/v1'
  api_key = '你的真实 Key'
} | ConvertTo-Json
$provider = Invoke-RestMethod -Uri "$base/api/providers" -Method Post -Headers $H `
  -ContentType 'application/json' -Body $body
$provider    # base_url 应已去掉 /v1；has_api_key=true；api_key_last4 只有尾 4 位

# 3 新增模型配置（模型名填你的中转站支持的名字）
$m = @{
  provider_id = $provider.provider_id
  model_name = '你的模型名'
  context_window = 200000
  supports_structured = $true
  supports_streaming = $true
} | ConvertTo-Json
$model = Invoke-RestMethod -Uri "$base/api/models" -Method Post -Headers $H `
  -ContentType 'application/json' -Body $m

# 4 连接测试（会真发一次 POST /v1/messages）
Invoke-RestMethod -Uri "$base/api/providers/$($provider.provider_id)/test" `
  -Method Post -Headers $H | ConvertTo-Json

# 5 绑定能力槽位
$b = @{ model_config_id = $model.model_config_id } | ConvertTo-Json
Invoke-RestMethod -Uri "$base/api/capability-bindings/planning_reasoning" `
  -Method Put -Headers $H -ContentType 'application/json' -Body $b

# 6 解析：应显示 resolved_by = capability_slot
Invoke-RestMethod -Uri "$base/api/agents/plot_planner/resolution" -Headers $H |
  ConvertTo-Json -Depth 4
```

### 4.3 验证明文 Key 不外泄

```powershell
# 数据库里只有 ref 与 last4
$env:NOVEL_OS_DATA_DIR = 'D:\Novel-OS-Desktop-Data'
D:\Novel-OS-Desktop\backend\.venv\Scripts\python.exe -c @'
import sys; sys.path.insert(0, r"D:\Novel-OS-Desktop\backend")
from database.connection import Database
db = Database(r"D:\Novel-OS-Desktop-Data\novel_os.db")
for row in db.query_all("SELECT provider_id, base_url, api_key_ref, api_key_last4 FROM model_providers"):
    print(dict(row))
db.close()
'@
```

```powershell
# 密文文件里不含明文
Get-ChildItem 'D:\Novel-OS-Desktop-Data\secrets\*.bin' |
  ForEach-Object { "$($_.Name)  $($_.Length) 字节" }
```

### 4.4 自动化测试

```bash
cd /d/Novel-OS-Desktop/backend
./.venv/Scripts/python.exe -m pytest
```

用 Bash 而非 PowerShell（理由见 Phase 0 报告 6.1）。

```powershell
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
D:\Novel-OS-Desktop\scripts\verify-phase0.ps1
```

---

## 5. 已通过的测试与测试命令

### 5.1 总计 491 项通过

```bash
cd /d/Novel-OS-Desktop/backend
./.venv/Scripts/python.exe -m pytest
# 结果：491 passed, 14 warnings in 20.70s
```

| 测试文件 | 项数 | 阶段 |
| --- | --- | --- |
| `test_real_providers.py` | 68 | Phase 2 新增 |
| `test_models_api.py` | 58 | Phase 2 新增 |
| `test_resolver.py` | 48 | Phase 2 新增 |
| `test_secret_store.py` | 35 | Phase 2 新增 |
| `test_crew_llm.py` | 23 | Phase 2 新增 |
| `test_migrations.py` | 65 | Phase 1 |
| `test_state_manager.py` | 41 | Phase 1 |
| `test_search.py` | 35 | Phase 1 |
| `test_checkpointer.py` | 29 | Phase 1 |
| `test_architecture_guards.py` | 16 | Phase 1（Phase 2 加了 2 项） |
| `test_sidecar_database_wiring.py` | 6 | Phase 1 |
| `test_fake_provider.py` | 24 | Phase 0 |
| `test_paths_and_logging.py` | 17 | Phase 0 |
| `test_telemetry_disabled.py` | 13 | Phase 0 |
| `test_launch_token.py` | 13 | Phase 0 |

Phase 2 新增 232 项，Phase 0/1 的 257 项无回归（+2 为新增守卫）。

### 5.2 零网络依赖

**所有真实 Provider 测试用 `httpx.MockTransport`**（规格 24.1）。
连接测试端点也支持注入 transport（`app.state.http_transport`），
因此 API 层的连接测试路径同样离线。

初版有两条测试会真的去连 `example.com`——虽然结果符合预期（失败），
但依赖网络行为是脆弱的（有网时慢、DNS 劫持时可能返回意外结果）。
已改为注入 MockTransport，并借机补了成功路径与 401/404/500 的分类测试。

### 5.3 值得单独说明的测试

**规格 3.2 禁止清单的反向断言**：

- `test_resolve_never_returns_on_failure`：解析失败时不返回任何值。
  哪天有人加了 fallback，这条会失败
- `test_resolver_source_has_no_fallback_model`：扫源码，
  禁止出现 `DEFAULT_MODEL` / `FALLBACK_MODEL` 之类的兜底常量
- `test_disabled_agent_binding_raises_not_falls_back`：Agent 级绑定的模型
  被禁用时报错，不偷偷改用槽位的模型
- `test_every_agent_unresolvable_on_fresh_database`：空库上 30 个 Agent
  全部抛可捕获的异常（规格 24.3 第 12 项：正确阻断而不是崩溃）

**明文 Key 不外泄**：

- `test_all_endpoints_free_of_plaintext`：扫 6 个只读端点的响应体
- `test_key_never_stored_in_database`：遍历 `model_providers` 全部列
- `test_ciphertext_file_has_no_plaintext`：检查 DPAPI 密文文件字节
- `test_provider_does_not_expose_key_attribute`：Provider 实例的公开属性名
  不含 `key`
- `test_log_file_has_no_plaintext_key` / `test_store_logs_only_tail4`：日志只有 tail4

**Base URL 拼接**（规格 25.1.1，一类高频误诊来源）：

- 4 种输入形态（带/不带尾斜杠、带/不带 `/v1`）× 2 个适配器，
  断言最终 URL 只有一个 `/v1`
- `test_subpath_proxy_preserved`：子路径中转站只去尾部 `/v1`
- `test_404_includes_request_url_and_v1_hint`：404 错误必须同时含
  `/v1` 提示与实际请求 URL

**连接测试不能只探测主机可达**（规格 25.1.1 第 4 条）：

- `test_sends_real_business_request`：断言真的发了 `POST /v1/messages`
- `test_200_on_root_is_not_enough`：模拟「网站活着但接口不对」的中转站
  （返回 200 但响应体不是 Messages API 格式），断言连接测试失败

### 5.4 Phase 0 验证无回归

```powershell
D:\Novel-OS-Desktop\scripts\verify-phase0.ps1
# 结果：通过 21 项，失败 0 项，退出码 0
```

`git status` 无禁止项（无 `.venv` / `node_modules` / 缓存 / 构建产物 /
运行数据 / 密文 `.bin` 文件）。

---

## 6. 已知问题与限制

### 6.1 已修：pytest 临时文件曾写在 C 盘

**这是 Phase 0/1 一直存在的规格违反，Phase 2 发现并修复。**

`SecretStore` 的 C 盘守卫在开发时报错，暴露出 pytest 的 `tmp_path`
在 Git Bash 下落在 `C:\Users\...\AppData\Local\Temp\pytest-of-Honglei\`。
原因：Python 的 `tempfile` 读不到 `dev-env.ps1` 导出的 `TEMP`/`TMP`
（实测 `gettempdir()` 仍返回 C 盘路径），只有 PowerShell 下才正确。

修复：`pytest.ini` 增加 `--basetemp=D:/Novel-OS-Desktop/.tmp/pytest`，
与启动 shell 无关。

**必须用正斜杠**：pytest.ini 会吃掉反斜杠，
写 `D:\Novel-OS-Desktop\.tmp\pytest` 会被解析成相对路径
`D:Novel-OS-Desktop.tmppytest`（实测在 `backend/` 下建出了这个怪目录）。

### 6.2 已修：两个架构守卫的误报

Phase 1 的两个 Canon 守卫在 Phase 2 的新代码上误报：

1. 第一个守卫匹配到 `model_config_store.py` **文档字符串里**引用的
   `SET status = 'canon'` —— 我在注释里解释「本模块不碰 status」时写了
   这个字符串，守卫扫原始文本，把说明文字当成了违规
2. 第二个守卫的判据是「同一文件里同时出现 `INSERT INTO` 与 `'canon'`」，
   而 `model_config_store.py` 有 `INSERT INTO vector_outbox`（应用设置）
   与 `WHERE status = 'canon'`（读 Canon 资产来排重建任务），两者毫无关系

修复方式是**收紧而非放宽**：改用 `ast` 只提取非文档字符串的字符串常量
（SQL 一定是字符串常量），并把第二个守卫的判据收到**单条 SQL 语句**级别。
新增 2 项测试钉住修复：`test_canon_guard_detects_real_violation`
（证明守卫仍能抓到真违规）与 `test_canon_guard_ignores_docstrings_and_comments`。

### 6.3 CrewAI `BaseLLM` 的 `provider` 字段冲突

`BaseLLM` 自己有 `provider: str = Field(default="openai")` 字段
（vendor `base_llm.py:183`），且 mode="before" 校验器会用
`_extract_provider()` 往里填值。

我最初在 `NovelOSCrewLLM` 上定义了 `@property def provider`，
被该字段遮蔽，取到的是字符串 `"openai"` 而不是 Provider 实例——
实测报 `'str' object has no attribute 'complete'`。

改名为 `model_provider`。有一条测试断言
`llm.model_provider is provider` 且 `isinstance(llm.provider, str)`，
钉住这个区分。

**后续注意**：给 `NovelOSCrewLLM` 加字段前先查 `BaseLLM` 的字段清单
（`model`、`temperature`、`top_p`、`max_tokens`、`stream`、`seed`、
`api_key`、`base_url`、`provider`、`stop`、`additional_params`、`llm_type` 等），
避免同类冲突。

顺带说明：`api_key` 与 `base_url` 是 `BaseLLM` 的字段但本项目**不设置**它们，
保持为 None。这正好符合「LLM 对象上不该有明文 Key」。

### 6.4 与设计文档的偏差：`model_config` 不能作字段名

设计文档第 5.2 节的草案写的是 `ModelResolution.model_config: ModelConfig`。
Pydantic v2 **禁止**把 `model_config` 用作字段名（实测报
`PydanticUserError: 'model_config' cannot be used as a model field name`）——
它是 `BaseModel` 的配置属性。

字段改名为 `resolved_model`，类型也从 `ModelConfig` 改为 `ResolvedModel`
（后者把 Provider 信息摊平进来，调用方不必再查一次库）。

字段名以 `model_` 开头本身没问题（实测 2.12.5 不告警），
但仍统一设 `protected_namespaces=()` 显式声明意图。

### 6.5 结构化输出在两套协议下强度不同

- OpenAI 兼容：用原生 `response_format` + `strict: true`，上游保证格式
- Anthropic：**没有等价参数**，只能靠 prompt 里的 schema 说明
  + 本项目的 Pydantic 校验（规格 17.5 的三次重试策略）

刻意没用 tool calling 硬套 schema：那会改变模型的输出行为，
与「Agent 只输出结构化 JSON」的契约反而更难对齐。

实际影响：用 Anthropic 兼容站跑需要结构化输出的 Agent 时，
Schema 校验失败的概率高于 OpenAI 兼容站。规格 17.5 的三次重试
（第 2 次换更严格的输出提示）就是为这种情况准备的，Phase 5 落地 Agent 时会用到。

### 6.6 `local` / `custom` Provider 类型未实现

规格第 3 章把它们列为「预留」。枚举里有，`IMPLEMENTED_PROVIDER_TYPES`
里没有，选了会得到明确的中文提示：
「Provider 类型 local 尚未实现适配器。当前支持：anthropic、deepseek、
openai、openai_compatible。」

不是静默失败（规格 23.1）。

### 6.7 embedding 接口已备但未接入

`OpenAICompatibleProvider.embed()` 已实现（走 `/v1/embeddings`），
但没有调用方——向量检索是 MVP 暂缓项（规格 21.2）。

`AnthropicProvider` 没有 `embed()`：Anthropic 不提供 embedding 接口。
用户要用语义检索得配一个 OpenAI 兼容的 embedding Provider。
`get_readiness()` 会把未绑定 `embedding` 槽位报为降级项而非阻断项。

### 6.8 连接测试的模型选择策略

`POST /api/providers/{id}/test` 不指定 `model_config_id` 时，
取该 Provider 下**第一个启用的**模型（按 `created_at` 排序）。

这是个约定而非用户可见的规则。若 Provider 下有多个模型且用户想测特定一个，
需显式传 `model_config_id`。Phase 10 做设置界面时应在每个模型行旁边
放独立的「测试」按钮，而不是只在 Provider 级别放一个。

### 6.9 尚未实现（按规格属后续阶段）

| 项 | 落地阶段 |
| --- | --- |
| Story Bible 16 类资产的 Pydantic 契约与 CRUD API | Phase 3 |
| ContextPacket 与 Context Builder（含预算裁剪） | Phase 4 |
| 30 个 Agent 实现、Prompt 文件与版本管理 | Phase 5 起 |
| 三个 Crew 的构造工厂（`build_crew_llm` 已就绪） | Phase 8 |
| 模型设置界面（规格 18.5 的置灰逻辑，`/api/readiness` 已就绪） | Phase 10 |
| `agent_runs` 的实际写入（用量累计已在 `NovelOSCrewLLM` 里） | Phase 5 起 |

### 6.10 git 状态

仍**未执行任何 commit**（规格 30.1 第 7 条）。

`.gitignore` 已覆盖运行数据目录，DPAPI 密文文件（`Data\secrets\*.bin`）
在工作区之外，不会误入库。当前 106 个待跟踪文件全部是应入库的源码、
配置、文档、锁文件。

---

## 7. 下一阶段计划

### Phase 3：Story Bible

规格第 22 章完成标准：「16 类资产 CRUD、Canon/Plan/Candidate 分层、
项目创建与创作参数」。

数据表已在 Phase 1 建好（`bible_assets` 单表 + 类型化 JSON 载荷、
`bible_asset_history`、`asset_tags`），State Manager 的
`create_asset` / `promote_asset_to_canon` / `reject_asset` 也已可用。
Phase 3 主要是补契约与 API。

计划任务：

1. **16 类资产的 Pydantic 契约**：每类一个 payload 模型，
   按 `asset_type` 分派校验。这是「单表 + JSON」方案能站住的前提——
   落库形态统一，但每类都有严格契约
2. **项目与卷章 CRUD**：规格 26.2 的 15 个接口，含 29.2 的创作参数
3. **Story Bible CRUD**：规格 26.3 的 9 个接口
4. **提案流程**：`POST /api/proposals/{id}/accept` / `reject`，
   接 State Manager 已有的方法
5. **Lorebook CRUD**：规格 11.1 的字段，含 tags 与 weight
6. **叙事线与三级大纲 CRUD**：规格 12.2、第 13 章
7. **字数与创作参数校验**：`chapter_word_tolerance` 等（规格 29.3）
8. **测试**：16 类资产各自的契约校验、分层规则（candidate 不进上下文）、
   提案接受/拒绝的历史留痕、导入旧文的 asset_type 分派

### 需要注意的事项

Phase 3 会首次大量使用 `bible_assets` 的 JSON payload。两点纪律：

- 每类资产的 Pydantic 模型必须严格（`extra="forbid"`），
  否则「单表 + JSON」会退化成什么都能塞的字典
- `list_canon()` 是 Context Builder 的取数入口，Phase 4 会依赖它。
  Phase 3 就要把「candidate 绝不自动进上下文」这条测好

按规格 30.1 第 12 条，**Phase 2 在此停止，等待明确确认后才进入 Phase 3**。
