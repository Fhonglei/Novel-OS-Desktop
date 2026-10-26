"""持久化助手的短请求接口；读取状态不唤醒任务。"""

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
import json
from uuid import uuid4

from api.chat_router import AgenticMessageRequest
from database.workspace_assistant_store import WorkspaceAssistantStore
from services.workspace_agent import WorkspaceAgentStore


class TaskBudget(BaseModel):
    max_calls: int = Field(default=30, ge=1, le=200)
    max_total_tokens: int = Field(default=200000, ge=1, le=2000000)
    max_output_tokens: int = Field(default=4096, ge=1, le=32000)
    max_seconds: int = Field(default=1800, ge=1, le=14400)
    max_cost: float | None = Field(default=None, gt=0)


class AssistantTaskRequest(AgenticMessageRequest):
    request_id: str = Field(min_length=1, max_length=128)
    budget: TaskBudget = Field(default_factory=TaskBudget)


class TaskRevisionRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    content: str = Field(min_length=1, max_length=20000)


class TaskCancelRequest(BaseModel):
    include_children: bool = False


class TaskResumeRequest(BaseModel):
    adopt_configuration_hash: str | None = Field(default=None, min_length=64, max_length=64)


class ProposalDecisionRequest(BaseModel):
    approved: bool
    proposal_hash: str = Field(min_length=64, max_length=64)


class CommandReceipt(BaseModel):
    command_hash: str = Field(min_length=1)
    claim_id: str = Field(min_length=1)
    observed: dict


class CommandClaim(BaseModel):
    command_hash: str = Field(min_length=1)
    device_id: str = Field(min_length=1, max_length=128)


def _service(request):
    service = getattr(request.app.state, "workspace_assistant", None)
    if service is None:
        raise HTTPException(503, "助手后台服务尚未就绪，请重新启动应用。")
    return service


