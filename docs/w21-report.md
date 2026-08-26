# W21 实施报告：Agent 真实调用与运行审计

## 结果摘要

本轮完成了 W21 的可运行实现：对话 Intent Dispatcher 与 Setting Structurer 已由占位输出改为显式注入的 `ModelProvider` 真实结构化调用；三类 token、模型配置标识及按真实用量计算的成本已进入统一信封和既有 `agent_runs` 表；ChatService 保持惰性解析。未新增迁移，未访问运行库，未提交。

## 文件清单（13 个）

### 修改（9 个）

1. `backend/agents/base.py`
2. `backend/agents/envelope.py`
3. `backend/agents/intent_dispatcher.py`
4. `backend/agents/setting_structurer.py`
5. `backend/agents/outline_director.py`
6. `backend/services/chat_service.py`
7. `backend/api/chat_router.py`
8. `backend/tests/test_agents.py`
9. `backend/tests/test_chat_router.py`

### 新增（4 个）

10. `backend/database/agent_run_audit.py`
11. `backend/services/chat_agent_factory.py`
12. `backend/tests/test_w21_agent_runtime.py`
13. `docs/w21-report.md`

> 工作区在开工时已有大量未提交的 Phase 5/6 文件；本清单只列本终端为 W21 实际触碰/新建的文件，不将既有脏工作区变更计入本轮。

## 五项任务落实

### 1. 槽位统一

- `backend/agents/setting_structurer.py:25` 将 `capability_slot` 固定为 `setting_structuring`。
- `tests/test_agents.py:325` 已同步为正确值。

**唯一获批既有断言例外说明：**该断言原来保护的是不存在于种子数据、`CapabilitySlot` 与 resolver 中的错误拼写 `setting_extraction`，会把真实 bug 变成测试期望。本次修改仅纠正这个已获批的错误契约，不降低任何行为断言、Schema 或失败条件；不能作为未来因实现不匹配而放宽既有断言的先例。

### 2. 真实 token 与成本贯通

- `backend/agents/base.py:20-34` 新增内部 `AgentExecutionResult[OutputT]`，只携带已 Pydantic 校验的 output 和 `TokenUsage`；Provider 原始 response/raw_meta 没有进入业务 Schema。
- `backend/agents/base.py:83-131` 中 `BaseAgent.run()` 仍是唯一三次重试、错误归类和 Envelope 构造边界；成功和最终失败 retry_count 仍为 0/1/2，失败不伪造 output。
- `backend/agents/envelope.py:42-45` 新增 `model_config_id`、`cached_tokens`、`cost`，`to_agent_run_dict()` 在 `:65-96` 映射真实值，不再硬编码 cached_tokens / model_config_id / cost。
- `backend/agents/base.py:145-151` 在两项价格齐备时按 `(input_tokens * input_price + output_tokens * output_price) / 1_000_000` 计算 cost；cached token 原样审计但当前 ResolvedModel 没有缓存单价，故不擅自虚构其价格。

**三类 token 证据：**`tests/test_w21_agent_runtime.py::test_intent_dispatcher_uses_provider_structured_json_and_usage` 配置 FakeProvider `17/9/4`，断言 Envelope 逐项为 `tokens_in=17`、`tokens_out=9`、`cached_tokens=4`。

**cost 证据：**`test_cost_and_audit_record_preserve_real_usage` 以 input=2,000,000、output=500,000、单价 2/4，断言 cost=6.0 并从 `agent_runs` 读回 6.0。

**未配置价格 vs 真正零成本：**任一单价为 NULL 时 cost 写 0.0，且 `model_config_id` 保留本次已解析配置 ID；审计查询可回查配置的价格为空，从而区别于价格明确配置为 0 的免费模型。对应 `test_missing_price_is_distinguished_by_model_config_id`。

### 3. 统一注入工厂与惰性解析

- `backend/services/chat_agent_factory.py:17-53` 的 `ChatAgentFactory` 集中执行：`ModelResolver.resolve()` → `build_provider()` → 以 provider/model audit metadata 构造 Agent → `AgentRunAuditStore.record()`。
- `backend/services/chat_service.py:58-86` 只保存 `DeferredAgent`，没有在构造器解析模型或构造 Provider；真正调用 `.run()` 时才触发工厂。
- `backend/api/chat_router.py:133-145` 每请求组装 ChatService 和 Factory，复用 `app.state.db` / `app.state.secret_store`，不新增 Agent app.state 句柄。
- `backend/api/chat_router.py:270-279` 将 `ModelResolutionError` 映射为中文 HTTP 503；`:351-366` 调试端点同样映射，并将三次失败 Envelope 返回可归因的中文 503，而非旧的泛化 500。
- `test_chat_router.py` 的真实 SSE 流测试通过 `app.state.chat_agent_factory` 注入显式 FakeProvider factory，保持原有 `intent in ["casual_chat", "unknown"]` 断言不变。

