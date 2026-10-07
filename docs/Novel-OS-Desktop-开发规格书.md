# Novel OS Desktop 开发规格书

本文档是交给 Claude Code 执行的唯一主规格。用户只需要把这一份文档交给 Claude Code；收到文档即代表已授权 Claude Code 按第 30 章开始 Phase 0，不需要用户再复制启动提示词，也不要一次生成整个项目。

本项目仅作者自用，不对外发行。第 25.1 节列出了因此可以放宽的要求。

**唯一开发工作区是 `D:\Novel-OS-Desktop`。** 无论 Claude Code 从哪个目录启动，都必须先创建或切换到这个目录再写任何项目文件。禁止在桌面、用户目录、临时目录或 C 盘另建项目副本。

LangGraph 与 CrewAI 的完整参考源码已迁到 `D:\Novel-OS-Desktop-vendor`。Claude Code 必须按第 9 章自动读取其中的 `ORIGIN.md` 与 `THIRD_PARTY_NOTICES.md`；用户不需要再单独提供这两个文档。框架源码只读，不属于项目工作区。

项目源码、Python 虚拟环境、`node_modules`、Rust 编译产物、依赖缓存、运行数据库、日志和备份都必须放在 D 盘。C 盘只允许继续调用已经安装好的 Python、Node、Git 等程序文件，以及 Windows 无法避免的少量系统组件。完整路径规则见第 25.2 节。

全文共 30 章。第 25 到 29 章是技术选型、API 清单、Agent ID 表、Prompt 规范、冷启动流程，这些是动手写代码前必须先看的落地细节。

---

## 0. 项目定位

**2026-10-06 作者决定：创作按五类职责组织，覆盖本规格旧的角色编制与默认调用安排。**
五类职责是剧情规划、正文写作、综合审稿、定向修订、设定与记忆整理。
新任务使用精简流程；旧 Agent、Crew 和检查点保留兼容，不以补齐 31 个角色为目标。
设定与记忆优先支持作者选择本机小模型，并保留 API Key 方式，不自动安装模型或静默切换云端。
实施与配置细则见 [精简写作流程](compact-writing-workflow.md)。本决定不改变作者确认、State Manager 与 SQLite 的权限和事实边界。

项目名称：Novel OS Desktop

只面向 Windows 的桌面应用。它不是网页应用，不是安卓应用，不是多端同步系统，也不是普通聊天机器人。

它是一个：

**AI 小说编辑部 + 小说数据库 + 智能创作流水线 + 长期记忆系统 + 强对话控制台 + 结构化设定库**

面向长篇网络小说作者，目标是支撑百万字级别长篇连载。

最终体验：

用户打开软件后，可以在一个专业桌面工作台中管理长篇小说、录入设定、查询设定、讨论剧情、生成章节、审校正文、修订内容、确认记忆更新，并持续维护小说 Canon。

用户既可以通过表单录入设定，也可以用自然语言告诉 AI 设定，由 AI 整理成结构化提案，确认后写入设定库。

---

## 1. 最高原则

1. 只开发 Windows 桌面版。
2. 不开发安卓端、独立浏览器版、多端同步。
3. 不使用 Electron，优先使用 Tauri。
4. 最终交付目标是 Windows 可安装桌面软件。
5. 必须分阶段开发，每个阶段必须可运行、可测试、可继续扩展。
6. 项目核心是多 Agent 小说编辑部，不是单一 AI 续写。
7. 对话模式必须足够强，成为整个软件的自然语言控制台。
8. 设定库必须是一等核心功能，不得只依赖聊天上下文。
9. LangGraph 是唯一全局编排器，负责流程、状态、分支、恢复、预算、审批节点和 Canon 提交。
10. CrewAI 只用于特定节点内部的多角色协作。
11. State Manager 是唯一 Canon 写入口。
12. Agent 只能输出结构化结果、审稿意见或变更提案，不能直接修改正式数据库 Canon。
13. 草稿不是事实。只有用户确认后的章节修订才能成为 Canon。
14. SQLite 是唯一事实源。向量数据库只是可删除、可重建的检索索引。
15. 不允许硬编码 API Key、供应商或具体模型。
16. 用户必须能在 UI 中填写自己的 Key，并为不同 Agent、能力槽位或工作流选择模型。
17. 对话、头脑风暴、圆桌讨论、自然语言设定输入都不能自动污染小说记忆。

---

## 2. Windows 桌面架构

目标形态：NovelOS.exe 或 Windows 安装包。

```text
Tauri Desktop
├── React + TypeScript 前端
├── Windows 原生桌面窗口
├── 本地 IPC / 随机 localhost 端口 + 启动令牌
└── Python Sidecar Backend
    ├── FastAPI
    ├── Durable Job Worker
    ├── LangGraph Workflow Engine
    ├── CrewAI Agent Collaboration
    ├── Model Provider Adapters
    ├── SQLite + FTS5
    ├── Chroma，可选后续引入
    └── Local AI Style Detector，可选后续引入
```

后端目录结构：

```text
backend/
├── main.py
├── api/
├── agents/
├── workflows/
├── database/
├── models/
├── memory/
├── prompts/
├── providers/
├── schemas/
├── services/
├── tests/
└── utils/
```

前端目录结构：

```text
frontend/
├── src/
│   ├── app/
│   ├── components/
│   ├── layouts/
│   ├── pages/
│   ├── features/
│   ├── services/
│   ├── stores/
│   ├── types/
│   └── styles/
└── package.json
```

---

## 3. 模型配置系统

系统不得指定默认模型。用户必须自己配置：

- Provider
- API Key
- Base URL
- 模型名称
- 上下文长度
- 是否支持结构化输出
- 是否支持流式输出
- 是否支持 embedding
- 价格信息，可选

支持 Provider 类型：

- Anthropic API
- DeepSeek API
- OpenAI API
- OpenAI-compatible API
- 本地模型服务，预留
- 自定义 Provider，预留

API Key 要求：

- 开发环境可使用 .env。
- 生产环境必须存入 Windows Credential Manager 或 DPAPI。
- React 前端不得接触明文 Key。
- Agent 日志不得记录完整 Key。
- UI 中只显示 Key 是否已配置，不显示明文。

### 3.1 能力槽位

| 槽位 | 用途 |
| --- | --- |
| conversation_reasoning | 对话、问设定、剧情讨论、自然语言控制 |
| setting_structuring | 自然语言设定整理、结构化设定提案 |
| creative_longform | 正文生成、风格精修、关键修订 |
| planning_reasoning | 总编判断、剧情规划、人物逻辑、世界观冲突 |
| review_reasoning | 文学审核、风格审核、人物行为审核 |
| extraction_structured | 记忆提取、伏笔扫描、摘要、实体抽取 |
| continuity_check | 连续性检查、事实冲突检查 |
| ai_style_detection | AI 味检测 |
| embedding | 向量检索 |

### 3.2 模型解析优先级

1. 本次任务临时指定模型
2. 当前 Agent 独立绑定模型
3. Agent 所属能力槽位绑定模型
4. 都没有配置时，阻止运行并提示用户配置模型

禁止：

- 自动使用内置默认模型
- 静默切换模型
- Agent 找不到模型时继续运行
- 前端直接持有 API Key
- 日志记录明文 Key

### 3.3 Agent 配置字段

```text
agent_id
agent_name
capability_slot
assigned_model_id
allow_user_override
requires_structured_output
requires_streaming
max_input_tokens
max_output_tokens
max_cost
max_retries
temperature
top_p
prompt_version
schema_version
```

### 3.4 模型兼容性校验

- Agent 需要结构化输出但模型不支持时，UI 必须警告。
- 模型不支持流式输出时，创作模式仍可运行，但禁用流式显示。
- 模型上下文长度不足时，Context Builder 必须压缩上下文或阻止任务。
- embedding 模型维度变化时，必须重建向量索引。
- Provider 连接失败必须在任务开始前提示，不得运行到一半才失败。

### 3.5 相关数据表

```text
model_providers
model_configs
capability_bindings
agent_model_bindings
agent_run_overrides
model_test_results
```

### 3.6 运行记录字段

```text
provider
model_name
model_config_id
capability_slot
agent_id
prompt_version
schema_version
input_tokens
output_tokens
cached_tokens
cost
duration
success
error_type
```

---

## 4. 强对话模式 AI Studio

AI Studio 是软件核心入口之一，不是普通聊天页。它包含两种模式：对话模式与创作模式。

两种模式必须历史独立、状态独立、权限独立、可切换、可分别清空。

### 4.1 对话模式用途

- 和 AI 闲聊
- 用自然语言录入设定
- 问小说设定
- 查询人物状态
- 查询章节内容
- 查询伏笔
- 查询时间线
- 查询叙事线
- 查询世界规则
- 查询某个角色知道什么
- 讨论剧情走向
- 讨论人物行为是否合理
- 生成多个剧情候选
- 解释当前故事问题
- 总结某段正文
- 分析某章为什么不好看
- 帮用户找前文矛盾
- 把讨论结论保存为 Plan 或 Candidate 提案

### 4.2 对话模式只读能力

```text
查询 Story Bible
查询 Canon
查询 Plan
查询 Candidate
查询章节
查询 FTS5 全文
查询 Lorebook
查询叙事线
查询伏笔
查询 TruthEvent
查询 Review Findings
查询运行日志摘要
```

### 4.3 对话模式可触发操作（需用户确认）

```text
创建 Plan 提案
创建 Candidate 设定提案
创建章节目标草案
创建 Chapter Blueprint 草案
触发创作模式
触发审校工作流
触发润色工作流
触发重写选区工作流
触发 MemoryPatch 提取
打开 Canon 变更确认界面
```

### 4.4 对话模式禁止

- 自动生成整章正文
- 自动提交 Canon
- 自动修改正式设定
- 自动改写用户正文
- 自动污染小说长期记忆
- 绕过 State Manager

### 4.5 Intent Dispatcher 意图分类

```text
casual_chat
input_setting
ask_setting
query_character
query_chapter
query_foreshadow
query_timeline
brainstorm_plot
create_plan_proposal
create_candidate_proposal
start_chapter_creation
rewrite_selection
polish_selection
review_chapter
commit_canon_request
unknown
```

`unknown` 必须反问用户，不得猜测执行。

### 4.6 Action Cards

对话输出不能只是文本，必须支持结构化操作卡：

```text
查看人物详情
打开相关章节
保存为 Plan
保存为 Candidate
生成 3 个剧情方案
整理为角色设定
整理为世界规则
整理为伏笔
整理为红线
进入章节生成向导
审校当前章节
润色选中段落
重写选中段落
创建 Canon 变更提案
打开 Canon 变更确认界面
```

---

## 5. 设定输入方式

系统必须支持四种设定输入方式。

### 5.1 手动表单录入

用户在 Story Bible 中直接创建角色、地点、势力、世界规则、伏笔、红线、叙事线、风格档案。

