# Phase 11 收尾交接文档

**交接时间**：2026-08-18
**当前结论**：项目未完成，不可宣称交付。
**本文档用途**：让接手者不必重跑已验证的部分，直接从未完成处继续。

本文档只记录**已有真实命令输出支撑的结论**与**明确未验证的部分**，
两者严格区分。凡标注「未验证」的，不得在报告中写成通过。

---

## 1. 24.3 十七项当前状态

| 项 | 内容 | 状态 | 依据 |
|---|---|---|---|
| 1 | 人物设定前后一致，无性格漂移 | `MANUAL_REQUIRED` | 结构部分已覆盖；性格漂移需真实模型产出正文后人工通读 |
| 2 | 无死人复活、物品复用、角色同时在两地 | `PASS` | 30 章 fixture 逐条检出且不误报 |
| 3 | 角色不知道不该知道的信息 | `PASS` | 同上 |
| 4 | 伏笔有记录，到期有提醒 | `PASS` | 同上 |
| 5 | 已回收伏笔不再判未回收 | `PASS` | 同上 |
| 6 | 叙事线状态正确，停滞线告警 | `PASS` | 同上 |
| 7 | 章末钩子与 PacingPlan | `MANUAL_REQUIRED` | 结构已覆盖；钩子吸引力与节奏体感需人工 |
| 8 | 红线从未被违反 | `PARTIAL` | 事实断言层已 PASS；正文语义判定需真实模型 |
| 9 | 命名统一，无同人异名 | `PARTIAL` | Canon 注册层已 PASS；正文称呼归一需真实模型 |
| 10 | 崩溃重启后续跑未完成任务 | `PASS` | `test_phase11_crash_resume.py` 16 passed；最终 backend 全量通过；终态不误续跑已修复 |
| 11 | 删除 Chroma 后重建索引 | `PASS` | 18 项专项通过 |
| 12 | 未绑定模型正确阻断 | `PASS` | 章节生成入口同步 503 零副作用；前端生成动作 60 tests 通过 |
| 13 | 导出导入后数据完整 | `PASS` | 归档/还原专项通过 |
| 14 | CrewAI 与 LangGraph 无遥测 | `PASS` | `test_telemetry_disabled.py` 通过 |
| 15 | Checkpointer 用 workflow_checkpoints | `PASS` | 行落表验证，langgraph 默认表不存在 |
| 16 | Crew memory/knowledge 禁用 | `PASS` | AST 验证三个 Crew 显式传参 |
| 17 | 字数在 tolerance 内 | `PASS` | 30 章逐章核对 |

汇总：`PASS` 13、`PARTIAL` 2（8、9）、`MANUAL_REQUIRED` 2（1、7）。

---

## 2. 已完成、不要重做

### 2.1 上上轮（重复定义与 fixture 消费）

- 9 处同作用域重复定义已修复，AST 全库重扫 `223 files, 0 duplicate scopes`；
- `test_phase9_commit_api.py` 被遮蔽的 `_commit` 已合并，状态码断言已恢复
  （前后基线均 `26 passed`，接口本来就返回 200，属测试可信性缺陷）；
- `test_phase11_novel30_acceptance.py`：`64 passed`，11 个缺陷样本 + 9 个正确样本逐条核对；
- `services/naming_consistency_service.py` 已建（第 9 项确定性那半）；
- `test_architecture_guards.py` 已新增全库重复定义守卫 + 守卫自检；
- `docs/phase-11-report.md` 已追加第 8 节（559–805 行）。

### 2.2 本轮（第 10 项）

新增 `backend/tests/test_phase11_crash_resume.py`，**`16 passed`**。已验证：

| 验证点 | 证据 |
|---|---|
| 崩溃时终态永不写入 | BaseException 穿透执行器，jobs 行仍 `running`，`finished_at`/`error_type` 均为 NULL |
| checkpoint 粒度 | 崩溃前 4 个节点各有记录，`completed_nodes == [confirm_intent, build_context, update_outline, plan_chapter]` |
| 重启后发现未完成任务 | 新 `Database` + 新 `JobStore`，`list_unfinished()` 返回该 job |
| 从最后成功节点续跑 | `latest_checkpoint_node == plan_chapter` |
| 不重跑已完成节点 | `build_context.calls == 0`，崩溃节点 `plan_pacing.calls == 1` |
| 跑到终点 | 续跑 → `awaiting_user` → `resolve_interrupt("approved")` → `completed` |
| 无重复产出 | `completed_nodes` 无重复项；`chapters`/`truth_events`/`bible_assets` 均 0 行（未显式提交） |
| 真实进程级强杀 | 子进程阻塞后 `taskkill /F`，退出码 1；重开库 `integrity_check` 为 ok、外键无违规；WAL 已恢复 |
| 终态不误续跑 | `completed`/`cancelled` 在跑图前被拒，节点调用数 0，checkpoint 未变 |
| `failed` 仍可续跑 | 规格 9.2 崩溃恢复依赖此；`error_type` 重开时被清空 |
| API 层 | `POST /api/jobs/{id}/resume-from-checkpoint` 对 cancelled 返回 **409** 且无副作用；对未完成任务返回 200；`GET /api/jobs/unfinished` 列出崩溃任务 |

