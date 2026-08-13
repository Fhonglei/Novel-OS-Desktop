# Phase 4 阶段报告：Context Builder

对应规格第 22 章 Phase 4，完成标准四项：ContextPacket、固定注入顺序、预算裁剪、来源清单。本报告按第 23 章的 7 项交付格式组织，附录 A 记录与 `docs\phase-0-design.md` 的偏差。

示例一律用中性占位符（角色A、势力甲、事件001、条目X）。

---

## 1 本阶段完成的功能清单

### 1.1 固定注入顺序 10 类（规格 11.2）

落地位置：`backend\schemas\context.py:41` 的 `ContextSourceType`。10 类按规格 11.2 的次序声明为枚举成员，顺序号由同文件 `:75` 的 `SOURCE_ORDER` 以 `enumerate(ContextSourceType, start=1)` 推导。

**为什么用枚举成员顺序而不是手写优先级常量。** 手写常量表意味着同一个事实存在两份：枚举定义一份，优先级映射一份。此后新增或调整一类来源要改两处，而漏改第二处不会有任何报错，只会让注入顺序静默错位。注入顺序是规格 11.2 明文钉死的东西，它错位之后模型收到的上下文结构就不对，但测试和运行时都不会报警——这正是规格 23.1 禁止的静默失败形态。改成由声明顺序推导之后，枚举是唯一事实来源，想改顺序只能改声明，不存在两份不一致的可能。

以枚举为键的三张配套表：`SOURCE_LABELS`（`:80`，渲染进 prompt 的中文段落标题，同时供 UI 与错误信息复用）、`UNTRIMMABLE`（`:97`）、`PARTIALLY_TRUNCATABLE`（`:108`）。

段落排序键在 `ContextSection.sort_key`（`:170`），取 `(source_order, group_priority, source_id)`。末位带 `source_id` 是必需的：否则同优先级的两条记录在两次组装里可能换位，`content_hash` 随之变化，缓存命中与事后复现会同时失效。

规格 11.2 末句「标签命中优先于语义检索，语义检索只是补充」不需要单独实现——第 3 项排在第 10 项之前，而裁剪从末尾开始，语义检索必然先于标签命中被丢弃。

### 1.2 预算裁剪（规格 11.4）

算法在 `backend\services\context_builder.py:773` 的 `_trim()`，预算解析在同文件 `:143` 的 `resolve_budget()`。

**预算来自哪一级。** 四级，优先级从高到低，结果连同理由一起装进 `BudgetPlan`（`schemas\context.py:282`），`source` 字段取 `BudgetSource`（`:257`）四个取值之一：

| 级别 | 取值 | 来源 |
| --- | --- | --- |
| 1 | `explicit` | 调用方显式指定，用于预览不同预算下的裁剪结果 |
| 2 | `capability_slot` | Agent 所属能力槽位的 `capability_bindings.context_budget`（规格 11.4：每个槽位可单独配置上限） |
| 3 | `model_window` | 该槽位绑定模型的 `context_window` 推算 |
| 4 | `fallback` | 以上都没有，取 `FALLBACK_BUDGET_TOKENS = 8000` |

第 3 级不能把整个窗口都当预算：上下文窗口是输入加输出的总量，正文写手一章要输出两三千字，再加 prompt 模板、schema 说明与多轮修订历史，因此 `MODEL_WINDOW_RESERVE_RATIO = 0.40` 预留四成给输出与骨架，实际可用 `window × 0.6`。

兜底值取 8000 偏小是刻意的：没有任何配置依据时，宁可注入少一点，也不要拿一个乐观的大数字去撞模型窗口、让请求在上游失败。

`resolve_budget()` 的一个决定：**未绑定模型不在这里阻断。** 规格 3.2 要求未绑定必需槽位时阻断任务，但预览上下文本身不调模型，用户正是要靠预览判断「设定够不够、预算该设多少」。模型解析失败时退到兜底预算并在 `note` 里写清原因，真正的阻断留给 Phase 7 调模型时的 `ModelResolver.assert_ready_for()`。

**从后往前裁。** 候选进入 `_trim()` 前已按 `sort_key` 排好，所以「从列表末尾往前弹」一次实现了两条规则：跨组先丢语义检索再丢摘要，组内先丢低权重条目。不需要两套逻辑，也不需要在裁剪时再判断类型优先级。

**第 1、2 项不可裁剪。** `UNTRIMMABLE` 只含 `redline` 与 `chapter_goal`。丢掉红线意味着可能违反用户明确设定的禁止项，丢掉章节目标意味着模型不知道这一章要写什么——两者被裁掉都不是「质量下降」而是「跑错了」，所以在数据结构层面就排除，而不是靠调用方自觉。

