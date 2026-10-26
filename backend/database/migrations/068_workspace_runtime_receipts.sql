-- 启动意图和模型调用登记不能依赖可被后续查询覆盖的工具响应。
CREATE TABLE IF NOT EXISTS workspace_assistant_dependencies (
    child_job_id TEXT PRIMARY KEY REFERENCES jobs(job_id) ON DELETE CASCADE,
    task_id TEXT NOT NULL REFERENCES workspace_assistant_tasks(job_id) ON DELETE CASCADE,
    source_step_id TEXT NOT NULL UNIQUE REFERENCES workspace_agent_steps(step_id) ON DELETE CASCADE,
    intent_json TEXT NOT NULL,
    task_revision INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS workspace_assistant_dependencies_task ON workspace_assistant_dependencies(task_id);

CREATE TABLE IF NOT EXISTS workspace_assistant_child_calls (
    call_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES workspace_assistant_tasks(job_id) ON DELETE CASCADE,
    child_job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    state TEXT NOT NULL CHECK(state IN ('running','succeeded','unknown')),
    tokens INTEGER NOT NULL DEFAULT 0,
    cost REAL NOT NULL DEFAULT 0,
    cost_unknown INTEGER NOT NULL DEFAULT 0,
    active_seconds REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS workspace_assistant_child_calls_task ON workspace_assistant_child_calls(task_id);

CREATE TABLE IF NOT EXISTS workspace_assistant_command_claims (
    step_id TEXT PRIMARY KEY REFERENCES workspace_agent_steps(step_id) ON DELETE CASCADE,
    claim_id TEXT NOT NULL UNIQUE,
    device_id TEXT NOT NULL,
    runtime_epoch TEXT NOT NULL,
    claimed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
