# UI / UX 分批实施记录（含 2026-09-12 更正）

依据：[2026-09-10 网页版审查报告](D:/Novel-OS-Desktop/.tmp/ui-audit-20260910/full-ui-review.md)。本稿于 2026-09-11 对照当前工作区、基线备份和已落盘检查记录整理。

**当前结论以 [2026-09-12 功能整改与验收记录](ui-function-completion-20260912.md) 为准。** 历史“整体验收完成”声明撤回：旧证据混有代码接线、自动测试和网页操作，不能相互替代。用户随后明确要求恢复原 UI，本轮导航、布局、字号与间距改版已经撤销。下面保留历史实现记录，并更正已证实失真的条目。

本轮未使用 personal-design-style、finesse-ui 或 see-image。界面恢复以本轮开始时的逐文件基线为准；既有未提交工作保留。

## 1. 基线与数据保护

- 开始实施前已保存 [baseline-status.txt](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/baseline-status.txt)、[baseline.patch](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/baseline.patch) 和 baseline 目录内逐文件副本；文件时间为 2026-09-10 21:43。
- 基线记录有 12 个已修改文件：App.tsx、lastPlace.test.tsx、ChapterContextProvider.tsx、ManuscriptPane.tsx 及其测试、useAutoSave.ts 及其测试、LeftRail.tsx、TopBar.tsx 及其测试、browser.css、wordCountCaliber.test.ts。当前 Git 差异包含这些原有工作，不能把全部差异都算作此次 UI 优化。
- 原有项目与章节联动、预览与编辑区分、自动保存及字数口径修正，是后续修改的输入。保留正文编辑、乐观锁、保存失败保护、版本比较、正文与设定的分别确认，以及多 Agent 路由与调用能力。
- 作品已保存的 4、5 稿候选配置继续有效；界面和后端候选数量范围保持 1–5，没有通过缩小上限丢弃既有设置。
- 候选切换后的旧意见使用 finding_supersessions 标记失效，不改写为“已解决”；空审校轮使用 finding_review_rounds 留痕。迁移 024 使用可重放旁表，归档兼容缺少新旁表的旧文件。
- 归档导入继续创建新项目并重映射项目域 ID；新增旁表引用必须属于同一归档，禁止借本机已有意见、任务或章节通过外键校验。相关写入在事务内失败回滚。
- [QA 清单](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/qa-inventory.md) 明确写入验证使用 runtime 子目录的独立数据库和本地模型桩。真实 8760 服务与用户数据库不能作为可清空的测试库。本次文档复核未读写真实数据库。

## 2. 第一批：操作可信、跳转正确、流程不断

