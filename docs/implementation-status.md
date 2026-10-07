# 规格与实现的差距清单

**读规格书之前先看这份。** 规格书（`Novel-OS-Desktop-开发规格书.md`）写的是目标，不是现状。
下面列出的是规格里承诺了、但代码里**没有**或**只有半截**的东西，每条都附了可复核的证据。
目的只有一个：别让人读完规格以为这些已经做了。

**2026-10-06 更新：** 作者已选择五类创作职责与精简默认流程，不再以补齐 31 个 Agent 为目标。
本页除明确标注后续更新的条目外，仍是 2026-09-29 的历史核对基线；其中旧 Planning Crew、
三视角审稿、17 步快速链的现状描述已被本页末尾的新决定覆盖。
当前流程与本机/Key 整理模型配置见 [精简写作流程](compact-writing-workflow.md)。

**同日审查实施更新：** 已补轻量选区重点打磨、可选手动文风诊断、专项检查推荐、对话方案比较及可逆目录整理。下方「完全没有」等结论只适用于原始多写手/独立 Router 方案；当前替代方案与 23 项可靠性修复见 [审查实施记录](audits/2026-10-06-implementation.md)。

- 核对基线：`801127c`（2026-09-29）。行号都按这个提交。代码改了行号会漂，按符号名再 grep 一次即可。
- 本文只陈述差距，不裁决该补实现还是该改规格。需要作者拍板的放在最后一节。
- 「生产入口」的判据：后端路由（`backend/api/`）、前端调用（`frontend/src/services/`）、
  编排图（`backend/workflows/graph.py`）和 `backend/main.py` 的装配里至少有一处用到它。
  **只在测试里实例化的不算。**
- 规格第 21.2 节本身把一部分功能列为「MVP 暂缓」，对应条目下面会注明。暂缓不等于已做，
  这里照样列出，免得有人把「规格里有这一章」当成「代码里有这个功能」。

状态用三个词：

| 状态 | 含义 |
|---|---|
| 完全没有 | 除种子数据、注释、展示文案外，找不到实现代码 |
| 有代码没入口 | 有实现，但生产路径上没人调用 |
| 部分实现 | 有生产入口，但规格要求的某些部分缺失，下面写明缺什么 |

---

## 一、影响用户可见功能

### 1. 精写模式

- **规格出处**：7.2、8.2、18.3 步骤 4、27.2；20 第 5 项「场景级生成」。21.2 列为暂缓（「精写模式的五写手并行」）。
- **规格说**：第 9 步可换成「骨架写手 → 对话 / 动作 / 心理 / 环境四位写手并行 → 分镜整合 → 文风统一」，向导第 4 步让用户选「快速 / 精写」。
- **现状**：完全没有。
  - 编排图只有快速模式一条链，`write_prose` 直接连到四个检查分支，没有 9a–9d 的节点：`backend/workflows/graph.py:263-309`、`:378-383`。
  - 涉及的 6 个 Agent（`skeleton_writer`、`dialogue_writer`、`action_writer`、`psychology_writer`、`ambience_writer`、`scene_integrator`）加上 `style_enforcer`，没有 Agent 类、没有 prompt 目录，见下文「内部结构」第 1 条。
  - `SceneSkeleton` 这个输出契约在 `backend/` 里全文 grep 无结果。
  - 向导第 4 步只有候选稿数、修订轮数、目标字数、偏差、token 预算五项，没有模式选择：`frontend/src/features/wizard/ChapterWizard.tsx:470-497`。全仓库 grep「精写」，生产代码里只命中 `backend/services/editorial_service.py:111-114` 的职责文案和种子表。

### 2. 圆桌讨论

