# Phase 6 阶段报告：大纲系统

对应规格书第 22 章 Phase 6。第 22 章原文为「三级大纲、滚动近纲更新」。本报告按规格书第 23 章的 7 项交付格式组织，末尾逐条对照 `docs\phase-completion-criteria.md` 的 5 条完成标准。

**结论：Phase 6 的 5 条完成标准均达标。** 本轮 W19 补齐了此前缺失的 `PUT /api/outline/{id}`、Agent 驱动的卷纲修订确认路径和同步/异步桥收敛；全量后端测试为 **1556 passed / 0 failed**，`compileall` 退出码为 **0**。

---

## 1 本阶段完成的功能清单

### 1.1 三级大纲与提案型 CRUD（达标）

三级大纲严格只有 `volume`、`near_term`、`chapter`，主线属于 `narrative_line` 而不是第四种大纲层级：

- 枚举：`backend\schemas\bible.py:806`–`:811`。
- 大纲草稿范围约束：`backend\schemas\outline.py:53`–`:76`；单章纲必须覆盖恰好一章、近纲必须有覆盖范围、卷纲必须指定卷号或卷 ID。
- 权威资产与运行态投影的确认写入：`backend\database\state_manager.py:765`–`:877`。同一事务内写 `bible_assets`、`outlines`、`outline_asset_projections`、叙事线投影、关联、历史和 `applied_at`。
- 查询筛选经 Repository：`backend\database\repositories.py:733`–`:776`；默认只返回 `canon/plan`，`candidate` 必须显式请求。

W19 实现的 `PUT /api/outline/{id}` 不是直接保存，而是**用户手工编辑 → pending 提案**：

- 请求契约：`backend\schemas\outline.py:125`–`:143`。`extra="forbid"`、`expected_revision` 必填、`canon` 目标层在契约层拒绝。
- `asset_id` 权威优先、兼容旧 `outline_id` 反查：`backend\database\repositories.py:778`–`:817`，`backend\services\outline_service.py:103`–`:121`。
- 手工编辑生成单项 `OutlinePatchOperation.UPDATE`，但不写资产或投影：`backend\services\outline_service.py:123`–`:224`。
- HTTP 入口和明确响应文案「已生成待确认变更单据，需用户确认后生效」：`backend\api\outline_router.py:331`–`:363`。
- revision 冲突固定为中文文案「大纲版本已变化，请刷新后基于最新 revision 重新提交。」：`backend\services\outline_service.py:27`、`:177`–`:178`。
- 已提交章节在 Service 预检，StateManager apply 时再次拦截：`outline_service.py:183`–`:190`、`state_manager.py:848`–`:851`。卷纲是跨章节总览，不以章节覆盖范围触发单章/近纲的滚动改写禁令；非卷纲更新继续双层阻止覆盖已提交正文。

### 1.2 大纲导演与滚动近纲（达标）

- Agent 身份与槽位：`backend\agents\outline_director.py:55`–`:94`，`agent_id="outline_director"`、`capability_slot="planning_reasoning"`、输出 `OutlinePatch`。
- Agent 仅接 `ContextPacket` 序列化文本、任务和停滞告警，禁止查库/写库：`agents\outline_director.py:8`–`:22`；架构守卫在 `backend\tests\test_architecture_guards.py:164`–`:230`。
- Prompt 独立落盘：`backend\prompts\outline_director\v1.md`、`meta.yaml`；专项守卫 `backend\tests\test_outline_prompt_files.py`。
- 冷启动第 5、6 步和滚动近纲编排：`backend\services\outline_director_service.py:114`–`:191`。滚动窗口从最高已提交章的下一章起，固定覆盖未来 5 章。
- 滚动更新只允许 `update`，须带 `asset_id`、`expected_revision`，且 Service 与 StateManager 均阻止已提交章节改写：`outline_director_service.py:248`–`:324`、`state_manager.py:834`–`:851`。

### 1.3 卷纲变更的 Agent 提案与用户确认（达标）

W19 新增卷纲修订入口，驱动方是 `outline_director` Agent，与用户手工 PUT 的区别只在提案来源；两者确认、应用、事务路径相同。

- 请求与响应契约：`backend\schemas\outline.py:146`–`:190`。请求必须且只能用 `asset_id` 或 `volume_number` 选定目标；响应含 `expected_revision`、下游清单及风险标记。
- 编排入口：`backend\services\outline_director_service.py:195`–`:253`。
- 目标仅允许既有的 `plan` 卷纲；`candidate` 提示先处理原提案，`canon` 提示走 Canon 变更确认流程：`:255`–`:321`。
- Agent 输出复核：必须是目标资产的 `volume`/`update`、当前 `expected_revision`、`plan` 目标层：`:297`–`:336`。
- 路由：`POST /api/projects/{project_id}/outline/volume/revise`，`backend\api\outline_router.py:277`–`:329`。未配置 Provider 使用既有中文 503，不作内置模型回退。

