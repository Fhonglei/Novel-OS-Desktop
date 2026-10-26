"""进程内业务调用来源。只由助手网关注入，不接受客户端请求头或模型参数。"""

from contextvars import ContextVar
import json

workspace_invocation: ContextVar[dict | None] = ContextVar("workspace_invocation", default=None)


def require_invocation(db):
    invocation = workspace_invocation.get()
    if invocation:
        row = db.query_one("SELECT lease_token,revision FROM workspace_assistant_tasks WHERE job_id=?", (invocation["task_id"],))
        if row is None or row["lease_token"] != invocation["lease"] or row["revision"] != invocation["revision"]:
            raise ValueError("助手任务要求或执行占用已变化，本次业务写入尚未提交。")
    return invocation


def record_operation_receipt(db, data, *, status_code=200):
    """调用者须在业务提交的本地事务内使用；此处不运行 HTTP、模型或文件读写。"""
    invocation = require_invocation(db)
    if invocation:
        db.execute("""INSERT INTO workspace_assistant_operation_receipts(step_id,result_json) VALUES(?,?)
            ON CONFLICT(step_id) DO UPDATE SET result_json=excluded.result_json""",
            (invocation["step_id"], json.dumps({"status_code": status_code, "data": data}, ensure_ascii=False)))


def create_child_job(job_store, *, intent, **kwargs):
    invocation = workspace_invocation.get()
    if invocation is None:
        return job_store.create(**kwargs), False
    db = job_store._db
    with db.transaction():
        row = db.query_one("SELECT lease_token,revision FROM workspace_assistant_tasks WHERE job_id=?", (invocation["task_id"],))
        if row is None or row["lease_token"] != invocation["lease"] or row["revision"] != invocation["revision"]:
            raise ValueError("原助手执行占用或任务要求已变化，子任务尚未启动。")
        existing = db.query_one("SELECT child_job_id FROM workspace_assistant_dependencies WHERE source_step_id=?", (invocation["step_id"],))
        if existing:
            return job_store.get_required(existing["child_job_id"]), True
        step = db.query_one("SELECT result_json FROM workspace_agent_steps WHERE step_id=?", (invocation["step_id"],))
        if step is None:
            raise ValueError("助手操作记录不存在，子任务尚未启动。")
        prior = json.loads(step["result_json"] or "{}") or {}
        job_id = (prior.get("data", {}).get("job") or {}).get("job_id")
        if job_id:
            return job_store.get_required(job_id), True
        job = job_store.create(**kwargs)
        db.execute("""INSERT INTO workspace_assistant_dependencies
            (child_job_id,task_id,source_step_id,intent_json,task_revision) VALUES(?,?,?,?,?)""",
            (job["job_id"], invocation["task_id"], invocation["step_id"], json.dumps(intent, ensure_ascii=False), invocation["revision"]))
        # 启动登记与来源凭据同事务；进程即使尚未返回 HTTP，也能查回同一个子任务。
        result = {"status_code": 202, "data": {"job": job, "stream_url": f"/api/jobs/{job['job_id']}/stream"},
                  "launch_intent": intent, "verification": {"state": "pending", "message": "子任务已登记，仍需核对执行状态和产物。"}}
        db.execute("UPDATE workspace_agent_steps SET status='started',result_json=? WHERE step_id=?", (json.dumps(result, ensure_ascii=False), invocation["step_id"]))
        return job, False
