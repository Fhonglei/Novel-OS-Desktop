-- 隐藏只影响日常列表，作品与所有关联数据仍保留，可随时恢复。
-- 使用旁表让迁移可重放；未记录的作品默认显示。
CREATE TABLE IF NOT EXISTS project_visibility (
    project_id TEXT PRIMARY KEY REFERENCES projects(project_id) ON DELETE CASCADE,
    is_hidden INTEGER NOT NULL DEFAULT 0 CHECK (is_hidden IN (0, 1))
);
