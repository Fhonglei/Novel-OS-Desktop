-- ============================================================================
-- 迁移 011：Canon 变更提案的用户决策记录（规格 18.4、26.6、10.1）
--
-- ## 为什么需要这张表
--
-- 规格 18.4 的确认界面要求每一行都能被单独确认或拒绝，且「已确认、已拒绝、
-- 已应用的提案不得重复转换状态」。现有 schema 表达不了这个需求：
--
--   - bible_assets.status 只有 canon/plan/candidate 三档，没有「已被用户拒绝
--     但仍是 candidate」的位置。迁移 004 的 bible_asset_lifecycle 记录的是
--     资产级软删除，不是某一章提交时的逐行决策。
--   - memory_patches 只有 applied 0/1，无法区分「未处理」与「已拒绝」——
--     两者都是 applied=0，界面会把被拒绝的提案继续显示成待确认。
--   - truth_events.status 的 candidate/canon 同理没有 rejected 档，
--     而 CHECK 约束写在迁移 002 里，不能改（Phase 9 硬约束第 4 条）。
--
-- 因此用一张独立的决策表按 (chapter_id, proposal_id) 记录用户裁决，
-- 不触碰任何既有表的结构。proposal_id 由 CommitService 用
-- (kind, source_id, attribute) 算出的稳定摘要，重复 prepare 得到同一个值。
--
-- ## 为什么不是「再加一列」
--
-- SQLite 没有 ADD COLUMN IF NOT EXISTS，加列要走 009 那样的重建模式，
-- 而重建 memory_patches / truth_events 会连带影响 Phase 7、8 的既有路径。
-- 侧表只增不改，风险面最小，也符合迁移 004 已经用过的做法。
--
-- ## 幂等性
--
-- 只有 CREATE TABLE / CREATE INDEX IF NOT EXISTS，无 DROP、无 ADD COLUMN，
-- 重复执行不报错、不丢数据（runner.py 要求迁移幂等）。
--
-- ## 状态语义
--
--   confirmed  用户在确认界面勾选并提交。只有这一档允许进入 Canon 提交。
--   rejected   用户显式拒绝。绝不写 Canon，且不再出现在待确认列表。
--   applied    已随某次 commit_chapter 事务写入 Canon，带 committed_chapter_id。
--
-- 允许的转换只有 confirmed → applied。rejected 与 applied 是终态：
-- 重复转换必须由 CommitService 拒绝并返回 409（规格 26.6 的冲突语义）。
-- ============================================================================

CREATE TABLE IF NOT EXISTS canon_change_decisions (
    decision_id   TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    chapter_id    TEXT NOT NULL REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    -- CommitService 算出的稳定提案标识，同一提案重复 prepare 保持不变。
    proposal_id   TEXT NOT NULL,
    -- 提案来源类别，与 schemas/commit.py 的 CanonChangeProposal.kind 对齐。
    kind          TEXT NOT NULL CHECK (kind IN (
                      'asset','truth_event','fact_assertion','memory_patch')),
    -- 来源行主键（asset_id / event_id / patch_id）。
    source_id     TEXT NOT NULL,
    decision      TEXT NOT NULL CHECK (decision IN ('confirmed','rejected','applied')),
    reason        TEXT,
    decided_at    TEXT NOT NULL,
    -- 写入 Canon 时所属的章节提交，未应用时为 NULL。
    committed_chapter_id TEXT REFERENCES chapters(chapter_id) ON DELETE SET NULL,
    -- 同一章同一提案只能有一条决策，靠它把重复确认挡在数据库层。
    UNIQUE (chapter_id, proposal_id)
);

CREATE INDEX IF NOT EXISTS idx_canon_decisions_chapter
    ON canon_change_decisions(chapter_id, decision);
CREATE INDEX IF NOT EXISTS idx_canon_decisions_project
    ON canon_change_decisions(project_id, decision, decided_at DESC);
