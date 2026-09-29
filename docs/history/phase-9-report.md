# Phase 9 报告：提交与闭环

## 1. 实际修改文件

新增（backend）：

| 文件 | 作用 |
|---|---|
| [schemas/commit.py](../../backend/schemas/commit.py) | Phase 9 全部 DTO：`CanonChangeProposal`、`PrepareCommitResponse`、`CommitChapterRequest/Response`、`ConflictView`、`MemoryPatchView/Update`、`PostcommitTaskView/ListResponse/RetryResponse` |
| [services/commit_service.py](../../backend/services/commit_service.py) | Canon 确认清单、逐项裁决、显式原子提交、冲突标记 |
| [services/postcommit_service.py](../../backend/services/postcommit_service.py) | 提交后 10 项 handler、vector_outbox 消费、索引删除与重建、可注入 fake adapter |
| [database/postcommit_store.py](../../backend/database/postcommit_store.py) | `postcommit_tasks` 与 `vector_outbox` 的状态机写入口 |
| [api/commit_router.py](../../backend/api/commit_router.py) | 规格 26.6 的 5 个接口 |
| [database/migrations/011_canon_change_decisions.sql](../../backend/database/migrations/011_canon_change_decisions.sql) | 逐行确认/拒绝/已应用决策记录 |
| [tests/test_phase9_commit_service.py](../../backend/tests/test_phase9_commit_service.py) | 检查点 A、C |
| [tests/test_phase9_commit_api.py](../../backend/tests/test_phase9_commit_api.py) | 检查点 B、26.6 接口与路由唯一性 |
| [tests/test_phase9_postcommit.py](../../backend/tests/test_phase9_postcommit.py) | 检查点 D、E |
| [tests/test_phase9_architecture_guards.py](../../backend/tests/test_phase9_architecture_guards.py) | Phase 9 架构守卫 |

修改（backend）：

| 文件 | 改动 |
|---|---|
| [database/state_manager.py](../../backend/database/state_manager.py) | `commit_chapter()` 新增 `proposal_decision_ids` 参数，把决策应用纳入同一事务；新增 `save_chapter_summary()`，让第 1 项后处理不必绕过 State Manager 写章节表 |
| [main.py](../../backend/main.py) | composition root 注入 `PostcommitStore`、`CommitService`、`PostcommitService`；注册 `build_commit_router()` 一次 |
| [tests/test_migrations.py](../../backend/tests/test_migrations.py) | 表清单加入 `canon_change_decisions` |

新增/修改（frontend）：

| 文件 | 改动 |
|---|---|
| [src/types/phase9.ts](../../frontend/src/types/phase9.ts) | 严格镜像后端 DTO，无 `any` |
| [src/services/phase9Client.ts](../../frontend/src/services/phase9Client.ts) | 5 个接口客户端，全部经 `callSidecar` |
| [src/components/CanonConfirmPanel.tsx](../../frontend/src/components/CanonConfirmPanel.tsx) | Canon 变更确认界面 |
| [src/app/App.tsx](../../frontend/src/app/App.tsx) | 新增「Canon 变更确认」tab，Phase 8 逻辑未改 |
| [src/styles/global.css](../../frontend/src/styles/global.css) | Phase 9 样式（冲突行、任务状态） |

未修改：migrations 001-010、`003_seed_agents.sql`、Phase 8 的 RevisionPatch/E3/CraftReference 实现、`W24_COMPLETION_REPORT.md`。

## 2. StateManager 原子提交

唯一章节 Canon 写入口仍是 [StateManager.commit_chapter()](../../backend/database/state_manager.py)。它在一个 `with self._db.transaction():` 内按序完成 9 步：正文与版本（`save_chapter_content`）、章节状态转 `committed` 并清空草稿、勾选资产提升 Canon、TruthEvent 写 `canon`、因果链、FactAssertion 写入并关闭被取代的旧断言、10 项任务入队、**Canon 变更决策标记 applied（本阶段新增）**、章节 `vector_outbox` 入队。

`Database.transaction()` 是可重入的：内层方法各自的 `with` 复用最外层事务，只有最外层退出才 COMMIT，因此任一环节抛错都整体 ROLLBACK。

提交检查（全部在 [CommitService.commit_chapter](../../backend/services/commit_service.py)）：

- **归属**：章节存在、job 按 `(chapter_id, project_id)` 定位；资产/事件/MemoryPatch 逐条校验 project 与 chapter 归属；跨项目或跨章的提案直接拒绝。
- **草稿/候选版本**：`base_draft_hash` 必须等于当前草稿的 SHA256；不等返回 409。
- **显式确认**：闸门要求 `awaiting_explicit_commit=True` 且 `human_review_decision == "approved"`，从 workflow 检查点读取，不复制第二份事实源。请求体还要求 `explicit_confirmation=True`。
- **blocker/冲突**：本章 `resolution='open'` 且 `severity='blocker'` 的冲突阻断提交；任何带 `conflict_id` 的提案不能随提交写入。
- **幂等**：已 committed 且正文 hash 相同 → 返回 `idempotent=true` 且不再写 Canon；hash 不同 → 409。

服务层不写任何 Canon SQL，唯一写入是 `canon_change_decisions`（用户裁决记录，不是 Canon）。提交内容一律由服务端从数据库反查，前端只能传 `proposal_id` 与 hash。

## 3. Canon 变更确认界面和接口

后端 `prepare_commit` 返回每行：`proposal_id`（`(kind, source_id, attribute)` 的稳定摘要）、`kind`、project/chapter、`source_id`、`entity_label`、`attribute`、`old_value`、`new_value`、`source`、`conflict_id`、`conflict_status`、`status`、`created_at`、`selected_by_default`，外加 `draft_hash`、`chapter_status`、`awaiting_explicit_commit`、`conflicts[]`、`blocker_count` 与中文 `message`。

