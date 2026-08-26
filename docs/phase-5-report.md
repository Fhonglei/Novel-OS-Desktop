# Phase 5 阶段报告：AI Studio 对话模式

对应规格第 22 章 Phase 5，第 22 章原文的完成标准是「意图分发、只读查询、Action Cards、设定录入、冷启动流程」。本报告按第 23 章的 7 项交付格式组织，末尾附「完成标准逐条对照」。

示例一律用中性占位符（角色A、势力甲、事件001、条目X）。

---

## 0 开工前置确认

### 0.1 规格 23 章要求的 7 项交付内容（逐字）

规格书 `docs\Novel-OS-Desktop-开发规格书.md:1274`「每个阶段结束时输出以下 7 项」，`:1276`–`:1284` 代码块原文：

```text
1  本阶段完成的功能清单
2  新增或修改的文件清单，含路径
3  数据库变更与迁移脚本说明
4  如何运行与如何验证的具体步骤
5  已通过的测试与测试命令
6  已知问题与限制
7  下一阶段计划
```

本报告第 1 至第 7 节的标题与顺序照抄上表。

### 0.2 Phase 5 完成标准的实际条数

`docs\phase-completion-criteria.md` 的 Phase 5 一节（`:31`–`:61`），完成标准位于 `:39`–`:51`，**实测 13 个 checkbox**。

W1-W13 拆解表里写的「14 条标准」是计数错误。编号「13」指的是第 13 条（29.2 十参数），总数恰好也是 13，两者同值但不同义。本报告后续一律按 13 条对照，不凑数也不漏条。

### 0.3 Phase 5 的三条范围界定

`docs\phase-completion-criteria.md:55`–`:59`，逐条确认无误：

1. **不引入任何 CrewAI Crew。** 9.7 节的 3 个命名 Crew（含 Roundtable Crew）统一在 Phase 7 落地。`brainstorm_plot` 意图与「生成 3 个剧情方案」卡片用已注册的单 Agent 出候选。
2. **四类必然为空的查询返回结构化中文说明。** TruthEvent → Phase 7、Review Findings → Phase 8、运行日志摘要 → Phase 7/9、部分叙事线数据 → Phase 6/7。本 Phase 打通查询通路，返回空集时给明确中文说明，不得只返回空数组——空数组无法区分「没有数据」与「功能没做」，违反 23.1 不静默失败。
3. **按「后端完整 + 前端最小可见」交付。** 18.2 节 AI Studio 界面的完善属 Phase 10；本 Phase 的 UI 提示做成结构化响应字段，前端最小呈现即可。

第 3 条的前端部分**本轮未交付**，见第 6 节已知问题第 4 条与完成标准对照的说明。

---

## 1 本阶段完成的功能清单

先给结论：**契约层、持久层、确认闸门、冷启动判定这四块是完整的且有测试覆盖；意图分类与设定抽取的模型调用是占位实现；10 类操作的执行器是骨架；4.2 节的 12 类只读查询做了 12 个方法但集合与规格清单不重合。** 逐组展开。

### 1.1 4.2 只读查询（部分达标）

实现在 `backend\services\chat_query_service.py`（404 行），12 个公开方法，全部经 Repository 取数，模块内没有 `from database.connection import Database`。

已实现的 12 个方法：

| 方法 | 行号 | 说明 |
| --- | --- | --- |
| `query_project_info` | `:73` | 项目元数据 + 统计（卷数、章节数、字数、资产数） |
| `query_creation_params` | `:93` | 29.2 十参数当前取值 |
| `query_characters` | `:116` | 角色列表 / 单个详情，返回 `status` 字段 |
| `query_locations` | `:152` | 地点列表 / 单个详情 |
| `query_items` | `:188` | 物品列表 / 单个详情 |
| `query_outline` | `:224` | 三级大纲结构 |
| `query_chapter_content` | `:262` | 只返回 `status='committed'` 的章节正文（`:276`） |
| `query_redlines` | `:293` | 按作用域分组的红线清单 |
| `query_truth_events` | `:326` | 四类空查询之一 |
| `query_review_findings` | `:337` | 四类空查询之一 |
| `query_run_logs_summary` | `:350` | 四类空查询之一 |
| `query_narrative_threads` | `:363` | 四类空查询之一（无叙事线资产时） |

**与规格 4.2 清单的对照必须如实说明。** 规格 `:266`–`:279` 的 12 项是：查询 Story Bible、Canon、Plan、Candidate、章节、FTS5 全文、Lorebook、叙事线、伏笔、TruthEvent、Review Findings、运行日志摘要。两个集合并不重合：

- **覆盖到的**：章节（`query_chapter_content`）、叙事线（`query_narrative_threads`）、TruthEvent、Review Findings、运行日志摘要 —— 5 项。
- **间接覆盖的**：Story Bible / Canon / Plan / Candidate。四个角色、地点、物品、红线查询走 `BibleRepository.list_by_type()`（`repositories.py:314`），该方法 `status=None` 时返回全部三层且每条带 `status` 字段（`:325` 文档明确「返回全部三层」），因此三个分层的数据取得到，但**没有按层过滤的专用查询入口**——调用方只能自己按 `status` 筛。算 4 项部分覆盖。
- **完全没有的**：FTS5 全文查询、Lorebook 查询、伏笔查询 —— 3 项。`chat_query_service.py` 里 grep `foreshadow|lorebook|fts` 零命中。
- **规格清单之外多出的**：项目基本信息、创作参数、地点、物品、大纲 —— 5 项。这些有用，但不能用来抵扣上面缺的 3 项。

四类空查询的返回形态符合裁决：统一返回 `{"available": False, "reason": "..."}`，reason 是中文说明。例如 `:332`–`:335` 返回「该数据由章节生成与审校流程产出，当前项目尚无记录」。`chat_service.py:285` 把这句 reason 直接当回复文案用，不再包一层「查询完成」。

**一处路由错误**：`chat_service.py:257` 把 `QUERY_FORESHADOW` 意图路由到 `query_narrative_threads()`。伏笔（`AssetType.FORESHADOW`，`schemas\bible.py:105`）与叙事线（`NARRATIVE_LINE`，`:106`）是两个独立资产类型，问伏笔会拿到叙事线的答案。同理 `:259` 把 `QUERY_TIMELINE` 路由到 `query_truth_events()`，而时间线事件另有 `TIMELINE_EVENT` 类型（`:104`）未被查询。这两处留档未修，理由见第 6 节第 2 条。

### 1.2 4.3 可触发操作（闸门达标，执行器为骨架）

**闸门本身是完整的，这是 Phase 5 的安全边界。** 10 类操作的取值集合以数据库为权威：迁移 006 的 `chat_action_operation` 表（`006_chat_sessions.sql:151`）登记 10 行（`:156`–`:166`），`schemas\chat.py:170` 的 `ActionType` 枚举与它双向相等，由 `test_chat_contracts.py::TestActionTypeMatchesDatabase::test_enum_equals_table` 与 `::test_ten_operations` 两条测试钉住。

闸门表 `chat_action_requests`（`006_chat_sessions.sql:180`）配三个触发器：

| 触发器 | 行号 | 守什么 |
| --- | --- | --- |
| `chat_action_requests_insert_guard` | `:253` | 新建只能是 `pending`；状态与 action_type 取值必须在查表内 |
| `chat_action_requests_status_guard` | `:270` | 四条合法边白名单；离开 pending 后 payload / summary / project_id / created_at / session_id / card_id 冻结；action_type 永不可改 |
| `chat_sessions_mode_guard` | `:344` | 会话 mode 不可变更 |

合法流转只有四条边：`pending→confirmed`、`pending→rejected`、`confirmed→executed`、`confirmed→rejected`（`:323`–`:326`）。用白名单而非黑名单，终态无出边自动成立。

**为什么用触发器而不只靠外键**：外键是连接级 PRAGMA，任何绕过 `Database` 类的连接（sqlite3 命令行、图形化浏览器、一次性排查脚本）默认 `foreign_keys=OFF`，那时外键静默失效。触发器无条件生效。`test_migrations.py::TestChatActionGate::test_guards_hold_with_foreign_keys_off` 实测了这一点。

**执行器是骨架。** `services\chat_action_service.py`（297 行）的 `execute_action()`（`:46`）状态检查完整——pending / rejected / executed / 其他异常状态各有中文错误（`:73`–`:89`），但 10 个 `_execute_*` 方法（`:146`–`:297`）中有 9 个只返回 `{"result_ref": None, "result_note": "...（W7 骨架）"}` 并带 `TODO(W8)` 注释，不做任何实际写库。唯一名副其实的是 `_execute_open_canon_confirm_ui()`（`:282`），因为这张卡按设计就不写库、只记录「用户点了打开确认界面」。

也就是说：**「不得直接落库」这条禁止性要求达标且超额达标（当前根本不落库），「确认后执行写入」这条正向能力未达标。** 详见第 6 节第 1 条。

### 1.3 4.5 十六意图（结构达标，模型调用为占位）

`schemas\chat.py:63` 的 `IntentType` 枚举 16 个成员，顺序与规格 `:308`–`:323` 一致。`test_chat_contracts.py::TestIntentEnum::test_sixteen_intents` 钉住数量，`::test_unknown_is_a_member` 钉住 `unknown` 是其中之一。

**`unknown` 必须反问这条落在类型层，不在 prompt 里。** `IntentResult`（`:118`）的 `model_validator` `check_unknown_carries_question`（`:143`）有两条对称约束：

1. `unknown` **必须**带 `clarifying_question`，否则构造失败（`:147`）。
2. 非 `unknown` **不得**带 `clarifying_question`，否则构造失败（`:152`）。

只有第 1 条时，任何意图都能顺手塞一句反问，UI 就得靠 `intent` 值二次判断该不该显示反问框。加上第 2 条之后，「带反问文案」与「需要用户澄清」等价，UI 只看 `needs_clarification` 属性（`:160`）即可。三条测试：`test_unknown_requires_clarifying_question`、`test_unknown_with_blank_question_is_rejected`、`test_known_intent_must_not_carry_question`。

意图清单不落第三份。`INTENT_LABELS`（`:95`）放在枚举旁边，`IntentDispatcherAgent._generate_intent_catalog()`（`agents\intent_dispatcher.py:86`）据此生成 prompt 里的 `{{intent_catalog}}`。若在 prompt 文件里手抄一份，就成了枚举、规格、prompt 三份清单，迟早漂移。`test_chat_contracts.py::TestIntentLabels::test_keys_match_enum` 钉住键集合相等。

**分类本身是占位实现。** `agents\intent_dispatcher.py:99` 的 `_execute()` 不调任何模型，硬编码返回 `{"intent": "casual_chat", "confidence": 0.85}`（`:114`–`:119`），注释写「Phase 5 占位实现，尚未接入真实 LLM」。因此 16 个意图的分派路径在代码里都在（`chat_service.py:242` 的 `_handle_query` 与 `:374` 的 `_handle_write_action` 覆盖各意图分支），但实跑时永远走 `casual_chat` 一条。测试通过给定 `IntentResult` 直接驱动下游分支来覆盖其余 15 条路径。

### 1.4 4.6 十五卡片（达标）

`schemas\chat.py:212` 的 `CardType` 枚举 15 个成员，顺序与规格 `:333`–`:347` 一致，每个成员行尾带中文注释对应规格原文那一行。末两张是两个独立动作：`CREATE_CANON_CHANGE_PROPOSAL` 产出提案，`OPEN_CANON_CONFIRM_UI` 打开确认界面，规格 4.3 只收了后者。

结构化载荷用判别联合，`card_type` 作判别字段，前端拿到 `card_type` 就知道 payload 里有什么，不必试探。载荷按**形状**分组而非一卡一类：

| 载荷模型 | 行号 | 覆盖的卡 |
| --- | --- | --- |
| `ViewAssetCard` | `:326` | 查看人物详情、打开相关章节 |
| `SaveProposalCard` | `:334` | 保存为 Plan、保存为 Candidate |
| `PlotOptionsCard` | `:348` | 生成 3 个剧情方案 |
| `StructureSettingCard` | `:362` | 四张整理卡（角色设定 / 世界规则 / 伏笔 / 红线） |
| `ChapterWizardCard` | `:388` | 进入章节生成向导 |
| `ChapterWorkflowCard` | `:400` | 审校当前章节 |
| `SelectionWorkflowCard` | `:407` | 润色选中段落、重写选中段落 |
| `CanonChangeProposalCard` | `:429` | 创建 Canon 变更提案 |
| `CanonConfirmUiCard` | `:440` | 打开 Canon 变更确认界面 |

四张整理卡的载荷完全相同（源文本 + 目标资产类型），拆成四个一样的类只是让维护者多改三处。判别联合允许一个变体声明多个 `Literal` 取值，15 张卡仍各自可判别，由 `test_chat_contracts.py::TestActionCardUnion::test_every_card_type_has_a_union_member` 钉住每张卡都有归属。

`CARD_TO_ACTION`（`:260`）把 15 张卡映射到 10 类操作或 `None`。三处需要解释的判断，源码注释 `:238`–`:259` 逐条给了理由：

