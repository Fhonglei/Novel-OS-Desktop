-- 候选事实是某一稿件版本的一轮审稿结果；空结果也必须能够替换上一轮。
CREATE TABLE IF NOT EXISTS fact_review_rounds (
    round_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    chapter_id TEXT NOT NULL REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    draft_hash TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 0 CHECK (active IN (0, 1)),
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_fact_review_current ON fact_review_rounds(chapter_id) WHERE active = 1;
CREATE INDEX IF NOT EXISTS idx_fact_review_chapter ON fact_review_rounds(chapter_id, created_at);
CREATE TABLE IF NOT EXISTS fact_review_events (
    round_id TEXT NOT NULL REFERENCES fact_review_rounds(round_id) ON DELETE CASCADE,
    event_id TEXT NOT NULL REFERENCES truth_events(event_id) ON DELETE CASCADE,
    PRIMARY KEY (round_id, event_id)
);
CREATE TABLE IF NOT EXISTS fact_review_conflicts (
    round_id TEXT NOT NULL REFERENCES fact_review_rounds(round_id) ON DELETE CASCADE,
    conflict_id TEXT NOT NULL REFERENCES fact_conflicts(conflict_id) ON DELETE CASCADE,
    PRIMARY KEY (round_id, conflict_id)
);

-- 历史冲突留作审计，故事健康与提交后统计只计算当前完整轮次。
CREATE VIEW IF NOT EXISTS active_fact_conflicts AS
SELECT c.* FROM fact_conflicts c
WHERE NOT EXISTS (SELECT 1 FROM fact_review_rounds r WHERE r.chapter_id = c.chapter_id)
   OR EXISTS (SELECT 1 FROM fact_review_rounds r
              JOIN fact_review_conflicts rc ON rc.round_id = r.round_id
              WHERE r.active = 1 AND rc.conflict_id = c.conflict_id);