### 5.2 自然语言录入

用户在 AI Studio 中用自然语言输入设定，由设定整理 Agent 抽取结构化字段，生成 Candidate 或 Plan 提案，用户确认后写入设定库。

示例输入：

```text
设定：主角林烬是被青岚宗放逐的前任少主，左眼有黑焰印记，真实血脉在第 50 章前不能暴露。
```

示例输出：

```text
Candidate 设定提案：
- 角色：林烬
- 身份：被青岚宗放逐的前任少主
- 外貌特征：左眼有黑焰印记
- 红线：真实血脉第 50 章前不能暴露
- 标签：林烬、青岚宗、黑焰、真实血脉
- 需要用户确认
```

### 5.3 批量导入

导入 TXT / Markdown 旧文，自动分章并提取角色、事件、伏笔、世界规则和叙事线提案。

### 5.4 创作后回写

用户确认章节后，Memory Agent 自动提取新增事实和状态变化，生成 Canon 变更提案。

---

## 6. 创作模式

进入条件：

- 用户明确说“创作下一章”
- 用户明确说“创作第 N 章”
- 用户点击“生成章节”或“生成正文草稿”
- 用户对选区执行扩写、润色、重写
- 用户从对话模式确认进入创作工作流

必须支持：

- 流式输出
- 暂停、继续、取消
- 重新运行当前节点
- 抽卡生成多个候选
- 人审、润色、重写
- 提交前 Canon 变更确认

规则：

- 所有 AI 修改必须先显示 diff，用户确认后才写入正文。
- 取消任务后保留草稿和运行日志，但不得提交 Canon。

---

## 7. 多 Agent 小说编辑部

**2026-10-06 更新：** 当前按第 0 章的五类职责组织。规划同时完成剧情、节奏、伏笔及设定约束，
综合审稿同时完成质量审阅与候选事实提取；连续性与红线专项由作者显式选择。
下列 7.1–7.4 角色表保留为历史职责与 Agent ID 对照，不是当前每章调用清单，也不要求逐个补齐。
7.5 权限规则继续生效，当前执行映射见 [精简写作流程](compact-writing-workflow.md)。

这是项目的核心。不允许简化为单一 AI 续写，也不允许把确定性逻辑做成 Agent。

每个 Agent 必须有：唯一 agent_id、职责、输入、输出契约、能力槽位、权限边界、失败处理策略。

### 7.1 规划与决策组

| Agent | 职责 | 输入 | 输出 | 能力槽位 |
| --- | --- | --- | --- | --- |
| 总编 Agent | 全局质量判断、决定是否进入下一阶段 | 故事健康报告、审校结论 | Decision + 理由 | planning_reasoning |
| 大纲导演 Agent | 维护三级大纲，滚动更新近纲 | 卷纲、已完成章节、叙事线状态 | OutlinePatch | planning_reasoning |
| 剧情策划 Agent | 设计本章事件链与冲突升级 | 近纲、人物状态、伏笔状态 | ChapterBlueprint | planning_reasoning |
| 人物 Agent | 维护人物动机、关系、成长曲线、知识状态 | 人物 Canon、近期章节 | CharacterPlan + 行为合理性意见 | planning_reasoning |
| 世界观 Agent | 维护世界规则一致性、力量体系、地理与势力 | 世界规则 Canon | WorldConstraint 列表 | planning_reasoning |
| 连载节奏 Agent | 控制爽点密度、章末钩子、情绪曲线 | 最近 N 章节奏数据 | PacingPlan | planning_reasoning |
| 伏笔 Agent | 埋设、追踪、到期提醒、回收校验 | 伏笔表、当前章节 | ForeshadowPlan + 到期告警 | extraction_structured |
| 叙事线 Agent | 维护明线暗线主线支线人物线感情线势力线 | 叙事线表 | NarrativeLineStatus | planning_reasoning |

### 7.2 写作组

| Agent | 职责 | 输出 | 能力槽位 |
| --- | --- | --- | --- |
| 骨架写手 Agent | 按 Blueprint 生成场景骨架 | SceneSkeleton | creative_longform |
| 正文写手 Agent | 快速模式下直接生成整章正文 | ChapterDraft | creative_longform |
| 对话专精写手 | 精写模式下负责对白 | 段落候选 | creative_longform |
| 动作场面写手 | 精写模式下负责战斗与动作 | 段落候选 | creative_longform |
| 心理描写写手 | 精写模式下负责内心与情绪 | 段落候选 | creative_longform |
| 环境氛围写手 | 精写模式下负责场景与氛围 | 段落候选 | creative_longform |
| 分镜整合 Agent | 合并多写手输出，统一视角与时序 | 整合后草稿 | creative_longform |
| 文风 Agent | 按 StyleProfile 统一语感与句式节奏 | 风格修订建议 | creative_longform |

### 7.3 审校组

| Agent | 职责 | 输出 | 能力槽位 |
| --- | --- | --- | --- |
| 读者视角审校 | 判断好不好看、是否想追更 | Findings | review_reasoning |
| 专业视角审校 | 判断结构、人物、逻辑、文学质量 | Findings | review_reasoning |
| 编辑视角审校 | 判断商业性、节奏、留存、章末钩子 | Findings | review_reasoning |
| 连续性 Agent | 检查与 Canon 的事实冲突 | 冲突 Findings | continuity_check |
| 红线检测 Agent | 检查是否违反用户设定的禁止项 | Blocker Findings | continuity_check |
| AI 味检测 Agent | 检测 AI 腔、模板化、重复句式 | 可执行整改项 | ai_style_detection |
| 命名归一化 Agent | 检测人名地名术语不一致 | 归一化建议 | extraction_structured |

### 7.4 记忆与后处理组

| Agent | 职责 | 输出 | 能力槽位 |
| --- | --- | --- | --- |
| 记忆 Agent | 提取新增事实与状态变化 | MemoryPatch | extraction_structured |
| 修订 Agent | 按 Findings 生成定点修订 | RevisionPatch + diff | creative_longform |
| 摘要 Agent | 生成章节摘要、卷摘要、滚动长摘要 | Summary | extraction_structured |
| 圆桌主持 Agent | 组织多 Agent 讨论并收敛结论 | RoundtableConclusion | planning_reasoning |
| 设定整理 Agent | 自然语言转结构化设定提案 | SettingProposal | setting_structuring |
| 意图分发 Agent | 判断用户输入意图 | Intent + 置信度 | conversation_reasoning |
| 对话回复 Agent | 把查到的数据与作者的话组织成回复 | ConversationReply | conversation_reasoning |
| Agent Router | 根据章节难度决定启用哪些 Agent | AgentPlan | planning_reasoning |

### 7.5 Agent 权限规则

- 所有 Agent 只能读取 Context Builder 提供的 ContextPacket，不得自行查库。
- 所有 Agent 输出必须通过 Schema 校验，校验失败按重试策略处理。
- 只有 State Manager 能写 Canon。
- Agent 不得互相直接调用，必须由 LangGraph 或 Crew 编排。
- 确定性任务（字数统计、章节编号、diff 计算、标签匹配、索引重建）必须用普通代码实现，不得做成 Agent。

---

## 8. 生成模式

### 8.1 快速模式（MVP 必做）

**2026-10-06 起，新任务默认采用以下精简流程，覆盖旧的 17 步调用安排：**

1. 确认本章目标，由 Context Builder 准备上下文。
2. 一次综合规划产出蓝图、节奏、伏笔与人物/世界约束；完整且已确认的计划可直接复用。
3. 蓝图通过校验后，一个写手生成整章正文。
4. 一次综合审稿产出意见与候选事实，代码运行字数、重复及其他确定性检查。
5. 作者显式选择时，再运行连续性、红线专项模型；不做自动难度调度。
6. 有必要且允许时定向修订并重新审稿，遵守修订轮数、预算和人审网关。
7. 作者确认本章后，由 State Manager 提交；执行摘要、记忆提案等后处理。

设定与记忆模型可独立选择本机服务或 API Key 服务。旧检查点继续使用原流程恢复，不能直接套用新图。

#### 8.1.1 旧流程对照（兼容保留）

以下 17 步只用于解释旧代码与检查点，不作为新任务默认配置：

```text
1  意图确认
2  Context Builder 组装 ContextPacket
3  大纲导演 Agent 更新近纲
4  剧情策划 Agent 产出 ChapterBlueprint
5  连载节奏 Agent 产出 PacingPlan
6  伏笔 Agent 产出 ForeshadowPlan
7  人物 Agent + 世界观 Agent 输出约束
8  质量网关：Blueprint 是否完整、是否违反红线
9  正文写手 Agent 生成 ChapterDraft
10 连续性 Agent + 红线检测 Agent 并行检查
11 三视角审校并行运行
12 AI 味检测 Agent 运行
13 汇总 Findings，区分 blocker 与 soft issue
14 有 blocker 则修订 Agent 生成 RevisionPatch，回到第 10 步，最多 N 轮
15 人审网关：用户查看草稿、Findings、diff
16 用户确认后 State Manager 原子提交
17 提交后闭环：摘要、MemoryPatch、伏笔状态、叙事线状态、vector_outbox
```

### 8.2 精写模式（后续阶段）

2026-10-06 作者决定继续暂缓多写手分工；以下仅保留早期设想，不属于本轮待补功能。

在第 9 步替换为：

```text
9a 骨架写手 Agent 生成 SceneSkeleton
9b 对话 / 动作 / 心理 / 环境四位专精写手并行生成段落候选
9c 分镜整合 Agent 合并，统一视角与时序
9d 文风 Agent 统一语感
```

### 8.3 循环终止条件

- 修订轮数达到上限
- 连续两轮 blocker 数量没有下降
- 用户主动中止
- 单章总 token 消耗超过预算上限

任何一条命中都必须停止循环并交给用户，不得无限重试。

---

## 9. LangGraph 与 CrewAI 边界

2026-10-06 补充：新任务的规划与综合审稿使用独立结构化模型调用，不默认启动 Crew；
以下 Crew 边界继续约束旧流程兼容代码与未来显式启用的协作节点。

- LangGraph 是唯一全局编排器，负责状态机、分支、循环、检查点、断点续跑。
- CrewAI 只能在单个 LangGraph 节点内部使用，用于多角色讨论与收敛。
- 禁止两者同时拥有全局流程控制权。
- 允许的 Crew：Planning Crew、Editorial Review Crew、Roundtable Crew。
- Crew 内部讨论必须有最大轮数限制和收敛输出契约。

### 9.1 四类网关

| 网关 | 位置 | 判定内容 | 失败处理 |
| --- | --- | --- | --- |
| 意图网关 | 流程入口 | 用户意图是否明确 | 反问用户 |
| 质量网关 | 规划后、审校后 | 结构完整性、Findings 严重度 | 进入修订循环 |
| 事实网关 | 提交前 | 是否与 Canon / TruthEvent 冲突 | 阻断提交 |
| 人审网关 | 提交前 | 用户是否确认 | 等待用户 |

