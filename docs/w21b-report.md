# W21b 补做报告：四项验收缺陷修复

## 概要

W21b 严格限定于 W21 验收发现的四项缺陷：补齐两条架构守卫、移除 BaseAgent 测试兼容分支、移除 OutlineDirectorAgent 的 fake model 默认值、恢复注释并完成两份 Agent 样板的行长治理。未新增迁移、未访问运行库、未起 sidecar、未提交。

## 四项任务落实

### 1. 两条架构守卫

**实现位置：**`backend/tests/test_architecture_guards.py:37-54, 170-221`。

1. 在既有 `FORBIDDEN_IMPORTS` 中追加 `models.resolver`、`services.secret_store`、`providers.registry`；在 `FORBIDDEN_NAMES` 追加 `ModelResolver`、`SecretStore`、`build_provider`。既有 `RESTRICTED_DIRS` 遍历因此同时覆盖 `backend/agents` 与 `backend/workflows/crews`，无须另建第二套扫描逻辑。
2. 新增 `_test_bypass_violations()` 与 `TestNoProductionTestBypasses.test_no_test_only_provider_bypass_in_production_code`，借助既有 `_scannable_files(skip_tests=True)` 覆盖 agents、api、database、models、providers、schemas、services、utils、workflows，排除 tests/.venv。检测：
   - `USE_FAKE_PROVIDER` 环境变量读取；
   - `if testing` / `if pytest` 条件分支；
   - 按模型条件分支创建 `FakeProvider` 的回退。
3. 自测：`TestNoProductionTestBypasses.test_bypass_guard_detects_violation`，向临时源码写入三种违规写法并断言检测函数返回 3 条违规。

**扫描结论：**现有 agents/ 与 workflows/crews 未命中 ModelResolver、SecretStore 或 build_provider 越界引用；生产代码未命中测试绕过开关。

### 2. 删除 BaseAgent 测试兼容分支

**实现位置：**`backend/agents/base.py:112-125`。

- 已删除原 `if isinstance(result, BaseModel)` 及其将裸输出包为全零 `TokenUsage()` 的兼容逻辑。
- `_execute()` 抽象契约现在只接受 `AgentExecutionResult[OutputT]`（`base.py:192-196`）；成功信封只取执行结果中的真实 usage。
- `backend/tests/test_agents.py` 的四个 BaseAgent 测试替身已改为返回：
  - `SuccessAgent`：`AgentExecutionResult(IntentResult, TokenUsage(11, 7, 3))`；
  - `RetryTrackingAgent`：成功时 `TokenUsage(12, 8, 4)`；
  - `ThirdRetryAgent`：第三次成功时 `TokenUsage(13, 9, 5)`；
  - `AlwaysFailAgent`：仍只抛 ValidationError，无成功 usage 路径。

四处均是测试替身实现，而非测试断言。成功路径不再可通过兼容分支产出全零 usage。

### 3. OutlineDirectorAgent 必填 model_id

**实现位置：**`backend/agents/outline_director.py:70-77`。

- `model_id: str = "fake/test-model"` 已改为必填 keyword-only `model_id: str`。
- 接线点清单：
  - 生产：`backend/api/outline_router.py` 从 `app.state.outline_director_model_id` 取得显式模型标识；缺失时返回中文 503，避免静默 fake 审计记录。
  - 测试 fixture：`backend/tests/conftest_outline.py:100` 既有显式 `fake/test-model` 保持不变。
  - `backend/tests/test_outline_director.py:116` 既有显式传参保持不变；缺参测试改为提供 provider 后仅缺 `model_id`。
  - `backend/tests/test_outline_async_bridge.py:62, 83, 102, 128, 145, 161` 显式传入 `fake/test-model`。
  - `backend/tests/test_outline_api.py:64` 与 `backend/tests/test_outline_w19.py:250, 307` 的 app-state Provider 注入处同步设置 model_id。
- 全仓 agents/ 下已无以 fake 开头的 model_id 默认值。

### 4. 注释回填与行长治理

**注释/文档回填：**

