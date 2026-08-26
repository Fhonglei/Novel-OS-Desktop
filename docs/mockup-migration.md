# 设计稿迁移进度

**唯一权威**：`C:\Users\Honglei\Desktop\改\ui-mockup-redesign.html`
（工作副本见仓库根 `ui-mockup-redesign.html`，两者必须一致）

**用户已决定（2026-08-26）**：按稿子从头到尾全做，一屏不落。

## 做法（不要再回到老路上）

前十几轮的错误做法是「读设计稿的 CSS → 用本项目令牌手写一个近似的」。
结果是每处差一点，累积成「照着做了但不像」，而且稿子里没注意到的细节
永远不会出现在成品里。

现在的做法：

1. **设计稿 CSS 原样搬运**到 `styles/mockup.css`（996 行，一字未改），
   整份包在 `.mk` 作用域里——设计稿与本项目有 51 个同名类
   （`.shell` / `.dock-tabs` / `.tag` / `.dot` / `.hint` …），不隔离会
   互相覆盖，实测后果是顶栏塌掉。
2. **令牌别名层** `styles/mockup-tokens.css`：把设计稿用的变量名
   （`--surface` / `--muted` / `--purple` …）定义成本项目令牌的别名，
   于是设计稿的规则不用改一个字。
3. 迁移一屏 = 把那一屏的 DOM 换成设计稿的类名，外面包一层 `<MkScope>`。
   **不需要再写 CSS**。要写的时候先停下来想：是不是没用对设计稿的类名。

   ⚠️ **`mk` 不能与设计稿类名写在同一个元素上。** `mockup.css` 是 CSS 嵌套，
   编译成 `.mk & .ov-split` 后代选择器，同元素**完全不生效**且四道守卫全部
   漏过（详见下面「最重要的一条」）。用 `components/MkScope.tsx`：

   ```tsx
   <MkScope><div className="ov-split three">…</div></MkScope>   // ✓
   <div className="mk ov-split three">…</div>                   // ✗ 栅格没应用
   ```

   例外：设计稿类名只出现在**内层**时，`mk` 直接加在外层容器上就够了
   （那本来就是后代关系），例如 `<nav className="mk side-pane-body">`。

## 已完成

- [x] 设计稿 CSS 搬运 + `.mk` 作用域 + 令牌别名
- [x] 顶栏：品牌标、项目选择器、下划线导航、六枚状态胶囊
- [x] 覆盖层改整页（`inset: var(--nav-h) 0 0`），补 `.ov-split.three` 骨架
- [x] `--ed-*` / `--ac-*` 两族色系
- [x] 手稿纸面跟随主题（深色档 `#080d15`，此前被写死成米白）
- [x] 模型配置：`.mcard` 三卡横排、`.note.red` 就绪自检条
- [x] Agent 中心：三栏骨架 + 左分组树 + 右详情
- [x] 左栏设定改三组树（世界观 / 人物 / 剧情）
- [x] 首页驾驶舱四态
- [x] **图标 sprite**（`components/IconSprite.tsx`，25 个 symbol 原样搬运）
- [x] **设定 `scrBible`** 三栏 + 搜索
- [x] **知识库 `scrKnowledge`** 三栏 + 检索能力块 + 处理管道 + 三者关系图

### 图标 sprite：一个横跨全部 15 屏的缺口，已补

设计稿全篇用 `<svg><use href="#i-xxx"/></svg>` 画图标，25 个 symbol 定义在文件
开头一个隐藏的 `<svg><defs>` 里。**React 侧此前一个 SVG 都没有**——图标位置
全用字符顶着（品牌标是字母 `N`、折叠箭头是 `▾`）。

于是「照着设计稿做」在图标这一项上永远不可能达成：`<use>` 指向的 id 在文档里
不存在，浏览器**静默画不出任何东西**（不报错、不占位、控制台没警告）。