**下游处理裁决：** `backend\services\outline_director_service.py:338`–`:366` 返回 `affected_downstream_outlines`，每项含 `covers_committed_chapters`、精确 `committed_chapters` 和逐条中文风险提示 `message`；提案整体另有 `downstream_notice`。它们是告警，系统**不自动级联修改**近纲或单章纲；自动级联会扩大用户确认范围，留给后续 Phase 设计和实现。

### 1.4 冷启动第 5、6 步（达标）

- 冷启动判定第 5 步：`backend\services\coldstart_service.py:384`–`:408`，要求有已确认第一卷卷纲。
- 第 6 步：`:410`–`:432`，逐章核验第 1 到 5 章是否被 generation-visible 近纲覆盖；candidate 不算完成。
- API 提案入口：`backend\api\outline_router.py:254`–`:263`。
- 确认之后才可 `POST /api/outline/proposals/{request_id}/apply`：`outline_router.py:384`–`:407`，未确认、重放、缺失单据均给中文错误。

### 1.5 大纲与叙事线联动、停滞告警（达标）

- 停滞计算：`backend\services\narrative_line_service.py:79`–`:99`。仅 `active` 叙事线，且严格满足「未推进章节数 > stall_threshold」才告警。
- 停滞告警作为结构化 `NarrativeLineStallAlert` 输入大纲导演：`backend\services\outline_director_service.py:382`–`:384`、`agents\outline_director.py:100`–`:136`。
- 确认写入时，权威 payload 的 `target_line_asset_ids`、`outline_narrative_line_links`、叙事线投影在同一事务维护：`backend\database\state_manager.py:797`–`:804`、`:868`–`:873`。
- 投影不一致只报告、显式重建才修复：`backend\services\outline_service.py:70`–`:160`、`backend\services\narrative_line_service.py:105`–`:216`。

### 1.6 同步/异步桥收敛（达标）

- 新中立实现：`backend\utils\async_bridge.py:1`–`:163`。仅导入标准库；同步上下文直接 `asyncio.run()`，已有事件循环时由惰性单线程执行器运行，返回值和异常均原样透传。
- 大纲导演复用共享实现：`backend\agents\outline_director.py:270`–`:315`。
- CrewAI LLM 适配器复用共享实现：`backend\providers\crew_llm.py:49`–`:84`。
- `crew_llm.py` 的既有测试断言没有修改；W19 只增加独立共享桥测试。

---

## 2 新增或修改的文件清单，含路径

本报告统计的是 **W19 本轮** 文件，不把工作区中 W18/Phase 5 的既有未提交改动重复计入。

### 2.1 新增（3 个文件）

1. `backend\utils\async_bridge.py` — 仅标准库依赖的同步/异步桥共享实现。
2. `backend\tests\test_outline_w19.py` — PUT、卷纲修订、故障注入、共享桥和 import 边界专项测试，17 项收集测试。
3. `docs\phase-6-report.md` — 本报告。

### 2.2 修改（9 个文件）

1. `backend\schemas\outline.py` — 手工编辑、卷纲修订、下游风险 DTO。
2. `backend\database\repositories.py` — `outline_id → asset_id` 只读反查。
3. `backend\database\state_manager.py` — 明确卷纲不套用单章/近纲的已提交章节滚动改写保护；其余大纲继续保护。
4. `backend\services\outline_service.py` — 提案型手工编辑服务、权威优先 ID 解析、统一已提交章节口径。
5. `backend\services\outline_director_service.py` — Agent 卷纲修订编排、下游影响告警。
6. `backend\api\outline_router.py` — PUT 与卷纲修订路由。
7. `backend\agents\outline_director.py` — 改用共享桥，保留本模块执行器和既有对外 `_run_sync`。
8. `backend\providers\crew_llm.py` — 改用共享桥，保持对外行为不变。
9. `backend\tests\conftest_outline.py` — 测试构造的 `OutlineService` 注入只读 `ChapterRepository`，让测试路径使用生产同一已提交章节预检。

**总计：新增 3 个 + 修改 9 个 = 12 个 W19 文件。**

---

## 3 数据库变更与迁移脚本说明

### 3.1 本轮不新增迁移

W19 复用既有 `backend\database\migrations\008_outline_system.sql`：