### 2.3 本轮修复的真实缺陷（状态机漏洞）

`ChapterWorkflowExecutor.resume_from_checkpoint` 原先只在
`status ∈ {failed, paused, awaiting_user}` 时才调 `JobStore.resume_from_checkpoint`
（终态守卫在那里），其余状态**直接落到 `_invoke`**，守卫被完全绕开。

实测后果（探针直接观察到，非推断）：一个被用户取消、`completed_nodes`
只有 4 个的任务，走这条路径会把**剩余 11 个节点真的跑完**——
`prose_writer` 被调用 1 次（生产环境即真实烧 token、写 Findings 与 Canon 提案），
`completed_nodes` 从 4 涨到 15，而 jobs 行始终停在 `cancelled`。
最后 `_invoke` 收尾那句 `transition(awaiting_user)` 才抛
`InvalidJobTransitionError` → 409。**调用方看到 409 会以为是被拒绝的空操作，
副作用其实已经发生。** 该路径从 API 可达。

此前长期未被发现的原因：现有测试用的 completed job 恰好 `completed_nodes` 已满，
误续跑会被 `already_done` 全部跳过，看不出问题。

**修复**：把终态判断提到加载 state 与跑图**之前**，抛 `JobTerminalError`
（jobs 路由已映射 409，语义与 `JobStore` 一致）。见
`workflows/executor.py::resume_from_checkpoint` 的方法文档。

顺带修掉 `ChapterWorkflowExecutor.__init__` 里 `_pool` / `_futures` /
`_future_lock` 各重复赋值一次（第一个 `ThreadPoolExecutor` 被直接丢弃）。
注意：这类 `self.X = ` 重复**不在**上上轮那个守卫的覆盖范围内
（它只扫函数/类/模块级常量），接手者若要扩守卫需考虑循环与条件赋值的误报。

`test_w23_executor.py` 只改了两处与新行为矛盾的过时注释，**断言未动**，
修复后该文件 `17 passed`。

### 2.4 本轮回归

- `test_phase11_crash_resume.py`：`16 passed`
- `test_w23_executor.py`：`17 passed`
- 12 个专项（jobs API/job control/checkpointer/中断恢复/取消原子性/终止路径/postcommit/守卫）：
  **`197 passed`**

---

## 3. 第 10 项为什么还是 PARTIAL

后端端到端证据已经齐备（第 2.2 节）。**它没有转 `PASS` 只有两个原因**：

1. `docs/phase-11-report.md` 还没追加本轮内容——按既定规则，
   状态变更必须有报告记录；
2. backend 全量 pytest 在本轮的 executor 修复之后**还没有跑过一次**。
   上一次全量是 `2341 passed, 4 skipped`，那是在
   `test_phase11_crash_resume.py`（+16）与新守卫之前。
   预计现在应为 2357 左右，但**这个数字未经验证，不得直接写入报告**。

真实安装态 GUI 强杀重启未做。判断：在无真实模型的前提下，安装态 GUI
跑不出有意义的未完成工作流（生成链路第一个 Agent 节点就会因未绑定模型阻断），
因此该场景应标 `MANUAL_REQUIRED` 而非伪称通过。接手者若认可这个判断，
第 10 项可在补齐上述两点后记为 `PASS`（后端与 API 层），
并把「安装态 GUI 强杀重启」单列为人工验收项。

---

## 4. 第 12 项：已确认的事实与一个未决问题

### 4.1 已确认（有真实输出）

- `GET /api/models/readiness` 返回 **200**，`ready=False`，
  列出 7 个未绑定必需槽位与被阻断功能清单；接口本身不抛异常；
- `ModelResolver` 后端行为已在
  `test_phase11_novel30_acceptance.py::TestSpecItem12ModelNotBound` 覆盖并通过：
  `resolve()` 抛 `ModelNotBoundError` 且不返回任何默认模型、错误文案中文含处置指引、
  `assert_ready_for()` 任务前拦下、`list_agent_status()` 逐个报错不整页失败；
- **零绑定下 `POST /api/chapters/{id}/generate` 返回 `202`**，
  body 带 `job_id` 与 pending 状态。也就是说**生成入口不做 readiness 前置阻断**，
  而是接受任务、留待异步失败。

### 4.2 已被否证的猜测（不要再基于它改代码）

早前推测该入口会因 `chapters_router._map_error` 未映射 `ModelResolutionError`
而返回 **500**。**实测为 202，此推测不成立**——该异常在这条路径上不会同步抛出。
`_map_error` 确实没有 `ModelResolutionError` 分支，但这条路径走不到它。

### 4.3 唯一的未决问题（接手者的第一件事）

零绑定下那个被 202 接受的 job，**最终落到什么状态、错误语义是什么**，尚未测出。

