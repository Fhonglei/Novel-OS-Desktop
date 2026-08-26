-- Migration 007: 添加 current_progress_chapter 字段
-- 用于对话模式时记录当前进度章号，支持红线解析

ALTER TABLE projects ADD COLUMN current_progress_chapter INTEGER DEFAULT 1;

-- 说明：
-- - current_progress_chapter 表示当前创作进度所在的章节号
-- - 对话模式（chapter_id=None）时，用此字段确定红线解析的章节范围
-- - 默认值 1，表示尚未开始或在第一章