|报告问题|复核结论与当前实现|代码入口|
|---|---|---|
|§一：同一章上下保存提示矛盾|属实。纸顶和底栏改为共用状态文案，区分未改动、保存中、已保存和失败；回归同时检查两处提示及保存内容。|[saveStatusText.ts](D:/Novel-OS-Desktop/frontend/src/features/manuscript/saveStatusText.ts)、[ManuscriptPane.tsx](D:/Novel-OS-Desktop/frontend/src/features/manuscript/ManuscriptPane.tsx)、[StatusLine.tsx](D:/Novel-OS-Desktop/frontend/src/layouts/StatusLine.tsx)|
|§一、§七：模型可解析被显示为 Agent 已完成|属实。分开呈现“配置：可运行”和“本次任务”，运行状态来自当前任务的角色与调用记录，保留完整角色名册。|[AgentCenter.tsx](D:/Novel-OS-Desktop/frontend/src/features/agents/AgentCenter.tsx)、[AgentCenterOverlay.tsx](D:/Novel-OS-Desktop/frontend/src/features/agents/AgentCenterOverlay.tsx)|
|§一、§七：改 Prompt、看费用跳错对象|属实。Prompt 入口传入 agentId，费用入口指定 usage 子页；关联覆盖层保留返回目标，向导去配置时保留实例与当前内容。|[OverlayRouter.tsx](D:/Novel-OS-Desktop/frontend/src/layouts/OverlayRouter.tsx)、[PromptsWorkspace.tsx](D:/Novel-OS-Desktop/frontend/src/features/prompts/PromptsWorkspace.tsx)|
|§一、§四：没有蓝图也可“完成”，编辑蓝图与生成任务脱节|属实。步骤完成取决于真实快照、蓝图 hash 与确认状态；生成请求携带 blueprint_job_id、blueprint_hash，后端校验并承接确认产物。|[ChapterWizard.tsx](D:/Novel-OS-Desktop/frontend/src/features/wizard/ChapterWizard.tsx)、[chapter_operations_service.py](D:/Novel-OS-Desktop/backend/services/chapter_operations_service.py)、[workflow_artifacts.py](D:/Novel-OS-Desktop/backend/services/workflow_artifacts.py)|
|§一：本轮生成参数只读、作品默认无有效入口|属实。本轮参数在生成确认页编辑，另存作品默认；明确区分临时覆盖与作品参数。|[ChapterWizard.tsx](D:/Novel-OS-Desktop/frontend/src/features/wizard/ChapterWizard.tsx)、[ProjectSettingsPanel.tsx](D:/Novel-OS-Desktop/frontend/src/features/settings/ProjectSettingsPanel.tsx)、[project_service.py](D:/Novel-OS-Desktop/backend/services/project_service.py)|
|§四：人审接口未形成可走通的前端路径|属实。向导提供接受当前稿、带意见再改、放弃本轮；提交包含当前候选及正文 hash，待服务端状态确认后继续。|[ChapterWizard.tsx](D:/Novel-OS-Desktop/frontend/src/features/wizard/ChapterWizard.tsx)、[wizardClient.ts](D:/Novel-OS-Desktop/frontend/src/services/wizardClient.ts)、[jobs_service.py](D:/Novel-OS-Desktop/backend/services/jobs_service.py)|
|§四：零设定变化不能确认正文|独立代码问题属实，原截图还同时受人审前置条件阻断。现在选中设定数为零时允许“只确认正文”，人审、冲突和版本校验继续生效。|[CanonConfirmPanel.tsx](D:/Novel-OS-Desktop/frontend/src/components/CanonConfirmPanel.tsx)、[commit_service.py](D:/Novel-OS-Desktop/backend/services/commit_service.py)|
|§四：切候选只清旧意见、不重审；重跑传 current|属实。切候选调用 restart_review，清理上一稿的人审状态并重新调度；失败重跑使用真实 current_node。旧意见及其修订失效后不再阻塞当前稿。|[jobs_service.py](D:/Novel-OS-Desktop/backend/services/jobs_service.py)、[executor.py](D:/Novel-OS-Desktop/backend/workflows/executor.py)、[finding_store.py](D:/Novel-OS-Desktop/backend/database/finding_store.py)、[revision_patch_service.py](D:/Novel-OS-Desktop/backend/services/revision_patch_service.py)|
|§四：正常审校结果退成 JSON|属实。优先读取 description，再兼容旧 message/detail；不把缺失字段直接当正常 JSON 文案展示。|[ChapterWizard.tsx](D:/Novel-OS-Desktop/frontend/src/features/wizard/ChapterWizard.tsx)|
|§七：默认助手丢 tags、意图、章节和选区，停止未接服务端|属实。默认路径传递结构化作用范围；协作停止先请求服务端取消，显示等待确认，保留完成与停止竞态的真实结果。|[AiDock.tsx](D:/Novel-OS-Desktop/frontend/src/features/dock/AiDock.tsx)、[chatClient.ts](D:/Novel-OS-Desktop/frontend/src/services/chatClient.ts)、[chat_router.py](D:/Novel-OS-Desktop/backend/api/chat_router.py)、[chat_turn_control.py](D:/Novel-OS-Desktop/backend/services/chat_turn_control.py)|
|§八：备用方案读取失败使面板消失|属实。失败保留原任务错误、查询错误、重试与操作出口，未将“正在查询”误当备用策略已经采用。|[FallbackGate.tsx](D:/Novel-OS-Desktop/frontend/src/features/wizard/FallbackGate.tsx)|
|§一、§十：浅色深底深字、主导航截断|属实。修正主题作用域与令牌，整理顶栏溢出入口和窄窗侧栏；保持现有深浅主题。已有四种视口/主题采样，不能据此宣称所有管理页对比度已全部合格。|[TopBar.tsx](D:/Novel-OS-Desktop/frontend/src/layouts/TopBar.tsx)、[DesktopShell.tsx](D:/Novel-OS-Desktop/frontend/src/layouts/DesktopShell.tsx)、[shell.css](D:/Novel-OS-Desktop/frontend/src/styles/shell.css)、[mockup.css](D:/Novel-OS-Desktop/frontend/src/styles/mockup.css)|
|§一、§九：缺价格主要显示确定零费用|属实。主要文案为“费用未完整计价”，补充已知费用、未计价次数；缺价列表可直达对应模型价格，空值与价格 0 保持不同语义。|[UsagePage.tsx](D:/Novel-OS-Desktop/frontend/src/features/settings/UsagePage.tsx)、[UsageTab.tsx](D:/Novel-OS-Desktop/frontend/src/features/console/UsageTab.tsx)、[ModelSettingsPanel.tsx](D:/Novel-OS-Desktop/frontend/src/features/settings/ModelSettingsPanel.tsx)|

## 3. 第二批：写作、候选、审阅与恢复