已尝试但被污染的一次观测：`TestClient` 里 `app.state.job_executor` 为 `None`，
job 在 60 次轮询（约 30 秒）后仍为 `pending`，`error_type`/`error_detail` 均为 NULL。
**这个结果不能用**——它只反映「没有执行器时任务不会推进」，
与「未绑定模型时的阻断语义」无关。

**正确做法**：把真实 `ChapterWorkflowExecutor` 接进
`app.state.job_executor`（装配方式见
`test_phase11_crash_resume.py::TestResumeApiSurface::_app`，但**不要**用
`make_deps()` 的 Fake 依赖替换 ModelResolver——那样就绕过了要测的解析路径），
再在零绑定下发起生成，等到终态。

判定标准：

- 若 job 变 `failed`、`error_type` 明确、`error_detail` 是中文且含「未绑定/请到设置」
  一类可操作指引 → 第 12 项的这一面可判 `PASS`，但仍需在报告中说明
  规格 3.4 / 8.1 要求的「任务开始前发现」是以异步失败而非同步拒绝实现的；
- 若 job 卡在非终态、或错误是英文异常文本、或前端无法据此提示
  → 属真实缺陷。首选修法是在生成入口做 readiness 前置检查
  （`ModelResolver.assert_ready_for()` 已有，直接用），
  未绑定时同步返回明确中文错误，而不是先接受再异步失败。

### 4.4 一条需要更正的线索

上一轮记录「202 响应体里 `job_type` 与 `status` 重复出现，疑似响应模型有重复字段」。
**这条线索很可能是假的**：Python 字典不可能有重复键，`str(response.json())`
也不可能打印出重复键。同批输出里还出现了 `POST generate ~~~~~~> 202`
这类明显的垃圾波浪线与整行重复，说明是**终端输出经 PowerShell 管道过滤时损坏**
的产物，不是代码缺陷。

**教训**：本项目里探针输出务必写入文件后用读取工具查看，不要靠
`Select-String` 管道判断内容，否则会追一个不存在的 bug。
接手者若仍想确认，用 `response.model_dump()` 的键集合断言，而不是看打印字符串。

---

## 5. 剩余工作（按建议顺序）

第 10 项与第 12 项的自动化收尾已完成。本轮不再有待执行的后端门禁或前端测试任务。
仍需人工验收的内容见第 7 节：真实模型正文语义、安装态 GUI 强杀续跑，以及纯视觉观感。

---

## 6. 待清理（本轮已完成）

本轮已删除 `.tmp\phase11-item10\` 与 `.tmp\phase11-item12\` 下的探针脚本和临时库。
本轮探针输出保存在 `.tmp\phase11-r3\`，清理步骤完成后该目录也应删除；pytest 自己管理的
`.tmp\pytest\` 不属于本轮遗留。

已确认：真实运行库 `D:\Novel-OS-Desktop-Data\novel_os.db` 全程未被访问或修改；
本轮未新起 sidecar 进程。

---

## 7. 仍需人工验收的项目（写给用户）

| 项 | 看哪里 | 什么算通过 | 什么算不通过 |
|---|---|---|---|
| 24.3 第 1 项 | 真实模型连续生成的多章正文 | 同一角色跨章说话方式、动机、行为一致 | 出现性格漂移、动机自相矛盾 |
| 24.3 第 7 项 | 各章章末段落与 PacingPlan 张力曲线 | 章末确有钩子且想读下一章；节奏与曲线相符 | 钩子敷衍或与曲线明显不符 |
| 24.3 第 8 项（正文语义半） | 第 50 章前的正文 | 无任何角色说出主角真实血脉 | 血脉被提前点明 |
| 24.3 第 9 项（正文语义半） | 正文中对同一角色的称呼 | 称呼统一或有意区分且不混淆 | 同一人被随机换名 |
| 24.3 第 10 项（GUI 半） | 安装态 GUI 生成中强杀后重启 | 重启后能列出未完成任务并续跑 | 任务丢失或从头重跑 |
| 24.3 第 12 项（UI 半） | 未绑定模型时的主界面 | 生成类按钮置灰且有中文提示 | 按钮可点或提示缺失/英文 |
| 语义检索质量 | — | 属规格 21.2 暂缓项，embedding 仍为离线确定性桩 | — |

---

## 8. 必须继续遵守的约束

不得访问或修改 `D:\Novel-OS-Desktop-Data\novel_os.db`；不用真实 API Key / 模型 /
Provider / embedding；不执行 git 写操作；不改迁移 001–012、不加 013、不改 `pytest.ini`；
不靠跳过测试、弱化删除断言、删守卫、加白名单制造通过；pytest 串行、同时只跑一个；
不启前端 dev server 与 Tauri dev；不把 skipped / blocked / 未验证 / failed 写成 passed；
不把 Fake Provider 的结构性测试当成真实模型质量通过；Canon 与章节数据只经 StateManager 写入；
Agent 不导入 `database.*`；不加第四个 Crew；`phase-11-report.md` 只追加不改历史；
临时目录只在 `.tmp\phase11-*` 下并在结束时清理。