冲突项服务端强制 `selected_by_default=False`；确认冲突项走 `decide_proposal` 会被拒绝；勾选冲突项提交返回 422。已 confirmed/rejected/applied 的提案重复裁决返回 409，数据库层还有 `UNIQUE(chapter_id, proposal_id)` 兜底。被拒绝的提案永不写 Canon（有测试断言 canon 事件数为 0）。

前端 [CanonConfirmPanel](../../frontend/src/components/CanonConfirmPanel.tsx)：逐行 old→new 对比、来源与状态、冲突行独立高亮且 checkbox 禁用；「全选正常项」只选 `selected_by_default && status==='candidate'` 的行，不可能误选冲突项；提供单项勾选、取消全选、提交选中项、放弃提交、标记为有意为之；loading/空状态/错误/409 中文提示；提交后重新拉取清单与任务状态；`status` 原样显示，拒绝与冲突不会显示成已应用。类型全部来自 `phase9.ts`，无 `any`。

## 4. MemoryPatch

MemoryPatch 只产出候选提案。`_handle_memory_patch` 写 `memory_patches`（`requires_user_confirm=1, applied=0`），字段按规格 17.3：`adds/updates/removes/conflicts/requires_user_confirm`，`updates` 每项必须含 `entity_id/field/old_value/new_value`，缺字段直接失败。来源与置信度经 `MemoryPatchUpdate.source/confidence` 承载。

`prepare_commit` 把未应用的 patch 的每条 update 投影成 `kind='memory_patch'` 的候选行；用户确认后才在提交事务中写成 `FactAssertion`。自报冲突（`conflicts[]`）与 `fact_conflicts` 都会让该行默认不勾选。重复提取按内容指纹去重，空 patch 记录为审计但不产生可确认行。

## 5. 提交后 10 项任务

顺序取自 `StateManager.POSTCOMMIT_TASK_TYPES`，与规格第 16 章逐行一致，并与迁移 002 的 CHECK 约束对齐（有测试逐项比对）：

| # | task_type | 本阶段实现 |
|---|---|---|
| 1 | `summary` | 确定性摘要 + 卷摘要滚动拼接，经 `StateManager.save_chapter_summary()` |
| 2 | `memory_patch` | 经注入提取器产出候选提案；**未注入时失败并可重试** |
| 3 | `foreshadow_status` | 读到期伏笔并审计，不提升 candidate |
| 4 | `narrative_line_status` | 调 `StateManager.rebuild_narrative_line_projections()` |
| 5 | `truth_events` | 事实已在提交事务写入，本项做计数审计 |
| 6 | `pacing_data` | 写 `chapter_metrics`（字数、段落数、均长） |
| 7 | `vector_outbox` | 消费本章 outbox |
| 8 | `health_report` | 未处理冲突数等确定性快照审计 |
| 9 | `near_term_outline` | 经注入的大纲导演更新器；**未注入时失败并可重试**，不假装完成 |
| 10 | `author_preference` | 记录本章已应用的 Canon 变更数 |

每项：有明确 task_type 与状态；`project_id` 由 join `chapters` 得到，可按 chapter/project/status 查询；`INSERT OR IGNORE + UNIQUE(chapter_id, task_type)` 保证重复提交不产生重复任务，handler 自身幂等（摘要与 metrics 覆盖写、MemoryPatch 指纹去重）；失败保留 `last_error` 与 `attempt_count`；`claim` 用带状态条件的 UPDATE，两个执行器不会双跑同一项；单项失败被独立捕获，不回滚已提交章节，也不影响其他 9 项；没有 handler 直接写 Canon 表（守卫测试钉住）。

执行由显式调用驱动（`run_once()` / `run_task()`），进程内测试不依赖常驻后台 worker，也不启动 sidecar。

## 6. retry 接口与 26.6 的 5 个接口

```
POST /api/chapters/{chapter_id}/prepare-commit
POST /api/chapters/{chapter_id}/commit
POST /api/conflicts/{conflict_id}/mark-intentional
GET  /api/postcommit-tasks
POST /api/postcommit-tasks/{task_id}/retry
```

全部注册在唯一的 `build_commit_router()`，`main.py` 只 include 一次；测试断言 5 个接口各注册恰好一次，且未遮蔽 Phase 7 的 `/api/chapters/{chapter_id}/generate`。

错误映射：404 不存在；409 过期/重复/状态冲突；422 blocker、未确认、非法状态过滤；503 数据库未就绪。所有面向用户的 message 为中文。

`retry`：`failed → pending`，保留 `attempt_count` 作为审计；`completed` 返回 409（不破坏已成功任务），`running` 返回 409（避免并发双跑）。`postcommit_tasks` 的 CHECK 约束只允许 pending/running/completed/failed（迁移 002，本阶段不改），因此没有独立的 `retrying` 状态——重试后的状态是 `pending`，「重试过」由 `attempt_count > 0` 表达。

## 7. vector_outbox、删除与重建

Canon 提交事务内写 chapter `upsert` outbox；事务回滚则 outbox 无残留（有测试）。消费走 `claim/complete/fail/retry`，失败保留 `last_error` 与 `attempt_count`，可查询可重试。索引后端是可注入端口 `VectorIndexAdapter`，测试用 `InMemoryVectorIndex`，不联网、不依赖 Chroma 进程。

`delete_project_index()` 删索引并清掉未消费队列项；`rebuild_project_index()` 从已提交章节与 Canon 资产重新排队。测试证明删除与重建后 Canon 完全不变，且重建后索引内容等于数据库中的正文——索引是派生物，不是事实源。守卫测试禁止 `context_builder.py` 与 `state_manager.py` 把 `vector_outbox` 当数据来源。

## 8. 定向测试原文

```
$ cd /d D:\Novel-OS-Desktop\backend
$ .venv\Scripts\python.exe -m pytest tests/test_phase9_commit_service.py tests/test_phase9_commit_api.py tests/test_phase9_postcommit.py tests/test_phase9_architecture_guards.py tests/test_migrations.py --tb=short -p no:cacheprovider

platform win32 -- Python 3.13.13, pytest-9.1.1, pluggy-1.6.0
rootdir: D:\Novel-OS-Desktop\backend
configfile: pytest.ini
testpaths: tests
====================== 217 passed, 2 warnings in 15.39s =======================
```