|报告问题|复核结论与当前实现|代码入口|
|---|---|---|
|§三：正文首屏受标题、目标和八个动作挤压|缩减纸顶层级，目标默认摘要并可展开，选区命令仅在有选区时出现；生成本章、续写与版本操作继续可达。现有采样正文起点约 217.25px。|[ManuscriptPane.tsx](D:/Novel-OS-Desktop/frontend/src/features/manuscript/ManuscriptPane.tsx)、[GoalChecklist.tsx](D:/Novel-OS-Desktop/frontend/src/features/manuscript/GoalChecklist.tsx)、[AiToolbar.tsx](D:/Novel-OS-Desktop/frontend/src/features/manuscript/AiToolbar.tsx)、[manuscript.css](D:/Novel-OS-Desktop/frontend/src/styles/manuscript.css)|
|§二、§三：当前章操作被侧栏和高级内容淹没|保留卷章、正文与助手；审阅默认只展开本章意见，其他内容按需打开；窄窗用可见开关切换侧面板，现有高级入口保留。|[DesktopShell.tsx](D:/Novel-OS-Desktop/frontend/src/layouts/DesktopShell.tsx)、[ReviewDock.tsx](D:/Novel-OS-Desktop/frontend/src/features/dock/ReviewDock.tsx)、[NavRail.tsx](D:/Novel-OS-Desktop/frontend/src/layouts/NavRail.tsx)|
|§四：缺统一问题数、无法从意见进入正文/修订|增加待处理与阻塞数量、严重度排序、来源与轮次筛选；意见可定位正文或打开关联修订。无法可靠定位时说明原因，不猜测偏移后改写正文。|[ReviewPanels.tsx](D:/Novel-OS-Desktop/frontend/src/features/inspector/ReviewPanels.tsx)、[FindingItem.tsx](D:/Novel-OS-Desktop/frontend/src/features/inspector/FindingItem.tsx)、[findingLocation.ts](D:/Novel-OS-Desktop/frontend/src/features/inspector/findingLocation.ts)、[RevisionPatchPanel.tsx](D:/Novel-OS-Desktop/frontend/src/features/phase8/RevisionPatchPanel.tsx)|
|§四：已检查无问题与未检查必须区分|保留审查矩阵。新增完整审校轮和意见持久化连接，使检查点产物能进入章节意见、首页待办及确认流程；最终后端全量通过。|[FindingMatrixPanel.tsx](D:/Novel-OS-Desktop/frontend/src/features/inspector/FindingMatrixPanel.tsx)、[workflow_finding_writer.py](D:/Novel-OS-Desktop/backend/services/workflow_finding_writer.py)、[finding_store.py](D:/Novel-OS-Desktop/backend/database/finding_store.py)、[inspector_router.py](D:/Novel-OS-Desktop/backend/api/inspector_router.py)|
|§四：候选与已有差异工具断开|候选选择继续使用真实候选和稿号；采用后重新审校。复用正文版本对照与逐条修订接受/拒绝；过期来源不能应用补丁，也不伪装成作者已拒绝。候选版本筛选已由 ReviewScopeFilters 接入意见队列和矩阵；旧“尚待决定”描述失效。|[CandidateCards.tsx](D:/Novel-OS-Desktop/frontend/src/features/wizard/CandidateCards.tsx)、[CandBar.tsx](D:/Novel-OS-Desktop/frontend/src/features/manuscript/CandBar.tsx)、[RevisionPatchPanel.tsx](D:/Novel-OS-Desktop/frontend/src/features/phase8/RevisionPatchPanel.tsx)|
|§四、§十一：离开向导后任务和草稿丢失|当前作品/章节的向导实例在配置跳转期间保留；重入时按真实任务快照恢复阶段。本章任务查找覆盖分页和失败/待启动状态，任务入口携带明确 jobId。|[OverlayRouter.tsx](D:/Novel-OS-Desktop/frontend/src/layouts/OverlayRouter.tsx)、[ChapterWizard.tsx](D:/Novel-OS-Desktop/frontend/src/features/wizard/ChapterWizard.tsx)、[chapterTaskClient.ts](D:/Novel-OS-Desktop/frontend/src/services/chapterTaskClient.ts)|
|§三、§十一：回到上次章节、预览/编辑与位置恢复|原有单击预览、双击/回车编辑继续保留，当前编辑章单击维持编辑。光标和外层滚动位置有持久化；首页恢复与保存门禁回归已通过，网页版窄屏检查无溢出。|[ChapterContextProvider.tsx](D:/Novel-OS-Desktop/frontend/src/features/chapter/ChapterContextProvider.tsx)、[cursorStorage.ts](D:/Novel-OS-Desktop/frontend/src/features/chapter/cursorStorage.ts)、[ManuscriptPane.tsx](D:/Novel-OS-Desktop/frontend/src/features/manuscript/ManuscriptPane.tsx)|
|§七：提案状态和“改一改”不完整|提案可编辑后再确认，接受/拒绝后同步终态与待确认数；助手显示当前章、选区和附加资料，保留正文操作与设定审批的差别。|[ProposalCard.tsx](D:/Novel-OS-Desktop/frontend/src/features/dock/ProposalCard.tsx)、[Composer.tsx](D:/Novel-OS-Desktop/frontend/src/features/dock/Composer.tsx)、[AiDock.tsx](D:/Novel-OS-Desktop/frontend/src/features/dock/AiDock.tsx)、[chat_action_service.py](D:/Novel-OS-Desktop/backend/services/chat_action_service.py)|
|§八：零来源称完整注入、历史上下文当本次准备|区分空上下文、完整注入和裁剪；展示最近一次任务及构建时间，片段与来源优先，分类零值与预算诊断按需展开。|[ContextReport.tsx](D:/Novel-OS-Desktop/frontend/src/features/context/ContextReport.tsx)、[ContextDock.tsx](D:/Novel-OS-Desktop/frontend/src/features/dock/ContextDock.tsx)|

