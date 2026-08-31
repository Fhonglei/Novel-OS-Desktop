# UI 实施交接：从 mockup 到桌面应用

> 撰写日期：2026-08-24
> 用途：新会话据此继续实施，不必重读全部历史
> 前置阅读：`docs/ui-redesign-mapping.md`（裁决与落位，1069 行）
> 视觉基准：`C:\Users\Honglei\Desktop\改\ui-mockup-redesign.html`（5050 行）

---

## 零、先读这一节，否则会走错方向

### 桌面应用已经存在

`D:\Novel OS Desktop\novel-os-desktop.exe`（2026-08-22 构建）。Tauri + Python sidecar
齐全，能启动、能用。**「做成桌面应用」不是待办事项。**

剩下的工作是：把 mockup 的设计搬进已有的 React 屏，然后重建打包。

### 后端基本齐了，前端不是空的

后端端点数（实测）：bible 19 · models 21 · jobs 17 · context 12 · inspector 10 ·
chapters 10 · commit 7 · archive 7 · prompts 5 · knowledge 5 · patches 5 ·
craft 2 · style 2 · dashboard 1。

前端各屏含子组件后体量：设定一族 1855 行 · 审阅/上下文一族 1508 行 · 坞一族 2379 行。

**所以不要重写。** 要做的是改造与补状态。

### 一个决定性的数字

React 侧**零处**使用 mockup 定义的状态件（`state-box` / `state-mini` / `skel` / `xp`
一次都没有）。mockup 里有 **292 处状态标记**，这些基本都要新做。

这就是阶段 1 必须先做的原因：不抽公共组件，同一套四态要在每屏写一遍。

---

## 一、基线（动手前的已知良好状态）

下表左边是**动手前的基线**，右边是阶段 1–10 全部做完之后的实测值
（2026-08-25）。两列并排是为了让「有没有掉东西」一眼看得出来：
测试数只应增不减，掉了就是有守卫被删或被跳过。

| 检查 | 命令 | 基线 | 阶段 10 完成后 |
|---|---|---|---|
| 前端类型 | `npm --prefix frontend run typecheck` | 通过 | 通过 |
| 前端测试 | `npm --prefix frontend test -- --run` | 53 文件 / 735 例 | **62 文件 / 911 例** |
| 后端测试 | 见下方 venv 说明 | 3033 passed / 4 skipped | **3060 passed / 4 skipped** |
| 对比度 | `scripts/check-contrast.py` | 229 色对达 AA | **245 色对全达 AA** |
| 样式覆盖 | `npm --prefix frontend test -- --run src/test/styleCoverage.test.ts` | 通过 | 通过 |
| Rust | `cargo fmt --manifest-path frontend\src-tauri\Cargo.toml -- --check` | 通过 | 通过 |

**每阶段结束都要跑前四项。** 改了色值加跑对比度。

### 环境（每个新 PowerShell 会话都要做）

```powershell
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
```

必须点号引入。测试**必须串行**，不要 `pytest -n` —— 共用 D 盘临时目录与 mock
transport 状态，并发会互相污染。

### 后端测试要用 venv 里的解释器，不能裸写 `python`

`dev-env.ps1` **不把 Python 放进 PATH**（它只导出 `$env:NOVEL_OS_PYTHON`），
所以引入脚本之后裸写 `python` 会命中 Windows Store 的占位 stub：

```
python: C:\Users\Honglei\AppData\Local\Microsoft\WindowsApps\python.exe
exit=9009
```

症状很容易误诊——**一行 pytest 输出都没有**，只有一个非零退出码（实测
`exit code 49`），看起来像测试崩了，其实一个都没跑。上面那张表里
`cd backend; python -m pytest -q` 这种写法只在 PATH 里恰好有真解释器时成立。
可靠写法是显式走 venv：

```powershell
& D:\Novel-OS-Desktop\backend\.venv\Scripts\python.exe -m pytest -q
```

对比度脚本同理（`& ...\.venv\Scripts\python.exe scripts\check-contrast.py`）。

### 一个已知的 flaky

`ModelSettingsPanel.test.tsx` 在全量并发下偶发失败 1 例，单独跑与复跑均通过。
与 CSS 令牌改动无因果关系。若频繁出现，查它对全量并发下的时序假设。

---

## 二、已完成的三件事（不要重做）

### 2.1 mockup 已定稿

`ui-mockup-redesign.html`：14 个平行屏 + 6 个弹窗，无占位屏，292 处状态标记，
五状态经无头浏览器实测零处不符。备份在同目录
`ui-mockup-redesign.backup-20260823.html`。

底部黄色虚线条是状态切换器，标 `MOCKUP ONLY`。**接 React 时整块删除**，三处：
样式表末尾那段 CSS、`#mockBar` 的标记、脚本开头 `MOCK STATE` 那一段。

### 2.2 色板已迁移并复算

原版色板已写进 `frontend/src/styles/tokens.css`（深浅两套），229 色对全达 AA。

原版色板不能直接用，7 处调过（保持色相、只动亮度）：

| 令牌 | 原版 → 现值 | 原因 |
|---|---|---|
| 深 `--ink-3` | `#69717e` → `#8c939f` | 四层底最差 2.92 |
| 深 `--accent` | `#9277ff` → `#a68fff` | panel-3 上 4.31；紫底更低 |
| 深 `--accent-fill-hover` | `#9277ff` → `#6950d7` | 原版 hover 提亮，白字掉到 3.33 |
| 深 `--down` | `#ee7c88` → `#ef838f` | warn-soft 合成底 4.41 |
| 浅 `--ink-2` / `--ink-3` / `--accent` | 三项压暗 | 最差 2.24 |

`--accent-brand` 保留原版本色 `#9277ff`，只用于大色块与图形（阈值 3:1）。
新增 `--info`（原版青色 `#52c7d9`）。**圆角上限 8px**（原版 10px 只用在 5 处）。

改任何色值后必须跑 `python scripts/check-contrast.py`。

### 2.3 设置页已试接（阶段 3 的样板）

