# 交付级全面审计报告

**审计日期**：2026-08-19
**结论**：项目未完成，不可宣称交付。

## 0. 审计边界与证据规则

- 未访问、读取、复制或修改 `D:\Novel-OS-Desktop-Data\novel_os.db`。
- 未使用真实 API Key、真实 Provider、真实模型或任何外部业务网络请求。
- 未终止用户正在运行的 `D:\Novel OS Desktop\novel-os-desktop.exe` 及其两个 sidecar。
- 未执行任何 git 写操作；未修改迁移 001–012、未新增 013、未修改 `pytest.ini`。
- pytest 全程串行，未使用 `-n` / xdist。
- 未启动前端 dev server，未启动 `tauri dev`。
- 本报告中 `PASS` 仅代表本轮实际命令输出通过。`MANUAL_REQUIRED`、`BLOCKED`
  不得解读为完成。

**本轮最重要的更正**：历史报告以「后端 pytest 全量通过 + 前端组件测试通过」
作为交付信号。这个推断不成立。本轮在前端组件层发现了 3 个必然发生、
且此前测试完全没有覆盖的用户可见缺陷（AI Studio 回复重复、Blueprint 保存
必然 422、生成后向导断头）。**测试通过不等于桌面端可用。**

## 1. 审计范围

| 范围 | 方式 |
|---|---|
| 前端生产代码开发残留 | 全库扫描 + 渲染结果守卫测试 |
| 前端真实链路 | 逐组件读码 + 组件级交互测试 |
| 前后端接口一致性 | `frontend/src/services` 与 `backend/api` 双向对照 |
| Provider / readiness | 读码 + `test_models_api.py` 专项 |
| 桌面端 / Tauri / sidecar | 读码 + 既有 Rust/Python 专项证据复核 |
| 最新安装态端到端 | **未执行**，见第 8 节 |

## 2. 问题清单

### P0（用户完全无法使用某功能）

| # | 文件:行 | 用户可见影响 | 根因 | 修复 | 测试证据 | 状态 |
|---|---|---|---|---|---|---|
| P0-1 | `frontend/src/features/studio/StudioWorkspace.tsx:63-111`（修复前） | AI Studio 每条回复与每张操作卡在界面上**各显示两次**，操作卡出现两个相同 `request_id` 的确认/执行按钮 | 后端 `GET /api/chat/sessions/{id}/stream` 是对**已持久化**的最后一条 assistant 消息的重放（`chat_router.py:285-329`）。前端先 `listMessages()` 取到该消息，又追加一个流式气泡把同样内容累加一遍 | 以服务端持久化历史为唯一来源，移除重放气泡 | `StudioWorkspace.test.tsx`「已持久化的 assistant 回复与操作卡不会重复渲染」，修复前该断言失败 | `PASS` |
| P0-2 | `frontend/src/features/wizard/ChapterWizard.tsx:95`（修复前） | 「保存调整」按钮可点，点击后**永远静默无反应** | `saveBlueprint` 把 `JobAcceptedResponse`（`{job, stream_url}`）当作 `blueprint` 提交；后端 `UpdateBlueprintRequest` 要求 `ChapterBlueprint` 且 `extra="forbid"`，必然 422。且该 Promise 无 catch，422 被静默吞掉 | 后端无「读取 Blueprint 产物」接口、前端也无编辑表单，本轮不可实现：按钮在无可编辑产物时禁用，并显式说明暂未接入 | `ChapterWizard.test.tsx`「Blueprint 尚无可编辑产物时禁用保存且不会发送错误契约」 | `PASS` |
| P0-3 | `frontend/src/features/wizard/ChapterWizard.tsx:49`（修复前） | 生成开始后，步骤 6（Findings 与候选）与步骤 7（Canon 确认）**永远点不开**，向导在生成后断头 | 步骤 5 从不写入 `completed`，而 `go()` 要求 `completed.has(target-1)` | 只要任务已存在即允许到达步骤 6、7 | `ChapterWizard.test.tsx`「读取 Findings 失败时显示错误」（需先真实到达步骤 6） | `PASS` |

### P1（主流程断裂 / 错误不可理解）

