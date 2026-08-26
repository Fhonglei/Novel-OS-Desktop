-- 017：给 jobs.job_type 加 chapter_continue 与 chapter_summarize
--
-- ## 为什么必须重建整张表
--
-- `jobs.job_type` 有 CHECK 约束（迁移 002 第 109 行），锁死在九个值里。
-- SQLite 改不了 CHECK：没有 `ALTER TABLE ... DROP CONSTRAINT`，也没有
-- `ALTER COLUMN`。要加枚举值只能「建新表 + 复制数据 + 删旧表 + 改名」。
--
-- 这与迁移 009、010 重建 `bible_assets` 是同一套模式。那两次是为了加 NOT NULL
-- 的基表列，这一次是为了放宽 CHECK ——**只改约束，不加列不删列**，所以复制那句
-- SELECT 是逐列对齐的完整列表，比 009 更简单。
--
-- ## 为什么开头要关外键（实测结论，这是本迁移最危险的一处）
--
-- `PRAGMA foreign_keys=ON` 是连接级设置，`connection.py` 的 `_configure` 给每个
-- 连接都设了它，迁移走的 `execute_script` 也在这个连接上。
--
-- 在这个状态下 `DROP TABLE jobs` **会触发 8 张引用表的 ON DELETE CASCADE**：
-- `workflow_checkpoints`、`agent_runs`、`context_packets`、`findings`、
-- `revision_patches`、`chat_messages` 等等。实测行为：
--
--   删表前 子表 1 行 → 删表后 子表 0 行 → PRAGMA foreign_key_check 报干净
--
-- 最后那一句是这个坑真正致命的地方：**子表的行没了，于是也就没有违规可报**。
-- 完整性检查通不出任何问题，用户的运行记录、检查点、审校意见与待确认补丁
-- 全部静默消失，而且没有任何征兆。
--
-- 脚本开头 `PRAGMA foreign_keys=OFF` 之后实测：子表行完好、新枚举可写入、
-- 非法值仍被拦、结尾恢复 ON 之后连接级开关回到 1。这是 SQLite 官方文档给出的
-- 表重建标准步骤，不是绕过约束的手段——重建期间父表短暂不存在，
-- 外键检查必然会误判。
--
-- ## 重复执行安全
--
-- `runner.py` 的重跑窗口是「脚本执行成功但版本记录失败」。本脚本重跑时：
-- 新表已存在（IF NOT EXISTS 跳过）→ 从当前 jobs 复制全部行（INSERT OR IGNORE
-- 按主键去重）→ 删旧表 → 改名。因为不涉及新列，复制是全字段无损的，
-- 重跑不会像 009 那样把新列回落到默认值。这是本轮比 009 干净的地方。
--
-- 唯一要求是复制语句里的列清单必须与两侧 schema 都对得上——本迁移前后
-- 列集合完全相同，所以这一条自动成立。
--
-- ## 两个新值为什么叫 chapter_* 而不是 selection_*
--
--   chapter_continue    从光标处续写。对象是**光标位置加前文**，不是一段选区。
--   chapter_summarize   总结整章或选区，产出章节摘要。
--
-- 命名跟着「操作对象」走，与已有的 `chapter_generate` / `chapter_review` /
-- `chapter_revise` 同一族。不叫 `selection_continue`：那会暗示它像另外三个
-- selection 操作一样吃一段选区，而续写吃的是光标之前的上下文——名字里就把
-- 这个区别说清，比在文档里解释可靠。

-- ============================================================================

-- 重建期间必须关外键，否则 DROP TABLE 会级联清空 8 张引用表。见文件头。
PRAGMA foreign_keys=OFF;

CREATE TABLE IF NOT EXISTS jobs_017_new (
    job_id          TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    chapter_id      TEXT REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    -- 本迁移的全部目的：末尾两个值是新加的，其余九个与迁移 002 逐字相同。
    job_type        TEXT NOT NULL CHECK (job_type IN (
                        'chapter_generate','chapter_review','chapter_revise',
                        'selection_polish','selection_rewrite','selection_expand',
                        'chat_message','memory_extract','import',
                        'chapter_continue','chapter_summarize')),
    status          TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
                        'pending','running','paused','awaiting_user',
                        'completed','failed','cancelled')),
    current_node    TEXT,
    -- LangGraph 的 thread_id。一个 job 对应一个 thread。
    thread_id       TEXT NOT NULL UNIQUE,
    progress_note   TEXT,
    error_type      TEXT,
    error_detail    TEXT,
    -- 预算控制（规格 8.3 循环终止条件）。
    tokens_used     INTEGER NOT NULL DEFAULT 0,
    cost_used       REAL NOT NULL DEFAULT 0,
    revision_round  INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    finished_at     TEXT
);

-- 逐列对齐的完整复制。列集合前后相同，所以这句在旧表与新表两种 schema 上
-- 都合法，重复执行不会因为列不存在而失败。
INSERT OR IGNORE INTO jobs_017_new (
    job_id, project_id, chapter_id, job_type, status, current_node, thread_id,
    progress_note, error_type, error_detail, tokens_used, cost_used,
    revision_round, created_at, updated_at, finished_at
)
SELECT
    job_id, project_id, chapter_id, job_type, status, current_node, thread_id,
    progress_note, error_type, error_detail, tokens_used, cost_used,
    revision_round, created_at, updated_at, finished_at
FROM jobs;

DROP TABLE IF EXISTS jobs;
ALTER TABLE jobs_017_new RENAME TO jobs;

-- DROP TABLE 连带删掉建在该表上的索引，两个都要重建（迁移 002 建的）。
CREATE INDEX IF NOT EXISTS idx_jobs_unfinished
    ON jobs(status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_project
    ON jobs(project_id, created_at DESC);

PRAGMA foreign_keys=ON;
