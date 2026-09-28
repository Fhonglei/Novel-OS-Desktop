-- 审校版本与完成来源属于可追溯事实；空意见轮也必须保留。
-- 只加旁表，不重建旧表；重放不会覆盖正文、意见或作者决定。
CREATE TABLE IF NOT EXISTS finding_review_provenance (
    review_id TEXT PRIMARY KEY REFERENCES finding_review_rounds(review_id) ON DELETE CASCADE,
    review_batch_id TEXT NOT NULL,
    source_candidate_id TEXT,
    source_draft_hash TEXT NOT NULL,
    revision_round INTEGER NOT NULL CHECK (revision_round >= 0),
    checked_sources TEXT NOT NULL DEFAULT '[]',
    superseded_at TEXT
);

CREATE TABLE IF NOT EXISTS finding_review_members (
    finding_id TEXT PRIMARY KEY REFERENCES findings(finding_id) ON DELETE CASCADE,
    review_id TEXT NOT NULL REFERENCES finding_review_provenance(review_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_finding_review_members_review
    ON finding_review_members(review_id);