不可裁剪项自身超预算时无法靠丢内容解决，抛 `UntrimmableBudgetError`（`context_builder.py:75`，抛出点 `:801`）。错误文案给出三条可操作路径：提高该槽位预算、换更大窗口的模型、精简红线正文。规格 23.1 要求面向用户的错误说明「发生了什么、可以怎么做」，只说「超预算」不合格。

**为什么只有 ROLLING_SUMMARY 与 SEMANTIC_SEARCH 支持部分裁剪。** 依据在规格 11.2 第 9 项的原文：「滚动摘要 + 最近 N 章原文**尾部**」——尾部截断本来就是这一项的语义，越靠近当前章的内容越相关，砍掉前半段不改变它的性质。语义检索同理，它是按相关度排序的补充片段集合，少几条仍然成立。

离散记录（Lorebook 条目、角色 Canon、世界规则）不在此列，这是判断而非疏漏：截半张角色A的设定卡比完全不给更糟，模型会拿着不完整的设定当完整的用，并据此推断没写到的部分。整条丢弃至少能被 `source_manifest` 如实记录成「未注入」，用户看得见。

裁剪时的取舍顺序（`_trim()` 内循环）：若当前项可部分裁剪且其 token 数大于超出量，则只截尾部、保留其余，`section.truncated` 置 True；截到 0 说明目标太小，退回整条丢弃。预算只差 500 token 时丢掉整个 3000 token 的前情，模型就完全失去了最近发生了什么，这个分支是为了避免这种过度裁剪。

尾部截断的实际切分在 `context_builder.py:698` 的 `_truncate()`，按估算比例保留字符串尾部；估算器侧另有 `HeuristicTokenEstimator.truncate_to_budget()`（`backend\utils\tokens.py:190`）用二分查找收敛到预算内。

### 1.3 truncated_sources 与 source_manifest

两个字段都在 `ContextPacket` 上（`schemas\context.py:302`），解决的是两个不同问题，任一缺失都会留下用户答不上来的疑问。

**`truncated_sources`（`schemas\context.py:190` 的 `TruncatedSource`）** 回答「这次裁掉了什么」。规格 11.4 要求任何裁剪必须记录且 UI 可见，所以它只收被裁的项，字段要足够让用户判断「丢掉的这条重要吗」：`source_type`、`source_id`、`label`（记录标题，免得用户拿 id 去查是哪一条）、`reason`、`dropped_tokens`、`dropped_entirely`。最后一个字段区分整条丢弃与仅截断尾部——「条目X 完全没进上下文」和「条目X 进了但尾部被截」对用户是两件事。

`reason` 取 `TruncationReason`（`:183`）三值：`budget_exceeded`（总量超预算）、`max_tokens_per_entry`（超过该 Lorebook 条目自身的 `max_tokens`，规格 11.1）、`disabled`（条目被禁用）。

**`source_manifest`（`:211` 的 `SourceManifestEntry`）** 回答「这次考虑过哪些来源、每一条的下场是什么」。规格 11.3 要求它是**完整**清单，因此未注入的来源也必须在列——「为什么这次生成没用上势力甲那条设定」只能靠它回答，而这恰恰是用户最常问的问题。字段除来源标识外有 `status`（canon/plan）、`original_tokens`（裁剪前原始 token）、`injected`、`section_index`（在 `sections` 里的下标，未注入时为 None）、`excluded_reason`。

`excluded_reason` 的取值范围比 `truncated_sources` 宽：除三个裁剪原因外还含 `UnavailableReason`（`:121`）四值——`not_configured`、`no_data`、`deferred_phase`、`disabled_by_user`。这是两者的第二个差别：被裁剪只是「没注入」的一种原因，manifest 还要覆盖「压根没这类数据」「功能属后续阶段」「用户自己关了」。

一致性由 `check_reason_consistency`（`:233`）在构造时强制：未注入却没给原因直接拒绝构造，已注入却没给 `section_index` 也拒绝。没有这条校验，manifest 会退化成「有些条目没说明为什么」，而那正是用户需要答案的情况。

概括两者关系：`truncated_sources` 是 `source_manifest` 中因裁剪而未完整注入那部分的明细视图，前者服务于「这次生成的质量受了什么影响」，后者服务于溯源与复现。

### 1.4 ContextPacket 契约与校验器

`ContextPacket`（`schemas\context.py:302`）字段与规格 11.3 逐项对应。`model_config` 统一用 `extra="forbid"`（`:128` 的 `_DTO`），拼错字段名会立即失败而不是静默丢弃。

五个 `model_validator` 把规格条文变成构造期闸门，任何非法实例都构造不出来：