- **规格出处**：7.4（圆桌主持 `roundtable_host`，输出 RoundtableConclusion）、9.7、27.4。21.2 列为暂缓（「CrewAI 圆桌讨论」）。
- **规格说**：由圆桌主持组织多 Agent 讨论并收敛结论。
- **现状**：有代码没入口。
  - `RoundtableService`（`backend/services/roundtable_service.py:10`）和 `build_roundtable_crew`（`backend/workflows/crews/roundtable_crew.py:31`）都在。
  - 生产侧没有调用方：grep `RoundtableService|roundtable_service|build_roundtable_crew`，除这两个文件本身和 `backend/workflows/crews/__init__.py:29-50` 的再导出，只命中测试（`backend/tests/test_w26_crews.py:17-20,65,84`、`test_phase9_architecture_guards.py:1029`）。
  - `backend/api/` 没有圆桌路由；`frontend/src/` 里「圆桌」只出现在一处注释（`frontend/src/features/phase8/RevisionPatchPanel.tsx:8`）；意图分类里没有对应意图。
  - `roundtable_host` 没有 Agent 类、没有 prompt 目录，Crew 里也没有用这个 agent_id 构造成员。

### 3. 命名归一化

- **规格出处**：7.3（`naming_normalizer`，输出归一化建议）、17.2（Finding 分类含「命名」）、24.3 第 9 项。**21.1 第 18 项把它列为 MVP 必须完成**，不在暂缓表里。
- **规格说**：审校组里有一个检测人名、地名、术语不一致的 Agent。
- **现状**：模型 Agent 完全没有；确定性的一半（设定库内部）**已接上入口（2026-09-29）**。
  - 没有 `naming_normalizer` 的 Agent 类和 prompt，编排图没有对应节点，`REQUIRED_GENERATION_AGENT_IDS` 里也没有它：`backend/services/chapter_operations_service.py:56-71`。
  - ~~`NamingConsistencyService` 没有生产调用方。~~ **已修复。** `GET /api/projects/{id}/naming-consistency`（`backend/api/inspector_router.py`）调 `NamingConsistencyService.inspect_project`，右栏审阅坞新增「命名一致性」面板（`frontend/src/features/inspector/StatusPanels.tsx` 的 `NamingPanel`）：逐条列出重名 / 同人异名 / 别名冲突、涉及的资产与修改建议，角色、地点、势力可点进设定库；空库明说「没有可比对的名字，不代表没有问题」。只查登记，不读正文、不调模型，也不产出 finding，所以状态矩阵的「命名」列仍是「没查过」。
  - 正文层面的确定性近似写法检查**评估后不做**：在一部 16 万字真实网文上试「与正名只差一字」规则，报出 760 处，抽看未见真笔误（两字名几乎全是普通词碰撞），理由写在该服务文件头。正文那一半仍待模型 Agent。
  - ~~界面文案会误导人。~~ **已修复。** `extraction_structured` 的用途去掉了「命名归一化」（`backend/models/resolver.py`）；审阅面板删掉了为 `naming_normalizer` 预留的「命名检查」来源标签（`frontend/src/features/inspector/reviewScope.ts`）。

### 4. Agent Router（按章节难度决定启用哪些 Agent）

- **规格出处**：7.4、27.4；20 第 1 项（优先级「高」）。
- **规格说**：简单过渡章少跑 Agent，高潮章全量跑，输出 AgentPlan。
- **现状**：完全没有。
  - 编排图的边全部写死，每章所有节点都跑：`backend/workflows/graph.py:364-403`。
  - 生产代码里 `agent_router` 只出现在职责文案（`backend/services/editorial_service.py:131`）和一段解释状态含义的 docstring（`backend/schemas/editorial.py:22`，说「本次没跑」**可能**是 Router 的判断——这个前提目前不成立）。
  - Agent 中心单独画了一道「调度」泳道放总编和 Router，注释写的是「Router 挑本章参与的 Agent」：`frontend/src/features/agents/AgentCenter.tsx:98-109`。这一道里的两个 Agent 实际上从不运行。

### 5. 总编 Agent

- **规格出处**：7.1、27.1。
- **规格说**：根据故事健康报告和审校结论做全局质量判断，决定是否进入下一阶段，输出 Decision 加理由。
- **现状**：完全没有。放行判断由确定性节点 `quality_gate_blueprint` / `quality_gate_revision`（`backend/workflows/graph.py:282,303`）和人审网关完成，没有模型参与。生产代码里 `chief_editor` 只出现在 `backend/services/editorial_service.py:101` 的职责文案和上面那道前端泳道。

### 6. AI 味检测：没有模型层，可选槽位的降级也不成立