## 4. 第三批：管理页面、资料与配置

|报告问题|复核结论与当前实现|代码入口|
|---|---|---|
|§五：长表单挤在空白主区旁的窄栏|原有宽表单与固定操作区保留。此前“没有详情对象时释放空间”不符合基线实现；本轮曾实现该布局调整，随后按用户恢复原 UI 的要求撤销，不能记为当前已完成。|[BibleOverlay.tsx](D:/Novel-OS-Desktop/frontend/src/features/browser/BibleOverlay.tsx)、[AssetForm.tsx](D:/Novel-OS-Desktop/frontend/src/features/browser/AssetForm.tsx)、[AssetDetailPane.tsx](D:/Novel-OS-Desktop/frontend/src/features/browser/AssetDetailPane.tsx)、[browser.css](D:/Novel-OS-Desktop/frontend/src/styles/browser.css)|
|§五：重复搜索、大纲搜索不生效|统一搜索及当前分类/全部范围；大纲标题、摘要和章节区间参与真实过滤。大纲行已接入打开章节与生成本章，并校验项目归属；旧“尚未接线”描述失效。|[BibleSearchResults.tsx](D:/Novel-OS-Desktop/frontend/src/features/browser/BibleSearchResults.tsx)、[BibleOverlay.tsx](D:/Novel-OS-Desktop/frontend/src/features/browser/BibleOverlay.tsx)、[OutlineList.tsx](D:/Novel-OS-Desktop/frontend/src/features/browser/OutlineList.tsx)|
|§五：手工/导入候选误跳当前章 Canon，“先放着”无恢复|建立作品级候选确认页，按 assetId 或 importSessionId 定位；导入历史提供查看/继续，停止、重试和本批候选入口保留，不依赖当前章最近任务筛选。|[AssetProposalsPanel.tsx](D:/Novel-OS-Desktop/frontend/src/features/browser/AssetProposalsPanel.tsx)、[SettingImportHistory.tsx](D:/Novel-OS-Desktop/frontend/src/features/browser/SettingImportHistory.tsx)、[SettingImportProgress.tsx](D:/Novel-OS-Desktop/frontend/src/features/browser/SettingImportProgress.tsx)、[bible_service.py](D:/Novel-OS-Desktop/backend/services/bible_service.py)|
|§六：知识库首屏像配置页，检索结果不能判断用途|库模型收进“库设置”；主区提供资料、搜索和导入。原文按需读取，保留标题/出处/片段，检索结果可打开原文并引用到对话或本章对话；按索引、库启用和模型状态判断可检索性。|[KnowledgePanel.tsx](D:/Novel-OS-Desktop/frontend/src/features/knowledge/KnowledgePanel.tsx)、[LibraryNav.tsx](D:/Novel-OS-Desktop/frontend/src/features/knowledge/LibraryNav.tsx)、[KnowledgeOriginal.tsx](D:/Novel-OS-Desktop/frontend/src/features/knowledge/KnowledgeOriginal.tsx)、[RetrievalTest.tsx](D:/Novel-OS-Desktop/frontend/src/features/knowledge/RetrievalTest.tsx)|
|§六：笔记/网址失败仍清空输入|清空跟随成功提交，失败保留输入与重试路径；打开原文与复制/引用均保留来源。|[SourceMenu.tsx](D:/Novel-OS-Desktop/frontend/src/features/knowledge/SourceMenu.tsx)、[knowledge_service.py](D:/Novel-OS-Desktop/backend/services/knowledge_service.py)|
|§六：创作基线名称与作用范围不清楚|“写作手法参考”调整为作品的“创作基线”，保留原有九组能力，通过作品设置与相关入口访问。|[CraftPanel.tsx](D:/Novel-OS-Desktop/frontend/src/features/phase8/CraftPanel.tsx)、[Phase8Workspace.tsx](D:/Novel-OS-Desktop/frontend/src/features/phase8/Phase8Workspace.tsx)、[ProjectSettingsPanel.tsx](D:/Novel-OS-Desktop/frontend/src/features/settings/ProjectSettingsPanel.tsx)|
|§六：文风档案缺样章、预览和版本流程|样章可从作品读取或手动提供；本人来源确认后先预览，再保存新版本，历史只读。已复核提取是本地统计，不调用模型，不应套云端 AI 门禁。|[StyleProfileWorkspace.tsx](D:/Novel-OS-Desktop/frontend/src/features/phase8/StyleProfileWorkspace.tsx)、[StyleProfilePanel.tsx](D:/Novel-OS-Desktop/frontend/src/features/phase8/StyleProfilePanel.tsx)、[style_profile_service.py](D:/Novel-OS-Desktop/backend/services/style_profile_service.py)、[style_profile_distiller.py](D:/Novel-OS-Desktop/backend/services/style_profile_distiller.py)|
|§七：Prompt 草稿、版本差异与生效版本不清楚|按 Agent/版本保留未提交编辑；提供差异比较、创建版本与设置生效版本，存储失败时保留会话内草稿并提示，避免跳转默默丢字。|[PromptsWorkspace.tsx](D:/Novel-OS-Desktop/frontend/src/features/prompts/PromptsWorkspace.tsx)、[PromptsWorkspaceDrafts.ts](D:/Novel-OS-Desktop/frontend/src/features/prompts/PromptsWorkspaceDrafts.ts)、[PromptsWorkspaceDiff.tsx](D:/Novel-OS-Desktop/frontend/src/features/prompts/PromptsWorkspaceDiff.tsx)|
|§八：首次模型配置没有连贯清单，云端告知重复|用真实服务商、模型、用途绑定、授权和就绪结果组成准备清单；告知聚合到明确子页，拦截可直接定位。验真收进尚未开放说明，专业路由和备用能力继续保留。|[ModelSetupChecklist.tsx](D:/Novel-OS-Desktop/frontend/src/features/settings/ModelSetupChecklist.tsx)、[ModelSettingsPanel.tsx](D:/Novel-OS-Desktop/frontend/src/features/settings/ModelSettingsPanel.tsx)、[ModelCenterRail.tsx](D:/Novel-OS-Desktop/frontend/src/features/settings/ModelCenterRail.tsx)|
|§八：API 列表被表单挤占，测试对象/结果不明确|新增/编辑表单按操作展开；连接结果按服务商、模型配置及实际 wire ID 隔离，保留结果和网络错误，配置变化后拒绝迟到旧结果。|[ProviderSection.tsx](D:/Novel-OS-Desktop/frontend/src/features/settings/ProviderSection.tsx)、[ModelSection.tsx](D:/Novel-OS-Desktop/frontend/src/features/settings/ModelSection.tsx)、[ModelConnectionResult.tsx](D:/Novel-OS-Desktop/frontend/src/features/settings/ModelConnectionResult.tsx)、[modelConnectionTests.ts](D:/Novel-OS-Desktop/frontend/src/features/settings/modelConnectionTests.ts)|
|§一、§九：通用设置灰色占位与作品参数混杂|应用偏好只展示已接的配置，固定规则和未开放能力改为紧凑说明；作品参数单独编辑、校验和保存，支持清空可选目标/预算。|[GeneralSettingsPanel.tsx](D:/Novel-OS-Desktop/frontend/src/features/settings/GeneralSettingsPanel.tsx)、[generalSettingsPages.ts](D:/Novel-OS-Desktop/frontend/src/features/settings/generalSettingsPages.ts)、[ProjectSettingsPanel.tsx](D:/Novel-OS-Desktop/frontend/src/features/settings/ProjectSettingsPanel.tsx)、[projectSettingsClient.ts](D:/Novel-OS-Desktop/frontend/src/services/projectSettingsClient.ts)|
|§九：网页版归档要手填服务端路径，整库恢复范围不清|新增文件选择、上传暂存、校验、预览和导入为新作品；区分当前作品与整个工作台。整库恢复明确全部作品及数据库内设置，并先创建恢复前备份。|[ArchivePanel.tsx](D:/Novel-OS-Desktop/frontend/src/features/archive/ArchivePanel.tsx)、[project_archive_router.py](D:/Novel-OS-Desktop/backend/api/project_archive_router.py)、[project_archive_uploads.py](D:/Novel-OS-Desktop/backend/services/project_archive_uploads.py)、[project_archive_service.py](D:/Novel-OS-Desktop/backend/services/project_archive_service.py)|
|§九：回收站恢复后找不到对象|显示标题、删除时间与原卷位置，恢复成功后刷新目录并提供打开已恢复章节。|[RecycleBin.tsx](D:/Novel-OS-Desktop/frontend/src/features/browser/RecycleBin.tsx)、[ArchivePanel.tsx](D:/Novel-OS-Desktop/frontend/src/features/archive/ArchivePanel.tsx)|
|§九、§十：统计范围、字号间距与反馈|保留作者统计与模型调用统计的不同范围，修正未计价语义；重点页面补充响应式表单、状态和空态。全站图标、所有时间列、字号与焦点对比度尚不应宣称已逐页统一验收。|[HomeDashboard.tsx](D:/Novel-OS-Desktop/frontend/src/features/home/HomeDashboard.tsx)、[UsagePage.tsx](D:/Novel-OS-Desktop/frontend/src/features/settings/UsagePage.tsx)、[archive.css](D:/Novel-OS-Desktop/frontend/src/styles/archive.css)、[model-setup.css](D:/Novel-OS-Desktop/frontend/src/styles/model-setup.css)、[style-profile.css](D:/Novel-OS-Desktop/frontend/src/styles/style-profile.css)|