已搬成 `IconSprite`（sprite 本体）+ `Icon`（`name` 是联合类型，拼错在 typecheck
就红）。挂在 `App` 的两条 place 分支上各一次——两条分支互斥，不会产生重复 id。
守卫见 `src/test/iconSprite.test.ts`：钉住联合类型与 sprite 双向一致、
没有组件绕过 `Icon` 直接写 `<use>`、sprite 只挂在 App。

## 待办（按设计稿篇幅排序）

**15 屏全部完成。** 基线：typecheck 0 · 前端 66 文件 / 969 例全绿 ·
后端 3068 passed / 5 skipped · `npm run build` 通过 · `tauri build` 通过 ·
245 色对全达 AA。

### 安装态实测过了（不只是测试全绿）

用 CDP 连真应用（WebView2 + 真 sidecar）量过真实布局，因为
**jsdom 不做布局，单元测试全绿与栅格成立是两件事**。探针留在
`.tmp/app-verify.mjs` 与 `.tmp/deep-verify.mjs`，可复用。实测结论：

```
SIDECAR    已连接
SPRITE     symbols=25
SHELL_MAIN PASS 200px 5px 874px 5px 356px   ← 五列含两条分隔条，没被压成三列
DOCK_TABS  PASS 助手|审阅|编辑部|上下文|日志   ← 五态齐全
DOCK_STYLE height=30px radius=5px/0px       ← 与设计稿逐字一致
LEFT_RAIL  PASS width=199 head=true search=true
知识库      PASS 3col=210px 876px 330px
Agent      PASS 3col=210px 876px 330px
mcards     cols=261/261/261                 ← auto-fill minmax(196px,1fr) 生效
overflow   none（逐屏）
UNCAUGHT   none
```

**这一步抓出了整轮迁移最严重的缺陷**（`mk` 同元素不生效，见下一节）——
在此之前 typecheck、968 例测试、`npm run build` 全都是绿的。

两个已知的本机状态，不是缺陷（文档早有记录）：
`focusMode:true`（两侧栏收成 0，Ctrl+Shift+F 切换）、
`theme=light`（纸面 `#faf9f6` 是浅色档的正确取值）。

### 代码分割的安装态验证（2026-08-26，P2）

覆盖层改 React.lazy 前，交接文档要求先证明 **tauri.localhost 生产态下
动态 import 能加载**。探针 `.tmp/p2-verify.mjs`（CDP 连真应用）实测：

```
TARGET     http://tauri.localhost/
CHUNK      PASS 知识库 / Agent 中心 / 数据统计 / 模型配置   ← 四个 lazy chunk 真实点开
TIMELINE   PASS（折叠区展开、显示新端点返回的 message 原文）
CANDBAR    PASS 无任务时缺席（不放空壳，安装态复核）
IMPORT_ERR none   CONSOLE clean
```

体积：主包 895.83 KB 单块 → `index` 452.21 KB + `react-vendor` 189.63 KB
+ 13 个覆盖层 chunk 按需（合计 ≈254 KB）。首屏 gzip 267 KB → 200 KB，
500 KB 警告消除。

探针里 SHELL 一项曾报 FAIL，是 WebView2 冷启动比 15s 超时慢的假阴性
（后续步骤全过、事后查 `.shell` 存在）——与「装完截图白屏 ≠ 崩了」同一件事。

顺带发现一个**后端既有现象**（非本轮改动引入）：`chapter_summarize`
任务不写 `agent_runs`（最近一次 summarize job 名下 0 条记录，而 polish /
continue 都有）。时间线对它如实显示「还没有产生任何模型调用」。
要让总结任务也可回放，得查 summarizer 的调用为什么没进审计——另开任务做。

