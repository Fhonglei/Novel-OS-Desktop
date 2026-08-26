-- ============================================================================
-- 迁移 009：W24 三个单向门字段
--
-- 规格依据：
-- - 增补文档附录 A.1：三个「必须在写第一章之前定完」的字段。
-- - 任务 2a：bible_assets.origin
-- - 任务 2b：bible_assets.protagonist_knows_from_chapter
-- - 任务 2c：findings.finding_kind
--
-- ## 为什么用重建模式而不是 ADD COLUMN
--
-- runner.py 要求迁移幂等（脚本执行成功但版本记录失败时会重跑）。
-- SQLite 没有 ADD COLUMN IF NOT EXISTS，重跑会因 duplicate column name
-- 整体失败。因此用「建新表 + 复制数据 + 改名」重建。
--
-- ## 重建模式的幂等边界（实测结论，必须如实记录）
--
-- 本脚本重复执行：不报错、不产生重复行、最终 schema 正确。
--
-- 但有一个静态 SQL 无法消除的边界：`DROP TABLE` 在 SQLite 里无法条件化
-- （没有 IF-branch，`RAISE` 只能用在触发器里），因此**再次裸执行本脚本**
-- 会把当前 bible_assets 丢弃重建，两个新列回落到默认值
-- （origin='generated'、认知标记=NULL）。
--
-- 这个边界在真实路径上不会被触发：
--   1. migrate() 只执行 schema_migrations 里没有记录的版本，已应用的迁移
--      不会重跑（runner.py 的 pending 计算）。
--   2. runner.py 注明的唯一重跑窗口是「脚本成功但版本记录失败」，
--      那发生在同一次启动的迁移阶段，此时应用还没写过任何 origin 值。
--
-- 之所以不改成侧表（像 004 那样）：origin 必须是 NOT NULL + CHECK 的
-- **基表列**（任务 2a 的硬要求），侧表做不到基表级约束。
--
-- ## origin 的四取值语义（增补文档 10.4.2）
--
--   imported     用户直接导入或手写的设定。优先级最高，系统不得因为
--                「推理结果更自洽」而改写它。
--   inferred     系统从其他设定推导出来的。只能基于 imported 或已确认
--                canon 推导，不得基于另一条未确认的 inferred（防漂移放大）。
--   generated    Agent 生成并经用户确认的。历史条目一律取这个值——
--                迁移前没有该字段，无法区分，只能标成最中性的来源。
--   user_edited  用户手工改过的。
--
-- ## protagonist_knows_from_chapter 的形状与取值语义
--
--   整数 N (>=1)  从第 N 章起主角已知这条设定
--   NULL          主角未知，或该设定对「主角是否知道」不适用
--
-- 选整数而不是布尔：认知状态是随剧情推进变化的时点状态，
-- 布尔无法回答「第 12 章时主角知不知道」——那是本字段存在的唯一理由
-- （增补文档附录 A.2）。
--
-- NULL 同时承载「未知」与「不适用」：正文写手组装上下文时只需要一个
-- 二元判断——这条 Canon 能不能进主角视角。两种情况的答案都是「不能」，
-- 因此不需要在本轮区分。若 Phase 8 的上下文过滤需要区分（例如要把
-- 「不适用」的世界规则也注入给写手，只挡「主角未知」的反派动机），
-- 可以约定 0 表示「不适用」、正整数表示「从第 N 章起已知」、
-- NULL 表示「明确未知」——CHECK 约束已为此留出空间
-- （当前约束是 NULL OR >= 1，放宽到 >= 0 是向后兼容的改动）。
-- ============================================================================

-- ----------------------------------------------------------------------------
-- Part 1：bible_assets 重建（origin + protagonist_knows_from_chapter）
-- ----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS bible_assets_w24_new (
    asset_id      TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    asset_type    TEXT NOT NULL CHECK (asset_type IN (
                      'character','character_relation','character_knowledge',
                      'location','faction','world_rule','item','term',
                      'timeline_event','foreshadow','narrative_line','redline',
                      'style_profile','author_preference','outline','reference')),
    name          TEXT NOT NULL,
    summary       TEXT,
    payload       TEXT NOT NULL DEFAULT '{}',
    status        TEXT NOT NULL DEFAULT 'candidate'
                  CHECK (status IN ('canon','plan','candidate')),
    proposed_by_agent   TEXT REFERENCES agents(agent_id),
    proposed_in_run     TEXT,
    canon_since_chapter INTEGER,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    origin        TEXT NOT NULL DEFAULT 'generated'
                  CHECK (origin IN ('imported','inferred','generated','user_edited')),
    protagonist_knows_from_chapter INTEGER CHECK (
        protagonist_knows_from_chapter IS NULL
        OR protagonist_knows_from_chapter >= 1
    )
);