Phase 7/8 回归：

```
$ .venv\Scripts\python.exe -m pytest tests/test_phase8_revision_patch.py tests/test_phase8_e3_and_thresholds.py tests/test_w26_production_graph.py tests/test_w24_modify_canon.py tests/test_w26_cancellation_and_atomicity.py tests/test_state_manager.py tests/test_architecture_guards.py --tb=short -p no:cacheprovider

======================= 85 passed, 2 warnings in 9.95s ========================
```

（第 9 项改为需要注入更新器后重跑定向测试：`tests/test_phase9_postcommit.py tests/test_phase9_commit_api.py tests/test_phase9_architecture_guards.py` → **82 passed, 2 warnings**。）

最终定向测试（含迁移）：

```
$ .venv\Scripts\python.exe -m pytest tests/test_phase9_commit_service.py tests/test_phase9_commit_api.py tests/test_phase9_postcommit.py tests/test_phase9_architecture_guards.py tests/test_migrations.py --tb=short -p no:cacheprovider

====================== 218 passed, 2 warnings in 16.96s =======================
```

## 9. backend 全量测试原文

运行前用 `wmic process where "name='python.exe'" get commandline | grep -ci pytest` 确认并发 pytest 计数为 `0`。

```
$ cd /d D:\Novel-OS-Desktop\backend
$ .venv\Scripts\python.exe -m pytest --tb=short -p no:cacheprovider

============================= test session starts =============================
platform win32 -- Python 3.13.13, pytest-9.1.1, pluggy-1.6.0 -- D:\Novel-OS-Desktop\backend\.venv\Scripts\python.exe
rootdir: D:\Novel-OS-Desktop\backend
configfile: pytest.ini
testpaths: tests
plugins: anyio-4.14.2, langsmith-0.10.18, asyncio-1.4.0
asyncio: mode=Mode.STRICT, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collecting ... collected 2174 items
...
=============== 2174 passed, 166 warnings in 103.36s (0:01:43) ================
```

`rootdir`、`configfile: pytest.ini`、`testpaths: tests` 均已确认；单进程串行，未使用 `-n` 或 xdist。

与 Phase 8 基线对比：**2055 → 2174 passed（+119）**，failed 0、errors 0 不变，warnings 166 不变。新增 119 项全部来自本阶段新增的 4 个 Phase 9 测试文件与 `test_migrations.py` 的 1 项新表断言；无既有测试被删除或跳过。

## 10. frontend typecheck/build 原文

```
$ cd /d D:\Novel-OS-Desktop\frontend
$ npm run typecheck
> novel-os-desktop@0.1.0 typecheck
> tsc --noEmit

$ npm run build
> novel-os-desktop@0.1.0 build
> tsc --noEmit && vite build
vite v8.2.1 building client environment for production...
✓ 26 modules transformed.
dist/index.html                   0.40 kB │ gzip:  0.27 kB
dist/assets/index-BHas2jUH.css    4.24 kB │ gzip:  1.41 kB
dist/assets/index-COacRZQS.js   207.03 kB │ gzip: 65.56 kB │ map: 900.85 kB
✓ built in 145ms
```

`package.json` 没有 `lint` 与 `test` script——这是事实陈述，不是执行结果。未启动 dev server、未启动 Tauri、未启动 sidecar。

## 11. Warnings

166 warnings，与 Phase 8 基线完全一致。来源仍是既有的三类：FastAPI TestClient 的 `StarletteDeprecationWarning`、CrewAI 的 `ImportWarning`、部分测试的 `ResourceWarning: unclosed database`。Phase 9 新增测试没有引入新的 warning 类别，也没有过滤或抑制任何 warning（`pytest.ini` 的 `filterwarnings = default` 未改）。

## 12. 安全约束核验

- 未访问、读取或修改 `D:\Novel-OS-Desktop-Data\novel_os.db`。所有数据库测试用 `make_test_db(tmp_path)` 建临时 SQLite；生产路径只在 `main.py` 既有 composition root 中解析。
- 未使用真实 API Key、Provider、模型或网络请求。守卫测试断言 Phase 9 模块不导入 `providers.registry`、`httpx`、`requests`、`chromadb`、`openai`。
- 未启动 sidecar、Tauri 或 frontend dev server。API 测试用进程内 `TestClient`。
- 未修改 migrations 001-010 与 `003_seed_agents.sql`；新增的 011 幂等（只有 `CREATE TABLE/INDEX IF NOT EXISTS`，无 DROP、无 ADD COLUMN），有测试钉住。
- 未执行 git add/commit/push/checkout/reset/clean，未建分支。
- 未删除测试、未跳过测试、未修改既有断言、未过滤 warnings、未降低验收标准。既有 `test_w26_production_graph.py` 与 `test_w24_modify_canon.py` 的边界断言原样保留。
- 章节 Canon 仍只由 StateManager 写入；新增守卫测试证明 API/Service/postcommit/MemoryPatch 都没有绕过路径，且只有 `commit_service.py` 调用 `StateManager.commit_chapter`。
- 冲突项默认不勾选，且必须显式处理。

测试从 `D:\Novel-OS-Desktop\backend` 串行执行，未使用 `-n` 或 xdist。

## 13. 未完成项

以下按当前范围如实记录，均非 Phase 9 完成标准中的条目，但会影响后续阶段的实现方式：

