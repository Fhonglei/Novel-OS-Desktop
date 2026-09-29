# Phase 10 · W32 报告：三栏工作台、主题与前端测试基线

> **范围声明**：W32 完成桌面 UI 骨架、主题、三栏工作台、Phase 8/9 面板迁移与前端测试基座；未宣布 Phase 10 完成。按当时记录，未启动前端 dev server、Tauri 或 sidecar，未访问 `D:\Novel-OS-Desktop-Data\novel_os.db`，未调用真实业务 API、LLM Provider 或模型。

## 1. W32 文件表（当前磁盘行数）

| 路径 | 新增或修改 | 最终行数 | 作用 |
|---|---|---:|---|
| `frontend/package.json` | 修改 | 37 | 测试脚本与精确版本测试依赖。 |
| `frontend/package-lock.json` | 修改 | lockfile | npm 依赖锁定。 |
| `frontend/vite.config.ts` | 修改 | 49 | Vitest jsdom 配置与 `@ -> src` alias；server 固定配置未改。 |
| `frontend/src/app/App.tsx` | 修改 | 46 | 项目/章节、布局、主题、操作、readiness 与设置状态组装。 |
| `frontend/src/styles/global.css` | 修改 | 229 | 深浅主题、三栏、控制台、Phase 8/9 与 W33 设置样式。 |
| `frontend/src/services/phase8Client.ts` | 修改 | 47 | Phase 8 请求与 AbortSignal 透传。 |
| `frontend/src/components/CanonConfirmPanel.tsx` | 修改 | 133 | Canon 冲突项默认不勾选。 |
| `frontend/src/types/layout.ts` | 新增 | 30 | 布局偏好与栏宽约束。 |
| `frontend/src/types/ui.ts` | 新增 | 50 | 主题、工作区、统一操作与控制台类型。 |
| `frontend/src/hooks/usePersistentLayout.ts` | 新增 | 141 | localStorage 布局持久化、容错、clamp、折叠。 |
| `frontend/src/hooks/useTheme.ts` | 新增 | 50 | 默认深色、主题切换与持久化。 |
| `frontend/src/hooks/useOperation.ts` | 新增 | 164 | 操作进度、取消、错误与控制台日志。 |
| `frontend/src/components/PaneDivider.tsx` | 新增 | 83 | Pointer 拖拽与键盘调宽 separator。 |
| `frontend/src/components/PlaceholderRegion.tsx` | 新增 | 23 | 诚实标注后续轮次的占位区。 |
| `frontend/src/layouts/TopBar.tsx` | 新增后续修改 | 70 | 项目/卷章、连接、模型状态、任务、主题和设置。 |
| `frontend/src/layouts/LeftSidebar.tsx` | 新增 | 55 | 小说浏览器分类导航结构。 |
| `frontend/src/layouts/RightInspector.tsx` | 新增 | 41 | AI 编辑部区域与 Canon 跳转入口。 |
| `frontend/src/layouts/BottomConsole.tsx` | 新增 | 81 | 日志、任务、token、错误与取消承载。 |
| `frontend/src/layouts/CenterWorkspace.tsx` | 新增后续修改 | 40 | 中栏 tab 与 Phase 8/9、W33/W35 入口。 |
| `frontend/src/layouts/DesktopShell.tsx` | 新增后续修改 | 78 | 顶栏、三栏与底部控制台 Grid 外壳。 |
| `frontend/src/features/phase8/Phase8Workspace.tsx` | 新增后续修改 | 160 | CraftReference、StyleProfile、RevisionPatch 面板。 |
| `frontend/src/features/phase9/CanonConfirmPanel.tsx` | 新增 | 1 | 指向既有 Canon 面板的 feature re-export。 |
| `frontend/src/features/phase8/Phase8Workspace.test.tsx` | 新增 | 目前磁盘行数见 W34 复核 | W33 补丁新增的 readiness/云端同意门禁测试。 |
| `frontend/src/features/phase8/Phase8Workspace.test.tsx` | 新增 | 目前磁盘行数见 W34 复核 | W33 补丁新增的 readiness/云端同意门禁测试。 |
| `frontend/src/test/setup.ts` | 新增 | 12 | cleanup、mock 与 localStorage 清理。 |
| `frontend/src/test/smoke.test.tsx` | 新增 | 13 | jsdom 最小渲染冒烟。 |
| `frontend/src/hooks/usePersistentLayout.test.ts` | 新增 | 56 | 布局容错、恢复与键盘步长。 |
| `frontend/src/hooks/useTheme.test.ts` | 新增 | 25 | 默认主题、切换与恢复。 |
| `frontend/src/hooks/useOperation.test.ts` | 新增 | 37 | AbortSignal 与取消语义。 |
| `frontend/src/components/PaneDivider.test.tsx` | 新增 | 30 | separator 键盘和 Pointer 事件。 |
| `frontend/src/components/CanonConfirmPanel.test.tsx` | 新增 | 81 | 冲突项默认未选、不可选、全选过滤。 |
| `frontend/src/layouts/DesktopShell.test.tsx` | 新增后续修改 | 56 | 三栏、控制台、折叠与 Canon 跳转。 |