| 位置 | 校验 | 对应规格 |
| --- | --- | --- |
| `:332` | 红线与章节目标不得出现在 `truncated_sources` | 11.4 |
| `:345` | `sections` 必须按规格注入顺序排列 | 11.2 |
| `:363` | `total_tokens` 必须等于各 section 之和 | 11.3 |
| `:378` | `total_tokens` 不得超过 `budget_limit` | 11.4 |
| `:393` | 不得含 candidate 层内容 | 10.1 |

最后一条是分层规则的兜底：candidate 是「不进入生成上下文」的层，靠取数时过滤已经实现，但再加一道构造期检查意味着即使将来某条取数路径写错，也不会把未确认的设定喂给模型。

其余成员：`budget_used_ratio`、`has_truncation`、`sections_of()`、`render()`（拼装成注入文本）、`describe_for_log()`（`:416`–`:446`）。`compute_content_hash()`（`:462`）对 sections 求 SHA256 供缓存与复现使用。`builder_version` 形如 `ctx-1/heuristic-1`，即契约版本加估算器版本，用来解释「同一段文本为什么两次算出的 token 不同」。

plan 层内容注入时带 `PLAN_ANNOTATION = "【计划中，可被推翻】"` 前缀（`:117`），对应规格 10.1 对 plan 的定义。不标注的后果是模型把「打算让角色A在事件001 里改变立场」当既定事实来写，而用户其实还没决定。该前缀进入 prompt 文本，因此会被 `content_hash` 固定下来，改它等于改变注入内容。

### 1.5 组装流程与取数

`ContextBuilder`（`context_builder.py:113`）的入口是 `build()`（`:1061`），流程为：解析预算 → `_gather()` 取 10 类来源 → 排序 → `_trim()` 裁剪 → `_build_manifest()` 生成完整清单 → `_persist()` 落库。

`_gather()`（`:455`）按来源类型分派到各自的渲染函数：`_render_redline`、`_render_outline`、`_render_lorebook`、`_render_character`、`_render_knowledge_line`、`_render_world_rule`、`_render_foreshadow`、`_render_narrative_line`、`_render_recent_chapter`（`:263`–`:453`）。出场角色由 `_resolve_cast()`（`:709`）按标签解析，`_effective_tags()`（`:740`）把角色自带标签并入检索标签，`_world_rules()`（`:751`）据此取相关规则。角色排序用 `_character_priority()`（`:730`）。

所有取数都走 Phase 3 的 `list_generation_visible()` / `list_for_generation()`，即只取 canon + plan 两层，candidate 在数据访问层就被排除。

### 1.6 API（规格 26.3、26.5）

`build_context_router()`（`api\context_router.py:105`），前缀 `/api`，`tags=["context"]`，在 `backend\main.py:154` 挂载。12 个端点：

| 方法与路径 | 处理函数 | 用途 |
| --- | --- | --- |
| `GET /api/projects/{project_id}/lorebook` | `list_lorebook:113` | 列条目 |
| `POST /api/projects/{project_id}/lorebook` | `create_lorebook:130` | 建条目 |
| `GET /api/lorebook/{entry_id}` | `get_lorebook:146` | 读条目 |
| `PUT /api/lorebook/{entry_id}` | `update_lorebook:153` | 改条目 |
| `DELETE /api/lorebook/{entry_id}` | `delete_lorebook:169` | 删条目 |
| `GET /api/projects/{project_id}/lorebook-tags` | `list_lorebook_tags:189` | 标签清单 |
| `POST /api/projects/{project_id}/lorebook-match` | `explain_lorebook_match:204` | 解释标签命中 |
| `POST /api/chapters/{chapter_id}/context` | `build_context:222` | 组装 ContextPacket |
| `GET /api/chapters/{chapter_id}/context-packets` | `list_chapter_packets:252` | 该章历史 packet |
| `GET /api/context-packets/{packet_id}` | `get_packet:289` | 读单个 packet |
| `GET /api/context-packets/{packet_id}/breakdown` | `get_breakdown:300` | 按来源类型分组统计 |
| `GET /api/context-budget` | `get_budget:313` | 预览预算及其来源 |

`lorebook-match` 用 POST 而非 GET，因为要提交一组标签作为请求体。`context-budget` 单独开一个端点是为了让 UI 在用户还没触发组装前就能显示「当前槽位预算是多少、这个数字从哪来」。

### 1.7 token 估算

`backend\utils\tokens.py`。`TokenEstimator` 是 Protocol（`:101`），实现是 `HeuristicTokenEstimator`（`:118`），`ContextBuilder.__init__` 接受注入以便测试替换。

分字符类计系数：

