# W22b 补做轮报告

日期：2026-08-15

本轮是 W22 的修补轮，只修改后端；未修改前端、未启动 sidecar、未提交 commit，测试使用临时数据库，未访问 `D:\Novel-OS-Desktop-Data\novel_os.db`。

## 五项任务落实

### 1. 协作式取消链路

已在 `backend/services/jobs_service.py:84-90` 修通 `cancel()`：

1. `self.cancellation.request(job_id, reason=reason)` 先置取消标志；这一步不依赖 executor 是否注入。
2. `self.job_store.cancel(job_id, reason=reason)` 执行数据库状态迁移并发布 cancelled 事件。
3. executor 存在时调用 `self.executor.request_cancel(job_id, reason=reason)` 额外通知执行器；不存在时不影响前两步的取消语义。

状态迁移失败会按领域异常映射为 HTTP 409；executor 通知失败会按现有异常边界向上报告，不会强杀线程。取消仍是协作式的，执行侧必须在节点边界调用 `check_cancelled()`，没有 terminate、kill 或线程强杀路径。

`CancellationRegistry` 在 `backend/services/job_execution.py:45-101` 继续提供线程安全取消标志，并补充线程安全 pause 标志。

**RegistryCancellationExecutor 的去向：删除。** 原实现只覆盖 registry 的 `request_cancel()` / `check_cancelled()`，却没有完整实现 `CancellableExecutor` 的暂停、恢复及 W23 控制接口，而且从未注册到 `app.state`，属于死代码。保留 registry 为控制协议的底层状态，而把真实 executor 的接线留给 W23，避免在 W22 伪造执行器。

### 2. 放开 pause / resume

`backend/services/jobs_service.py:68-82` 已改为不要求 executor：

- `running -> paused`：先由 `JobStore.transition()` 校验并迁移，再置 registry pause 标志；有 executor 时额外调用 `executor.pause()`。
- `paused -> running`：先由 `JobStore.transition()` 校验并迁移，再清除 registry pause 标志；有 executor 时额外调用 `executor.resume()`。
- job 不存在：404，detail 为 `任务不存在：<job_id>`。
- 状态不合法：409，detail 为中文状态迁移错误；例如重复 pause 为 `任务状态不允许从「paused」迁移到「paused」`。
- 无 executor 时 pause / resume 成功，不再返回 503。
- `rerun-node`、`resolve-interrupt`、`resume-from-checkpoint` 仍通过 `require_executor()` 保持 503，中文 detail 为 `工作流执行器尚未接入`。

### 3. 终态 latch 泄漏

选择了“无订阅者不创建终态 latch”的方案，修改位置为 `backend/services/job_event_bus.py:67-74`：终态事件仅在存在活跃订阅者时写入 `_terminals`。活跃订阅者收到终态后，SSE 生成器在 `backend/services/sse_bridge.py:47-51` 的 `finally` 中 unsubscribe，最后一个订阅者离开时清理 latch；无订阅者的离线终态不会占用总线资源。

理由：job 终态的持久事实已写入 jobs 表，事件总线只是进程内 live 通知层；没有订阅者时保存一个永远不会被消费的 latch 没有收益。

对应测试：

- `test_event_bus_disconnect_cleans_registry_and_terminal_resources`
- `test_terminal_event_remains_deliverable_to_active_subscriber`

另有 `test_event_bus_slow_consumer_drops_middle_but_delivers_terminal` 覆盖慢消费者策略和终态必达。

### 4. 代码质量与 SSE 断线

- `backend/services/jobs_service.py:43-47`：将生成器 `.throw()` 表达式改为普通的取值后 `if row is None: raise JobNotFoundError(job_id)`。
- `backend/database/repositories.py:1032-1046`：`list_unfinished()` 改为完整读取 jobs 行。原实现只返回部分字段，无法通过 `JobView` 响应模型验证，导致 `/api/jobs/unfinished` 成功路径实际会 500。
- `backend/services/sse_bridge.py:25`：采用缩短心跳方案，将默认 `heartbeat_seconds` 从 15 秒降为 1 秒；保留“等待前检查 + 超时后再次检查”的简单并发模型，避免引入跨线程断线信号协议。实测断线请求在进入生成器时立即释放，`test_stream_disconnect_releases_subscription_promptly` 的最坏实测低于 0.1 秒；对于等待期间断开的客户端，最坏释放延迟为 1 秒心跳周期。

## 13 个 jobs 接口契约

统一错误映射位于 `backend/api/jobs_router.py:70-79`。