## 2. 18.6 视觉要求逐项对照

| 18.6 条目 | W32 状态 | 实现与证据 |
|---|---|---|
| 默认深色 + 浅色切换 | 完成 | `useTheme` 默认 dark，根节点 `data-theme` 与 `novel-os.theme.v1` 持久化；CSS token 有完整浅色覆盖。 |
| 圆角不超过 8px、无营销大标题、信息密度优先 | 完成 | 仅使用 4/6/8px 圆角 token；工具栏、树与工作台保持密集布局。 |
| 1366×768、1920×1080、2K 与高 DPI | 完成（CSS 策略） | CSS Grid、栏宽 clamp、弹性中栏与窄窗 fallback；未启动 dev server 截图。 |
| 正文字体、字号、行距、单页宽度可调 | 预留，W35 | `--prose-*` token 已预留；未实现正文编辑器或设置 UI。 |
| 耗时操作有进度、可取消、错误提示 | 完成公共外壳 | `useOperation`、BottomConsole、AbortSignal 透传；W34 复用。 |
| 键盘可达、焦点可见与基本无障碍 | 完成骨架层 | 原生 button、`aria-*`、`role=separator`、统一 `:focus-visible`。 |

## 3. W32 精确测试依赖

四个新增依赖均为精确版本，均无 `^` 或 `~`：

| 包 | 精确版本 |
|---|---:|
| `vitest` | `4.1.10` |
| `jsdom` | `30.0.1` |
| `@testing-library/react` | `16.3.2` |
| `@testing-library/user-event` | `14.6.4` |

## 4. W32 占位归属

| 区域 | 当前表现 | 归属 |
|---|---|---|
| AI Studio | 中栏入口与诚实占位，不渲染模拟对话。 | W33（后续 `/api/chat` 接入） |
| 小说浏览器数据 | 左栏展示真实分类结构，不伪造实体数据。 | 后续 API 接入 |
| AI 编辑部、后台任务 | 结构与空状态已留出，不伪造审校结果或任务。 | 后续轮次 |
| 章节生成向导、流式生成、候选、diff | 未实现，仅公共操作外壳可复用。 | W34 |
| token 用量 | 控制台空状态，未伪造用量。 | W34 |
| 章节编辑器、正文显示设置 | 仅预留 CSS token。 | W35 |
| 模型状态、Provider、槽位、密钥设置 | W33 已接入，原 W32 占位已替换。 | W33 |

## 5. W32 验收记录与演进

W32 当时记录的前端验收输出：

```text
npm test -- --reporter=verbose
Test Files  7 passed (7)
Tests       15 passed (15)
```

随后测试演进记录：`15 passed` → 修复后 `19 passed` → 删除 DesktopShell 两段重复测试后 `17 passed`。这些是当时轮次记录；本报告未留存每一步的完整原始终端输出，故不补造耗时或文件清单。

W32 当时记录的前端命令：

```text
npm run typecheck
> tsc --noEmit
# exit 0

npm run build
> tsc --noEmit && vite build
vite v8.2.1 building client environment for production...
✓ 39 modules transformed.
✓ built in 117ms
```

W32 后端串行回归记录：