新增 `features/settings/GeneralSettingsPanel.tsx` + `generalSettingsPages.ts`
+ 15 条测试，接进 `OverlayRouter` 的 view `prefs`。

**这是「mockup → React」的参考样板**，后续每屏照这个套路。三处真接上了：

- 主题三选一：`useTheme` 改成 `mode: dark|light|system` + `setTheme`（8 条测试）
- 编辑器排版：`useProsePreferences` 本就有持久化与钳制
- 快捷键页：只列真绑的四条，有反向断言钉住「没绑的键不许出现」

**一处架构改动**：排版偏好从 `ManuscriptPane` 提升到 `DesktopShell`。原先手稿内部
自己 `useProsePreferences()`，设置页再调一次会各持一份 state —— 在设置里改完字号
手稿不动。现在外壳持有，手稿受控。

---

## 三、不可违反的红线

这些由测试或架构强制，违反不会立刻报错，但会在很久之后表现为「莫名其妙不对」。

### 3.1 Canon 写入闸门

```
Agent 提案 → 用户确认 → State Manager → Canon
```

- Agent 只能输出结构化结果、审稿意见或变更提案，**不能直接改 Canon**（原则 12）
- State Manager 是唯一 Canon 写入口（原则 11）
- 草稿不是事实：只有用户确认后的章节修订才成为 Canon（原则 13）
- 冲突项**默认不勾选**，必须显式处理（规格 18.4）

**前端绕过这条不会被任何测试拦住** —— 架构守卫测的是 `backend/agents/` 不许碰数据库，
管不到前端。所以阶段 3 要专门写守卫测试。

### 3.2 未绑定即阻断，不得回退

九个能力槽位，7 个必需 + 2 个可选（`ai_style_detection`、`embedding`）。
新装时**全部为 NULL**（迁移 003）。

- 未绑定必需槽位 → 相关功能按钮置灰并提示去哪配（规格 18.5）
- **不得静默失败，不得回退到任何内置模型**（规格 3.2）
- 两个可选槽位未绑定 → 降级运行并在 UI 明示，不得静默跳过（规格 15.2 / 11.2）

### 3.3 不硬编码

- 模型名：`model_name` 是发给上游的 wire ID，`display_name` 只供展示，
  两者不能互推。UI 里不出现真实模型名。
- Agent 数量与分类：从 `GET /api/models/agents` 读（返回 `AgentModelStatus[]`，
  含 `agent_id` / `agent_name` / `agent_group` / `capability_slot` / `resolution` / `error`）
- 能力槽位：从 `CapabilitySlot` 读
- **不编造**：模型评分、价格、预算上限、Agent 进度百分比

### 3.4 手稿常驻

`shell.css` 原则 1：手稿常驻中栏，**永不被替换、永不卸载**。

平行屏切换用 `display` 隐藏而非条件渲染 —— 换成 React 就是 `hidden`，
手稿的滚动位置与未保存内容全部保留。

### 3.5 上下文裁剪必须可见

规格 11.4 明文：「任何裁剪必须记录到 `truncated_sources`，并在 UI 可见。」
`schemas/context.py:204` 引了原文。这不是可选项。

### 3.6 密钥

明文 Key 只允许出现在 `ProviderCreateRequest.api_key` / `ProviderUpdateRequest.api_key`，
进来立刻 DPAPI 加密落盘。之后一律用 `api_key_ref`。UI 只能看到
`has_api_key` 与 `api_key_last4`。

### 3.7 中文与注释

- 注释与用户可见文案一律中文
- 错误信息要说明「发生了什么、可以怎么做」，不能只抛英文异常或状态码
- 注释写「为什么」不写「是什么」，涉及规格约束处标章节号

---

## 四、实施阶段

一阶段一停，标 **← 停** 处等用户检查后再往下。

### 阶段 0 · 重建对齐

把已改动的两处带进安装包。**不改代码。**

```powershell
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build-sidecar.ps1 -Clean
cd frontend; npm run tauri:build
```

**这一步不是纯打包** —— 含一个后端行为变化：`backend/api/inspector_router.py`
补了缺失的 `ChapterReviewReportResponse` 导入。那个 `NameError` 会让
`create_app()` 直接抛异常，现在装着的版本里还有这个 bug。

**验收**：应用启动 · 新色板生效 · inspector 那几个接口不再 500

### 阶段 1 · 状态组件

抽 `<StateBlock>`：

```tsx
<StateBlock type="empty|loading|error|first"
            title="" description="" nextStep="" action={...} detail="" />
```

把 mockup 的 `state-box` / `state-mini` / `skel` / `xp` 下沉进 `bits.css`。

**文案规矩**（mockup 里已按此写）：空态要说明「为什么为空」+「下一步可以做什么」；
错误态要说明原因 + 当前状态 + 重试入口，且**明确数据有没有丢**。

**验收**：样式覆盖守卫通过 · 组件有测试

### 阶段 2 · 设定页 ← 停

`BibleOverlay` 现 **50 行** → 三栏：八类导航 / 列表 / 详情 + 关系 + 相关知识。

八类取自 `bibleSections.ts`：角色 · 地点 · 势力 · 世界规则 · 伏笔 · 叙事线 ·
红线 · 大纲。后端 19 个端点现成。真实现在子组件里（`AssetList` / `OutlineList`）。

mockup 参考：`#scrBible`。含「设定 ≠ 知识库」对照卡与「相关知识」折叠组。

**选它打头的理由**：差距最大、日常最常用、不碰 Canon 写入路径，风险可控。

**验收**：八类可开 · 五状态正确 · 相关知识标明「是资料不是设定」

### 阶段 3 · Canon 确认 ← 停

`components/CanonConfirmPanel.tsx` 现 **133 行** → mockup 的提案卡式。

数据契约 `CanonChangeProposal`（`schemas/commit.py:35`）：
`kind` 四值（asset / truth_event / fact_assertion / memory_patch）·
`conflict_status` 五值（none / open / intentional / fixed / ignored）·
`status` 五值（candidate / proposed / confirmed / rejected / applied）·
`selected_by_default`