| 方法 | 路径 | 成功码 | 主要错误码与中文 detail | W23 状态 |
|---|---|---:|---|---|
| GET | `/api/jobs` | 200 | 503 `数据库未就绪`；其他任务读取异常 500 `任务控制失败` | 已可用 |
| GET | `/api/jobs/unfinished` | 200 | 500 `任务控制失败` | 已可用 |
| GET | `/api/jobs/{job_id}` | 200 | 404 `任务不存在：<id>`；500 `任务控制失败` | 已可用 |
| GET | `/api/jobs/{job_id}/stream` | 200 | 404 `任务不存在：<id>`；500 `任务控制失败` | 已可用 |
| POST | `/api/jobs/{job_id}/pause` | 200 | 404 `任务不存在：<id>`；409 中文状态迁移错误；500 `任务控制失败` | 已可用，无 executor 也可用 |
| POST | `/api/jobs/{job_id}/resume` | 200 | 404 `任务不存在：<id>`；409 中文状态迁移错误；500 `任务控制失败` | 已可用，无 executor 也可用 |
| POST | `/api/jobs/{job_id}/cancel` | 200 | 404 `任务不存在：<id>`；409 `任务已处于终态「<status>」，不能继续操作` 或中文状态迁移错误；500 `任务控制失败` | 已可用 |
| POST | `/api/jobs/{job_id}/rerun-node` | 200（注入 executor 时） | 404 `任务不存在：<id>`；503 `工作流执行器尚未接入`；409/500 按统一映射 | **W23 待接 executor** |
| POST | `/api/jobs/{job_id}/resolve-interrupt` | 200（注入 executor 时） | 404 `任务不存在：<id>`；503 `工作流执行器尚未接入`；409/500 按统一映射 | **W23 待接 executor** |
| GET | `/api/jobs/{job_id}/candidates` | 200 | 404 `任务不存在：<id>`；500 `任务控制失败` | 已可用，当前返回空候选列表 |
| GET | `/api/jobs/{job_id}/findings` | 200 | 404 `任务不存在：<id>`；500 `任务控制失败` | 已可用 |
| GET | `/api/jobs/{job_id}/context-packet` | 200 | 404 `任务不存在：<id>`；500 `任务控制失败` | 已可用 |
| POST | `/api/jobs/{job_id}/resume-from-checkpoint` | 200（注入 executor 时） | 404 `任务不存在：<id>`；503 `工作流执行器尚未接入`；409/500 按统一映射 | **W23 待接 executor** |

`/api/jobs/unfinished` 仍声明在 `/{job_id}` 之前（`backend/api/jobs_router.py:105-110`），并有专门测试确认返回列表而不是被动态路径吞掉。

## 新增测试清单

新增文件：`backend/tests/test_w22b_job_control.py`（27 项 pytest cases）与 `backend/tests/test_w22b_jobs_api.py`（10 项 pytest cases），合计 37 项，既有 `tests/test_w22_job_control.py` 的 4 个测试未改动。

### 状态机

- `test_job_store_every_legal_transition`：覆盖 11 条合法迁移：pending→running、pending→cancelled、running→paused、running→awaiting_user、running→completed、running→failed、running→cancelled、paused→running、paused→cancelled、awaiting_user→running、awaiting_user→cancelled。
- `test_job_store_illegal_transition_has_chinese_domain_error`：覆盖每个源状态的非法迁移及中文领域异常。
- `test_terminal_jobs_cannot_migrate_out`：覆盖 completed、failed、cancelled 三个终态不可迁出。
- `test_thread_id_unique_and_generated_ids_are_unique`：覆盖自动 thread_id 唯一与重复 thread_id 的 UNIQUE 拒绝。

### 用量累加

- `test_usage_tokens_cost_and_revision_accumulate_concurrently`：8 线程并发累加 tokens_used、cost_used、revision_round，断言三者均无丢更新。

### 事件总线

- `test_event_bus_all_subscribers_receive_all_events`：三个订阅者各自收到完整事件序列。
- `test_event_bus_slow_consumer_drops_middle_but_delivers_terminal`：有界队列丢弃中间 progress，终态仍到达。
- `test_event_bus_disconnect_cleans_registry_and_terminal_resources`：断线 unsubscribe 后注册表无泄漏；无订阅者终态不保留资源。
- `test_terminal_event_remains_deliverable_to_active_subscriber`：活跃订阅者仍收到终态，消费后资源释放。

### 协作式取消

- `test_cancellation_registry_stops_fake_nodes_at_boundary`：模拟多节点循环在节点边界检查后退出，后续节点不执行。
- `test_cancellation_pause_flag_round_trip`：pause 标志置位、清除和查询。
- `test_pause_resume_work_without_executor_and_cancel_sets_registry`：HTTP 层验证无 executor 的 pause/resume 可用，cancel 后 registry 为 cancelled，重复 cancel 幂等。

### 接口成功路径