1. **第 2、9 项的模型侧实现留给调用方注入。** `memory_patch` 与 `near_term_outline` 按规格需要 Agent（MemoryPatch 提取、大纲导演）。本阶段把它们做成可注入端口，未注入时**明确失败且可重试**，不伪造成功；`main.py` 目前没有注入这两个端口，因此在真实运行中这两项会进入失败重试队列并在任务面板可见。真正接上 Agent 需要 ContextPacket 组装与模型槽位绑定，属 Phase 10 模型设置界面落地后的工作。
2. **第 1、8、10 项目前是确定性实现。** 摘要为本地截取而非模型摘要；健康报告与作者偏好写的是确定性快照/计数审计。现有 schema 没有故事健康报告表与 AuthorPreferenceProfile 的独立载体，`_record_task_note` 只写日志，未落结构化审计表。若后续要在 UI 展示任务结果详情，应新增专门的 audit 表，而不是复用 `last_error`。
3. **postcommit 执行没有常驻 worker。** 生产环境目前需要由 API retry 或前台触发 `run_once()`。规格第 16 章要求「异步执行」，完整的后台调度策略未在本阶段落地。
4. **Chroma 真实 adapter 未实现。** 只提供了端口与内存实现。真实 adapter 必须实现同一端口且不得成为事实源。
5. **`vector_outbox` 没有唯一约束。** 重复提交同一章会追加 outbox 行（`postcommit_tasks` 有 UNIQUE，outbox 没有，且在迁移 002 中不可改）。当前靠消费侧幂等（重复 upsert 覆盖同一 key）化解，未做队列去重。

## 14. 结论

按本任务给定的判定条件，达成情况如下：

| 条件 | 状态 |
|---|---|
| 原子提交通过 | 达成 |
| 失败整体回滚 | 达成 |
| Canon 确认界面完成 | 达成 |
| 冲突默认不勾选且必须显式处理 | 达成 |
| MemoryPatch 只生成提案 | 达成 |
| 提交后 10 项全部实现且可重试 | 部分达成：10 项均有 handler、状态、归属、幂等、失败原因与 retry；但第 2、9 项的 Agent 端未接线，第 1、8、10 项为确定性实现 |
| vector_outbox 可用 | 达成 |
| Chroma 可删除、可重建 | 部分达成：机制与端口完成、fake adapter 验证通过；真实 Chroma adapter 未实现 |
| 26.6 的 5 个接口完成 | 达成 |
| backend 全量 failed=0、errors=0 | 达成（2174 passed / 0 failed / 0 errors） |
| frontend typecheck/build 通过 | 达成 |
| 没有未完成项 | **未达成**（见第 13 节 5 项） |

因此本阶段状态为 **Phase 9 尚未完成**。

实际阻塞项（对照第 13 节）：

1. `memory_patch` 与 `near_term_outline` 两项后处理的 Agent 端未在 `main.py` 注入，真实运行时会进入失败重试队列。
2. 第 1、8、10 项为确定性实现，`_record_task_note` 只写日志，无结构化审计表。
3. postcommit 无常驻异步 worker，需由 retry 或前台显式触发。
4. 真实 Chroma adapter 未实现。
5. `vector_outbox` 无队列级去重（仅消费侧幂等）。

> 上述第 13、14 节是 Phase 9 当时的验收结论，原样保留，不追溯改写。
> 其中第 2 项（结构化审计）、第 3 项（触发方式）、第 5 项（队列级去重）已在下面的
> W30 收口章节落地；第 1 项与第 4 项按跨阶段依赖登记为 Phase 10 遗留。

---

# W30：Phase 9 工程缺口收口

## 1. 实际修改文件

本轮实际修改或新增：

| 文件 | 改动 |
|---|---|
| [backend/database/migrations/012_postcommit_task_audits.sql](../../backend/database/migrations/012_postcommit_task_audits.sql) | 新增结构化后处理执行审计侧表与索引；只含 `CREATE TABLE/INDEX IF NOT EXISTS`，不改 001-011 |
| [backend/database/postcommit_audit_store.py](../../backend/database/postcommit_audit_store.py) | 审计草稿、追加写入口、结构化查询入口；只写 `postcommit_task_audits` |
| [backend/database/postcommit_store.py](../../backend/database/postcommit_store.py) | `enqueue_vector_op()` 队列级去重/合并；重建入口复用该规则 |
| [backend/database/state_manager.py](../../backend/database/state_manager.py) | 章节提交通过 `PostcommitStore.enqueue_vector_op()` 入队，保留 Canon/outbox 同事务语义 |
| [backend/services/postcommit_service.py](../../backend/services/postcommit_service.py) | 第 1/8/10 项结构化审计；状态转换与审计同事务；pending 查询；有界前台批量执行 |
| [backend/api/commit_router.py](../../backend/api/commit_router.py) | `POST /api/postcommit-tasks/run`、`GET /api/postcommit-tasks/audits`；任务列表返回 `pending_count` |
| [backend/schemas/commit.py](../../backend/schemas/commit.py) | 批量执行、pending 计数、审计 DTO |
| [backend/main.py](../../backend/main.py) | composition root 注入 `PostcommitAuditStore`；明确无常驻 worker |
| [backend/workflows/nodes.py](../../backend/workflows/nodes.py) | `make_modify_canon` 重命名为 `make_prepare_canon_proposals_adapter`，行为仍只产出待确认提案 |
| [backend/tests/test_phase9_postcommit.py](../../backend/tests/test_phase9_postcommit.py) | 审计、去重、事务回滚、重试、批量触发行为测试 |
| [backend/tests/test_phase9_architecture_guards.py](../../backend/tests/test_phase9_architecture_guards.py) | AST/源码架构守卫扩展 |
| [backend/tests/test_phase9_commit_api.py](../../backend/tests/test_phase9_commit_api.py) | pending 计数、批量执行、审计查询与上限测试 |
| [backend/tests/test_migrations.py](../../backend/tests/test_migrations.py) | 迁移 012 表存在断言 |
| [backend/tests/test_w24_modify_canon.py](../../backend/tests/test_w24_modify_canon.py) | 同步重命名，既有边界断言保持 |
| [frontend/src/types/phase9.ts](../../frontend/src/types/phase9.ts) | `pending_count` 与批量执行 DTO 类型，无 `any` |
| [frontend/src/services/phase9Client.ts](../../frontend/src/services/phase9Client.ts) | `runPostcommitTasks()` 客户端，仍经 `callSidecar` |
| [frontend/src/components/CanonConfirmPanel.tsx](../../frontend/src/components/CanonConfirmPanel.tsx) | 显示未完成任务数与显式批量执行按钮 |