### 9.2 检查点与续跑

- 每个节点执行前后写入 `workflow_checkpoints`。
- 应用崩溃或退出后，重启必须能列出未完成任务并支持续跑。
- 续跑必须从最后一个成功节点开始，不得重跑整章。

### 9.3 本地框架源码位置

两个框架的完整源码已下载到本地，供开发时查阅实现细节、调试和确认 API。

```text
D:\Novel-OS-Desktop-vendor\
├── ORIGIN.md                  版本、commit SHA、依赖清单、遥测说明、许可义务
├── THIRD_PARTY_NOTICES.md     两份 MIT 全文，自用项目仍保留
├── langgraph\                 langchain-ai/langgraph  1.2.11
│   └── commit 644815f9e5bc52ad8f7a5227a456227e9c3e639b
└── crewAI\                    crewAIInc/crewAI  crewai-core 1.15.15
    └── commit 27083f41319a7d71d4c65d541c558d79ad2a30a1
```

两者均为 MIT 许可。LangGraph 版权方 LangChain, Inc.，CrewAI 版权方 crewAI, Inc.

开始 Phase 0 之前，Claude Code 必须自动读取 `D:\Novel-OS-Desktop-vendor\ORIGIN.md` 和 `D:\Novel-OS-Desktop-vendor\THIRD_PARTY_NOTICES.md`，再读下面两个目录的源码确认 API。若任一路径不存在，立即停止并报告缺失路径，不得重新下载未知版本代替：

```text
langgraph\libs\langgraph\langgraph\graph\                       StateGraph 定义
langgraph\libs\langgraph\langgraph\types.py                     Interrupt / Command / interrupt()
langgraph\libs\langgraph\langgraph\pregel\                      执行引擎
langgraph\libs\checkpoint\langgraph\checkpoint\base\            Checkpointer 基类接口
langgraph\libs\checkpoint-sqlite\langgraph\checkpoint\sqlite\   SQLite saver 参考实现
crewAI\lib\crewai\src\crewai\crew.py                            Crew，memory 字段在 249 行
crewAI\lib\crewai\src\crewai\agent\                             Agent
crewAI\lib\crewai\src\crewai\task.py                            Task
crewAI\lib\crewai\src\crewai\process.py                         Process
crewAI\lib\crewai-core\src\crewai_core\telemetry.py             遥测，判定在 224 行
```

注意 `langgraph.checkpoint` 的基类不在 `libs/langgraph` 包内，而在独立的 `libs/checkpoint` 子包。自定义 Checkpointer 要继承的是那里的基类。

### 9.4 依赖引入方式

默认按正常 pip 依赖引入，不复制源码进 `backend/`：

```text
langgraph==1.2.11
langgraph-checkpoint==4.2.0
langgraph-checkpoint-sqlite==3.1.1
langgraph-prebuilt==1.1.0
crewai==1.15.15
```

`langgraph-checkpoint` 是 Checkpointer 基类所在的包，必须显式声明，不要只靠 langgraph 的传递依赖。
`langgraph-checkpoint-sqlite` 只用于阅读参考实现，运行时不用它建表，见第 9.6 节。

本地源码目录只作为参考资料，不进 git 仓库，不进安装包，在 `.gitignore` 中排除。

只有在确实需要修改框架行为、且无法通过继承或配置实现时，才允许把源码文件复制进 `backend/vendor/`。此时必须：

```text
backend/vendor/<包名>/
  LICENSE      原样照抄
  ORIGIN.md    仓库地址 + commit SHA + 抄了哪些文件 + 日期
  patches/     每处改动存成独立 patch，不直接改原文件
```

### 9.5 LangGraph 必须使用的能力

只用这些，不要引入 LangGraph 的其他抽象：

| 能力 | 用途 | 备注 |
| --- | --- | --- |
| `StateGraph` | 定义章节生成状态图 | 状态用 Pydantic 模型，不用裸 dict |
| 条件边 | 四类网关的分支判定 | 网关判定逻辑写普通函数，不做成 Agent |
| 循环边 | 修订循环 | 必须带第 8.3 节的终止条件 |
| Checkpointer | 断点续跑 | 见下方 9.6 |
| `interrupt` / 中断恢复 | 人审网关暂停等待用户 | 用户确认后从中断点恢复 |
| 流式输出 | 正文写手的 token 流 | 透传到前端 |
| 并行分支 | 三视角审校、连续性与红线并行 | 结果汇总为 Findings 列表 |

明确不使用：LangGraph Platform、LangSmith 云端追踪、`langgraph-cli`、`langgraph dev` 服务器、prebuilt 的 ReAct Agent。这些要么是云服务，要么与本项目的自定义 Agent 契约冲突。

如果 LangGraph 的 `langchain-core` 依赖引入了默认的模型客户端行为，一律绕过：所有模型调用必须经过本项目自己的 Model Provider Adapter 与能力槽位解析，不允许 LangGraph 或 langchain-core 自行决定用哪个模型。

### 9.6 Checkpointer 必须自己实现

**这是硬性要求。** 规格第 14 条原则规定 SQLite 是唯一事实源，`workflow_checkpoints` 是本项目自己的表。

- 不直接使用 `langgraph-checkpoint-sqlite` 的默认表结构。
- 实现自己的 Checkpointer 类，继承 LangGraph 的 checkpoint 基类接口，内部读写本项目的 `workflow_checkpoints` 表。
- `langgraph-checkpoint-sqlite` 只作为参考实现阅读，可以装但不直接用它建表。
- 理由：检查点必须和章节、任务、运行日志在同一个 SQLite 文件、同一套事务里，否则崩溃恢复会出现检查点与业务数据不一致。

### 9.7 CrewAI 使用边界

CrewAI 只在三个 LangGraph 节点内部使用：

| Crew | 所在节点 | 成员 | 最大轮数 | 收敛输出 |
| --- | --- | --- | --- | --- |
| Planning Crew | 章节规划节点 | 剧情策划、人物、世界观、连载节奏、伏笔、叙事线 | 3 | ChapterBlueprint |
| Editorial Review Crew | 审校节点 | 读者视角、专业视角、编辑视角 | 2 | Findings 列表 |
| Roundtable Crew | 对话模式的圆桌讨论 | 用户指定的若干 Agent | 用户可配，默认 3 | RoundtableConclusion |

使用 CrewAI 时的强制约束：

1. **禁用 CrewAI 的 Memory。** 显式写 `Crew(memory=False)`。该字段在 1.15.15 中默认已是 `False`（`crew.py:257`），但必须显式声明，防止未来版本改默认值。长期记忆由本项目的 Story Memory Engine 负责，CrewAI 不得建立自己的记忆存储。
2. **禁用 CrewAI 的 Knowledge 与 RAG。** 不使用 `knowledge_sources`。上下文只能来自 ContextPacket。
3. **不使用 CrewAI 的 Tools 让 Agent 自行查库。** Agent 只读 ContextPacket。若某 Crew 确实需要额外数据，由节点在调用 Crew 前一次性放进 ContextPacket。
4. **不使用 CrewAI 的 `Process.hierarchical` 自动管理者。** 编排权在 LangGraph，Crew 内部只用 `Process.sequential`。
5. **不让 Crew 写数据库。** Crew 输出结构化结果返回给 LangGraph 节点，由 State Manager 决定是否落库。
6. **Crew 的 LLM 必须显式注入。** 每个 Agent 的 `llm` 由本项目按 agent_id 与能力槽位解析后传入，不允许 CrewAI 读环境变量自行选模型。
7. **必须关闭遥测。** 见下方 9.8。
8. **Crew 输出必须过 Schema 校验。** 失败按第 17.5 节处理，不接受自由文本。

Crew 只是"让几个角色在一个节点内讨论一轮再收敛"的工具。它不是编排器，不是记忆系统，不是数据访问层。

### 9.8 遥测必须关闭

CrewAI 内置 OpenTelemetry 上报，默认开启，上报地址 `https://telemetry.crewai.com:4319/v1/traces`，判定逻辑在 `crewai_core/telemetry.py:224-225`。

本项目承诺数据不出本机，因此：

```python
# Python sidecar 启动入口最顶部，必须在 import crewai 之前
import os
os.environ["CREWAI_DISABLE_TELEMETRY"] = "true"
os.environ["OTEL_SDK_DISABLED"] = "true"
```

要求：

- 这两行必须在 `backend/main.py` 的最前面，早于任何 crewai 导入。
- 必须有一条测试断言遥测未发出（mock OTLP exporter，断言无调用）。
- 同时检查 LangGraph 侧：不设置 `LANGCHAIN_TRACING_V2`、`LANGSMITH_API_KEY` 等任何云端追踪变量。

### 9.9 打包体积风险

CrewAI 依赖树包含 `chromadb`、`lancedb`、`tokenizers`、`pdfplumber`、`openpyxl`、`opentelemetry` 全套，用 PyInstaller 打进 Tauri sidecar 后安装包会显著变大，量级可能到数百 MB。

Phase 0 必须实测这个数字并报告。Phase 11 打包时如果体积不可接受，按以下顺序处理：

```text
1  排除未使用的可选依赖，收窄 PyInstaller 的 hiddenimports
2  CrewAI 改为延迟导入，只在真正进入 Crew 节点时 import
3  若仍不可接受，把三个 Crew 换成自研的轻量圆桌循环（约 300 行），
   保留同样的输入输出契约，其余流程不变
```

第 3 条是预留退路，不是 MVP 任务。契约设计上要保证这个替换只影响三个节点内部实现。

### 9.10 版本锁定与升级

- 依赖版本必须精确锁定到上面给出的版本号，不用 `>=` 或 `^`。
- 升级框架前，必须先在 `Novel-OS-Desktop-vendor` 目录 `git pull` 更新源码，读 CHANGELOG 与 breaking changes，更新 `ORIGIN.md` 的 commit SHA。
- 升级后必须重跑第 24 章的全部工作流测试。
- 注意：开源项目可能中途更换许可证（如改为 BSL 或 Elastic License）。升级时必须重新检查 LICENSE 文件。本项目当前锁定的两个版本都是 MIT，这一点已确认。
- 如果新版本改为非 MIT 许可，不得升级，停在当前版本并向用户报告。



---

## 10. Story Bible 资产分类

必须支持以下 16 类资产，每类都有 `status` 字段，取值 `canon` / `plan` / `candidate`。

```text
1  角色
2  角色关系
3  角色知识状态
4  地点
5  势力与组织
6  世界规则与力量体系
7  物品与道具
8  术语与专有名词
9  时间线事件
10 伏笔
11 叙事线
12 红线与禁止项
13 风格档案 StyleProfile
14 作者偏好档案 AuthorPreferenceProfile
15 卷纲 / 近纲 / 单章纲
16 参考素材与灵感片段
```

