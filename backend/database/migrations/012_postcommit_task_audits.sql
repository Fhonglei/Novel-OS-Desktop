-- ============================================================================
-- 迁移 012：提交后 10 项任务的结构化执行审计（规格第 16 章）
--
-- ## 为什么需要这张表
--
-- 规格第 16 章要求失败项「在 UI 的后台任务面板可见、可手动重跑」，Phase 9
-- 已经能做到状态与失败原因可见，但成功任务实际做了什么只写进了日志文件
-- （`PostcommitService._record_task_note`）。日志不可查询，也无法回答
-- 「第 8 项这次算出的健康快照是什么」「第 10 项记了几条 Canon 变更」。
--
-- 既有表都装不下这份记录：
--
--   - postcommit_tasks（002）没有结果载荷列。`last_error` 在 complete() 时被
--     置 NULL，语义是失败原因；拿它承载成功数据会让「有没有失败」不可判定。
--     SQLite 没有 ADD COLUMN IF NOT EXISTS，加列必须重建，而 001-011 已冻结。
--   - agent_runs（002）的 agent_id 是 agents 注册表外键，contract_version、
--     provider、model_name、capability_slot 全部 NOT NULL。第 1、8、10 项是
--     确定性代码，写进那里必须编造一个 agent 身份，等于把确定性任务显示成
--     Agent 完成的工作（规格 7.5：确定性任务不做成 Agent）。
--   - chapter_metrics（002）主键是 chapter_id，一章一行，且已经是第 6 项节奏
--     数据的落点。它装不下每任务一行，也表达不了同一任务重试多次。
--   - canon_change_decisions（011）记录的是用户裁决，往里写审计会让审计混进
--     Canon 决策链，正是本轮要避免的「审计成为事实源」。
--
-- ## 为什么不重建 postcommit_tasks
--
-- 迁移 009/010 用过「建新表-搬数据-换名」的重建模式，但那两次针对的是
-- bible_assets / findings 的单向门字段。postcommit_tasks 位于 Phase 7/8/9 的
-- 活跃提交路径上：它有 task_type 的 10 值 CHECK、status 的 4 值 CHECK、
-- UNIQUE(chapter_id, task_type)，以及 claim/complete/fail/request_retry 四条
-- 依赖这些约束的状态机。为了加一列结果载荷去重建它，风险远大于加一张侧表。
--
-- ## 这张表不是事实源
--
-- 审计是「执行过程的记录」，不是「小说里的事实」：
--   - 它只被追加，不被回读用于组装 ContextPacket，也不参与 Canon 判定。
--   - 删掉整张表不影响任何 Canon：章节摘要在 chapters、节奏指标在
--     chapter_metrics、Canon 变更在 bible_assets/truth_events/fact_assertions。
--   - 架构守卫（tests/test_phase9_architecture_guards.py）钉住这两条：
--     context_builder.py 与 state_manager.py 都不得读这张表。
--
-- ## 幂等性
--
-- 只有 CREATE TABLE / CREATE INDEX IF NOT EXISTS，无 DROP、无 ADD COLUMN，
-- 重复执行不报错、不丢数据（runner.py 要求迁移幂等）。
--
-- ## 与任务状态转换的对应关系
--
--   outcome='success'  对应 postcommit_tasks 从 running → completed。
--   outcome='failed'   对应 running → failed，error_message 与任务的
--                      last_error 同源。
--   attempt_no         等于该次执行时 postcommit_tasks.attempt_count，
--                      因此 retry 之后会写出一条 attempt_no 更大的新记录，
--                      两次执行可区分。UNIQUE(task_id, attempt_no) 保证
--                      同一次尝试不会重复记两遍。
-- ============================================================================

CREATE TABLE IF NOT EXISTS postcommit_task_audits (
    audit_id       TEXT PRIMARY KEY,
    -- 任务被删除（章节删除级联）时审计一并消失：它是那次执行的附属记录。
    task_id        TEXT NOT NULL REFERENCES postcommit_tasks(task_id) ON DELETE CASCADE,
    -- 冗余存一份 task_type：审计要能独立回答「这条记录是哪一项后处理」，
    -- 不必每次 join 队列表；队列行被级联删掉时也仍能读出类型。
    task_type      TEXT NOT NULL,
    project_id     TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    chapter_id     TEXT NOT NULL REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    outcome        TEXT NOT NULL CHECK (outcome IN ('success','failed')),
    -- 这次执行是该任务的第几次尝试，与 postcommit_tasks.attempt_count 一致。
    attempt_no     INTEGER NOT NULL CHECK (attempt_no >= 1),
    -- 结构化执行结果摘要（JSON 对象），不是自由日志文本。
    summary_json   TEXT NOT NULL DEFAULT '{}',
    -- 实际写入或更新了什么（JSON 对象）：表名 → 受影响的键或行数。
    -- 失败时为 '{}'——失败任务没有写入。
    written_json   TEXT NOT NULL DEFAULT '{}',
    -- 失败原因。成功时必须为 NULL，不允许「成功但带错误」的混合状态。
    error_message  TEXT,
    started_at     TEXT NOT NULL,
    finished_at    TEXT NOT NULL,
    -- 一次尝试只能有一条审计。重复写同一次尝试是 bug，由数据库挡下。
    UNIQUE (task_id, attempt_no),
    -- 成功不得携带失败原因，失败必须给出原因（规格 23.1 不静默失败）。
    CHECK ((outcome = 'success' AND error_message IS NULL)
           OR (outcome = 'failed' AND error_message IS NOT NULL))
);

-- 按任务回看历次尝试（UI 任务面板展开一项时用）。
CREATE INDEX IF NOT EXISTS idx_postcommit_audits_task
    ON postcommit_task_audits(task_id, attempt_no DESC);

-- 按项目/章节查询本章后处理都做了什么。
CREATE INDEX IF NOT EXISTS idx_postcommit_audits_scope
    ON postcommit_task_audits(project_id, chapter_id, finished_at DESC);

-- 按结果筛选（「哪些后处理失败过」）。
CREATE INDEX IF NOT EXISTS idx_postcommit_audits_outcome
    ON postcommit_task_audits(outcome, finished_at DESC);
