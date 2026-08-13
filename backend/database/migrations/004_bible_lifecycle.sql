-- ============================================================================
-- 迁移 004：Story Bible 资产生命周期
--
-- 规格依据：
-- - 第 10.1 节：三层分层只有 canon / plan / candidate 三个取值。
-- - 第 26.3 节：POST /api/proposals/{id}/reject 与
--   DELETE /api/bible/{asset_type}/{asset_id} 是两个独立动作。
-- - 第 30.5 节：任何涉及删除数据、修改 Canon 的操作都必须先给用户确认。
-- - docs/phase-0-design.md 第 3.10 节：bible_asset_history 是审计数据，
--   任何情况下不因上游变更而丢失。
--
-- ## 为什么需要这张侧表
--
-- Phase 1 的 reject_asset() 只写 history，status 仍是 candidate，
-- 于是被拒绝的提案会继续出现在「待确认提案列表」里。
-- 而规格 10.1 明确只有三个 status 取值，不能加第四个 'rejected'——
-- status 表达的是「这条设定处于哪一层」，与「这条记录还活着吗」是两个维度。
--
-- 因此拆成两个正交维度：
--
--   status     canon / plan / candidate      分层，决定是否影响后续生成
--   lifecycle  active / rejected / deleted   生命周期，决定是否还可见
--
-- ## 为什么软删除而不是硬删除
--
-- bible_assets 是 truth_events.subject_id 与 fact_assertions.entity_id
-- 的上游，两者都是 ON DELETE CASCADE。硬删一个角色资产会静默删掉
-- 关于他的全部 TruthEvent 与 FactAssertion，bible_asset_history 也会
-- 一并消失——审计链断裂，且用户不会收到任何提示。
--
-- 软删除后资产从所有正常查询里消失，但外键关系与历史完整保留，可恢复。
--
-- ## 为什么用侧表而不是 ALTER TABLE ADD COLUMN
--
-- runner.py 要求迁移脚本幂等（脚本执行成功但版本记录失败时会重跑，
-- 见 runner.py 内的说明）。SQLite 没有 ADD COLUMN IF NOT EXISTS，
-- 重跑会因「duplicate column name」整体失败。
-- CREATE TABLE / CREATE VIEW / CREATE INDEX 都支持 IF NOT EXISTS，
-- 侧表方案天然幂等，也完全不改动已有 36 张表的结构与外键图。
-- ============================================================================

-- 只有非 active 的资产才有行。没有行即表示 active——
-- 这样绝大多数资产不占额外空间，且「默认可见」不依赖任何默认值设置。
CREATE TABLE IF NOT EXISTS bible_asset_lifecycle (
    asset_id     TEXT PRIMARY KEY
                 REFERENCES bible_assets(asset_id) ON DELETE CASCADE,
    lifecycle    TEXT NOT NULL CHECK (lifecycle IN ('rejected', 'deleted')),
    -- 为什么拒绝 / 为什么删除。便于日后回溯「当时否掉了什么」。
    reason       TEXT,
    -- 与 Canon 写入同一套来源约束：只能是用户动作或导入，不能是 Agent。
    changed_by   TEXT NOT NULL CHECK (changed_by IN ('user', 'import')),
    changed_at   TEXT NOT NULL
);

-- 正常查询的入口。所有对外读取都走这个视图，而不是在每处 WHERE 里
-- 手写排除条件——漏一处就会让已删除的设定重新进入 Canon 上下文，
-- 这类错误极难发现（规格最高原则 17）。
CREATE VIEW IF NOT EXISTS active_bible_assets AS
SELECT a.*
FROM bible_assets AS a
WHERE NOT EXISTS (
    SELECT 1 FROM bible_asset_lifecycle AS l WHERE l.asset_id = a.asset_id
);

-- 待确认提案列表（规格 26.3 GET /api/projects/{id}/proposals）按
-- (project_id, status) 过滤并按创建时间倒序。已有的
-- idx_bible_project_type_status 是 (project_id, asset_type, status)，
-- 中间少了 asset_type 这一列，status 用不上索引。
CREATE INDEX IF NOT EXISTS idx_bible_project_status
    ON bible_assets(project_id, status, created_at DESC);

-- 回收站列表按 lifecycle 过滤。
CREATE INDEX IF NOT EXISTS idx_bible_lifecycle
    ON bible_asset_lifecycle(lifecycle, changed_at DESC);
