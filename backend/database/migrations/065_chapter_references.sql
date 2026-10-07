-- 参考关联独立于正式设定；任务上下文保存摘录快照。
CREATE TABLE IF NOT EXISTS chapter_references (
    reference_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    chapter_id TEXT NOT NULL REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    document_id TEXT NOT NULL,
    title TEXT NOT NULL,
    excerpt TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    excerpt_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(chapter_id, document_id, excerpt_hash)
);
CREATE INDEX IF NOT EXISTS chapter_references_chapter ON chapter_references(chapter_id);