| 类别 | 系数 | 理由 |
| --- | --- | --- |
| CJK 表意文字（`CJK_TOKENS_PER_CHAR = 1.0`） | 1 token/字 | 主流 BPE 词表对常用汉字大多是 1 token；常用二字词可能合并成 1 个（实际更少），生僻字可能拆成 2–3 个 byte-level token（实际更多）。取 1.0 是折中偏保守 |
| 拉丁字母与数字（`LATIN_CHARS_PER_TOKEN = 3.5`） | 3.5 字符/token | 自然英文经验值约 4 字符/token，但上下文里的 ASCII 大多是 `asset_id`、字段名、JSON 结构，碎片化程度更高，故取 3.5 偏高 |
| 其他（`OTHER_TOKENS_PER_CHAR = 1.0`） | 1 token/字符 | 标点在多数词表里是 1 token 或与相邻词合并；emoji 在 byte-level BPE 下常是 2–4 token，但小说正文极少见，不为它抬高整体系数 |
| 每段固定开销（`PER_SECTION_OVERHEAD = 8`） | +8 token/段 | 段落进 prompt 时带标题与分隔线，避免「很多小段」时总量被低估 |

CJK 判定用 `_CJK_RANGES`（`:83`）与 `_is_cjk()`（`:95`）。`version()`（`:140`）返回估算器版本，与契约版本一起构成 `builder_version`；`:45` 的注释明确要求改任何系数必须同步改版本号，否则同一段文本的估算变化无法追溯。

**误差范围与中文实测偏差，需要如实说明。** 本阶段**没有**对照真实分词器做过校准。`backend` 目录下不存在 `tiktoken` 或任何其他 tokenizer 依赖（已确认），因此报告里给不出「中文场景下偏差 X%」这样的实测数字——给出来就是编的。

现有测试验证的是估算器的性质而非精度：单调性（文本变长估算不下降）、下界（纯 CJK 文本估算不低于字符数，混合文本不低于 `cjk + latin/4`）、以及截断后必然落在预算内。这些能保证「不会因为估算错误而超预算」，但不能保证「估算接近真实 token 数」。

方向上的偏差可以从系数推出：所有系数都朝高估取值（CJK 取 1.0 而非常用词合并后的更低值，拉丁取 3.5 而非 4，另加每段 8 token 开销），因此整体倾向于**高估**，实际注入量会比预算允许的略少。这个方向是安全的——高估导致注入偏少，低估会导致请求在模型侧因超窗口失败。但「倾向高估」是设计意图，不是实测结论。真实偏差需要接一个具体模型的分词器做对照测量，已列入第 6 节已知限制。

### 1.8 组装缓存

`_request_key()`（`context_builder.py:938`）算请求参数指纹，`_load_cached()`（`:967`）在两个指纹都命中时直接复用已存 packet，跳过整轮组装。数据源指纹由 `PacketRepository.compute_source_fingerprint()`（`backend\database\repositories.py:1152`）提供。设计理由见第 3 节。

`_request_key()` 含 `job_id` 是刻意的：规格 26.5 的 `GET /api/jobs/{job_id}/context-packet` 要按 job 查回 packet，跨 job 复用同一行会让这个溯源接口失效。缓存的主要收益场景（同一 job 内重跑节点、抽卡多候选）不受影响——那些场景 `job_id` 不变。

---

## 2 新增或修改的文件清单

新增：

| 路径 | 行数 | 内容 |
| --- | --- | --- |
| `backend\schemas\context.py` | 574 | ContextSourceType、ContextSection、TruncatedSource、SourceManifestEntry、BudgetSource、BudgetPlan、ContextPacket 及 5 个校验器、ContextBuildRequest、ContextPacketSummary、SourceTypeBreakdown |
| `backend\services\context_builder.py` | 1193 | ContextBuilder：预算解析、10 类取数与渲染、排序、裁剪、manifest、缓存、落库 |
| `backend\api\context_router.py` | 342 | 12 个端点，Lorebook CRUD 与 ContextPacket 查询 |
| `backend\database\migrations\005_context_cache.sql` | 72 | context_packet_cache 侧表与 3 个索引 |
| `backend\tests\test_context_packet_contract.py` | 506 | 契约与校验器测试 |
| `backend\tests\test_token_estimation.py` | 277 | 估算器与截断测试 |
| **合计** | **2964** | |

`backend\tests\test_asset_layering.py`（794 行 / 51 项）**不计入本阶段新增**：该文件是 Phase 3 的交付物，已按 794 行 / 51 项记在 `docs\phase-3-report.md:298`，Phase 4 未改动它。Phase 4 的取数逻辑依赖它验证的分层可见性规则，但文件本身不属本阶段成果。

