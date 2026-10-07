-- 不为历史摘要补造证据。无旁表记录的摘要仍可查看，但不可用于后续写作。
CREATE TABLE IF NOT EXISTS chapter_summary_evidence (
    chapter_id TEXT PRIMARY KEY REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    source_content_hash TEXT NOT NULL,
    summary_hash TEXT NOT NULL,
    memory_text TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    verification_version TEXT NOT NULL,
    verified_at TEXT NOT NULL
);