| # | 文件:行 | 用户可见影响 | 根因 | 修复 | 测试证据 | 状态 |
|---|---|---|---|---|---|---|
| P1-1 | `ChapterWizard.tsx` `createBlueprint`/`runGenerate`/`loadResults`/`refreshJob`/`pauseJob`/`resumeJob`/`rerunNode`/`selectCandidate` | 后端 503/422/网络失败时按钮点了**毫无反应**，界面不显示任何原因 | 8 处 async 调用无 catch，rejection 未处理 | 逐处补 catch 与中文错误提示 | `ChapterWizard.test.tsx`「生成 Blueprint 失败时显示错误且不产生未处理 rejection」 | `PASS` |
| P1-2 | `StudioWorkspace.tsx` `start`/`choose`/`deleteSession`/`confirmAction`/`rejectAction`/`executeAction` | 新建会话、切换会话、清空、确认/拒绝/执行操作卡失败时静默无反应 | 同上，无 catch | 逐处补 catch；清空成功后同步移除列表项；执行后刷新消息 | `StudioWorkspace.test.tsx`「创建会话失败」「清空会话失败」「读取历史失败」 | `PASS` |
| P1-3 | `ChapterWizard.tsx:94`（修复前） | 步骤 1「章节目标」文本框是**纯装饰**，输入内容不参与生成 | textarea 无 value/onChange，也未进入请求体 | 接入 state 并作为 `instruction` 随 blueprint/generate 提交（`GenerateChapterRequest.instruction` 本就存在） | `ChapterWizard.test.tsx`「绑定并同意后 Blueprint 恢复可用且只发起一次请求」断言含 `instruction` | `PASS` |
| P1-4 | `frontend/src/services/sidecarClient.ts:66-81`（修复前） | 422 字段校验错误只显示 `HTTP 422`，用户看不到是哪个字段错 | 错误解析只认字符串 `detail` 与对象 `detail.message`，不认 FastAPI 422 的**数组** `detail` | 抽出 `formatApiError`，支持数组形态并格式化为 `字段：原因` | `sidecarClient.test.ts`「422 字段错误数组也要显示具体中文原因」 | `PASS` |
| P1-5 | `frontend/src/services/phase8Client.ts` 6 处 | 含特殊字符的 id 会拼出错误 URL，导致 404/走错资源 | 6 处路径参数未 `encodeURIComponent` | 全部补齐编码 | `npm test` 全量 149 项通过；typecheck 通过 | `PASS` |
| P1-6 | `frontend/src/types/sidecar.ts`（修复前） | — | `HealthResponse` 缺 `database` 字段，与后端 `/health` 实际响应不符 | 补齐类型 | `tsc --noEmit` 通过 | `PASS` |

### P2（交付质量：用户可见开发残留）

| # | 位置 | 用户可见文字 | 归类 | 修复 | 状态 |
|---|---|---|---|---|---|
| P2-1 | `components/PlaceholderRegion.tsx:20` | `W33 实现` / `W34 实现` 徽标 | 内部迭代编号泄漏到产品界面 | 改为「暂未接入」，删除 `round` 入参 | `PASS` |
| P2-2 | `layouts/LeftSidebar.tsx:30-37` | 8 条「将读取 /api/bible …」「将读取 /api/outline …」 | 将来时承诺 | 改为「该分类暂未接入，当前不可用。」 | `PASS` |
| P2-3 | `layouts/RightInspector.tsx:16-22` | 7 条「将读取 / 将展示 …」 | 将来时承诺 | 只保留标题 + 统一未接入说明 | `PASS` |
| P2-4 | `layouts/RightInspector.tsx:31` | 「本轮已在中栏……中实现」 | 开发轮次叙述 | 改为「可在中栏打开 Canon 变更确认」 | `PASS` |
| P2-5 | `layouts/BottomConsole.tsx:61-62` | 「将读取 /api/jobs …」「将在生成向导接入后统计…」 | 将来时承诺 | 改为明确不可用状态，并指出生成任务状态当前在向导内 | `PASS` |
| P2-6 | `features/studio/StudioWorkspace.tsx:158`（修复前） | 「本轮临时切换 ▾」、title「规格 26.4 消息接口暂无本轮覆盖字段」 | 开发说明进入 UI | 改为「临时切换模型 ▾」+「暂未接入，当前不可用」 | `PASS` |
| P2-7 | `features/studio/StudioWorkspace.tsx:154-155`（修复前） | 「需要先在顶栏填写 chapter_id」「后端暂无此能力：…」 | 暴露内部字段名与后端实现细节 | 改为面向操作的中文提示 | `PASS` |
| P2-8 | `features/wizard/ChapterWizard.tsx:97,99`（修复前） | 「后端暂无此能力（GenerateChapterRequest 无模式字段）」「diff 仅支持定点 RevisionPatch」 | 暴露 DTO 名称 | 改为用户语言 | `PASS` |
| P2-9 | `hooks/useOperation.ts`、`types/ui.ts`、`layouts/*` 注释 | （不渲染） | 注释中的 W33/W34 归属 | 一并清理，避免后续误用与审计误报 | `PASS` |

**回归守卫**：新增 `frontend/src/layouts/devResidue.test.tsx`，对左栏 8 个分类
逐个展开、控制台 4 个页签逐个切换、右栏整体渲染，断言渲染结果中不出现
`W3x 实现` / `将读取` / `将展示` / `将在` / `本轮已在` / `本轮临时`。
共 13 项。**修复前 11 项失败，修复后 13 项通过。**

### P3（未实现功能：本轮只做诚实化，不伪装完成）

下列功能后端接口存在但前端**没有任何数据客户端**，本轮统一改为明确的
「暂未接入」状态，未接通真实数据：

