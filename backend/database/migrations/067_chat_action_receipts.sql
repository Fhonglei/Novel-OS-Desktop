-- 批量候选的所有引用与原审批执行状态一起提交，恢复时无需重新猜测产物。
CREATE TABLE IF NOT EXISTS chat_action_receipts (
    request_id TEXT PRIMARY KEY REFERENCES chat_action_requests(request_id) ON DELETE CASCADE,
    result_json TEXT NOT NULL
);