**Canon 状态统一四种措辞**：待确认 / 已确认 / 已拒绝 / 无 Canon 变更。
禁用「已保存 / 已同步 / 已生效」——它们绕开 Canon 概念。
（`已保存到 v3` 例外：那是草稿自动保存，与 Canon 无关。）

mockup 参考：`#ovCanon`。冲突项默认不勾 + [查看][标记为有意为之][修改]。

**必须新增守卫测试**：钉住「冲突项默认不勾选、未处理不能提交」。

### 阶段 4 · Context + Revision（拆两小步）

**4a** 覆盖层内：上下文四层报告 + 修订记录三栏 + diff
**4b** diff 接进手稿内嵌

拆开的理由：diff 要在两处渲染（向导第 6 步 + 手稿内嵌），而 `ManuscriptPane`
受 3.4 保护。先在覆盖层确认组件对，再动手稿。

上下文十类来源与注入顺序取自 `ContextSourceType`（`schemas/context.py:73-82`）：
redline → chapter_goal → lorebook_tagged → lorebook_always_on → character_canon →
world_rule → foreshadow_due → narrative_line → rolling_summary → semantic_search。
**顺序即优先级，裁剪从末尾开始**，所以 semantic_search 必然最先被丢
（规格 11.2：语义检索只是补充，绝不能替代标签与 Canon）。

修订记录**不能把 AI 回复当版本**：`RevisionPatch.target_finding_id` 是必填的
（`schemas/revision_patch.py:12`），一条修订必定挂在一条 Finding 上。

mockup 参考：`#scrContext`（三态分开：无上下文 / 未裁剪 / 已裁剪）、`#scrPatches`。

diff 用**三重编码**：颜色 + `−/+` 符号 + 「删除/新增/未改」文字标签。

**验收**：`truncated_sources` 可见 · 修订不把 AI 回复当版本 · 手稿不卸载

### 阶段 5 · 模型绑定系统

**不是做模型卡。槽位是主体，模型是资源。**

```
正文生成 → 当前绑定模型
剧情规划 → 当前绑定模型
审核     → 当前绑定模型
```

`BindingMatrix.tsx` 现 **187 行** → 两级表：9 行槽位主行 + 可展开的 Agent 行。

三级解析优先级（规格 3.2）：
1. `agent_run_overrides`（本次任务临时指定）
2. `agent_model_bindings`（Agent 独立绑定）
3. `capability_bindings`（槽位绑定）
4. 都没有则**阻断**

`ModelResolution.resolved_by` 必须显示 —— 没有它用户看不出某个 Agent 的模型是
哪一级定的，出问题无法定位。

模型卡字段：**只留有数据源的**。删掉能力评分 / 推理评分 / 写作评分 / 速度 /
价格 / 训练截止 / 多模态 / 频率惩罚。留 `wire_model_id` / provider /
`context_window` / `supports_structured` / `supports_streaming` / 最后测试结果。
补一项「已绑 N 个槽位 · M 个 Agent」——删模型前得知道有谁在用它。

温度与 top_p 在 **Agent 级**（`agents` 表），不是模型级：同一模型在
`prose_writer` 是 0.9、在 `continuity_checker` 是 0.1。

备用模型**不在这张表** —— 它是运行时闸门（失败时弹确认、用户点了才换），在独立页。

mockup 参考：`#scrModels` 的「模型路由」页。

**验收**：未绑定态置灰门禁 · `resolved_by` 三种来源都显示 · 无硬编码模型名

### 阶段 6 · 知识库 + 检索测试 ← 停

`KnowledgePanel.tsx` 现 302 行 → 加数据类型分类、检索能力块、三者关系图、
Embedding 服务说明、检索测试弹窗。

**排在阶段 5 之后是硬依赖**：检索测试要返回「相关度 92%」那种结果，是语义检索，
需要 embedding 槽位已绑定。倒过来只能显示标签检索。

三个概念必须让用户一眼分清：

| | 回答什么 |
|---|---|
| 设定 | 小说的事实是什么（Canon） |
| 知识库 | 系统能从哪些资料里找东西 |
| Embedding | 怎么从知识库里找到语义相关的资料 |

**不要写「Embedding 负责长期记忆」** —— 那会让人以为 Embedding 就是知识库。
写「服务：知识库语义检索」。

后端实际能力：只支持 `.txt` / `.md`（`SUPPORTED_FORMATS`），单份上限 **20 MB**
（`MAX_FILE_BYTES`）。**不要按 mockup 早期版本写 PDF/DOCX/50MB。**
拖拽区暂不做 —— Tauri WebView 默认会让 webview 直接打开被拖入的文件、整页被替换。

embedding 未绑定时**不置灰整个知识库**：仍可导入、仍可标签检索，只是没有语义检索。

维度变更要提示重建索引（规格 3.4）。

mockup 参考：`#scrKnowledge` · `#ovKbTest` · `#ovKbImport` · `#ovEmbAdd`。

**验收**：未绑定时不置灰整库 · 来源标签区分 Canon 副本 · 格式与大小与后端一致

### 阶段 7 · 文风 / 手法 / Prompt / 归档

四个较轻的屏一批。craft 与 style 后端各只有 2 个端点，**可能要补**。

- 文风档案：写作类 Agent 反复读的「文风样本」就是这里管的。样本要用户手动确认 ——
  AI 自己生成的章节默认不进样本，否则文风自我强化，越写越像 AI。
- Prompt 编辑器：规格 28。五段结构 ROLE / INPUT / RULES / OUTPUT / EXAMPLES。
  版本号是 `agents.prompt_version`。规格 28.5 禁止在 Prompt 里写死模型名、
  API Key 或供应商。
- 归档：导出 + 还原点 + 回收站还原。**还原会把项目整体退回那个时点，包括 Canon**，
  所以还原前要先自动建一个当前状态的还原点。

mockup 参考：`#scrStyle` · `#scrCraft` · `#scrPrompts` · `#scrArchive`。

### 阶段 8 · Agent 中心（只读）

**已定：只读，不加库表。**

展示：Agent / 所属组 / 能力槽位 / 当前模型 / 状态 / Prompt 版本 / 输入输出。