### 4. 两个 Agent 的真实结构化调用

- `backend/agents/intent_dispatcher.py:22-65` 与 `backend/agents/setting_structurer.py:23-66` 均强制 `provider` 与 `model_id`，不再存在 fake 默认 model_id。
- 两者均加载既有 `v1` prompt 的 temperature meta，构造 `CompletionRequest(response_schema=...)`，调用 Provider，容忍 JSON code fence，`json.loads` 后 Pydantic 校验，返回 `AgentExecutionResult`。
- 所有 prompt 继续使用既有 `prompts/*/v1.md` / `meta.yaml`，未创建 v2、目录或 Python 内联 prompt；温度 0.1 / 0.3 未变。
- `backend/agents/outline_director.py:186-215` 已适配统一 execution result，避免 BaseAgent 改造后出现第三个 Agent 链路断裂。

### 5. agent_runs 独立写入边界

- `backend/database/agent_run_audit.py:13-28` 新建 append-only `AgentRunAuditStore`；生成 run_id，以 `Database.transaction()` + `execute()` 写既有 `agent_runs`。
- 该模块不导入 `StateManager`，不位于只读 `repositories.py`，Router/ChatService 不含审计 SQL。
- `ChatAgentFactory` 写入失败不捕获，向上原样抛出，因此不可能静默发生“模型成功、无审计记录”。
- `test_cost_and_audit_record_preserve_real_usage` 已验证 token、模型名、prompt_version、status、retry_count 和 cost 可从表中读取。

## 专项测试

1. `tests/test_agents.py`：11 passed。
2. `tests/test_chat_service.py + tests/test_chat_router.py`：32 passed。
3. `tests/test_outline_director.py + tests/test_outline_async_bridge.py + tests/test_architecture_guards.py`：61 passed。
4. `tests/test_w21_agent_runtime.py`：8 passed，覆盖正常结构化调用、timeout、rate limited、非法 JSON、空内容、三类 token、cost、审计落库、缺失价格区分。

## 全量验证

- 基线（实施前）：`1556 passed, 0 failed`。
- 实施后全量：`1564 passed, 0 failed`，`92 warnings`，用时 `63.22s`。
- `python -m compileall agents api database models providers schemas services utils`：退出码 **0**。
- 曾误执行 `python -m compileall .`，它递归进入 `.venv` 并因第三方库退出码 1；未影响项目源码。随后已改为仅项目源码目录的 compileall，结果为 0。
- 已清理 `backend/.pytest_cache`；未处理 `.venv`。

## 未解决问题与风险

1. 当前 Provider 契约没有缓存 token 的单价字段，所以 cached_tokens 真实入库，但 cost 只按已定义的 input/output 价格计算；不得猜测缓存折扣。若 W22/W23 引入 Provider-specific cached pricing，应新增明确契约与不可变计价快照后再扩展。
2. `model_config_id` 的外键在已删除模型配置时会按既有 schema 置 NULL，历史行仍保留 model/provider/cost；这符合现有迁移的历史保留设计，但删除后无法再通过 ID 回查“未配置价格”。
3. 当前新增专项测试覆盖 8 条核心运行时行为；尚未以独立测试固定“factory 通过真实 resolver + registry 成功构造生产 Provider”的路径，因为该路径需要 SecretStore 已配置密钥，而本轮禁止使用真实 key/network。可在 W22 用 MockTransport + 临时 DPAPI 安全夹具补全。

## W22 建议范围

- 完成 workflow/job 边界的 Agent 调用包装，复用 `AgentRunAuditStore`，并为 model resolution + MockTransport 的零网络集成测试建立安全夹具。
- 引入节点级 context hash / job_id / node_name 的真实传递，扩展审计查询视图。
- 不在 W22 改动 Canon 提交路径；继续保持只有 `StateManager.commit_chapter()` 的真实 Canon 通道。