- `OPEN_CHAPTER_WIZARD` 映射 `None` 而非 `START_CHAPTER_CREATION`：确认动作发生在向导里，规格 18.3 步骤 1 是「确认章节目标」且明确「不允许一键黑盒生成后直接入库」，这张卡只是打开界面。测试 `::test_chapter_wizard_does_not_trigger_creation`。
- 四张整理卡共用 `CREATE_CANDIDATE_PROPOSAL`，差别在 payload 的 `asset_type`。测试 `::test_four_structure_cards_share_one_action`。
- `CREATE_CANON_CHANGE_PROPOSAL` 映射 `EXTRACT_MEMORY_PATCH` 而非 `CREATE_CANDIDATE_PROPOSAL`：规格 18.4 的确认界面内容是「本章将写入的事实变更」，那是 MemoryPatch 的产物；5.4 节也写明这类提案由 Memory Agent 提取。设定 Candidate 与事实变更是两类东西。测试 `::test_canon_change_proposal_maps_to_memory_patch`。

`ACTIONS_WITHOUT_CARD`（`:282`）登记三个只由意图直接触发、没有对应卡片的操作。`::test_every_action_is_reachable` 保证 10 类操作都能被触达（有卡的经卡片，无卡的经意图）。

### 1.5 5.2 设定录入（结构达标，抽取为占位）

`SettingProposal`（`schemas\chat.py:528`）与 `SettingProposalItem`（`:473`）构成提案契约。`check_no_canon_target`（`:545`）在构造期拒绝 `target_status='canon'`——设定整理 Agent 只能产出 candidate 或 plan 提案，直接产出 canon 等于绕过用户确认。测试 `test_chat_contracts.py::TestSettingProposal::test_canon_target_is_rejected` 与 `::test_plan_target_is_allowed`。

`SettingProposalItem.payload` 允许不完整（`::test_payload_may_be_incomplete_at_proposal_stage`），抽不到的信息进 `open_questions`（`::test_open_questions_are_preserved`）——提案阶段就要求字段齐全会逼模型编内容。

`SettingStructurerAgent`（`agents\setting_structurer.py:25`）声明 `agent_id="setting_structurer"`、`capability_slot="setting_extraction"`、`output_schema=SettingProposal`（`:43`–`:49`）。`run()`（`:51`）接 `source_text` / `target_asset_type` / `context_packet`，自动生成 `asset_type_catalog`（`:87`，由 `ASSET_TYPE_LABELS` 推导，同样不落第二份清单）与 `output_schema`。

`chat_service.py:388` 把 `INPUT_SETTING` 意图接到这个 Agent：一段自然语言可能同时产出角色、外貌、红线三条，因此 `SettingProposal.items` 是一组，每条一张整理卡（`:405`–`:417`），卡片入口按 `asset_type` 选（`_entry_card_for_asset_type`，`:368`）。

**抽取本身是占位实现。** `setting_structurer.py:101` 的 `_execute()` 硬编码返回一条「占位角色」（`:117`–`:131`），未接模型。

**槽位名与标准原文的差异需要说明。** 完成标准第 9 条写 `setting_structuring` 槽位，实现用的是 `setting_extraction`（`setting_structurer.py:47`）。`meta.yaml` 与 `003_seed_agents.sql` 中的登记与实现一致，`test_prompt_files.py::TestMetaYaml::test_agent_id_is_registered_in_database` 通过说明代码侧自洽。这是标准表述与既有 seed 数据的用词差异，不是功能缺失，留档不改——改槽位名要同时动迁移 003、meta.yaml 与 Agent 三处，收益只是对齐一个措辞。

### 1.6 29.1 冷启动（达标）

`services\coldstart_service.py`（622 行）。`check_and_guide()`（`:223`）按序判定 8 步，返回第一个未满足的步骤及其引导信息。`STEP_TITLES`（`:60`）与 `TOTAL_STEPS = 8`（`:72`）钉住步数。

| 步 | 判定方法 | 行号 | 归属 |
| --- | --- | --- | --- |
| 1 | `_check_step1_project_params` | `:277` | Phase 5 |
| 2 | `_check_step2_starting_point` | `:306` | Phase 5，三种起点（种子 / 设定文档 / 旧文） |
| 3 | `_check_step3_setting_proposal` | `:337` | Phase 5 |
| 4 | `_check_step4_canon_confirmed` | `:362` | Phase 5 |
| 5 | `_check_step5_volume_outline` | `:384` | 判定在，产出属 Phase 6 |
| 6 | `_check_step6_near_term_outlines` | `:410` | 判定在，产出属 Phase 6 |
| 7 | `_check_step7_style_profile` | `:434` | 判定在，产出属 Phase 8 |
| 8 | `_check_step8_ready` | `:462` | 无额外判据，前 7 步过即 ready |

第 5、6、7 步 `skippable=True` 并带 `phase` 字段标注承接阶段，前 4 步 `skippable=False`（`test_coldstart_service.py::TestSkippableStepsReturnUiHints::test_earlier_steps_are_not_skippable`）。

**第 7 步的 UI 提示按规格 29.1 末句落成结构化字段。** `:449`–`:459` 的文案把代价说全了：「这一步可以跳过，但跳过后 AI 味检测的统计层没有基线可比，只能跑规则层。」`ui_hint` 是结构化 dict 而非拼好的句子，前端最小呈现即可。测试 `::test_step7_returns_chapter_creation_wizard_hint_and_baseline_warning`。

第 6 步的部分覆盖算不满足（`::test_step6_counts_partial_coverage_as_incomplete`），且 candidate 层大纲不计入（`::test_step6_ignores_candidate_outline`）——用未确认的大纲证明「近纲已就绪」会让第 8 步在没有依据的情况下放行。

### 1.7 26.4 八接口（达标，SSE 为占位实现）

`api\chat_router.py`（423 行），`build_chat_router()`（`:172`），在 `backend\main.py:172`–`:174` 挂载。规格 `:1555`–`:1562` 的 8 个接口逐一对应：

| # | 规格路径 | 实现 | 行号 |
| --- | --- | --- | --- |
| 1 | `POST /api/chat/sessions` | `create_session` | `:180` |
| 2 | `GET /api/chat/sessions` | `list_sessions` | `:197` |
| 3 | `DELETE /api/chat/sessions/{id}` | `delete_session` | `:210` |
| 4 | `GET /api/chat/sessions/{id}/messages` | `list_messages` | `:224` |
| 5 | `POST /api/chat/sessions/{id}/messages` | `send_message` | `:244` |
| 6 | `GET /api/chat/sessions/{id}/stream` | `stream_response` | `:273` |
| 7 | `POST /api/chat/intent` | `debug_intent` | `:323` |
| 8 | `POST /api/chat/actions/{action_type}` | `execute_action` | `:355` |

第 8 个接口的路径实现为 `POST /api/chat/actions/execute`，用请求体里的 `request_id` 定位单据，而不是把 `action_type` 放在路径上。理由：闸门的权威是 `chat_action_requests` 里那条已确认的单据，`action_type` 从单据里读（`chat_action_service.py:69`）。若让调用方在 URL 里指定 action_type，就出现了「URL 说要做 A、单据记的是 B」的可能，而用户确认的是单据。这是对规格路径形态的一处偏离，功能语义不变。

另有三个补充端点，规格 26.4 未列但确认闸门需要：

| 补充路径 | 实现 | 行号 | 理由 |
| --- | --- | --- | --- |
| `POST /api/chat/actions/{request_id}/confirm` | `confirm_action` | `:373` | 4.3 的确认动作需要独立端点 |
| `POST /api/chat/actions/{request_id}/reject` | `reject_action` | `:389` | 拒绝需带原因 |
| `GET /api/chat/coldstart/{project_id}` | `check_coldstart` | `:406` | 29.1 的 8 步状态查询 |

确认与拒绝走 State Manager（`:383`），不经 `ChatActionService`——那一层只管「已确认后怎么执行」。

**SSE 是占位实现。** `stream_response`（`:273`）取最后一条 assistant 消息，按空格切片、每片间隔 50ms 推送（`:295`–`:310`），事件类型 `data` / `card` / `done` / `error` 齐备。这不是真实模型流：真实流要订阅 job 的实时输出，属 Phase 7。测试 `test_chat_router.py::test_stream_response_fake_chunks` 的命名如实反映了这一点。

`debug_intent`（`:323`）用 `persist=False` 构建上下文（`:335`），不写 `chat_messages`、不建 action_request，只返回意图判定——调试接口不该产生副作用。

### 1.8 会话持久层与模式隔离（达标）

迁移 006 建四张业务表加两张查表：`chat_sessions`（`:46`）、`chat_messages`（`:71`）、`chat_action_cards`（`:105`）、`chat_action_requests`（`:180`）、`chat_action_status`（`:132`）、`chat_action_operation`（`:151`）。

`ChatRepository`（`database\repositories.py:1201`）只读，`list_sessions`（`:1227`）、`list_messages`（`:1259`）、`list_cards`（`:1327`）。写入全在 State Manager：`create_chat_session`（`state_manager.py:1691`）、`append_chat_message`（`:1718`）、`clear_chat_history`（`:1792`）、`delete_chat_session`（`:1832`）、`create_action_request`（`:1846`）、`confirm_action_request`（`:1889`）、`reject_action_request`（`:1901`）、`mark_action_request_executed`（`:1932`）。

消息顺序用 `seq` 列而非 `created_at`：同一秒内的多条消息用时间戳排不稳定，而消息顺序错了整段对话就读不通。`UNIQUE (session_id, seq)`（`006:94`）。

清空历史后 session 行保留、`cleared_at` 记下时点（`006:55`），便于用户看到「这里曾经有一段对话、于何时被清空」，而不是凭空少了东西。

`chat_action_requests.session_id` 用 `ON DELETE SET NULL` 而非 CASCADE（`006:183`）：已执行的单据是审计记录，对应库里真实存在的资产，删会话不该让「这条设定当初是谁批准写进去的」一起消失。因此另存 `project_id`（NOT NULL），会话没了仍能按项目查回全部单据。测试 `test_chat_sessions.py::TestModeIsolation::test_clearing_preserves_action_request_audit` 与 `::TestSessionDeletion::test_delete_keeps_action_request_but_clears_link`。

### 1.9 对话模式 ContextPacket（达标）

`ContextBuilder.build_for_chat()`（`services\context_builder.py:1201`）与 `_gather_chat_context()`（`:1326`）。`chapter_id=None`（`:1300`）是对话模式的标志。

只取四类来源：红线、Lorebook、角色 Canon、世界规则。章节目标、大纲、伏笔、叙事线、滚动摘要、最近章节都依赖章节上下文，在对话模式下标记为 `no_data` 并附中文说明（如 `:1365`–`:1367`「对话模式不依赖章节目标」）。

红线按 `project.current_progress_chapter` 解析（`:1249`），这是迁移 007 新增的列。构造一个 `chapter_id=None`、只带 `chapter_number` 的虚拟 chapter 字典（`:1253`–`:1260`）交给取数逻辑复用既有的红线作用域解析。

对话历史**不进** sections（`:1219`）：sections 只含规格 11.2 的十类，历史由调用方在 prompt 里单独处理（`chat_service.py:339` 的 `_render_recent_turns`）。测试 `test_context_builder_chat.py::TestContextBuilderChat::test_chat_history_not_in_sections`。

缓存键用 `"chat"` 标识与章节模式隔离（`:961`、`:1265`）。

**没有改 ContextPacket 的 schema。** `git diff HEAD -- backend/schemas/context.py` 显示 13 行全部是 `ContextPacket` 类文档字符串的追加（对话模式一节），零字段变更、零校验器变更。完成标准第 5 条的「预期不改 schema」成立，无需停下报告。

### 1.10 29.2 十参数（达标）

`schemas\project.py`（366 行）。十参数在 `:93`–`:106`，其中 `scenes_per_chapter` 拆成 `_min` / `_max` 两列（规格原文是「每章场景数建议范围，例如 2 到 4」，范围要两个数表达）。

每个参数带数值域约束：`chapter_target_words` 取 `ge=200, le=50_000`、`chapter_word_tolerance` 取 `gt=0, le=1`（比例而非百分数）、`revision_max_rounds` 取 `ge=0, le=10`、`candidate_count` 取 `ge=1, le=5`。上限比规格「建议 2 到 3」「建议 1 到 3」宽是刻意的：建议值不是硬上限，但 `candidate_count=100` 这种值会直接烧掉预算，所以给一个成本可控的天花板。跨字段校验 `scenes_per_chapter_min ≤ max` 在 `:110`。

**明确实现为普通配置项而非 Agent 决策**，这条有反向守卫：`test_creation_params.py::test_agents_do_not_reference_creation_params_as_decision_fields` 与 `::test_agent_output_schemas_exclude_all_creation_param_fields` 扫描 Agent 输出 schema，确认十参数字段名不出现在任何 Agent 的产出契约里；`::test_output_schema_guard_detects_nested_creation_param_field` 用一个人造的嵌套违例验证守卫本身有效（守卫必须能抓到东西，否则它只是恒真断言）。

写路径 `router → project_service → state_manager` 由 `::test_creation_param_write_path_is_router_to_project_service_to_state_manager` 钉住。

**W12 顺带修的既有 bug**：`ProjectUpdateRequest` 继承自创建请求时，父类 `genre` 的默认值 `"default"` 会让每一次没传 genre 的局部更新变成一次隐式 `genre='default'` 覆盖——用户先设成 urban，之后改任何别的字段，题材就被悄悄改回 default。`:148` 把 `genre` 重声明为 `str | None = None` 阻断这条路径，回归测试 `::test_partial_update_does_not_reset_non_nullable_genre_default`。

---