- **规格出处**：15.1、15.2、3.4 最后一条、18.5。21.2 把「AI 味检测模型层」列为暂缓；增补文档 E3 又主张把它移出暂缓（见最后一节）。
- **规格说**：三层检测（规则 / 统计 / 模型）。`ai_style_detection` 未绑定时只跑规则层和统计层，并在 UI 提示「模型层未启用」；不能运行到一半才失败。
- **现状**：部分实现，而且降级路径与规格相反。
  - **模型层完全没有。** 绑没绑槽位都一样：报告里 `model_layer_status` 恒为 `"unavailable"`（`backend/agents/ai_style_detector.py:181-182`），`_execute` 直接抛 `NotImplementedError`（`:212-216`）。所以就绪报告里那句「未绑定时模型层未启用」（`backend/models/resolver.py:141-143`）暗示「绑上就启用」，这不成立。
  - ~~**槽位没绑时，这个节点会失败，不会降级。**~~ **已修复（2026-09-29）。** 原因：工厂构造检测器时照常解析模型，解析不到就抛 `ModelNotBoundError`，而开写预检不查这个可选槽位（`REQUIRED_GENERATION_AGENT_IDS` 里没有它），于是预检放行、任务跑到 `detect_ai_style` 才失败。现在 `WorkflowAgentFactory.ai_style_detector` 在未绑定时构造一个只跑本地规则层与统计层的检测器（占位 provider 一旦被调用就报中文错误，不是回退模型）；「绑定了但模型坏了」仍然报错。用 `tests/test_ai_style_optional_slot.py` 钉住，撤回修复时其中两条会失败。

### 7. AI 味检测：规则层只有一张词表，统计层不进 Findings

- **规格出处**：15.1、15.3。
- **规格说**：规则层包括套话词表、句长方差、段落长度方差、重复句式、四字成语密度、排比滥用、总结句滥用；统计层包括与 StyleProfile 的偏离度、与前 N 章的相似度、词汇丰富度。
- **现状**：部分实现。
  - ~~规则层只有 15 个词的词表，没有 StyleProfile 时句长方差等指标一项都不跑。~~ **大部分已补（2026-09-29）。** `backend/agents/ai_style_rules.py` 加了六条不依赖基线的检查：句长过于均匀、段长过于均匀、同一分句逐字重复、连续多句同一开头、套路句式密度、段末总结腔。阈值用鲁迅/萧红/郁达夫 20 篇与真实模型整章校准，人类样本与真实模型整章全部 0 命中（依据写在各常量注释里，反例钉在 `tests/test_ai_style_rule_signals.py`）。统计型信号几乎全是 minor，只有逐字重复 ≥5 次、套话 ≥10 处且 ≥3/千字给 major。
  - **刻意没做**：四字成语密度（没有成语词典；`style_profile_distiller` 的 `idiom_density` 数的是「连续四个汉字」，不是成语）、句内排比（人类样本唯一命中是萧红的刻意复沓，没有能区分它的模型样本）。
  - 「与前 N 章的相似度」没有实现：在 `agents/`、`services/`、`workflows/` 里 grep `相似度|similarity` 无结果。
  - ~~统计层结果只写进报告，不变成 Finding。~~ **已修复（2026-09-29）。** 有 StyleProfile 时，偏离达到容差 4 倍以上的指标合并成一条 minor Finding（对白占比除外）；只超出容差不转——同一作者的不同篇目之间每篇都有 1~6 项超出容差。

### 8. 对话模式与创作模式没有分开

- **规格出处**：第 4 章开头、18.2、26.4。
- **规格说**：AI Studio 有两种模式，历史、状态、权限各自独立，可以切换，可以分别清空。
- **现状**：部分实现，属于有意偏离。后端支持两种会话（`backend/services/chat_service.py:491,503` 的 `mode: Literal["chat", "create"]`），前端刻意合并成一个会话流（`frontend/src/features/dock/AiDock.tsx:11-14` 的注释写了理由），而且只创建 `chat` 会话（`:298`）。界面上没有模式切换，也没有「分别清空」。规格没有同步修改。

### 9. 题材质量权重，以及另外三个不起作用的创作参数