| 屏 | 稿子行数 | 状态 |
|---|---|---|
| ~~工作区三栏 `placeWorkspace`~~ | 841 | 已完成（做法与别的屏不同，见下） |
| ~~模型配置 `scrModels`~~ | 360 | 已完成（`.mcard` 三卡 + 自检条） |
| ~~知识库 `scrKnowledge`~~ | 333 | 已完成 |
| ~~设置 `scrSet`~~ | ~300 | 已完成 |
| ~~设定 `scrBible`~~ | 246 | 已完成 |
| ~~运行日志 `scrConsole`~~ | 221 | 已完成（四 Tab + 真实错误页） |
| ~~上下文明细 `scrContext`~~ | 205 | 已完成 |
| ~~修订记录 `scrPatches`~~ | 191 | 已完成 |
| ~~Agent 中心 `scrAgents`~~ | 120 | 已完成（工作流时间线 2026-08-26 补齐，见下） |
| ~~文风 `scrStyle`~~ | 107 | 已完成 |
| ~~归档 `scrArchive`~~ | 101 | 已完成（回收站已接进这一屏） |
| ~~手法 `scrCraft`~~ | 80 | 已完成（12 字段全接出） |
| ~~Prompt `scrPrompts`~~ | 81 | 已完成（下拉改带搜索的列表） |
| ~~数据统计 `scrStats`~~ | 52 | 已完成 |
| ~~冷启动 `scrColdstart`~~ | 47 | 已完成 |

### 工作区三栏：已完成，但做法与别的屏不同

**这一屏不能整体加 `mk`，只能按栏迁移。**

设计稿的 `.shell` 是三列栅格（268px / 1fr / 360px），本项目的 `.shell` 是**五列**
（左栏 · 分隔条 · 手稿 · 分隔条 · 坞）——多出来的两条是可拖拽的分隔条，
设计稿没有这个东西。给 `.shell` 加 `mk` 会让设计稿那条规则以更高特异性压过来，
两条分隔条所在的列直接消失，侧栏也不再可拖。这与 `mockup.css` 文件头记的
「顶栏塌掉」是同一类事故。

所以 `mk` 加在每一栏的**内层**容器上：

| 栏 | 做法 |
|---|---|
| 左栏 | `mk` 加在 `LeftRail` 的 `<nav>` 上，补了设计稿的 `.tree-head` + `.tree-search`（过滤设定八类） |
| 中栏 | **不加 `mk`**。`.ed-paper` 硬编码 `font: 15px/2.18 var(--serif)`，而本项目的字体/字号/行距是运行时 CSS 变量（编辑器设置页在用）。加了那些设置会失效——那是功能回归，不是视觉差异。纸面配色阶段 13 已按设计稿拆成深浅两档 |
| 右坞 | 标签条已有 `mk`。这一轮把 `DockMode` 从四态补到设计稿的五态 |
| 状态线 | **不加 `mk`**。`StatusLine` 横跨三栏（设计稿的 `.ed-footer` 在中栏内），且已经比设计稿多给了目标字数与今日新增 |

右坞五态：`review` → `inspector`（与后端 `inspector_router` 对齐，且 `review`
同时是 Agent 分组名，一词两义），新增 `context`（`ContextDock`）。
**旧的 `review` 值由 `readDockMode` 迁移**——不迁的话所有停在审阅页的老用户
升级后会被白名单判成「不认识的值」而弹回助手页，看起来像「上次待的地方没记住」。
守卫见 `usePersistentLayout.test.ts`。

~~一项仍然暂缓：中栏候选条 `.cand-bar`~~ **已接**（`CandBar.tsx`，2026-08-26）。
「中栏感知当前生成任务」用的是向导恢复未完成任务的同一条数据流：
`listUnfinishedJobs()` 按 project + chapter 匹配活跃任务——任务是后端的
持久事实，不依赖向导开没开着。有活跃任务**且已产出候选**才渲染，
否则整条 null（当初暂缓就是为了不放永远空的壳）。换稿丢审校结论的
确认规矩与向导三卡一致。守卫见 `CandBar.test.tsx`（渲染门槛用探针验证过）。