### 10.1 三层数据分层

| 层 | 含义 | 写入方式 | 是否影响后续生成 |
| --- | --- | --- | --- |
| Canon | 已确认的事实 | 仅 State Manager，用户确认后 | 是，最高优先级 |
| Plan | 计划中的安排 | Agent 或用户创建 | 是，但可被推翻 |
| Candidate | 待确认提案 | Agent 生成 | 否，除非用户确认 |

草稿不是事实。未确认内容绝不能进入 Canon。

---

## 11. Lorebook 与 Context Builder

### 11.1 Lorebook 条目字段

```text
entry_id
title
content
tags            触发标签数组
weight          权重，决定注入优先级
scope           全局 / 卷 / 章节范围
always_on       是否常驻注入
max_tokens      单条注入上限
enabled
```

### 11.2 固定检索规则

必须按以下固定顺序与优先级注入，不得让模型自由决定：

```text
1  红线与禁止项           永远注入，不可裁剪
2  当前章节目标与单章纲   永远注入
3  标签命中的 Lorebook    按 weight 降序
4  always_on 的 Lorebook  按 weight 降序
5  本章出场角色 Canon     含知识状态
6  相关世界规则约束
7  到期或临近到期的伏笔
8  相关叙事线状态
9  滚动摘要 + 最近 N 章原文尾部
10 语义检索补充           可选，仅在预算有余时
11 作者选定的本章外部参考  独立标记 reference，按完整摘录取舍
```

标签命中优先于语义检索。语义检索只是补充，绝不能替代标签与 Canon。

**2026-10-07 资料串联补充：**第 11 项只读取作者明确关联至本章的知识资料，保留来源 ID、内容哈希与摘录，不升级为正式事实。资料更新或删除后，新任务排除失效关联，历史 ContextPacket 保持原快照。Lorebook 标记为 instruction，标签、常驻、语义和对话路径均须遵守卷/章作用范围；没有目标章节的对话只使用全局提醒。

**2026-10-07 摘要证据约束：**展示摘要与模型记忆分离。后续章节、卷级记忆、语义摘要检索和对话查询，只使用与已提交正文逐字匹配、保留完整段落或完整句子及相邻限定语的证据摘录。正文哈希、摘要哈希和核验版本不一致时证据失效。历史无证据摘要保留展示，但不得注入；上下文清单须显示未核验或已过期，并提供作者逐章重建摘要的入口，不能自动全书重跑。

核验只证明文字出处，不把人物猜测、传闻或模型推断提升为正式事实。综合审稿的明确矛盾应附两侧引用；候选事件的章内状态链须区分主体、宾语、属性与时间域，保留作者确认 Canon 的边界。实现与验证范围见 [摘要证据与连续性核对验收记录](audits/2026-10-07-grounded-memory-continuity.md)。

### 11.3 ContextPacket 契约

```text
packet_id
chapter_id
sections        每段含 source_type / source_id / content / token_count
total_tokens
budget_limit
truncated_sources   被裁剪的来源列表
source_manifest     完整来源清单，用于溯源
content_hash        用于缓存与复现
built_at
builder_version
```

### 11.4 预算规则

- 每个能力槽位可单独配置上下文预算上限。
- 超预算时按上面顺序从后往前裁剪，第 1 和第 2 项不可裁剪。
- 任何裁剪必须记录到 `truncated_sources`，并在 UI 可见。
- 摘要证据和语义检索条目按完整单位保留或丢弃，不能为凑预算截掉否定、猜测等限定语；卷级记忆自身长度限制也须记录裁剪。

---

## 12. 叙事线系统

### 12.1 线类型

```text
主线
支线
明线
暗线
人物线
感情线
势力线
伏笔线
爽点线
```

### 12.2 叙事线字段

```text
line_id
line_type
title
description
status          未启动 / 进行中 / 暂停 / 已收束 / 已废弃
current_stage
target_stage
last_active_chapter
stall_threshold    多少章未推进则告警
related_characters
related_foreshadows
```

### 12.3 停滞告警

任一进行中的线超过 `stall_threshold` 章未推进，必须在故事健康报告与 UI 中告警，并由大纲导演 Agent 在近纲中安排推进。

---

## 13. 三级大纲系统

| 层级 | 覆盖范围 | 更新频率 | 责任 Agent |
| --- | --- | --- | --- |
| 卷纲 | 一卷 20 到 50 章 | 卷开始时、卷中期修正 | 大纲导演 |
| 近纲 | 未来 5 到 10 章 | 每章提交后滚动更新 | 大纲导演 |
| 单章纲 | 当前 1 章 | 每章生成前 | 剧情策划 |

规则：

- 不允许一次性生成百万字全书细纲。
- 近纲必须滚动更新，允许根据已写内容修改未写计划。
- 卷纲变更需用户确认。

---

## 14. 事实级校验：TruthEvent 与 FactAssertion

这是长篇不崩的关键。不能只靠语义检索判断矛盾。

### 14.1 TruthEvent 字段

```text
event_id
chapter_id
scene_index
event_type       状态变化 / 关系变化 / 获得物品 / 失去物品 / 知晓信息 / 死亡 / 位置移动 / 能力提升 / 誓约 / 背叛
subject_id       主体角色或实体
object_id        受体，可空
predicate        动作或谓词
value_before
value_after
caused_by        上游 event_id 数组，构成因果链
timeline_position
confidence
source_span      正文中的字符区间
status           canon / candidate
```

### 14.2 FactAssertion 字段

```text
assertion_id
entity_id
attribute        如 所在位置 / 是否存活 / 修为等级 / 是否知道真实血脉
value
valid_from_chapter
valid_to_chapter   空表示仍然有效
derived_from       TruthEvent 数组
status
```

### 14.3 可检测的问题类型

```text
死人复活
物品既失去又使用
角色同时在两地
角色知道自己不该知道的信息
能力等级倒退且无解释
关系变化无因果来源
誓约或红线被违反
时间线顺序矛盾
伏笔已回收但仍被当作未回收
```

### 14.4 校验时机

- 章节草稿生成后，连续性 Agent 提取本章 TruthEvent，与现有 FactAssertion 比对。
- 冲突分为 blocker 与 soft issue。blocker 必须阻断提交。
- 用户可手动标记为“有意为之”，此时记录例外原因，不再重复告警。

---

## 15. AI 味检测

必须输出可执行整改项，不允许只给一个分数。

### 15.1 三层检测

| 层 | 方法 | 是否需要模型 |
| --- | --- | --- |
| 规则层 | 高频套话词表、句长方差、段落长度方差、重复句式、四字成语密度、排比滥用、总结句滥用 | 否 |
| 统计层 | 与用户 StyleProfile 的偏离度、与前 N 章的相似度、词汇丰富度 | 否 |
| 模型层 | 由 ai_style_detection 槽位模型给出段落级判断与改写建议 | 是 |

### 15.2 降级策略

未绑定 ai_style_detection 槽位时，只运行规则层与统计层，并在 UI 明确提示“模型层未启用”。禁止静默跳过。

### 15.3 输出格式

```text
overall_note        文字说明，不是唯一分数
issues[]
  span            正文字符区间
  issue_type      套话 / 句式重复 / 情绪直白 / 描写空洞 / 总结腔 / 过度排比
  evidence        命中的具体文本
  suggestion      具体改法
  severity        blocker / major / minor
style_deviation     与 StyleProfile 的偏离说明
```

---

## 16. 提交后闭环

用户确认章节后，必须在同一事务内写入 Canon，然后异步执行以下后处理。每一项都要独立容错，单项失败不得回滚已提交的章节。

```text
1  生成章节摘要，更新卷摘要与滚动长摘要
2  提取 MemoryPatch，更新角色状态、关系、知识状态
3  更新伏笔状态，检查到期提醒
4  更新叙事线状态与 last_active_chapter
5  写入 TruthEvent 与 FactAssertion
6  更新节奏数据与情绪曲线
7  写入 vector_outbox，由后台任务异步更新 Chroma
8  更新故事健康报告
9  由大纲导演 Agent 滚动更新近纲
10 更新 AuthorPreferenceProfile，记录用户这次改了什么
```

失败项必须进入重试队列，并在 UI 的后台任务面板可见、可手动重跑。

---

## 17. Agent 输出契约

所有 Agent 输出必须是结构化 JSON，用 Pydantic 定义并做 Schema 校验。

### 17.1 统一信封字段

```text
agent_id
contract_version
schema_version
prompt_version
model_id            实际使用的模型
run_id
input_packet_hash
output              各 Agent 自己的载荷
evidence[]          支撑结论的来源引用
tokens_in
tokens_out
latency_ms
status              ok / schema_error / model_error / blocked
error_detail
created_at
```

### 17.2 Finding 字段

```text
finding_id
source_agent
category        逻辑 / 人物 / 节奏 / 文风 / 事实 / 红线 / AI味 / 命名
severity        blocker / major / minor
span            正文字符区间，可空
description
evidence        引用的 Canon 或前文
suggestion      具体修改建议
auto_fixable    是否可由修订 Agent 自动处理
```

不使用无法校准的百分制总分作为唯一门禁。门禁只看 blocker 数量与用户确认。

### 17.3 MemoryPatch 字段

```text
patch_id
chapter_id
adds[]          新增事实
updates[]       字段级更新，含 old_value 与 new_value
removes[]       失效事实
conflicts[]     与现有 Canon 冲突的项
requires_user_confirm
```

### 17.4 RevisionPatch 字段

```text
patch_id
based_on_findings[]
edits[]
  span
  original_text
  new_text
  reason
unresolved_findings[]
```

所有 RevisionPatch 必须以 diff 形式呈现，用户逐条或整体确认。

### 17.5 校验失败处理

```text
第 1 次 Schema 校验失败：附带错误信息重试
第 2 次失败：换更严格的输出提示重试
第 3 次失败：标记 schema_error，中止该节点，上报用户，不得伪造数据
```

---

## 18. 桌面 UI 设计

### 18.1 主界面：三栏工作台

```text
┌──────────────────────────────────────────────────────────────┐
│ 顶栏  项目名 | 卷/章切换 | 模型状态 | 任务状态 | 设置        │
├───────────┬──────────────────────────────┬───────────────────┤
│ 左栏      │ 中栏                         │ 右栏              │
│ 小说浏览器│ 章节编辑器 / AI Studio       │ AI 编辑部面板     │
│           │                              │                   │
│ 卷章树    │ 正文编辑区                   │ Findings 列表     │
│ 角色      │ 选区工具条                   │ 三视角审校        │
│ 地点      │ 流式生成区                   │ 事实冲突          │
│ 势力      │ 候选切换（抽卡）             │ AI 味整改项       │
│ 世界规则  │ diff 视图                    │ 伏笔到期提醒      │
│ 伏笔      │                              │ 叙事线状态        │
│ 叙事线    │                              │ 上下文来源清单    │
│ 红线      │                              │ 故事健康报告      │
│ 大纲      │                              │                   │
├───────────┴──────────────────────────────┴───────────────────┤
│ 底部控制台  运行日志 | 后台任务 | token 用量 | 错误           │
└──────────────────────────────────────────────────────────────┘
```