- **规格出处**：29.2、29.4；20 第 9 项。21.2 暂缓「分题材质量标准」，但 29.4 要求 MVP 阶段至少做 `default.yaml` 和加载逻辑。
- **规格说**：`backend/config/genre_profiles/*.yaml` 为每个题材定审校权重、节奏标准、必备要素、常见问题；`genre` 影响审校权重和节奏标准。
- **更新（2026-09-29，四个参数已进生成链）**：`genre`、`pov_mode`、`hook_required`、`scenes_per_chapter_min/max` 由服务层放进 payload，`utils/creative_requirements.py` 渲染成中文要求，写手 prompt 的 `creative_requirements` 一节与规划 Crew 的任务描述都收得到；关掉章末钩子也会明说「不强制」。**题材配置文件（`genre_profiles/*.yaml`）仍然没有**：只告诉模型题材是什么，不替题材编写法。测试见 `tests/test_creative_requirements.py`。
- **现状（补之前）**：完全没有。
  - `backend/config/` 目录不存在，也没有加载逻辑（生产代码里 `genre_profile` 只出现在 `backend/agents/prose_writer.py:165-170` 的注释里，说题材「合法的进 prompt 通道」是这批 yaml——但这批 yaml 并不存在）。
  - 29.2 的 `genre`、`scenes_per_chapter`、`hook_required`、`pov_mode` 能存、能在设置页改，但**不进生成链**：grep 这四个字段，生产代码里只命中 `api/projects_router.py`、`database/state_manager.py`、`schemas/project.py`、`services/project_service.py`（存取）和 `services/chat_query_service.py:109-115`（让对话能回答「本书参数是多少」）。`agents/`、`workflows/`、`services/context_builder.py`、`prompts/` 里都没有。用户把「强制章末钩子」打开或关掉，写手和审校拿到的输入完全一样。

### 10. 批量导入旧文：只抽设定，不分章

- **规格出处**：5.3、29.1 第 2 步 c。
- **规格说**：导入 TXT / Markdown 旧文，自动分章，并提取角色、事件、伏笔、世界规则和叙事线提案。
- **更新（分章导入已补）**：`backend/services/manuscript_splitter.py`（纯函数分章器）+ `manuscript_import_service.py` + 路由 `api/manuscript_import_router.py`（预览 / 确认两步，UTF-8 / BOM / GBK / UTF-16），写入走 `StateManager.import_chapter_drafts`，一个事务、只追加。前端入口：卷章树标题栏与空态的「导入旧稿」、命令面板、冷启动向导第 4 步。**导入的章落草稿（`drafting`），不是 Canon**；~~导入的旧章目前没有路径成为 Canon。~~ **已补（2026-09-29）**：「审校本章」（`POST /api/chapters/{id}/review`）改为只审已有正文、不规划不重写，修订轮数 0，审完进人审，批准后按原闸门提交。手写章节同样适用——此前它们也永远提交不了。提交面板在闸门关着时给出这个按钮。测试见 `tests/test_review_existing_draft.py`。冷启动的 `open_starting_point_picker` 仍无前端消费方（`/api/chat/coldstart` 整个没人调），但 `has_written_chapter` 已认草稿，导入后第 2 步能过。
- **现状（补之前）**：部分实现。设定文档切块抽取已有（`backend/services/setting_import_service.py`，路由 `backend/api/setting_import_router.py`），产物落 candidate 层。**把旧文按章节标题切成章节**的代码找不到：`services/` 里没有这样的函数，唯一匹配「第 N 章」的正则在 `backend/services/chat_service.py:1207`，用途是从对话里解析章号。冷启动检查会让用户去一个「起点选择器」（`backend/services/coldstart_service.py:333`，`ui_hint.action = "open_starting_point_picker"`），前端没有消费这个 action：grep `open_starting_point_picker`，`frontend/src/` 里没有结果。

### 11. 提交后闭环：第 6、8、10 项只做了确定性计数