| 功能 | 后端接口 | 前端状态 |
|---|---|---|
| 角色 / 地点 / 势力 / 世界规则 / 伏笔 / 叙事线 / 红线 | `GET /api/projects/{id}/bible`、`GET /api/bible/{type}/{id}` 等 22 个 | 未接入，左栏显示不可用 |
| 大纲 | `GET /api/projects/{id}/outline` 等 11 个 | 未接入 |
| Findings 列表 | `GET /api/jobs/{id}/findings` | 仅生成向导步骤 6 内可读，右栏未接入 |
| 三视角审校 / AI 味整改 / 故事健康报告 | 无对应聚合端点 | 未接入 |
| 上下文来源清单 | `POST /api/chapters/{id}/context` 等 13 个 | 未接入 |
| 后台任务列表 | `GET /api/jobs` | 未接入（向导内可控单个任务） |
| token 用量 | 无持久化用量账本端点 | 未接入 |
| 导出 / 导入 / 还原点 | `project_archive_router.py` 7 个端点 | **前端无任何调用点** |

**未接通 Bible 的判断依据**：Bible 写操作涉及 Canon 提案与人审闸门
（`bible_router.py` 的 accept/reject/restore），只读接通亦需分页、标签、
`candidate/plan/canon` 状态如实呈现。本轮已用于修复 P0/P1 的预算不足以
在「先写测试、最小修改」的纪律下完成并验证该切片。选择诚实化而非半接通，
以免再次产生「看起来能用、实际不可用」的交付缺陷。

## 3. 用户可见开发标签清单（修复后复扫）

生产代码（排除 `*.test.*`）中 `W3x` / `将读取` / `将展示` / `将在` /
`本轮已在` / `本轮临时` / `TODO` / `FIXME` 的剩余命中：

| 文件 | 性质 |
|---|---|
| `components/PlaceholderRegion.tsx:5,17` | 守卫规则自述（禁止写什么），不渲染 |
| `styles/global.css:2,246` | CSS 注释，不渲染 |

**渲染到用户界面的开发标签：0 处。** 由 `devResidue.test.tsx` 13 项守卫锁定。

## 4. 后端存在但前端从未调用的接口

按路由文件统计（前端调用点以 `frontend/src/services/*.ts` 为准）：

| 路由文件 | 端点数 | 前端调用 | 状态 |
|---|---|---|---|
| `bible_router.py` | 22 | 0 | 未接线 |
| `outline_router.py` | 11 | 0 | 未接线 |
| `context_router.py` | 13 | 0 | 未接线 |
| `project_archive_router.py` | 7 | 0 | 未接线 |
| `commit_router.py` | 8 | 6 | 部分（`postcommit-tasks/audits`、`conflicts/mark-intentional` 未调用） |
| `jobs_router.py` | 12 | 9 | 部分（`GET /api/jobs` 列表、`resolve-interrupt`、`context-packet` 未调用） |
| `projects_router.py` | 14 | 6 | 部分（改名、删除、版本历史、全文搜索未调用） |
| `chapters_router.py` | 5 | 3 | 部分（`review`、`revise` 未调用） |
| `chat_router.py` | 11 | 9 | 部分（`intent`、`coldstart` 未调用） |
| `models_router.py` | 12 | 11 | 部分（`agents/{id}/resolution` 未调用） |
| `prompts_router.py` | 5 | 5 | 全部接通 |
| `craft_reference_router.py` / `style_profile_router.py` / `revision_patch_router.py` | 2/2/5 | 全部接通 | — |
| `health.py` | 1 | 1 | 接通 |

## 5. 前端调用但后端不存在的接口

**0 个。** 逐条核对后，前端所有 `/api/...` 路径在后端均有对应路由。
（此前怀疑的 `PUT /api/chapters/{id}/blueprint` 存在，问题是**请求体契约**
不匹配，见 P0-2，不属于「接口不存在」。）

## 6. Provider 配置正确步骤（openai_compatible + Claude）

针对用户的真实配置形态。按此顺序操作可连通；跳过第 2 步会得到 400。

1. 打开「模型设置」→ Provider 管理 → 添加 Provider：
   - 类型：`openai_compatible`
   - Base URL：`https://www.sotamodel.net/v1`
   - API Key：填入（只作为一次性提交值发送给本机 sidecar，保存后不回显）
   - 保存。
2. **必须**在下方「添加模型配置」表单中，为该 Provider 至少添加并启用一个
   模型配置（模型名称填 Claude 系列模型 id，上下文窗口必填）。
   —— 这是第 3 步能否成功的**前置条件**。
3. 回到 Provider 行点「连接测试」。测试会真实发一次
   `POST {base}/chat/completions` 并断言响应含 content。
4. 在「能力槽位绑定」中为必需槽位选择该模型；`ai_style_detection` 与
   `embedding` 可留空（会降级，界面已标注）。
5. 「就绪状态」显示「已就绪」后，生成类按钮解除置灰。

**缺少启用的模型配置时的 UI 引导**：`models_router.py:305` 返回 400
`{"error":"no_model_config","message":"该 Provider 下没有启用的模型配置，
无法做连接测试。请先添加至少一个模型配置。"}`；`sidecarClient` 会解出
`detail.message` 并原样显示该中文原因（`sidecarClient.test.ts` 锁定）。
缺 Key（`missing_api_key`）、DPAPI 解密失败（`secret_store_error`）同理。
上游 401/404/超时/协议不匹配走 `models_router.py:358`，返回 **200 +
`success=false`**，界面显示失败原因、HTTP 状态、错误类型与协议。