排障记录：**「工作区一片空白」是专注模式，不是渲染失败。** localStorage 的
`novel-os.layout.v2` 里 `focusMode: true` 会把左栏与右坞全隐藏，由 Ctrl+Shift+F
切换，误触后没有明显的回去路径。查的时候看 `#root` 首个子元素的 classList，
出现 `shell is-focus` 就是它。

### Agent 中心：工作流时间线（原暂缓，2026-08-26 已做）

原先的暂缓理由是「后端没有历史节点事件端点，SSE 断开就没有回放」。
复查后发现**数据一直都在**：`agent_runs`（迁移 002）每次调用结束落库，
带 `job_id`（有 `(job_id, created_at)` 索引）、`node_name`、`latency_ms`、
四态 status 与错误——不需要新表、不需要新写入点，缺的只是一个查询端点。

- 后端：`GET /api/jobs/{id}/node-events`（`inspector_router`，与
  activity-log 同族的只读聚合，正序）。守卫 `test_job_node_events.py`。
- 前端：`WorkflowTimeline.tsx` 装进 Agent 中心「当前工作流」折叠区，
  形态按设计稿 `.flow` + `.ac-step`。

**设计稿的 wait 行不画**：后端没有「计划节点清单」，等待中的节点是编的。
真实数据下时间线 = 已发生的调用（done / 失败标红）+ 一行「正在执行」
（来自 `jobs.current_node`，运行态才画）。行内第二行写记录在案的
（wire 模型、token、耗时），不写「分派 9 个 Agent」这类出自
`output_payload` 的结论（列表接口不返回它，规格 19.3）。
守卫 `WorkflowTimeline.test.tsx`（「藏掉失败行」用探针验证过会红）。

### 迁移一屏的实际步骤（前两屏走出来的套路）

1. **先对类名清单**。把那一屏的 DOM 抓出来，和全部 CSS 里定义过的类做差集：

   ```bash
   sed -n '<起>,<止>p' ui-mockup-redesign.html | grep -o 'class="[^"]*"' \
     | sed 's/class="//;s/"//' | tr ' ' '\n' | sort -u > /tmp/used.txt
   cat frontend/src/styles/*.css | perl -pe 's{/\*.*?\*/}{}gs' \
     | grep -o '\.[A-Za-z_][A-Za-z0-9_-]*' | sed 's/^\.//' | sort -u > /tmp/defined.txt
   comm -23 /tmp/used.txt /tmp/defined.txt
   ```

   差集为空就确认了「不用写 CSS」。非空的先查设计稿自己有没有定义——
   `.kb-main` / `.ac-prose` 两个**设计稿自己也没定义**，只挂着内联样式，
   那种保留内联样式、不写类名（否则样式覆盖守卫会红，且那个类名永远没样式）。

2. **换 DOM 类名 + 容器加 `mk`**。选中态用设计稿的 `.on`，不是项目的 `.is-active`。

3. **跑那一屏的测试 + `styleCoverage`**。断言失败分两类，处理方式不同：
   - **文案/结构被我改动**导致的失败 → 改回来。断言守的是真约束。
   - **同一句话在一屏出现两次**导致 `getByText` 撞车 → 说明有一处是冗余的。
     两屏都遇到了这个，都是「旧的结论行 + 设计稿新加的状态条」同时存在。
     删掉冗余那份，别去放宽断言。
   - **控件位置按设计稿变了**（列表内 → 右栏详情）→ 改测试，先选中再断言。
     行为约束不变，只是位置变了，这种改测试是对的。

4. **给「按后端真实能力偏离设计稿」的地方补守卫**。设计稿里的数字都是假的
   （12.8M token、1024 维、Chroma、来源：Canon 自动同步），后端没有的字段
   一律不显示。这些决定要用测试留住，否则下一轮很容易「照着设计稿补齐」——
   补出来的是一屏看起来可信的假数据。知识库那三条见
   `KnowledgePanel.test.tsx` 的 `describe('不编造后端没有的数据')`。

