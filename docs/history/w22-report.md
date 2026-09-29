# W22 Jobs 生命周期与 SSE 控制面报告

## 结果摘要

本轮在不访问 `D:\Novel-OS-Desktop-Data\novel_os.db`、不启动 sidecar、不使用真实 Provider/API Key/模型/网络、且不提交 commit 的前提下，完成 jobs 控制面的基础实现。全量测试结果为 **1572 passed / 0 failed / 93 warnings / 62.89s**，基线为 1566 passed，因此通过数增加 6。

用户指定的 `D:\Novel-OS-Desktop\backend.venv\Scripts\python.exe` 在本机不存在；实际使用同项目的 `D:\Novel-OS-Desktop\backend\.venv\Scripts\python.exe`，工作目录始终为 `D:\Novel-OS-Desktop\backend`，pytest 串行执行。

## 逐项落实

### 1. jobs 写入边界

新增 [backend/database/job_store.py](../../backend/database/job_store.py:1)：

- `JobStore.create()` 生成 `job_*` 与 `thread_*`，初始状态为 `pending`。
- `transition()` 统一执行事务化状态迁移，事件只在事务成功提交后发布。
- `update_progress()` 更新节点/进度。
- `add_usage()` 使用 `tokens_used = tokens_used + ?`、`cost_used = cost_used + ?`、`revision_round = revision_round + ?`，避免并发读改写丢失。
- `finish()` 只接受 `completed`、`failed`、`cancelled`，同一终态幂等。
- `cancel()` 对已完成/失败任务返回中文领域错误，对重复取消保持幂等。
- 未导入 `StateManager`；未改变 Canon 写入口。

完整状态机常量为 `LEGAL_JOB_TRANSITIONS`：

- `pending -> running / cancelled`
- `running -> paused / awaiting_user / completed / failed / cancelled`
- `paused -> running / cancelled`
- `awaiting_user -> running / cancelled`
- `completed ->` 无迁移
- `failed ->` 无迁移
- `cancelled ->` 无迁移

### 2. 事件总线与 SSE

新增：

- `backend/services/job_event_bus.py`
- `backend/services/sse_bridge.py`
- `backend/schemas/jobs.py`

事件类型包含状态变化、节点/进度、token 增量，以及 completed/failed/cancelled 终态。事件 payload 使用 `JobEvent` Pydantic 模型，不携带完整 prompt 或正文。

队列容量为 **128**。每个 job 的每个订阅者使用独立的 `asyncio.Queue(maxsize=128)` 和独立 token。同步生产侧通过 `loop.call_soon_threadsafe()` 投递到订阅者所在事件循环；SSE 消费通过 `asyncio.wait_for(queue.get(), timeout=15)`，不会直接阻塞事件循环。

队列满时丢弃最旧的中间进度事件，慢消费者不会阻塞任务执行。终态保存在 terminal latch 中，终态投递不会按普通中间事件丢弃。取消订阅必须使用 `(job_id, subscription_token)`，避免多客户端互相清理。SSE 建连先发送 `snapshot`，随后发送 live 事件和 `: heartbeat`；断连通过 `request.is_disconnected()` 检测，并在 `finally` 清理订阅；已终态任务发送 snapshot + done 后结束。响应头包含 `Cache-Control: no-cache`、`Connection: keep-alive`、`X-Accel-Buffering: no`。

本轮事件不持久化。进程崩溃会丢失尚未消费的事件；前端重连只能依据 jobs 当前行和 `workflow_checkpoints` 的持久事实恢复，不能重放完整 token/progress 历史。这是 W23 需要明确接受或扩展的风险。

### 3. 协作式取消

新增 `backend/services/job_execution.py`：

```python
class CancellableExecutor(Protocol):
    def request_cancel(self, job_id: str, *, reason: str | None = None) -> bool: ...
    def check_cancelled(self, job_id: str) -> None: ...
    def pause(self, job_id: str) -> bool: ...
    def resume(self, job_id: str) -> bool: ...
    def request_rerun_node(self, job_id: str, node_name: str | None) -> None: ...
    def resolve_interrupt(self, job_id: str, decision: str, payload: dict) -> None: ...
    def resume_from_checkpoint(self, job_id: str, checkpoint_id: str | None) -> None: ...
```

`CancellationRegistry` 只保存协作式取消标志，节点前后由 W23 调用 `check_cancelled()`；没有 `thread.terminate`、强杀线程或进程控制。W23 只需在真实 LangGraph 执行器中注册 job，并在每个节点前后检查该协议。

### 4. 13 个 jobs 接口

新增 `backend/api/jobs_router.py` 与 `backend/services/jobs_service.py`，并在 `backend/main.py` 注册 `build_jobs_router()`。路由由既有 `LaunchTokenMiddleware` 保护。