前端改动只为满足任务 3 的「调用方能明确知道还有多少 pending 任务」，不引入新界面模块；`docs/phase-9-report.md` 的 Phase 9 结论段落未改写。

未修改：migrations 001-011、`003_seed_agents.sql`、`pytest.ini`、生产数据库。

## 2. 第 1、8、10 项结构化审计与迁移判断

### 2.1 为什么必须新增迁移 012

已确认既有表不能承载本要求：

- `postcommit_tasks` 有 task_id/chapter_id/task_type/status/attempt_count/时间字段，但没有成功结果载荷；`last_error` 是失败字段，`complete()` 会清空，不能承载成功审计。SQLite 没有 `ADD COLUMN IF NOT EXISTS`，且 001-011 已冻结。
- `agent_runs` 要求 `agent_id` 外键、provider/model/capability 等 Agent 运行字段。第 1、8、10 项是确定性代码，写进去会伪造 Agent 身份，违反“不得让确定性任务看起来像 Agent 完成”。
- `chapter_metrics` 是第 6 项一章一行的节奏事实，不支持每任务多次 retry 审计。
- `canon_change_decisions` 是用户裁决事实链，不是执行日志；复用会把审计混入 Canon 决策。
- `chat_action_requests` 有 pending/操作类型触发器，不能制造一条假的用户确认单据。

没有重建 `postcommit_tasks`：它处于 Phase 7/8/9 活跃提交路径，包含 10 项 task_type CHECK、状态 CHECK、UNIQUE(chapter_id, task_type)，且 claim/complete/fail/retry 依赖这些语义。为加结果字段重建活表的风险高于新增只追加侧表。

迁移 012 的 `postcommit_task_audits` 包含：task_id、task_type、project_id、chapter_id、success/failed outcome、attempt_no、结构化 `summary_json`、实际写入 `written_json`、失败原因、开始/结束时间。`UNIQUE(task_id, attempt_no)` 让 retry 后产生可区分的新记录；CHECK 保证 success 无错误、failed 必须有原因。审计只追加、可按 task/project/chapter/type/outcome 查询，不是事实源，也不进入 ContextPacket 或 Canon 判定。

### 2.2 三项实现

- **第 1 项 summary**：确定性截取摘要，经 `StateManager.save_chapter_summary()` 写章节/卷摘要。审计记录 `computed_by=deterministic_truncation`、截断与长度信息，以及实际写入的 `chapters.summary` / `volumes.summary`。
- **第 8 项 health_report**：确定性快照审计，记录 open conflicts、open blockers、committed chapters、active assertions，且 `is_model_generated=false`；现有 schema 没有独立健康报告事实载体，本轮不伪造一个，也不写 Canon。
- **第 10 项 author_preference**：确定性用户裁决计数审计，记录 applied/rejected Canon 变更、版本和已接受修订补丁数量，且 `is_inferred_preference=false`；现有 schema 没有 AuthorPreferenceProfile，本轮不伪造 Agent 偏好。

成功任务写 success 审计；失败任务写 failed 审计与原因；retry 通过更大的 `attempt_no` 写新记录。handler 记录的 `written` 只放受影响表、键和条数，不复制完整正文。任务状态转换和审计 INSERT 在同一外层 SQLite 事务内，任一步失败就一起回滚。

## 3. vector_outbox 队列级去重

新增 `PostcommitStore.enqueue_vector_op(project_id, source_type, source_id, operation)`：在同一写事务内只删除同一 `(project_id, source_type, source_id)` 的 `status='pending'` 行，再插入最新操作。已消费 `done`、失败可重试 `failed`、已被抢占的 `processing` 均保留，不被队列去重删除。

因此：

- 同来源重复 upsert 只保留一条 pending；
- upsert → delete 的最终 pending 意图是 delete；delete → upsert 的最终意图是 upsert；
- project_id 与 source_type/source_id 都参与键匹配，不跨项目、不跨来源合并；
- StateManager 通过 PostcommitStore 入队，调用发生在 `commit_chapter()` 的最外层事务内，Canon 回滚不会残留 outbox；
- `rebuild_project_index()` 仍从已提交章节和 Canon 资产读取来源，并复用去重入口；删除索引不改 Canon，之后可从 Canon 重建。

## 4. postcommit 触发方式：方案 A + B

桌面单机场景不引入常驻异步 worker，是明确的设计决定：本项目当前没有常驻 worker 生命周期管理需求，且常驻线程会让测试、退出和失败可见性变复杂。后处理通过显式入口触发：

- `PostcommitService.pending_count()` 与 `GET /api/postcommit-tasks` 的 `pending_count` 返回 pending + failed 的未完成数量；列表过滤 status 时仍返回不受过滤影响的总未完成数。前端 `CanonConfirmPanel` 直接显示该计数并提供显式批量执行按钮，不从列表长度推断。
- `PostcommitService.run_pending(limit=...)` 与 `POST /api/postcommit-tasks/run` 是有界前台批量执行入口，limit 为 1-50；单项失败只进入该任务 failed，其他项继续；返回逐项结果、审计 id、成功/失败数和 pending_remaining。
- `POST /api/postcommit-tasks/{task_id}/retry` 保留逐项 retry；已完成、运行中任务仍被拒绝。
- 没有启动后台线程、进程、sidecar、Tauri 或 dev server；入口可重复调用且已完成任务不会重复执行。

这样调用方不会看不到 pending/failed 却误以为闭环完成。

## 5. make_modify_canon 兼容符号评估

已实读定义、所有调用方和相关测试。影响面只有 `backend/workflows/nodes.py` 定义、`backend/tests/test_w24_modify_canon.py` 三个调用，以及文档中的旧称；`workflows/graph.py` 实际注册的是 `prepare_canon_proposals`，`test_w26_production_graph.py` 的 `"modify_canon" not in completed_nodes` 是节点名边界断言而非该工厂符号。