三栏宽度可拖拽，可折叠左右栏，布局状态本地持久化。

### 18.2 AI Studio 界面

```text
┌────────────────────────────────────────────────┐
│ [ 对话模式 ] [ 创作模式 ]      清空 | 导出     │
├────────────────────────────────────────────────┤
│ 消息流                                         │
│  用户消息                                      │
│  AI 回复                                       │
│   ├ 引用来源折叠区                             │
│   └ Action Cards 操作卡                        │
│  系统提示（意图不明确时的反问）                │
├────────────────────────────────────────────────┤
│ 输入框                                         │
│ [引用当前章] [引用选区] [引用角色] [引用大纲]  │
│ 模型：<用户已绑定的模型>   本轮临时切换 ▾      │
└────────────────────────────────────────────────┘
```

### 18.3 章节生成向导

```text
步骤 1  确认章节目标
步骤 2  查看并调整 ChapterBlueprint
步骤 3  查看节奏计划与伏笔计划
步骤 4  选择生成模式（快速 / 精写）与候选数量
步骤 5  流式生成，可暂停、取消、重跑节点
步骤 6  查看 Findings 与修订 diff
步骤 7  Canon 变更确认，提交
```

每一步都可回退，不允许一键黑盒生成后直接入库。

### 18.4 Canon 变更确认界面

```text
本章将写入的事实变更：
  ✓ 林烬  修为等级  炼气三层 → 炼气五层     来源：第 12 章 第 3 场景
  ✓ 林烬  所在位置  青岚城 → 黑风谷
  ✓ 林烬 与 苏挽  关系  陌生 → 结盟
  ! 冲突  苏挽在第 9 章被记为已离开黑风谷    [查看] [标记为有意为之] [修改]
  ✓ 伏笔  黑焰印记  状态  已埋设 → 已提示
[全选] [取消全选] [提交选中项] [放弃提交]
```

冲突项默认不勾选，必须用户显式处理。

### 18.5 模型设置界面

```text
Provider 管理
  + 添加 Provider    名称 | Base URL | API Key | 连接测试
能力槽位绑定
  conversation_reasoning     <未绑定>  [选择]
  setting_structuring        <未绑定>  [选择]
  creative_longform          <未绑定>  [选择]
  planning_reasoning         <未绑定>  [选择]
  review_reasoning           <未绑定>  [选择]
  extraction_structured      <未绑定>  [选择]
  continuity_check           <未绑定>  [选择]
  ai_style_detection         <未绑定>  [选择，可留空]
  embedding                  <未绑定>  [选择，可留空]
Agent 级覆盖
  按 agent_id 单独指定模型，留空则继承能力槽位
```

未绑定必需槽位时，相关功能按钮置灰并提示需要先配置，不得静默失败或回退到任何内置模型。

### 18.6 视觉风格

- 默认深色主题，提供浅色主题切换。
- 圆角不超过 8px，不使用营销风格的大标题区块。
- 信息密度优先，一屏能看到足够多的内容。
- 适配 1366x768、1920x1080、2K，支持 Windows 高 DPI 缩放。
- 正文编辑区字体、字号、行距、单页宽度可调。
- 所有耗时操作必须有进度、可取消、有错误提示。
- 键盘可达，焦点可见，符合基本无障碍要求。

---

## 19. Windows 安全与运行要求

### 19.1 密钥

- 用户自行填写 API Key，程序不内置任何 Key、Provider 或模型名。
- 生产环境密钥存入 Windows Credential Manager 或用 DPAPI 加密后落盘。
- `.env` 仅用于开发环境。
- React 前端任何时候都不得持有明文密钥，调用一律经由后端。

### 19.2 本地服务

- Python sidecar 只监听 127.0.0.1，端口随机分配，不使用固定端口。
- 每次启动生成高熵启动令牌，前端所有请求必须携带该令牌。
- 进程随主窗口退出而终止，不留僵尸进程。

### 19.3 日志

- 不记录完整 API Key，只记录尾 4 位。
- 不记录完整小说正文与完整 prompt，只记录 hash、长度、来源清单。
- 日志文件本地滚动，可一键打开目录，可一键清空。

### 19.4 数据

- 所有数据默认本地存储，不上传任何服务器。
- 必须明确告知用户：调用云端模型时，相关小说内容会传输给该模型服务商。
- 支持项目导出与导入，支持自动本地备份与手动还原点。

### 19.5 浏览器模式（当前主形态）

桌面壳之外的第二条运行路径：`backend/web_main.py` 起一个本机服务，把前端
构建产物与 API 一起端出去，浏览器打开即写作。两条路**并存**，共用
`create_app()` 组装的同一个 FastAPI 应用；当前开发以浏览器模式为主线，
桌面打包暂缓，但 Tauri 入口（`main.py` 的握手协议）不得破坏。

与 19.2 的关系：那一节的实质约束是「只绑回环 + 每次启动换令牌 + 前端每个
请求带令牌」，浏览器模式全部继承。刻意的差异只有一条——**端口固定 8760**
（桌面模式随机）：用户要收藏地址、每天打开，随机端口无法收藏。端口被占用时
报错退出并给出查占用进程的命令，不允许静默换端口。

其余约定：

- 令牌注入在 `GET /` 返回的 HTML 里（`window.__NOVEL_OS_CONN__`），该页
  `Cache-Control: no-store`。令牌不进 URL、不进 localStorage、不进日志与响应头。
- 静态资源（`/`、`/index.html`、`/assets/*`、`/favicon.ico`）免令牌，由外层
  Starlette 路径分派实现；`/api/*` 与 `/health` 一个都不免。`PUBLIC_PATHS`
  保持空集，CORS 白名单不为浏览器模式增项（页面与接口同源，不产生跨源）。
- 多标签页防护双层：前端 BroadcastChannel 在场警告是预防，章节保存乐观锁
  `expected_updated_at`（不匹配回 409 `chapter_conflict`，整个请求拒绝）是兜底。
- 服务重启后旧页面令牌失效（403 `invalid_launch_token`），全局横幅引导刷新；
  关页前有未保存内容时 `beforeunload` 拦截确认，并用 keepalive 请求补一次保存。
- 入口两条：日常写作用 `scripts\serve-web.ps1`（构建产物 + 8760）；改前端代码
  用 `scripts\dev-web.ps1`（vite 5183 热更新，令牌经 `--token-env` 从环境变量
  交给后端、由 vite 代理注入转发请求头，全程不进浏览器）。
- **不得监听 0.0.0.0，也不提供改绑的开关。** 跨设备访问不是改一行 HOST 的事，
  而是 TLS、多用户会话、密钥方案（DPAPI 是单机单用户的）整套一起换——那是
  独立的立项决定，不允许顺手滑进去。

这一节的边界由 `backend/tests/test_web_mode.py` 以静态断言与实机 uvicorn
双重锁定。

---

## 20. 进阶优化项

按优先级排列，前 5 项建议尽早纳入。

| # | 优化 | 说明 | 优先级 |
| --- | --- | --- | --- |
| 1 | Agent Router 自适应编排 | 简单过渡章少跑 Agent，高潮章全量跑，按难度分级 | 高 |
| 2 | 滚动规划 + 故事健康检查 | 每 N 章生成健康报告：停滞线、未回收伏笔、节奏、人物缺席 | 高 |
| 3 | 固定 Lorebook 检索规则 | 标签优先，语义仅补充，见第 11 章 | 高 |
| 4 | 不把确定性组件做成 Agent | 统计、编号、diff、标签匹配用代码实现 | 高 |
| 5 | 场景级生成 | 以场景为最小单元生成与修订，降低单次上下文压力 | 高 |
| 6 | 沙盒分支 | 试写分支剧情，可比较、可采纳、可丢弃，不污染 Canon | 中 |
| 7 | 角色知识状态 | 显式建模每个角色知道什么，防止越权知情 | 中 |
| 8 | AuthorPreferenceProfile | 学习用户每次改稿的偏好，反哺文风 Agent | 中 |
| 9 | 分题材质量标准 | 玄幻、都市、悬疑、言情各有独立评判权重 | 中 |
| 10 | 百万字压力测试 | 用生成语料压测检索、上下文组装、DB 性能 | 中 |

---

## 21. MVP 范围

### 21.1 MVP 必须完成

```text
1  Tauri + React 桌面外壳，Python sidecar 随应用启动与退出
2  随机端口 + 启动令牌的本地通信
3  SQLite schema 与迁移机制
4  FTS5 全文检索
5  Provider 管理与连接测试
6  能力槽位绑定与 4 级模型解析
7  未绑定必需槽位时阻断并提示
8  项目、卷、章节的增删改查
9  Story Bible：角色、地点、势力、世界规则、伏笔、叙事线、红线、风格档案
10 Lorebook 标签 + 权重
11 Context Builder 与 ContextPacket，含来源清单与裁剪记录
12 AI Studio 对话模式，含意图分发与 Action Cards
13 自然语言设定录入与 SettingProposal 确认
14 三级大纲：卷纲、近纲、单章纲
15 快速模式章节生成全流程
16 规划组 Agent：大纲导演、剧情策划、人物、世界观、连载节奏、伏笔
17 正文写手 Agent，流式输出
18 审校组：三视角审校、连续性、红线检测、命名归一化
19 AI 味检测的规则层与统计层
20 Findings 汇总与 blocker / soft issue 区分
21 修订 Agent 与 diff 确认
22 State Manager 原子提交与 Canon 变更确认界面
23 提交后闭环：摘要、MemoryPatch、伏笔状态、叙事线状态、TruthEvent
24 三栏桌面工作台与底部控制台
25 workflow_checkpoints 与断点续跑
26 运行日志、token 用量统计、后台任务面板
27 项目导出导入与本地备份
```

### 21.2 MVP 暂缓

```text
精写模式的五写手并行
Chroma 语义检索
AI 味检测模型层
CrewAI 圆桌讨论
沙盒分支
分题材质量标准
故事健康报告的完整可视化
风格蒸馏
自定义工作流编辑器
```

暂缓项必须预留接口与数据字段，不得写成后续无法扩展的结构。

---

## 22. 开发阶段