**不做**：创建、删除、权限编辑。

四组 31 个 Agent（迁移 003 预置 30 个，迁移 019 加 conversation_responder）：
planning 8 · writing 8 · review 7 · memory 8。
**不要用 mockup 早期的 7 分类 26 个** —— 那是编的，且 7 分类与 4 组是交叉切分，
不能作为子层。mockup 的「战斗」类三个 Agent 在项目里不存在。

连带处理：「配置」按钮保留但只跳 Prompt 编辑器（那是真能改的）；
「单独运行」置灰并写明「需要先定 Agent 权限模型」。**不留点了没反应的按钮。**

权限规则（规格 7.5）**只读展示**，因为没有对应库表 ——
这正是 Agent 中心至今 pending 的原因（`navDestinations.ts` 说明里写了）。

两个折叠区（当前工作流 / Agent 协作关系）必须**独立且可同时展开**，
不是互斥 Accordion。

AI 味检测要显示三层状态：模型层 ⚠未绑定 / 规则层 ✓ / 统计层 ✓，
当前模式「规则 + 统计检测」。用黄色而非红色 —— 这不是坏了，是降级。

mockup 参考：`#scrAgents`。

**验收**：数量与分类来自真实 API · 两折叠区独立 · 不留无效按钮

### 阶段 9 · 统计

**动手前先读第五节** —— 那里有一个必须由用户决定的设计问题。

拆四小步：

```
9a  决定「补丁应用要不要在 chapter_versions 留一版」← 用户定
9b  修写入点，让 source 与 source_detail 真的被写
9c  能算的先出界面（零后端改动）
9d  AI 生成 vs 人工字数、接受率
```

`9c` 不依赖 9a/9b，**可以提前到任何时候做**。

### 阶段 10 · 首次启动门禁全局化（**已完成，2026-08-25**）

九槽位未绑定时所有 AI 入口置灰 + 引导。横跨所有屏，所以最后统一过一遍。

首次启动是**真实初始状态**（迁移 003 九槽位全 NULL），不是边缘情况。

要点：编辑器本身可用（用户随时能手打正文），只是 AI 功能不可用 ——
不能让人以为整个软件都不能动。输入框禁用但**保留在位**，避免布局跳动。

mockup 参考：切到「首次启动」状态看各屏。

**验收**：新装状态下点不到任何会静默失败的 AI 按钮

#### 落地情况

门禁本身在各屏**都已实现**（向导、AI 坞、手稿工具栏、Phase8、首页、命令面板），
所以这一阶段的实际工作不是补实现，而是「统一过一遍」查漏，加上把门禁钉住。
逐个入口核对的结果：

| 入口 | 门禁 | 结论 |
|---|---|---|
| 手稿工具栏 8 个命令 | `commandBlocker` 集中判定 | ✅ 且 `insert`/`panel` 刻意不拦 |
| AI 坞（对话 + 起手示例） | `AiDock.blocked` | ✅ 实现在，但**一条断言都没有** |
| 向导（Blueprint / 开始生成） | `ChapterWizard.blocked` | ✅ |
| 向导「重跑节点」 | 只判 `!jobId` | ❌ **真缺口，已修** |
| 文风蒸馏 | `blockedReason`（含云端告知） | ✅ |
| 检索测试 | `semanticEnabled` | ✅ |
| 知识库导入 | 不拦 | ✅ 正确：embedding 是可选槽位，按关键词索引降级 |

查出并修掉的两处：

1. **「重跑节点」没有门禁**（`ChapterWizard.tsx`）。`rerunNode` 会真的再跑一遍
   LangGraph 节点，也就是真的再调模型。首次启动状态下看不出问题（没有
   `jobId`，按钮本来就是灰的），出问题的路径是「绑好槽位 → 生成过一次 →
   回设置里解绑 → 回来点重跑」：按钮是亮的，点下去在服务端才失败。
   暂停 / 恢复 / 取消**刻意不加**这道门禁——它们是控制操作而非模型调用，
   未就绪时恰恰更需要能把任务停掉。
2. **AI 坞的门禁一条断言都没有**。它是走量最大的那个 AI 入口，而本文件
   之前所有用例都用 `READY`，门禁代码一行没被执行过。另外顺手修了
   `AiDock.submit()` 里的顺序：`blocked` 判断原先排在建会话**之后**，
   被拦下时不发请求但会话已经建出来了，用户在未绑定状态下每按一次发送，
   库里多一条空会话。

#### 新增的守卫：`src/test/aiGating.test.ts`

逐屏断言覆盖的是**今天存在的**按钮，明天新加的那个不会让任何现有断言变红。
所以这一阶段留下一个自扩展守卫，两部分各防一类漏法：

- **表驱动**（`it.each(TOOLBAR_COMMANDS)`）：往命令表里加 `job` 命令，
  自动获得「未就绪时被拦」「就绪时可点」两条断言。反向那条是必需的——
  少了它，把 `commandBlocker` 改成永远返回原因也能全绿。
- **静态扫描**：`AI_TRIGGERS` 列出会花 token 的客户端函数，凡 import 了它们的
  文件必须在 `GATED` 清单里登记，登记时要写明门禁断言在哪个测试文件。
  新写一个组件直接调生成接口就会红。清单同时禁止过期条目，只反映现状。

`AI_TRIGGERS` 的判据是「这一次调用会不会花 token」，不是名字里有没有
`generate`。刻意不在里面的：`pauseJob`/`cancelJob`（控制操作）、
`testProvider`/`discoverModels`（是配置流程本身，要求先就绪会死锁）、
`importKnowledgeDocument`（可选槽位降级）、`runPostcommitTasks`（不依赖 Provider）。

守卫写完**用临时探针验证过它真能抓到**：造一个 import `generateChapter` 的
未登记组件，测试变红且报错直指真因；删掉探针后恢复绿。没有这一步的话，
它可能只是一片让人以为查过了的绿色。

### 阶段 10.5 · 外壳与首页（**补课，2026-08-25**）

> 这一节记录一次**范围判断错误**及其纠正，下次改版先读它。

