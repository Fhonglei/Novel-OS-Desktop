# 历史记录索引

这里是 29 份阶段报告、交接、审计、评审与实现记录，**原样保留，没有改写正文**。
搬进来时唯一的改动是把文内指向仓库文件的相对链接从 `../` 改成 `../../`，
好让链接在新位置仍然指对地方；文字里写的 `docs\xxx.md` 是当时的位置，没有改。

读之前要知道三件事：

1. **它们是某一时刻的快照。** 「待办」「未实现」「下一步」多半已经做完，测试数字全部过期
   （2026-09-29 `4373928` 时后端 `pytest --collect-only` 收集到 4419 项）。
2. **下表的「已过期 / 被推翻」一栏都给了依据**：取代它的文档、提交号，或当前代码位置。
   没写依据的地方就是没核实到，不代表结论仍然成立。
3. 文内大量链接指向 `.tmp/`、`backend/phase8_*.log`、`frontend/.tmp/` 下的验收证据。
   这些目录不入库，克隆下来的仓库里打不开，只在作者本机的工作区里可能还在。

权威依据始终是 [`../Novel-OS-Desktop-开发规格书.md`](../Novel-OS-Desktop-开发规格书.md)，
长期有效的文档见 [`../README.md`](../README.md)。

## 2026-10-08 工作台助手实施与验收

| 日期 | 文档 | 状态与范围 |
|---|---|---|
| 2026-10-08 | [工作台执行助手实施计划](2026-10-08-workspace-agent-implementation-plan.md) | 生产任务、恢复、审批与成果定位已接入；C01–C14 确定性场景通过，真实模型验收待指定配置与预算；批次状态见第9节 |
| 2026-10-08 | [工作台执行助手实施记录](2026-10-08-workspace-agent-progress.md) | 保留各次交接及失败记录；末节记录250项路由分类、业务/恢复证据、长篇性能和42实例 dry-run |
| 2026-10-26 | [正文写手纯文本输出计划](2026-10-26-prose-writer-plain-text-plan.md) | 已实施、待真实模型实测：输出额度按目标字数计算并进生成预检、纯文本 v2 模板、思考比例提示、截断断点续写；文末附实施结果与遗留风险 |

## 按主题查

| 想了解 | 看这几份 |
|---|---|
| 数据层、Canon 分层、FTS5、Checkpointer 为什么这样设计 | phase-1、phase-3、phase-4 |
| 模型层、Base URL 规范化、DPAPI、basetemp 为什么写死 | phase-2 |
| 对话模式、意图分发、Action Cards | phase-5、w21、w21b |
| 章节生成工作流、Jobs 控制面、中断与续跑 | w22、w22b、w23、phase-7、phase-11-handoff |
| 提交闭环、postcommit 为什么不用常驻 worker | phase-9 |
| 桌面打包、sidecar 退出、交付审计 | phase-11-report、final-product-audit |
| 界面改版的来龙去脉 | ui-redesign-mapping → ui-implementation-handoff → [`../mockup-migration.md`](../mockup-migration.md) |
| 浏览器模式 | web-mode-handoff（已并入规格 19.5） |
| 09 月的网页评审与整改 | ui-review-2026-09-06 → web-review-2026-09-08 → ui-ux-implementation-20260910 → ui-function-completion-20260912 / 20260913 |

## 按时间顺序

日期取自文内写明的日期；文内没写的，按 W 轮次顺序与引用关系推断，标「约」。

### 2026-08-13 至 08-17：Phase 0–10 逐阶段开发

