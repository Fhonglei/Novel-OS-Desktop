# Phase 1 阶段报告

按开发规格书第 23 章要求的 7 项输出。

- 阶段：Phase 1 数据层
- 完成日期：2026-08-13
- 设计依据：`docs\phase-0-design.md` 第 3、4、8 项（Story Bible 单表方案已获用户确认）
- 状态：**规格第 22 章 Phase 1 的完成标准已全部满足**

规格第 22 章 Phase 1 完成标准逐条核对：

| 标准 | 状态 |
| --- | --- |
| SQLite schema | 36 张业务表 + `schema_migrations`、31 个索引、3 个触发器，与设计文档清单逐项一致 |
| 迁移 | 版本化 `.sql` + checksum 校验，幂等，可从空库建到最新 |
| FTS5 | trigram 分词 + 长度分派，2 字中文人名可检索 |
| State Manager 可用 | 唯一 Canon 写入口，原子提交，事务回滚保留草稿 |
| 自定义 Checkpointer 通过 LangGraph 接口测试 | 29 项测试，用真实 StateGraph，含 interrupt 跨重启恢复 |

---

## 1. 本阶段完成的功能清单

### 1.1 数据库连接层

`backend/database/connection.py`

- **同步 sqlite3 + 单连接 + 可重入锁**。不用 aiosqlite——规格 9.6 要求检查点与
  业务数据同事务，跨 async/sync 边界维护事务会让正确性难以推理。
- 连接级 PRAGMA：`journal_mode=WAL`、`foreign_keys=ON`、`synchronous=NORMAL`、
  `temp_store=MEMORY`、`cache_size=-65536`、`busy_timeout=30000`
- **可嵌套的 `transaction()` 上下文管理器**。内层复用外层事务，只有最外层退出时
  才 COMMIT。这是 State Manager 能调用多个内部方法而整体保持原子的基础。
- 用 `BEGIN IMMEDIATE` 而非 DEFERRED：立刻取写锁，避免事务中途升级锁失败。
- `isolation_level=None` 关掉 Python 层隐式事务管理，事务边界完全自控。
- 维护方法：`checkpoint_wal()`、`vacuum()`、`integrity_check()`

### 1.2 迁移机制

`backend/database/migrations/runner.py`

- 迁移脚本是 `NNN_name.sql`，按版本号顺序应用
- `schema_migrations` 表记录 version / name / applied_at / checksum
- **已应用的迁移被改动会报错**，不静默重跑——改已发布的迁移会让不同时间建的库
  结构不一致
- checksum 归一化换行符后再算，CRLF/LF 往返不会误报「迁移被改动」
- 每个迁移脚本都幂等（`IF NOT EXISTS` / `INSERT OR IGNORE`），
  覆盖「脚本成功但版本记录失败」的极端情况
- 不引入 Alembic：它为 SQLAlchemy ORM 设计，本项目直接用 sqlite3，
  迁移逻辑只有「按序执行 SQL 文件」，200 行足够，也少一个 PyInstaller 负担

### 1.3 Schema

三个迁移脚本，共 36 张业务表（另加 `runner.py` 建的 `schema_migrations`）：

| 迁移 | 内容 | 表数 |
| --- | --- | --- |
| `001_initial_schema.sql` | 模型配置、项目/卷/章节、Story Bible、Lorebook、叙事线、大纲 | 19 |
| `002_facts_workflow_audit.sql` | TruthEvent/FactAssertion、任务与检查点、审计、闭环 | 17 + FTS5 虚拟表 |
| `003_seed_agents.sql` | 9 个能力槽位 + 30 个 Agent 的种子数据 | 0（只插数据） |

关键落地：

- **Story Bible 单表 + 类型化 JSON 载荷**（已获确认）：`bible_assets` 一张表覆盖
  16 类资产，`asset_type` 由 CHECK 约束，差异字段存 `payload`
- **`findings` 表刻意没有 `score` 字段**（规格 17.2：门禁只看 blocker 数量与
  用户确认，不用无法校准的百分制总分）
- **`workflow_checkpoint_writes.idx` 允许负数**：LangGraph 用 -1..-4 表示
  ERROR / SCHEDULED / INTERRUPT / RESUME
- **`agent_runs.model_config_id` 用 `ON DELETE SET NULL`**：历史运行记录必须保留，
  即使模型配置已删
- **`capability_bindings.model_config_id` 用 `ON DELETE SET NULL`**：删模型不能
  连带删掉槽位定义，应变成未绑定状态并阻断相关功能

