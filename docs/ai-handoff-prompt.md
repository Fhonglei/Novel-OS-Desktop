# 给接手 AI 的提示词

把下面整段贴给新的 AI 会话。它假定你已经 `cd` 到 `D:\Novel-OS-Desktop`。

---

## 你接手的项目

Novel-OS-Desktop：本地优先的中文长篇小说 AI 创作工作台。Tauri + React + TypeScript
前端，Python FastAPI sidecar 后端，SQLite 单文件数据库（schema v18）。

**它不是半成品**：177 个后端端点、144 个前端源文件、前端 969 例测试、
后端 3068 例测试全绿，`tauri build` 能出安装包并正常运行。

### 动手前必须先读

1. `CLAUDE.md` —— 项目级约定
2. `docs/mockup-migration.md` —— 设计稿迁移的完整记录，含 7 类「按后端真实
   能力偏离设计稿」的决定与理由
3. `docs/ui-implementation-handoff.md` —— 更早的阶段 0–14 记录（第六节那张表
   已过期，别照它判断进度）
4. `docs/Novel-OS-Desktop-开发规格书.md` —— 规格书，注释里引的章节号都指它

### 环境（每个新 PowerShell 会话都要做）

```powershell
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
```

必须点号引入，它设置 `CARGO_HOME` / `CARGO_TARGET_DIR` 等。**不引入的话
`tauri build` 会报 `cargo metadata: program not found`。**

`dev-env.ps1` **不把 Python 放进 PATH**，所以引入后裸写 `python` 会命中
Windows Store 的占位 stub（退出码 9009，症状是「一行 pytest 输出都没有」）。
可靠写法：

```powershell
& D:\Novel-OS-Desktop\backend\.venv\Scripts\python.exe -m pytest -q
```

后端测试**必须串行**，不要 `pytest -n`——共用 D 盘临时目录与 mock transport 状态。

### 基线（改任何东西之前先跑一遍，确认仍然是这个数）

| 检查 | 命令 | 期望 |
|---|---|---|
| 前端类型 | `npm --prefix frontend run typecheck` | 退出 0 |
| 前端测试 | `npm --prefix frontend test -- --run` | 66 文件 / 969 例 |
| 后端测试 | `& backend\.venv\Scripts\python.exe -m pytest -q` | 3068 passed / 5 skipped |
| 生产构建 | `cd frontend; npm run build` | 退出 0 |
| 对比度 | `& backend\.venv\Scripts\python.exe scripts\check-contrast.py` | 245 色对全达 AA |

**测试数只应增不减。** 掉了就是有守卫被删或被跳过。

已知 flaky：`ModelSettingsPanel.test.tsx` 在全量并发下偶发失败 1 例，
单独跑 47/47 全过。判定方法是先单跑那个文件——**两次都绿就是并发 flaky，
不要去改断言**。`writingChain` / `DesktopShell` 也偶发超时，同样处理。

---

## 当前最该做的事，按优先级

### P0：364 个文件从未提交

唯一的 commit 是「首次提交：Phase 0-4 成果」，其中 312 个是未跟踪的新文件。
十几轮的工作全在工作区里裸着，一次误操作就没了。

**先跑一遍上面五项基线确认状态好，然后分组提交**（前端迁移 / 后端 / 文档 /
脚本分开），提交信息写清每组做了什么。注意 `.gitignore` 已改过，确认
`.build/` `.tmp/` `node_modules/` `*.db` 没被带进去。

**不要 `git add .`**，逐组加。有几个文件可能含敏感内容，提交前扫一遍。

### P1：两项因后端缺数据暂缓的功能

这两项都需要**先改后端**，不是前端能补的：

1. **中栏候选条**（设计稿 `.cand-bar`，方案 A/B/C）。候选来自
   `getCandidates(jobId)`，而 job 只存在于生成向导的流程里，中栏手稿没有
   job 上下文。要做得先让中栏能感知当前生成任务——那是数据流改动。
2. **Agent 工作流时间线**（设计稿画的「总编·拆解目标 9.8s → 剧情策划 12.4s」）。
   后端只有 `/api/jobs/{id}/stream`（SSE 实时推送，断开就没有回放），没有
   历史节点事件端点；`JobView` 里与节点有关的只有 `current_node` 一个字段。
   要做真时间线得先在后端记录节点级起止时间。

**不要编一个假进度条填上去。** 控制台「后台任务」页给了可复用的解法：
保留设计稿的交互形态（chev、点开展开），装真实有用的内容。

### P2：包体积 875 KB 未做代码分割

vite 每次构建都在警告。覆盖层那十几屏是天然的分割点（用户不会同时打开），
`React.lazy` + `Suspense` 是直接的做法。做之前确认 Tauri 的
`file://`／`tauri.localhost` 下动态 import 能正常加载。

---

## 五条硬约束，违反了不会立刻报错但会在很久之后表现为「莫名其妙不对」

### 1. Canon 写入闸门

```
Agent 提案 → 用户确认 → State Manager → Canon
```