| 日期 | 文档 | 主题 | 核心结论 | 已过期 / 被推翻（依据） |
|---|---|---|---|---|
| 08-13 | [phase-0-report.md](phase-0-report.md) | Phase 0 脚手架与技术验证 | 完成标准全部满足：sidecar 随机端口 + 启动令牌、遥测四处关闭、Fake Provider、Tauri 外壳；67 项 pytest、21 项端到端验证通过。含 `.ps1` 必须 UTF-8 带 BOM 等环境坑 | 「未执行任何 commit」：同日首次提交 `e3b606e`。「设计含 30 张表」是笔误，[phase-1-report](phase-1-report.md) 6.6 节更正为 37。第 6.4 节的「尚未实现」清单均已在后续阶段落地 |
| 08-13 | [phase-1-report.md](phase-1-report.md) | Phase 1 数据层 | 36 张业务表 + 迁移 checksum；FTS5 trigram，2 字查询改走 LIKE；StateManager 唯一 Canon 写入口；自定义 Checkpointer 过 LangGraph 接口测试。事务不能跨 `await`、trigram 的 2 字限制仍然有效 | 「postcommit worker 尚未实现、队列只积不消」：Phase 9 改为显式触发执行（[phase-9-report](phase-9-report.md) W30 第 4 节） |
| 08-13 | [phase-2-report.md](phase-2-report.md) | Phase 2 模型层 | 9 槽位（7 必需 2 可选）、四级解析不回退、DPAPI 密钥、真发请求的连接测试、`NovelOSCrewLLM`。`pytest.ini` 的 basetemp 为什么写死 D 盘且必须用正斜杠、`model_config` 不能作字段名，这两条的由来在这里 | 文中的 `providers/anthropic.py`、`providers/openai_compatible.py` 两个适配器已在 `57e07e3`（2026-08-26）删除，改由 `providers/litellm_provider.py` 统一调用。「`embed()` 没有调用方」已过期：现在由 `services/embedding_provider.py`、`api/memory_router.py` 调用 |
| 08-13 | [phase-3-report.md](phase-3-report.md) | Phase 3 Story Bible | 16 类资产严格契约、单表 + 类型化 JSON；Canon 无出边（不能降级，只能改或删）；`reference` 类不许成为 Canon | 「`narrative_lines` / `outlines` 表未使用」：Phase 6 起投影（迁移 008）。「批量确认留到 Phase 9」「facts 接口必然返回空」：由 Phase 9 的 Canon 确认与提交后闭环补上 |
| 08-13 | [phase-4-report.md](phase-4-report.md) | Phase 4 Context Builder | 10 类固定注入顺序、预算裁剪、`source_manifest` 构造期强制。附录 A 是 ContextPacket 相对 `phase-0-design.md` 的 10 处偏差，至今仍是对照设计与实现时的依据 | 「语义检索只留接口、没接 Chroma、恒为空」：真实 Chroma 适配器 `services/vector_index.py` 见 [phase-11-report](phase-11-report.md) 第 6.1 节（08-18），写作路径接上第 10 类来源见同文第 27 节（09-01）。对话模式的上下文包目前仍把语义检索标为 `deferred_phase`（`services/context_builder.py`） |
| 08-15 | [phase-completion-criteria.md](phase-completion-criteria.md) | Phase 5–11 完成标准 | 把规格第 22 章每个 Phase 的一行描述展开成可勾选标准，作用等同「Phase N 的 30.3 节」；自称不是规格书 | Phase 5–11 均已结束，本文不再用于验收。Phase 7「26.5 节 19 个接口」是计数错误，[phase-7-report](phase-7-report.md) 1.1 节按规格逐行裁定为 21 个。「通用标准」一节（如迁移不许 `ADD COLUMN`）仍与规格和 `CLAUDE.md` 一致 |
| 08-15 | [phase-5-report.md](phase-5-report.md) | Phase 5 AI Studio 对话模式 | 13 条标准：达标 10、部分达标 3。模式隔离、16 意图 + `unknown` 必须反问、15 种 Action Card、操作全走确认 | 意图分发与设定抽取是写死的占位、token 为常数、`agent_runs` 无生产写入：由 [w21-report](w21-report.md) 改成真实调用与记账。SSE 为 fake 分段：`0788647`（08-31）对话流式化取代。前端零改动：Phase 10 起补齐。6.12 节「`setting_extraction` 槽位名留档不改」被 W21 推翻，改为 `setting_structuring`。迁移 007 的 `ADD COLUMN` 债仍在（文件未改） |
| 约 08-15 | [phase-6-report.md](phase-6-report.md) | Phase 6 大纲系统（W19） | 5 条标准全部达标：三级大纲提案型 CRUD、大纲导演滚动近纲、卷纲修订确认、冷启动第 5/6 步、叙事线停滞告警。卷纲变更刻意不自动级联 | 两条技术债至今仍在：滚动更新的 `node_name` 仍是 `coldstart_outline`（`services/outline_director_service.py:408`），迁移 007 仍用 `ADD COLUMN`。测试数 1556 过期 |
| 约 08-15 | [w21-report.md](w21-report.md) | W21 Agent 真实调用与运行审计 | 意图分发、设定整理改为经注入 `ModelProvider` 的真实结构化调用；三类 token、成本进 `agent_runs`；槽位名统一为 `setting_structuring` | 测试数 1564 过期。遗留的「factory 经真实 resolver 构造生产 Provider 的集成测试」由 W23 的 `test_w23_chat_agent_factory_e2e.py` 补上（见 [w23-report](w23-report.md)） |
| 约 08-15 | [w21b-report.md](w21b-report.md) | W21b 四项验收缺陷修复 | 补两条架构守卫、删 BaseAgent 的测试兼容分支、删 OutlineDirector 的 fake model 默认值 | 测试数 1566 过期 |
| 约 08-15 | [w22-report.md](w22-report.md) | W22 Jobs 生命周期与 SSE 控制面 | jobs 写入边界、状态机、SSE 控制接口；没有执行器时相关接口按设计返回 503 | 「无 LangGraph 图、无执行器」：W23 起接入，W26 完成生产图（[phase-7-report](phase-7-report.md)） |
| 08-15 | [w22b-report.md](w22b-report.md) | W22b 补做轮 | 协作式取消、线程安全 pause、事件总线终态 latch、`list_unfinished()` 返回完整行；1609 passed | 「事件不持久化、不能回放」本身仍成立；回放需求后来改由 `agent_runs` 满足：`GET /api/jobs/{id}/node-events`（`c2067a9`，见 [`../mockup-migration.md`](../mockup-migration.md)「Agent 中心」一节） |
| 08-15 | [w23-report.md](w23-report.md) | W23（Phase 7 中段） | `ChapterWorkflowState`、8 节点主干、执行器、Planning Crew、负索引写入验证 | 风险 4「`main.py` 有 5 个 `NotWired*` 占位、跑任何节点都 503」：W26 接通完整生产图（[phase-7-report](phase-7-report.md)），当前 `main.py` 中已无 `NotWired` |
| 08-16 | [phase-7-report.md](phase-7-report.md) | Phase 7 快速模式生成（W25–W26） | 已完成：20 个具名节点的生产图、暂停/继续/取消/重跑/抽卡、人审中断恢复（负索引 -3/-4）、四条终止条件、三个命名 Crew；1986 passed。生产图止于人审，不写 Canon | 「Blueprint 只存在检查点里，没有持久化模型」：蓝图等产物已有读取与承接，见 `services/workflow_artifacts.py`（`6106967`）。「Roundtable 仅用于对话模式」：[ui-function-completion-20260913](ui-function-completion-20260913.md) 核实它没有任何生产入口（当前代码里 `RoundtableService` 只在 `services/roundtable_service.py` 定义、只被测试实例化） |
| 约 08-16 | [phase-8-report.md](phase-8-report.md) | Phase 8 审校与修订（事实归档） | RevisionPatch 只改 `draft_content`、E3 模型层不可用时不伪装 completed、CraftReference 阈值生效；2055 passed | 引用的 `backend/phase8_*.log` 不在仓库中 |
| 约 08-16 至 08-17 | [phase-9-report.md](phase-9-report.md) | Phase 9 提交与闭环（含 W30、W31） | 首轮判定「尚未完成」，W30/W31 收口后判定完成：原子提交、冲突项默认不勾选、提交后 10 项、`vector_outbox` 队列去重、迁移 012。**不引入常驻 worker** 的决定与理由在 W30 第 4 节，`backend/main.py`、`services/postcommit_service.py`、`api/commit_router.py` 的注释仍引用它 | 登记给 Phase 10 的三项遗留已全部落地：`main.py` 已注入 `MemoryPatchExtractorAdapter` 与 `NearTermOutlineUpdaterAdapter`（`0788647`），真实 Chroma 适配器 `services/vector_index.py`（Phase 11）。记忆补丁能逐项应用进 Canon 则晚到 `f3cbd50`（09-29） |
| 08-17 | [phase-10-report.md](phase-10-report.md) | Phase 10 桌面 UI（W32–W34） | 三栏工作台、主题、前端测试基座；模型设置、密钥边界、云端传输告知；向导与 AI Studio 接入 | W32 的占位表全部过期：各区后来陆续接通（[final-product-audit](final-product-audit.md) 列的未接入项，到 08-26 随设计稿迁移全部接上，见 [`../mockup-migration.md`](../mockup-migration.md)）。「不改迁移 001–011、不加 013」是当轮约束，迁移现已到 026 |