后台任务的收尾复核已完成：原主行直接显示 `job_type / chapter_id / job_id / current_node / updated_at`，现改为中文任务名、真实作品/章节名、最近阶段与总历时。任务列表通过 LEFT JOIN 一次读取名称，章节归属不符时保留任务但不借用其他作品的标题；单任务与历史响应仍兼容可空名称字段。总历时明确含排队、暂停与等待确认，终态缺少 `finished_at` 时不使用 `updated_at` 代替。暂停、继续、取消继续常驻；完整错误、进度、用量与原始诊断标识放在可展开详情中。窄面板使用容器查询重排，沿用现有深浅主题令牌。

对应文件：[JobsTab.tsx](D:/Novel-OS-Desktop/frontend/src/features/console/JobsTab.tsx)、[jobLabels.ts](D:/Novel-OS-Desktop/frontend/src/features/console/jobLabels.ts)、[console.css](D:/Novel-OS-Desktop/frontend/src/styles/console.css)、[JobRepository.list](D:/Novel-OS-Desktop/backend/database/repositories.py)、[Jobs DTO](D:/Novel-OS-Desktop/backend/schemas/jobs.py)。已补 [前端回归](D:/Novel-OS-Desktop/frontend/src/features/console/console.test.tsx) 与 [列表 API 回归](D:/Novel-OS-Desktop/backend/tests/test_w22b_jobs_api.py)，本次子任务仅完成静态差异检查；测试、构建及窄窗/深浅主题网页验收交由主任务统一执行。运行日志和现有事件能力未移除，也没有伪造缺失的历史节点事件。