## 7. 桌面端当前真实可用 / 不可用流程

**代码层已接通（组件测试覆盖，非安装态验收）**：

- 项目列表、创建、选择；卷章树加载、创建卷、创建章节
- 点击章节写入 `chapter_id`、章节编辑器加载、草稿保存（失败保留输入）
- 章节生成向导 7 步（含 SSE、暂停/恢复/取消/重跑、Findings 与候选、Canon 确认）
- AI Studio 会话、发送、操作卡确认闸门、云端传输门禁
- Prompt 编辑器；Phase 8 三面板；Canon 变更确认
- 模型设置全流程（Provider / 模型配置 / 槽位 / Agent 覆盖 / readiness）

**明确不可用**：第 2 节 P3 表全部条目。

**未验证**：全部上述流程在**最新安装包**中的实际表现，见第 8 节。

## 8. 状态分列

### 8.1 自动化通过（本轮真实命令输出）

| 项 | 命令 | 结果 |
|---|---|---|
| 后端全量 | `pytest -q`（串行） | `2406 passed, 4 skipped in 156.91s` |
| 后端安全/模型专项 | `pytest tests/test_cors_preflight.py tests/test_launch_token.py tests/test_models_api.py -q` | `111 passed` |
| 前端全量 | `npm test` | `24 files, 149 passed` |
| 前端类型 | `tsc --noEmit` | 通过 |
| 开发残留守卫 | `npm test -- --run src/layouts/devResidue.test.tsx` | 修复前 `11 failed`，修复后 `13 passed` |

4 个 skipped 是 `test_pyinstaller_sidecar_isolated.py` 的显式构建开关保护。

### 8.2 人工验收必需（`MANUAL_REQUIRED`）

| 项 | 原因 |
|---|---|
| 最新安装态端到端主流程 | 见 8.4 |
| 真实模型下的正文质量、性格一致性、章末钩子、红线语义、称呼归一 | 需真实 Provider，本轮禁止 |
| 安装态 GUI 强杀后续跑未完成任务 | 需真实模型产生有意义的未完成工作流 |

### 8.3 未实现（`NOT_IMPLEMENTED`）

第 2 节 P3 表全部条目。

### 8.4 环境阻塞（`BLOCKED`）

**最新安装态端到端验收本轮未执行。**

阻塞原因：审计开始时检测到用户正在运行的进程——
`D:\Novel OS Desktop\novel-os-desktop.exe`（PID 49040）及
`D:\Novel OS Desktop\sidecar\novel-os-sidecar.exe`（PID 19428、22032）。
按既定约束，不得强杀用户进程，也不得运行会终止同名进程的安装器。

**解除阻塞后的验收步骤**（需用户先关闭桌面程序）：

1. 确认无 `novel-os-desktop` / `novel-os-sidecar` 进程；
2. 以 `/S /D=D:\Novel-OS-Desktop\.tmp\phase-audit-installed` 静默安装最新包
   `frontend\src-tauri\target\release\bundle\nsis\Novel OS Desktop_0.1.0_x64-setup.exe`；
3. 用隔离 `--data-dir`（`.tmp\phase-audit-installed\data`）启动，不配置真实 Key；
4. 走通：启动 → 创建/选择项目 → 创建卷 → 创建章节 → 点击章节 → 编辑正文 →
   保存草稿；从日志确认非 OPTIONS 业务请求返回 200；
5. 关闭窗口，确认 sidecar 在宽限期内退出、无残留；
6. 卸载并删除 `.tmp\phase-audit-installed`；
7. 按可执行文件路径确认既无残留测试进程、也未误杀用户进程。

## 9. 对历史报告结论的更正

| 历史结论 | 更正 |
|---|---|
| 后端全量 + 前端组件测试通过 ⇒ 接近可交付 | **不成立。** 本轮在同一套「已通过」的测试覆盖下发现 3 个 P0 与 6 个 P1，其中 AI Studio 回复重复、Blueprint 保存必然 422、向导生成后断头都是必然发生的用户可见缺陷。测试通过不等于桌面端可用。 |
| `phase-11-report.md` 1.6「前端验证和审计」通过 | 该节只核验了编码、SSE 错误保留输入等局部行为，**未覆盖**重复渲染、未处理 rejection、请求体契约、步骤可达性。 |
| 左栏 8 分类占位属「范围控制，不是遗漏」 | 范围判断可接受，但**实现方式不可交付**：占位向用户展示了内部轮次编号与「将读取某接口」的承诺。已改为诚实状态。 |
| `phase-11-handoff.md` 第 4.3 节称零绑定生成任务终态未测出 | 本轮未推进该项（预算用于 P0/P1 修复）。保持未验证，不得记为通过。 |
| `phase-11-report.md` 1.9 安装态 GUI 验收 `PASS` | 该结论属于**当时**的安装包。本轮修改了前端源码，当前 `target/release/bundle` 内的安装包**不包含**本轮修复，因此该 `PASS` 不适用于修复后的产物。 |

