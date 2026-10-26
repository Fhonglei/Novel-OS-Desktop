-- 每项批准与实际产物同事务记录；重试只处理失败项，不重建已保存的候选。
CREATE TABLE IF NOT EXISTS chat_candidate_batch_items (
    request_id TEXT NOT NULL REFERENCES chat_action_requests(request_id) ON DELETE CASCADE,
    item_index INTEGER NOT NULL CHECK(item_index >= 0),
    payload_hash TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('approved','rejected','succeeded','failed')),
    asset_id TEXT REFERENCES bible_assets(asset_id) ON DELETE SET NULL,
    error TEXT,
    PRIMARY KEY(request_id, item_index)
);