## 5. 已存在的检查证据

以下是日志各自保存时的结果，不是对最后一次代码改动的追认。尤其归档引用闭包、最新光标恢复和之后的收尾代码，需由主任务统一复测。

|记录|已保存结果|边界|
|---|---|---|
|[第一批 Agent/向导/确认前端](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/batch1-agent-tests.json)|180 passed|该次范围内通过。|
|[第一批外壳前端](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/batch1-root-tests.json)、[助手前端](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/batch1-assistant-tests.json)|161 passed / 2 failed；92 passed / 3 failed|早期记录，不能写成第一批全部通过。|
|[第一批工作流后端](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/batch1-workflow-tests.log)、[聊天后端](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/batch1-chat-backend.log)|258 passed；252 passed / 2 failed|后续仍有修改，需结合最新全量。|
|[第二批写作](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/batch2-writing-tests.json)、[写作专项收尾](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/writing-final-tests.json)|214 passed / 3 failed；后一次 294 passed|后一次覆盖所列写作、外壳、修订、上下文等专项，不等于整个前端。|
|[第三批管理前端](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/batch3-management-tests.json)、[管理后端](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/batch3-management-backend.log)|187 passed / 1 failed；239 passed / 1 skipped|管理页面实际写操作仍需网页版验收。|
|[知识库前端](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/knowledge-tests.json)、[知识库后端](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/knowledge-backend.log)|115 passed / 1 failed；93 passed|后续修正以新全量结果为准。|
|[设置/任务前端](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/settings-task-tests.json)、[设置/文风后端](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/settings-style-backend.log)|98 passed / 2 failed；223 passed / 2 failed|后端两项为当时的迁移守卫失败；修复代码已补，不凭代码存在改写旧日志。|
|[前端最终全量](D:/Novel-OS-Desktop/.tmp/ui-takeover-20260911/frontend-claude-2.json)|510 文件 / 1,839 passed / 0 failed|乐观锁基线六项修复后重跑的结果，含两条新增回归。此前 `frontend-full-final2.json` 的 1,826、`final3.json` 的 1,829、`frontend-claude-1.json` 的 1,837 都早于后续补丁，已作废不再作为结论。|
|[后端最终全量](D:/Novel-OS-Desktop/.tmp/ui-takeover-20260911/backend-claude-1.log)|4,292 passed / 6 skipped / 0 failed|覆盖聊天、工作流、审校意见持久化、归档、记忆和任务列表等最新改动。日志里唯一含 `ERROR` 的匹配行是测试名 `test_5xx_is_never_network`，不是失败记录。|
|[类型检查与构建](D:/Novel-OS-Desktop/.tmp/ui-takeover-20260911/frontend-full-final2.log)|`tsc --noEmit` 通过；Vite 构建通过|构建保留既有大 chunk 提示与一条 rollup `advancedChunks` 弃用警告，不影响产物生成。|

### 网页版已有证据与未验证部分

