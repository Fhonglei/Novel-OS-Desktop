-- 操作记录独立于小说事实；服务重启后仍能核对实际执行结果。
CREATE TABLE IF NOT EXISTS workspace_agent_steps (
    step_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES chat_sessions(session_id) ON DELETE CASCADE,
    turn_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    title TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    status TEXT NOT NULL,
    result_json TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS workspace_agent_steps_session ON workspace_agent_steps(session_id, created_at);

CREATE TABLE IF NOT EXISTS workspace_agent_attachments (
    attachment_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES chat_sessions(session_id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    stored_path TEXT NOT NULL,
    content_type TEXT NOT NULL,
    bytes INTEGER NOT NULL
);
