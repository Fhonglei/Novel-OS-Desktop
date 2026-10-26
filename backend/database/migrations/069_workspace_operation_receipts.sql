-- 业务提交后的回执独立保存，HTTP 超时与后续状态读取不能覆盖它。
CREATE TABLE IF NOT EXISTS workspace_assistant_operation_receipts (
    step_id TEXT PRIMARY KEY REFERENCES workspace_agent_steps(step_id) ON DELETE CASCADE,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