```text
.venv\Scripts\python.exe -m pytest -q
rootdir: D:\Novel-OS-Desktop\backend
configfile: pytest.ini
collected 2230 items
=============== 2230 passed, 166 warnings in 118.40s (0:01:58) ================
```

本补丁未改后端，未重跑 pytest。

---

# Phase 10 · W33 报告：模型设置、密钥边界与云端传输告知

> **范围声明**：本轮只修改前端与本报告；未修改任何后端文件、迁移或 Vite server 配置。未访问 `D:\Novel-OS-Desktop-Data\novel_os.db`，未启动 sidecar、Tauri 或 dev server，未使用真实 API Key、Provider、模型或网络请求。`POST /api/providers/{id}/test` 的按钮已实现，但本轮没有实际调用。

## 1. 文件表

| 路径 | 新增或修改 | 最终行数 | 作用 |
|---|---|---:|---|
| `frontend/src/types/models.ts` | 新增 | 159 | 严格映射模型配置 API 契约；ProviderView 不含明文 Key。 |
| `frontend/src/services/modelsClient.ts` | 新增 | 92 | 全部模型端点经 `callSidecar` 调用。 |
| `frontend/src/hooks/useReadiness.ts` | 新增 | 33 | 读取与刷新 `/api/readiness`，不推断默认模型。 |
| `frontend/src/hooks/useCloudTransmissionConsent.ts` | 新增 | 35 | 版本化的本地云端传输同意状态。 |
| `frontend/src/features/settings/ModelSettingsPanel.tsx` | 新增 | 205 | Provider、9 槽位、Agent 覆盖、Readiness 与同意撤回面板。 |
| `frontend/src/app/App.tsx` | 修改 | 46 | 组装 readiness、设置开关与同意状态。 |
| `frontend/src/layouts/{DesktopShell,TopBar,CenterWorkspace}.tsx` | 修改 | 78 / 70 / 40 | 顶栏模型芯片、设置入口与门禁状态下发。 |
| `frontend/src/features/phase8/Phase8Workspace.tsx` | 修改 | 160 | StyleProfile 蒸馏接入槽位与云端传输同意门禁。 |
| `frontend/src/styles/global.css` | 修改 | 229 | 设置 panel、密集列表、状态与焦点样式。 |
| `frontend/src/features/settings/ModelSettingsPanel.test.tsx` | 新增 | 58 | 密钥展示/清空、未实现 Provider、同意控件与连接测试 mock。 |
| `frontend/src/hooks/{useReadiness,useCloudTransmissionConsent}.test.ts` | 新增 | 28 / 17 | Readiness 失败不伪装就绪、同意持久化与撤回。 |
| `frontend/src/layouts/DesktopShell.test.tsx` | 修改 | 56 | 删除两段逐字重复折叠测试。 |
| `docs/phase-10-report.md` | 修改 | 本文件 | 恢复 W32、修复乱码并追加 W33 报告。 |

## 2. 18.5 三段结构对照

1. **Provider 管理**：`ModelSettingsPanel` 显示名称、类型、Base URL、`has_api_key`/尾四位、模型数量和最近测试；提供添加、编辑、二次确认删除、显式连接测试和模型添加。`local`、`custom` 会显示“尚未实现适配器”并阻止保存。
2. **9 个能力槽位**：以规格顺序完整列出。7 个必需槽位未绑定高亮 `<未绑定>`；`ai_style_detection`/`embedding` 标记可留空。AI 味检测留空时明确说明“降级为规则层 + 统计层，模型层未启用”，不是静默跳过。
3. **Agent 级覆盖**：按 `agent_group` 分组，显示 agent、槽位、当前解析模型及 `resolved_by`；后端解析错误按中文原因展示。清空覆盖发送 `model_config_id: null`，回落能力槽位。

## 3. Phase 10 完成标准 152 行硬规则

- `useReadiness` 读取后端的 `unbound_required_slots`，不会写任何内置模型或默认模型逻辑。
- `TopBar` 以“模型未就绪 · 未绑定 N 个必需槽位”展示状态；title 显示 blocked feature/读取错误。
- `Phase8Workspace` 的 StyleProfile 蒸馏在 `setting_structuring` 未绑定时 disabled，提示原文为“需要先绑定 setting_structuring 槽位”，并给出“打开模型设置”入口；未同意传输时提示“请先在设置中同意云端传输告知”。
- 不存在任何 fallback/default model 分支；前端仅使用后端返回的模型名称和解析结果。