- `outline_patch_proposals`：提案和 `applied_at` 审计；`:5`–`:14`。
- `outline_asset_projections`：权威资产与运行态大纲投影、revision 关联；`:16`–`:23`。
- `outline_narrative_line_links`：大纲和叙事线关联；`:25`–`:30`。

本轮没有新增表、字段或索引，因此没有迁移，也没有使用 `ALTER TABLE ADD COLUMN`。

### 3.2 写入路径核验

`PUT`、冷启动、滚动更新、卷纲修订均只调用 `OutlineService.create_proposal()`，最终均由 `StateManager.apply_confirmed_outline_patch()` 在一个事务内应用：

```text
提案入口
  → chat_action_requests(status=pending) + outline_patch_proposals
  → 用户确认（pending → confirmed）
  → POST /api/outline/proposals/{request_id}/apply
  → StateManager 单事务：权威资产 + 投影 + 关联 + 历史 + applied_at
```

没有第二条 Canon 写入路径，Router 与 Service 没有 SQL 或 `db.execute`。

---

## 4 如何运行与如何验证的具体步骤

所有命令均从 D 盘工作区运行，使用项目虚拟环境；不启动 sidecar，不访问 `D:\Novel-OS-Desktop-Data\novel_os.db`：

```powershell
cd D:\Novel-OS-Desktop\backend

# W19 专项：17 项
.\.venv\Scripts\python.exe -m pytest tests\test_outline_w19.py -q

# Phase 6、桥、架构守卫专项：312 项
.\.venv\Scripts\python.exe -m pytest `
  tests\test_outline_w19.py `
  tests\test_outline_api.py `
  tests\test_outline_async_bridge.py `
  tests\test_outline_atomicity.py `
  tests\test_outline_director.py `
  tests\test_outline_narrative_link.py `
  tests\test_outline_prompt_files.py `
  tests\test_outline_query_contract.py `
  tests\test_outline_rolling.py `
  tests\test_outline_w16.py `
  tests\test_outline_w16_edges.py `
  tests\test_coldstart_outline_steps.py `
  tests\test_crew_llm.py `
  tests\test_architecture_guards.py -q

# 全量回归（必须串行；pytest.ini 共用 D:/Novel-OS-Desktop/.tmp/pytest）
.\.venv\Scripts\python.exe -m pytest

# 编译检查
.\.venv\Scripts\python.exe -m compileall agents api services schemas database providers utils tests
```

不得使用 `-n`、xdist 或同时启动多个 pytest 会话；它们会竞争同一个 `--basetemp`，导致 `FileExistsError: [WinError 183]` 或 `PermissionError: [WinError 32]`。

---

## 5 已通过的测试与测试命令

### 5.1 W19 专项

```text
17 passed, 4 warnings in 4.95s
```

文件：`backend\tests\test_outline_w19.py`。

| 测试组 | 收集项 | 覆盖内容 |
| --- | ---: | --- |
| `TestManualOutlinePut` | 9 | 令牌、asset_id、outline_id、404、409、Canon 拒绝、已提交章节拒绝、溯源、确认后 revision 同步、故障注入回滚 |
| `TestAgentVolumeRevision` | 4 | Agent 提案、下游风险清单与 `covers_committed_chapters`、503、apply 前后状态、故障回滚、Candidate/Canon 拒绝 |
| `TestSharedAsyncBridge` | 4 | 连续调用单线程、返回值、异常透传、AST import 边界、两个调用方复用共享实现 |

说明：令牌测试有 2 组参数，文件按 pytest 实际收集为 17 项。

### 5.2 Phase 6、桥与架构守卫专项

```text
312 passed, 59 warnings in 18.07s
```

覆盖原有三级结构、冷启动、滚动更新、投影一致性、叙事线停滞、确认闸门、事务原子性、Agent 边界、prompt 文件、Crew LLM 既有行为和架构守卫。

关键既有测试包括：

- `test_outline_atomicity.py::TestApplyCreateAtomicity::test_failure_at_each_stage_rolls_back_all_six_tables`
- `test_outline_atomicity.py::TestApplyRollingUpdateAtomicity::test_rolling_update_failure_keeps_revision_and_content`
- `test_outline_rolling.py::TestRollingNearTermGuards::test_committed_chapter_protection_in_service`
- `test_outline_rolling.py::TestRollingNearTermGuards::test_committed_chapter_protection_in_state_manager`
- `test_coldstart_outline_steps.py::TestColdstartStep5::test_only_volume_and_first_volume_are_allowed`
- `test_coldstart_outline_steps.py::TestColdstartStep6::test_pending_proposal_applies_only_after_confirmation_gate`
- `test_outline_narrative_link.py::TestStallThresholdBoundary::test_alert_only_when_strictly_exceeded`
- `test_outline_narrative_link.py::TestStallAlertsReachTheDirector::test_alerts_are_structured_input_for_rolling_update`
- `test_outline_async_bridge.py::TestInsideEventLoop::test_repeated_calls_do_not_accumulate_threads`
- `test_crew_llm.py::TestErrorPropagation::test_provider_error_propagates`
- `test_architecture_guards.py::TestAgentsCannotAccessDatabase::test_no_forbidden_imports`