## 10. 最小下一步

1. 用户关闭桌面程序 → 按 8.4 完成最新安装态端到端验收。
   **注意**：需先 `npm run tauri:build` 重新打包，当前安装包不含本轮修复。
2. 补测零绑定下生成任务的终态与错误语义（`handoff` 4.3），必要时在生成入口
   加 `ModelResolver.assert_ready_for()` 同步门禁。
3. 接通 Bible 只读浏览（`GET /api/projects/{id}/bible` + 按类型列表），
   四态齐备，先写测试。
4. 接通导出/导入/还原点（后端 7 个端点完备，前端零调用，是规格内且用户可感知
   的完整缺口）。

---

# 生成路径预算解析修复（ctx-2 后续轮）

日期：2026-08-20。本节为追加内容，未改写上文任何历史结论。

## 1. 缺陷链：四处证据

上一轮把规格 11.2 第 9 类拆成三层（9c 最近 N 章全文 / 9b 本卷内更早各章摘要 /
9a 之前各卷卷摘要）后，实测发现三层在**真实生成路径上基本不生效**。根因是预算：

| # | 位置 | 事实 |
|---|---|---|
| 1 | `backend/workflows/ports.py:88-97` | `ContextBuilderPort.build` 签名只有 `project_id` / `chapter_id` / `job_id`，没有 `agent_id` |
| 2 | `backend/workflows/nodes.py:151-155` | `build_context` 节点按该签名调用，无从传 Agent 标识 |
| 3 | `backend/workflows/adapters.py:186` | `ContextBuilderAdapter` 调 `self._builder.build(chapter_id=..., job_id=...)` |
| 4 | `backend/services/context_builder.py` 的 `resolve_budget()` | `agent_id is None` 时直接返回 `FALLBACK_BUDGET_TOKENS`（`schemas/context.py:283` = 8000） |

净效果：整条生成路径永远拿 8000 token 预算，与用户给槽位绑了什么模型无关。

`003_seed_agents.sql:17-28` 把九个槽位的 `context_budget` 全插为 NULL（刻意，
规格第 3 章：系统不得指定默认模型），因此传了 Agent 之后走的是第 3 级——
按绑定模型 `context_window` 推算，预留 `MODEL_WINDOW_RESERVE_RATIO` = 40%。

## 2. 核实结论 (a)(b)(c)

**(a) `ChapterWorkflowState` 没有可用的 Agent 标识字段。** 全文检索 `agent`
只命中注释（`schemas/workflow.py:87`、188、205、212、219、281），无字段。
若走「从 state 取」必须新增字段。

**(b) 消费这份 packet 的不是一个 Agent，而是横跨 5 个槽位的 13 个 Agent。**
这是本轮最关键的核实结果。`packet.render()` 的调用点：

| 调用点 | 适配器 | Agent | 槽位 |
|---|---|---|---|
| `nodes.py:231` | update_outline 节点 | outline_director | `planning_reasoning` |
| `adapters.py:116` | `WorkflowPlannerAdapter` 及其子类 | plot_planner、character_keeper、worldbuilding_keeper、pacing_controller、narrative_line_keeper | `planning_reasoning` |
| 同上 | `ForeshadowTrackerAdapter` | foreshadow_tracker | `extraction_structured` |
| `adapters.py:261` | `ProseWriterAdapter` | prose_writer | `creative_longform` |
| `adapters.py:217` | `AgentReviewerAdapter` | reviewer_reader / professional / editor | `review_reasoning` |
| `adapters.py:239` | `AgentCheckerAdapter` | continuity_checker、redline_checker | `continuity_check` |

槽位归属据 `003_seed_agents.sql:51-96`。因此「按哪个 Agent 取预算」不能随便挑
一个：只按 `prose_writer`（`creative_longform`，常绑大窗口）取，会装出一份按
200k 窗口裁剪的 packet，而用户完全可能把 `extraction_structured` 绑到便宜的小
窗口模型——那个节点收到这份 packet 时会被上游拒绝，**失败发生在生成中途、在
另一个节点上，报的是「上下文超长」**，根因极难追查。

**(c) 已有同类约定，本轮复用而非另造。**
`services/chapter_operations_service.py:46-61` 的 `REQUIRED_GENERATION_AGENT_IDS`
（14 个 Agent）已经是「生成需要哪些 Agent」的唯一名单，
`_assert_generation_ready()`（同文件 214-222）用它做 readiness 门禁。
预览路径 `api/context_router.py:236` 传的是单个 `body.agent_id`，`:319` 的
`/context-budget` 也是单 Agent —— 那是预览语义，与生成路径不同。

## 3. 选定方案：方案二的变体（装配期注入 + 取最紧消费者）

`ContextBuilderAdapter` 构造时接收 `budget_agent_ids`，由装配处
（`main.py`）传 `REQUIRED_GENERATION_AGENT_IDS`；新增
`ContextBuilder.resolve_budget_for_consumers()` 在这些 Agent 的预算里取**最小值**。

选它的理由：