- **规格出处**：第 16 章第 6、8、10 项；20 第 2、8 项。21.2 暂缓「故事健康报告的完整可视化」。
- **规格说**：6 更新节奏数据与情绪曲线；8 更新故事健康报告；10 更新 AuthorPreferenceProfile，记录用户这次改了什么（20 第 8 项：反哺文风 Agent）。
- **现状**：部分实现。十个处理器都注册了（`backend/services/postcommit_service.py:169-178`），但有三项只是占位：
  - 第 6 项只写段落数和平均段长，没有爽点、钩子、情绪曲线：`backend/services/postcommit_service.py:702-740`。
  - 第 8 项只往执行审计写一份计数快照，`written={}`，不落业务表：`:796-834`。读取接口 `GET /api/projects/{id}/story-health`（`backend/api/inspector_router.py:912`）同样是即时计数，响应里标了 `is_model_generated=False`。规格 20 第 2 项说的停滞线、人物缺席、节奏分析没有汇总成报告（停滞线单独有 `GET .../narrative-lines/stalled`）。
  - **更新（2026-09-29，读取侧已补）**：设定库「作者偏好档案」可以录入（偏好 / 希望怎么写 / 分类），转为 Canon 后由执行器入口读进 state，写手 prompt 的 `author_preferences` 一节逐条列出（`services/author_preferences.py`，未确认的推断不注入）。**写入侧仍没有**：提交后闭环第 10 项仍不从修订行为推断偏好。
  - 第 10 项只数了本章接受 / 拒绝了多少条变更，`written={}`，**不创建也不更新** `author_preference` 资产：`:863-900`。这类资产的 schema 在（`backend/schemas/bible.py:793-815`），但只能手动录入；而且没有任何生成链读取它：`services/context_builder.py`、`agents/`、`workflows/` 里 grep `author_preference|AUTHOR_PREFERENCE` 无结果。所以就算用户手动录了偏好，也不会进 prompt。
  - 第 8、10 项的 docstring 写「现有 schema 没有 AuthorPreferenceProfile 载体」，这句话已经过时：迁移 001 起 `bible_assets` 就有这个类型。缺的是写入和读取，不是载体。

### 12. 沙盒分支

- **规格出处**：20 第 6 项。21.2 列为暂缓。
- **规格说**：试写分支剧情，可以比较、采纳、丢弃，不污染 Canon。
- **现状**：完全没有。`backend/` 和 `frontend/src/` 里 grep `sandbox|沙盒` 无结果。

### 13. 日志接口与单次运行详情

- **规格出处**：26.7。
- **规格说**：`GET /api/logs`（按 job_id、agent_id 过滤）、`POST /api/logs/clear`、`GET /api/logs/open-folder`、`GET /api/agent-runs/{run_id}`（含信封字段）。
- **现状**：这四个接口都没有。`backend/api/`、`backend/main.py`、`backend/web_main.py`、`frontend/src/services/` 里 grep `/logs|agent-runs|open-folder` 无结果。底部控制台的「运行日志」页显示的是前端本次会话的操作条目（`frontend/src/layouts/OverlayRouter.tsx:469-470` 传入的 `operation.entries`），不是后端日志。用量走的是 `GET /api/usage/summary`（`backend/api/inspector_router.py:1181`），与规格的 `GET /api/usage` 路径不同。单次运行记录只能从 `/api/chapters/{id}/activity-log` 和 `usage/summary` 的 `recent_runs` 间接看到，这两处是否带全了信封字段没有逐项核对。

---

## 二、内部结构

### 1. 31 个 Agent 里有 11 个只存在于种子表

- **规格出处**：7.1–7.4、27 章（「两者必须一一对应」）。
- **判据**：在 `backend/agents/`、`backend/workflows/`（含 `crews/`）、`backend/main.py` 里找构造或调用该 agent_id 的代码，再看生产图有没有节点用到它。
- **结果**：下面 11 个在生产代码里只出现在三类地方：种子行、`backend/services/editorial_service.py:100-132` 的职责文案表 `_DUTIES`，以及前端展示用的常量。它们没有 Agent 类，没有 `backend/prompts/<agent_id>/` 目录（`prompts/` 下只有另外 20 个加 `shared/`），也不在 `REQUIRED_GENERATION_AGENT_IDS` 里。