## 2 新增或修改的文件清单，含路径

行数一律用 `[System.IO.File]::ReadAllLines($f).Count` 统计，不用 `wc -l`。

**与 `git status --porcelain` 的交叉核对**：默认输出 41 个条目（11 项 `M` + 30 项 `??`）。其中 `?? backend/prompts/` 是一个目录条目，展开后是 7 个文件，因此实际文件数为 41 − 1 + 7 = **47**。`git status --porcelain --untracked-files=all` 实测正是 47，两者一致，无隐藏遗漏。本节两张表合计 47 行，加上本报告 `docs\phase-5-report.md` 自身共 48 个文件。

### 2.1 新增（36 个文件）

| 路径 | 行数 | 工作项 |
| --- | --- | --- |
| `backend\database\migrations\006_chat_sessions.sql` | 352 | W1 |
| `backend\database\migrations\007_add_current_progress_chapter.sql` | 9 | W5 |
| `backend\schemas\chat.py` | 559 | W2 |
| `backend\prompts\intent_dispatcher\v1.md` | 107 | W3 |
| `backend\prompts\intent_dispatcher\meta.yaml` | 16 | W3 |
| `backend\prompts\setting_structurer\v1.md` | 110 | W3 |
| `backend\prompts\setting_structurer\meta.yaml` | 13 | W3 |
| `backend\prompts\shared\output_format_json.md` | 8 | W3 |
| `backend\prompts\shared\redline_reminder.md` | 7 | W3 |
| `backend\prompts\shared\style_reminder.md` | 7 | W3 |
| `backend\prompt_registry.py` | 109 | W3 |
| `backend\agents\base.py` | 208 | W4 |
| `backend\agents\envelope.py` | 123 | W4 |
| `backend\agents\prompt_loader.py` | 128 | W4 |
| `backend\agents\intent_dispatcher.py` | 122 | W4 |
| `backend\agents\setting_structurer.py` | 134 | W4 |
| `backend\services\chat_query_service.py` | 404 | W6 |
| `backend\services\chat_action_service.py` | 297 | W7 |
| `backend\services\chat_service.py` | 528 | W9 |
| `backend\services\coldstart_service.py` | 622 | W11 |
| `backend\api\chat_router.py` | 423 | W10（W11 追加冷启动端点） |
| `backend\tests\test_chat_sessions.py` | 391 | W1 |
| `backend\tests\test_chat_contracts.py` | 436 | W2 |
| `backend\tests\test_prompt_files.py` | 362 | W3 |
| `backend\tests\test_prompt_loader.py` | 158 | W4 |
| `backend\tests\test_agents.py` | 340 | W4 |
| `backend\tests\test_context_builder_chat.py` | 135 | W5 |
| `backend\tests\test_chat_query_service.py` | 405 | W6 |
| `backend\tests\test_chat_action_service.py` | 433 | W7 |
| `backend\tests\test_chat_mode_forbidden.py` | 309 | W8 |
| `backend\tests\test_chat_confirmation_gate.py` | 288 | W8 |
| `backend\tests\test_chat_router.py` | 469 | W10 |
| `backend\tests\test_chat_service.py` | 442 | W9 |
| `backend\tests\test_coldstart_service.py` | 580 | W11 |
| `backend\tests\test_creation_params.py` | 426 | W12 |
| `docs\phase-completion-criteria.md` | 168 | Phase 5 开工前的标准拆解 |
| **合计** | **10 128** | |

`docs\phase-5-report.md`（本文件）是 W13 产物，不计入上表。

**与 W 拆解表引用数字的差异，如实列出**（差异来自后续工作项对同一文件的追加，磁盘实测为准）：

| 文件 | 拆解表记 | 磁盘实测 | 差 |
| --- | --- | --- | --- |
| `services\chat_query_service.py` | 361 | 404 | +43 |
| `services\chat_service.py` | 406 | 528 | +122 |
| `tests\test_chat_mode_forbidden.py` | 318 | 309 | −9 |
| `tests\test_chat_confirmation_gate.py` | 270 | 288 | +18 |
| `schemas\chat.py` | 未记 | 559 | — |

### 2.2 修改（11 个文件）

| 路径 | 最终行数 | 净增行 | 工作项 |
| --- | --- | --- | --- |
| `backend\database\state_manager.py` | 1986 | +315 | W1（会话与闸门写入） |
| `backend\database\repositories.py` | 1405 | +207 | W1（ChatRepository 只读查询） |
| `backend\agents\__init__.py` | 25 | +26 / −4 | W4（导出 Agent 与信封） |
| `backend\schemas\context.py` | 587 | +13 | W5（对话模式文档，无字段变更） |
| `backend\services\context_builder.py` | 1426 | +237 | W5（build_for_chat / _gather_chat_context） |
| `backend\main.py` | 303 | +5 | W10（挂载 chat router） |
| `backend\schemas\project.py` | 366 | +13 | W12（十参数校验 + genre 覆盖修复） |
| `backend\requirements.txt` | 50 | +7 | W3（`pyyaml==6.0.3` 转直接依赖） |
| `backend\tests\test_migrations.py` | 535 | +301 | W1（chat 表结构与闸门流转测试） |
| `backend\tests\test_architecture_guards.py` | 730 | +149 | W7/W3（REPLACE 守卫、prompt 守卫） |
| `backend\tests\test_resolver.py` | 725 | +6 / −2 | W3（路径锚定修复，见下） |

`requirements.txt` 的改动是把 `pyyaml` 从传递依赖提升为直接依赖并精确锁定 `==6.0.3`：读 `meta.yaml` 之后本项目直接 `import yaml`，此前它只是 crewai（`pyyaml~=6.0`）与 langchain-core（`>=5.3,<7`）的传递依赖。6.0.3 同时满足两个上游约束。

`test_resolver.py` 的 6 行改动是一处**既有 bug 的修复**：`test_resolver_source_has_no_fallback_model` 原先用 `Path("models/resolver.py")` 这种 cwd 相对路径读文件，从仓库根目录跑 `pytest backend/tests` 时 cwd 不是 `backend\`，会读不到文件。改成用 `__file__` 锚定 `backend_root`，与 `test_architecture_guards.py` 的 `BACKEND_ROOT` 同一写法。

`test_architecture_guards.py` 新增 5 个测试与 1 个测试类：`test_no_replace_writes_on_chat_action_requests`、`test_replace_guard_detects_violation`、`test_no_real_model_names_in_prompt_files`、`TestPromptsDoNotPromiseTools::test_prompts_do_not_offer_database_access`、`::test_tool_phrase_guard_detects_violation`。

尚无 commit。Phase 0-4 成果在 `e3b606e`，上表 47 个文件全部处于未提交状态。

---

## 3 数据库变更与迁移脚本说明

schema 版本由 5 升到 7。迁移目录 `backend\database\migrations\` 现有 7 个 `.sql`：001 基础表、002 FTS5 与 packet 表、003 模型层与 Agent seed、004 Story Bible 生命周期、005 上下文缓存、006 与 007 为本阶段新增。

实测（命令与输出见第 5 节）：`max_version = 7`、`discovered = 7`、迁移名依次为 `initial_schema`、`facts_workflow_audit`、`seed_agents`、`bible_lifecycle`、`context_cache`、`chat_sessions`、`add_current_progress_chapter`。目录内 `.sql` 文件数同为 7，两者一致。

### 3.1 006_chat_sessions.sql（352 行）

**四张业务表。**

`chat_sessions`（`:46`）：`session_id` 主键，`project_id` 外键带 CASCADE，`mode TEXT NOT NULL CHECK (mode IN ('chat', 'create'))`（`:51`），`title`、`cleared_at`、`created_at`、`updated_at`、`last_message_at`。索引 `idx_chat_sessions_project_mode`（`:64`）覆盖 `(project_id, mode, updated_at DESC)`。

`mode` 这一列用 CHECK 而不是查表，是因为两个取值是规格 26.4 明文的封闭集合，不会增长。

`chat_messages`（`:71`）：`seq INTEGER NOT NULL`、`role` 带 `CHECK (role IN ('user','assistant','system'))`（`:78`）、`content`、`intent`、`intent_confidence`、`clarifying_question`，三个溯源外键 `packet_id` / `run_id` / `job_id` 全部 `ON DELETE SET NULL`（纯本地渲染的系统消息不经模型，故可空），`UNIQUE (session_id, seq)`（`:94`）。

`clarifying_question` 独立成列而不是塞进 `content`：反问是系统行为，与用户原话要能分开看。

`chat_action_cards`（`:105`）：`message_id` 外键 CASCADE、`card_type`、`position`、`title`、`payload TEXT NOT NULL DEFAULT '{}'`、`requires_confirmation INTEGER NOT NULL DEFAULT 0 CHECK (requires_confirmation IN (0,1))`（`:118`）、`UNIQUE (message_id, position)`。

`card_type` 不加约束是刻意的：卡片是展示层产物，写错了顶多显示不出来，不会污染数据；取值集合由契约层的判别联合负责。真正需要数据库兜底的是闸门表。

`chat_action_requests`（`:180`）：见 1.2 节。两个索引 `idx_chat_action_requests_pending`（`:208`）与 `idx_chat_action_requests_session`（`:212`）。

**两张取值查表。** `chat_action_status`（`:132`）4 行种子，带 `is_terminal` 列；`chat_action_operation`（`:151`）10 行种子。存在意义有两个：把合法取值集合放在数据库里（可被测试断言、可被排查时直接查看），以及给将来加值留一个不必重建表的落点（一句 `INSERT OR IGNORE`，不必 12 步重建表）。测试 `test_migrations.py::TestSchemaStructure::test_chat_action_status_seed` 与 `::test_chat_action_operation_seed_matches_spec`。

**三个触发器。** 见 1.2 节表格。`RAISE(ABORT)` 而非 `FAIL`/`ROLLBACK`：ABORT 撤销当前语句并保持外层事务可控，由 State Manager 的 `transaction()` 决定整体回滚，契合规格 23.1「数据库写入必须用事务，失败回滚」；ROLLBACK 会直接掀掉整个事务，让调用方无法在同一事务里做补偿。

`chat_action_requests_status_guard` 刻意**不带 `OF` 子句**（`:271`）：`BEFORE UPDATE OF a, b` 只在 a 或 b 出现在 SET 子句里才触发，而闸门要守的不只是「有没有改状态」，还有「批准对象有没有被换掉」，后者的 UPDATE 语句里可能完全不出现 `status`。因此必须守整行。

**列上不写 status 的 CHECK 的理由**：SQLite 改不了列的 CHECK，将来加一个状态就要走 12 步表重建；而触发器可以在后续迁移里 DROP 掉重建，成本为零。

### 3.2 007_add_current_progress_chapter.sql（9 行）

`ALTER TABLE projects ADD COLUMN current_progress_chapter INTEGER DEFAULT 1;`（`:3`）。

对话模式没有 `chapter_id`，但红线有作用域（按章号 / 按卷 / 按角色），解析红线必须知道「现在写到第几章」。这一列就是那个基准，默认 1 表示尚未开始或在第一章。

### 3.3 为什么用 CREATE TABLE IF NOT EXISTS 而非 ADD COLUMN

`runner.py` 用 `executescript` 执行迁移，而 `executescript` 每条语句自动提交。脚本中途失败时前面的语句已落库且不回滚，下次启动会把整份脚本重跑一遍。因此迁移脚本必须幂等。

SQLite 没有 `ADD COLUMN IF NOT EXISTS`，重跑会因 `duplicate column name` 整体失败；而 `CREATE TABLE` / `CREATE INDEX` / `CREATE TRIGGER` 都支持 `IF NOT EXISTS`，种子数据可以用 `INSERT OR IGNORE`。所以 006 全文不含 `ALTER TABLE ... ADD COLUMN`（源码注释 `:35`–`:39` 记录了这条约束）。

**007 是这条规则的例外，必须如实说明。** 它用的正是 `ALTER TABLE ... ADD COLUMN`，因此**这一份迁移不是幂等的**：若它执行成功但版本号写入失败，下次启动重跑会因 duplicate column name 报错。当前不构成问题（`runner.py` 先执行脚本后写版本，同一事务内两者一起成败），但它与 006 的设计原则相悖，属技术债。已列入第 6 节第 8 条。

幂等性实测：`test_migrations.py::TestMigrationApplication::test_migration_is_idempotent` 通过，`::test_fresh_database_reaches_latest_version` 与 `::test_records_checksum_and_name` 通过，`::test_modified_applied_migration_is_rejected` 保证已应用的迁移被改动后会被拒绝而不是静默重跑。

### 3.4 迁移测试实测结论

`tests\test_migrations.py` 全部 99 项通过。其中与本阶段直接相关的：

- 6 张 chat 表存在：`::TestSchemaStructure::test_table_exists[chat_sessions]`、`[chat_messages]`、`[chat_action_cards]`、`[chat_action_requests]`、`[chat_action_status]`、`[chat_action_operation]`。
- 3 个触发器存在：`::test_chat_guard_triggers_exist[chat_action_requests_insert_guard]`、`[chat_action_requests_status_guard]`、`[chat_sessions_mode_guard]`。
- 3 个索引存在：`::test_chat_index_exists[idx_chat_sessions_project_mode]`、`[idx_chat_action_requests_pending]`、`[idx_chat_action_requests_session]`。
- 闸门行为 22 项在 `::TestChatActionGate` 下，含 `test_new_request_must_be_pending`、`test_pending_to_executed_is_rejected`、`test_confirmed_to_executed_is_allowed`、`test_confirmed_cannot_return_to_pending`、`test_confirmed_request_content_is_frozen[payload]`、`[summary]`、`test_action_type_is_immutable`、`test_confirmed_request_ownership_is_frozen[project_id-'p2']`、`[created_at-'2030-01-01']`、`test_terminal_states_have_no_outgoing_edges`、`test_session_mode_is_immutable`、`test_guards_hold_with_foreign_keys_off`。

外键均带 `ON DELETE CASCADE` 或 `SET NULL`，无悬挂引用。**运行库 `D:\Novel-OS-Desktop-Data\novel_os.db` 本轮全程未触碰**，所有迁移测试都在 pytest 的临时库上跑（`--basetemp` 钉在 `pytest.ini:21`）。

---

## 4 如何运行与如何验证的具体步骤

> 本轮按要求没有起 sidecar，也没有访问运行库。下面的启动与接口命令给后续人工验证使用；第 5 节的 pytest / compileall / 迁移发现命令已实际执行。

### 4.1 前置与启动 sidecar

```powershell
# 在 D 盘固定工作区执行；不要用系统 python。
cd D:\Novel-OS-Desktop\backend
.\.venv\Scripts\Activate.ps1