修改：`backend\main.py`（`:152`–`:154` 挂载 context router）、`backend\database\repositories.py`（新增 `compute_source_fingerprint()` 于 `:1152` 及 packet 缓存读写）、`backend\utils\tokens.py`（估算器实现）。

尚无 commit，`git status` 全部为未跟踪状态。

---

## 3 数据库变更与迁移脚本说明

schema 版本由 4 升到 5。迁移目录 `backend\database\migrations\`：001 基础表、002 FTS5 与 packet 表、003 模型层、004 Story Bible、005 本阶段新增。

`005_context_cache.sql` 建一张侧表 `context_packet_cache` 与三个索引（`idx_context_cache_project`、`idx_context_cache_packet`、`idx_context_packets_chapter`），全部用 `IF NOT EXISTS`。

**为什么 `content_hash` 一个字段不够。** `content_hash` 是对**已组装好**的 sections 求哈希，它解决的是「复现」与「去重」：同样的输入必然得到同样的哈希，事后能证明两次生成用的是同一份上下文。但它无法避免重复组装——要算出这个哈希，必须先把 10 类来源全查出来、逐条估算 token、跑完裁剪。在 300 章 / 2000 资产规模下这不是免费操作，而规格 26.5 的重跑节点与第 6 章的抽卡多候选恰恰会反复触发同一次组装。所以需要一个在**组装之前**就能算出的键。

**双键指纹。** `request_key` 是请求参数指纹（项目、章节、job、预算、槽位、标签、最近章节数、伏笔前瞻窗口、builder 版本），`source_fingerprint` 是数据源状态指纹（各相关表的 `MAX(时间戳)` 与 `COUNT(*)`）。两者都命中才复用，任一变化就重新组装。

单独有 `source_fingerprint` 的必要性在于缓存最危险的失败形态：请求参数没变但用户改了设定，此时若仍复用缓存，模型看到的是陈旧上下文，而用户以为自己的修改已经生效。这种错误不会报错，只会让生成结果莫名其妙地不符合新设定。

指纹里**必须包含 `bible_asset_lifecycle`**。软删除只写那张表的 `changed_at`，不动 `bible_assets.updated_at`（Phase 3 的 `delete_asset()` 行为），漏掉它意味着已删除的设定会继续被注入。用 `MAX(时间戳)` 加行数而不只用时间戳，是为了捕捉「删一条又加一条」这类时间戳可能相同的情况。

**为什么用侧表而不是给 `context_packets` 加列。** 两个理由。

其一与迁移 004 相同：`runner.py` 要求迁移脚本幂等（脚本执行成功但版本记录写入失败时会重跑），而 SQLite 没有 `ADD COLUMN IF NOT EXISTS`，重跑会因 duplicate column name 整体失败；`CREATE TABLE` / `CREATE INDEX` 都支持 `IF NOT EXISTS`。

其二侧表顺带补了一个缺口：`context_packets` 没有 `project_id`（只有可空的 `job_id` 与 `chapter_id`），无法按项目检索历史 packet。而 Phase 5 的对话模式 packet 没有章节、只有项目，这一列届时是必需的。

第三个索引 `idx_context_packets_chapter` 加在既有的 `context_packets` 表上（该表原先只有迁移 002 建的 `content_hash` 索引）：按章节查历史 packet 是高频操作，UI 要显示「这一章每次生成分别注入了什么」。

外键均带 `ON DELETE CASCADE`：删项目、删章节、删 packet 时缓存行随之清理，不留悬挂引用。

---

## 4 如何运行与如何验证

前置：D 盘环境已按规格 25.2 配好，`backend\.venv` 存在。

```powershell
# 1 激活环境
cd D:\Novel-OS-Desktop\backend
.\.venv\Scripts\Activate.ps1

# 2 确认迁移文件齐备，输出应为 max_version = 5（只读迁移目录，不碰数据库）
python -c "from database.migrations.runner import discover_migrations; ms = discover_migrations(); print('max_version =', max(m.version for m in ms)); print('files =', [m.name for m in ms])"

# 3 只读查看运行库当前已应用到哪一版（不写库）
python -c "import sqlite3; from utils.paths import RuntimePaths; p = RuntimePaths.resolve().db_path; con = sqlite3.connect('file:' + p.as_posix() + '?mode=ro', uri=True); print('db =', p); print('applied_version =', con.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0]); con.close()"