def _task(request, session_id, task_id):
    service = _service(request)
    try:
        task = service.store.get(task_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    if task["session_id"] != session_id:
        raise HTTPException(404, "该任务不属于当前会话。")
    return service, task


def build_workspace_assistant_router():
    router = APIRouter(prefix="/api/chat/sessions/{session_id}/tasks", tags=["助手任务"])

    @router.post("", status_code=202)
    async def create_task(session_id: str, body: AssistantTaskRequest, request: Request):
        if body.requested_action != "execute":
            raise HTTPException(400, "只有执行任务模式可创建后台助手任务。")
        service = _service(request)
        try:
            # 请求标识不含每次随机的旧 turn_id，否则丢响应重试会被误认为新内容。
            task = service.store.create(session_id=session_id, request_id=body.request_id,
                request=body.model_dump(exclude={"budget", "request_id", "turn_id"}), budget=body.budget.model_dump())
            return service.submit(task["job_id"])
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.get("")
    def list_tasks(session_id: str, request: Request):
        service = _service(request)
        return [service.view(task) for task in WorkspaceAssistantStore(request.app.state.db).list(session_id)]

    @router.get("/history")
    def task_history(session_id: str, request: Request, before: int | None = Query(default=None, ge=1),
                     limit: int = Query(default=30, ge=1, le=100)):
        service = _service(request)
        if not service.db.query_one("SELECT 1 FROM chat_sessions WHERE session_id=?", (session_id,)):
            raise HTTPException(404, "会话不存在，请重新打开助手。")
        rows = service.store.list(session_id, before=before, limit=limit + 1)
        return {"items": [service.view(row) for row in rows[:limit]],
                "next_cursor": rows[limit - 1]["cursor"] if len(rows) > limit else None}

    @router.get("/{task_id}")
    def get_task(session_id: str, task_id: str, request: Request, details: bool = False,
                 before_revision: int | None = Query(default=None, ge=1)):
        service, task = _task(request, session_id, task_id)
        result = service.view(task)
        if details:
            from services.workspace_task_contract import describe_contract
            result["details"] = describe_contract(service.db, task, before_revision=before_revision)
        return result

    @router.get("/{task_id}/steps")
    def task_steps(session_id: str, task_id: str, request: Request,
                   before: int | None = Query(default=None, ge=1), limit: int = Query(default=50, ge=1, le=100)):
        service, _ = _task(request, session_id, task_id)
        return WorkspaceAgentStore(service.db).page(session_id, task_id=task_id, before=before, limit=limit)

    @router.post("/{task_id}/resume")
    def resume_task(session_id: str, task_id: str, request: Request, body: TaskResumeRequest | None = None):
        service, _ = _task(request, session_id, task_id)
        try:
            return service.submit(task_id, adopt_configuration_hash=body.adopt_configuration_hash if body else None)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/{task_id}/pause")
    def pause_task(session_id: str, task_id: str, request: Request):
        service, _ = _task(request, session_id, task_id)
        return service.pause(task_id)

    @router.post("/{task_id}/cancel")
    def cancel_task(session_id: str, task_id: str, body: TaskCancelRequest, request: Request):
        service, _ = _task(request, session_id, task_id)
        return service.cancel(task_id, include_children=body.include_children)

    @router.post("/{task_id}/revisions")
    def revise_task(session_id: str, task_id: str, body: TaskRevisionRequest, request: Request):
        service, _ = _task(request, session_id, task_id)
        try:
            task = service.store.revise(task_id, request_id=body.request_id, content=body.content)
            service.on_idle(task_id)
            return service.view(task)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/{task_id}/proposals/{step_id}/decision")
    def proposal_decision(session_id: str, task_id: str, step_id: str, body: ProposalDecisionRequest, request: Request):
        service, _ = _task(request, session_id, task_id)
        from services.workspace_proposal_approval import decide_outline_proposal
        from database.state_manager import CanonWriteError
        try:
            return decide_outline_proposal(service, task_id, step_id, approved=body.approved, proposal_hash=body.proposal_hash)
        except (ValueError, CanonWriteError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/{task_id}/commands/{step_id}/claim")
    def claim_command(session_id: str, task_id: str, step_id: str, body: CommandClaim, request: Request):
        service, _ = _task(request, session_id, task_id)
        with service.db.transaction():
            task = service.store.get(task_id)
            row = service.db.query_one("SELECT * FROM workspace_agent_steps WHERE step_id=? AND session_id=? AND turn_id=? AND operation IN ('SET preferences','OPEN workspace')", (step_id, session_id, task_id))
            if not row:
                raise HTTPException(404, "界面命令不存在或不属于当前任务。")
            args = json.loads(row["arguments_json"])
            if args.get("command_hash") != body.command_hash:
                raise HTTPException(409, "界面命令内容已变化，请刷新任务。")
            claim = service.db.query_one("SELECT * FROM workspace_assistant_command_claims WHERE step_id=?", (step_id,))
            if claim and claim["device_id"] != body.device_id:
                raise HTTPException(409, "该命令已在另一浏览器派发，请在原浏览器核对结果。")
            if row["status"] == "succeeded" and claim:
                return {"claim_id": claim["claim_id"], "completed": True, "observed": json.loads(row["result_json"])["data"]}
            if (row["status"] != "waiting_interface" or args["revision"] != task["revision"]
                    or task["job"]["status"] not in {"running", "awaiting_user"}):
                raise HTTPException(409, "任务要求已更新或任务已暂停，旧命令尚未派发；请继续任务后核对。")
            if claim and claim["runtime_epoch"] != service.epoch:
                # 服务重启后须重新占用，旧回执不再拥有写权限。
                service.db.execute("DELETE FROM workspace_assistant_command_claims WHERE step_id=?", (step_id,))
                claim = None
            claim_id = claim["claim_id"] if claim else uuid4().hex
            if claim is None:
                service.db.execute("INSERT INTO workspace_assistant_command_claims(step_id,claim_id,device_id,runtime_epoch) VALUES(?,?,?,?)", (step_id, claim_id, body.device_id, service.epoch))
        return {"claim_id": claim_id, "completed": False}

    @router.post("/{task_id}/commands/{step_id}/receipt")
    def command_receipt(session_id: str, task_id: str, step_id: str, body: CommandReceipt, request: Request):
        service, task = _task(request, session_id, task_id)
        with service.db.transaction():
            task = service.store.get(task_id)
            row = service.db.query_one("SELECT * FROM workspace_agent_steps WHERE step_id=? AND session_id=? AND turn_id=? AND operation IN ('SET preferences','OPEN workspace')", (step_id, session_id, task_id))
            if not row:
                raise HTTPException(404, "界面命令不存在或不属于当前任务。")
            args = json.loads(row["arguments_json"])
            claim = service.db.query_one("SELECT * FROM workspace_assistant_command_claims WHERE step_id=? AND claim_id=?", (step_id, body.claim_id))
            if args["command_hash"] != body.command_hash or not claim or claim["runtime_epoch"] != service.epoch:
                raise HTTPException(409, "界面命令已过期，请按当前任务要求继续。")
            if row["status"] == "succeeded":
                if json.loads(row["result_json"])["data"] != body.observed:
                    raise HTTPException(409, "同一命令不能提交不同回执。")
                return {"ok": True}
            if row["status"] != "waiting_interface":
                raise HTTPException(409, "任务已经暂停或命令已取消，请继续任务后再处理。")
            if row["operation"] == "OPEN workspace":
                if body.observed != args["navigation"]:
                    raise HTTPException(409, "导航目标与实际打开对象不同。")
                result = {"data": body.observed, "verification": {"state": "verified", "message": "当前界面已打开目标。"}}
                service.db.execute("UPDATE workspace_agent_steps SET status='succeeded',result_json=? WHERE step_id=?", (json.dumps(result, ensure_ascii=False), step_id))
            else:
                _verify_preferences(args["preferences"], body.observed)
                result = {"data": body.observed, "verification": {"state": "verified", "message": "当前界面已保存设置并回读一致。"}}
                service.db.execute("UPDATE workspace_agent_steps SET status='succeeded',result_json=? WHERE step_id=?", (json.dumps(result, ensure_ascii=False), step_id))
        service.wake_session(session_id)
        return {"ok": True}

    return router


def _verify_preferences(pref, observed):
    if pref["theme"] is not None and observed.get("theme") != pref["theme"]:
        raise HTTPException(409, "主题保存结果与请求不同。")
    expected = pref["font_size"]
    if pref["font_size_delta"] is not None:
        before = observed.get("previous_font_size")
        if type(before) not in (int, float) or not 12 <= before <= 28:
            raise HTTPException(409, "缺少字号修改前的读回值。")
        expected = max(12, min(28, before + pref["font_size_delta"]))
    if expected is not None and observed.get("font_size") != expected:
        raise HTTPException(409, "字号保存结果与请求不同。")

    for key in ("font", "line_height", "page_width", "show_goal", "show_word_count", "show_ai_marks", "show_line_numbers"):
        if pref.get(key) is not None and (observed.get(key) != pref[key] or (key.startswith("show_") and type(observed.get(key)) is not bool)):
            raise HTTPException(409, "设置保存结果与请求不同：" + key)