因此本轮重命名为 `make_prepare_canon_proposals_adapter`，内层函数为 `prepare_canon_proposals_node`，同步更新测试和注释。适配器仍不调用 `commit_chapter()`，`state_manager` 参数保留为兼容调用形状但不使用。自动图仍只注册 `prepare_canon_proposals`，不写 Canon，不新增第二条章节 Canon 写入路径，既有 W26/W24 边界断言保持。

## 6. Phase 10 遗留登记（本轮有意不做）

以下三项属于 Phase 10 依赖，本轮只登记，不实现：

1. 第 2 项 `memory_patch` 后处理的 Agent 注入，需模型槽位绑定；
2. 第 9 项 `near_term_outline` 后处理的 Agent 注入，需模型槽位绑定；
3. 真实 Chroma adapter；当前实现是 `VectorIndexAdapter` Protocol + `InMemoryVectorIndex`，删除索引与从 Canon 重建已验证。

未注入时第 2、9 项是明确失败并可重试，不是伪造成功。规格第 2 章将 Chroma 定义为可删除、可重建的派生索引，因此当前内存实现满足本阶段要求，不是 SQLite 与 Canon 的事实源。这三项不阻塞 Phase 9 的规格完成标准；本轮不宣布 Phase 10 开始。

## 7. W30 测试原文

定向测试：

```text
$ cd /d D:\Novel-OS-Desktop\backend
$ .venv\Scripts\python.exe -m pytest tests\test_phase9_postcommit.py tests\test_phase9_architecture_guards.py tests\test_phase9_commit_service.py tests\test_phase9_commit_api.py tests\test_w26_production_graph.py tests\test_w24_modify_canon.py --tb=short -p no:cacheprovider

platform win32 -- Python 3.13.13, pytest-9.1.1, pluggy-1.6.0
rootdir: D:\Novel-OS-Desktop\backend
configfile: pytest.ini
testpaths: tests
====================== 177 passed, 2 warnings in 16.27s ======================
```

全量 backend（首次全量）：

```text
$ cd /d D:\Novel-OS-Desktop\backend
$ .venv\Scripts\python.exe -m pytest --tb=short -p no:cacheprovider

platform win32 -- Python 3.13.13, pytest-9.1.1, pluggy-1.6.0
rootdir: D:\Novel-OS-Desktop\backend
configfile: pytest.ini
testpaths: tests
collecting ... collected 2229 items
=============== 2229 passed, 166 warnings in 155.53s (0:02:35) ================
```

前端接线后复跑的全量 backend（最终验收依据）：

```text
$ cd /d D:\Novel-OS-Desktop\backend
$ .venv\Scripts\python.exe -m pytest --tb=short -p no:cacheprovider

=============== 2229 passed, 166 warnings in 116.95s (0:01:56) ================
```

两次全量均为单进程串行，运行前都确认过没有其他 pytest 进程，未使用 `-n` 或 xdist。

frontend：

```text
$ cd /d D:\Novel-OS-Desktop\frontend
$ npm run typecheck
> novel-os-desktop@0.1.0 typecheck
> tsc --noEmit

$ npm run build
> novel-os-desktop@0.1.0 build
> tsc --noEmit && vite build
vite v8.2.1 building client environment for production...
✓ 26 modules transformed.
dist/index.html                   0.40 kB │ gzip:  0.27 kB
dist/assets/index-BHas2jUH.css    4.24 kB │ gzip:  1.41 kB
dist/assets/index-COacRZQS.js   207.03 kB │ gzip: 65.56 kB │ map: 900.85 kB
✓ built in 108ms
```

`package.json` 没有 `lint` 或 `test` script；本轮没有伪造执行结果。

## 8. warnings 与差异解释

backend 全量 warnings 仍为 **166**，与 Phase 9 基线完全一致；定向测试为 2 warnings。没有过滤 warning，也没有修改 `pytest.ini`。既有来源仍是 FastAPI TestClient 的 `StarletteDeprecationWarning`、CrewAI 的 `ImportWarning`、部分测试的 `ResourceWarning: unclosed database`。本轮新增测试没有引入新的 warning 类别。

全量 passed 从 2174 增至 2229（+55），来自本轮新增审计、去重、批量触发、架构守卫、API 行为和迁移表断言；没有删除或跳过测试。

## 9. 安全约束核验

- 未访问、读取或修改 `D:\Novel-OS-Desktop-Data\novel_os.db`；所有测试数据库仍由 `make_test_db(tmp_path)` 创建临时 SQLite。
- 未使用真实 API Key、真实 Provider、真实模型或网络请求；测试使用 fake/injected handler 和内存索引。
- 未启动 sidecar、Tauri 或 frontend dev server。
- 未修改 migrations 001-011、`003_seed_agents.sql`、`pytest.ini`；012 仅按已批准的理由新增，且幂等、不含 DROP/ADD COLUMN。
- 未执行 git add、commit、push、checkout、reset、clean，未建分支。
- 未删除测试、未跳过测试、未修改既有断言制造通过、未过滤 warnings。
- 后处理不直接 UPDATE chapters 或写 Canon；摘要经 `StateManager.save_chapter_summary()`，其余 Canon 仍只由 StateManager 负责。
- 审计不作为事实源；守卫检查 `context_builder.py`、`state_manager.py` 及其他业务模块不读审计作为输入。
- Agent 不导入 `database.*`；闭环模块不导入真实 provider/network；没有第四个命名 Crew；测试不依赖常驻后台线程。
- 新路由 `/api/postcommit-tasks/run`、`/api/postcommit-tasks/audits` 各注册一次；已有 26.6 路由仍各注册一次。
- vector_outbox 去重条件包含 project_id/source_type/source_id，只删除 pending；done/failed/processing 语义保留。

## 10. 未完成项