### 5.3 全量回归

```text
1556 passed, 84 warnings in 58.83s
```

- `failed = 0`。
- W19 前基线是 1539 passed；本轮新增 17 项收集测试，最终为 1556 passed。
- 通过与否的判据不是 passed 数量增长，而是 0 failed、守卫不放宽、以及本报告末尾五条标准逐条有实证。

### 5.4 编译检查

```text
COMPILEALL_EXIT=0
```

执行：

```powershell
.\.venv\Scripts\python.exe -m compileall agents api services schemas database providers utils tests
```

无 SyntaxError、无编译失败。

---

## 6 已知问题与限制

1. **滚动更新的 `node_name` 仍为 `coldstart_outline`。** 位置：`backend\services\outline_director_service.py:385`。该名字对滚动更新语义偏窄；为了避免改动既有 AgentEnvelope 断言，本轮未修改。这是既存技术债。W19 新建的卷纲修订使用语义准确的 `volume_outline_revision`（`:234`）。
2. **`007_add_current_progress_chapter.sql` 使用 `ADD COLUMN`。** 这是 W15 已记录的既存迁移债，与「新增迁移应幂等、禁止 ADD COLUMN」通用标准不一致。本轮未修改，因为改变历史迁移会影响已有数据库升级路径。
3. **卷纲变更不自动级联。** W19 明确仅返回下游风险清单。自动重排近纲、单章纲需要未来 Phase 定义冲突展示、逐项确认、关联 revision 和回滚 UX，不能在用户只确认卷纲时静默扩大写入范围。
4. **Provider 解析仍属后续真实模型流程。** Phase 6 编排只接受注入 Provider；未配置时按规格返回中文 503。本轮测试一律使用 `ScriptedOutlineProvider` / Fake Provider，不发真实网络请求、不使用真实 API Key。
5. **全量测试有 84 条第三方弃用/资源警告。** 本轮无失败。警告主要来自 CrewAI/Starlette 依赖的弃用提醒及既有测试的未关闭 SQLite ResourceWarning，不是 W19 新增的功能错误；应在稳定性阶段单独清理，不应为了消音放宽测试。

---

## 7 下一阶段计划

1. 在后续大纲/工作流阶段设计并实现卷纲变更的**显式下游级联方案**：先展示 diff 与影响范围，再让用户按近纲/单章纲逐项选择，所有实际写入仍经 StateManager 单事务或可追踪的多单据编排。
2. 在 Phase 7 接入能力槽位解析出的真实 Provider，但保持 Phase 6 的注入边界、Fake Provider 测试和未绑定 503 行为；不得回退到内置模型。
3. 在 Phase 10 实现大纲确认 UI，消费本轮返回的字段。字段名以 `backend\schemas\outline.py` 为准：`VolumeRevisionProposal.affected_downstream_outlines`（列表）、`VolumeRevisionProposal.downstream_notice`（整体中文风险提示），列表每项为 `AffectedDownstreamOutline`，含 `covers_committed_chapters`、`committed_chapters` 与逐条中文提示 `message`。
4. 处理既存 `coldstart_outline` node_name 命名债及迁移 007 的 `ADD COLUMN` 债时，应先评估历史测试与升级兼容性，不能静默改写。

---

## 完成标准逐条对照

对照 `docs\phase-completion-criteria.md:79`–`:83`，共 5 条。**判定汇总：达标 5 条、部分达标 0 条、未达标 0 条。**

### 标准 1：三级大纲（全书主线 / 卷纲 / 单章近纲）数据结构与 CRUD 可用

**判定：达标。**

**证据：**