- **`ContextBuilderPort` 协议不变。** 仓库里有 6 个实现该 Protocol 的测试替身
  （`test_w23_executor`、`test_w23_workflow_graph`、`test_phase11_crash_resume`、
  `test_w26_cancellation_and_atomicity`、`test_w26_interrupt_resume`、
  `test_w26_production_graph`），方案一要全部改，方案二一个都不用改。
- **「用哪些 Agent 的预算」本质是装配决策**，不是运行时决策。
- 与 (b) 的事实一致：单 Agent 取值不安全，必须取最紧。

**被否方案的具体问题**：方案一（扩 Port 协议）要改 `ports.py`、`adapters.py`、
`nodes.py` 加 6 个测试替身，且需要给 `ChapterWorkflowState` 新增字段（见 (a)）
——为一个预算参数把契约、节点、状态、全部替身一起动。方案二原样（挑单个
Agent）不成立，理由见 (b)。

不走「自己算好再传 `budget_limit`」：那会让 `BudgetPlan.source` 变成 `EXPLICIT`、
note 变成「本次调用显式指定预算」，用户再也看不出预算实际由哪个槽位决定。

## 4. 预算实测数字

语料：3 卷 30 章，每章 3000 字正文、500 字摘要（postcommit 的确定性截断上限），
第 30 章为待生成目标章。假 Provider，`api_key_ref` 为假引用，无明文 Key，零联网。

| | 改前（adapter 不传 Agent） | 改后（全槽位 200k 窗口） |
|---|---|---|
| `budget_limit` | 8000 | 120000 |
| `BudgetSource` | `fallback` | `model_window`（slot=`planning_reasoning`） |
| `total_tokens` | 8000（占预算 100%） | 18480（占预算 15.4%） |
| 9c 最近正文 | 2 段 6978 tok | 2 段 6978 tok |
| 9b 章摘要 | 3 段 991 tok | 7 段 3423 tok |
| 9a 卷摘要 | **0 段** | 2 段 8048 tok |
| 第 1-29 章未进上下文 | **第 1-24 章** | **无** |
| 裁剪项数 | 7 | 0 |

异构窗口场景（`extraction_structured` 绑 32k，其余 200k）：

- 只按 `prose_writer` 取：120000（slot=`creative_longform`）→ **超出 32k 窗口**
- 按全体最紧取：19200（slot=`extraction_structured`）→ 装得下
- 该场景下 `total_tokens` 仍是 18480，全部 29 章覆盖，0 裁剪

未绑任何模型：8000 / `fallback`，不抛异常（阻断仍由
`ModelResolver.assert_ready_for()` 在启动生成前负责）。

## 5. 对成本的影响

**预算不等于实际发送量。** 预算上限从 8000 涨到 120000 是 15 倍，但实测每次
实际注入 18480 token，是改前 8000 的约 **2.3 倍**，因为 30 章语料的内容量只有
1.8 万 token —— packet 是**内容受限**而非预算受限。

对按 token 计费的用户，含义是：单次生成的输入成本约涨 2.3 倍，换来的是模型
第一次真正看得见第 1 到 29 章而不只是第 28、29 章。随着章数增长，注入量会继续
上升直到触及预算，届时裁剪按「9a 最旧 → 9b 最旧 → 9c 最旧」的既定次序生效，
红线与章节目标永不被裁。

`total_tokens` 超预算会是 bug（说明裁剪失效），已由
`test_packet_is_content_bound_not_budget_bound` 钉住。

## 6. R1-R4 风险核实

**R1 成本与延迟：已实测，见第 4、5 节。** 结论是涨 2.3 倍而非 15 倍，且
`total_tokens (18480) <= budget_limit (120000)`，裁剪逻辑正常。

**R2 `UntrimmableBudgetError` 阻断路径未失效。** 新增
`test_untrimmable_over_tiny_budget_still_raises`：预算压到 1 token 时仍抛
`UntrimmableBudgetError`，且中文错误信息含可执行建议（规格 23.1）。预算解析
改动只影响「预算是多少」，不触及该阻断。

**R3 缓存键已含 `budget_limit`，无 bug 需修。** `context_builder.py` 的
`_request_key()` parts 实际列表：

    parts = [
        "v1", project_id, chapter_id or "chat", job_id or "-", str(budget_limit),
        agent_id or "-", ",".join(sorted(tags)),
        str(recent_chapter_count), str(foreshadow_lookahead),
        self.builder_version,
    ]

第 5 项即 `str(budget_limit)`。新增两条测试钉住：
`test_cache_key_differs_when_budget_differs`（三个不同预算算出三个不同键）与
`test_different_budgets_do_not_share_cached_packet`（端到端换预算重建，
packet_id 不同、注入量随预算增大）。

**R4 既有测试对 8000 的依赖：逐个判断后无需更新任何断言。** 全仓命中：

| 位置 | 判断 |
|---|---|
| `schemas/context.py:283` | 常量定义本身，保留 |
| `context_builder.py:230,254` | 兜底机制的两处返回，保留（未绑模型时仍需降级） |
| `tests/test_context_packet_contract.py:257` | 断言 `BudgetSource` 枚举语义，与生成路径无关，保留 |
| `tests/test_resolver.py:487` | 某模型的 `context_window=8_000`，与预算兜底无关，保留 |
| `api/context_router.py:316`、`schemas/context.py:271` | 文档字符串举例，保留 |