设计稿 `ui-mockup-redesign.html` 定义的是**完整应用**：全局顶栏（品牌 +
项目选择器 + 六项导航 + 状态药丸）、`#placeHome` 首页驾驶舱（四态）、
`#placeWorkspace` 三栏工作区、再加 14 个 `section.screen`。而本文档最初的
阶段清单只圈了那 14 个屏——于是阶段 1–10 全部做完后，用户打开应用看到的
第一屏（旧首页，无顶栏）与第二屏（工作区）没有任何变化，观感是
「什么都没改」。屏幕做对了 14 个，但用户先看到的两个不在清单里。

补课内容：

- **首页按 #placeHome 重写**（`HomeDashboard.tsx` + `home.css`）：四态 =
  后端断连（state-box，说清数据没丢）/ 加载骨架 / 首次启动两步引导
  （九槽位表按 readiness 真实数据渲染，影响文案说人话）/ 驾驶舱
  （指标四格复用 stats.css 的 .metric 一族 + 当前项目 + 待你处理）。
- **顶栏在首页也渲染**（App.tsx）：设计稿的顶栏是全局的。首页原先连
  导航都没有，是个孤岛。
- **navDestinations 的 agents 项补上 place/overlay**——此前靠 navigate()
  的兜底分支「恰好」能打开，那条路是给未实现项走的。
- **一处有意的行为变更**：进工作区的主按钮（继续创作 / 打开编辑器）
  **不再**按模型未就绪置灰。规格 18.5 说的是「AI 功能置灰」，同时要求
  「编辑器本身可用，用户随时能手打正文」。旧首页把入口整个灰掉，等于
  告诉用户整个软件都不能动。未就绪现在的表达：指标警示注 + 待你处理里
  一条「去配置」。AI 门禁仍在工作区内部每个 AI 入口上，由
  AiToolbar / AiDock / ChapterWizard / aiGating 各自的测试钉着。

### 阶段 11 · 桌面发布验收

重建 sidecar → tauri build → 装起来逐屏走。全套验证（第一节那六项）。

#### 逐屏走之前先查出的一个发布级缺陷：握手早于就绪

装起来之前先拿新构建的 sidecar 单独探了一次，结果连不上——这条值得完整记下来，
因为它的每一层都很容易误诊。

**现象**：读到握手行（`novel-os-sidecar-ready`）之后立刻请求 `/health`，
四次里三次「连接被拒」。

**根因**：`main.py` 里握手行发在 `create_app()` **之前**，也在端口进入 listen
之前。而握手的契约就是「就绪」——它自己的注释写着「父进程按行读取，遇到
type == novel-os-sidecar-ready 即视为就绪」。那段窗口里夹着数据库迁移，
**首次启动最长**，正好是最该稳的场景。

**为什么一直没被发现**：`test_pyinstaller_sidecar_isolated.py` 的
`_wait_for_health` 有一个 30 秒重试循环，所以后端测试全绿；而产品侧
`stores/sidecarStore.ts` 的 `checkHealth()` 只试一次。**测试因为重试而通过，
应用不重试所以会失败。** 这是「假绿灯」的一种更隐蔽的形态：测试确实覆盖了
那条路径，只是它的写法恰好免疫于那条路径的问题。

**修法（两层）**：

1. 根因：新增 `bind_loopback_listener()`，先绑定并 `listen()`，socket 一直
   握在手里交给 `server.run(sockets=[listener])`；握手行挪到
   「已 listen」且 `create_app()` 完成之后。顺带消掉了 `pick_free_port()`
   docstring 里自己承认的那个「读出端口号再重新绑定」的竞争窗口。
   `pick_free_port()` 保留——若干测试要的只是一个空闲端口号。
2. 防御：`checkHealth()` 改成对**连接类**失败重试三次（150/400/900ms）。
   HTTP 类失败（401/403/500）不重试——后端已经在应答了，令牌不对多试两次
   不会变对，只会把一个明确的错误拖成三倍等待。

**守卫**：`backend/tests/test_startup_handshake_order.py` 按 AST 断言
`listen → create_app → handshake` 的顺序，以及 `server.run(sockets=...)`。
用静态断言而不是行为断言是刻意的：行为断言要么得精确卡在几十毫秒的窗口里
（必然 flaky），要么就会被重试掩盖——正是这个缺陷躲过检查的老路。
前端那层由 `stores/sidecarStore.test.ts` 守，两个方向都钉：会重试，
且 HTTP 类错误不重试。

**重建 sidecar 不是可选步骤。** 阶段 6 与阶段 9 都新增了后端端点
（`knowledge_router` 的检索测试、`stats_router` 的统计聚合），装完之后
`.build/sidecar/dist/novel-os-sidecar.exe` 里没有它们——安装态验的就是旧产物，
新加的两屏会拿到 404，而症状看起来像前端写错了接口路径。

判断要不要重建，别凭记忆，问文件系统：

```powershell
# 比 sidecar 产物更新的后端生产文件（排除测试与 venv）
Get-ChildItem backend -Recurse -Filter *.py |
  Where-Object { $_.LastWriteTime -gt (Get-Item .build\sidecar\dist\novel-os-sidecar.exe).LastWriteTime } |
  Where-Object { $_.FullName -notmatch '\\\.venv\\|\\tests\\' }
```

### 阶段 12 · 外壳与首页对齐设计稿（**2026-08-25 补做**）

阶段 1–10 犯了一个范围判断错误，用户在安装态一眼就看出来了：只实现了设计稿
的 14 个 `section.screen`，**漏掉了设计稿定义的全局外壳与首页驾驶舱**
（`ui-mockup-redesign.html` 的 `header.topbar`、`#placeHome`）。用户打开应用
看到的前两屏（首页、工作区常驻三栏）全是旧的，于是「界面一直没变」——
14 个新屏藏在覆盖层后面，用户根本走不到。

教训写在前面：**从设计稿列实现范围时，先列它的顶层结构（外壳、每个
place），再列屏。** 屏是用户「走进去才看到」的，外壳是「打开就看到」的，
漏后者等于什么都没改。