### 逐屏对下来的偏差清单（都是后端没这个数据，不是偷懒）

| 屏 | 设计稿画了 | 实际 |
|---|---|---|
| 知识库 | 五段处理管道 / 1024 维 / Chroma / 派生条目「来源：Canon 自动同步」 | 后端把向量化+入库+建索引做成一次操作（切块只有三态），契约里没有维度与向量库字段，`category` 只是导入时选的分类、没有 Canon 副本标记 |
| 文风 | 一段散文风格描述 + 样本章节表 + 「读它的 Agent 6 个」 | `StyleProfile` 是纯统计的（句长/词汇/句法/情绪四组 + 容差）；蒸馏收的是一段**文本**，后端不记「第 34 章是样本」；Agent 清单在另一个接口 |
| 手法 | 手法库 28 条 6 类 + 「被引用 17 次」 | 后端没有手法表。真实存在的是 `CraftReference`（作品设定：题材/金手指/主角弧线/节奏/角色/伏笔/钩子/开篇/硬约束）。保留了设计稿的**布局**，分类换成真实字段组 |
| token 用量 | 「本月 token」「本月费用」+ 本月/本周/今天筛选 | `UsageSummary` 是累计口径，没有按月聚合。改写「累计」，按天明细在 `by_day` 里是真的 |
| 上下文 | 右栏 `job_id` + Canon 待确认数 + 「重建上下文」按钮 | `ContextPacket` 没有 job_id；Canon 计数属另一接口；重建没有独立端点（随任务构建） |
| 修订记录 | 右栏 Canon 提案 4 项 / Findings 严重 1 中等 2 / 草稿版本 v3 + 基线哈希 | 三组都不在这个组件的入参里。改成从 `patches` 真实算：状态分布、涉及的意见数、`unresolved_finding_ids` |
| 归档 | — | 反过来补了一条设计稿有而实现漏的：**「不含 API Key」必须写出来**。Key 经 DPAPI 加密且绑当前 Windows 用户，换机器解不开，用户以为导出能连配置一起搬走 |

### 最重要的一条：`mk` 不能与设计稿类名同元素

**`mockup.css` 用 CSS 嵌套，编译出来是 `.mk & .ov-split`，即后代选择器。**
所以这样写**完全不生效**：

```tsx
<div className="mk ov-split three">   // ✗ 栅格根本没应用
```

安装态实测（这是发现它的唯一途径）：

```
same-element = none
descendant   = 210px 900px 330px
```

这个坑踩过一次，代价很大：整轮迁移有 **13 处**这么写，`typecheck` 通过、
**968 例单元测试全绿、`npm run build` 通过**，而屏幕上那些三栏其实是一列
堆叠的。三层守卫全部漏过：

| 守卫 | 为什么漏 |
|---|---|
| typecheck | className 是字符串 |
| 样式覆盖守卫 | 它只答「`.ov-split` 有没有样式定义」——有。没答「匹配上了没有」 |
| 组件测试 | jsdom 不做布局，`getComputedStyle` 拿不到 `gridTemplateColumns` 真实值 |

**正确写法是 `<MkScope>`**（`components/MkScope.tsx`）：一层
`display:contents` 的 `mk` 包裹层。为什么必须是 `contents` 而不是普通 div——
普通 div 也能让选择器匹配，但会断掉高度链（设计稿给三栏的是 `height:100%`，
参照的变成了没有高度的包裹层）：

```
contents-wrapper: cols=210px 860px 330px  kidWidths=210/860/330
plain-wrapper:    cols=210px 860px 330px  height=20   ← 高度塌了
```

这也正是设计稿自己的写法：每个 `section.screen` 里面都套着一层
`<div style="display:contents">`。