### 2026-08-18 至 08-20：Phase 11 与交付审计

| 日期 | 文档 | 主题 | 核心结论 | 已过期 / 被推翻（依据） |
|---|---|---|---|---|
| 08-18 | [phase-11-handoff.md](phase-11-handoff.md) | Phase 11 收尾交接 | 24.3 十七项：PASS 13、PARTIAL 2、MANUAL_REQUIRED 2。修复了「已取消任务续跑会把剩余节点真跑完」的状态机漏洞。第 4.4 节「探针输出别靠 PowerShell 管道看」的教训仍有效 | 4.3 节「零绑定下生成任务终态未测出」：生成入口已改为同步前置门禁，`services/chapter_operations_service.py` 的 `generation_readiness_gate.assert_ready_for()`（`57e07e3`）。第 8 节「不改迁移 001–012、不加 013、不做 git 写操作」是当轮约束，已不适用。全量数 2341 过期 |
| 08-18 起 | [phase-11-report.md](phase-11-report.md) | Phase 11 稳定性、归档与 RC 验收（持续追加到 09-01） | 第 7、14、18 节结论均为「项目未完成，不可宣称交付」：阶段 K 安装态 GUI 三十六项验收停在等用户授权，未执行。第 19–27 节是 08-30 至 09-01 的追加：第 31 个 Agent、对话流式化、设定库进向量索引、本机 embedding、槽位 10 接线 | 结论针对的是桌面安装态交付。此后浏览器模式成为主形态、桌面打包暂缓（规格 19.5、根 `CLAUDE.md`），所以「阶段 K 未执行」不再是当前主线的阻塞项，但也没有任何后续记录表明它已执行。第 12 节列的 12.2、12.7 等缺陷之后是否修复，本索引未核实。文内测试数字全部过期 |
| 08-19 | [final-product-audit.md](final-product-audit.md) | 交付级全面审计（后附预算修复与 08-20 批次） | 在「测试全绿」下查出 3 个 P0、6 个 P1 并修复（AI Studio 回复重复渲染、Blueprint 保存必然 422、向导生成后断头等）。核心教训：后端全量 + 组件测试通过不等于可用 | P3「后端有接口但前端未接入」清单（设定、大纲、上下文、后台任务、导出导入）已在 08-26 前随设计稿迁移接通（[`../mockup-migration.md`](../mockup-migration.md)「15 屏全部完成」）。「后端无读取 Blueprint 产物的接口」：见 `services/workflow_artifacts.py`（`6106967`）。第 10 节下一步 2（生成入口加 readiness 门禁）已做（同上 `57e07e3`） |