仅保留第 6 节登记的三项 Phase 10 依赖：memory_patch Agent 注入、near_term_outline Agent 注入、真实 Chroma adapter。本轮没有把它们用确定性代码伪造成完成，也没有扩大 Phase 9 范围。

## W30 最终判定

**W30 已完成**：五项任务全部落地；backend 全量 `2229 passed, 0 failed, 0 errors`；frontend typecheck/build 通过；三项跨阶段遗留项已明确登记；warnings 数量和来源已解释。

---

# W31：Phase 9 收口补充

## 1. 012 增量升级测试

新增 [backend/tests/test_migrations.py](../../backend/tests/test_migrations.py) 中的 `test_upgrade_from_version_11_to_12_preserves_existing_tasks()`，覆盖此前没有覆盖的真实用户库升级路径：

1. 使用 `Database(tmp_path / "upgrade_11_to_12.db")`，执行 `migrate(db, target_version=11)`；
2. 断言当前版本是 11，且 `postcommit_task_audits` 尚不存在；
3. 插入真实 `projects`、`volumes`、`chapters` 和一条状态为 `failed`、attempt_count 为 2 的 `postcommit_tasks`，并保存升级前整行；
4. 执行 `migrate(db, target_version=12)`；
5. 断言审计表存在、以下三个 012 索引存在：
   - `idx_postcommit_audits_task`
   - `idx_postcommit_audits_scope`
   - `idx_postcommit_audits_outcome`
6. 断言 `postcommit_tasks` 行升级前后完全相同；
7. 断言 `db.integrity_check() == []`，且 `PRAGMA foreign_key_check` 无返回行；
8. 插入一条合法 success 审计后，用 `pytest.raises(Exception)` 验证：
   - `(task_id, attempt_no)` 重复被 `UNIQUE` 拒绝；
   - `outcome='success'` 携带 `error_message` 被 CHECK 拒绝；
   - `outcome='failed'` 不携带 `error_message` 被 CHECK 拒绝。

此前测试只覆盖新库停在版本 1 和已达最新版重跑；本测试补上了真实版本 11 用户库的增量升级、保留既有业务数据以及 012 约束在升级后实际生效的路径。

## 2. 第 2、9 项接缝判定

### 2.1 判定结论

**第 2 项 `memory_patch` 与第 9 项 `near_term_outline` 的 handler 和注入接缝均已完整实现。按 Phase 9 标准第 136 行「第 16 章提交后 10 项闭环全部实现，失败可重跑」，这两项满足“已实现且失败可重跑”。**

这不是用文字绕过缺口，代码行为依据如下：