守卫见 `src/test/mkScope.test.ts`，两条：同元素写法直接失败；
以及「结构不同的同名类不许加 mk」（`.shell` / `.shell-main` / `.status-line` /
`.manuscript-scroll`）。**守卫写完用临时探针验证过它真能抓到**——注入
`mk shell` 后两条断言都变红且报错直指真因，删掉后恢复绿。

### 迁移中查出的真实缺陷（不是样式问题）

1. **`ArchivePanel` 里 `notice` 声明了两次**，后一个遮蔽前一个。于是
   `report()` 写的是被遮蔽的那个 state，而 JSX 读的是另一个——**所有成功提示
   永远不显示**（导出成功、创建还原点成功、校验通过全部静默）。
   typecheck 不管变量遮蔽，测试当时也没覆盖到成功路径。已补守卫。
2. **`CraftPanel` 12 个字段只暴露 5 个**。金手指、主角弧线、角色配置、开篇、
   硬约束这些后端存得下、Agent 也会读的字段界面上根本填不了。
3. **控制台错误页只过滤前端日志**。模型调用层的真实失败（上游 503、schema
   不合、槽位未绑定被阻断）记在 `agent_runs.error_type` / `error_detail` 里，
   前端一次都没读过。新建 `ErrorsTab.tsx`，两个来源分开列。
4. **知识库两个控件同名 `aria-label="资料分类"`**（左栏筛选导航与导入分类
   下拉）。读屏读出来一模一样，用户分不出哪个是筛选。改成「导入分类」。
5. **两处过期文案**：`GeneralSettingsPanel` 主题项与 `tokens.css` 文件头都还写着
   「手稿纸面恒定浅色，不随主题变」，而阶段 13 已按设计稿改成跟随主题。
   照旧文案理解的用户会把正确行为当成 bug。

### 两个反复踩到的隐形坑

1. **不换行空格（NBSP，U+00A0）**。归档那条断言里的「2.1 MB」用的是 NBSP 而
   渲染输出是普通空格，`toContain` 失败但两个字符串**看起来完全一样**。
   判定方法：`grep -n '<字符串>' file | hexdump -C | grep -A2 'c2 a0'`，
   别盯着字符串看。生产代码里另有两处 NBSP 是有意的排版用法（防止在数字与
   单位之间断行），对应测试也用了同样字符，不要一律替换。
2. **中文字符串别用整对象断言**。vitest 的 diff 在 CJK 上显示得几乎一样，
   失败信息指不出差在哪。改成逐字段断言，既能定位也能顺带说明每个字段的
   预期（例如「没填的可选字段应该缺席而不是 null——后端靠字段缺席套用
   数据库默认值」）。

## 暂缓的项（有理由，不是漏了）

两项原暂缓项已于 2026-08-26 全部解除：

- ~~中栏候选条 `.cand-bar`~~ → `CandBar.tsx`，数据流见「工作区三栏」一节。
- ~~Agent 中心的工作流时间线~~ → `WorkflowTimeline.tsx` +
  `GET /api/jobs/{id}/node-events`，见「Agent 中心」一节。原暂缓理由里
  「后端没有节点级记录」是误判——`agent_runs` 一直在记，缺的只是查询端点。

当前没有仍在暂缓的设计稿元素。

## 硬约束（迁移时不能因为「照抄设计稿」而破掉）

- 稿子里的数字是**假数据**（12.8M token、35/500 章、《九天剑主》）。
  只搬结构与样式，数据一律接真实接口；接口没有的字段就不显示，
  不编一个填上去。
- 小字色 `--muted` / `--faint` 用本项目按 WCAG AA 提亮过的值，
  不用稿子字面量。每处偏移在 `tokens.css` 里带实测对比度。
- 未绑定必需槽位时 AI 入口一律置灰并说明（规格 18.5），
  稿子里画成可点的地方也不放宽。