- **写入（W19 补齐的缺口）**：`PUT /api/outline/{id}`，`backend\api\outline_router.py:331`–`:363`。其语义为“生成待确认提案”，明确不立即生效；`outline_id` 兼容反查位于 `repositories.py:792`–`:817`。这是本条标准此前唯一的缺口。
- 创建、确认应用和更新：`backend\database\state_manager.py:725`–`:877`。
- 查询：`GET /api/projects/{project_id}/outline`，`backend\api\outline_router.py:148`–`:200`；Repository 过滤 `backend\database\repositories.py:733`–`:776`。
- 数据结构严格限制三级：`backend\schemas\bible.py:806`–`:811`（该枚举早于 Phase 6 即已存在，仅作层级约束的旁证）；草稿范围约束 `backend\schemas\outline.py:53`–`:76`。
- W19 测试：`TestManualOutlinePut`（9 项），覆盖正常路径、asset_id/outline_id、404、409、Canon 拒绝、已提交章节拒绝、可溯源、revision 同步、回滚。
- 既有查询与数据层测试：`backend\tests\test_outline_query_contract.py`（29 项）、`test_outline_w16.py`（7 项）、`test_outline_w16_edges.py`（34 项）。

### 标准 2：大纲导演 Agent（`outline_director`，`planning_reasoning` 槽位）产出 OutlinePatch，滚动更新近纲

**判定：达标。**

**证据：**

- Agent 契约与槽位：`backend\agents\outline_director.py:55`–`:94`。
- 输出解析与 Pydantic 校验：`:185`–`:214`。
- 滚动近纲更新：`backend\services\outline_director_service.py:166`–`:191`；范围由服务层按最高已提交章节计算。
- Agent 不查库、不写库：`agents\outline_director.py:8`–`:22`；架构守卫 `test_architecture_guards.py::TestAgentsCannotAccessDatabase::test_no_forbidden_imports`。
- 测试：`backend\tests\test_outline_director.py`（27 项），`test_outline_rolling.py`（13 项），`test_outline_async_bridge.py`（10 项）；滚动保护和 revision 测试见 `TestRollingNearTermGuards`。

### 标准 3：大纲变更走提案 + 用户确认，不直接改 Canon

**判定：达标。**

**证据：**

- 提案创建：`backend\database\state_manager.py:725`–`:763`；拒绝直接 Canon：`:733`–`:738`。
- 确认后单事务应用：`:765`–`:877`；未经确认、重复应用、无效单据均拒绝。
- 手工 PUT 复用 proposal 通路：`backend\services\outline_service.py:123`–`:224`，HTTP 响应明确“需用户确认后生效”：`api\outline_router.py:354`–`:358`。
- Agent 卷纲修订同样只创建 pending：`backend\services\outline_director_service.py:195`–`:253`。
- 原子性：`backend\tests\test_outline_atomicity.py`（25 项）逐写入阶段故障注入；W19 新增 `test_apply_failure_rolls_back_and_keeps_applied_at_null` 与 `test_volume_revision_apply_failure_rolls_back_and_keeps_pending`。

### 标准 4：补齐 29.1 节第 5、6 步：生成第一卷卷纲、生成前 5 章近纲，各自用户确认

**判定：达标。**

**证据：**

- 第 5、6 步编排：`backend\services\outline_director_service.py:114`–`:164`。
- API：`backend\api\outline_router.py:254`–`:263`。
- 冷启动完成性判定：`backend\services\coldstart_service.py:384`–`:432`。
- 只创建 pending，确认后才应用：`backend\api\outline_router.py:384`–`:407`。
- 测试：`backend\tests\test_coldstart_outline_steps.py`（10 项）、`test_outline_api.py::TestColdstartVolumeEndpoint`、`::TestColdstartNearTermEndpoint`。专项验证第 5 步只产出第一卷 volume、第 6 步只覆盖 1–5 章、错误层级/范围被拒绝、未确认不落库。

### 标准 5：大纲与叙事线状态（第 12 章）联动，含 12.3 节停滞告警

**判定：达标。**

**证据：**

- 停滞计算和中文告警：`backend\services\narrative_line_service.py:79`–`:99`。
- 结构化告警输入 Agent：`backend\services\outline_director_service.py:382`–`:384`、`backend\agents\outline_director.py:100`–`:136`。
- 大纲/叙事线关联在同一确认事务写入：`backend\database\state_manager.py:797`–`:804`、`:868`–`:873`。
- 投影一致性只读校验和显式重建：`backend\services\outline_service.py:70`–`:160`、`backend\services\narrative_line_service.py:105`–`:216`。
- 测试：`backend\tests\test_outline_narrative_link.py`（15 项）覆盖严格阈值、多线、非 active 排除、告警注入 Agent、关联替换与一致性；`test_outline_w19.py::TestAgentVolumeRevision::test_agent_revision_is_pending_and_reports_downstream_risk` 覆盖卷纲变更下游风险中已提交章节标记。