### 1.4 FTS5 中文全文检索

`backend/database/search.py`

**Phase 1 的关键发现**：trigram 索引 3 字符片段，`MATCH` 查询少于 3 字必然
0 命中——而中文人名大量是 2 字（林烬、苏挽）。这不是可忽略的边界情况。

应对：按查询长度分派，两条路径都吃 trigram 索引。

| 查询长度 | 策略 | 排序 |
| --- | --- | --- |
| ≥ 3 字符 | `MATCH` | FTS5 rank + snippet 高亮 |
| ≤ 2 字符 | `LIKE '%…%'` | 章节号升序，代码生成 snippet |

trigram 是唯一支持 LIKE 优化的 FTS5 分词器，所以 2 字查询仍然走索引。

其他安全处理：

- FTS5 查询串整体包双引号转义，用户搜 `NEAR(林烬 苏挽)` 不会撞语法错
- LIKE 的 `%` `_` 转义，用户搜 `50%` 不会匹配任意内容
- MATCH 失败时兜底退化到 LIKE，不让检索接口 500
- 默认排除草稿（规格最高原则 13：草稿不是事实）
- `rebuild_fts_index()`：索引可删除、可重建（规格最高原则 14）

### 1.5 State Manager

`backend/database/state_manager.py`

**唯一 Canon 写入口。** 两条硬规则：

1. **必须有用户确认来源**：所有 Canon 写入方法要求 `confirmed_by`，
   取值只能是 `'user'` 或 `'import'`。没有第三个选项——Agent 在类型层面
   无法表达「请直接写入 Canon」。
2. **必须同时写变更历史**：`_write_asset_history()` 与业务写入在同一事务，
   无法只写一半。

核心方法：

| 方法 | 说明 |
| --- | --- |
| `save_chapter_draft()` | 只写 `draft_content`，不动 `content`，不产生版本 |
| `save_chapter_content()` | 写正文 + 生成历史版本，返回版本号 |
| `create_asset()` | 默认 `status='candidate'`；建 canon 必须给 `confirmed_by` |
| `promote_asset_to_canon()` | candidate/plan → canon 的唯一路径 |
| `reject_asset()` | 不物理删除，保留记录便于回溯 |
| `commit_chapter()` | **原子提交**，见下 |
| `mark_conflict_intentional()` | 规格 14.4，要求填写原因 |

`commit_chapter()` 在**同一事务**内完成 8 件事：

```text
1 写正文 + 生成历史版本
2 章节状态转 committed，清空草稿
3 提升用户勾选的资产为 Canon
4 写 TruthEvent（status='canon'）
5 写因果链（在所有事件插入后，避免引用尚不存在的 event_id）
6 写 FactAssertion，并自动关闭同一 (entity, attribute) 的旧断言
7 排入 10 项提交后闭环任务
8 章节进 vector_outbox
```

第 6 步的旧断言自动失效是时间旅行查询能正确工作的前提：
任一时刻每个 `(entity, attribute)` 只有一条有效断言。

字数统计 `count_chinese_words()` 用代码实现（规格 7.5、29.3），
按字符数计，排除空白与常见标点，含全角空格。

### 1.6 只读 Repository

`backend/database/repositories.py`

6 个 Repository，**只有读方法**：`ChapterRepository`、`BibleRepository`、
`FactRepository`、`AgentRepository`、`JobRepository`、`PostcommitRepository`。

关键方法：

- `BibleRepository.list_canon()`：只返回 Canon。Context Builder 用它——
  candidate 绝不能自动进上下文（规格最高原则 17）
- `BibleRepository.find_by_tags()`：标签命中，规格 11.2 的主检索路径
- `FactRepository.get_active_facts(as_of_chapter=N)`：时间旅行查询
- `ChapterRepository.get_recent_committed()`：只取已提交章节，草稿不当前文用
- `JobRepository.list_unfinished()`：崩溃恢复列表（规格 9.2、26.5）
- `JobRepository.count_blockers()`：门禁只数 blocker
- `AgentRepository.list_unbound_slots()`：规格 18.5 的功能置灰依据

### 1.7 自定义 Checkpointer

`backend/workflows/checkpointer.py`

`NovelOSCheckpointer(BaseCheckpointSaver[int])`，读写本项目的
`workflow_checkpoints` 与 `workflow_checkpoint_writes` 表。

实现的方法：