|已有文件|可以支持的结论|不能据此推导|
|---|---|---|
|[batch1-metrics.json](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/batch1-metrics.json)，batch1-workspace 的 1366/1024、dark/light 四张截图|采样时上下保存文案一致；导航有可见更多入口；四种组合记录 overflow=false，浅色章节条颜色已随主题切换。|不能证明保存冲突、跨任务流程及所有控件的对比度均通过。|
|[batch2-metrics.json](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/batch2-metrics.json)，[汇总布局采样](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/qa-ui-metrics.json)|1366×768、1024×768 的深浅主题均记录正文起点 217.25px，overflow=false；另有文风历史与编辑器设置四种组合的无溢出记录。|不能证明所有覆盖层、长文本、错误态、键盘焦点与滚动恢复均已验收。|
|[qa-ui-evidence.json](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/qa-ui-evidence.json)|记录作品可选目标/预算的更新与清空、文风预览未保存、看历史未改变当前版本、编辑器字号实际作用到正文。|不能代表整库恢复、候选重审或人审提交已在网页跑通。|
|[保存失败截图](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/batch1-save-failure.png)、[作品设置截图](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/batch3-project-settings-1366-light.png)、[文风预览截图](D:/Novel-OS-Desktop/.tmp/ui-implementation-20260910/batch3-style-preview-1366-light.png)|存在对应页面状态的截图证据。|截图存在不等于所有写入结果已核验，不补写未记录的成功结论。|

以下高风险真实写操作仍不在本轮隔离网页验收范围：蓝图编辑到生成、切候选重审、带意见再改、人审批准、设定导入批次恢复与确认、原文引用、归档文件上传导入与恢复前备份等。它们已通过代码与离线回归覆盖，但没有在真实数据上触发模型或不可逆写入。每批关键页面已做窄窗和深浅主题检查；本轮实机重点覆盖非空写作区、记忆系统、归档页、窄屏 AI 坞和主题切换。

## 6. 明确遗漏与待复验

