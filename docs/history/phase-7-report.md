# Phase 7 最终状态报告

> **状态：已完成。** 2026-08-16 以 `D:\Novel-OS-Desktop\backend\.venv\Scripts\python.exe -m pytest --tb=short -p no:cacheprovider` 的单进程串行验收为依据：**1986 passed，0 failed，0 errors，166 warnings**。验证使用临时 SQLite 与 Fake Provider，未访问 `D:\Novel-OS-Desktop-Data\novel_os.db`，未使用 xdist 或 `-n`。

## 1. 规格对照

### 1.1 口径裁定

- 权威接口清单：`docs/Novel-OS-Desktop-开发规格书.md:1565-1588`。
- 清单实际为 **5 个章节接口 + 3 个选区接口 + 13 个 Jobs 接口 = 21 个接口**。
- `docs/phase-completion-criteria.md:101` 的“19 个接口”是计数错误；本报告和验收均以逐行可复算的 **21 个接口**为准。

### 1.2 Phase 7 八项完成标准

| 标准 | 当前状态 | 可验证证据 | 结论 |
|---|---|---|---|
| 17 个业务步骤、21 节点生产图 | 已达成 | `backend/workflows/graph.py::build_chapter_workflow_graph` 注册规划、写作、四路审校、汇总、循环、人审和提案节点；`backend/tests/test_w23_workflow_graph.py::TestGraphStructure`、`test_w26_production_graph.py::test_production_graph_reaches_human_review_without_canon_write` | 完整生产图已接线；17 个业务步骤由 20 个具名 LangGraph 节点实现。 |
| 流式、暂停、继续、取消、节点重跑、抽卡候选 | 已达成 | `backend/services/jobs_service.py::{pause,resume,cancel,rerun_node,candidates,select_candidate}`、`backend/workflows/executor.py`；`tests/test_w22b_jobs_api.py`、`test_w23_executor.py::TestRerunNode`、`test_w26_candidates.py` | pause 在节点安全边界生效，resume 走 checkpoint；候选由 checkpoint 投影并支持稳定 `candidate_id` 选择。 |
| 人审中断恢复和负索引 | 已达成 | `backend/workflows/nodes.py::human_review_gate`、`backend/workflows/checkpointer.py::put_writes`；`tests/test_w26_interrupt_resume.py::test_production_approved_writes_interrupt_and_resume_indices`、`test_production_interrupt_resumes_after_database_reopen` | 生产图验证 `__interrupt__=-3`、`__resume__=-4`、关闭重开恢复和已完成 write 节点不重跑。 |
| 四条循环终止条件 | 已达成 | `backend/workflows/nodes.py::quality_gate_revision`、`backend/workflows/graph.py::_revision_route`；`tests/test_w26_termination_paths.py` | 覆盖 `quality_met`、`max_rounds`、仅 defect+blocker 的 `blocker_not_decreasing`、`token_budget_exceeded`；`user_aborted` 直接结束，不进入人审。 |
| 9.7 CrewAI 八约束和三个 Crew | 已达成 | `backend/workflows/crews/{planning_crew,editorial_review_crew,roundtable_crew}.py`、`backend/workflows/editorial_adapter.py`；`tests/test_w23_planning_crew.py`、`test_w26_crews.py`、`test_architecture_guards.py::TestAgentsCannotAccessDatabase` | Planning、Editorial Review、Roundtable 三个命名 Crew 均受显式 LLM、无 tools/memory/RAG、sequential、无 database import 等约束；Roundtable 不在章节图中。 |
| unfinished / checkpoint resume 崩溃恢复 | 已达成 | `backend/api/jobs_router.py::unfinished`、`resume_from_checkpoint`，`backend/workflows/executor.py::resume_from_checkpoint`；`tests/test_w23_executor.py::TestResumeFromCheckpoint`、`test_w26_interrupt_resume.py::test_production_interrupt_resumes_after_database_reopen` | 未完成任务可列出，恢复从同一 thread 最新/指定 checkpoint 继续。 |
| 取消保留草稿、日志且不提交 Canon | 已达成 | `backend/services/jobs_service.py::cancel`、`backend/workflows/executor.py::_invoke`；`tests/test_w26_cancellation_and_atomicity.py`、`test_w26_interrupt_resume.py::test_production_abort_preserves_checkpoint_and_raises_cancel` | 取消/abort 保留 checkpoint、草稿和审校状态；测试断言 chapters/Canon 零变化。 |
| 26.5 全部接口 | 已达成 | `backend/api/chapters_router.py`、`backend/api/jobs_router.py`；`tests/test_chapters_api.py`、`test_w22b_jobs_api.py` | 5 个章节、3 个选区和 13 个 Jobs 接口均有 router/service/test 证据；候选选择作为 W26 控制面扩展。 |