| 同步 | 异步 | 说明 |
| --- | --- | --- |
| `get_tuple` | `aget_tuple` | 给 checkpoint_id 取指定的，否则取最新 |
| `list` | `alist` | 按 checkpoint_id 倒序，支持 filter / before / limit |
| `put` | `aput` | 用 `get_serializable_checkpoint_metadata` 剥掉 writes |
| `put_writes` | `aput_writes` | **用 `WRITES_IDX_MAP` 的负数索引** |
| `delete_thread` | `adelete_thread` | 只删检查点，业务数据由 State Manager 管 |

未覆写：`get_next_version`（默认整数自增够用）、
`get_delta_channel_history`（beta 特性，默认实现正确）。
未实现：`delete_for_runs` / `copy_thread` / `prune`——沙盒分支
（规格第 20 章第 6 项）需要 `copy_thread` 时再补。

**`put_writes` 的负数索引是关键细节**：特殊写入的 idx 必须取
`WRITES_IDX_MAP`（`{'__error__': -1, '__scheduled__': -2, '__interrupt__': -3,
'__resume__': -4}`）。若用列表下标，`__interrupt__` 会和普通 channel 的
第 0 条撞主键，人审网关的中断状态被覆盖，规格 9.5 要求的中断恢复就废了。
有一条测试专门断言 `__interrupt__` 的 idx 是 -3。

异步版本用 `asyncio.to_thread` 包装同步实现。单次检查点读写是一条 SQL，
放线程池没有额外开销；收益是同步实现能被 State Manager 的事务直接包住。

### 1.8 sidecar 接线

`backend/main.py` 的 lifespan 现在会：

- 启动时打开数据库并跑迁移，失败则阻止启动（带着不完整 schema 运行会在写入时
  报出难以定位的错误）
- 把 `Database` 挂在 `app.state.db`
- 退出前 `checkpoint_wal()` 合并 WAL，保证备份拿到完整文件（规格 19.4）

`GET /health` 增加 `database` 字段：`ready` / `path` / `schema_version` /
`journal_mode` / `foreign_keys`。

### 1.9 架构守卫

`backend/tests/test_architecture_guards.py`

用 `ast` 解析强制架构约定，每次 pytest 都跑：

| 守卫 | 内容 |
| --- | --- |
| Agent 不得访问数据库 | 扫 `agents/`、`workflows/crews/`，禁止导入 sqlite3 / database.* |
| 只有 State Manager 写 Canon | 扫全库，`SET status = 'canon'` 与 `INSERT INTO`+`'canon'` 只允许出现在 state_manager.py |
| Repository 无写方法 | 方法名不得以 create/update/delete/insert/save/commit/promote/write/set_/put 开头 |
| 遥测在导入前关闭 | 解析 main.py，断言 `os.environ[...]` 赋值早于所有非 os 的 import |
| 不硬编码模型名 | 扫全库，禁止出现真实模型名片段 |
| 不硬编码 API Key | 扫生产代码，禁止 `sk-ant-api` 等前缀 |

**守卫自身有反向测试**：`test_guard_detects_violation` 与
`test_model_name_guard_detects_violation` 构造违规样本，断言守卫能抓到。
一个永远通过的守卫比没有守卫更危险。

---

## 2. 新增或修改的文件清单

### 2.1 新增

| 路径 | 行数量级 | 说明 |
| --- | --- | --- |
| `backend\database\connection.py` | ~250 | 连接层、PRAGMA、嵌套事务 |
| `backend\database\migrations\__init__.py` | 1 | 包声明 |
| `backend\database\migrations\runner.py` | ~230 | 迁移执行器 |
| `backend\database\migrations\001_initial_schema.sql` | ~390 | 19 张表 |
| `backend\database\migrations\002_facts_workflow_audit.sql` | ~380 | 17 张表 + FTS5 虚拟表与触发器 |
| `backend\database\migrations\003_seed_agents.sql` | ~110 | 9 槽位 + 30 Agent |
| `backend\database\search.py` | ~290 | FTS5 检索与长度分派 |
| `backend\database\state_manager.py` | ~620 | 唯一 Canon 写入口 |
| `backend\database\repositories.py` | ~400 | 6 个只读 Repository |
| `backend\workflows\checkpointer.py` | ~380 | 自定义 Checkpointer |
| `backend\tests\conftest_db.py` | ~150 | 建测试数据的辅助函数 |
| `backend\tests\test_migrations.py` | ~250 | 65 项 |
| `backend\tests\test_search.py` | ~290 | 35 项 |
| `backend\tests\test_state_manager.py` | ~570 | 41 项 |
| `backend\tests\test_checkpointer.py` | ~450 | 29 项 |
| `backend\tests\test_architecture_guards.py` | ~350 | 14 项 |
| `backend\tests\test_sidecar_database_wiring.py` | ~130 | 6 项 |