## 4. 19.1 密钥边界证据

明文 Key 生命周期为：Provider 表单的局部 `providerForm.apiKey` → `createProvider`/`updateProvider` 的一次性 JSON 请求体 → `finally` 中立即将组件 state 清空。它不进入 ProviderView、models types、localStorage、URL、console 或报告。后端响应仅消费 `has_api_key` 和 `api_key_last4`。

测试 `ModelSettingsPanel.test.tsx`：提交后断言 API Key input 变空，并枚举 `localStorage` 断言不包含测试明文；Provider 展示测试断言 DOM 仅有尾四位且不含明文。

## 5. 19.4 云端传输告知

告知原文：**“调用云端模型时，正文/设定内容会发送给该 Provider 服务商；本地数据不会上传到我方任何服务器。”**

存储键：`novel-os.cloud-transmission-consent.v1`。仅存 `true`/`false`；未同意时 StyleProfile 蒸馏 disabled，同意后可用，设置面板可撤回，撤回后再次阻断。

## 6. 连接测试边界

连接测试按钮及 `ConnectionTestResult` 成功/失败、延迟、HTTP 状态、请求地址展示已实现。它不会在面板加载、刷新、构建或普通交互中自动调用。测试 mock `testProvider`，并断言首次渲染没有调用它；本轮未实际调用一次端点，因此未产生真实上游请求。

## 7. 遗留清理

- `DesktopShell.test.tsx` 原 90–108 行与前面两个折叠布局测试逐字重复；已删除重复副本，保留一组左右折叠结构断言。
- W32 报告中的乱码字符已修正。

## 8. 验收命令原始输出

```text
npm test
Test Files  10 passed (10)
Tests  24 passed (24)
```

```text
npm run typecheck
> tsc --noEmit
```

```text
npm run build
> tsc --noEmit && vite build
vite v8.2.1 building client environment for production...
✓ 43 modules transformed.
✓ built in 115ms
```

后端本轮未改动，因此未运行 pytest。

## 9. W34 待办

1. 实现章节生成七步向导与流式进度，并把所有正文发送操作接入相同的 readiness 与云端同意门禁。
2. 接入 AI Studio 的真实 `/api/chat` 交互、Action Cards 与来源展示，严禁未绑定时回退模型。
3. 接通后台任务、AI 编辑部真实审校结果，并区分 unavailable/skipped/failed 与 completed/passed。

## W33 补丁

### 任务 1：恢复 W32 报告证据

`docs/phase-10-report.md` 已从仅含 W33 的 88 行内容恢复为 W32 在前、W33 在后的连续报告。W32 文件表的行数全部以本补丁执行时的当前磁盘 `wc -l` 重新统计；W32 当时的测试演进与后端回归只引用已留存记录。未留存的逐次完整终端输出没有编造。

### 任务 2：乱码清零

- `frontend/src/features/settings/ModelSettingsPanel.tsx`：最近测试的用户文案由替换字符修正为“从未测试”。
- 本报告：标题“19.1 密钥边界证据”已修复；历史乱码描述改为“W32 报告中的乱码字符已修正”。
- 已执行 `grep -rn $'\357\277\275' frontend/src docs/`，输出为空，见本补丁验收记录。

### 任务 3：补齐置灰与同意门禁测试

新增 `frontend/src/features/phase8/Phase8Workspace.test.tsx`，mock `phase8Client`，覆盖：

1. 已同意但 `setting_structuring` 未绑定：蒸馏按钮 disabled，显示“需要先绑定 setting_structuring 槽位”及“打开模型设置”。
2. 槽位已绑定但未同意：按钮 disabled，显示“请先在设置中同意云端传输告知”。
3. 槽位已绑定、已同意且样章非空：按钮 enabled。
4. 从已同意重新渲染为未同意：按钮重新 disabled。

测试同时在每种 disabled 路径点击按钮并断言 `distillStyleProfile` 未调用，证明禁用不是纯样式、没有静默失败通道。测试不使用 `getBoundingClientRect`。

### 任务 4：W33 行数复核