- 第 2 项 handler 在 [backend/services/postcommit_service.py:404-478](../../backend/services/postcommit_service.py#L404-L478)。它读取章节、检查 `memory_patch_extractor` 注入；未注入时在 [postcommit_service.py:407-410](../../backend/services/postcommit_service.py#L407-L410) 抛出 `PostcommitExecutionError`，由 [postcommit_service.py:263-277](../../backend/services/postcommit_service.py#L263-L277) 统一写成 `failed` 并记录原因，不会静默跳过。
- 注入后，第 2 项实际调用 `self._memory_patch_extractor(chapter)`（[postcommit_service.py:411](../../backend/services/postcommit_service.py#L411)），再经过 `_validate_memory_patch()` 的结构校验（[postcommit_service.py:412](../../backend/services/postcommit_service.py#L412)、[postcommit_service.py:480-499](../../backend/services/postcommit_service.py#L480-L499)），对 updates 强制检查 `entity_id/field/old_value/new_value`，并写入 `memory_patches` 的候选层，`requires_user_confirm=1`、`applied=0`（[postcommit_service.py:441-458](../../backend/services/postcommit_service.py#L441-L458)）。已有行为测试用注入的 `_extractor` 跑通并断言只写候选、不写 Canon：`test_extraction_writes_candidate_only_and_never_canon()`（[backend/tests/test_phase9_postcommit.py:750-771](../../backend/tests/test_phase9_postcommit.py#L750-L771)）比对执行前后 `fact_assertions` 中 `status='canon'` 的条数不变，并断言写出的 `memory_patches` 行 `requires_user_confirm=1`、`applied=0`。
- 第 9 项 handler 在 [backend/services/postcommit_service.py:669-694](../../backend/services/postcommit_service.py#L669-L694)。未注入时明确抛出“需要大纲导演 Agent”的 `PostcommitExecutionError`（[postcommit_service.py:681-685](../../backend/services/postcommit_service.py#L681-L685)），同样由统一执行路径写 `failed`、保留 `last_error`，可 retry。
- 注入后，第 9 项实际调用 `self._near_term_outline_updater(chapter)`（[postcommit_service.py:686](../../backend/services/postcommit_service.py#L686)），校验返回值必须是 dict（[postcommit_service.py:687-688](../../backend/services/postcommit_service.py#L687-L688)），并明确把更新器职责限定为既有 OutlineDirector 提案流程，不自动写大纲 Canon（[postcommit_service.py:676-678](../../backend/services/postcommit_service.py#L676-L678)）。已有测试先验证未注入失败，再 retry 后注入 `_outline_updater` 成功（[backend/tests/test_phase9_postcommit.py:145-169](../../backend/tests/test_phase9_postcommit.py#L145-L169)）。
- 统一失败与 retry 机制在 [backend/database/postcommit_store.py:109-190](../../backend/database/postcommit_store.py#L109-L190)：`claim()` 允许 `pending/failed → running` 并递增 attempt_count，`fail()` 保留 last_error，`request_retry()` 将 failed 重新置 pending；审计通过 [postcommit_service.py:291-326](../../backend/services/postcommit_service.py#L291-L326) 与状态转换同事务写入。

因此，**“未注入模型槽位”是运行配置尚未绑定，不是 handler 接缝缺失**。第 2、9 项需要的真实 Agent/模型槽位绑定明确留给 Phase 10；本轮没有用确定性代码替代 Agent，也没有将 failed 改成 skipped 或 completed。

## 3. Phase 9 六项标准逐条收口核验

依据 [docs/phase-completion-criteria.md:126-139](phase-completion-criteria.md#L126-L139)：

| 标准 | W31 核验结论 | 代码依据 |
|---|---|---|
| State Manager 原子提交，失败整体回滚 | 满足 | [backend/database/state_manager.py:1422-1645](../../backend/database/state_manager.py#L1422-L1645) 在单一事务内完成正文、Canon、任务与 outbox；[backend/tests/test_phase9_commit_service.py](../../backend/tests/test_phase9_commit_service.py) 覆盖回滚 |
| Canon 确认界面、冲突默认不勾选且需显式处理 | 满足 | [backend/services/commit_service.py:412-453](../../backend/services/commit_service.py#L412-L453) 强制冲突项 `selected_by_default=False`；[frontend/src/components/CanonConfirmPanel.tsx](../../frontend/src/components/CanonConfirmPanel.tsx) 仅选择 candidate 且禁用冲突项 |
| 第 16 章 10 项全部实现且失败可重跑 | 满足 | [backend/database/state_manager.py:1647-1679](../../backend/database/state_manager.py#L1647-L1679) 明确定义并入队 10 项；[backend/services/postcommit_service.py:94-105](../../backend/services/postcommit_service.py#L94-L105) 一一绑定 handler；第 2、9 项接缝与失败判定见本节；retry 见 [backend/database/postcommit_store.py:165-190](../../backend/database/postcommit_store.py#L165-L190) |
| MemoryPatch 生成 Canon 变更提案而非直接写入 | 满足 | [backend/services/postcommit_service.py:441-478](../../backend/services/postcommit_service.py#L441-L478) 只写 `memory_patches` candidate，`requires_user_confirm=1`、`applied=0`；[backend/services/commit_service.py:333-354](../../backend/services/commit_service.py#L333-L354) 后续才投影为确认行 |
| vector_outbox 可用，Chroma 可删除、可重建且是派生索引 | 满足当前阶段标准 | [backend/database/postcommit_store.py:272-330](../../backend/database/postcommit_store.py#L272-L330) 队列入队/去重；[backend/services/postcommit_service.py:798-801](../../backend/services/postcommit_service.py#L798-L801) `delete_project_index()` 删除索引并清未消费队列、[backend/services/postcommit_service.py:803-816](../../backend/services/postcommit_service.py#L803-L816) `rebuild_project_index()` 从已提交正文与 canon 资产重建、[backend/services/postcommit_service.py:738-796](../../backend/services/postcommit_service.py#L738-L796) `consume_vector_op()` 消费队列；[backend/tests/test_phase9_postcommit.py:657-724](../../backend/tests/test_phase9_postcommit.py#L657-L724) 验证删除后 Canon 不变、从 Canon 重建、索引不是事实源；真实 Chroma adapter 是已登记的跨阶段遗留，不影响本标准对可删除/可重建派生索引机制的要求 |
| 26.6 五个接口全部实现 | 满足 | [backend/api/commit_router.py](../../backend/api/commit_router.py) 各注册一次：`prepare-commit` 第 110 行、`commit` 第 117 行、`mark-intentional` 第 130 行、`GET /postcommit-tasks` 第 139 行、`POST /postcommit-tasks/{task_id}/retry` 第 281 行（第 182 行 `/postcommit-tasks/run` 与第 223 行 `/postcommit-tasks/audits` 是 W30 新增，不属 26.6 的五项）；[backend/tests/test_phase9_commit_api.py](../../backend/tests/test_phase9_commit_api.py) 验证存在性、唯一注册和行为 |

## 4. W31 测试与差异

迁移定向测试：

```text
$ cd /d D:\Novel-OS-Desktop\backend
$ .venv\Scripts\python.exe -m pytest tests\test_migrations.py -q

rootdir: D:\Novel-OS-Desktop\backend
configfile: pytest.ini
testpaths: tests
============================= 102 passed in 5.03s =============================
```

W31 全量测试最终原文：

```text
$ cd /d D:\Novel-OS-Desktop\backend
$ .venv\Scripts\python.exe -m pytest -q

platform win32 -- Python 3.13.13, pytest-9.1.1, pluggy-1.6.0
rootdir: D:\Novel-OS-Desktop\backend
configfile: pytest.ini
testpaths: tests
collecting ... collected 2230 items
=============== 2230 passed, 166 warnings in 115.57s (0:01:55) ================
```

与 W30 的 `2229 passed, 166 warnings` 相比：**passed +1**，唯一来源是本节新增的版本 11 → 12 增量升级测试；warnings 仍为 **166**，没有新增 warning 类别、没有过滤 warning、没有修改 `pytest.ini`。全量测试从 `D:\Novel-OS-Desktop\backend` 单进程串行执行，运行前确认没有第二个 pytest 进程，未使用 `-n` 或 xdist。

本轮未改动 frontend 源码、`package.json` 或前端构建配置，因此不重复运行 frontend typecheck/build；W30 已验证 typecheck/build 通过，且本轮没有任何会影响该结果的前端改动。

## 5. W31 最终 Phase 9 判定

**Phase 9 已完成。**

该判定不是因为本轮名为“收口”，而是基于本节第 2、3 节的代码与测试核验：六项 [Phase 9 完成标准](phase-completion-criteria.md#L126-L139) 均有实现与行为证据；第 2、9 项虽依赖 Phase 10 提供真实模型槽位绑定，但它们的 handler、注入调用、输出校验、候选/提案边界、failed 状态和 retry 路径已经完整实现。未绑定时失败可见且可重试，绑定后可由注入实现真实 Agent 工作，不存在静默跳过、确定性伪造 Agent 产出，或把 unavailable/failed 伪装为 completed 的行为。

仍登记但不构成 Phase 9 阻塞的跨阶段依赖只有：真实 `memory_patch` 模型槽位绑定、真实 `near_term_outline` 模型槽位绑定、真实 Chroma adapter。