-- 换候选会让旧稿意见失去适用对象，但不等于作者已经解决了这些问题。
-- 旁表可安全重放，不重建已有表，不改 resolved 或正文；理由同迁移 023。
CREATE TABLE IF NOT EXISTS finding_supersessions (
    finding_id        TEXT PRIMARY KEY REFERENCES findings(finding_id) ON DELETE CASCADE,
    superseded_at     TEXT NOT NULL,
    superseded_reason TEXT NOT NULL
);

-- 只有完整审校轮才写入。空轮同样有标识，旧轮重放不会覆盖较新的意见。
CREATE TABLE IF NOT EXISTS finding_review_rounds (
    review_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    chapter_id TEXT NOT NULL REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    completed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_finding_review_rounds_job
    ON finding_review_rounds(job_id);