补做内容：

- **首页驾驶舱重写**（`HomeDashboard.tsx` + `home.css`）：按 `#placeHome`
  的四态——连不上后端（StateBlock 错误态，说明数据没丢）、加载骨架、
  首次启动（两步引导 + 九槽位影响表，数据来自 readiness）、正常/空项目
  （指标四格 + 当前项目面板 + 待你处理）。旧首页的「继续写按未就绪置灰」
  改掉了：进工作区不受模型门禁（规格 18.5 的另一半——编辑器本身可用），
  AI 门禁在工作区内部的每个 AI 入口上，不在门口。
- **顶栏在首页同样渲染**（App.tsx）：设计稿的顶栏是全局的。首页顶栏的
  导航走同一张 `NAV_DESTINATIONS` 表；驾驶舱数据到达后回传主项目 id，
  否则驾驶舱正中写着《某某》、顶栏却写「未选择项目」。
- **navDestinations 补漏**：`agents` 项此前缺 `place`/`overlay`，
  点了没反应。
- **任务行遵守设计稿的克制**：`.task` 全部统一暗底（surface-2），
  「等你处理」只靠图标色区分（紫/黄/灰/绿）。此前给 is-needs 行整行铺
  强调色底，一列七行全是大紫块——设计稿刻意没这么做，别再加回去。

### 阶段 14 · 外壳与整页覆盖层（2026-08-25）

用户拿安装态截图与设计稿逐屏对照，指出顶栏、Agent 中心、模型配置差距巨大。
根因只有一个，但影响面很大：

**覆盖层被做成了 980px 居中对话框，而设计稿是整页。**

设计稿写的是 `.screen{position:fixed; inset:58px 0 0}`——顶栏之下满屏铺开。
做成居中面板之后，Agent 中心那种「左分组树 + 中工作流 + 右详情」的三栏
根本放不下，只能退化成一列堆叠的文字；模型配置的三张模型卡横排也挤成三条。
**信息架构被布局容器压扁了**，看起来像「内容没做」，其实是容器错了。

改动：

- `.overlay-backdrop` / `.settings-backdrop` 从居中改成 `inset: var(--nav-h) 0 0`，
  顶栏保持可见（覆盖层是「换一块工作区」，不是「弹出一个东西」）。
- 补齐设计稿的 `.ov-split.three`（210px / 1fr / 330px）、`.ov-nav`、`.ov-main`、
  `.ov-aside`、`.ov-sec-h` 骨架，以及整族 `--ac-*` 覆盖层色系。
- 表单为主的窄页（settings 那类）仍限宽居中：一行输入框拉到 1800px
  会让眼睛在标签与控件之间跑很远。整页的是信息密集型那几屏。

顶栏按设计稿 `.topbar` 重写：品牌标 + 项目选择器 + 下划线式导航标签
（不是底色块）+ 右侧六枚圆角状态胶囊（已连接 / 主创模型 / N槽位未绑定 /
Canon N / Token / 费用）。Token 与费用接真实用量接口，无调用记录时显示
「—」而非 0——设计稿首次启动那档就是这么画的，0 会让人以为统计已经通了。

**模型胶囊不再把 wire model id 当主文案**，改成设计稿的「主创模型 / 已绑定」
两行，id 移到 `title`。这是在遵守设计稿的前提下保住那条信息，不是删掉它。

左栏八类设定从一排等宽按钮改成三组树（世界观 / 人物 / 剧情），与卷章树同构。
分组依据是**写入闸门相同的归一组**，不是随手归类。

#### 顺带查出的一个真缺口

`GoalChecklist` 组件写好了、有完整测试，但**没有任何地方渲染它**——
于是「这一章要交代哪几件事」用户完全看不到。已接进中栏。
这类缺陷测试查不出来：组件自己的测试全绿，因为它确实能正常渲染，
只是没人用它。**新组件写完要确认有调用方**，别只看测试绿不绿。

#### 两个反复踩到的环境坑

1. **不要对原生命令用 `2>&1`。** PS 5.1 会把 stderr 包成 ErrorRecord 并把
   退出码判成失败——`npm run tauri:build 2>&1 | Select-Object` 因此白跑一次。
   工具说明里写了，照做即可。
2. **`writingChain` / `DesktopShell` / `ModelSettingsPanel` 在全量并发下偶发
   超时**（单文件跑 18–28 秒）。单独复跑即过。判定方法：先单跑那个文件，
   再复跑全量，两次都绿就是并发 flaky，不要去改断言。

### 阶段 13 · 工作区对齐设计稿（2026-08-25）

**最高原则：设计稿是视觉的唯一权威，不得单方面改写。**

这一轮改掉的两处偏离，都是前面某轮「觉得自己的判断更好」留下的。它们各自
都有像样的理由，但用户看到的是「我给的设计稿没被执行」——那比任何局部
改进都严重。有异议就提出来让用户裁决，不要默默改掉再写一段注释解释。

1. **手稿纸面恒定浅色 → 跟随主题。** 设计稿 `.ed-paper` 写得很清楚：
   深色档纸面 `--ed-bg` + 正文 `#d8dce3`，只有 `[data-theme=light]`
   才换白底。此前 `--sheet-*` 两个主题共用一组浅色值，理由写在
   tokens.css 里（「写十万字不该在纯黑上写」）。理由本身站得住，但结果是
   深色外壳中间嵌着一大块米白，和设计稿完全不是一个东西。现在深色档一组、
   浅色档一组；想要浅纸写作就切浅色主题——设计稿给两套值正是这个用意。
2. **`--ed-*` 工作区色系此前一个都没实现。** 设计稿刻意让三栏工作区比
   首页更暗一档（`.shell`=--ed-bg、左栏=--ed-tree、状态线=--ed-head），
   区分「看」与「写」两个空间。React 侧一直用首页那套底色，所以进了工作区
   感觉没换地方。现在深浅两档都补齐，取值与设计稿逐字一致。

配套改动：