-- 只列旧列：这份 SELECT 在「旧 schema」与「新 schema」两种源表上都合法，
-- 因此重复执行不会因为列不存在而报错。
INSERT OR IGNORE INTO bible_assets_w24_new (
    asset_id, project_id, asset_type, name, summary, payload,
    status, proposed_by_agent, proposed_in_run, canon_since_chapter,
    created_at, updated_at
)
SELECT
    asset_id, project_id, asset_type, name, summary, payload,
    status, proposed_by_agent, proposed_in_run, canon_since_chapter,
    created_at, updated_at
FROM bible_assets;

-- 视图必须先删：它引用 bible_assets，表被 DROP 之后视图变成悬空定义，
-- SQLite 会在同一批脚本的后续语句上报
-- 「error in view active_bible_assets: no such table: main.bible_assets」
-- （实测，本轮第一版就踩了这个顺序坑）。
DROP VIEW IF EXISTS active_bible_assets;

DROP TABLE IF EXISTS bible_assets;
ALTER TABLE bible_assets_w24_new RENAME TO bible_assets;

-- DROP TABLE 会连带删掉建在该表上的索引，因此三个索引必须重建
-- （001 建了前两个，004 建了第三个）。
CREATE INDEX IF NOT EXISTS idx_bible_project_type_status
    ON bible_assets(project_id, asset_type, status);
CREATE INDEX IF NOT EXISTS idx_bible_project_name
    ON bible_assets(project_id, name);
CREATE INDEX IF NOT EXISTS idx_bible_project_status
    ON bible_assets(project_id, status, created_at DESC);

-- 视图定义里 `a.*` 会在建视图时展开成当时的列清单，
-- 因此重建表之后必须重建视图，否则视图仍按旧列清单取数。
DROP VIEW IF EXISTS active_bible_assets;
CREATE VIEW active_bible_assets AS
SELECT a.*
FROM bible_assets AS a
WHERE NOT EXISTS (
    SELECT 1 FROM bible_asset_lifecycle AS l WHERE l.asset_id = a.asset_id
);

-- 按 origin 反查（「哪些设定是我自己写的」）与按认知状态过滤上下文
-- （Phase 8 的正文写手组装）都需要索引。
CREATE INDEX IF NOT EXISTS idx_bible_origin
    ON bible_assets(project_id, origin);
CREATE INDEX IF NOT EXISTS idx_bible_protagonist_knows
    ON bible_assets(project_id, protagonist_knows_from_chapter);

-- ----------------------------------------------------------------------------
-- Part 2：findings 重建（finding_kind）
--
-- 与 severity 完全正交（增补文档 4.3）：severity 的 blocker/major/minor
-- 三档一个不动——8.3 的「连续两轮 blocker 未下降」拿它算数。
-- ----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS findings_w24_new (
    finding_id     TEXT PRIMARY KEY,
    job_id         TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    chapter_id     TEXT REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    source_agent   TEXT NOT NULL REFERENCES agents(agent_id),
    category       TEXT NOT NULL CHECK (category IN (
                       'logic','character','pacing','style','fact',
                       'redline','ai_style','naming')),
    severity       TEXT NOT NULL CHECK (severity IN ('blocker','major','minor')),
    finding_kind   TEXT NOT NULL DEFAULT 'defect'
                   CHECK (finding_kind IN ('defect','flat')),
    span_start     INTEGER,
    span_end       INTEGER,
    description    TEXT NOT NULL,
    evidence       TEXT,
    suggestion     TEXT,
    auto_fixable   INTEGER NOT NULL DEFAULT 0 CHECK (auto_fixable IN (0,1)),
    resolved       INTEGER NOT NULL DEFAULT 0 CHECK (resolved IN (0,1)),
    revision_round INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL
);

INSERT OR IGNORE INTO findings_w24_new (
    finding_id, job_id, chapter_id, source_agent,
    category, severity, span_start, span_end,
    description, evidence, suggestion,
    auto_fixable, resolved, revision_round, created_at
)
SELECT
    finding_id, job_id, chapter_id, source_agent,
    category, severity, span_start, span_end,
    description, evidence, suggestion,
    auto_fixable, resolved, revision_round, created_at
FROM findings;

DROP TABLE IF EXISTS findings;
ALTER TABLE findings_w24_new RENAME TO findings;

CREATE INDEX IF NOT EXISTS idx_findings_job_severity
    ON findings(job_id, severity, resolved);
-- 「本轮有几条平庸问题」是 B2 达标判定的输入，需要独立索引。
CREATE INDEX IF NOT EXISTS idx_findings_job_kind
    ON findings(job_id, finding_kind, resolved);