`DesktopShell.test.tsx` 由错误记录的 43 行更正为当前磁盘的 56 行；W33 文件表中其他列出的文件也在本补丁前重新用 `wc -l` 核对。

### W33 补丁验收原始输出

```text
npm test
Test Files  11 passed (11)
Tests  28 passed (28)
```

```text
npm run typecheck
> tsc --noEmit
```

```text
npm run build
> tsc --noEmit && vite build
vite v8.2.1 building client environment for production...
✓ 43 modules transformed.
✓ built in 120ms
```

```text
grep -rn $'\357\277\275' frontend/src docs/
# 无输出
```

本补丁未修改后端，因此未运行 pytest；未启动 sidecar、Tauri 或 dev server，未调用连接测试端点、真实 Provider 或任何真实网络请求。

## W34：Phase 10 收尾补丁（2026-08-17）

### 1. 实际文件清单（当前磁盘 `wc -l` 等价实测）

| 路径 | 行数 | 本轮作用 |
|---|---:|---|
| `backend/api/prompts_router.py` | 163 | Prompt 列表、版本读取、新版本创建、当前版本切换；只访问 prompts 文件。 |
| `backend/tests/test_prompts_router.py` | 83 | 覆盖覆盖拒绝、缺小节、Provider/模型拒绝、JSON 花括号、真实 Prompt 全量校验、无 meta 目录跳过、路径穿越。 |
| `frontend/src/services/sseClient.ts` | 59 | 共享 fetch + ReadableStream SSE 解析，支持 heartbeat、分帧和未知事件忽略。 |
| `frontend/src/services/chatClient.ts` | 30 | AI Studio 端点客户端。 |
| `frontend/src/services/wizardClient.ts` | 15 | 章节与 Job 端点客户端。 |
| `frontend/src/features/studio/StudioWorkspace.tsx` | 133 | 双模式独立 session、消息流、SSE data/card 渲染、clarification、Action Card 确认顺序、真实引用载荷。 |
| `frontend/src/features/studio/StudioWorkspace.test.tsx` | 31 | Action Card 未确认不可执行、local/非 local 云端同意分支。 |
| `frontend/src/features/wizard/ChapterWizard.tsx` | 82 | 七步逐步前进/已完成步骤回退、Job 产物、Findings、候选和取消确认语义。 |
| `frontend/src/features/wizard/ChapterWizard.test.tsx` | 61 | 不能跳步生成、readiness 置灰、取消未确认时不显示已取消。 |
| `frontend/src/hooks/useProsePreferences.ts` | 48 | `novel-os.prose.v1` 偏好解析与写入钳制。 |
| `frontend/src/hooks/useProsePreferences.test.tsx` | 16 | 越界解析与输入钳制。 |
| `frontend/src/features/editor/ProseEditor.tsx` | 6 | 四项正文排版控件和 CSS 变量绑定。 |
| `frontend/src/features/prompts/PromptsWorkspace.tsx` | 92 | Prompt 版本只读/编辑/新版本号/切换界面，错误 detail 原文展示。 |
| `frontend/src/styles/global.css` | 248 | Studio、向导、正文编辑器及 `--prose-*` 消费样式。 |

### 2. Phase 10 完成标准逐条对照

- 18.1 三栏工作台：已有 W32/W33 实现，本轮未重做。
- 18.2 AI Studio：已接入双模式独立 session、三类消息、clarification 系统行、来源缺失诚实提示、Action Card confirm/reject/execute 顺序、引用载荷和本地导出。
- 18.3 七步向导：已实现逐步前进、已完成步骤回退、Blueprint/Job/Findings/Candidates 端点调用；最后一步挂载已有 CanonConfirmPanel，步骤 7 之前没有 Canon 提交调用。
- 18.5 模型设置：沿用 W33 实现；本轮补充 local provider 不强制云端传输同意的判定函数和测试。
- 18.6 视觉要求：排版四项设置已消费 `--prose-font`、`--prose-font-size`、`--prose-line-height`、`--prose-page-width`；新增 UI 使用 CSS 变量且未新增 TS/TSX 十六进制颜色。
- Prompt 编辑器：后端文件版本 API 和前端初版已接通；覆盖拒绝、五小节、模型/Provider 禁止、变量格式、路径校验均有测试。
- 明文密钥边界：本轮未改变 W33 的密钥边界；新增客户端不持有明文密钥。
- 云端传输告知：非 local provider 仍需要同意；local provider 不强制同意。已测试两个分支。