- `scripts/check-contrast.py` 的 token 解析改为**按选择器合并同名块**。
  原先只取第一个 `:root{...}`，而纸面从「两主题共用一组」拆成「各一组」
  之后，只取第一个会整组漏掉 `--sheet-*`——脚本会绿，但它根本没检查那些值。
- 深纸上 `--sheet-down` 从 #ef838f 提到 #f28f9a：diff 的两层叠底
  （warn-soft 上再叠 down-soft）实算 4.48:1，差 0.02 不过 AA。
  **这一处是脚本抓出来的**，不是肉眼看出来的——改纸面色必须重跑它。

排障记录：**「工作区一片空白」是专注模式，不是渲染失败。** localStorage 里
`novel-os.layout.v2` 的 `focusMode: true` 会把左栏与右坞全隐藏，屏幕上只剩
中间一块。它由 Ctrl+Shift+F 切换，误触后没有明显的回去路径。查的时候用
CDP 读 `document.getElementById('root').firstElementChild.classList`，
看到 `shell is-focus` 就是它。

两个排障记录，都属于「症状吓人、根因无害」：

1. **装完截图白屏 ≠ 应用崩了。** WebView2 新装后首次冷启动要初始化
   profile，比截图脚本等的 12 秒长。用 CDP 一查（`--remote-debugging-port`
   环境变量 `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS`），页面完整渲染、
   零异常。**验安装态 UI 用 CDP，别用屏幕截图**：`Page.captureScreenshot`
   拿的是真实渲染帧，还能顺带读 console 与 localStorage。探针脚本
   `.tmp/cdp-probe.mjs` / `.tmp/cdp-shot.mjs` 可复用。
2. **「颜色不对」= 主题存留，不是色板错。** 本机 localStorage 存过
   `novel-os.theme.v1 = light`，而设计稿是深色优先（默认档已是 dark，
   规格 18.6）。深色档 token 与设计稿 `:root` 逐字相同（四层底色、边线、
   文字、品牌紫、语义色），仅小字色按 WCAG AA 做了最小提亮，每处偏移
   在 tokens.css 注释里带实测对比度。

---

## 五、阶段 9 的待定问题（**已决定，2026-08-24**）

> **结论：不要。** 补丁应用不在 `chapter_versions` 留版本。用户已拍板。
>
> 落地情况与下面那些分析的差异，先看这一段：
>
> - **接受率不需要加字段。** `revision_patches` 建表时就有 `user_decision`
>   （pending / accepted / rejected / partial）、`decided_at`、`accepted_edit_ids`，
>   所以文档里说的「加 `applied_at` 字段」是多余的。
> - **9b 基本已满足。** `user` / `commit` / `import` 三处的 `source` 与
>   `source_detail` 早就在写（`project_service.py:333`、`state_manager.py` 提交处、
>   归档还原处）。文档观察到的真实现象是 `'agent'` 永不出现，而这在「不要」
>   方案下正是设计预期，不是缺陷。
> - **`'agent'` 由测试守住。** CHECK 约束仍允许它（改 CHECK 要重建表），
>   所以闸门是 `tests/test_stats.py::test_production_never_writes_agent_source`，
>   用 AST 查真实传参与 SQL 字面量（搜字符串会误伤解释这个决定的注释）。
> - **审校链路能算，mockup 的黄条已过期。** mockup 写「审核通过率算不出来」，
>   但 `findings` 与 `revision_patches` 都在。实际不给百分制通过率是另一个理由
>   ——规格 17.2：门禁只看 blocker，不用无法校准的总分。给的是「已解决比例」。
> - **9c 不是零后端改动。** 一屏若不给聚合端点，前端要拉四五个接口自己拼，
>   正是 `schemas/dashboard.py` 文件头反对的做法。新增了只读端点
>   `GET /api/projects/{id}/stats`（`stats_router` / `stats_service` / `schemas/stats.py`），
>   不碰任何写入路径。
> - **算不出来的指标带原因下发**（`unavailable[]`），不由前端硬编码：
>   「为什么没有这个数」是用户会问的问题，答案要跟着数据走。
>
> 下面保留原始分析，作为这个决定的依据记录。

### 原始分析

### 现状：三项指标现在一项都算不出来

`chapter_versions` 已有 `source` 字段，CHECK 约束 `('user','agent','commit','import')`，
语义也写在 `state_manager.py:627-630` 的注释里。

**但生产代码从来不写 `'agent'`。** 只有两个调用点：

| 调用点 | source |
|---|---|
| `project_service.py:333` | `user`（手工编辑正文） |
| `state_manager.py:1870` | `commit`（提交入库） |

`'agent'` 只出现在测试里。原因：**修订补丁只改 `draft_content`，不写版本**
（`revision_patch_service.py:3` 明写「补丁只修改章节 draft_content，
不调用 StateManager 的 Canon 正文写入口」），而草稿不进版本表。

所以 AI 写的正文最终以 `source='commit'` 落进版本表 ——
**和「用户自己手写完提交」的记录长得一样**。

### 已有的技术手法

`dashboard_service.py` 已经在用**相邻版本差分**算今日字数：

```sql
LAG(cv.word_count) OVER (PARTITION BY cv.chapter_id ORDER BY cv.version_number)
```

所以不需要加快照表。`dashboard_service.py:16-18` 解释了为什么不加：
「那需要每天存一份快照，而我们没有这张表，硬加一张会变成需要定时任务维护的状态」。
同样的理由适用于这里。

### 要用户决定的问题

**补丁应用（AI 改写被用户接受）要不要在 `chapter_versions` 里留一版？**

| 选项 | 得到 | 代价 |
|---|---|---|
| **要** | 精确追溯每次 AI 改写，字数归属准 | 版本表变密（一章可能十几版）；与「草稿不是事实」有张力 —— 草稿中间态本来刻意不留正式版本；「回退到 v2」的含义会变模糊 |
| **不要** | 版本表语义干净，只记「落到正文的时点」 | AI 改写贡献无法与手工编辑区分；接受率只能从 `revision_patches` 算（加 `applied_at` 字段），字数归属算不出来 |