Agent 只能输出提案，**不能直接改 Canon**（原则 12）；State Manager 是唯一写入口
（原则 11）；草稿不是事实（原则 13）；冲突项**默认不勾选**（规格 18.4）。

前端绕过这条**不会被任何测试拦住**——架构守卫测的是 `backend/agents/` 不许碰
数据库，管不到前端。

### 2. 未绑定即阻断，不得回退

九个能力槽位，7 必需 + 2 可选（`ai_style_detection`、`embedding`）。新装时全为
NULL。未绑定必需槽位 → 相关按钮置灰**并说明去哪配**（规格 18.5）；
**不得静默失败，不得回退到任何内置模型**（规格 3.2）。

守卫在 `src/test/aiGating.test.ts`，是自扩展的：往命令表加 `job` 命令会自动
获得两条断言；新写组件直接调生成接口会因静态扫描变红。

### 3. 不硬编码、不编造

- 模型名：`model_name` 是发给上游的 wire ID，`display_name` 只供展示，
  两者不能互推。**UI 里不出现真实模型名。**
- Agent 数量与分类：从 `GET /api/models/agents` 读（四组 30 个）。
  **不要用 mockup 早期的 7 分类 26 个——那是编的。**
- **不编造**：模型评分、价格、预算上限、Agent 进度百分比。

设计稿里的数字**全是假数据**（12.8M token、1024 维、Chroma、
「来源：Canon 自动同步」、散文式风格描述、28 条手法库）。后端没有的字段
一律不显示。已有 7 类这样的决定，逐条记在 `docs/mockup-migration.md`，
并用测试钉住（`KnowledgePanel.test.tsx` 的
`describe('不编造后端没有的数据')`）。**不要「照着设计稿补齐」**——
补出来的是一屏看起来可信的假数据。

### 4. 手稿常驻

`shell.css` 原则 1：手稿常驻中栏，**永不被替换、永不卸载**。平行屏切换用
`hidden` 而非条件渲染，否则滚动位置与未保存内容全丢。

### 5. 上下文裁剪必须可见

规格 11.4 明文：任何裁剪必须记录到 `truncated_sources` **并在 UI 可见**。
坞是写作时唯一常驻可见的地方，所以 `ContextDock` 里裁剪那一组排在来源清单
**之前**——排后面用户扫完几行来源就以为没问题了。

### 附：密钥与文案

明文 Key 只允许出现在 `ProviderCreateRequest.api_key` /
`ProviderUpdateRequest.api_key`，进来立刻 DPAPI 加密落盘，之后一律用
`api_key_ref`。UI 只能看到 `has_api_key` 与 `api_key_last4`。

注释与用户可见文案一律中文。错误信息要说明「发生了什么、可以怎么做」，
不能只抛英文异常或状态码。注释写「为什么」不写「是什么」，涉及规格约束处
标章节号。

---

## 改 UI 时必须知道的四个坑（都踩过，代价很大）

### 坑 1：`mk` 不能与设计稿类名同元素 ⚠️ 最重要

`styles/mockup.css`（设计稿 CSS 原样搬运，970 行）整份包在 `.mk` 里，
**用的是 CSS 嵌套**，编译出来是 `.mk & .ov-split`，即**后代选择器**。所以：

```tsx
<div className="mk ov-split three">              // ✗ 栅格根本没应用
<MkScope><div className="ov-split three">        // ✓
```

安装态实测：`same-element = none`，`descendant = 210px 900px 330px`。

**这个坑踩过一次，13 处这么写，而 typecheck 通过、968 例测试全绿、
`npm run build` 通过。** 四道守卫全部漏过：

- typecheck 管不到（className 是字符串）
- 样式覆盖守卫只答「`.ov-split` 有没有定义」（有），不答「匹配上了没有」
- 组件测试用 jsdom，**不做布局**，`getComputedStyle` 拿不到
  `gridTemplateColumns` 真实值

用 `components/MkScope.tsx`（`display:contents` 的包裹层）。为什么必须是
`contents`：普通 div 也能让选择器匹配，但会**断掉高度链**（设计稿给三栏的是
`height:100%`，参照的变成没有高度的包裹层），实测高度从 600px 塌成 20px。

守卫在 `src/test/mkScope.test.ts`。

### 坑 2：有些同名类加了 `mk` 会把布局压塌

设计稿与本项目有 **51 个同名类**。这四个**结构不同**，加 `mk` 会出事：

| 类 | 冲突 |
|---|---|
| `.shell` | 项目是「顶栏+主体+状态线」三行，设计稿是三列 |
| `.shell-main` | 项目是**五列**（含两条可拖拽分隔条），设计稿没有分隔条 |
| `.status-line` | 项目横跨三栏，设计稿 `.ed-footer` 在中栏内 |
| `.manuscript-scroll` | 设计稿 `.ed-paper` 硬编码 `font: 15px/2.18`，而项目的
  字体/字号/行距是运行时 CSS 变量（编辑器设置页在用）——加了那些设置会**静默失效** |