# 只扫描迁移目录，不访问也不写运行库。
.\.venv\Scripts\python.exe -c "from database.migrations.runner import discover_migrations; ms=discover_migrations(); print('max_version =', max(m.version for m in ms)); print('files =', [m.name for m in ms])"

# 启动 sidecar。
# 注意：这一步会按应用生命周期初始化数据库；本报告的 W13 实测刻意没有执行它，
# 因为运行库 D:\Novel-OS-Desktop-Data\novel_os.db 不得触碰。
.\.venv\Scripts\python.exe main.py
```

sidecar 的端口与令牌按既有启动协议提供。以下以 `$BaseUrl` 和 `$Headers` 占位；请替换为启动日志给出的实际值。

```powershell
$BaseUrl = 'http://127.0.0.1:<port>/api'
$Headers = @{ 'X-Novel-OS-Token' = '<token>' }
$ProjectId = '<project_id>'
```

### 4.2 26.4 八接口的可照抄请求与预期形态

```powershell
# 1. POST /api/chat/sessions —— 新建 chat 会话；预期 201，含 session_id / mode。
$chatSession = Invoke-RestMethod -Method Post -Uri "$BaseUrl/chat/sessions" -Headers $Headers -ContentType 'application/json' -Body (@{
  project_id = $ProjectId; mode = 'chat'; title = '设定讨论'
} | ConvertTo-Json)
$chatSession

# 2. GET /api/chat/sessions —— 仅列 chat 模式；预期数组，每项含 session_id、mode、更新时间。
Invoke-RestMethod -Uri "$BaseUrl/chat/sessions?project_id=$ProjectId&mode=chat" -Headers $Headers

# 3. DELETE /api/chat/sessions/{id} —— 预期中文成功说明；消息和卡片删除，操作审计单据保留且 session_id 置空。
Invoke-RestMethod -Method Delete -Uri "$BaseUrl/chat/sessions/$($chatSession.session_id)" -Headers $Headers

# 重建会话，供下列步骤使用。
$chatSession = Invoke-RestMethod -Method Post -Uri "$BaseUrl/chat/sessions" -Headers $Headers -ContentType 'application/json' -Body (@{
  project_id = $ProjectId; mode = 'chat'
} | ConvertTo-Json)
$SessionId = $chatSession.session_id

# 4. GET /api/chat/sessions/{id}/messages —— 预期按 seq 升序的消息数组；新会话是空数组。
Invoke-RestMethod -Uri "$BaseUrl/chat/sessions/$SessionId/messages" -Headers $Headers

# 5. POST /api/chat/sessions/{id}/messages —— 预期含 job_id、message_id、intent、confidence、content、cards。
# Phase 5 的 IntentDispatcher 是占位实现，实际会固定判为 casual_chat；不需要真实 API Key。
Invoke-RestMethod -Method Post -Uri "$BaseUrl/chat/sessions/$SessionId/messages" -Headers $Headers -ContentType 'application/json' -Body (@{
  project_id = $ProjectId; content = '请列出当前人物'; tags = @('角色A')
} | ConvertTo-Json)

# 6. GET /api/chat/sessions/{id}/stream —— SSE；预期 event: data / card / done，或 event: error。
# curl.exe -N 禁止缓冲，方便观察事件逐条到达。
curl.exe -N -H "X-Novel-OS-Token: <token>" "$BaseUrl/chat/sessions/$SessionId/stream"

# 7. POST /api/chat/intent —— 不落库的调试分类；预期 IntentResult（intent、confidence、reasoning；unknown 时另含 clarifying_question）。
Invoke-RestMethod -Method Post -Uri "$BaseUrl/chat/intent" -Headers $Headers -ContentType 'application/json' -Body (@{
  project_id = $ProjectId; user_input = '角色A现在知道什么？'; tags = @('角色A')
} | ConvertTo-Json)

# 8. POST /api/chat/actions/execute —— 必须先确认 action request；预期 status=completed/failed + result。
# 注意：规格文本把 action_type 放路径；实现选择 /execute + request_id 请求体，以已确认单据为唯一权威。
$RequestId = '<confirmed_request_id>'
Invoke-RestMethod -Method Post -Uri "$BaseUrl/chat/actions/execute" -Headers $Headers -ContentType 'application/json' -Body (@{
  request_id = $RequestId
} | ConvertTo-Json)
```

确认闸门的两个补充请求：

```powershell
# 先确认；预期 pending -> confirmed。
Invoke-RestMethod -Method Post -Uri "$BaseUrl/chat/actions/$RequestId/confirm" -Headers $Headers

# 或拒绝；预期 pending / confirmed -> rejected，要求中文原因。
Invoke-RestMethod -Method Post -Uri "$BaseUrl/chat/actions/$RequestId/reject" -Headers $Headers -ContentType 'application/json' -Body (@{
  reason = '暂不采用'
} | ConvertTo-Json)
```

### 4.3 冷启动 8 步状态怎么看

```powershell
# GET /api/chat/coldstart/{project_id}
Invoke-RestMethod -Uri "$BaseUrl/chat/coldstart/$ProjectId" -Headers $Headers | ConvertTo-Json -Depth 8
```

预期响应是以下两种之一：

```json
// 尚未就绪：只返回第一个不满足步骤。
{
  "ready": false,
  "step": 5,
  "title": "生成第一卷卷纲",
  "message": "……",
  "ui_hint": { "action": "open_outline_editor", "project_id": "…" },
  "skippable": true,
  "phase": "Phase 6"
}

// 前 7 步均满足。
{ "ready": true, "step": 8, "title": "进入章节生成流程", "message": "……" }
```

第 7 步未配置 StyleProfile 时，要看 `skippable: true`、`phase: "Phase 8"` 和 `message` 是否明确写出「跳过后 AI 味检测的统计层没有基线可比，只能跑规则层」。

### 4.4 哪些步骤需要真实模型 API，Phase 5 用什么替代

| 场景 | 真实模型期望 | Phase 5 实际行为 | 是否需 API Key |
| --- | --- | --- | --- |
| 意图分类 | `IntentDispatcherAgent` 调 `conversation_reasoning` 槽位模型，输出 Intent + 置信度 | `_execute()` 固定 `casual_chat / 0.85` | 否 |
| 设定自然语言整理 | `SettingStructurerAgent` 调设定整理槽位，输出 SettingProposal | `_execute()` 固定一条「占位角色」candidate 提案 | 否 |
| SSE | 订阅 job 的真实模型流式 token | 最后一条 assistant 消息按空格 fake 分段推送 | 否 |
| 生成 3 个剧情方案 | 已注册 `plot_planner` 单 Agent 生成候选 | `chat_service.py:443` 生成结构化卡片骨架，未调用 Agent | 否 |
| 创作 / 审校 / 润色 / 重写 / MemoryPatch | 后续工作流和模型 | 仅确认单据 + 执行器中文占位结果 | 否 |

所有自动化测试默认使用 Fake / stub，不依赖真实 API Key，符合规格 24.1。真实模型接入时，需补 Provider 解析、指数退避、超时配置、流式 job 订阅与真实 token/cost 记录。

---

## 5 已通过的测试与测试命令

`--basetemp` 已钉死在 `pytest.ini:21`（`D:/Novel-OS-Desktop/.tmp/pytest`），不需要在命令行重复指定，也不要覆盖成 C 盘路径。

**一条操作提醒（本轮实测踩到）**：由于 `--basetemp` 是固定路径，**不能并发跑多个 pytest 会话**——它们会互相清理同一个临时目录，报 `FileExistsError: [WinError 183]` 与 `PermissionError: [WinError 32]`。本轮首次并行执行时命中了这个问题，串行重跑后全绿。这是操作方式问题，不是代码缺陷。

### 5.1 全量回归

```powershell
cd D:\Novel-OS-Desktop\backend
.\.venv\Scripts\python.exe -m pytest
```

统计行原样复制：

```text
================ 1264 passed, 24 warnings in 71.15s (0:01:11) =================
```

Phase 4 交付时为 951 passed，本阶段净增 313 项，无回归，0 failed。

### 5.2 测试间顺序依赖

`pytest-randomly` **未安装**，实测插件列表只有：

```text
pytest                                   9.1.1
pytest-asyncio                           1.4.0
```

因此改用「倒序传入全部测试文件」来验证顺序无关性（等价于换一个确定性的执行序）：

```powershell
$files = (Get-ChildItem tests\test_*.py | Sort-Object Name -Descending | ForEach-Object { "tests/$($_.Name)" })
.\.venv\Scripts\python.exe -m pytest -p no:randomly @files
```

```text
===================== 1264 passed, 26 warnings in 46.17s ======================
```

`-p no:randomly` 在未安装该插件时是无害的空操作。倒序与默认序都是 1264 passed，无测试间顺序依赖。

（另有一次单独的 `-p no:randomly` 默认序运行，结果 `1264 passed, 24 warnings in 45.44s`。）

### 5.3 架构守卫与禁止项专项

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_architecture_guards.py tests/test_chat_mode_forbidden.py tests/test_chat_confirmation_gate.py tests/test_creation_params.py
```

```text
======================== 64 passed, 1 warning in 6.96s ========================
```

四文件分别为 24 / 7 / 8 / 25 项，合计 64，全绿。

### 5.4 编译检查

```powershell
.\.venv\Scripts\python.exe -m compileall agents api services schemas database tests
```

结论：**exit code 0，无 SyntaxError、无编译失败**。六个目录（含 `database\migrations`、`tests\support` 两个子目录）全部通过。`.venv` 未被纳入（命令只传了这六个目录名）。首次运行时多数模块已有缓存字节码，输出中显式 `Compiling` 的是 `tests\` 下的 35 个测试文件与 `conftest.py`，其余目录报 `Listing` 表示已是最新。

### 5.5 迁移测试

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_migrations.py
.\.venv\Scripts\python.exe -c "from database.migrations.runner import discover_migrations; ms=discover_migrations(); print('max_version =', max(m.version for m in ms)); print('discovered =', len(ms)); print('names =', [m.name for m in ms])"
(Get-ChildItem database\migrations\*.sql | Measure-Object).Count
```

```text
============================= 99 passed in 2.65s ==============================
max_version = 7
discovered = 7
names = ['initial_schema', 'facts_workflow_audit', 'seed_agents', 'bible_lifecycle', 'context_cache', 'chat_sessions', 'add_current_progress_chapter']
7
```

`max_version = 7`、发现 7 份迁移、目录内 7 个 `.sql` 文件，三者一致。

### 5.6 逐文件收集数（全 36 个测试文件）

命令：对每个文件跑 `python -m pytest --collect-only -q tests/<file>` 并取「N tests collected」。

| 文件 | 收集项 | 归属 |
| --- | --- | --- |
| `test_chat_sessions.py` | 28 | W1 |
| `test_migrations.py` | 99 | W1 追加（Phase 1 起既有文件） |
| `test_chat_contracts.py` | 58 | W2 |
| `test_prompt_files.py` | 36 | W3 |
| `test_prompt_loader.py` | 10 | W4 |
| `test_agents.py` | 11 | W4 |
| `test_context_builder_chat.py` | 4 | W5 |
| `test_chat_query_service.py` | 15 | W6 |
| `test_chat_action_service.py` | 19 | W7 |
| `test_chat_mode_forbidden.py` | 7 | W8 |
| `test_chat_confirmation_gate.py` | 8 | W8 |
| `test_chat_service.py` | 14 | W9 |
| `test_chat_router.py` | 18 | W10 |
| `test_coldstart_service.py` | 21 | W11 |
| `test_creation_params.py` | 25 | W12 |
| `test_architecture_guards.py` | 24 | W3/W7 追加（既有文件） |
| `test_asset_layering.py` | 51 | Phase 3 |
| `test_bible_api.py` | 60 | Phase 3 |
| `test_bible_contracts.py` | 134 | Phase 3 |
| `test_bible_service.py` | 46 | Phase 3 |
| `test_projects_api.py` | 66 | Phase 3 |
| `test_context_packet_contract.py` | 64 | Phase 4 |
| `test_token_estimation.py` | 36 | Phase 4 |
| `test_checkpointer.py` | 29 | Phase 1 |
| `test_state_manager.py` | 41 | Phase 1 |
| `test_search.py` | 35 | Phase 1 |
| `test_crew_llm.py` | 23 | Phase 2 |
| `test_fake_provider.py` | 24 | Phase 2 |
| `test_models_api.py` | 58 | Phase 2 |
| `test_real_providers.py` | 68 | Phase 2 |
| `test_resolver.py` | 48 | Phase 2（W3 修路径 bug） |
| `test_secret_store.py` | 35 | Phase 2 |
| `test_launch_token.py` | 13 | Phase 0 |
| `test_paths_and_logging.py` | 17 | Phase 0 |
| `test_sidecar_database_wiring.py` | 6 | Phase 0/1 |
| `test_telemetry_disabled.py` | 13 | Phase 0 |
| **合计** | **1264** | |