没有任何测试断言「生成路径拿到 8000」，因此不存在需要更新的此类断言。改前的
行为由新增的 `test_adapter_without_consumers_keeps_old_fallback_behaviour`
显式覆盖（不传消费者名单时仍走 8000，保证 W23 旧装配与替身可用）。

## 7. pytest 完整尾行

基线（改动前，实测；不采用提示词给出的数字）：

    ========== 2637 passed, 4 skipped, 218 warnings in 162.75s (0:02:42) ==========
    EXIT=0

改后全量：

    ========== 2657 passed, 4 skipped, 218 warnings in 165.75s (0:02:45) ==========
    EXIT=0

+20 条，正好等于新增 `backend/tests/test_generation_budget.py` 的 20 条，既有
测试通过数无变化，零回归。

十个定向文件全部 EXIT=0：`test_context_rolling_summary` 31、
`test_context_packet_contract` 64、`test_context_builder_chat` 4、
`test_w24_workflow_wiring` 4、`test_w24_review_nodes` 5、
`test_phase11_novel30_acceptance` 64、`test_architecture_guards` 31、
`test_phase9_architecture_guards` 64、`test_resolver` 48、`test_migrations` 102。

架构红线复核：`services/context_builder.py` 仍不含任何 SQL 字符串。

## 8. 三处 SHA-256 与 NSIS 体积

构建开始时间 `2026-08-20T09:26:58+08:00`。sidecar 构建脚本先执行了
`scripts/normalize-litellm-tokenizers.py`，输出：
「3 个 BPE 文件哈希全部匹配 tiktoken 期望值（本次改写 0 个）」。

| 位置 | SHA-256 | 字节 | 时间 |
|---|---|---|---|
| `.build\sidecar\dist\novel-os-sidecar.exe` | `26a9acf91226ad624b61ee383153d9d1e27a0e7e587682ed1daba752a1a6a795` | 96160884 | 09:29:28，晚于构建开始 |
| `.build\cargo-target\release\sidecar\novel-os-sidecar.exe` | 同上 | 96160884 | 09:29:28 |
| `sidecar-manifest.json` 的 `sha256`（两份副本一致） | 同上 | 96160884 | 09:29:29 |

三处一致。

**路径修正（重要）**：本轮提示词第 7.3 节写的
`frontend\src-tauri\target\release\sidecar\novel-os-sidecar.exe` 并非当前有效路径。
`CARGO_TARGET_DIR` 已重定向到 `.build\cargo-target`（见 `scripts/dev-env.ps1`），
`frontend\src-tauri\target\` 整棵树是重定向之前的**陈旧遗留**：该处 sidecar 为
`c62a207d…`（73674105 字节，2026-08-19T08:54），该处 NSIS 包为
`7d661839…`（74758799 字节，2026-08-19T09:22），两者都**不是**本轮产物。
`tauri.conf.json:34` 的 `resources` 从 `../../.build/sidecar/dist/novel-os-sidecar.exe`
取件，因此安装包内含的是本轮新构建的 `26a9acf9…`。

NSIS 包：

| | 路径 | SHA-256 | 字节 |
|---|---|---|---|
| 本轮新包 | `.build\cargo-target\release\bundle\nsis\Novel OS Desktop_0.1.0_x64-setup.exe` | `32c00bc48817efc11b074891395380c006058442eb0074b9365badcd07c9ffd8` | 97178097 |
| 上一版（陈旧树） | `frontend\src-tauri\target\release\bundle\nsis\...` | `7d661839e83d70b5ef71cdd7fcf9976c1878b46b07abfd5c35f08248f82d00f9` | 74758799 |

体积 74758799 → 97178097，增加 22419298 字节（约 21.4 MiB）。增量主要来自
sidecar 本体（73674105 → 96160884，约 21.4 MiB），与本轮的预算改动无关——
那是上游依赖（LiteLLM 重构）在前几轮带来的体积变化首次进入 release 树。

## 9. 隔离 HTTP 自检结果（13/13 通过）

在 `.tmp\budget-verify\isolated-data-2` 下用**新 sidecar**、全新空库、隔离数据
目录执行，绝未触碰 `D:\Novel-OS-Desktop-Data`。令牌由 sidecar 握手时自生成，
全程未打印（记为 `<REDACTED>`）。

| 项 | 结果 |
|---|---|
| 启动握手成功 | PASS（port=隔离随机端口，token=`<REDACTED>`） |
| 端口进入监听状态 | PASS |
| 合法 Origin `http://tauri.localhost` 预检 200 且 ACAO 正确 | PASS（ACAO=`http://tauri.localhost`） |
| 非白名单 Origin 400 且无 ACAO | PASS |
| 无 token 401 | PASS |
| 错误 token 403 | PASS |
| 正确 token 200 | PASS |
| 隔离项目创建 201 | PASS |
| 隔离卷创建 201 | PASS |
| 隔离章节创建 201 | PASS |
| `/api/context-budget` 未绑模型时降级 fallback=8000 | PASS |
| 退出码 0 | PASS |
| 无残留进程 | PASS（自检后 `novel-os-sidecar.exe` 进程数 = 0） |