### 2.2 修改

| 路径 | 改动 |
| --- | --- |
| `backend\main.py` | lifespan 增加数据库打开、迁移、退出时合并 WAL 并关闭 |
| `backend\api\health.py` | `/health` 增加 `database` 字段，签名加 `Request` 参数 |
| `docs\phase-0-design.md` | 第 3.2 节补充 trigram 2 字限制的实测修正 |

### 2.3 未改动

`backend\providers\`、`backend\utils\`、前端与 Tauri 侧全部未动。
`D:\Novel-OS-Desktop-vendor` 全程只读，未修改。

---

## 3. 数据库变更与迁移脚本说明

### 3.1 本阶段是首次建库

Phase 0 结束时数据库尚不存在。Phase 1 建立了完整 schema。

| 项 | 数量 | 来源 |
| --- | --- | --- |
| 业务表 | 36 | `001` 建 19 张，`002` 建 17 张 |
| `schema_migrations` | 1 | `runner.py` 建（不能由迁移脚本自己建，是鸡生蛋问题） |
| **表小计** | **37** | 与 `phase-0-design.md` 第 3 项的清单逐项一致 |
| FTS5 虚拟表 | 1 | `chapters_fts`，`002` 建 |
| FTS5 影子表 | 4 | `_config` / `_data` / `_docsize` / `_idx`，SQLite 自建 |
| **sqlite_master 中的表总数** | **42** | 37 + 1 + 4 |
| 索引（`idx_` 前缀） | 31 | |
| 触发器 | 3 | FTS5 同步 |

**与设计文档零偏差**：`phase-0-design.md` 第 3 项定义了 37 个
`CREATE TABLE`（含 `schema_migrations`）与 1 个 `CREATE VIRTUAL TABLE`。
迁移脚本建的表名清单与之逐项一致，无新增、无遗漏。核对方式：

```bash
grep -oE 'CREATE TABLE [a-z_]+' docs/phase-0-design.md | sed 's/CREATE TABLE //' | sort > /tmp/a
grep -ohE 'CREATE TABLE IF NOT EXISTS [a-z_]+' backend/database/migrations/*.sql \
  backend/database/migrations/runner.py | sed 's/.*EXISTS //' | sort > /tmp/b
diff /tmp/a /tmp/b   # 无输出
```

### 3.1.1 37 张表逐张对照

每张表的规格依据。**全部来自 `phase-0-design.md` 第 3 项，无一张是 Phase 1 新增。**

**模型配置（7 张，规格 3.5 明确列出 6 张 + `agents` 注册表）**

| 表 | 规格依据 |
| --- | --- |
| `model_providers` | 规格 3.5 清单第 1 项 |
| `model_configs` | 规格 3.5 清单第 2 项 |
| `capability_bindings` | 规格 3.5 清单第 3 项，9 个槽位见 3.1 |
| `agent_model_bindings` | 规格 3.5 清单第 4 项，模型解析第 2 级 |
| `agent_run_overrides` | 规格 3.5 清单第 5 项，模型解析第 1 级 |
| `model_test_results` | 规格 3.5 清单第 6 项 |
| `agents` | 规格第 27 章末句要求「在数据库的 Agent 注册表中插入记录」 |

**项目与章节（4 张）**

| 表 | 规格依据 |
| --- | --- |
| `projects` | 规格 26.2 项目接口 + 29.2 项目级创作参数 |
| `volumes` | 规格 26.2 `GET /api/projects/{id}/volumes` |
| `chapters` | 规格 26.2 章节接口 |
| `chapter_versions` | 规格 26.2 `GET /api/chapters/{id}/versions` |

**Story Bible（3 张，单表方案已获确认）**

| 表 | 规格依据 |
| --- | --- |
| `bible_assets` | 规格第 10 章 16 类资产，单表 + 类型化 JSON |
| `bible_asset_history` | 规格 26.3 `GET /api/bible/{type}/{id}/history` |
| `asset_tags` | 规格 11.2 标签命中检索 |

**Lorebook（2 张）**

| 表 | 规格依据 |
| --- | --- |
| `lorebook_entries` | 规格 11.1 条目字段 |
| `lorebook_tags` | 规格 11.1 的 `tags` 触发标签数组 |

**叙事线与大纲（3 张）**

| 表 | 规格依据 |
| --- | --- |
| `narrative_lines` | 规格 12.2 叙事线字段 |
| `narrative_line_links` | 规格 12.2 的 `related_characters` / `related_foreshadows` |
| `outlines` | 规格第 13 章三级大纲 |

**事实级校验（5 张，规格第 14 章）**

| 表 | 规格依据 |
| --- | --- |
| `truth_events` | 规格 14.1 TruthEvent 字段 |
| `truth_event_causes` | 规格 14.1 的 `caused_by` 因果链数组 |
| `fact_assertions` | 规格 14.2 FactAssertion 字段 |
| `fact_assertion_sources` | 规格 14.2 的 `derived_from` 数组 |
| `fact_conflicts` | 规格 14.3 九类问题 + 14.4「标记为有意为之」 |

**工作流与检查点（3 张）**

| 表 | 规格依据 |
| --- | --- |
| `jobs` | 规格 26.5 任务接口 |
| `workflow_checkpoints` | 规格 9.2、9.6 —— 规格原文点名的表 |
| `workflow_checkpoint_writes` | LangGraph `put_writes` 的落地需要，规格 9.6 蕴含 |

**审计与运行记录（6 张）**

| 表 | 规格依据 |
| --- | --- |
| `agent_runs` | 规格 3.6 运行记录字段 + 17.1 统一信封 |
| `context_packets` | 规格 11.3 ContextPacket 契约 |
| `context_packet_sections` | 规格 11.3 的 `sections` 数组 |
| `findings` | 规格 17.2 Finding 字段 |
| `memory_patches` | 规格 17.3 MemoryPatch 字段 |
| `revision_patches` | 规格 17.4 RevisionPatch 字段 |

**闭环与派生数据（3 张）**

| 表 | 规格依据 |
| --- | --- |
| `postcommit_tasks` | 规格第 16 章 10 项后处理 + 26.6 重跑接口 |
| `vector_outbox` | 规格第 16 章第 7 项点名的 `vector_outbox` |
| `chapter_metrics` | 规格第 16 章第 6 项节奏数据 + 15.1 规则层与统计层指标 |

**迁移自身（1 张）**

| 表 | 规格依据 |
| --- | --- |
| `schema_migrations` | 规格 21.1 第 3 项「SQLite schema 与迁移机制」 |

小计：7 + 4 + 3 + 2 + 3 + 5 + 3 + 6 + 3 + 1 = **37**

其中 4 张是「数组字段拆连接表」的产物（`truth_event_causes`、
`fact_assertion_sources`、`narrative_line_links`、`context_packet_sections`）
外加两张标签表（`asset_tags`、`lorebook_tags`）。规格把它们写成数组字段，
落到关系库需要独立表——这不是新增功能，是同一份契约的关系化表达。
好处是能反向查询（「这个角色牵涉哪几条叙事线」「这个事件导致了什么」），
用 JSON 数组存就查不了。

### 3.2 迁移脚本

```text
backend/database/migrations/
├── runner.py                          执行器
├── 001_initial_schema.sql             版本 1
├── 002_facts_workflow_audit.sql       版本 2
└── 003_seed_agents.sql                版本 3
```

应用方式：`init_database(db_path)` 打开连接并自动升级到最新。
sidecar 启动时调用，无需手工执行。

### 3.3 种子数据

`003_seed_agents.sql` 预置：

- **9 个能力槽位**，`model_config_id` 全部为 NULL。
  系统不得指定默认模型（规格第 3 章），必须由用户在 UI 中配置。
- **30 个 Agent**，与规格第 27 章命名表一一对应。
  `capability_slot` 按规格第 7 章表格填写。

`requires_structured_output` 的判定值得说明：规格第 17 章要求所有 Agent 输出
结构化 JSON，但直接产出正文的 6 个写手（`prose_writer`、`dialogue_writer`、
`action_writer`、`psychology_writer`、`ambience_writer`、`scene_integrator`）
产物是小说正文本身且需要流式输出（规格 8.1 第 9 步、9.5 节），
因此设 `requires_structured_output=0` + `requires_streaming=1`，
由节点在流式结束后包装成 `ChapterDraft` 契约。

`skeleton_writer`（产出 SceneSkeleton）、`style_enforcer`（风格修订建议）、
`reviser`（RevisionPatch）都是结构化输出，设为 1。

### 3.4 回滚

不提供 down 迁移。理由：自用单机项目，出问题的正确做法是从
`D:\Novel-OS-Desktop-Data\backups\` 还原（规格 19.4 要求支持备份与还原点），
而不是执行反向 SQL——后者在有数据的库上极易丢数据。

---

## 4. 如何运行与如何验证

### 4.1 运行

前置与 Phase 0 相同，无新增依赖。

```powershell
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
```

```bash
cd /d/Novel-OS-Desktop/frontend
npx tauri dev
```

启动后数据库自动创建在 `D:\Novel-OS-Desktop-Data\novel_os.db` 并迁移到版本 3。

### 4.2 验证数据库已就绪

应用运行中，用界面上显示的端口与令牌调健康检查：

```powershell
Invoke-WebRequest -Uri 'http://127.0.0.1:<port>/health' `
  -Headers @{ 'X-Novel-OS-Token' = '<token>' } -UseBasicParsing |
  Select-Object -ExpandProperty Content
```

预期 `database` 字段：

```json
{
  "ready": true,
  "path": "D:\\Novel-OS-Desktop-Data\\novel_os.db",
  "schema_version": 3,
  "journal_mode": "wal",
  "foreign_keys": true
}
```

### 4.3 直接查库确认

```bash
cd /d/Novel-OS-Desktop/backend
./.venv/Scripts/python.exe -c "
import sys; sys.path.insert(0, '.')
from database.migrations.runner import init_database, get_current_version
db = init_database(r'D:\Novel-OS-Desktop-Data\novel_os.db')
print('schema 版本:', get_current_version(db))
print('Agent 数量:', db.query_scalar('SELECT COUNT(*) FROM agents'))
print('未绑定槽位:', db.query_scalar('SELECT COUNT(*) FROM capability_bindings WHERE model_config_id IS NULL'))
print('完整性:', db.integrity_check() or 'ok')
db.close()
"
```

预期：schema 版本 3、Agent 30 个、未绑定槽位 9 个、完整性 ok。

### 4.4 自动化测试

```bash
cd /d/Novel-OS-Desktop/backend
./.venv/Scripts/python.exe -m pytest
```

用 Bash 而非 PowerShell（见 Phase 0 报告第 6.1 项）。

```powershell
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
D:\Novel-OS-Desktop\scripts\verify-phase0.ps1
```

Phase 0 的 21 项验证仍应全部通过。

---

## 5. 已通过的测试与测试命令

### 5.1 总计 257 项通过

```bash
cd /d/Novel-OS-Desktop/backend
./.venv/Scripts/python.exe -m pytest
# 结果：257 passed, 14 warnings in 17.39s
```

| 测试文件 | 项数 | 阶段 |
| --- | --- | --- |
| `test_migrations.py` | 65 | Phase 1 新增 |
| `test_state_manager.py` | 41 | Phase 1 新增 |
| `test_search.py` | 35 | Phase 1 新增 |
| `test_checkpointer.py` | 29 | Phase 1 新增 |
| `test_architecture_guards.py` | 14 | Phase 1 新增 |
| `test_sidecar_database_wiring.py` | 6 | Phase 1 新增 |
| `test_fake_provider.py` | 24 | Phase 0 |
| `test_paths_and_logging.py` | 17 | Phase 0 |
| `test_telemetry_disabled.py` | 13 | Phase 0 |
| `test_launch_token.py` | 13 | Phase 0 |

Phase 1 新增 190 项，Phase 0 的 67 项无回归。

### 5.2 值得单独说明的测试

**`test_checkpointer.py` 全部用真实 LangGraph StateGraph，不 mock。**
只有跑通真实图才能证明 Checkpointer 实现了 LangGraph 期望的语义。

- `test_interrupt_survives_restart`：最接近真实崩溃恢复的测试。
  用户在人审网关关掉应用，新建 Checkpointer 实例（模拟重启），
  用 `Command(resume="approved")` 恢复，断言最终提交成功。
- `test_interrupt_write_uses_negative_index`：断言 `__interrupt__` 的 idx 是 -3。
  这条守住了规格 9.5 的中断恢复能力。
- `test_does_not_create_langgraph_default_tables`：断言库里没有
  `checkpoints` / `writes` 表，只有 `workflow_checkpoints`（规格 9.6）。
- `test_job_id_links_checkpoint_to_business_data`：从检查点 JOIN 回章节，
  证明规格 9.6 要求的业务关联真的成立。

**`test_state_manager.py` 的事务测试**：

- `test_failed_commit_rolls_back_everything`：用外键违规触发失败，
  断言正文未写入、状态未变、**草稿保留**、版本/事件/任务队列无残留
  （规格 23.1）。
- `test_commit_closes_superseded_assertion`：断言第 1 章的「在青岚城」
  在第 5 章提交「在黑风谷」时被自动关闭（`valid_to_chapter=5`）。
- `test_fact_repo_time_travel_query`：断言第 3 章查到「青岚城」，
  第 7 章查到「黑风谷」。

**`test_search.py` 的 2 字检索**：
`林烬`、`苏挽`、`黑焰` 三个 2 字词全部命中，走 LIKE 路径；
`林烬睁`、`黑焰印记`、`青岚宗的钟声` 走 MATCH 路径并有 rank。

### 5.3 Phase 0 验证无回归

```powershell
D:\Novel-OS-Desktop\scripts\verify-phase0.ps1
# 结果：通过 21 项，失败 0 项，退出码 0
```

### 5.4 手动验证

- sidecar 启动实际创建数据库并迁移到版本 3，`/health` 正确报告
- 退出后 `-wal` 文件已合并（不存在或大小为 0）
- 数据库落在 `D:\Novel-OS-Desktop-Data\`，未写入 C 盘

---

## 6. 已知问题与限制

### 6.1 FTS5 trigram 的 2 字限制

**这是本阶段最重要的发现，已处理但需记录。**

trigram 索引 3 字符片段，`MATCH` 查询少于 3 字必然 0 命中。
已通过长度分派解决（≤2 字走 LIKE），但两条路径的行为不完全一致：

- LIKE 路径**没有 rank**，按章节号排序而非相关度
- LIKE 路径的 snippet 由代码截取，不懂 token 边界
- 极端情况下（百万字、2 字查询、无 project_id 限定），LIKE 路径可能比
  MATCH 慢——trigram 会加速但不如 MATCH 直接

Phase 11 百万字压测时需专门测 2 字查询的性能。若不可接受，
备选方案是应用层做 2-gram 预处理索引，只影响 `search.py` 与建表语句。

### 6.2 未实现的 Checkpointer 方法

`delete_for_runs`、`copy_thread`、`prune` 未实现（基类会抛
`NotImplementedError`）。

影响：LangGraph 主流程不调用它们。沙盒分支功能（规格第 20 章第 6 项，
优先级「中」）需要 `copy_thread`，届时补。

`prune` 的实现需要注意 `DeltaChannel` 的注意事项（基类文档有详细说明）：
朴素的 `keep_latest` 会切断 delta 通道的重建链。本项目当前不用 DeltaChannel，
但实现 `prune` 前必须先确认这一点。

### 6.3 同步数据库的取舍

选了同步 sqlite3。代价：数据库操作会短暂占用事件循环。

缓解：FastAPI 对普通 `def` 端点自动放线程池；Checkpointer 的异步方法用
`asyncio.to_thread`。自用单机、单用户、本地 SQLite 微秒级操作，
这个取舍是合适的。

但要注意：**多步事务不能跨 `await` 边界**。`transaction()` 依赖
`threading.RLock` 与 `_tx_depth`，如果在事务中间 `await` 一个会切到
其他线程的操作，行为不可预测。Phase 7 写 LangGraph 节点时，
数据库事务必须在同步函数内完整完成。

### 6.4 `list()` 的 filter 在 Python 侧执行

Checkpointer 的 `list(filter=...)` 按 metadata 字段过滤，
但 metadata 是 msgpack 二进制，SQL 读不了，因此先取回再在 Python 侧筛。

影响：`filter` 参数不减少 IO。自用场景下单个 thread 的检查点数量有限
（一章几十个），可接受。若将来成为瓶颈，可加一张
`workflow_checkpoint_metadata` 索引表存常用字段。

### 6.5 架构守卫的判据偏宽

`test_canon_insert_only_in_state_manager` 的判据是「文件同时含
`INSERT INTO` 与 `'canon'` 字面量」。这可能误报——例如某个文件恰好
在注释里提到 `'canon'` 又有别的 INSERT。

选择宁可误报也不漏过：真正的越权写入代价远大于一次误报的排查成本。
若将来误报变多，改成解析 SQL 字符串而非全文扫描。

### 6.6 已更正：Phase 0 报告里的表数量笔误

`phase-0-report.md` 曾在两处写「设计文档第 3 项含 30 张表」（第 3 节与
第 7 节的 Phase 1 计划）。这个数字是撰写那份报告时的计数错误——
`phase-0-design.md` 第 3 项从头到尾定义的都是 **37** 个 `CREATE TABLE`。

- **不是设计变更**，Phase 1 没有新增任何表。
- 两处已更正为 37，并在原处留了 HTML 注释说明是笔误而非改动。
- 设计文档的表结构部分**未被修改**，Phase 1 对它的唯一改动是第 3.2 节
  补充 trigram 的 2 字限制实测修正（见 6.1）。

核对命令见第 3.1 节，`diff` 输出为空。

### 6.7 尚未实现（按规格属后续阶段）

| 项 | 落地阶段 |
| --- | --- |
| 真实 Provider 适配器、能力槽位四级解析的代码实现 | Phase 2 |
| Story Bible 16 类资产的 Pydantic 契约与 CRUD API | Phase 3 |
| ContextPacket 与 Context Builder | Phase 4 |
| 30 个 Agent 实现、Prompt 文件 | Phase 5 起 |
| LangGraph 状态图（Checkpointer 已就绪） | Phase 7 |
| 提交后闭环的执行 worker（队列已就绪） | Phase 9 |
| 备份与还原、导出导入 | Phase 11 |

`postcommit_tasks` 与 `vector_outbox` 表已建、`commit_chapter()` 已在排队，
但**执行这些任务的 worker 尚未实现**。当前提交章节后队列里会积累
pending 任务，不会被消费。这符合阶段划分——规格第 22 章把提交闭环列在 Phase 9。

### 6.8 git 状态

仓库仍**未执行任何 commit**（规格 30.1 第 7 条：除非用户明确要求，
不执行 commit、push 或创建远程仓库）。

`.gitignore` 已覆盖 `*.db` / `*.db-wal` / `*.db-shm`，
数据库文件不会误入库。

---

## 7. 下一阶段计划

### Phase 2：模型层

规格第 22 章完成标准：「Provider 管理、能力槽位、4 级解析、连接测试、
Crew Agent 的 llm 显式注入可用」。

输入是 `docs\phase-0-design.md` 第 5 项（能力槽位与模型解析的数据模型）。
数据表已在 Phase 1 建好（`model_providers`、`model_configs`、
`capability_bindings`、`agent_model_bindings`、`agent_run_overrides`、
`model_test_results`）。

计划任务：

1. **Pydantic 契约**：`CapabilitySlot` 枚举、`ModelConfig`、`ModelResolution`、
   `ReadinessReport`（设计文档第 5.2 项已给草案）
2. **四级模型解析**：`resolve_model(agent_id, job_id)`。
   第 4 级必须抛 `ModelNotBoundError`，不得回退到任何内置模型
3. **兼容性校验**（规格 3.4）：结构化输出、流式、上下文长度、
   embedding 维度变化、Provider 连接状态
4. **真实 Provider 适配器**：Anthropic / DeepSeek / OpenAI / OpenAI 兼容。
   Base URL 拼接严格按规格 25.1.1（`normalize_base_url()` 已在 Phase 0 实现）
5. **连接测试**：规格 25.1.1 第 4 条——不能只探测主机可达，
   必须真发 `POST /v1/messages` 并断言返回体有 `content`；
   404 时错误提示要带实际请求 URL
6. **密钥存储**：DPAPI 加密后存 `D:\Novel-OS-Desktop-Data\secrets\`
   （规格 25.1 允许的自用放宽）。前端只拿到「是否已配置」与尾 4 位
7. **CrewAI LLM 适配器**：把本项目的 `ModelProvider` 包装成 CrewAI 的
   `BaseLLM`，走 Phase 0 已验证的显式注入路径（规格 9.7 第 6 条）
8. **API 路由**：规格 26.1 的 12 个接口
9. **测试**：全部用 Fake Provider，不依赖真实 Key（规格 24.1）；
   含「未绑定必需槽位时功能被正确阻断而不是报错崩溃」（规格 24.3 第 12 项）

预期交付：`backend/models/`、`backend/providers/` 的真实适配器、
`backend/api/` 的模型管理路由、`docs\phase-2-report.md`。

### 需要注意的事项

Phase 2 会首次涉及真实网络调用。两点纪律：

- 所有自动化测试必须用 Fake Provider，不能依赖真实 API Key（规格 24.1）
- 连接测试功能本身要能被用户手动触发，但测试套件里只测 Fake 路径

按规格 30.1 第 12 条，**Phase 1 在此停止，等待明确确认后才进入 Phase 2**。