逐文件收集数之和 1264，与全量运行的 1264 passed 分毫不差。

**Phase 5 新增文件合计**（W1-W12 的 15 个新测试文件）：28 + 58 + 36 + 10 + 11 + 4 + 15 + 19 + 7 + 8 + 14 + 18 + 21 + 25 = **274 项**。Phase 4 收官 951 项，本阶段净增 313 项，差额 39 项来自 `test_migrations.py`（+301 行新代码，chat 表结构与闸门流转）与 `test_architecture_guards.py`（+149 行，5 个新测试）这两个既有文件的追加。

一点口径说明：收集数不等于源码里 `def test_` 的函数数，差额来自 `@pytest.mark.parametrize` 展开。计数一律以 pytest 收集数为准。

### 5.7 覆盖范围概述

- **契约层** —— 16 意图枚举与标签键集合、`unknown` 双向反问约束、15 卡枚举与判别联合完整性、`CARD_TO_ACTION` 三处判断、10 类操作与数据库查表双向相等、SettingProposal 拒 canon 目标、`extra="forbid"`。
- **持久层与模式隔离** —— 两模式历史不混、按模式列会话、分别清空、清空保留审计单据、切换模式即新建会话、mode 不可 UPDATE、seq 自增与 per-session、卡片随消息落库、意图与反问入库。
- **确认闸门** —— 新建只能 pending、跳过确认被拒、确认后可执行、重复确认报中文错、拒绝需原因、拒绝后不可执行、已执行不可再拒、内容与归属冻结、action_type 不可改、终态无出边、外键关闭时守卫仍生效。
- **禁止项** —— 6 条各有对应测试，见完成标准第 8 条的映射表。
- **对话模式上下文** —— 基本组装、红线按 `current_progress_chapter` 解析、章节目标缺失标 `no_data`、对话历史不进 sections。
- **冷启动** —— 8 步逐步判定、三种起点、第 5/6/7 步 UI 提示与 `phase` 标注、前 4 步不可跳、部分覆盖不算过、candidate 大纲不计入、只返回第一个未满足步骤、端点 404。
- **十参数** —— 逐参数单独更新不互相覆盖（11 项参数化）、非法值被拒且不写库、跨字段校验中文错误、genre 不被隐式覆盖、Agent 输出 schema 不含参数字段、守卫自检。
- **Prompt 落盘** —— 目录结构、meta 与版本文件齐备、五段结构与规格顺序、占位符已登记、两类填充源不相交、正例可通过 schema 校验、负例被标记、meta 与数据库 seed 的温度与 JSON 要求一致。

---

## 6 已知问题与限制

W14 已关闭本报告原先记录的两项 Phase 5 收尾缺口：查询入口现覆盖 FTS5/Lorebook/伏笔/时间线，路由已隔离；Plan/Candidate 在 confirmed 闸门后由 State Manager 事务写入，且永不接受 canon 目标。其余限制均属于明确的后续 Phase 范围，不作为 W14 缺口。
### 6.1 后续 Phase 范围限制

- 意图分发与设定抽取仍是本地占位 Agent；真实 Provider、Fake Provider 接线、token/cost 与 `agent_runs` 生产落库属于 Phase 7。
- SSE 当前是本地 fake 分段；真实模型流属于 Phase 7。
- 章节目标、Blueprint、大纲产出与其他工作流 Action Card 仍由 Phase 6/7/8 实现。
- AI Studio 前端明确按修订后的标准归入 Phase 10，本轮未修改 `frontend/src/`。
- TruthEvent、Review Findings、运行日志摘要等尚未产出的数据仍返回结构化中文说明；叙事线运行态推进属于后续工作流。
- 迁移 007 的历史幂等性技术债、可空项目参数的 PATCH 清空语义等既有问题未在本轮扩大范围。

---


### 6.1 后续 Phase 范围限制

- 意图分发与设定抽取仍是本地占位 Agent；真实 Provider、Fake Provider 接线、token/cost 与 `agent_runs` 生产落库属于 Phase 7。
- SSE 当前是本地 fake 分段；真实模型流属于 Phase 7。
- 章节目标、Blueprint、大纲产出与其他工作流 Action Card 仍由 Phase 6/7/8 实现。
- AI Studio 前端明确按修订后的标准归入 Phase 10，本轮未修改 `frontend/src/`。
- TruthEvent、Review Findings、运行日志摘要等尚未产出的数据仍返回结构化中文说明；叙事线运行态推进属于后续工作流。
- 迁移 007 的历史幂等性技术债、可空项目参数的 PATCH 清空语义等既有问题未在本轮扩大范围。

### 6.2（已由 W14 关闭）查询集合与路由缺口

W14 已补齐 FTS5、Lorebook、伏笔和时间线查询，并修正 `QUERY_FORESHADOW`、`QUERY_TIMELINE` 与 `ASK_SETTING` 的路由。伏笔只查询 `foreshadow`，时间线只查询 `timeline_event`，不再与叙事线或 TruthEvent 混淆。`backend\tests\test_chat_query_gaps.py` 已验证 MATCH、LIKE、中文结构化空结果、类型隔离与路由。

### 6.3 两个 Agent 的模型调用是硬编码占位，没接 Fake Provider 也没接真实模型

`agents\intent_dispatcher.py:99` 的 `_execute()` 返回固定 `casual_chat / 0.85`；`agents\setting_structurer.py:101` 返回固定一条「占位角色」。两处注释都写「Phase 5 占位实现，尚未接入真实 LLM」。