离线检查（独立脚本）：

- `import litellm` 在 socket 全禁用下成功，**出网尝试 0 次**。前提是
  `LITELLM_LOCAL_MODEL_COST_MAP=True` —— `main.py` 在任何 litellm 导入前设置它。
  不设该变量时实测有 1 次出网尝试（`raw.githubusercontent.com:443` 拉远程
  价格表），可见这个环境变量是承重的。
- 三个 BPE 文件 SHA-256 全部等于 `EXPECTED_SHA256` 中 tiktoken 的期望值。
  说明：该检查针对 `backend/.venv` 内的 litellm 包（即打包取件的来源），
  未拆解 PyInstaller 产物内部逐字节复核；打包态的间接证据是新 sidecar
  能正常启动并完成全部 HTTP 自检。

隔离测试过程中曾有 2 个自检 sidecar 残留（首两次脚本自身出错所致），终止前
已只读核对：`ExecutablePath` 均为
`D:\Novel-OS-Desktop\.build\sidecar\dist\novel-os-sidecar.exe`，`CommandLine`
均含 `--data-dir D:\Novel-OS-Desktop\.tmp\budget-verify\isolated-data`，即路径
位于 `.build\` 且数据目录位于 `.tmp\`，符合允许终止的范围。
`D:\Novel OS Desktop\` 下无任何进程被触碰（核对结果：该目录下进程数 0）。

## 10. 未验证项

- **未做 GUI 验收。** 本轮不引导安装，不做端到端人工验收。
- **安装目录 `D:\Novel OS Desktop` 下运行的仍是旧版本。** 本轮改动未进安装态；
  用户现在打开桌面版看不到任何变化。新安装包位于
  `.build\cargo-target\release\bundle\nsis\`，留待下一轮 UI 完成后统一验收。
- 未用真实上游验证。所有测试用假 Provider 与假 `api_key_ref`，零联网。
- 未验证真实模型下的实际计费差异，第 5 节的成本结论基于 token 计数推算。
- PyInstaller 产物内部的 BPE 文件未逐字节复核，见第 9 节说明。

## 11. 未做的事及原因

- **未给 `context_budget` 设默认值**（本轮范围外，见下节建议）。
- 未改 `PARTIALLY_TRUNCATABLE` 粒度（契约变更）。
- 未动 `build_for_chat`（对话模式仍显式排除第 9 类，已知缺口）。
- 未修卷级 `no_data` 缺口（`volumes.summary` 为空的卷在 manifest 里无痕迹）。
- 未改一行前端代码。
- 未做任何 Git 写操作。

## 12. `context_budget` 默认值 vs 依赖模型窗口推算（供下一轮决定）

| | 设槽位默认值 | 依赖模型窗口推算（现状） |
|---|---|---|
| 用户未配置时 | 得到一个与模型无关的固定值 | 自动随绑定模型缩放（200k→120k，32k→19.2k） |
| 换大窗口模型 | 不生效，需手动改预算 | 自动生效 |
| 绑小窗口模型 | 可能超出窗口，上游报错 | 自动收紧，不会超窗 |
| 与规格第 3 章 | 「系统指定默认值」与「不得指定默认模型」的精神有张力 | 无张力，值完全由用户的绑定推导 |
| 可解释性 | 用户看到一个来源不明的数字 | `BudgetPlan.note` 能说清「按哪个槽位的哪个窗口算的」 |

**建议保持现状（依赖模型窗口推算），不设默认值。** 理由是它对「用户换模型」
这件事自动正确，且不会构造出超过模型窗口的预算；而设默认值恰好在「用户绑了
小窗口模型」时最危险。若将来要给用户一个可调旋钮，应做成 UI 里可选填的槽位
预算覆盖（`capability_bindings.context_budget` 已支持，`resolve_budget` 的
第 2 级已实现），而不是塞一个系统默认值。

## 13. 修改的文件列表

    M  backend/services/context_builder.py   新增 resolve_budget_for_consumers()；
                                             build() 增加 budget_agent_ids 参数；
                                             新增预算来源日志（不含正文）
    M  backend/workflows/adapters.py         ContextBuilderAdapter 构造增加
                                             budget_agent_ids，并透传给 build()
    M  backend/main.py                       装配处传 REQUIRED_GENERATION_AGENT_IDS
    ?? backend/tests/test_generation_budget.py  新增，20 条测试

未改：`ports.py`（协议不变）、`nodes.py`（节点不变）、6 个测试替身、
`pytest.ini`、迁移 001-013、`.gitignore`、任何前端文件。

## 14. 临时目录清理结果

所有临时文件均建在 `.tmp\budget-*` 下（`budget-probe`、`budget-verify`、
`budget-report`、`budget-buildstart.txt`、`budget-sidecar-build.txt`、
`budget-tauri-build.txt`），收尾时已全部删除。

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