### 3. 本轮置灰并注明“后端暂无此能力”的清单

1. 向导步骤 4“精写”：`GenerateChapterRequest` 没有模式字段，因此不向请求体伪造字段。
2. 向导步骤 4 候选数量编辑：后端请求没有候选数量字段；界面只读展示，修改能力留待设置端点。
3. AI Studio“本轮临时切换”：`MessageSendRequest` 只有 `content` 与 `tags`，没有本轮模型覆盖字段。
4. AI Studio 引用选区：没有选区来源时置灰并说明；有选区时写入真实 `selection:start-end` 标识。

### 4. 测试与验收原始输出

A1/A3 后端重点测试：

```text
rootdir: D:\Novel-OS-Desktop\backend
configfile: pytest.ini
collected 44 items
======================= 44 passed, 2 warnings in 12.27s ========================
```

前端：

```text
> novel-os-desktop@0.1.0 test
> vitest run

Test Files  15 passed (15)
Tests  37 passed (37)
```

```text
> novel-os-desktop@0.1.0 typecheck
> tsc --noEmit
```

```text
> novel-os-desktop@0.1.0 build
> tsc --noEmit && vite build

vite v8.2.1 building client environment for production...
✓ 52 modules transformed.
✓ built in 554ms
```

后端串行全量（正确工作目录 `D:\Novel-OS-Desktop\backend`）：

```text
rootdir: D:\Novel-OS-Desktop\backend
configfile: pytest.ini
testpaths: tests
collected 2247 items
=============== 2247 passed, 166 warnings in 124.87s (0:02:04) ================
```

替换字符源码审计（排除 `.venv` 第三方依赖）：

```text
replacement-exit=1
```

表示无匹配输出。前端 TS/TSX 十六进制颜色审计：无匹配。`localStorage.setItem` 实测仅出现在 `usePersistentLayout`、`useTheme`、`useCloudTransmissionConsent`、`useProsePreferences` 四处。

真实 Prompt 目录手工 GET（直接挂载真实 `backend/prompts/`，使用内存 FastAPI TestClient，不启动 sidecar、不访问用户数据库）：

```text
status= 200
count= 15
first= {'agent_id': 'ai_style_detector', 'current_version': 'v1'}
```

### 5. 未完成或仍属初版的内容

- 章节向导步骤 3 对 Job 产物采用真实 Job JSON 展示；后端当前没有专门的节奏计划/伏笔计划 DTO，因此没有伪造字段。更细的专用展示留待后端产物契约明确后补齐。
- Prompt 编辑器的“两个版本输出差异”没有实现；当前只实现模板文本编辑/差异基础，界面明确说明模型输出差异需实跑模型，留待后续阶段。
- 右侧 AI 编辑部其余 Findings、三视角审校、故事健康报告等区块仍是 W34 诚实占位，未伪造后端没有返回的数据。
- 本轮未启动 sidecar/Tauri/dev server，未调用真实 Provider、模型或网络；因此没有真实模型输出验收记录。

### W34c 收尾（2026-08-17）

最终验收：前端 15 个测试文件/37 个测试通过，typecheck 通过，生产构建通过；后端全量 2247 通过、166 warnings。真实 Prompt 目录 GET `/api/prompts` 返回 200、count=15。