## 2. W25–W26 实际新增与修改

### W25 基础

- `backend/schemas/chapter_operations.py`、`backend/services/chapter_operations_service.py`：章节、Blueprint、审校、修订与选区操作的严格 DTO 和领域协调。
- `backend/api/chapters_router.py`、`backend/main.py`：唯一 composition root 与 26.5 章节/选区操作入口。
- `backend/tests/test_w25_interrupt_recovery.py`：底层真实 LangGraph interrupt/recovery、负索引与重开恢复。

### W26 收口

- `backend/workflows/graph.py`：接线规划→写作→四路审校→汇总→修订循环→人审→`prepare_canon_proposals`；修正 `user_aborted` 不再误入人审，`revise` 正确进入 `revise_draft`。
- `backend/workflows/nodes.py`：质量趋势只统计 `finding_kind=defect` 且 `severity=blocker`；`flat + blocker` 不参与趋势；实现 B1.b/B1.e 的 state 注入式历史否决。
- `backend/workflows/executor.py`、`database/job_store.py`、`services/job_execution.py`：删除重复执行器定义，加入受控 checkpoint 恢复与 pause 安全边界。
- `backend/schemas/workflow.py`、`services/jobs_service.py`、`api/jobs_router.py`、`schemas/jobs.py`：候选增加 `selected_candidate_id`；候选切换使旧 Findings、RevisionPatch、质量结论、人审结果和 Canon 提案失效，并回到审校链。
- `backend/workflows/crews/`、`editorial_adapter.py`、`services/roundtable_service.py`：三个 Crew 的真实装配和边界。
- `backend/tests/test_w26_*.py`：生产图、终止、候选、取消、Crew 和生产 interrupt/resume 集成证据。

## 3. API 契约

### Jobs 控制面：13 个规格接口

`backend/api/jobs_router.py` 注册：list、detail、SSE stream、pause、resume、cancel、rerun-node、resolve-interrupt、candidates、findings、context-packet、unfinished、resume-from-checkpoint。

W26 另外提供 `POST /api/jobs/{job_id}/candidates/select`：请求体使用稳定 `candidate_id`，切换后只失效 job/thread checkpoint 派生产物，不写 Canon。

### 章节/选区：8 个规格接口

- `POST /api/chapters/{chapter_id}/generate`
- `POST /api/chapters/{chapter_id}/blueprint`
- `PUT /api/chapters/{chapter_id}/blueprint`
- `POST /api/chapters/{chapter_id}/review`
- `POST /api/chapters/{chapter_id}/revise`
- `POST /api/selection/polish`
- `POST /api/selection/rewrite`
- `POST /api/selection/expand`

所有创建型接口返回 `202`、job 和 SSE URL；资源/归属、非法状态和非法 payload 分别由 404、409、422 等中文错误契约覆盖。Router 不直接写 Canon。

## 4. Checkpointer、人审与 Canon 边界

`NovelOSCheckpointer` 持续使用项目的 `workflow_checkpoints` 与 `workflow_checkpoint_writes` 表，特殊 write 通过 `WRITES_IDX_MAP` 写入负索引。

`tests/test_w26_interrupt_resume.py` 在真实生产图、临时 SQLite 中验证：

1. 首次运行到 `human_review_gate`，`__interrupt__` 的 `idx=-3`；
2. `Command(resume="approved")` 只到 `prepare_canon_proposals`，设置 `awaiting_explicit_commit`；
3. resume write 的 `__resume__` 为 `idx=-4`；
4. `revise` 会进行修订后再次 interrupt，不重跑 write；
5. 关闭/重开 Database、Checkpointer 和 graph 后仍可恢复；
6. `abort` 保留 checkpoint 并保持 chapters/Canon 零变化。

**Phase 7 边界明确止于人审和 `awaiting_explicit_commit`。** 生产图从不调用 `StateManager.commit_chapter()`；原子 Canon 提交和提交后 10 项后处理属于 Phase 9。