### 2026-08-22 至 08-29：界面改版、交接与浏览器模式

| 日期 | 文档 | 主题 | 核心结论 | 已过期 / 被推翻（依据） |
|---|---|---|---|---|
| 08-23 | [ui-redesign-mapping.md](ui-redesign-mapping.md) | 设计稿与现有功能的映射与裁决 | 正向 84 行、反向 24 行，收敛成 30 项工作；三处结构冲突的定稿（模型卡字段只留有真实数据源的、路由表两级结构、Agent 按 4 组平铺）；「没有数据源的字段一律删」的判定标准。第 10 章是 08-24 的落实记录 | 「代码改动仍未开始」已过期（第 10 章与后续交接）。「右坞 4 态」已扩为 5 态、「四组三十个 Agent」已是 31 个（第 31 个对话回复 Agent，`0788647`、迁移 019）。第 9 章「一处待办：AiDock 缺守卫」已补（`frontend/src/features/dock/AiDock.test.tsx` 第 658 行起） |
| 08-22 至 08-25 | [ui-implementation-handoff.md](ui-implementation-handoff.md) | UI 实施交接：阶段 0–14 | 桌面应用已存在，不要重写，把设计稿搬进已有 React 屏；红线、各阶段落地情况、`aiGating.test.ts` 守卫、握手早于就绪的发布级缺陷 | 第六节「各屏 React 现状」表已过期（[ai-handoff-prompt](ai-handoff-prompt.md) 明确说别照它判断进度）；设计稿迁移的最终状态见 [`../mockup-migration.md`](../mockup-migration.md)。基线 911 / 3060 过期 |
| 约 08-26 | [ai-handoff-prompt.md](ai-handoff-prompt.md) | 给接手 AI 的提示词 | 五条硬约束（Canon 闸门、未绑定即阻断、不硬编码不编造、手稿常驻、裁剪可见）、改 UI 的四个坑、写守卫的规矩、断言失败时该改哪边——这些至今有效 | 「P0：364 个文件从未提交」：08-26 已按工程 / 后端 / 前端 / 文档分四组提交（`d0120aa`、`57e07e3`、`139f8d0`、`505a251`）。P1 中栏候选条：`cecd134`；P1 Agent 工作流时间线：`c2067a9`；P2 代码分割：`fc3396d`。「dev 模式拿不到令牌，改布局必须 `tauri build` 后用 CDP 量」：浏览器模式（`0788647`）与 vite 代理注入令牌（`7997e4d`）之后已不需要，见规格 19.5 与根 `CLAUDE.md`。「四组 30 个 Agent」→ 31 个。基线 969 / 3068 过期 |
| 08-26 至 08-29 | [web-mode-handoff.md](web-mode-handoff.md) | 浏览器模式交接（本机自用） | 前端本就是网页，只需脱壳：新增 `web_main.py` 同源端出前端、令牌注入页面；三条硬约束（不改 CORS 白名单、不动 `PUBLIC_PATHS`、只绑 127.0.0.1）；08-29 补了导出件下载与令牌失效文案 | 已实现（`backend/web_main.py`，`0788647`），并已并入规格第 19.5 节；那里是现行说法。三条硬约束仍有效，`scripts/e2e/write_chapter.py` 仍引用本文的验收项。验收线「前端 ≥991、后端 ≥3078」过期 |