- `test_jobs_list_filters_paginates_and_unfinished_is_not_captured_by_id`：GET list 的 project/status 过滤、limit/offset/total，以及 unfinished 路由顺序。
- `test_all_jobs_success_paths_with_executor`：逐一覆盖 get、stream 以外的控制/查询成功路径，并用测试内记录型 executor 验证三个 W23 接线点的可调用成功路径。
- `test_stream_snapshot_terminal_and_heartbeat`：终态 stream 的 snapshot + done，以及 live stream heartbeat。

### 接口错误码

- `test_w23_executor_operations_return_chinese_503_without_executor`：三个 W23 操作无 executor 均返回 503 和 `工作流执行器尚未接入`。
- `test_job_errors_404_409_and_terminal_cancel_http`：不存在 job 的查询和控制 404；非法 pause 409；终态 cancel 409；重复 cancel 200。
- `test_pause_resume_work_without_executor_and_cancel_sets_registry`：明确断言 pause/resume 不是 503。

### SSE

- `test_stream_snapshot_terminal_and_heartbeat`：建连 snapshot、终态正常结束、无事件心跳。
- `test_stream_disconnect_releases_subscription_promptly`：直接驱动 `stream_job_events`，假 request 断线后订阅释放，当前实测低于 0.1 秒；等待期间的理论最坏释放延迟为 1 秒。
- `test_terminal_event_remains_deliverable_to_active_subscriber`：总线层证明终态事件必达。

### chat 503

- `test_chat_agent_not_configured_maps_to_chinese_503`：注入只抛 `AgentNotConfiguredError` 的 factory，确认 `api/chat_router.py` 映射为 503，并保留中文错误 detail。

本提示词要求的 W22b 覆盖项均已覆盖。没有伪造 W23 节点执行；需要 executor 的三个接口通过测试内记录型 executor 验证路由成功形状，并另行验证未注入时的 503。

## 本轮触及文件

- `backend/services/jobs_service.py`：修正 get 表达式；cancel 无条件置取消标志；pause/resume 不再依赖 executor，并维护 pause 标志。
- `backend/services/job_execution.py`：为 CancellationRegistry 增加线程安全 pause 状态；删除未注册且不完整的 RegistryCancellationExecutor 死代码。
- `backend/services/job_event_bus.py`：仅在存在订阅者时保留终态 latch，消除离线终态资源泄漏。
- `backend/services/sse_bridge.py`：默认心跳从 15 秒缩短到 1 秒，降低等待期间断线释放上界。
- `backend/database/repositories.py`：让 `list_unfinished()` 返回完整 jobs 行，使 JobView 合同成立。
- `backend/tests/test_w22b_job_control.py`：新增状态机、唯一约束、并发用量、事件总线、协作取消测试。
- `backend/tests/test_w22b_jobs_api.py`：新增 jobs API、SSE、错误码和 chat 503 测试。
- `docs/w22b-report.md`：本报告。

没有改动 `main.py`，没有碰 W21/W21b 指定行为，也没有改动 chat_router 的 SSE 生成器。

## 验证结果

所有命令均从 `backend` 目录、使用 `backend\.venv\Scripts\python.exe` 串行执行，未使用 xdist：

| 验证 | 结果 |
|---|---:|
| `tests/test_w22b_jobs_api.py` | 10 passed |
| `tests/test_w22b_job_control.py` | 27 passed |
| `tests/test_w22_job_control.py` | 4 passed |
| `tests/test_architecture_guards.py` | 28 passed |
| `tests/test_chat_service.py tests/test_chat_router.py tests/test_w21_agent_runtime.py` | 40 passed |
| 全量 `pytest -q` | **1609 passed, 0 failed, 93 warnings** |
| 相对基线 1572 | **净增 37** |
| `python -m compileall agents api database models providers schemas services utils workflows` | 通过 |

已清理 `backend/.pytest_cache` 以及本轮生成的源码和测试 `__pycache__` 目录；未使用宽泛递归清理，也未触碰运行库。

## 未解决问题与风险

1. 事件总线事件不持久化。进程崩溃、重启或订阅者离线期间产生的 live progress 事件不可回放；客户端必须以 jobs 表快照和 workflow checkpoints 为事实源，不能把事件流当审计日志。终态数据库事实仍保留，但终态之前的实时事件可能丢失。
2. W23 尚未接入真实 LangGraph 图、节点函数或 Crew；三个 executor 控制接口目前只保留协议和 503 边界。
3. 本轮没有补 `ChatAgentFactory -> 真实 resolver/provider -> MockTransport -> 临时 SecretStore -> 审计落库` 的集成测试。原因是本轮范围是 W22 jobs 控制修补，且用户明确要求 W23 才接入工作流执行器；该 ChatAgentFactory 端到端集成测试应挂到 W23，届时与真实 resolver/provider 接线一起验证，不使用真实 API Key、真实网络或真实模型。
4. 全量测试仍有 93 个既有 warnings，主要来自第三方依赖弃用提示、资源警告和 CrewAI/Pydantic 的时间 API 警告；没有失败。