| Phase | 目标 | 完成标准 |
| --- | --- | --- |
| 0 | 项目脚手架与技术验证 | Rust 工具链装好、Tauri 启动、sidecar 通信打通、随机端口 + 令牌可用、遥测已关闭并有测试证明 |
| 1 | 数据层 | SQLite schema、迁移、FTS5、State Manager 可用、自定义 Checkpointer 通过 LangGraph 接口测试 |
| 2 | 模型层 | Provider 管理、能力槽位、4 级解析、连接测试、Crew Agent 的 llm 显式注入可用 |
| 3 | Story Bible | 16 类资产 CRUD、Canon/Plan/Candidate 分层、项目创建与创作参数 |
| 4 | Context Builder | ContextPacket、固定注入顺序、预算裁剪、来源清单 |
| 5 | AI Studio 对话模式 | 意图分发、只读查询、Action Cards、设定录入、冷启动流程 |
| 6 | 大纲系统 | 三级大纲、滚动近纲更新 |
| 7 | 快速模式生成 | LangGraph 全流程、流式输出、检查点续跑、人审网关中断与恢复 |
| 8 | 审校与修订 | 三视角、连续性、红线、AI 味规则层、RevisionPatch、Editorial Review Crew 落地 |
| 9 | 提交与闭环 | 原子提交、Canon 确认界面、提交后 10 项后处理 |
| 10 | 桌面 UI 完善 | 三栏工作台、生成向导、控制台、主题、prompt 编辑器 |
| 11 | 稳定性与压测 | 百万字语料压测、错误恢复、导出导入、打包成可运行程序 |

Phase 0 到 9 是后端与流程为主，UI 可以先做能跑通的简易版本，Phase 10 再完善。

不允许跳阶段。每个 Phase 完成后必须可运行、可验证。

---

## 23. 每阶段交付格式

每个阶段结束时输出以下 7 项：

```text
1  本阶段完成的功能清单
2  新增或修改的文件清单，含路径
3  数据库变更与迁移脚本说明
4  如何运行与如何验证的具体步骤
5  已通过的测试与测试命令
6  已知问题与限制
7  下一阶段计划
```

### 23.1 错误处理规则

- 不允许静默失败。任何异常都要有用户可见的提示与日志记录。
- 模型调用失败按指数退避重试，最多 3 次，超时时间可配置。
- Schema 校验失败按第 17.5 节处理。
- 数据库写入必须用事务，失败回滚并保留草稿。
- 网络断开时保留本地草稿，恢复后可继续。
- 所有面向用户的错误信息必须是中文，说明发生了什么、可以怎么做。

---

## 24. 测试要求

### 24.1 必须有 Fake Provider

必须提供一个不调用任何真实网络的 Fake Provider，用于自动化测试：

- 返回可预测的固定内容与可预设的结构化 JSON
- 可模拟超时、限流、返回非法 JSON、返回空内容
- 所有 Agent 与工作流测试默认使用 Fake Provider
- CI 与本地测试不得依赖真实 API Key

### 24.2 测试层次

```text
单元测试   Context Builder 裁剪逻辑、Lorebook 标签匹配、diff 计算、Schema 校验
集成测试   State Manager 事务、提交后闭环、检查点续跑
工作流测试 快速模式全流程用 Fake Provider 跑通
UI 测试    关键交互：生成向导、Canon 确认、模型设置
压力测试   百万字语料下的检索、上下文组装、DB 查询性能
```

### 24.3 测试小说验收清单

用一部至少 30 章的测试小说验证：

```text
□ 人物设定前后一致，无性格漂移
□ 没有死人复活、物品复用、角色同时在两地
□ 角色不知道自己不该知道的信息
□ 埋下的伏笔都有记录，到期有提醒
□ 已回收伏笔不再被当作未回收
□ 叙事线状态正确，停滞线能告警
□ 章末有钩子，节奏数据符合 PacingPlan
□ 红线从未被违反
□ 命名统一，无同人异名
□ 应用崩溃重启后能续跑未完成任务
□ 删除 Chroma 目录后重建索引，功能不受影响
□ 未绑定模型时功能被正确阻断而不是报错崩溃
□ 导出导入后数据完整
□ CrewAI 与 LangGraph 均未向外发送任何遥测数据
□ 自定义 Checkpointer 读写的是本项目的 workflow_checkpoints 表
□ Crew 的 memory 与 knowledge 已禁用，Agent 无法绕过 ContextPacket 取数据
□ 章节实际字数在 chapter_word_tolerance 范围内
```

第 11 项是关键：SQLite 是唯一事实来源，Chroma 只是可删除、可重建的派生索引。

---

## 25. 技术选型与版本

自用项目，环境固定为本机，不考虑跨机器兼容。

| 层 | 选型 | 版本 | 说明 |
| --- | --- | --- | --- |
| 桌面外壳 | Tauri | 2.x | 需要先装 Rust 工具链，本机当前无 cargo |
| 前端框架 | React + TypeScript | React 18 或 19 | Vite 构建 |
| 前端状态 | Zustand | 最新稳定版 | 不用 Redux，项目规模不需要 |
| 前端路由 | React Router | 6.x | 或直接用状态切换，不强制 |
| 编辑器 | CodeMirror 6 或 Tiptap | 最新稳定版 | 需支持选区、diff 高亮、大文本性能 |
| 后端框架 | FastAPI | 最新稳定版 | 
| Python | CPython | 3.13.13 | 本机已装，路径见下 |
| 数据校验 | Pydantic | 2.11.9 到 2.12.x | CrewAI 要求 `>=2.11.9,<2.13` |
| 数据库 | SQLite | Python 内置 | 启用 WAL 模式与 FTS5 |
| 编排 | LangGraph | 1.2.11 | 见第 9 章 |
| 多角色 | CrewAI | 1.15.15 | 见第 9 章 |
| 打包 | PyInstaller | 最新稳定版 | sidecar 打成单 exe |
| Node | 已装 | v24.16.0 | 
| Git | 已装 | 2.53.0 | 

本机环境实测：

```text
Python   C:\Users\Honglei\AppData\Local\Programs\Python\Python313\python.exe   3.13.13
pip      26.1.2
Node     C:\Program Files\nodejs\node.exe   v24.16.0
Git      C:\Program Files\Git\cmd\git.exe   2.53.0
Cargo    未安装，Phase 0 第一步需先装 Rust 工具链
```

注意：`C:\Users\Honglei\AppData\Local\Microsoft\WindowsApps\python.exe` 是 Microsoft Store 的转发器，不要用它建虚拟环境，用上面的完整路径。

Python 依赖统一用虚拟环境管理，`backend/.venv`，用 `requirements.txt` 精确锁版本（不用 `>=`）。

### 25.1 自用简化

这个项目只给自己用，不发行。以下要求相应放宽：

| 项 | 原要求 | 自用放宽为 |
| --- | --- | --- |
| API Key 存储 | Windows Credential Manager / DPAPI | 允许用 DPAPI 加密的本地文件，简单可靠即可 |
| 代码签名 | 需要签名证书 | 不需要，允许 Windows SmartScreen 警告 |
| 安装包 | MSI / NSIS 安装程序 | 允许直接用 `tauri dev` 或免安装绿色目录 |
| 许可清单 | 完整依赖树 NOTICE | 保留 `THIRD_PARTY_NOTICES.md` 即可，不必生成完整树 |
| 应用内许可入口 | 必须有 | 可选 |
| 多分辨率适配 | 1366x768 / 1920x1080 / 2K | 只需适配本机实际分辨率，其余尽力而为 |
| 打包体积 | 需要优化 | 不敏感，几百 MB 可接受 |

不放宽的项（这些是功能正确性，与是否发行无关）：

- 不硬编码 API Key、Provider、模型名
- 关闭 CrewAI 遥测
- 日志不记录完整 Key
- SQLite 是唯一事实源
- 只有 State Manager 能写 Canon
- 草稿不是事实，未确认不进 Canon
- 所有 AI 修改先显示 diff
- 自定义 Checkpointer 对接本项目表

### 25.1.1 Provider Base URL 拼接规则

本项目要调用 Anthropic 兼容的第三方中转站，Base URL 的写法必须统一，否则会出现 404 被误报成"模型不存在"。

规则：

1. 配置里存的 Base URL 只写协议加主机，例如 `https://example.com`，末尾不加 `/`，也不加 `/v1`。
2. 请求路径由代码统一补全为 `/v1/messages`、`/v1/messages/count_tokens`。Base URL 与路径各自负责一段，不允许两边都带 `/v1`。
3. 写入前做一次规范化：去掉末尾 `/`，若结尾是 `/v1` 则去掉。保存后立即回读校验。
4. Provider 连通性自检不能只探测主机可达（`GET /` 返回 200 只说明网站活着）。必须真发一次 `POST /v1/messages` 并断言返回体里有 `content`。
5. 上游返回 404 时，错误提示要同时给出实际请求 URL，不能只说模型不可用。这是一类高频误诊来源。

### 25.2 固定 D 盘工作区与磁盘规则

以下路径是硬性配置，不是示例。Claude Code 不得自行改回 C 盘：

```text
PROJECT_ROOT   D:\Novel-OS-Desktop
VENDOR_ROOT    D:\Novel-OS-Desktop-vendor
RUNTIME_ROOT   D:\Novel-OS-Desktop-Data
TOOLING_ROOT   D:\Novel-OS-Desktop\.tooling
CACHE_ROOT     D:\Novel-OS-Desktop\.cache
BUILD_ROOT     D:\Novel-OS-Desktop\.build
TEMP_ROOT      D:\Novel-OS-Desktop\.tmp
```

目录职责：

```text
D:\Novel-OS-Desktop\
├── docs\                         本规格书、阶段设计记录、架构决策
├── scripts\dev-env.ps1           开发环境入口，设置下方环境变量
├── backend\.venv\                Python 虚拟环境
├── frontend\node_modules\        前端依赖；若脚手架放在根目录则用根目录 node_modules
├── .tooling\cargo\               Cargo 本体与 bin
├── .tooling\rustup\              Rust toolchains
├── .cache\pip\                   pip 缓存
├── .cache\npm\                   npm 缓存
├── .build\cargo-target\          Rust / Tauri 编译产物
├── .build\sidecar\               PyInstaller work 与 dist
└── .tmp\                          仅本项目构建时使用的临时文件

D:\Novel-OS-Desktop-Data\
├── novel_os.db                    SQLite 唯一事实库
├── indexes\                       Chroma 等可重建派生索引
├── logs\                          本地滚动日志
├── backups\                       自动备份与还原点
├── exports\                       用户主动导出的项目
└── secrets\                       DPAPI 加密后的本地密钥文件
```

Phase 0 必须创建 `scripts\dev-env.ps1`，每次开发、测试、构建前先执行。脚本至少在当前 PowerShell 进程内设置：

```powershell
$env:CARGO_HOME = 'D:\Novel-OS-Desktop\.tooling\cargo'
$env:RUSTUP_HOME = 'D:\Novel-OS-Desktop\.tooling\rustup'
$env:CARGO_TARGET_DIR = 'D:\Novel-OS-Desktop\.build\cargo-target'
$env:PIP_CACHE_DIR = 'D:\Novel-OS-Desktop\.cache\pip'
$env:npm_config_cache = 'D:\Novel-OS-Desktop\.cache\npm'
$env:TEMP = 'D:\Novel-OS-Desktop\.tmp'
$env:TMP = 'D:\Novel-OS-Desktop\.tmp'
$env:NOVEL_OS_DATA_DIR = 'D:\Novel-OS-Desktop-Data'
$env:PATH = "$env:CARGO_HOME\bin;$env:PATH"
```