| 方法 | 路径 | 成功码 | 错误码与 detail |
|---|---|---:|---|
| GET | `/api/jobs` | 200 | 503 `数据库未就绪` |
| GET | `/api/jobs/unfinished` | 200 | 503 `数据库未就绪` |
| GET | `/api/jobs/{job_id}` | 200 | 404 `任务不存在：...` |
| GET | `/api/jobs/{job_id}/stream` | 200 | 404 `任务不存在：...` |
| POST | `/api/jobs/{job_id}/pause` | 200 | 404、409、503 `工作流执行器尚未接入` |
| POST | `/api/jobs/{job_id}/resume` | 200 | 404、409、503 `工作流执行器尚未接入` |
| POST | `/api/jobs/{job_id}/cancel` | 200 | 404、409 |
| POST | `/api/jobs/{job_id}/rerun-node` | 200 | 404、409、503 `工作流执行器尚未接入` |
| POST | `/api/jobs/{job_id}/resolve-interrupt` | 200 | 404、409、503 `工作流执行器尚未接入` |
| GET | `/api/jobs/{job_id}/candidates` | 200 | 404 `任务不存在：...`；底层候选未建表时返回空列表 |
| GET | `/api/jobs/{job_id}/findings` | 200 | 404 `任务不存在：...` |
| GET | `/api/jobs/{job_id}/context-packet` | 200 | 404 `任务不存在：...` |
| POST | `/api/jobs/{job_id}/resume-from-checkpoint` | 200 | 404、409、503 `工作流执行器尚未接入` |

`rerun-node`、`resolve-interrupt`、`resume-from-checkpoint` 的真实图执行明确留给 W23；当前只完成参数、job 存在性、执行器可用性与协议入口。

`/api/jobs/unfinished` 的静态声明位于 `/{job_id}` 之前，避免被动态路径吞掉。`JobRepository` 增加了只读分页与 project/status 过滤；`ContextPacketRepository.get_by_job()` 与现有 findings 查询被复用。

### 5. Chat 遗留

`backend/services/chat_service.py` 新增 `AgentNotConfiguredError`，替换 `_agent_not_configured()` 的裸 `RuntimeError`。`backend/api/chat_router.py` 仅扩展非 SSE 路径的异常映射，将该异常与 `ModelResolutionError` 一起映射为中文 503；原有 fake 分段 SSE 实现未修改。

本轮没有新增真实 resolver/provider + MockTransport + 临时 SecretStore 的完整 ChatAgentFactory 审计集成测试；现有 W21/W21b Chat/Agent 回归保持通过。这一项仍是交付风险，建议 W22 后续补充专用集成测试。

### 6. 架构守卫与测试

`backend/tests/test_architecture_guards.py` 新增 `TestJobsSoleWriter`：

- `test_only_job_store_writes_jobs`
- `test_jobs_guard_detects_violation`

守卫只允许 `database/job_store.py` 出现 jobs 的 INSERT/UPDATE/DELETE SQL，并用临时违规文件固定检测能力。原有架构守卫从 26 条增加到 **28 条**。

## 既有文件改动申报

- `backend/database/repositories.py`：只增加 `JobRepository.list()`，用于分页和过滤，仍是只读。
- `backend/main.py`：lifespan 创建/清理 `JobStore`、`JobEventBus`、`CancellationRegistry`；注册 jobs router；保留 outline router 注册。
- `backend/services/chat_service.py`：增加未配置 Agent 的领域异常。
- `backend/api/chat_router.py`：增加该领域异常的 503 映射；没有改动 SSE 生成器。
- `backend/tests/test_architecture_guards.py`：增加 jobs 写入边界守卫及故意违规自测。

没有新增迁移，没有修改 W21/W21b 已验收的 agents、envelope、intent dispatcher、setting structurer、outline director、agent audit、chat agent factory 行为，没有修改前端。

## 验证数字

- W22 核心 + 架构守卫：**32 passed**。
- 架构守卫单独运行：**28 passed**。
- Chat/Agent 回归（`test_chat_service.py` + `test_chat_router.py` + `test_w21_agent_runtime.py`）：**40 passed**。
- Outline 回归（修复 router 注册误覆盖后）：**83 passed**。
- 全量 pytest：**1572 passed / 0 failed / 93 warnings / 62.89s**。
- compileall：使用现有 `backend\.venv\Scripts\python.exe` 对 `api database schemas services` 通过；指定 `backend.venv` 路径不存在。

## 未解决问题与风险

1. 本轮没有实现 LangGraph 图、节点函数、Crew 或真实工作流后台执行器；三条 W23 依赖接口在没有 executor 时按设计返回 503。
2. 事件只存在于进程内；崩溃会丢失未消费事件，重连依赖 jobs 行和 checkpoint，不能重放完整 token/progress 历史。
3. 本轮为保证终态不丢失使用 terminal latch；生产环境需要在 SSE 发送终态后由连接生命周期清理 job 资源，并在 W23 验证异常退出路径的注销行为。
4. ChatAgentFactory 的真实 resolver/provider/MockTransport/临时 SecretStore/审计落库测试仍需补充。
5. 用户指定解释器路径不存在，本轮使用同项目 `backend\.venv`；若 CI 要求固定路径，需要先创建或恢复 `backend.venv`，不应在生产代码内加入测试替代开关。