| agent_id | 规格名称 | 种子行 | 相关条目 |
|---|---|---|---|
| `chief_editor` | 总编 | `003_seed_agents.sql:50` | 一·5 |
| `skeleton_writer` | 骨架写手 | `:66` | 一·1 |
| `dialogue_writer` | 对话专精写手 | `:68` | 一·1 |
| `action_writer` | 动作场面写手 | `:69` | 一·1 |
| `psychology_writer` | 心理描写写手 | `:70` | 一·1 |
| `ambience_writer` | 环境氛围写手 | `:71` | 一·1 |
| `scene_integrator` | 分镜整合 | `:72` | 一·1 |
| `style_enforcer` | 文风 | `:73` | 一·1 |
| `naming_normalizer` | 命名归一化 | `:87` | 一·3 |
| `roundtable_host` | 圆桌主持 | `:98` | 一·2 |
| `agent_router` | Agent Router | `:101` | 一·4 |

- **历史对照（2026-09-29）**：`plot_planner` 和 `narrative_line_keeper` 当时作为 Planning Crew 成员运行。2026-10-06 起，新任务由 `plot_planner` 一次输出完整计划，旧 Crew 保留兼容，不再是每章默认入口。
- **历史问题（已处理）**：早期界面把未实现角色也计入分母并允许绑定，造成「还有 11 个必须配齐」的误解；处理情况见下一条，2026-10-06 的五类职责展示进一步区分核心工作与扩展角色。
- **展示层已处理（实现本身仍暂缓）**：清单在 `backend/schemas/agent_catalog.py`，`tests/test_agent_catalog.py` 把它双向钉在 `prompts/<agent_id>/` 目录与生产代码引用上。`/api/agents` 每行带 `implemented`；编辑部面板把它们放进 `planned_agents`、不计入分母；Agent 中心收进默认折叠的「规划中（未实现）」分组，泳道与列表不画（「调度」道因此整道不出现）；绑定矩阵不给单独绑定下拉，后端拒绝为它们新建单独绑定（清除仍放行）。种子行与迁移未动。

### 2. 统一信封：`evidence[]` 永远为空，版本号写死

- **规格出处**：17.1。
- **现状**：部分实现。`AgentEnvelope` 字段齐全（`backend/agents/envelope.py:39-81`），但：
  - `Evidence`（`:26`）在生产代码里从来没有被实例化（grep `Evidence(` 只命中定义本身），`BaseAgent` 构造信封时也不传 `evidence`。所以 `agent_runs.evidence` 恒为 `[]`。审校 Finding 自己的 `evidence` 字段是另一回事，不受影响。
  - `contract_version` 和 `schema_version` 在 `to_agent_run_dict()` 里写死为 `"1.0"`（`:113-114`），不来自 Agent 配置。与此同时 `agents.schema_version` 列的默认值是 `'v1'`（`001_initial_schema.sql:90`），两边口径也不一样。

### 3. Schema 校验失败的重试顺序与规格相反

- **规格出处**：17.5。
- **规格说**：第 1 次失败带错误信息重试；第 2 次失败换更严格的提示重试；第 3 次失败标 `schema_error`。
- **已修复（2026-09-29）**：第 2 次附第 1 次的错误，第 3 次附两次错误并加严格提示。
- **现状（修之前）**：`BaseAgent._build_prompt_for_retry`（`backend/agents/base.py:371-389`）第 2 次尝试加的是「严格遵守 Schema」的提醒，**不带**错误信息；到第 3 次才把前两次的错误附上。总尝试次数和最终标 `schema_error` 与规格一致，只是前两步的顺序反了。

### 4. `agents` 表里有三列没有读取方

- **规格出处**：3.3。
- **现状**：`temperature`、`top_p`、`max_input_tokens` 三列建了（`001_initial_schema.sql:83,87-88`），种子也写了 `temperature`（`003_seed_agents.sql:48,64,79` 等），但：
  - 实际温度来自 prompt 元数据的 `temperature_hint`（例如 `backend/agents/checkers.py:107`、`draft_revisor.py:121`），不读库。解析器查 `agents` 表时不选这两列（`backend/models/resolver.py:178-186`）。
  - `top_p` 在 `agents/`、`workflows/`、`services/` 里没有任何地方传进请求（`CompletionRequest.top_p` 有定义，`backend/providers/base.py:125`，但没人赋值）。
  - `agents.max_input_tokens` 没有读取方，上下文预算实际来自 `capability_bindings.context_budget`。
  - 后果：用户在库里或将来在界面上改这三列，都不会生效。

### 5. 第 26 章接口清单的其他出入

规格列的路径与实际不同、但功能大体存在的，只记在这里，不单列：