同名但结构一致的（`.tag` / `.dot` / `.hint` / `.btn` / `.sec` / `.kv`）
正是迁移要用的，别拦。

### 坑 3：`<button>` 里不能套 `<button>`

HTML 解析器遇内层 button 会**自动闭合外层**，后续闭合标签全部错位。症状是
「点了没反应」，而源码标签数是配平的——静态检查看不出来。折叠头与段控件
做成兄弟而非嵌套。

### 坑 4：不换行空格（NBSP，U+00A0）

断言里的「2.1 MB」若用了 NBSP 而渲染输出是普通空格，`toContain` 会失败而
两个字符串**看起来完全一样**。判定方法：

```bash
grep -n '<字符串>' file | hexdump -C | grep -A2 'c2 a0'
```

生产代码里有两处 NBSP 是**有意的排版**（防数字与单位之间断行），对应测试也
用了同样字符，不要一律替换。

另外：**中文字符串别用整对象断言**，vitest 的 diff 在 CJK 上显示得几乎一样，
指不出差在哪。改成逐字段断言。

---

## 验证方法：单元测试不够，必须量真实布局

**jsdom 不做布局。** 969 例全绿与「栅格在屏幕上成立」是两件事——坑 1 就是
这么漏过去的。改了布局必须用 CDP 连真应用量。

dev 模式不行：浏览器拿不到 sidecar 的端口与令牌（那走 Tauri `invoke`），
只能看到「请先选择项目」的门禁态。必须构建：

```powershell
. .\scripts\dev-env.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build-sidecar.ps1 -Clean
cd frontend; npm run tauri:build
```

然后带 CDP 启动并跑探针：

```bash
cd .build/cargo-target/release
WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS="--remote-debugging-port=9222" ./novel-os-desktop.exe &
node .tmp/app-verify.mjs      # 逐屏量栅格、图标、溢出
node .tmp/deep-verify.mjs     # 关专注模式后再量一遍
```

两个探针可复用，量的是 `getBoundingClientRect` 与 `gridTemplateColumns` 真实值。

**重建 sidecar 不是可选步骤。** 改过后端就必须重建，否则安装态验的是旧产物，
新端点会 404 而症状看起来像前端写错了路径。判断要不要重建别凭记忆，问文件系统：

```powershell
Get-ChildItem backend -Recurse -Filter *.py |
  Where-Object { $_.LastWriteTime -gt (Get-Item .build\sidecar\dist\novel-os-sidecar.exe).LastWriteTime } |
  Where-Object { $_.FullName -notmatch '\\\.venv\\|\\tests\\' }
```

### 两个「症状吓人、根因无害」的排障记录

1. **工作区一片空白 = 专注模式**，不是渲染失败。localStorage 的
   `novel-os.layout.v2` 里 `focusMode: true` 会把左栏与右坞收成 0，由
   Ctrl+Shift+F 切换，误触后没有明显的回去路径。查的时候看 `#root` 首个
   子元素的 classList，出现 `shell is-focus` 就是它。
2. **「颜色不对」= 主题存留**，不是色板错。本机 localStorage 存过
   `novel-os.theme.v1 = light`，而设计稿是深色优先。浅色档纸面 `#faf9f6`
   是正确取值。
3. **装完截图白屏 ≠ 应用崩了。** WebView2 首次冷启动要初始化 profile，
   比截图脚本等的时间长。**验安装态 UI 用 CDP，别用屏幕截图。**

---

## 写守卫的规矩

这个项目大量依赖测试守住「违反了不会立刻报错」的约束。加守卫时：

1. **反向断言是必需的。** 只断言「未就绪时被拦」，把判定函数改成永远返回
   原因也能全绿。必须同时断言「就绪时可点」。
2. **写完用临时探针验证它真能抓到。** 造一个违规的例子，确认测试变红且报错
   直指真因，再删掉探针。没有这一步的话，它可能只是一片让人以为查过了的绿色。
   （`mkScope.test.ts` 与 `aiGating.test.ts` 都这么验过。）
3. **改了色值必须重跑 `check-contrast.py`。** 有一处 diff 的两层叠底实算
   4.48:1，差 0.02 不过 AA——那是脚本抓出来的，不是肉眼看出来的。

---

## 遇到断言失败时怎么判断该改哪边

三类，处理方式不同：

| 现象 | 处理 |
|---|---|
| 文案/结构被你改动导致失败 | **改回来**。断言守的是真约束 |
| 同一句话在一屏出现两次，`getByText` 撞车 | 说明有一处冗余。**删掉冗余那份**，别放宽断言 |
| 控件位置按设计稿变了（列表内 → 右栏详情） | **改测试**，先选中再断言。行为约束不变，只是位置变了 |

---

## 最后

这个项目的注释密度很高，而且**注释里写的是「为什么」**——包括为什么某个
设计稿元素**没有**照做。动一处之前先读那一处的注释，它通常已经解释了你
正要问的问题。如果你打算改掉某个决定，先确认注释里给的理由是否仍然成立；
如果成立而你仍要改，那需要用户裁决，不要默默改掉再写一段新注释解释。