- `backend/agents/envelope.py:1-143`：恢复模块 docstring（含规格表 1 与 agent_runs 映射）、字段 `#:` 说明、`output_required_when_ok()` 对规格 17.5 的说明、`to_agent_run_dict()` 的完整映射规则。
- `backend/agents/base.py:1-239`：恢复模块级重试/错误分界说明，`AgentExecutionResult`、异常类、BaseAgent、run、_envelope、_cost、_classify_failure、_describe_failure、_build_prompt_for_retry、_compute_input_hash 等方法的职责 docstring。
- `backend/agents/intent_dispatcher.py:1-151`、`backend/agents/setting_structurer.py:1-157`：恢复 Agent 边界、Provider 注入、结构化调用、温度、JSON 围栏、异步桥的说明。

**行长结果：**

- `agents/intent_dispatcher.py`：最长 **104** 字符；
- `agents/setting_structurer.py`：最长 **104** 字符；
- `agents/base.py`：最长 85 字符；
- `agents/envelope.py`：最长 78 字符。

两份目标 Agent 均低于 120 字符目标，且 `__init__`、`super().__init__()`、`CompletionRequest()` 已采用项目现有多行参数风格。

## 既有测试文件改动申报

本轮未修改既有测试断言，改动均为必要的替身/依赖接线或新增守卫：

1. `backend/tests/test_architecture_guards.py`：新增两条守卫及自测；既有守卫内容未改。
2. `backend/tests/test_agents.py`：四个 _execute 测试替身改为返回显式非零 TokenUsage 的 `AgentExecutionResult`；未改既有断言。
3. `backend/tests/test_outline_async_bridge.py`：构造器新增必填 model_id 后，六处测试构造显式传 `fake/test-model`。
4. `backend/tests/test_outline_director.py`：构造器缺参测试改为保留 provider，仅验证缺少 model_id。
5. `backend/tests/test_outline_api.py`：既有 app.state Provider 注入同时写入显式 `outline_director_model_id`。
6. `backend/tests/test_outline_w19.py`：两处 app.state Provider 注入同时写入显式 `outline_director_model_id`。
7. **W21 未申报的历史改动补档：**`backend/tests/test_resolver.py` 有 6 行 cwd 相对路径改为以文件 `Path` 为锚定的改动。该改动正当：测试运行目录变化时仍能稳定定位 fixture/文件，不改变 resolver 预期或断言；本轮未进一步修改该文件。

## 验证

全部命令均在 `D:\Novel-OS-Desktop\backend`，使用 `D:\Novel-OS-Desktop\backend\.venv\Scripts\python.exe` 串行执行。

| 验证 | 结果 |
|---|---:|
| 实施前全量基线 | 1564 passed / 0 failed |
| `tests/test_architecture_guards.py` | 26 passed |
| `test_agents.py + test_w21_agent_runtime.py + test_chat_service.py + test_chat_router.py` | 51 passed |
| `test_outline_director.py + test_outline_async_bridge.py + test_resolver.py` | 85 passed |
| 实施后全量 pytest | **1566 passed / 0 failed**，92 warnings，59.94s |
| `python -m compileall agents api database models providers schemas services utils workflows` | 退出码 **0** |

测试总数由 1564 增至 1566，来自两条新增架构守卫自测/执行测试；未减少任何已有通过项。

已在最终验证后清理 `backend/.pytest_cache` 与项目源码目录新产生的 `__pycache__`；未处理 `.venv`。

## 未解决问题与风险

1. Outline Director 的既有 app.state Provider 注入是 W23 前的过渡边界；本轮只补上 model_id 必填与明确 503，不迁移其 composition root，符合 W21b 不扩范围要求。
2. Provider 失败时没有 `CompletionResponse`，因此终局失败信封的 usage 仍为零；这代表“本次没有可获得的成功响应 usage”，不是成功路径的兼容伪造。若以后 Provider 能在异常中携带计费用量，应通过 Provider 契约单独扩展。
3. 新守卫以 AST 匹配明确的测试绕过模式，能防住本轮列明写法；任何新型绕过语法都应在引入时配对扩展自测。