| 规格路径 | 实际 | 出处 |
|---|---|---|
| `GET /api/projects/{id}/health` | `GET /api/projects/{id}/story-health` | `backend/api/inspector_router.py:912` |
| `POST /api/chat/actions/{action_type}` | `POST /api/chat/actions/execute`，外加 confirm / reject / patch | `backend/api/chat_router.py:694-740` |
| `GET /api/usage` | `GET /api/usage/summary` | `backend/api/inspector_router.py:1181` |

规格里没有、代码里新增的路由（知识库、设定导入、回收站、回退模型等）不在本文范围。

---

## 三、作者的决定（2026-09-29）

1. **定位是作者自用**，以规格书为准；增补规格第 0 章「目标变更为商业发布」的前提作废（增补开头已注明）。
2. **20 项差距按「对自用写作有没有用」取舍。** 已做：创作参数进生成链（一·9）、作者偏好读取侧（一·11）、命名一致性接入口（一·3，设定库那一半）、导入旧稿分章与「审校本章」提交路径（一·10）、AI 味规则层补不依赖基线的检查（一·7）、重试顺序（二·3）、11 个未实现 Agent 在界面上标明（二·1）。
3. **暂不做**：精写模式、圆桌、Agent Router、总编（一·1/2/4/5）——多写手并行成倍增加调用费，其余对一个人写作帮助有限；沙盒分支（一·12）、日志接口（一·13）、信封 evidence（二·2）、`agents` 表三列（二·4）；AI 味模型层（一·6）；命名的正文层检查（实测在十六万字真实网文上误报几百处，只做设定库那一半）。
4. **保持现状**：对话 / 创作合并成一个会话流（一·8），是有意的设计。
5. **正文偏短**先不处理：每章可以单独定目标字数，但同一目标下模型只写到六七成，补丁式修订也不扩写。
6. 仍未裁决、留给以后：StyleProfile 蒸馏由确定性代码做而非文风 Agent（与 29.1 字面不一致，符合 7.5）；21.1 / 21.2 的 MVP 清单与现状对不上，不能当进度表用。

---

## 待确认

- **13 条里的 `activity-log` 和 `usage/summary`** 是否带齐了 17.1 的信封字段，没有逐字段核对。
- 本文不求穷尽。第 3、7、8、17、18、27 章逐节看过；第 4–6、10–16、20、21、26、29 章抽查了能快速证伪的条目。看过但没发现差距的包括：快速模式 17 步的节点、8.3 的四个终止条件、抽卡候选、14.3 的九类事实冲突、12.3 停滞告警、11.4 按槽位设上下文预算、18.1 栏宽拖拽与持久化、4.5 意图分类、4.6 Action Cards。没看过的章节不代表没有差距。

---

## 四、作者的决定（2026-10-06）

1. **采用五类职责**：剧情规划、正文写作、综合审稿、定向修订、设定与记忆整理。角色数不再是完成度指标，多写手、总编、圆桌与自动 Agent Router 继续暂缓。
2. **新任务默认精简**：一次规划同时输出五份计划依据；一个写手完成正文；一次综合审稿给出意见与候选事实。有需处理的问题时才修订。完整且已确认的计划在生成阶段复用，不重复规划。
3. **专项由作者显式选择**：连续性、红线专项检查按需运行；字数、重复表达、规则检查等继续使用代码。当前未实现按章节难度自动决定专项。
4. **本机与 Key 两种整理方式并存**：`setting_structuring` 管设定整理，`extraction_structured` 管记忆提取与摘要；记忆系统页显式选择并保存，已有绑定不自动更换。本机 OpenAI 兼容服务无需伪造 Key，不自动安装模型，也不在失败后静默调用云端。
5. **兼容与确认边界不变**：保留旧 Agent ID、Crew 与检查点恢复；新任务与旧任务按流程配置分开执行。SQLite 是唯一事实源，State Manager 是唯一 Canon 写入口，草稿、聊天和候选事实都不能自动进入 Canon。
6. **验证结果另记**：本轮检查须实际执行后报告；本地桩只验证流程与记忆传递，不能证明真实小模型的文笔、提取准确率或百万字稳定性。

详细映射、配置步骤与边界见 [精简写作流程](compact-writing-workflow.md)。
