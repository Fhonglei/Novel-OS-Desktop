-- W16：大纲提案溯源与运行态投影关联。
-- 不复制 bible_assets；该表仍是唯一权威资产层。
-- 全部 DDL 幂等，禁止 ADD COLUMN。

CREATE TABLE IF NOT EXISTS outline_patch_proposals (
    patch_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    request_id TEXT NOT NULL UNIQUE REFERENCES chat_action_requests(request_id) ON DELETE RESTRICT,
    target_status TEXT NOT NULL CHECK (target_status IN ('candidate','plan')),
    patch_json TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    applied_at TEXT
);

CREATE TABLE IF NOT EXISTS outline_asset_projections (
    asset_id TEXT PRIMARY KEY REFERENCES bible_assets(asset_id) ON DELETE CASCADE,
    outline_id TEXT NOT NULL UNIQUE REFERENCES outlines(outline_id) ON DELETE CASCADE,
    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    confirmed_request_id TEXT REFERENCES chat_action_requests(request_id) ON DELETE RESTRICT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS outline_narrative_line_links (
    outline_id TEXT NOT NULL REFERENCES outlines(outline_id) ON DELETE CASCADE,
    line_asset_id TEXT NOT NULL REFERENCES bible_assets(asset_id) ON DELETE RESTRICT,
    role TEXT NOT NULL DEFAULT 'advance',
    PRIMARY KEY (outline_id, line_asset_id)
);

CREATE INDEX IF NOT EXISTS idx_outline_patch_project
    ON outline_patch_proposals(project_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_outline_projection_project
    ON outline_asset_projections(project_id, revision DESC);
CREATE INDEX IF NOT EXISTS idx_outline_line_links_line
    ON outline_narrative_line_links(line_asset_id);
CREATE INDEX IF NOT EXISTS idx_narrative_stall_lookup
    ON bible_assets(project_id, asset_type, status, updated_at);