### 2026-09-06 至 09-13：网页评审与整改

| 日期 | 文档 | 主题 | 核心结论 | 已过期 / 被推翻（依据） |
|---|---|---|---|---|
| 09-06 | [ui-review-2026-09-06.md](ui-review-2026-09-06.md) | 浏览器模式实机评审（A/B/C 十条） | 每条都实机复现过：A 类说假话或点了没反应，B 类拦截没给去处，C 类同一事实显示成不同的数。文末「排除项」记了两条读代码读错、被复现拦住的误判 | 十条全部已修：A2 与 C2 `9bbeb5f`；A1 与 C3 `0981d08`、`48f8b78`；A3 `0a49506`；B1–B3 `668a520`；C1 `243af81`；A4 `fceeb61`、`9d0995f`。编号出处的补记见 `cf1c1de`。排除项仍值得读 |
| 09-08 | [web-review-2026-09-08.md](web-review-2026-09-08.md) | 网页版体验评审（综合 7/10，8 条待办） | 前 4 条都在正文边界上：切项目后留着上个项目的正文、保存中切章提前放行、卷章列表被挤成 0 高度、读取失败后仍可编辑 | 第 1–6 条按 `9909d4d` 的提交说明已修。第 7 条（专注模式没有可见的退出入口、Esc 连关两层）与第 8 条（设置页暴露工程文案）没有找到专门的修复提交；第 8 条举的「本轮 503 故障的根因」文案至今仍在 `frontend/src/features/settings/ModelSection.tsx` 第 542 行。09-10 记录里有焦点圈定与设置页收敛的改动，但其后 09-12 撤销了视觉改版，这两条现在是什么状态**未核实** |
| 09-10 至 09-11 | [ui-ux-implementation-20260910.md](ui-ux-implementation-20260910.md) | UI/UX 三批实施记录（含 09-12 更正） | 依据 09-10 网页审查报告做了三批：操作可信与流程不断、写作与审阅、管理页与配置；另修了乐观锁基线所有权等六处 | **文首自己声明以 09-12 记录为准**：「整体验收完成」的声明已撤回；导航、左栏折叠、右栏重组、字号与间距改版按用户要求撤销。表里保留的功能修复仍在，但视觉类条目不代表现状。所依据的 09-10 审查报告在 `.tmp/`，不在仓库中 |
| 09-12 | [ui-function-completion-20260912.md](ui-function-completion-20260912.md) | 功能整改与验收记录 | 用户要求恢复原 UI、先把功能做完；保留的功能补修（引用查看、人物关系维护、来源定位、大纲编辑与确认等）逐项有网页操作证据；明确「不能据此宣称功能全部完成」 | 测试数字（前端 1876、后端 4303）被 09-13 记录取代。所列「网页逐项验收缺口」中的备用模型失败切换，09-13 已补验 |
| 09-13 | [ui-function-completion-20260913.md](ui-function-completion-20260913.md) | 功能补齐与验收记录 | 零 CSS 改动。修了 Prompt「生效版本」对部分 Agent 根本不生效、Crew 路径无逐成员审计、伏笔与叙事线在设定列表看不见、备用模型面板跨任务残留、续跑登记不原子；前端 1886、后端 4358 | 「新增文件（`backend/prompt_versions.py`、9 份 Crew 模板）未入库」：已在 `6106967` 入库。「Roundtable 没有任何生产入口」至今仍成立（见上文 phase-7 一行） |