- 删除重复 W34 报告块和重复 CSS 样式块；替换字符扫描覆盖 `docs`、`frontend/src`、`backend/api` 与 `backend/tests`，无匹配。
- Prompt 编辑器现在基于现有最大 `vN` 预填下一个版本号；保存使用新版本号，非法格式在前端禁用，后端 `detail` 原文会显示在界面。
- AI Studio 流式 `data` 增量写入 assistant 消息，`card` 帧合并为同一消息的操作卡；`error` 帧显示错误而不静默。确认后才能执行卡的约束保持不变。
- Prompt 内容校验扩展为拒绝明确的 Gemini、Qwen、GLM、Llama、Kimi、Doubao、Ernie 型号标识；真实 15 份 Prompt 仍通过校验。
- 现有 App 没有向 Studio 提供当前会话的 `provider_type` 数据，仍传递 `null` 并采用「要求云端传输同意」的保守行为；因此运行时 local 分支尚不可达，未伪造数据字段。
- W34c 文件行数实测：`PromptsWorkspace.tsx` 92、`PromptsWorkspace.test.tsx` 32、`StudioWorkspace.tsx` 133、`prompts_router.py` 163、`test_prompts_router.py` 83、`global.css` 248。
- `frontend/src/types/sidecar.ts` 的 `ApiErrorBody` 增加可选 `detail`，`callSidecar` 因此能把 FastAPI `HTTPException` 的中文 detail 原样透出（Prompt 409/400 依赖该字段）。

### W34d 最终收口（2026-08-17）

#### 1. 实际 SSE 契约（来自 `backend/api/chat_router.py` 285-329 行，不是前端推测）

| event | data JSON | 说明 |
|---|---|---|
| `data` | `{"type":"content","text":"..."}` | 取最后一条 assistant 消息，按空格切片 fake 分段推送，每段间隔 50ms。 |
| `card` | `{"card":{...}}` | 逐条推送 `repo.list_cards(last_msg["message_id"])` 的操作卡原始行。 |
| `done` | `{"message_id":"..."}` | 终止事件。 |
| `error` | `{"error":"..."}` | 生成器异常时推送，内容是异常字符串。 |

补充事实：该 chat SSE **不发送 heartbeat**；`: heartbeat` 只存在于 `backend/services/sse_bridge.py` 的 Job 流。因此前端的 heartbeat/注释处理属于 SSE 协议级容错，不是 chat 契约要求。契约本身仍是 Phase 5 的 fake 分段实现，不是真实模型流式；本轮未启动真实 Provider，因此没有真实模型流式验收。

#### 2. SSE 组件测试覆盖与断言（`frontend/src/features/studio/StudioWorkspace.test.tsx`）

测试 mock `chatClient`，`streamMessages` 返回真实 `Response` + 手工 `ReadableStream`，UTF-8 文本分多次 `enqueue`，并让第二帧的 JSON 跨 chunk 边界断开，覆盖分块读取。全部断言走 UI 行为，未 spy `consumeSse`：

1. 文本流：两帧 `{"type":"content","text":...}` 后断言界面出现拼接结果“第一段”；断言只存在 `assistant` 消息，`user`/`system` 未被写入。
2. `done` 收口：`done` 之后的额外 `data` 帧不再追加，断言“不应出现”不在 DOM。实现侧新增 `streamDone` 标志实现该收口。
3. 操作卡：真实 `{"card":{card_type,title,note,request_id}}` 帧后断言卡标题“保存方案”与内容“等待确认”渲染；“执行”按钮 disabled，点击后断言 `executeAction` 未被调用（confirm→execute 门禁未变）。
4. 错误：`{"error":"流式服务发生错误"}` 后断言用户可见该中文错误，且不出现“操作已执行。”。实现侧把 error 帧按真实字段解包为 `payload.error`，此前直接显示原始 JSON。
5. 无效帧：`: heartbeat` 注释、非 JSON `data` 帧、未知 `future` 事件混合推送，不抛 React 错误；非 JSON 帧显示既有中文提示“AI Studio 收到无法解析的流式数据。”，未知事件被忽略且不伪造成功内容。

#### 3. provider_type 真实数据来源与传递路径

数据源是既有只读接口，未新增 endpoint、未新增迁移、未访问用户数据库：

`GET /api/agents`（`backend/api/models_router.py:429`）→ `ModelResolver.list_agent_status()` → `intent_dispatcher`（`conversation_reasoning` 槽位，AI Studio 意图链路使用的 Agent）的 `resolution.resolved_model.provider_type`（`backend/models/resolver.py:288-303` 已把 Provider 摊平进解析结果）。

前端路径：`frontend/src/hooks/useStudioProviderType.ts` 复用 `modelsClient.listAgents()` → `App.tsx` → `DesktopShell` → `CenterWorkspace` → `StudioWorkspace`。