|优先级|报告位置 / 当前证据|状态与下一步|
|---|---|---|
|已完成|§十一，最终前后端全量日志|后端 4,292 passed / 6 skipped；前端 1,839 passed；首页门禁回归已闭环。|
|已修复|独立只读审查复核（乐观锁基线所有权）|改标题、回滚版本两条会推进 `chapters.updated_at` 的路径此前不更新 `baseUpdatedAtRef`，导致保存永久 409、横幅误称「被别处更新」、用户按「重新载入」真丢字；`restore()` 另缺章节切换守卫。连同补丁 tick 误触发、锁定上下文失败改打显示章、载入期显示上一章字数，共六处已修并补两条回归。|
|已复验|§十一：从首页恢复章节、光标和滚动|首页恢复、同项目入口、跨项目清理及保存失败门禁均有回归；1366/1024 深浅主题网页版无横向溢出。|
|已完成|§五：从计划直接进入对应章节或生成；[OutlineList.tsx](D:/Novel-OS-Desktop/frontend/src/features/browser/OutlineList.tsx)|「打开章节」「生成本章」两个动作已接线（`OutlineList.tsx:204-211`），覆盖多章的层级给对应章节选择器，带 intent + 项目归属双校验与失败重试；链路 `BibleOverlay.tsx:180` → `OverlayRouter`。此前本行记「Props 只有 projectId/query」，那是更早的状态，已作废。|
|已完成|§八：后台任务用中文任务名、作品/章节、阶段与耗时；[JobsTab.tsx](D:/Novel-OS-Desktop/frontend/src/features/console/JobsTab.tsx)|主行、详情与名称取数代码已完成，保留日志、现有事件能力及暂停/继续/取消；时间缺失、章节归属与控制回归已通过，类型检查/构建通过。|
|已完成|§四第 98 行：按来源、轮次和候选版本筛选；[ReviewPanels.tsx](D:/Novel-OS-Desktop/frontend/src/features/inspector/ReviewPanels.tsx)、[FindingMatrixPanel.tsx](D:/Novel-OS-Desktop/frontend/src/features/inspector/FindingMatrixPanel.tsx)|三个筛选都在 `ReviewScopeFilters.tsx:36-50`，意见队列（`ReviewPanels.tsx:65`）与矩阵（`FindingMatrixPanel.tsx:121`）共用同一组件。旧意见缺来源元数据时归入「版本来源未记录」这一档（`reviewScope.ts:17,28`），不混进已记录版本；历史意见另走 `history` 开关且只读回看，不计入当前待办。此前本行记「候选版本筛选尚无 UI」，已作废。|
|已完成|§七历史消息的章节归属|「这句话是对哪一章说的」原先只活在前端内存（`AiDock` 的 `messageChapters`），刷新或换会话后历史标签集体消失。章节归属其实已在库里——`chat_messages.packet_id` → `context_packets.chapter_id`，改为一次 LEFT JOIN 取出（`repositories.py` 的 `list_messages`），不加列因而不触碰迁移与归档清单。必须是 LEFT：纯本地系统消息没有包，INNER 会让消息本身在历史里消失，`test_chat_message_chapter_scope.py` 钉住了这条。坞里对非当前章只显示「其他章节」不编章号——那里拿不到章节树，按 id 猜出的章号比没有标签更坏。|
|已完成|§十第 211 行空态、第 212 行「内部 ID 可复制」|空态文案契约由 `frontend/src/test/stateBlockContract.test.ts` 守住（空态要说下一步、错误态要给重试入口，两份豁免清单逐条写理由且只应变短）；实测 15 处违约，补了 4 处真缺下一步的（统计页三处 + 工作流时间线），其余 11 处是「标题本身即指令」。内部 ID 复制此前全项目 0 处 clipboard，现有 `CopyableCode` 组件（含 execCommand 兜底与「复制不了请手动选」的明示失败），接在控制台六个诊断标识与向导任务 ID 上。|
|历史结论更正|§十视觉规范：字号|旧字号守卫豁免了 mockup.css，其中仍有 10px 等字号；此前“≤10.5px 归零”只能描述局部统计，不能代表全站。相关全站达标声明撤回。本轮曾统一字号并移除豁免，随后按用户要求恢复原 UI，当前采用基线字号与原守卫。|
|已完成|§十视觉规范：**CSS-in-JS 的缺口**|`check-contrast.py` 只读 tokens.css，`styleScale.test.ts` 只扫 `styles/*.css`——写在组件里的 CSS-in-JS **两头都管不到**。新增 `frontend/src/test/cssInJsScale.test.ts` 补上。它逮到的第一个东西是 CodeMirror 主题里的行号槽：`color:'#65748a'` + `fontSize:'10px'`，实测 4.1:1（正文 AA 要 4.5:1），而且写死色不随主题切换，深浅两套稿纸底拿同一个墨色。改用 `--sheet-ink-3` 后两主题 6.40:1 / 4.75:1。|
|历史验收失效|§五、§十：人物关系 / 伏笔 / 叙事线|旧 verify2.mjs 把主题写入 novel-os.theme 后刷新；程序实际读取 novel-os.theme.v1，旧浅色截图仍为深色。脚本仅切换三个分类列表，没有选中人物、打开关系或保存编辑，不能支持“人物关系完整验收”。本轮已修复工具；恢复原界面后的真实关系打开与编辑验收另列在最新记录中。|
|已修复|设定页每条资产的摘要都读不出来|`mockup.css:870` 的 `.bb-meta{color:#55555f;font-size:10px}` 实测 **2.63:1**。同族的 `#55555f` 共 9 处（表头、日志、说明、元信息），全是写死色，**不随主题切换**。该文件头写着「不要在这里改进任何东西」，但它同时列明搬运时做过的第 1 件事是「去掉稿的 :root 变量定义，由 mockup-tokens 提供别名，好让小字色用本项目按 WCAG AA 提亮过的值」——这 9 处没走变量，恰恰把那个机制绕了过去。稿自己也不一致：同是折叠箭头，`.proj-btn .chev` 用 `var(--faint)`，`.flow-h .chev` 写 `#55555f`。所以改成 `var(--faint)` 是补完第 1 条，不是新的偏离；已按该文件头的惯例记为第 5 条搬运改动，注明重新搬稿时要重做。|
|仍是封顶|§十视觉规范：**间距**|100 处 off-grid 维持「不恶化」封顶，**刻意不做全面归并**。逐处看过：54 处是 1/2/3px（纵向堆叠文本行的 `gap:1px`、标签胶囊组的 `gap:2px`、`.tag` 图标间距 3px），22 处是 5/6/7px 的控件内部微间距（`.btn` 图标与文字 7px、`.status-pill` 7px），这两批推到 4px 栅格会改变控件节奏，收益只是数字整齐；真正落在两档之间的漂移只有 18 处（9/10/14/18/22px），纯为整齐去动布局，收益远低于字号那项——字号修的是读不出来的关键状态和一处实测不达标，这里没有对应的可用性损失。|
|已知状态|正文起点 218.05 → **219.39px**|抬小字的代价，四种组合一致。验收线是「约 220px 以内」，仍达标但余量只剩 0.61px。没有为这 0.61px 去动布局——把正文上方压薄属于报告 §三的写作区重组，是产品改动不是缺陷修复。需要注意的是 **proseY 至今只有手动实机量测盯着**，没有任何自动化守卫；同样形状的疏漏让 1.19:1 进过主干（见 `check-contrast.py` 的由来）。|
|已补验|记忆页全流程|2026-09-12 已在隔离网页版完成嵌入模型绑定、8 维实测、失败提示保留与索引重建；结果及回读证据见最新功能整改记录。未使用真实数据或收费模型。|

2026-09-12 用户明确改为“UI 恢复成原来的样子，继续完成未做好的功能”。因此本轮新导航、左栏折叠、右栏重组、伏笔分组、表单分组、字号与间距改版均已撤销。这是用户对范围的变更，不再把这些改版列为本轮待交付项，也不把撤销后的页面宣称为原报告全部视觉标准已达标。
