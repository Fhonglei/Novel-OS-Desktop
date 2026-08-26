-- ============================================================================
-- 迁移 010：E1 CraftReference 资产类型
--
-- 只扩展 bible_assets.asset_type CHECK，不修改 001-009。
-- SQLite 无法直接 ALTER CHECK，采用表重建。迁移 runner 只执行未记录版本，
-- 因此正常重复调用不会再次执行本脚本；脚本本身保留 IF EXISTS/IF NOT EXISTS。
--
-- 重建期间暂时关闭当前 SQLite 连接的外键检查。所有引用表仍保留原定义，
-- 替换完成后通过 PRAGMA foreign_key_check 由测试验证引用完整性。
-- ============================================================================

PRAGMA foreign_keys = OFF;

CREATE TABLE IF NOT EXISTS bible_assets_w28_new (
    asset_id      TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    asset_type    TEXT NOT NULL CHECK (asset_type IN (
                      'character','character_relation','character_knowledge',
                      'location','faction','world_rule','item','term',
                      'timeline_event','foreshadow','narrative_line','redline',
                      'style_profile','author_preference','outline','reference',
                      'craft_reference')),
    name          TEXT NOT NULL,
    summary       TEXT,
    payload       TEXT NOT NULL DEFAULT '{}',
    status        TEXT NOT NULL DEFAULT 'candidate'
                  CHECK (status IN ('canon','plan','candidate')),
    proposed_by_agent   TEXT REFERENCES agents(agent_id),
    proposed_in_run    TEXT,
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

INSERT OR IGNORE INTO bible_assets_w28_new (
    asset_id, project_id, asset_type, name, summary, payload, status,
    proposed_by_agent, proposed_in_run, canon_since_chapter,
    created_at, updated_at, origin, protagonist_knows_from_chapter
)
SELECT
    asset_id, project_id, asset_type, name, summary, payload, status,
    proposed_by_agent, proposed_in_run, canon_since_chapter,
    created_at, updated_at, origin, protagonist_knows_from_chapter
FROM bible_assets;

DROP VIEW IF EXISTS active_bible_assets;
DROP TABLE IF EXISTS bible_assets;
ALTER TABLE bible_assets_w28_new RENAME TO bible_assets;

CREATE INDEX IF NOT EXISTS idx_bible_project_type_status
    ON bible_assets(project_id, asset_type, status);
CREATE INDEX IF NOT EXISTS idx_bible_project_name
    ON bible_assets(project_id, name);
CREATE INDEX IF NOT EXISTS idx_bible_project_status
    ON bible_assets(project_id, status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_bible_origin
    ON bible_assets(project_id, origin);
CREATE INDEX IF NOT EXISTS idx_bible_protagonist_knows
    ON bible_assets(project_id, protagonist_knows_from_chapter);
CREATE INDEX IF NOT EXISTS idx_narrative_stall_lookup
    ON bible_assets(project_id, asset_type, status, updated_at);

CREATE VIEW active_bible_assets AS
SELECT a.*
FROM bible_assets AS a
WHERE NOT EXISTS (
    SELECT 1 FROM bible_asset_lifecycle AS l WHERE l.asset_id = a.asset_id
);

PRAGMA foreign_keys = ON;