保守语义：只接受 6 个已知 `ProviderType` 字面量；未绑定（`resolution` 为 null）、Agent 不存在、字段非法、请求失败都返回 `null` 并给出中文原因，刷新失败时先清空旧值避免陈旧 `local`。不按 display name 或模型名猜测 Provider，不把未知强转 `local`，AI Studio 不持有任何 API Key。

接线级 UI 测试（`frontend/src/app/App.test.tsx`，渲染真实 `App → DesktopShell → CenterWorkspace → StudioWorkspace`，只 mock hook 与网络客户端，不替换 Studio 组件）：

- `local` + 未同意：发送按钮可用。
- `anthropic` / `openai` / `custom` + 未同意：发送 disabled，显示“请先在设置中同意云端传输告知。”。
- provider 为 `null`（未绑定或读取失败）：发送仍 disabled，未被当作 local。

`frontend/src/hooks/useStudioProviderType.test.ts` 另测真实读取路径：`local`/`anthropic`/`openai` 三种解析结果、未绑定返回 null、读取失败清空旧值。`StudioWorkspace.test.tsx` 也保留组件级三分支门禁断言，并验证 disabled 时 `sendMessage` 未被调用。

#### 4. 本轮新增/修改文件行数（实测）

| 路径 | 行数 | 状态 |
|---|---:|---|
| `frontend/src/hooks/useStudioProviderType.ts` | 48 | 新增 |
| `frontend/src/hooks/useStudioProviderType.test.ts` | 42 | 新增 |
| `frontend/src/app/App.test.tsx` | 75 | 新增 |
| `frontend/src/app/App.tsx` | 50 | 修改（接入 hook，`studioProviderType` 不再是 null） |
| `frontend/src/features/studio/StudioWorkspace.tsx` | 143 | 修改（error 帧字段解包、done 收口） |
| `frontend/src/features/studio/StudioWorkspace.test.tsx` | 119 | 修改（新增 SSE 与门禁测试） |
| `frontend/src/features/settings/ModelSettingsPanel.tsx` | 208 | 修改（绑定刷新后同步刷新 AI Studio provider） |
| `frontend/src/features/settings/ModelSettingsPanel.test.tsx` | 69 | 修改（覆盖绑定刷新断言） |
| `frontend/src/layouts/DesktopShell.tsx` | 81 | 修改（传递刷新回调） |
| `frontend/src/layouts/DesktopShell.test.tsx` | 65 | 修改（补充刷新回调 fixture） |
| `docs/phase-10-report.md` | 471 | 修改（追加本 W34d 小节） |

后端源码本轮未修改。

#### 5. 本轮验收结果

```text
> novel-os-desktop@0.1.0 test
> vitest run

 Test Files  17 passed (17)
      Tests  54 passed (54)
```

```text
> novel-os-desktop@0.1.0 typecheck
> tsc --noEmit
```

```text
> novel-os-desktop@0.1.0 build
> tsc --noEmit && vite build

vite v8.2.1 building client environment for production...
✓ 53 modules transformed.
✓ built in 130ms
```

```text
rootdir: D:\Novel-OS-Desktop\backend
configfile: pytest.ini
testpaths: tests
collected 2247 items
=============== 2247 passed, 166 warnings in 130.36s (0:02:10) ================
```

审计：替换字符扫描 `docs`、`frontend/src`、`backend/api`、`backend/tests` 均无匹配；`frontend/src` 的 `.ts`/`.tsx` 十六进制颜色无匹配；`localStorage.setItem` 仅出现在 `useCloudTransmissionConsent`、`usePersistentLayout`、`useProsePreferences`、`useTheme` 四处；W34 收尾补丁小节标题在本文件中只出现 1 次（本轮只追加 W34d 小节，未复制该整段）。

#### 6. 边界说明

本轮未启动 sidecar、Tauri 或前端 dev server；未使用真实 API Key、真实 Provider、真实模型或任何真实网络请求（SSE 测试用手工 `ReadableStream` 构造的本地 `Response`，provider 测试 mock `listAgents`）；未访问 `D:\Novel-OS-Desktop-Data\novel_os.db`；未修改迁移 001-011、未新增迁移 013、未改 `003_seed_agents.sql`、未改 `pytest.ini`；后端 pytest 全程串行单实例，未使用 `-n`/xdist。