规则：

1. 若 `D:` 不存在或可用空间不足 15 GiB，停止并向用户报告，不得自动回退到 C 盘。
2. 若未安装 Rust，先设置 `CARGO_HOME` 与 `RUSTUP_HOME`，再将 `rustup-init.exe` 下载到 `.tooling\downloads\`，使用 `--no-modify-path` 安装 stable minimal toolchain；不得先按默认路径安装到 `%USERPROFILE%\.cargo`。
3. Python 解释器可以从 C 盘现有安装调用，但 `.venv`、wheel、pip cache 必须在 D 盘。禁止使用 Microsoft Store 的 Python 转发器。
4. Node 可从 C 盘现有安装调用。前端统一使用 npm 和 `package-lock.json`，`node_modules` 与 npm cache 必须在 D 盘。
5. PyInstaller 必须显式指定 D 盘的 `--workpath`、`--distpath`、`--specpath`；Tauri/Rust 必须使用 `CARGO_TARGET_DIR`。
6. 业务数据库、索引、日志、备份、导出与 DPAPI 密文不得写入 `%APPDATA%`、`%LOCALAPPDATA%`、桌面或项目 git 目录，统一由 `NOVEL_OS_DATA_DIR` 定位。
7. Windows、WebView2、Python、Node、Git 等已安装程序不可避免的系统级小文件可以留在 C 盘；不得为它们复制一套安装。项目可控制的大文件一律在 D 盘。
8. `.tooling/`、`.cache/`、`.build/`、`.tmp/`、`.venv/`、`node_modules/` 和运行数据必须加入 `.gitignore`；规格书、锁文件、迁移脚本和测试必须进 git。
9. `D:\Novel-OS-Desktop-vendor` 始终只读，不复制进项目、不加入项目 git、不修改其中源码。
10. 第一次启动时把当前收到的规格书复制为 `D:\Novel-OS-Desktop\docs\Novel-OS-Desktop-开发规格书.md`，后续以该工作区副本为项目内依据；桌面副本只是交接入口。

---

## 26. 后端 API 接口清单

前后端契约。所有接口都在 `127.0.0.1:<随机端口>`，都必须校验启动令牌。所有耗时接口返回 `job_id`，前端用 SSE 或 WebSocket 订阅进度。

### 26.1 系统与模型

```text
GET    /health                          健康检查，返回版本与启动时间
GET    /api/providers                   列出已配置 Provider
POST   /api/providers                   新增 Provider
PUT    /api/providers/{id}              修改
DELETE /api/providers/{id}              删除
POST   /api/providers/{id}/test         连接测试，返回可用模型与延迟
GET    /api/models                      列出已配置模型
POST   /api/models                      新增模型配置
GET    /api/capability-bindings         列出能力槽位绑定
PUT    /api/capability-bindings/{slot}  绑定槽位到模型
GET    /api/agents                      列出全部 Agent 及其模型解析结果
PUT    /api/agents/{agent_id}/binding   Agent 级模型覆盖
GET    /api/readiness                   返回哪些功能因未绑定模型而不可用
```

### 26.2 项目与章节

```text
GET    /api/projects
POST   /api/projects
GET    /api/projects/{id}
PUT    /api/projects/{id}
POST   /api/projects/{id}/export
POST   /api/projects/import
POST   /api/projects/{id}/backup
GET    /api/projects/{id}/volumes
POST   /api/projects/{id}/volumes
GET    /api/volumes/{id}/chapters
POST   /api/volumes/{id}/chapters
GET    /api/chapters/{id}
PUT    /api/chapters/{id}              保存正文，用户手动编辑
DELETE /api/chapters/{id}
GET    /api/chapters/{id}/versions     章节历史版本
POST   /api/search                     FTS5 全文检索
```

### 26.3 Story Bible

```text
GET    /api/projects/{id}/bible/{asset_type}        asset_type 为第 10 章 16 类之一
POST   /api/projects/{id}/bible/{asset_type}
PUT    /api/bible/{asset_type}/{asset_id}
DELETE /api/bible/{asset_type}/{asset_id}
GET    /api/bible/{asset_type}/{asset_id}/history   变更历史
POST   /api/proposals/{id}/accept                   接受 Candidate 提案，转为 Canon
POST   /api/proposals/{id}/reject
GET    /api/projects/{id}/proposals                 待确认提案列表
GET    /api/projects/{id}/lorebook
POST   /api/projects/{id}/lorebook
PUT    /api/lorebook/{entry_id}
GET    /api/projects/{id}/outline                   三级大纲
PUT    /api/outline/{id}
GET    /api/projects/{id}/narrative-lines
GET    /api/projects/{id}/foreshadows
GET    /api/projects/{id}/health                    故事健康报告
GET    /api/characters/{id}/facts                   角色当前 FactAssertion
GET    /api/characters/{id}/knowledge                角色知识状态
```

### 26.4 AI Studio 对话

```text
POST   /api/chat/sessions                       新建会话，指定 mode 为 chat 或 create
GET    /api/chat/sessions                       列出会话
DELETE /api/chat/sessions/{id}
GET    /api/chat/sessions/{id}/messages
POST   /api/chat/sessions/{id}/messages         发送消息，返回 job_id
GET    /api/chat/sessions/{id}/stream           SSE 流式接收回复
POST   /api/chat/intent                         单独跑意图分类，调试用
POST   /api/chat/actions/{action_type}          执行 Action Card
```

### 26.5 创作与工作流

```text
POST   /api/chapters/{id}/generate               启动章节生成，返回 job_id
POST   /api/chapters/{id}/blueprint              单独生成或重算 ChapterBlueprint
PUT    /api/chapters/{id}/blueprint              用户手改 Blueprint
POST   /api/chapters/{id}/review                 单独触发审校
POST   /api/chapters/{id}/revise                 按 Findings 生成 RevisionPatch
POST   /api/selection/polish                     润色选区
POST   /api/selection/rewrite                    重写选区
POST   /api/selection/expand                     扩写选区
GET    /api/jobs                                 任务列表
GET    /api/jobs/{job_id}                        任务详情与当前节点
GET    /api/jobs/{job_id}/stream                 SSE 订阅进度与 token 流
POST   /api/jobs/{job_id}/pause
POST   /api/jobs/{job_id}/resume
POST   /api/jobs/{job_id}/cancel
POST   /api/jobs/{job_id}/rerun-node             重跑当前节点
POST   /api/jobs/{job_id}/resolve-interrupt      人审网关：提交用户决定
GET    /api/jobs/{job_id}/candidates             抽卡候选列表
GET    /api/jobs/{job_id}/findings               Findings 列表
GET    /api/jobs/{job_id}/context-packet         查看本次注入的上下文与来源清单
GET    /api/jobs/unfinished                      崩溃恢复：列出可续跑任务
POST   /api/jobs/{job_id}/resume-from-checkpoint 从检查点续跑
```

### 26.6 提交与闭环

```text
POST   /api/chapters/{id}/prepare-commit    返回待写入的 Canon 变更清单与冲突
POST   /api/chapters/{id}/commit            提交，body 含用户勾选的变更项
POST   /api/conflicts/{id}/mark-intentional 标记冲突为有意为之
GET    /api/postcommit-tasks                提交后闭环任务状态
POST   /api/postcommit-tasks/{id}/retry     重跑失败的闭环任务
```

### 26.7 日志与用量

```text
GET    /api/logs                    运行日志，支持按 job_id、agent_id 过滤
GET    /api/usage                   token 用量与成本统计
GET    /api/agent-runs/{run_id}     单次 Agent 运行详情，含信封字段
POST   /api/logs/clear
GET    /api/logs/open-folder        在资源管理器中打开日志目录
```

---

## 27. Agent ID 命名表

`agent_id` 是全局唯一标识，用于模型绑定、日志、运行记录。命名规则：全小写，下划线分隔，不含中文。

### 27.1 规划与决策组

```text
chief_editor            总编
outline_director        大纲导演
plot_planner            剧情策划
character_keeper        人物
worldbuilding_keeper    世界观
pacing_controller       连载节奏
foreshadow_tracker      伏笔
narrative_line_keeper   叙事线
```

### 27.2 写作组

```text
skeleton_writer         骨架写手
prose_writer            正文写手
dialogue_writer         对话专精写手
action_writer           动作场面写手
psychology_writer       心理描写写手
ambience_writer         环境氛围写手
scene_integrator        分镜整合
style_enforcer          文风
```

### 27.3 审校组

```text
reviewer_reader         读者视角审校
reviewer_professional   专业视角审校
reviewer_editor         编辑视角审校
continuity_checker      连续性
redline_checker         红线检测
ai_style_detector       AI 味检测
naming_normalizer       命名归一化
```

### 27.4 记忆与后处理组

```text
memory_extractor        记忆
reviser                 修订
summarizer              摘要
roundtable_host         圆桌主持
setting_structurer      设定整理
intent_dispatcher       意图分发
conversation_responder  对话回复
agent_router            Agent Router
```

共 31 个。第 7 章的表格是职责说明，本章是落地标识，两者必须一一对应。

`conversation_responder` 是后补的第 31 个（2026-08-30，迁移 019）。补它是因为
3.1 节给 `conversation_reasoning` 槽位定的职责有四项——对话、问设定、剧情讨论、
自然语言控制——而本章原先绑到该槽位的只有 `intent_dispatcher`，它的输出契约是
分类结果，没有任何字段能放一段回复。结果是四项里只有「自然语言控制」真正落地，
其余三项的回复退化成代码里的固定字符串：用户配好了模型，对话却每次回同一句话。

新增 Agent 时必须同时更新第 7 章表格和本章命名表，并在数据库的 Agent 注册表中插入记录。

---

## 28. Prompt 管理

### 28.1 存放方式

Prompt 不写在 Python 代码里，存为独立文件，便于单独修改和版本管理。

```text
backend/prompts/
├── chief_editor/
│   ├── v1.md
│   └── meta.yaml
├── prose_writer/
│   ├── v1.md
│   └── meta.yaml
├── ...每个 agent_id 一个目录
└── shared/
    ├── output_format_json.md      结构化输出的通用要求
    ├── redline_reminder.md        红线提醒的通用片段
    └── style_reminder.md          文风提醒的通用片段
```

`meta.yaml` 字段：

```text
agent_id
current_version        当前启用版本
versions               版本列表，每项含 version / created_at / note
requires_json_output   是否要求 JSON 输出
temperature_hint       建议温度，可被 Agent 配置覆盖
```

### 28.2 Prompt 文件结构

每个 prompt 文件用固定的段落结构，便于程序拼装：

```text
## ROLE
你是谁，什么职责