# 4 起 sidecar（启动时 init_database() 会把库迁到最新版本）
python main.py
```

以上两条命令均已实际执行确认可跑通。几点说明：

第 2 步用 `discover_migrations()`（`backend\database\migrations\runner.py:60`），它只扫描迁移目录、不需要数据库实例，因此在任何环境下都能执行。输出的 5 是**代码侧定义的最新 schema 版本**，五个迁移名依次为 `initial_schema`、`facts_workflow_audit`、`seed_agents`、`bible_lifecycle`、`context_cache`。

第 3 步刻意用 `sqlite3` 的 `mode=ro` URI 直接查 `schema_migrations`，而没有用 `get_current_version(db)`（`runner.py:118`）：后者内部先调 `_ensure_migrations_table()`（`:94`），那是一次 `CREATE TABLE IF NOT EXISTS`，为读一个版本号而对运行库开写事务不合适。确实需要用它时，签名是 `get_current_version(db)`，参数为 `Database` 实例，而 `Database.__init__` 接受库文件路径（`backend\database\connection.py:45`）——它不是无参函数，也不在 `database.runner` 而在 `database.migrations.runner`。

**实测发现的一处状态差异**：第 2 步输出 5，第 3 步对 `D:\Novel-OS-Desktop-Data\novel_os.db` 输出 **4**。迁移 005 是本阶段新增的，而该运行库自那以后没有被应用启动过，所以尚未升级。迁移在 `init_database()`（`runner.py:204`）里执行，即第 4 步起 sidecar 时自动补上。Phase 4 测试留下的临时库（`.tmp\p4\*.db`）实测均为 5，测试路径本身不受影响。换言之「schema 版本 5」指代码与迁移文件定义的版本，运行库要到下次启动才对齐。

手工验证路径，全部用中性占位符数据：

1. 建项目，加若干资产：角色A、角色B（canon）、势力甲（plan）、条目X（Lorebook，带标签）、一条红线、一条世界规则。
2. `GET /api/context-budget?agent_id=<某 Agent>` — 确认返回的 `source` 与 `note` 说明了预算出处。不带 `agent_id` 时应返回 `fallback` 与 8000。
3. `POST /api/chapters/{chapter_id}/context` — 检查返回的 `sections` 顺序与 `SOURCE_ORDER` 一致，`source_manifest` 覆盖全部候选来源，plan 层内容带「【计划中，可被推翻】」前缀。
4. 把 `budget_limit` 显式设成一个很小的值（如 200）重复第 3 步 — 应看到 `truncated_sources` 非空、末位来源先被裁、红线与章节目标仍在；预算小到连红线都装不下时应返回中文错误并给出三条处置建议。
5. `GET /api/context-packets/{packet_id}/breakdown` — 按来源类型的 token 分布。
6. 改一条资产后重复第 3 步 — 应重新组装（`source_fingerprint` 变化），而非返回旧 packet。

---

## 5 已通过的测试与测试命令

```powershell
cd D:\Novel-OS-Desktop\backend
.\.venv\Scripts\Activate.ps1
python -m pytest
```

`--basetemp` 已钉死在 `pytest.ini:21`（`D:/Novel-OS-Desktop/.tmp/pytest`），不需要在命令行重复指定，也不要覆盖成 C 盘路径。该文件 `:12`–`:20` 记录了原因：Git Bash 下 `tempfile.gettempdir()` 读不到 `dev-env.ps1` 导出的 TEMP/TMP，不写死会把测试临时文件落到 C 盘；且路径必须用正斜杠，反斜杠会被解析成相对路径。

结果：

```text
951 passed, 0 failed
```

Phase 3 交付时为 851 passed，本阶段净增 100 项，无回归。

逐文件 `pytest --collect-only` 实测的收集数，全量 22 个测试文件：

| 文件 | 收集项 |
| --- | --- |
| `test_context_packet_contract.py`（本阶段新增） | 64 |
| `test_token_estimation.py`（本阶段新增） | 36 |
| **本阶段新增合计** | **100** |
| 其余 20 个文件（含 `test_asset_layering.py` 51 项） | 851 |
| **全量合计** | **951** |

本阶段新增 100 项，与 851 → 951 的净增数分毫不差。

两点口径说明。一是收集数不等于源码里 `def test_` 的函数数——这两份文件的函数数分别是 49 与 30，差额来自 `@pytest.mark.parametrize` 的用例展开，计数一律以 pytest 收集数为准。二是 `test_asset_layering.py` 的 51 项归 Phase 3，已记在 `docs\phase-3-report.md:298`，本阶段未改动该文件，因此不计入新增。

覆盖范围：

- 契约层 — 5 个校验器各自的正反用例、`extra="forbid"` 生效、`content_hash` 稳定性（同输入同哈希、换序后哈希变化）、`SourceManifestEntry` 的原因一致性校验。
- 分层与顺序 — canon/plan 可见、candidate 被排除（含构造期兜底校验）、plan 前缀标注、10 类注入顺序、同优先级排序稳定。
- 裁剪 — 从后往前、红线与章节目标不被裁、部分裁剪仅对两类生效、截断后 `truncated` 标记与 `truncated_sources` 记录一致、不可裁剪项超预算时抛错。
- 预算 — 四级来源各自命中、模型窗口预留比例计算、模型解析失败退兜底而不阻断。
- 估算器 — 单调性、CJK 与混合文本下界、截断后必然落在预算内、极小预算与空文本边界。

---

## 6 已知问题与限制

**1 语义检索只留了接口，没有接上 Chroma。** 这是本阶段最需要明确的一点。`ContextSourceType.SEMANTIC_SEARCH` 作为第 10 类来源已定义、已参与排序与裁剪规则，但 `_gather()` 在 `context_builder.py:617`–`:623` 直接把它标记为不可用，原因写 `deferred_phase`，附中文说明「语义检索属 MVP 暂缓项（规格 21.2），当前未启用」。

也就是说：**没有任何向量库被接入，Chroma 未安装、未初始化、无 embedding 调用**。这一类来源目前恒定为空，但会如实出现在 `source_manifest` 里并注明原因，符合规格 23.1 不静默失败与 21.2 暂缓项须预留接口的要求。接上之后需要补的是 `_gather()` 里的取数分支与 embedding 槽位解析，排序、裁剪、manifest 三处都不需要改动。

**2 token 估算未对照真实分词器校准。** 见 1.7 节。当前是启发式系数，方向上偏高估，但没有实测偏差数据。补齐方式是引入一个具体模型的分词器做对照测量，把偏差写进估算器文档并据此调整系数（同时必须改 `version()`）。在此之前，预算应被理解为「保守估计下的上限」而非精确值。

**3 缓存清理策略尚未实现。** `context_packet_cache` 有 `hit_count` 与 `last_hit_at` 两列用于判断缓存是否真的有用，但没有 LRU 淘汰或过期清理逻辑。长期使用后表会持续增长。当前规模下不构成问题，需要时按 `idx_context_cache_project` 上的 `created_at DESC` 做按项目清理。

**4 尾部截断按估算比例切分，不保证语义边界。** `_truncate()` 按 token 比例取字符串尾部，可能从句子中间切开。滚动摘要与最近正文的语义是「尾部」，从中间切开仍可用，但截断处会有半句。改进方向是切到最近的段落或句子边界，本阶段未做。

**5 `_request_key()` 含 `job_id` 导致跨 job 不复用。** 这是为保证规格 26.5 溯源接口而做的取舍（见 1.8 节），代价是不同 job 对同一章的同参数组装会各自算一遍。已确认主要收益场景不受影响。

**6 未做规模压测。** 组装耗时在 300 章 / 2000 资产量级下的实际表现没有测量，缓存的收益也只有结构上的论证而无数据。规格把压测放在 Phase 11，本阶段不提前做，但这意味着「缓存是否真的有用」目前仍是设计判断而非实测结论——`hit_count` 列就是为了将来能用数据回答这个问题。

---

## 7 下一阶段计划

Phase 5 范围（规格第 22 章）：AI Studio 对话模式 —— 意图分发、只读查询、Action Cards、设定录入、冷启动流程。依据集中在规格第 4 章（4.1 用途、4.2 只读能力、4.3 可触发操作、4.4 禁止项、4.5 Intent Dispatcher、4.6 Action Cards）、第 5 章设定输入方式与第 29.1 节冷启动流程。

计划要点：

1. **Intent Dispatcher** — 规格 4.5 列了 16 个意图分类（`casual_chat`、`input_setting`、`ask_setting`、`query_character`、`query_chapter`、`query_foreshadow`、`query_timeline`、`brainstorm_plot`、`create_plan_proposal`、`create_candidate_proposal`、`start_chapter_creation`、`rewrite_selection`、`polish_selection`、`review_chapter`、`commit_canon_request`、`unknown`）。`unknown` 必须反问用户、不得猜测执行，这条要落到结构上而不是提示词里。

2. **只读查询能力**（规格 4.2）— 按意图类型走对应的查询路径，复用 Phase 3 的 Bible 读接口与 Phase 4 的分层可见性规则。对话模式的上下文同样必须经 ContextPacket，不允许 Agent 自行查库（规格 7.5、9.7 第 3 条）。

3. **对话模式的 ContextPacket** — 没有 `chapter_id`，只有 `project_id`。Phase 4 的契约已经支持（`chapter_id` 可空），迁移 005 的侧表也已带 `project_id` 列，这一项预期不需要改 schema。

4. **Action Cards**（规格 4.6）— 14 种结构化操作卡，输出不能只是文本。需要一套卡片的 Pydantic 契约与「卡片 → 后续动作」的映射，其中触发写操作的卡片（保存为 Plan / Candidate、整理为角色设定或世界规则或伏笔或红线、创建 Canon 变更提案）必须走规格 4.3 的用户确认，不能直接落库。

5. **设定录入**（规格第 5 章四种输入方式）— 本阶段做对话录入这一路，批量导入与旧文提取按规格 5.3 的范围安排。

6. **冷启动流程**（规格 29.1 八步）— 新建项目、三种起点、设定整理 Agent 扩写 SettingProposal、逐项确认写入 Canon。其中第 5、6 步（卷纲与近纲）属 Phase 6 大纲系统，第 7 步 StyleProfile 蒸馏涉及 Phase 8 的 AI 味统计层基线，Phase 5 只需把流程串起来并在跳过第 7 步时按规格给出 UI 提示。

7. **禁止项**（规格 4.4）— 对话模式不得直接改 Canon、不得绕过确认写库、不得替代生成流程。这些需要有测试证明，而不只是文档约定。

按规格 30.1 第 12 条，Phase 4 在此停止，等待明确确认后再进入 Phase 5。

---

## 附录 A 与 phase-0-design.md 的偏差

对照 `docs\phase-0-design.md` 第 6.1 节（ContextPacket 与 Agent 输出信封的 Pydantic 定义草案，`:1129`–`:1193`）。草案的核心决策全部保留：枚举顺序即注入优先级、`UNTRIMMABLE` 只含前两项、裁剪从后往前、`content_hash` 用于缓存与复现、被裁来源仍须出现在 `source_manifest`。以下是实现时的扩充与改动，逐条列出。

1. **`source_manifest` 从 `list[dict[str, Any]]` 改为 `list[SourceManifestEntry]`。** 草案用无类型字典占位。改成 Pydantic 模型后，「未注入必须给原因」这条才能在构造期强制（`check_reason_consistency`），字典版本只能靠调用方自觉。这是本阶段最实质的一处收紧。

2. **校验器从 1 个增到 5 个。** 草案只有 `check_untrimmable_present`（改名为 `check_untrimmable_not_trimmed`，语义不变）。新增顺序、总量一致、预算上限、无 candidate 内容四条，把规格 11.2、11.3、11.4、10.1 都变成构造期闸门。

3. **`ContextSection` 新增三个字段。** 草案只有 `source_type` / `source_id` / `content` / `token_count`。实现补了 `label`（记录标题，供 UI 与 manifest 显示）、`group_priority`（组内优先级，用于 Lorebook 按 weight 降序等场景）、`truncated`（是否被尾部截断过，UI 要能告诉用户「这段不完整」）。

4. **`TruncatedSource` 新增 `label` 与 `dropped_entirely`。** 前者免得用户拿 id 去查是哪一条；后者区分整条丢弃与仅截尾部，草案没有部分裁剪的概念。

5. **新增 `BudgetSource` 与 `BudgetPlan`，`ContextPacket` 增加 `budget_plan` 字段。** 草案只有 `budget_limit` 一个数字，无法回答「为什么这次只有这么多预算」。规格 11.4 提到每个能力槽位可单独配置预算，实现时发现需要把四级解析的结果与中文说明一起带出来，否则 UI 只能显示一个来源不明的数字。

6. **新增 `PARTIALLY_TRUNCATABLE` 与部分裁剪机制。** 草案的裁剪是整条丢弃。实现时按规格 11.2 第 9 项「原文尾部」的措辞，给滚动摘要与语义检索加了尾部截断，理由见 1.2 节。

7. **新增 `UnavailableReason` 四值。** 草案只有三个裁剪原因。实现时需要表达「未配置」「无数据」「属后续阶段」「用户关闭」——语义检索暂缓这一项正是靠 `deferred_phase` 如实记录的。

8. **`ContextPacket` 增加 `project_id` 与 `job_id`。** 草案只有 `chapter_id`。对话模式 packet 没有章节只有项目，`job_id` 则是规格 26.5 溯源接口的检索键。

9. **`builder_version` 的构成明确为「契约版本/估算器版本」**（如 `ctx-1/heuristic-1`）。草案只声明了字段存在，没定格式。

10. **新增迁移 005 与缓存机制。** phase-0 设计的表结构（`:800`–`:809`）只有 `context_packets` 本身，没有缓存索引。理由见第 3 节。这是本阶段唯一的 schema 变更，也是唯一超出 phase-0 设计范围的数据层改动。

没有发现与规格书冲突需要用户裁决的地方，规格书未作任何修改。







