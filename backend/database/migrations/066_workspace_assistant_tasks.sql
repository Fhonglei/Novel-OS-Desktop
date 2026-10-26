-- 助手沿用 jobs 的唯一运行状态；下列表只存任务契约、执行占用与操作凭据。
CREATE TABLE IF NOT EXISTS workspace_assistant_tasks (
    job_id TEXT PRIMARY KEY REFERENCES jobs(job_id) ON DELETE CASCADE,
    session_id TEXT NOT NULL REFERENCES chat_sessions(session_id) ON DELETE CASCADE,
    message_id TEXT NOT NULL REFERENCES chat_messages(message_id),
    request_id TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    workflow_kind TEXT NOT NULL DEFAULT 'workspace_assistant',
    schema_version INTEGER NOT NULL DEFAULT 1,
    revision INTEGER NOT NULL DEFAULT 1,
    contract_json TEXT NOT NULL,
    request_json TEXT NOT NULL,
    budget_json TEXT NOT NULL,
    usage_json TEXT NOT NULL DEFAULT '{}',
    configuration_json TEXT NOT NULL DEFAULT '{}',
    waiting_reason TEXT,
    lease_token TEXT,
    runtime_epoch TEXT,
    final_message_id TEXT REFERENCES chat_messages(message_id),
    UNIQUE(session_id, request_id)
);

CREATE TABLE IF NOT EXISTS workspace_assistant_actions (
    task_id TEXT NOT NULL REFERENCES workspace_assistant_tasks(job_id) ON DELETE CASCADE,
    logical_action_id TEXT NOT NULL,
    operation_key TEXT NOT NULL,
    arguments_hash TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    task_revision INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('prepared','awaiting_approval','approved','rejected','unknown','succeeded','failed')),
    result_json TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    PRIMARY KEY(task_id, logical_action_id)
);

CREATE TABLE IF NOT EXISTS workspace_assistant_revisions (
    task_id TEXT NOT NULL REFERENCES workspace_assistant_tasks(job_id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    request_id TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    PRIMARY KEY(task_id, revision),
    UNIQUE(task_id, request_id)
);

-- 独立关联表保持旧步骤兼容，也允许脚本提交后版本登记前中断时重跑迁移。
CREATE TABLE IF NOT EXISTS workspace_assistant_steps (
    step_id TEXT PRIMARY KEY REFERENCES workspace_agent_steps(step_id) ON DELETE CASCADE,
    task_id TEXT NOT NULL REFERENCES workspace_assistant_tasks(job_id) ON DELETE CASCADE,
    logical_action_id TEXT NOT NULL,
    UNIQUE(task_id, logical_action_id)
);
CREATE INDEX IF NOT EXISTS workspace_assistant_steps_task ON workspace_assistant_steps(task_id);