**撰写者倾向「不要」**，接受率从补丁表算。理由：版本表现在的语义是「正文的历史」，
往里塞草稿中间态会让「回退到 v2」变模糊 —— 用户以为回到某个正文版本，
实际回到某次改写的中途。字数归属这个指标的价值，不如把版本表语义保持清楚重要。

**但这条用户比撰写者清楚，因为取决于他想看什么数。**

### 不依赖这个决定、现在就能做的（阶段 9c）

零后端改动，全是聚合查询：

| 指标 | 数据源 |
|---|---|
| Findings 数量、按严重度分布 | `findings` 表 |
| 修复次数、修订轮次 | `revision_round` |
| Token、每章成本、调用次数 | `agent_runs`（`input_tokens` / `output_tokens` / `cached_tokens` / `cost` / `latency_ms`） |
| 总字数、章节完成率、日产出 | `dashboard_service` 已在算 |

**注意**：`agent_runs` 里数据都有，但**没有任何按 agent 聚合的查询** ——
`repositories.py` 与 `dashboard_service.py` 里都没有。要新写 SQL 与 API，
排期按新功能算，不是读现成字段。

### 一个必须写进 UI 文案的口径

`dashboard_service.py:20-22`：

> 草稿不进 `chapter_versions`。所以这个数字的含义是「今天真正落到正文的字数」，
> 与「今天在编辑器里敲了多少」不同。**UI 文案必须说清楚是前者。**

这条对阶段 9 同样成立。「AI 生成字数」的准确含义是「AI 产出且落到正式版本的字数」，
不含当场被否掉的。**这个口径要写在界面上**，否则用户会拿它跟别的工具比然后觉得不对。

### 未来该埋的完整链路（用户提出，供 9d 之后参考）

- 写作链路：AI 生成字数 · 用户修改字数 · AI 接受率 · 重生成次数
- 审核链路：Findings 数量 · 修复次数 · 通过率 · 平均审核次数
- 成本：Token · 模型调用次数 · 每章成本

---

## 六、mockup 里对应各屏的锚点

新会话要找 mockup 里某屏的设计时，用这些 id：

| 屏 | mockup id | React 现状 |
|---|---|---|
| 驾驶舱 | `#placeHome` | `HomeDashboard.tsx` |
| 工作台三栏 | `#placeWorkspace` | `DesktopShell.tsx` |
| 设定 | `#scrBible` | `BibleOverlay.tsx` 50 行 |
| 模型配置 | `#scrModels` | `ModelSettingsPanel.tsx` 716 行 |
| Agent 中心 | `#scrAgents` | **pending** |
| 知识库 | `#scrKnowledge` | `KnowledgePanel.tsx` 302 行 |
| 数据统计 | `#scrStats` | **pending** |
| 设置 | `#scrSet` | `GeneralSettingsPanel.tsx` 已接 |
| 控制台 | `#scrConsole` | `ConsoleOverlay.tsx` 98 行 |
| 上下文报告 | `#scrContext` | `ContextReport.tsx` 201 行 |
| 修订记录 | `#scrPatches` | `Phase8Workspace.tsx` 187 行 |
| 文风档案 | `#scrStyle` | 同上（分派） |
| 写作手法 | `#scrCraft` | 同上（分派） |
| Prompt 编辑器 | `#scrPrompts` | `PromptsWorkspace.tsx` 92 行 |
| 导出与还原点 | `#scrArchive` | `ArchivePanel.tsx` 284 行 |
| 冷启动 | `#scrColdstart` | 无 |
| Canon 确认 | `#ovCanon` | `CanonConfirmPanel.tsx` 133 行 |
| 生成向导 | `#ovWizard` | `ChapterWizard.tsx` 385 行 |
| 云端授权 | `#ovCloud` | `useCloudTransmissionConsent` 有 hook 无 UI |
| 检索测试 | `#ovKbTest` | 无 |
| 导入资料 | `#ovKbImport` | 在 `KnowledgePanel` 内 |
| 添加嵌入模型 | `#ovEmbAdd` | 无 |

右坞五态（mockup `.dock-pane`）：assistant · inspector · editorial · context · log。
React 现在四态（`DockMode`：assistant / review / editorial / log），
需要把 `review` 更名 `inspector` 并新增 `context`。

---

## 七、mockup 实施时会踩的三个坑（都已踩过一次）

### 7.1 `<button>` 里不能套 `<button>`

HTML 解析器遇内层 button 会**自动闭合外层**，后续闭合标签全部错位。
症状是「点了没反应」，而源码标签数是配平的 —— 静态检查看不出来。

只有真跑浏览器才暴露。mockup 里的折叠头与段控件因此做成兄弟而非嵌套。

### 7.2 `:where()` 不提权

它的特异性是 0，不能用来压过组件规则。要提权用重复选择器
（`[data-st][data-st][data-st]`）。

### 7.3 内联 `display` 压过一切

带状态标记的元素不能同时有内联 `style="display:..."`。

---

## 八、验证 mockup 的方法（新会话可复用）

mockup 是静态页，用无头浏览器实测比读代码可靠。已装 Edge：

```bash
"/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe" \
  --headless=new --disable-gpu --window-size=1600,1000 \
  --virtual-time-budget=4000 --dump-dom "file:///路径/probe.html"
```

做法：复制一份 mockup，在 `</body>` 前注入一段脚本，把测量结果写进
`document.title`，然后 grep 出来。用它验证过：五状态零处不符、14 屏定位正确、
折叠区独立性、嵌套 button 导致的树错位。

前端组件测试可用 jsdom（`frontend/node_modules` 里有），但**它不做布局** ——
`getComputedStyle` 的 display 可读，位置与尺寸不可信。

---

## 九、给新会话的开场建议

1. 读本文件 + `docs/ui-redesign-mapping.md`
2. 跑第一节那六项确认基线仍好
3. 打开 mockup 看目标形态
4. 从阶段 0 开始，或用户指定的阶段
5. 每阶段结束跑验证并停下来汇报

**不要**：重写已有组件 · 改后端契约 · 加库表（除阶段 9 且用户已定）·
硬编码模型名或 Agent 数量 · 编造没有数据源的指标。