## INPUT
会收到哪些字段，各字段含义

## RULES
硬性约束，尤其是不能做什么

## OUTPUT
输出格式要求，JSON schema 说明

## EXAMPLES
1 到 2 个正例，必要时加 1 个反例
```

### 28.3 变量注入

用 `{{变量名}}` 占位，由 Context Builder 填充。禁止用 Python f-string 直接拼接正文内容，避免用户小说里的花括号引发错误。

必须支持的通用变量：

```text
{{context_packet}}       组装好的上下文
{{chapter_goal}}         本章目标
{{redlines}}             红线清单
{{style_profile}}        文风档案
{{output_schema}}        JSON Schema 文本
{{previous_findings}}    修订循环中的上一轮 Findings
```

### 28.4 版本与记录

- 每次 Agent 运行必须记录 `prompt_version`，见第 17.1 节。
- 修改 prompt 必须新建版本文件，不覆盖旧版本。
- UI 中提供 prompt 编辑器，可查看、编辑、切换版本、对比两个版本的输出差异。
- 切换 prompt 版本不影响已提交的章节。

### 28.5 禁止

- 不在 prompt 里写死模型名或 Provider
- 不在 prompt 里塞整本小说，上下文一律由 Context Builder 控制
- 不用 prompt 绕过 Schema 校验，"尽量返回 JSON" 这种说法不接受
- 不在 prompt 里写"你可以调用某个工具查数据库"，Agent 只读 ContextPacket

---

## 29. 冷启动与创作参数

### 29.1 新项目冷启动流程

第 8 章的流程假设已有前文和设定。全新项目从零开始时走这条路径：

```text
1  新建项目：填写书名、题材、预计总字数、单章目标字数
2  选择起点，三种方式任选：
   a  一句话故事种子，例如"被逐出宗门的少年靠残缺功法逆袭"
   b  已有设定文档，走第 5.3 节批量导入
   c  已有前几章旧文，走第 5.3 节导入并自动提取设定
3  设定整理 Agent 从种子扩写出初始 SettingProposal：
   主角、初始处境、核心冲突、世界规则骨架、初始红线
4  用户逐项确认，写入 Canon
5  大纲导演 Agent 生成第一卷卷纲，用户确认
6  大纲导演 Agent 生成前 5 章近纲，用户确认
7  用户提供或让 AI 生成 StyleProfile：
   a  用户粘贴 2000 字以上自己或喜欢的样章，由文风 Agent 蒸馏出档案
   b  或用户直接选择预设倾向（简洁 / 细腻 / 冷硬 / 轻松等）并手动微调
8  进入第 8 章的正常章节生成流程，从第 1 章开始
```

第 7 步可跳过，但跳过后 AI 味检测的统计层没有基线可比，只能跑规则层。UI 必须提示这一点。

### 29.2 项目级创作参数

新建项目时设定，之后可改。这些是普通配置项，不是 Agent 决策。

```text
genre                   题材，影响审校权重与节奏标准
target_total_words      预计总字数
chapter_target_words    单章目标字数，网文常见 2000 到 4000
chapter_word_tolerance  允许偏差，例如 ±20%
scenes_per_chapter      每章场景数建议范围，例如 2 到 4
hook_required           是否强制章末钩子
pov_mode                视角模式：第一人称 / 第三人称限制 / 第三人称全知
revision_max_rounds     修订循环上限，建议 2 到 3
candidate_count         抽卡默认候选数，建议 1 到 3
chapter_token_budget    单章总 token 预算上限
```

### 29.3 字数控制

字数是确定性任务，用代码统计，不做成 Agent（见第 7.5 节）。

- 生成后统计实际字数，超出 `chapter_word_tolerance` 时产生一条 minor Finding，不是 blocker。
- 严重超短（低于目标 50%）判为 blocker，说明写手没写完。
- 中文字数按字符数计，排除空白与常见标点。
- prompt 中把目标字数作为软约束给出，不要指望模型精确控制字数。

### 29.4 题材质量权重

第 20 章第 9 项的落地方式。每个题材一份权重配置：

```text
backend/config/genre_profiles/
├── xuanhuan.yaml       玄幻
├── urban.yaml          都市
├── mystery.yaml        悬疑
├── romance.yaml        言情
└── default.yaml        通用，未匹配时用这个
```

字段：

```text
genre_name
review_weights          三视角审校各自的权重
pacing_standard         爽点密度、章末钩子强度的期望区间
required_elements       该题材必须有的要素
common_pitfalls         该题材常见问题，注入审校 prompt
style_hints             语感倾向提示
```

MVP 阶段只做 `default.yaml`，其余留空文件与加载逻辑，后续加题材不用改代码。






---

## 30. 现在开始

### 30.1 Claude Code 收到本文档后的执行协议

用户把本文档交给 Claude Code，就是明确要求开始开发，不是要求再次评价方案。除非遇到第 30.4 节的阻断条件，不要反问“是否开始”，也不要让用户重新粘贴路径或启动提示词。

按以下顺序执行：

1. 检查 `D:` 存在且可用空间不少于 15 GiB。
2. 检查 `D:\Novel-OS-Desktop-vendor\ORIGIN.md`、`THIRD_PARTY_NOTICES.md`、`langgraph\`、`crewAI\` 是否存在；读取两个文档并核对第 9 章指定的源码位置。vendor 全程只读。
3. 检查 `D:\Novel-OS-Desktop`。若不存在则创建；若已存在则先读取现有文件、git 状态和项目指令，不覆盖、不删除用户已有工作。
4. 创建 `docs\`，把当前收到的本文档复制为 `docs\Novel-OS-Desktop-开发规格书.md`。如果工作区已有该文件且内容不同，保留两者并向用户报告差异，不静默覆盖。
5. 创建第 25.2 节规定的 D 盘目录和 `scripts\dev-env.ps1`，执行脚本后再运行所有安装、构建与测试命令。
6. 检查 Python 3.13.13、pip、Node、npm、Git、Rust、Cargo、MSVC Build Tools 和 WebView2。已可用的程序不重复安装。Rust/Cargo 缺失时按第 25.2 节安装到 D 盘；需要管理员权限或图形安装器时，给用户一条明确操作并在原地等待。
7. 初始化 git 仓库和 `.gitignore`，但除非用户明确要求，不执行 commit、push 或创建远程仓库。
8. 创建 `docs\phase-0-design.md`，写入第 30.2 节的 14 项设计。发现可自行确定的小问题时，采用本规格与既有技术栈最一致的保守默认值，并在设计记录中写清假设；不要因为非阻断问题停工。
9. 设计记录完成后不等待额外确认，继续实现 Phase 0：创建 Tauri + React + TypeScript 前端、FastAPI sidecar、随机端口与高熵启动令牌、健康检查、主窗口退出时清理 sidecar，以及 CrewAI 遥测关闭代码与测试。
10. 运行 Phase 0 全部测试和实际启动验证，修复自己引入的问题。失败项不得伪报通过。
11. 按第 23 章输出阶段报告，并同步保存到 `docs\phase-0-report.md`。此时停止，等待用户明确确认后才能进入 Phase 1。
12. 用户确认后逐阶段推进。每个 Phase 只实现第 22 章对应范围；阶段完成、测试通过并交付报告后暂停，等待下一阶段确认。

### 30.2 Phase 0 必须先落盘的 14 项设计

```text
1  完整项目目录结构
2  技术选型确认（对照第 25 章，列出实际调整及理由）
3  SQLite 完整表结构设计，含索引与外键
4  Canon / Plan / Candidate 的 status 字段落地方式
5  能力槽位与模型解析的数据模型
6  ContextPacket 与 Agent 输出信封的 Pydantic 定义草案
7  LangGraph 快速模式状态图节点与边的清单
8  自定义 Checkpointer 的接口设计，说明如何对接 workflow_checkpoints 表
9  三个 Crew 的构造方式，逐条说明第 9.7 节的 8 条约束如何落地
10 遥测关闭的具体代码位置与验证方式
11 Tauri 与 Python sidecar 的启动、通信、退出方案
12 随机端口 + 启动令牌的具体实现方案
13 Phase 0 的可运行验证步骤
14 风险最高的 3 个点与应对方案
```

### 30.3 Phase 0 完成标准

第 22 章 Phase 0 的条件必须全部满足，并额外验证：

- `scripts\dev-env.ps1` 生效，受控缓存和构建产物实际写在 D 盘。
- Tauri 窗口能启动并访问 sidecar 健康检查。
- sidecar 只绑定 `127.0.0.1` 随机端口；缺少或伪造启动令牌的请求被拒绝。
- 关闭主窗口后 sidecar 在规定超时内退出，无僵尸进程。
- `CREWAI_DISABLE_TELEMETRY` 与 `OTEL_SDK_DISABLED` 在导入 CrewAI 前设置，mock 测试断言无遥测调用。
- 开发和测试不需要真实 API Key，Fake Provider 可用。
- `git status` 中不包含 `.venv`、`node_modules`、缓存、构建产物、运行数据或 vendor 源码。

### 30.4 只有这些情况才阻断并询问用户

- D 盘不存在、可用空间少于 15 GiB或无法写入。
- 本地 vendor 路径缺失、commit 与 `ORIGIN.md` 不一致或许可证异常。
- 安装 Rust/MSVC/WebView2 需要管理员确认或图形界面操作。
- 工作区已有内容与本规格发生不可兼容冲突，继续会覆盖或删除用户文件。
- 两条规格互相矛盾，且不同选择会改变数据模型、用户正文或核心架构。
- 操作会删除数据、重写用户正文、修改 Canon、发送外部内容、产生费用或执行其他难以撤销的动作。

普通实现细节、文件命名、测试组织和局部 UI 布局不属于阻断条件，按现有约定自行选择并记录。

### 30.5 开发纪律

- 严格按 Phase 顺序推进，不跳步。
- 每个 Phase 结束交付第 23 章的 7 项内容，并把报告保存进 `docs\`。
- 修改已有文件时保留原有功能，不随意删除内容；遇到用户已有修改，基于它继续工作。
- 写完代码必须自己运行测试并修复错误，不把失败的代码伪装成完成。
- 任何涉及删除数据、重写用户正文、修改 Canon 的操作，都必须先给用户确认。
- 不内置任何 API Key、Provider 名称、模型名称。
- 面向用户的所有文案用中文。
- LangGraph 与 CrewAI 按第 9 章的边界使用，不扩大它们的职责范围。
- vendor 目录只读，不修改；本地源码不进项目 git 仓库。
- 所有项目可控的大文件按第 25.2 节放 D 盘，不得为了方便回退到 C 盘。
- 本项目自用，不发行。第 25.1 节列出的放宽项与不可放宽项必须执行。