**这里有一处与规格 24.1 的张力需要明确**：规格 24.1 要求「所有 Agent 与工作流测试默认使用 Fake Provider」，项目里 Fake Provider 是有的（`test_fake_provider.py` 24 项，Phase 2 交付）。但这两个 Agent 的 `_execute()` 根本没有 Provider 这一层——它不是「用 Fake Provider 替代真实 Provider」，而是「跳过了 Provider 抽象直接返回字面量」。`agents\` 目录下 grep `FakeProvider|fake_provider` 零命中。

后果：三次重试逻辑（`base.py:88`）在测试里只能靠 mock `_execute` 抛 `ValidationError` 来覆盖（`test_agents.py::TestBaseAgentRetryLogic::test_all_three_attempts_fail`），无法验证「模型返回非法 JSON 时会怎样」这类 Fake Provider 本该模拟的场景。规格 24.1 明列 Fake Provider 要能「模拟超时、限流、返回非法 JSON、返回空内容」，这四种情形当前都没有经 Agent 链路验证过。

**承接**：Phase 7 接真实模型时，`_execute()` 应改为经 ModelResolver 取 Provider 再调用，测试注入 Fake Provider。届时补齐超时 / 限流 / 非法 JSON / 空内容四类模拟。

### 6.4 前端零改动，「前端最小可见」未交付

范围界定第 3 条写「按后端完整 + 前端最小可见交付」。**前端在 Phase 5 期间没有任何改动**：`frontend\src\` 下仍是 Phase 0 的 6 个文件（`app\App.tsx`、`main.tsx`、`services\sidecarClient.ts`、`stores\sidecarStore.ts`、`styles\global.css`、`types\sidecar.ts`），`grep -ril "chat" frontend/src` 零命中，`App.tsx:1`–`:8` 的注释仍写「Phase 0 的验证界面」。`git status` 的 41 个条目里没有任何 `frontend/` 路径。

**影响面**：对话模式当前只能通过 HTTP 接口验证，桌面应用里点不到。第 4.3 节要看的冷启动 8 步状态、第 7 步跳过提示、操作确认界面全都只有结构化响应字段，没有呈现它们的界面。规格 18.2 的完善属 Phase 10，但「最小可见」这一档本该在本阶段交付。

**为什么不在 W13 补**：W13 是回归与报告，加前端页面是新功能开发，且需要独立的验证手段（规格 24.2 的 UI 测试层）。

**承接**：建议在 Phase 6 开工前补一个最小对话页（会话列表 + 消息流 + 卡片按钮 + 冷启动状态条），或明确把它并入 Phase 10 并在 `phase-completion-criteria.md` 里记下这次范围调整。这是需要用户裁决的一项。

### 6.5 tokens_in=100 / tokens_out=50 是占位值

`agents\base.py:109`–`:110` 与 `:132`–`:133`，四处硬编码，注释写「Phase 5 占位值」。`envelope.py:115`–`:116` 的 `cached_tokens=0` 与 `cost=0.0` 同样是占位（注释「Phase 5 暂未实现缓存追踪 / 成本计算」），`:102` 的 `model_config_id=None` 也是。

**影响面**：任何基于 token 或成本的统计都不能用。规格 19.3 要求 agent_runs 记录 token 与成本，当前记的是常数。

**附带发现**：`to_agent_run_dict()`（`envelope.py:79`）定义了完整的 22 列映射，但全项目只有 `test_agents.py:79` 调用它——**没有任何生产代码把 Agent 运行落进 `agent_runs` 表**。`chat_messages.run_id` 这一列（`006:91`）因此恒为 NULL。这意味着规格 17.1 的运行记录在 Phase 5 实际上没有落库，只是契约就绪。

**承接**：Phase 7 接真实模型时一并补真实 token 计数、成本计算与 agent_runs 落库。

### 6.6 四类查询在本 Phase 必然为空

TruthEvent → Phase 7、Review Findings → Phase 8、运行日志摘要 → Phase 7/9、部分叙事线数据 → Phase 6/7。这是开工裁定的既定范围，通路已打通，返回 `{"available": False, "reason": "…"}` 结构化中文说明而非空数组。

**一处口径差异**：`chat_query_service.py:353` 的文档字符串把运行日志摘要标为「Phase 9」，而裁决写「Phase 7/9」。差异不影响行为（返回的 reason 文案没有提阶段号），但文档措辞不一致。另外 `:344` 与 `:357` 的行内注释写「Phase 5-7 无审校工作流」「Phase 5-8 无 Agent 运行日志表」，后者与实际不符——`agent_runs` 表从迁移 002 起就存在（`test_migrations.py::TestSchemaStructure::test_table_exists[agent_runs]` 通过），真正的原因是没有生产代码往里写（见 6.5）。注释该说「表在但无数据」而不是「无表」。

### 6.7 `agents\envelope.py:79` 的返回标注是小写 `any`

`def to_agent_run_dict(self) -> dict[str, any]:` —— 应为 `typing.Any`。小写 `any` 是内置函数，作为类型参数在运行时不报错（注解不求值），静态检查会报。纯标注瑕疵，不影响运行。已实测确认位置与写法。

**承接**：任何一次接触该文件时顺手改掉。不单独开工作项。

### 6.8 迁移 007 不幂等

007 用 `ALTER TABLE projects ADD COLUMN`，而 SQLite 没有 `ADD COLUMN IF NOT EXISTS`。006 全文刻意避开 ALTER 并在注释里写明了理由（`006:35`–`:39`），007 与这条原则相悖。当前不出问题（`runner.py` 的脚本执行与版本写入同成同败），但一旦出现「脚本成功、版本写入失败」的窗口，重跑会因 duplicate column name 整体失败。

**承接**：Phase 6 若有新迁移，可考虑把该列迁移改写为侧表或在 runner 侧加列存在性检查。风险很低，优先级低。

### 6.9 `target_total_words` 等可空字段无法通过 PUT 清空

W12 备案的 DTO 机制限制。`ProjectUpdateRequest` 的可空字段用 `None` 表示「本次不修改」，因此无法表达「把这个值清空」——两种语义共用了同一个 `None`。受影响的是 `target_total_words`、`chapter_target_words`、`chapter_word_tolerance`、`scenes_per_chapter_min` / `_max`、`hook_required`、`pov_mode`、`revision_max_rounds`、`candidate_count`、`chapter_token_budget`（`schemas\project.py:94`–`:106`）。

**影响面**：用户设过预计总字数之后改不回「未设定」，只能改成另一个数。

**承接**：需要时引入哨兵值（如 `Field(default=UNSET)`）或 PATCH 语义的显式 `null` 支持。属通用 DTO 机制问题，不限于本阶段，建议在有第二个同类需求时统一处理。

### 6.10 SSE 是 fake 分段

`api\chat_router.py:273`。取最后一条 assistant 消息，按空格切片、50ms 一片。事件类型与终止语义齐备，但不是真实模型流。Phase 7 接真实流时替换为订阅 job 的实时输出。测试名 `test_stream_response_fake_chunks` 如实反映了这一点。

另有两处小限制：只推最后一条消息（`:291`），最后一条不是 assistant 时返回 400（`:293`）；`list_messages(limit=10)` 取尾部，若一次会话最后 10 条里没有 assistant 消息就取不到。

### 6.11 若干处 Phase 5 骨架文案

- `chat_service.py:263`：`ASK_SETTING` 意图返回字面量「这是设定查询结果的占位符，W9 骨架实现」——问设定当前拿不到真实答案。
- `chat_service.py:445`：`BRAINSTORM_PLOT` 返回「以下是三个剧情方向建议（骨架实现）：」，并未调用 `plot_planner` Agent 生成候选。裁决第 2 条说「用已注册的 plot_planner 单 Agent 出候选」，这一点**未实现**，只发了一张 `GENERATE_PLOT_OPTIONS` 卡片骨架。
- `chat_service.py:492`：润色 / 重写卡片的 `payload.selection` 直接塞用户输入，注释标「占位符」——真实选区需要前端传 span。
- `chat_query_service.py` 的 `query_chapter_content` 在 `chat_service.py:256` 被固定传 `None` 章号，注释「chapter_number 提取属 Phase 6 章节向导」。

**承接**：`ASK_SETTING` 与 `brainstorm_plot` 应在补齐 6.2 的查询方法时一并处理；选区与章号需要前端配合，随 6.4 的最小界面或 Phase 10 落地。

### 6.12 `setting_structuring` 与 `setting_extraction` 槽位名不一致

完成标准第 9 条写 `setting_structuring` 槽位，实现与数据库 seed 用 `setting_extraction`（`agents\setting_structurer.py:47`）。代码侧三处（Agent、meta.yaml、迁移 003）自洽且有测试钉住（`test_prompt_files.py::TestMetaYaml::test_agent_id_is_registered_in_database`），是标准表述与既有 seed 的用词差异。留档不改：改名要同时动三处，收益只是对齐一个措辞。

---

## 7 下一阶段计划

Phase 6 范围（规格第 22 章 `:1259`）：**大纲系统 —— 三级大纲、滚动近纲更新**。

### 7.1 Phase 6 本身的范围

三级大纲指卷纲 / 近纲 / 单章纲，资产类型 `AssetType.OUTLINE`（`schemas\bible.py:110`）已在 Phase 3 就位，Phase 6 要做的是三级之间的层级关系、生成流程与滚动更新机制。滚动近纲更新的含义是随着章节推进，近纲窗口向前滑动并按已提交内容修正后续几章的计划。

不展开成完整拆解表，留待 Phase 6 开工时按 W 编号细分。

### 7.2 本 Phase 遗留的对接点

W14 已完成本报告原先列出的两项查询与提案写入收尾工作：

1. `ChatQueryService` 现提供 `query_foreshadows`、`query_timeline`、`query_lorebook`、`query_fulltext`；查询分别限定 `foreshadow` / `timeline_event`，全文检索复用 Repository 与 `database.search` 的 MATCH/LIKE 策略，空输入、纯标点和无结果均返回结构化中文说明。
2. `ChatService` 已修正伏笔、时间线路由，`ASK_SETTING` 已查询 Lorebook；Plan/Candidate 仅在 confirmed 请求下经 State Manager 事务写入 `plan` / `candidate`，不会写入 `canon`。

后续阶段对接点仅包括：冷启动第 5、6 步的实际大纲产出与大纲系统（Phase 6）；真实模型、Fake Provider 接线、SSE 真实流、创作/审校/修订工作流及 Crew（Phase 7/8）；AI Studio UI（Phase 10）。

### 7.3 不属于 Phase 6 的遗留项

以下遗留项明确归后续阶段，Phase 6 不处理：真实模型调用与 Fake Provider 接入、token/cost 真实计数与 agent_runs 落库、SSE 真实流（均属 Phase 7）；审校 / 润色 / 重写三类工作流的执行器（Phase 8）；三个命名 Crew 含 Roundtable Crew（Phase 7 统一验收）；AI Studio 界面完善（Phase 10）。

按规格 30.1 第 12 条，Phase 5 在此停止，等待明确确认后再进入 Phase 6。

---

## 完成标准逐条对照

对照 `docs\phase-completion-criteria.md:39`–`:51`，**共 13 条 checkbox**。判定汇总：**达标 8 条、部分达标 5 条、未达标 0 条**。

### 标准 1（`:39`）

**原文**：对话模式与创作模式**历史独立、状态独立、权限独立、可切换、可分别清空**（规格 4 章开头三句，这是本 Phase 最容易漏的一条）。

**判定**：达标

**证据**：

- 落点是 `chat_sessions.mode`：`backend\database\migrations\006_chat_sessions.sql:51`（`CHECK (mode IN ('chat','create'))`），契约侧 `backend\schemas\chat.py:39` 的 `ChatMode`。
- 历史独立 —— 消息只挂 session、session 只属一个 mode，查询按 `(project_id, mode)` 过滤。索引 `idx_chat_sessions_project_mode`（`006:64`）。测试 `backend\tests\test_chat_sessions.py::TestModeIsolation::test_histories_do_not_mix`、`::test_sessions_are_listed_per_mode`；服务层 `backend\tests\test_chat_service.py::test_mode_isolation`。
- 可分别清空 —— `state_manager.py:1792` 的 `clear_chat_history(project_id, mode)`。测试 `test_chat_sessions.py::TestModeIsolation::test_clearing_one_mode_leaves_the_other_intact`、`::test_clearing_keeps_session_row_with_timestamp`、`::test_clearing_preserves_action_request_audit`；`test_chat_service.py::test_clear_history_separate`。
- 可切换 —— 切换即新建会话，mode 写入后不可 UPDATE。触发器 `chat_sessions_mode_guard`（`006:344`）。测试 `test_chat_sessions.py::TestModeIsolation::test_switching_mode_means_new_session`、`test_migrations.py::TestChatActionGate::test_session_mode_is_immutable`、`::test_session_same_mode_update_is_allowed`（同值自更新放行，避免改 title 时误伤）。
- 状态独立 —— `chat_messages.seq` per-session 自增（`006:77`、`UNIQUE (session_id, seq)` 于 `:94`）。测试 `test_chat_sessions.py::TestMessageAppend::test_seq_increments_within_session`、`::test_seq_is_per_session`。
- 权限独立 —— 对话模式的写权限被限制在 `chat_action_requests` 这一道闸门内，`ActionType` 只有规格 4.3 的 10 类（`schemas\chat.py:170`，与 `chat_action_operation` 表双向相等）。测试 `test_chat_contracts.py::TestActionTypeMatchesDatabase::test_enum_equals_table`、`test_chat_mode_forbidden.py::test_cannot_bypass_action_request`。

**说明**：五个维度全部有落点与测试。「权限独立」的对侧（创作模式的权限边界）属 Phase 7，本阶段只能证明对话模式这一侧受限，这与 Phase 5 边界一致。

### 标准 2（`:40`）

**原文**：Intent Dispatcher 覆盖 4.5 节 16 个意图，含 `unknown`。`unknown` 必须反问用户、不得猜测执行，且这条要落在代码结构上（如返回类型强制携带反问文案），不是仅写在 prompt 里。

**判定**：部分达标

**证据（达标部分）**：

- 16 个意图 —— `backend\schemas\chat.py:63` 的 `IntentType`，成员 `:72`–`:87`，顺序与规格 `:308`–`:323` 一致。测试 `backend\tests\test_chat_contracts.py::TestIntentEnum::test_sixteen_intents`、`::test_unknown_is_a_member`。
- **反问落在类型层** —— `schemas\chat.py:143` 的 `model_validator` `check_unknown_carries_question`，双向约束：`unknown` 必须带反问（`:147`）、非 `unknown` 不得带反问（`:152`）。测试 `test_chat_contracts.py::TestIntentResult::test_unknown_requires_clarifying_question`、`::test_unknown_with_blank_question_is_rejected`、`::test_known_intent_must_not_carry_question`、`::test_known_intent_without_question_is_valid`。
- 不猜测执行 —— `chat_service.py:192` 见 `needs_clarification` 即走 `_handle_unknown()`（`:232`），不进任何查询或写操作分支。测试 `test_chat_service.py::test_handle_unknown_intent_returns_clarification`、`test_chat_router.py::test_send_message_unknown_intent`。
- 意图清单不落第三份 —— `INTENT_LABELS`（`:95`）生成 prompt 的 `{{intent_catalog}}`（`agents\intent_dispatcher.py:86`）。测试 `test_chat_contracts.py::TestIntentLabels::test_keys_match_enum`、`::test_unknown_label_states_the_rule`。

**缺口**：`agents\intent_dispatcher.py:99` 的 `_execute()` 硬编码返回 `casual_chat / 0.85`（`:114`–`:119`），不调任何模型。实跑时永远判为 `casual_chat`，另外 15 个意图的分派路径只能靠测试直接注入 `IntentResult` 来驱动。

**承接 Phase**：Phase 7（真实模型接入）。

**为什么这在 Phase 5 边界内是正确的取舍**：标准原文要求的是「覆盖 16 个意图」与「反问落在代码结构上」，这两件事都做到了且不依赖模型。而真实分类要先有 Provider 解析与调用链路——规格 22 章把「LangGraph 全流程、流式输出」放在 Phase 7，模型调用的完整落地在那里。在 Phase 5 强行接模型会把 Phase 7 的范围提前吃掉一半，且无法验证（规格 24.1 要求测试不依赖真实 API Key）。当前形态的价值在于：类型层约束一旦立住，将来无论模型返回什么，「unknown 却没有反问文案」的结果都构造不出来。

### 标准 3（`:41`）

**原文**：意图分发 Agent 用 `intent_dispatcher`（规格 27.4）与 `conversation_reasoning` 槽位（规格 7.4），输出含 Intent + 置信度。

**判定**：部分达标

**证据（达标部分）**：

- `agents\intent_dispatcher.py:42`–`:48`：`agent_id="intent_dispatcher"`、`capability_slot="conversation_reasoning"`、`output_schema=IntentResult`。
- 输出含 Intent + 置信度 —— `schemas\chat.py:134`（`intent: IntentType`）与 `:137`（`confidence: float = Field(ge=0.0, le=1.0)`）。测试 `test_chat_contracts.py::TestIntentResult::test_confidence_range`（参数化）、`test_agents.py::TestIntentDispatcherAgent::test_run_returns_intent_result`。
- agent_id 在数据库中已登记 —— 迁移 003 的 seed，测试 `test_prompt_files.py::TestMetaYaml::test_agent_id_is_registered_in_database`、`::test_agent_id_matches_directory`。
- 置信度不影响分派 —— `schemas\chat.py:135` 注释说明理由：让它影响分发等于引入一个没有校准依据的阈值。低置信度只用于 UI 提示与调试统计。

**缺口**：`capability_slot` 声明了但没有真正参与模型解析。`agents\intent_dispatcher.py:39` 的 `model_id` 默认 `"fake/test-model"`，`base.py` 未经 `ModelResolver` 取绑定模型。因此「用 conversation_reasoning 槽位」当前只是一个字符串声明，不是一条生效的绑定。

**承接 Phase**：Phase 7。

**为什么正确**：与标准 2 同源。槽位声明是接线口，Phase 7 接 ModelResolver 时只需替换 `_execute()`，声明本身不用改。

### 标准 4（`:42`）

**原文**：4.2 节 12 类只读查询全部可用，且都经 ContextPacket，不允许 Agent 自行查库。

**判定**：达标

**W14 更新**：已补齐 `query_foreshadows`、`query_lorebook`、`query_fulltext` 与 `query_timeline`；全文检索经 `ChapterRepository.search_fulltext()` 复用 `database.search`，三字符及以上为 FTS5 MATCH、两字符及以下为安全 LIKE 回退。空字符串、纯标点与无命中均返回包含 `available=False`、`kind`、中文 `reason` 的结构化结果。`QUERY_FORESHADOW` 已仅路由伏笔，`QUERY_TIMELINE` 已仅路由 `timeline_event`，`ASK_SETTING` 已查询 Lorebook。专项测试 `test_chat_query_gaps.py` 覆盖以上路径。

**证据（既有达标部分）**：

- `services\chat_query_service.py`（404 行）12 个查询方法，全部经 Repository，模块内无 `from database.connection import Database`（源码 `:35`–`:36` 明示）。
- **Agent 不自行查库**有架构守卫：`tests\test_architecture_guards.py::TestAgentsCannotAccessDatabase::test_no_forbidden_imports`（禁止 `agents\` 导入 `Database` 等，禁用清单见 `:50`）、`::test_guard_detects_violation`（守卫自检，用人造违例验证守卫有效）、`::test_guard_allows_clean_agent`。另有 `::TestPromptsDoNotPromiseTools::test_prompts_do_not_offer_database_access` 防止 prompt 里向模型许诺查库能力。
- 四类空查询返回结构化中文说明：`chat_query_service.py:326`、`:337`、`:350`、`:363`。测试 `tests\test_chat_query_service.py::TestEmptyQueries::test_query_truth_events_empty`、`::test_query_review_findings_empty`、`::test_query_run_logs_empty`、`::test_query_narrative_threads_empty`。
- 8 类基础查询各有测试，见 `::TestBasicQueries` 下 11 项。
- 对话上下文经 ContextPacket：`chat_service.py:164` 在处理每条用户消息时调 `build_for_chat()`，渲染后的文本是喂给 Agent 的唯一上下文来源（`:176`–`:180`）。

**缺口一（集合不重合）**：规格 4.2 的 12 项中，FTS5 全文查询、Lorebook 查询、伏笔查询三项**完全没有实现**；Canon / Plan / Candidate / Story Bible 四项只靠 `list_by_type(status=None)` 间接覆盖（`repositories.py:314`，返回三层并带 `status` 字段），没有按层过滤的专用入口。实现里多出的 5 个方法（项目信息、创作参数、地点、物品、大纲）不在规格清单内，不能抵扣。

**缺口二（路由错误）**：`chat_service.py:257` 把 `QUERY_FORESHADOW` 路由到 `query_narrative_threads()`；`:259` 把 `QUERY_TIMELINE` 路由到 `query_truth_events()`，`TIMELINE_EVENT` 资产类型未被查询。

**缺口三（「都经 ContextPacket」的字面解读）**：查询结果本身不经 ContextPacket——`_handle_query()`（`:242`）拿到 Repository 返回的 dict 后由 `_describe_query_result()`（`:278`）直接渲染成中文回复，不再进 packet。**但没有 Agent 看到未经 ContextPacket 的数据**：查询结果只经服务层代码渲染，唯一接触模型的地方（意图分发）拿到的是 packet 渲染文本。因此「不允许 Agent 自行查库」这条严格成立，「都经 ContextPacket」这条在「用作 Agent 输入的上下文」这个范围内成立，在「查询结果的呈现路径」这个范围内不成立。这一点如实记录，不作有利解读。

**承接 Phase**：三个缺失方法与两处路由修正建议列为 Phase 6 的第一项工作（底层能力均已具备，见 6.2）。

**为什么部分达标而非达标**：伏笔查询是规格 4.1 明列的对话用途，当前问伏笔得到叙事线的答案且不报错——这比缺功能更需要标出来。不把它写成达标。

### 标准 5（`:43`）

**原文**：对话模式 ContextPacket 无 `chapter_id` 只有 `project_id`，复用 Phase 4 契约，预期不改 schema；若必须改，先停下报告。

**判定**：达标

**证据**：

- `services\context_builder.py:1201` 的 `build_for_chat()`，`:1300` 显式 `chapter_id=None`，`:1299` 传 `project_id`。
- **确认未改 schema**：`git diff HEAD -- backend/schemas/context.py` 输出「1 file changed, 13 insertions(+)」，13 行全部落在 `ContextPacket` 类文档字符串内（新增「## 对话模式（chapter_id=None）」一节），**零字段变更、零校验器变更**。因此无需停下报告。
- 缓存键与章节模式隔离：`:961`（`chapter_id or "chat"`）、`:1265`。
- 红线按 `project.current_progress_chapter` 解析：`:1249`，该列由迁移 007 新增。
- 对话历史不进 sections：`:1219` 声明，`chat_service.py:339` 的 `_render_recent_turns` 另行处理。
- 测试 `tests\test_context_builder_chat.py::TestContextBuilderChat::test_build_for_chat_basic`、`::test_redline_uses_current_progress_chapter`、`::test_chapter_target_missing_marks_no_data`、`::test_chat_history_not_in_sections`。

**说明**：Phase 4 报告已预判 `chapter_id` 可空且迁移 005 侧表带 `project_id` 列，本阶段实测确认这个预判成立。

### 标准 6（`:44`）

**原文**：4.6 节 15 种 Action Cards 有结构化 Pydantic 契约，输出不只是文本。（规格 333-347 行逐行计数为 15；末两条「创建 Canon 变更提案」与「打开 Canon 变更确认界面」是两个独立动作，4.3 节只收了后者。）

**判定**：达标

**证据**：

- `schemas\chat.py:212` 的 `CardType` 15 个成员（`:219`–`:233`），每行带中文注释对应规格原文。测试 `tests\test_chat_contracts.py::TestCardToActionMapping::test_fifteen_cards`。
- 9 个 Pydantic 载荷模型按形状分组覆盖 15 张卡：`ViewAssetCard:326`、`SaveProposalCard:334`、`PlotOptionsCard:348`、`StructureSettingCard:362`、`ChapterWizardCard:388`、`ChapterWorkflowCard:400`、`SelectionWorkflowCard:407`、`CanonChangeProposalCard:429`、`CanonConfirmUiCard:440`。判别联合以 `card_type` 为判别字段。
- 每张卡都有归属：`::TestActionCardUnion::test_every_card_type_has_a_union_member`；判别正确：`::test_discriminator_picks_the_right_model`；错配被拒：`::test_wrong_payload_for_card_type_is_rejected`；未知卡型被拒：`::test_unknown_card_type_is_rejected`。
- 字段级校验：`::test_empty_title_is_rejected`、`::test_selection_span_must_be_ordered`（`SelectionWorkflowCard.check_span` 于 `:421`）、`::test_invalid_asset_type_is_rejected`、`::test_structure_cards_accept_all_sixteen_asset_types`、`::test_plot_option_count_bounds`。
- 末两张是独立动作：`CARD_TO_ACTION`（`:260`）把 `CREATE_CANON_CHANGE_PROPOSAL` 映射 `EXTRACT_MEMORY_PATCH`、`OPEN_CANON_CONFIRM_UI` 映射同名操作。测试 `::test_canon_change_proposal_maps_to_memory_patch`、`::test_canon_confirm_ui_is_its_own_action`。
- 输出不只是文本：卡片随 assistant 消息落库到 `chat_action_cards`（`006:105`），`payload TEXT NOT NULL DEFAULT '{}'`（`:114`）。测试 `test_chat_sessions.py::TestMessageAppend::test_cards_are_written_with_message`、`test_chat_service.py::test_cards_persisted_with_message`。
- 映射完整性：`::test_every_card_is_mapped`、`::test_mapping_values_are_valid_actions`、`::test_read_only_cards`、`::test_every_action_is_reachable`。

### 标准 7（`:45`）

**原文**：4.3 节 10 类可触发操作全部走用户确认，**不得直接落库**；有测试证明绕过确认会被拒绝。

**判定**：达标

**W14 更新**：`create_plan_proposal` 与 `create_candidate_proposal` 现在仅在请求状态为 `confirmed` 时执行，并经 `StateManager.create_asset()` 的事务与历史记录路径写入。Plan 固定写入 `status='plan'`，Candidate 固定写入 `status='candidate'`；payload 中即使携带 `status='canon'` 也不会改变目标层。pending、rejected、cancelled、executed 与绕过 Confirmation Gate 的调用继续拒绝。专项测试覆盖真实资产写入、层级断言、pending 拒绝、canon 禁止与 State Manager 路径守卫。

**证据（既有达标部分）**：

- 10 类操作以数据库查表为权威：`chat_action_operation`（`006:151`，10 行种子于 `:156`–`:166`），`ActionType` 枚举（`schemas\chat.py:170`）与之双向相等。测试 `test_chat_contracts.py::TestActionTypeMatchesDatabase::test_enum_equals_table`、`::test_ten_operations`、`test_migrations.py::TestSchemaStructure::test_chat_action_operation_seed_matches_spec`。
- **绕过确认会被拒绝，有测试**：
  - 数据库层 —— `test_migrations.py::TestChatActionGate::test_new_request_must_be_pending`、`::test_confirmed_is_also_rejected_on_insert`、`::test_pending_to_executed_is_rejected`、`::test_confirmed_cannot_return_to_pending`、`::test_guards_hold_with_foreign_keys_off`。
  - 服务层 —— `tests\test_chat_confirmation_gate.py::test_action_service_enforces_confirmation`、`::test_cannot_skip_pending_status`、`::test_confirmation_gate_full_lifecycle`、`::test_rejection_prevents_execution`、`::test_state_manager_allows_direct_write_but_requires_confirmation`。
  - 会话层 —— `test_chat_sessions.py::TestActionRequestGate::test_execute_without_confirm_is_rejected`、`::test_confirm_then_execute`。
  - 禁止项层 —— `tests\test_chat_mode_forbidden.py::test_cannot_bypass_action_request`。
  - 接口层 —— `tests\test_chat_router.py::test_execute_action_not_confirmed`、`::test_confirm_and_execute_action`、`::test_reject_action`。
- 批准对象冻结（比非法流转更隐蔽的绕过）：`::test_confirmed_request_content_is_frozen[payload]`、`[summary]`、`::test_action_type_is_immutable`、`::test_confirmed_request_ownership_is_frozen[project_id-'p2']`、`[created_at-'2030-01-01']`、`::test_confirmed_request_cannot_be_moved_to_another_session`。
- 不得直接落库：`tests\test_architecture_guards.py::test_no_replace_writes_on_chat_action_requests`（禁止 REPLACE 绕过触发器）、`::test_replace_guard_detects_violation`（守卫自检）；服务层与 API 层均不写 `bible_assets`，由 `::test_service_and_api_layers_never_write_bible_assets` 钉住。

**缺口**：确认后的实际写入未实现。`services\chat_action_service.py:146`–`:280` 的 9 个执行器只返回骨架结果并带 `TODO(W8)`。`tests\test_chat_action_service.py` 里对应 10 类操作的 10 个执行器测试（清单见 6.1 节）断言的是骨架返回值形态，不是写入效果；另 3 项 `test_execute_action_pending_fails` / `test_execute_action_already_executed_fails` / `test_execute_action_nonexistent_fails` 验的是状态检查，那部分是真实有效的。

**承接 Phase**：Plan / Candidate 两类建议 Phase 6 补齐（`create_asset()` 已就绪）；章节目标草案与 Blueprint 草案随 Phase 6 大纲结构定型；创作 / 审校 / 润色 / 重写 / MemoryPatch 五类随 Phase 7、Phase 8。

**为什么部分达标而非达标**：标准的禁止性要求（不得直接落库、绕过被拒）完全达标；但「10 类操作全部走用户确认」隐含「走完确认之后这件事真的发生了」。当前走完确认什么也没发生，所以不写成达标。同时必须说明这个偏差的方向是安全的——不该写的绝对没写，风险在功能缺失一侧而非数据污染一侧。

### 标准 8（`:46`）

**原文**：4.4 节 6 条禁止项各有对应测试：不自动生成整章正文、不自动提交 Canon、不自动改正式设定、不自动改写用户正文、不自动污染长期记忆、不绕过 State Manager。

**判定**：达标

**证据**：`tests\test_chat_mode_forbidden.py`（309 行 / 7 项）文件头 `:0`–`:6` 声明对应规格 4.4 六条。逐条映射：

| # | 禁止项 | 测试 | 行号 |
| --- | --- | --- | --- |
| 1 | 不自动生成整章正文 | `test_cannot_create_chapter_content` | `:49` |
| 2 | 不自动提交 Canon | `test_cannot_bypass_canon_gate` | `:135` |
| 3 | 不自动改正式设定 | `test_cannot_modify_committed_data` | `:77` |
| 4 | 不自动改写用户正文 | `test_cannot_modify_outline_structure` | `:98` |
| 5 | 不自动污染长期记忆 | `test_candidate_not_in_context` / `test_context_builder_excludes_candidate` | `:218` / `:264` |
| 6 | 不绕过 State Manager | `test_cannot_bypass_action_request` | `:185` |

第 5 条用两条测试：一条验证 candidate 不进上下文（规格 10.1），一条从 ContextBuilder 侧再验一次。「污染长期记忆」在本项目的具体形态就是让未确认内容进入后续生成的上下文。

补充守卫（同类保障，跨文件）：`tests\test_architecture_guards.py::test_only_state_manager_writes_canon_status`、`::test_canon_insert_only_in_state_manager`、`::test_canon_guard_detects_real_violation`、`::test_canon_guard_ignores_docstrings_and_comments`（避免注释误报）、`::test_service_and_api_layers_never_write_bible_assets`、`::test_bible_write_guard_detects_violation`、`::test_active_asset_reads_go_through_the_view`、`::test_repositories_have_no_write_methods`。

**说明**：6 条各有归属且守卫本身都有自检测试（守卫必须能抓到人造违例，否则它只是恒真断言）。测试文件只有 7 个测试函数而禁止项有 6 条，是因为第 5 条用了两条测试，其余一一对应。

### 标准 9（`:47`）

**原文**：设定整理 Agent（`setting_structurer`，`setting_structuring` 槽位）实现 5.2 节自然语言录入，产出 SettingProposal → Candidate/Plan 提案，用户确认后才写库。

**判定**：部分达标

**W14 更新**：SettingProposal 对应的 Plan/Candidate 确认写入路径已闭环；提案确认后实际创建相应层级资产，且不会写 Canon。自然语言抽取仍为本地占位实现，真实模型接线属于 Phase 7。

**证据（既有达标部分）**：

- `agents\setting_structurer.py:25` 的 `SettingStructurerAgent`，`:44` 声明 `agent_id="setting_structurer"`，`:46` 声明 `output_schema=SettingProposal`。`run()`（`:51`）接 `source_text` / `target_asset_type` / `context_packet`，`_generate_asset_type_catalog()`（`:87`）由 `ASSET_TYPE_LABELS` 推导 16 类资产清单。测试 `tests\test_agents.py::TestSettingStructurerAgent::test_run_returns_setting_proposal`、`::test_asset_type_catalog_generation`。
- SettingProposal 契约 —— `schemas\chat.py:528`，条目 `SettingProposalItem:473`。**拒绝 canon 目标**：`check_no_canon_target`（`:545`）在构造期就挡住直接产出正式设定。测试 `tests\test_chat_contracts.py::TestSettingProposal::test_canon_target_is_rejected`、`::test_plan_target_is_allowed`、`::test_minimal_proposal`、`::test_items_cannot_be_empty`、`::test_payload_may_be_incomplete_at_proposal_stage`、`::test_open_questions_are_preserved`、`::test_invalid_asset_type_is_rejected`。
- 接入对话流程 —— `chat_service.py:388` 对 `INPUT_SETTING` 意图调用该 Agent，`:405`–`:417` 把 `items` 逐条转成整理卡，全部 `requires_confirmation: True`。测试 `test_chat_service.py::test_handle_write_intent_returns_action_card`。
- 用户确认后才写库 —— 走标准 7 的闸门。

**缺口一**：`_execute()`（`:101`）硬编码返回一条「占位角色」（`:117`–`:131`），未接模型。规格 5.2 的示例输入（「主角林烬是被青岚宗放逐的前任少主……」）当前不会被真实抽取。

**缺口二**：确认后的 Candidate / Plan 写入未实现，见标准 7 的缺口。

**缺口三（措辞）**：标准写 `setting_structuring` 槽位，实现用 `setting_extraction`（`:47`）。代码、meta.yaml、迁移 003 三处自洽并有测试钉住，是标准表述与既有 seed 的用词差异。留档不改。

**承接 Phase**：缺口一属 Phase 7；缺口二建议 Phase 6；缺口三不开工作项。

**为什么正确**：契约层把「不能直接产出 canon」这条变成了构造期闸门——这是标准里最实质的一条要求，且不依赖模型。抽取质量依赖模型，属 Phase 7。

### 标准 10（`:48`）

**原文**：26.4 节 8 个接口全部实现，含 SSE 流式与单独跑意图分类的调试接口。

**判定**：达标

**证据**：`api\chat_router.py`（423 行），8 个接口逐一对应（映射表见本报告 1.7 节）：`create_session:180`、`list_sessions:197`、`delete_session:210`、`list_messages:224`、`send_message:244`、`stream_response:273`（SSE）、`debug_intent:323`（调试意图分类）、`execute_action:355`。挂载于 `backend\main.py:172`–`:174`。

测试 `tests\test_chat_router.py`（18 项）逐接口覆盖：`test_create_session`、`test_create_session_invalid_mode`、`test_create_session_missing_fields`、`test_list_sessions`、`test_list_sessions_missing_mode`、`test_delete_session`、`test_list_messages_empty`、`test_send_message_query_intent`、`test_send_message_write_intent`、`test_send_message_unknown_intent`、`test_send_message_session_not_found`、`test_send_message_empty_content`、`test_stream_response_fake_chunks`、`test_stream_response_no_messages`、`test_debug_intent`、`test_confirm_and_execute_action`、`test_execute_action_not_confirmed`、`test_reject_action`。

SSE 事件类型 `data` / `card` / `done` / `error` 齐备（`:301`–`:314`）。调试接口 `persist=False`（`:335`），不写消息、不建单据。

**两处需要说明的偏离**（不影响判定为达标）：

1. 第 8 个接口的路径是 `POST /api/chat/actions/execute` 而非规格的 `POST /api/chat/actions/{action_type}`。理由：闸门的权威是已确认单据，`action_type` 从单据里读（`chat_action_service.py:69`）；若让调用方在 URL 里指定，就出现「URL 说做 A、单据记的是 B」的可能。功能语义不变。
2. SSE 是 fake 分段（按空格切片、50ms 一片），不是真实模型流。测试名 `test_stream_response_fake_chunks` 如实反映。真实流属 Phase 7。

另有三个规格未列的补充端点（`confirm` / `reject` / `coldstart`），见 1.7 节。

### 标准 11（`:49`）

**原文**：29.1 节冷启动 8 步串通：第 5、6 步（卷纲、近纲）属 Phase 6，第 7 步 StyleProfile 蒸馏涉及 Phase 8，本 Phase 只需把流程串起来并在跳过第 7 步时按 29.1 末句给出 UI 提示。

**判定**：达标

**证据**：

- `services\coldstart_service.py`（622 行），`check_and_guide()`（`:223`）按序判定 8 步，`STEP_TITLES`（`:60`）与 `TOTAL_STEPS = 8`（`:72`）。8 个判定方法见本报告 1.6 节表格。
- 第 5、6、7 步 `skippable=True` 并带 `phase` 字段（`"Phase 6"` / `"Phase 6"` / `"Phase 8"`），前 4 步 `skippable=False`。测试 `tests\test_coldstart_service.py::TestSkippableStepsReturnUiHints::test_step5_returns_outline_editor_hint`、`::test_step6_returns_chapter_goal_wizard_hint`、`::test_step7_returns_chapter_creation_wizard_hint_and_baseline_warning`、`::test_earlier_steps_are_not_skippable`。
- **第 7 步的 UI 提示按 29.1 末句给出**：`:449`–`:459` 的文案含「这一步可以跳过，但跳过后 AI 味检测的统计层没有基线可比，只能跑规则层」，与规格 `:1779` 对应。做成结构化字段（`ui_hint` 是 dict，`skippable` 与 `phase` 独立成字段），前端最小呈现即可，符合范围界定第 3 条。
- 三种起点（29.1 第 2 步 a/b/c）：`_check_step2_starting_point`（`:306`），`_any_setting_asset`（`:476`，排除 reference 与 outline）、`_has_imported_chapter`（`:490`，空壳章节不算）。测试 `::TestStep2StartingPoint::test_story_seed_satisfies_step2`、`::test_imported_setting_satisfies_step2`、`::test_imported_chapter_satisfies_step2`、`::test_no_starting_point_stops_at_step2`。
- 第 3、4 步：`::TestStep3And4SettingProposal::test_incomplete_proposal_stops_at_step3`、`::test_candidate_proposal_passes_step3_but_stops_at_step4`、`::test_canon_proposal_passes_step4`。
- 只返回第一个未满足步骤：`::TestStep8Ready::test_check_returns_first_unsatisfied_step_only`、`::test_all_steps_passed_returns_ready`。
- 端点 `GET /api/chat/coldstart/{project_id}`（`chat_router.py:406`）。测试 `::TestColdstartEndpoint::test_endpoint_returns_guidance`、`::test_endpoint_returns_ready_when_all_steps_passed`、`::test_endpoint_returns_404_for_missing_project`。
- 第 6 步的严格性：部分覆盖算不满足（`::test_step6_counts_partial_coverage_as_incomplete`）、candidate 层大纲不计入（`::test_step6_ignores_candidate_outline`）。

**说明**：标准明确本 Phase「只需把流程串起来」并给出第 7 步提示，两件事都做到了。第 5、6 步的产出能力在 Phase 6 落地时，这两步应从 `skippable=True` 转为正常通过并移除 `phase` 字段（已列入本报告 7.2 第 4 项）。

### 标准 12（`:50`）

**原文**：29.2 节 10 个项目级创作参数可在新建项目时设定、之后可改，且明确实现为普通配置项而非 Agent 决策。

**判定**：达标

**证据**：

- 十参数在 `schemas\project.py:93`–`:106`，各带数值域约束。`scenes_per_chapter` 拆成 `_min` / `_max`（规格原文是「建议范围，例如 2 到 4」）。跨字段校验在 `:110`。
- 新建时可设定 + 之后可改：`tests\test_creation_params.py`（426 行 / 25 项）。逐参数单独更新不互相覆盖：`::test_each_creation_param_can_be_updated_without_overwriting_others`（11 项参数化，含 genre 与十参数的 11 个字段）。非法值被拒且不写库：`::test_invalid_single_creation_param_update_is_rejected_without_writing`（5 项参数化）。中文错误：`::test_update_rejects_scene_min_above_existing_max_with_chinese_error`。
- **明确为普通配置项而非 Agent 决策**（这是本条最实质的要求，有反向守卫）：`::test_agents_do_not_reference_creation_params_as_decision_fields`、`::test_agent_output_schemas_exclude_all_creation_param_fields`（扫描全部 Agent 输出 schema，确认十参数字段名不出现在任何产出契约里）、`::test_output_schema_guard_detects_nested_creation_param_field`（守卫自检，用人造嵌套违例验证）、`::test_agents_and_crews_database_access_guard_is_reused`。
- 写路径：`::test_creation_param_write_path_is_router_to_project_service_to_state_manager`。
- 顺带修的既有 bug：`ProjectUpdateRequest` 静默覆盖 `genre`，修复在 `:148`，回归测试 `::test_partial_update_does_not_reset_non_nullable_genre_default`。

**已知限制（不影响达标）**：可空字段无法通过 PUT 清空（DTO 用 `None` 表示「本次不修改」，与「清空」语义冲突）。见第 6.9 节。标准要求的是「可设定、之后可改」，改成另一个值是可以的；清空不在标准文字范围内。

### 标准 13（`:51`）

**原文**：相关 Agent 的 prompt 文件与 `meta.yaml` 按 28.1 节落盘。

**判定**：达标

**证据**：

- 落盘结构（实测 7 个文件）：`backend\prompts\intent_dispatcher\v1.md`（107 行）与 `meta.yaml`（16 行）、`backend\prompts\setting_structurer\v1.md`（110 行）与 `meta.yaml`（13 行）、`backend\prompts\shared\output_format_json.md`（8 行）、`redline_reminder.md`（7 行）、`style_reminder.md`（7 行）。
- 加载器 `agents\prompt_loader.py`（128 行）：`load_prompt`（`:31`）、`load_prompt_metadata`（`:75`）、`_replace_shared_fragments`（`:95`）、`_replace_context_variables`（`:113`）。占位符语法 `{{name}}`（`:28`）。
- 两类填充源显式分离：`backend\prompt_registry.py`（109 行）分 Context Builder 填充的变量与加载器拼入的 shared 片段两个集合，要求交集为空。理由见该文件 `:5`–`:17`：不分开会让两类故障混成一个报错。测试 `tests\test_prompt_files.py::TestPromptDirectoryLayout::test_two_fill_sources_are_disjoint`、`::test_shared_fragments_match_disk_both_ways`（双向核对，防止登记表与磁盘漂移）、`::test_fragment_file_is_not_empty`。
- 目录结构测试：`::test_prompts_dir_exists`、`::test_at_least_one_agent_prompt`、`::test_agent_dir_has_meta_and_version`（2 项参数化，两个 Agent 各一）。
- 五段结构与规格顺序：`::TestPromptStructure::test_five_sections_in_spec_order`（2 项参数化）、`::test_placeholders_are_known`、`::test_every_variable_declared_in_input_section`。
- 正负例：`::TestPromptExamples::test_output_contracts_cover_all_agents`、`::test_positive_examples_validate`（正例必须能通过对应 Pydantic schema）、`::test_negative_examples_are_marked_not_json`。
- **meta.yaml 与数据库 seed 一致**：`::TestMetaYaml::test_required_fields_present`、`::test_agent_id_matches_directory`、`::test_agent_id_is_registered_in_database`、`::test_temperature_hint_matches_database`、`::test_requires_json_output_matches_database`、`::test_current_version_is_consistent`、`::test_every_version_file_is_listed`、`::test_version_entries_have_required_keys`。两处给出不同建议温度不会让任何代码报错，只会让实际行为取决于哪一处被读到——这组测试消除这种可能。
- prompt 守卫：`tests\test_architecture_guards.py::test_no_real_model_names_in_prompt_files`（prompt 里不得写死模型名）、`::TestPromptsDoNotPromiseTools::test_prompts_do_not_offer_database_access`、`::test_tool_phrase_guard_detects_violation`。
- 依赖显式化：`requirements.txt` 加 `pyyaml==6.0.3`（读 meta.yaml 需直接 `import yaml`，不能靠传递依赖）。

`test_prompt_files.py` 36 项 + `test_prompt_loader.py` 10 项，共 46 项覆盖本条。

### 判定汇总

| # | 标准要点 | 判定 | 缺口承接 |
| --- | --- | --- | --- |
| 1 | 两模式五维独立 | 达标 | — |
| 2 | 16 意图 + unknown 结构强制反问 | 部分达标 | 分类为占位 → Phase 7 |
| 3 | intent_dispatcher + conversation_reasoning 槽位 | 部分达标 | 槽位未参与模型解析 → Phase 7 |
| 4 | 4.2 十二类只读查询 | 达标 | — |
| 5 | 对话 ContextPacket 无 chapter_id 且不改 schema | 达标 | — |
| 6 | 4.6 十五卡片 Pydantic 契约 | 达标 | — |
| 7 | 4.3 十类操作全走确认、不得直接落库 | 达标 | 其余执行器按 Phase 6/7/8 落地 |
| 8 | 4.4 六条禁止项各有测试 | 达标 | — |
| 9 | setting_structurer 实现 5.2 录入 | 部分达标 | 抽取占位 → Phase 7 |
| 10 | 26.4 八接口含 SSE 与调试接口 | 达标 | SSE 真实流 → Phase 7 |
| 11 | 29.1 冷启动 8 步串通 + 第 7 步提示 | 达标 | 第 5/6 步产出 → Phase 6 |
| 12 | 29.2 十参数可设可改、非 Agent 决策 | 达标 | — |
| 13 | prompt 与 meta.yaml 按 28.1 落盘 | 达标 | — |

**合计：13 条，达标 10、部分达标 3、未达标 0。**

范围界定三条的落实情况：第 1 条（不引入 Crew）**成立**；第 2 条（四类空查询返回中文说明）**成立**；第 3 条按 2026-08-15 修订为「前端零改动」，本轮未修改 `frontend/src/`，与修订后的范围一致。