## 5. 测试与自查

执行目录：`D:\Novel-OS-Desktop\backend`  
解释器：`.venv\Scripts\python.exe`（Python 3.13.13）  
pytest：9.1.1  
运行方式：单进程串行；未使用 `-n` 或 xdist；由于 `pytest.ini` 固定 `--basetemp=D:/Novel-OS-Desktop/.tmp/pytest`，验收时未并行启动第二个 pytest。  
未访问 `D:\Novel-OS-Desktop-Data\novel_os.db`。

| 命令 | 结果 |
|---|---|
| `.venv\Scripts\python.exe -m pytest --tb=short -p no:cacheprovider` | **1986 passed，0 failed，0 errors，166 warnings** |
| `.venv\Scripts\python.exe -m pytest --tb=short -p no:cacheprovider tests/test_w26_interrupt_resume.py` | 4 passed |
| `.venv\Scripts\python.exe -m pytest --tb=short -p no:cacheprovider tests/test_w26_termination_paths.py tests/test_w26_candidates.py tests/test_w26_cancellation_and_atomicity.py` | 通过 |
| `.venv\Scripts\python.exe -m compileall -q api services schemas workflows` | 通过 |

Warnings 主要来自既有 FastAPI TestClient 弃用、CrewAI import 和部分测试 ResourceWarning；不含失败或错误。

架构与遥测自查：

- `tests/test_architecture_guards.py` 全绿，Agent/Crew 不导入 `database.*`；
- `main.py` 在 CrewAI/OpenTelemetry 导入前关闭 `CREWAI_DISABLE_TELEMETRY`、`OTEL_SDK_DISABLED`、`CREWAI_DISABLE_TRACKING`，并清除 LangChain/LangSmith tracing；
- 只有 StateManager 可写 Canon，W26 图没有 Canon 提交路径。

## 6. 技术决策与约束

1. **唯一 composition root**：`main.py` 建立 DB、JobStore、EventBus、CancellationRegistry、executor 和 ChapterOperationsService；Router 不自行创建这些资源。
2. **任务输入可恢复**：章节/选区请求进入结构化 `intent_request`，检查点保存纯数据而不保存 DB/Provider/Crew 句柄。
3. **草稿与 Canon 分界**：candidate 不进入 ContextPacket；正式 Canon 仍仅能由 `StateManager.commit_chapter()` 写入。
4. **历史否决输入**：B1.b 读取 `ChapterWorkflowState.previous_central_question`，B1.e 读取 `recent_hook_types`；由上游上下文装配注入，网关节点不查询数据库。
5. **取消审计**：取消不删除 job、checkpoint、agent runs 或 Findings，避免外键级联丢失审计材料。

## 7. 冲突裁定、延期项与稳定字段

### 已裁定冲突

1. **19 vs 21 接口**：按规格逐行的 21 个端点验收。
2. **17 步 vs 21 节点**：业务步骤可拆成多个 LangGraph 控制节点；当前图以 20 个具名节点承载完整生产链。
3. **三个 Crew vs Editorial 的排期描述**：Phase 7 标准要求三个 Crew，故已在本阶段落实；Roundtable 仅对话模式，不接章节图。
4. **无迁移 vs 永久 Blueprint**：Blueprint 为 job/thread checkpoint 状态，章节级永久 Blueprint 需要未来专用持久化模型。

### 移交 Phase 8 的延期项

以下并非 Phase 7 阻断项，且不在本轮提前进入 Phase 8：

- **E1 CraftReference**；
- **E3 AI 味模型层**：硬约束 16 下仅运行规则层与统计层，不引入模型判定；
- **C1 StyleProfile 蒸馏**：未配置时质量评估明确为 `style_deviation_status="skipped"`，不会伪装为通过。

### Phase 8 与前端可消费的稳定字段

- `JobAcceptedResponse.job`、`stream_url`；
- `JobView.status`、`current_node`、`thread_id`、`progress_note`、`error_type`、`error_detail`、`tokens_used`、`cost_used`、`revision_round`；
- SSE `JobEvent`；
- 人审 interrupt payload 的草稿、Findings、revision round、quality assessment；
- candidate 的 `candidate_id`、`content_hash`、`status`、`selected` 与 checkpoint 绑定选择结果。

Phase 7 已在上述范围内完成；本文不宣布进入 Phase 8。
