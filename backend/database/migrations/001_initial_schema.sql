-- Novel OS Desktop 初始 schema
--
-- 规格依据：docs/phase-0-design.md 第 3 项（已获用户确认）。
-- 本脚本必须幂等：全部用 IF NOT EXISTS / INSERT OR IGNORE，
-- 因为迁移执行器在「脚本成功但版本记录失败」的极端情况下会重跑（见 runner.py 注释）。
--
-- 约定：
--   主键统一 TEXT（UUID），导出导入与跨库合并时不会撞号。
--   时间统一 ISO 8601 UTC 字符串，便于直接读库排错。
--   布尔用 INTEGER + CHECK (col IN (0,1))。
--   结构化载荷存 TEXT 的 JSON，由 Pydantic 在应用层校验。

-- ============================================================================
-- 一、模型配置（规格 3.5）
-- ============================================================================

CREATE TABLE IF NOT EXISTS model_providers (
    provider_id       TEXT PRIMARY KEY,
    display_name      TEXT NOT NULL,
    provider_type     TEXT NOT NULL
                      CHECK (provider_type IN ('anthropic','deepseek','openai',
                                               'openai_compatible','local','custom')),
    -- 规格 25.1.1：只存协议加主机，末尾无 / 也无 /v1。
    -- 写入前经 normalize_base_url() 规范化，保存后立即回读校验。
    base_url          TEXT NOT NULL,
    -- 密钥绝不存库（规格 19.1）。这里只存 secrets\ 下 DPAPI 密文文件的引用键，
    -- 以及尾 4 位用于 UI 显示（规格 19.3）。
    api_key_ref       TEXT,
    api_key_last4     TEXT,
    enabled           INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_configs (
    model_config_id       TEXT PRIMARY KEY,
    provider_id           TEXT NOT NULL
                          REFERENCES model_providers(provider_id) ON DELETE CASCADE,
    -- 模型名由用户填写。代码中不得出现任何真实模型名（规格最高原则 15）。
    model_name            TEXT NOT NULL,
    display_name          TEXT,
    context_window        INTEGER NOT NULL,
    max_output_tokens     INTEGER,
    supports_structured   INTEGER NOT NULL DEFAULT 0 CHECK (supports_structured IN (0,1)),
    supports_streaming    INTEGER NOT NULL DEFAULT 0 CHECK (supports_streaming IN (0,1)),
    supports_embedding    INTEGER NOT NULL DEFAULT 0 CHECK (supports_embedding IN (0,1)),
    -- 维度变化必须触发向量索引重建（规格 3.4）。
    embedding_dimensions  INTEGER,
    price_input_per_1m    REAL,
    price_output_per_1m   REAL,
    enabled               INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL,
    UNIQUE (provider_id, model_name)
);

-- 能力槽位。9 个固定值由 CHECK 约束住，新增槽位必须同时改规格 3.1 与本脚本。
CREATE TABLE IF NOT EXISTS capability_bindings (
    capability_slot   TEXT PRIMARY KEY
                      CHECK (capability_slot IN (
                          'conversation_reasoning','setting_structuring','creative_longform',
                          'planning_reasoning','review_reasoning','extraction_structured',
                          'continuity_check','ai_style_detection','embedding')),
    -- 删模型不能连带删掉槽位定义，应变成未绑定状态并阻断相关功能（规格 3.2）。
    model_config_id   TEXT REFERENCES model_configs(model_config_id) ON DELETE SET NULL,
    -- 规格 11.4：每槽位可单独配上下文预算上限。
    context_budget    INTEGER,
    updated_at        TEXT NOT NULL
);

-- Agent 注册表。30 个 agent_id 见规格第 27 章，由 002 迁移预置。
CREATE TABLE IF NOT EXISTS agents (
    agent_id                   TEXT PRIMARY KEY,
    agent_name                 TEXT NOT NULL,
    agent_group                TEXT NOT NULL
                               CHECK (agent_group IN ('planning','writing','review','memory')),
    capability_slot            TEXT NOT NULL
                               REFERENCES capability_bindings(capability_slot),
    requires_structured_output INTEGER NOT NULL DEFAULT 1
                               CHECK (requires_structured_output IN (0,1)),
    requires_streaming         INTEGER NOT NULL DEFAULT 0 CHECK (requires_streaming IN (0,1)),
    allow_user_override        INTEGER NOT NULL DEFAULT 1 CHECK (allow_user_override IN (0,1)),
    max_input_tokens           INTEGER,
    max_output_tokens          INTEGER,
    max_cost                   REAL,
    max_retries                INTEGER NOT NULL DEFAULT 3,
    temperature                REAL,
    top_p                      REAL,
    prompt_version             TEXT NOT NULL DEFAULT 'v1',
    schema_version             TEXT NOT NULL DEFAULT 'v1',
    enabled                    INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1))
);

-- Agent 级模型覆盖（规格 3.2 优先级第 2 级）。留空则继承能力槽位。
CREATE TABLE IF NOT EXISTS agent_model_bindings (
    agent_id          TEXT PRIMARY KEY REFERENCES agents(agent_id) ON DELETE CASCADE,
    model_config_id   TEXT NOT NULL
                      REFERENCES model_configs(model_config_id) ON DELETE CASCADE,
    updated_at        TEXT NOT NULL
);

-- 单次任务临时指定模型（规格 3.2 优先级第 1 级）。
CREATE TABLE IF NOT EXISTS agent_run_overrides (
    override_id       TEXT PRIMARY KEY,
    job_id            TEXT NOT NULL,
    agent_id          TEXT NOT NULL REFERENCES agents(agent_id) ON DELETE CASCADE,
    model_config_id   TEXT NOT NULL
                      REFERENCES model_configs(model_config_id) ON DELETE CASCADE,
    created_at        TEXT NOT NULL,
    UNIQUE (job_id, agent_id)
);

CREATE TABLE IF NOT EXISTS model_test_results (
    test_id           TEXT PRIMARY KEY,
    provider_id       TEXT REFERENCES model_providers(provider_id) ON DELETE CASCADE,
    model_config_id   TEXT REFERENCES model_configs(model_config_id) ON DELETE CASCADE,
    success           INTEGER NOT NULL CHECK (success IN (0,1)),
    latency_ms        INTEGER,
    -- 规格 25.1.1 第 5 条：404 时必须记录实际请求 URL，避免误诊为模型不存在。
    request_url       TEXT,
    http_status       INTEGER,
    error_type        TEXT,
    error_detail      TEXT,
    tested_at         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_model_configs_provider
    ON model_configs(provider_id);
CREATE INDEX IF NOT EXISTS idx_model_test_results_provider
    ON model_test_results(provider_id, tested_at DESC);

-- ============================================================================
-- 二、项目、卷、章节（规格 26.2、29.2）
-- ============================================================================

CREATE TABLE IF NOT EXISTS projects (
    project_id              TEXT PRIMARY KEY,
    title                   TEXT NOT NULL,
    -- 规格 29.2 的项目级创作参数。普通配置，不是 Agent 决策。
    genre                   TEXT NOT NULL DEFAULT 'default',
    target_total_words      INTEGER,
    chapter_target_words    INTEGER NOT NULL DEFAULT 3000,
    chapter_word_tolerance  REAL NOT NULL DEFAULT 0.20,
    scenes_per_chapter_min  INTEGER NOT NULL DEFAULT 2,
    scenes_per_chapter_max  INTEGER NOT NULL DEFAULT 4,
    hook_required           INTEGER NOT NULL DEFAULT 1 CHECK (hook_required IN (0,1)),
    pov_mode                TEXT NOT NULL DEFAULT 'third_limited'
                            CHECK (pov_mode IN ('first','third_limited','third_omniscient')),
    revision_max_rounds     INTEGER NOT NULL DEFAULT 2,
    candidate_count         INTEGER NOT NULL DEFAULT 1,
    chapter_token_budget    INTEGER,
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS volumes (
    volume_id       TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    volume_number   INTEGER NOT NULL,
    title           TEXT NOT NULL,
    summary         TEXT,
    status          TEXT NOT NULL DEFAULT 'planning'
                    CHECK (status IN ('planning','writing','completed','abandoned')),
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE (project_id, volume_number)
);

CREATE TABLE IF NOT EXISTS chapters (
    chapter_id        TEXT PRIMARY KEY,
    volume_id         TEXT NOT NULL REFERENCES volumes(volume_id) ON DELETE CASCADE,
    project_id        TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    chapter_number    INTEGER NOT NULL,
    title             TEXT NOT NULL,
    -- 草稿与已确认正文分开存：草稿不是事实（规格最高原则 13）。
    content           TEXT NOT NULL DEFAULT '',
    draft_content     TEXT,
    chapter_goal      TEXT,
    -- 字数由代码统计，不做成 Agent（规格 7.5、29.3）。
    word_count        INTEGER NOT NULL DEFAULT 0,
    status            TEXT NOT NULL DEFAULT 'planned'
                      CHECK (status IN ('planned','drafting','reviewing','revising',
                                        'awaiting_confirm','committed')),
    summary           TEXT,
    committed_at      TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    UNIQUE (project_id, chapter_number)
);

-- 章节历史版本（规格 26.2 GET /api/chapters/{id}/versions）。
CREATE TABLE IF NOT EXISTS chapter_versions (
    version_id      TEXT PRIMARY KEY,
    chapter_id      TEXT NOT NULL REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    version_number  INTEGER NOT NULL,
    content         TEXT NOT NULL,
    word_count      INTEGER NOT NULL,
    source          TEXT NOT NULL CHECK (source IN ('user','agent','commit','import')),
    source_detail   TEXT,
    created_at      TEXT NOT NULL,
    UNIQUE (chapter_id, version_number)
);

CREATE INDEX IF NOT EXISTS idx_chapters_project_number
    ON chapters(project_id, chapter_number);
CREATE INDEX IF NOT EXISTS idx_chapters_volume
    ON chapters(volume_id, chapter_number);
CREATE INDEX IF NOT EXISTS idx_chapters_status
    ON chapters(project_id, status);
CREATE INDEX IF NOT EXISTS idx_chapter_versions
    ON chapter_versions(chapter_id, version_number DESC);

-- ============================================================================
-- 三、Story Bible 16 类资产（规格第 10 章）
--
-- 单表 + 类型化 JSON 载荷方案，已获用户确认。
-- 各类型的差异字段存 payload，由 Pydantic 按 asset_type 分派校验——
-- 不是「用 JSON 逃避建模」，每类都有严格契约，只是落库形态统一。
-- ============================================================================

CREATE TABLE IF NOT EXISTS bible_assets (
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
    -- 规格 10.1 三层分层。
    status        TEXT NOT NULL DEFAULT 'candidate'
                  CHECK (status IN ('canon','plan','candidate')),
    -- Candidate 提案的来源：任何 Canon 记录都能追溯到「哪个 Agent 在哪次运行中提议」。
    proposed_by_agent   TEXT REFERENCES agents(agent_id),
    proposed_in_run     TEXT,
    canon_since_chapter INTEGER,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

-- 变更历史（规格 26.3）。Canon 写入必须同时写这张表，缺记录视为 bug。
CREATE TABLE IF NOT EXISTS bible_asset_history (
    history_id    TEXT PRIMARY KEY,
    asset_id      TEXT NOT NULL REFERENCES bible_assets(asset_id) ON DELETE CASCADE,
    change_type   TEXT NOT NULL
                  CHECK (change_type IN ('create','update','status_change','delete')),
    old_payload   TEXT,
    new_payload   TEXT,
    old_status    TEXT,
    new_status    TEXT,
    changed_by    TEXT NOT NULL CHECK (changed_by IN ('user','state_manager','import')),
    reason        TEXT,
    chapter_id    TEXT REFERENCES chapters(chapter_id) ON DELETE SET NULL,
    changed_at    TEXT NOT NULL
);

-- 资产标签。用于 Lorebook 标签命中与 Context Builder 检索（规格 11.2）。
CREATE TABLE IF NOT EXISTS asset_tags (
    asset_id  TEXT NOT NULL REFERENCES bible_assets(asset_id) ON DELETE CASCADE,
    tag       TEXT NOT NULL,
    PRIMARY KEY (asset_id, tag)
);

CREATE INDEX IF NOT EXISTS idx_bible_project_type_status
    ON bible_assets(project_id, asset_type, status);
CREATE INDEX IF NOT EXISTS idx_bible_name
    ON bible_assets(project_id, name);
CREATE INDEX IF NOT EXISTS idx_asset_tags_tag
    ON asset_tags(tag);
CREATE INDEX IF NOT EXISTS idx_bible_history_asset
    ON bible_asset_history(asset_id, changed_at DESC);

-- ============================================================================
-- 四、Lorebook（规格 11.1）
--
-- 与 bible_assets 分开：它是注入规则，不是设定本身。
-- ============================================================================

CREATE TABLE IF NOT EXISTS lorebook_entries (
    entry_id     TEXT PRIMARY KEY,
    project_id   TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    title        TEXT NOT NULL,
    content      TEXT NOT NULL,
    weight       INTEGER NOT NULL DEFAULT 100,
    scope        TEXT NOT NULL DEFAULT 'global'
                 CHECK (scope IN ('global','volume','chapter')),
    scope_ref_id TEXT,
    always_on    INTEGER NOT NULL DEFAULT 0 CHECK (always_on IN (0,1)),
    max_tokens   INTEGER,
    enabled      INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
    source_asset_id TEXT REFERENCES bible_assets(asset_id) ON DELETE SET NULL,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lorebook_tags (
    entry_id TEXT NOT NULL REFERENCES lorebook_entries(entry_id) ON DELETE CASCADE,
    tag      TEXT NOT NULL,
    PRIMARY KEY (entry_id, tag)
);

CREATE INDEX IF NOT EXISTS idx_lorebook_project_enabled
    ON lorebook_entries(project_id, enabled, always_on);
CREATE INDEX IF NOT EXISTS idx_lorebook_weight
    ON lorebook_entries(project_id, weight DESC);
CREATE INDEX IF NOT EXISTS idx_lorebook_tags_tag
    ON lorebook_tags(tag);

-- ============================================================================
-- 五、叙事线与三级大纲（规格第 12、13 章）
-- ============================================================================

CREATE TABLE IF NOT EXISTS narrative_lines (
    line_id              TEXT PRIMARY KEY,
    project_id           TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    line_type            TEXT NOT NULL CHECK (line_type IN (
                             'main','sub','open','hidden','character',
                             'romance','faction','foreshadow','payoff')),
    title                TEXT NOT NULL,
    description          TEXT,
    status               TEXT NOT NULL DEFAULT 'not_started'
                         CHECK (status IN ('not_started','active','paused','resolved','abandoned')),
    current_stage        TEXT,
    target_stage         TEXT,
    last_active_chapter  INTEGER,
    -- 规格 12.3：超过这个章数未推进就告警。
    stall_threshold      INTEGER NOT NULL DEFAULT 10,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS narrative_line_links (
    line_id    TEXT NOT NULL REFERENCES narrative_lines(line_id) ON DELETE CASCADE,
    asset_id   TEXT NOT NULL REFERENCES bible_assets(asset_id) ON DELETE CASCADE,
    link_type  TEXT NOT NULL CHECK (link_type IN ('character','foreshadow')),
    PRIMARY KEY (line_id, asset_id)
);

CREATE TABLE IF NOT EXISTS outlines (
    outline_id      TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    level           TEXT NOT NULL CHECK (level IN ('volume','near_term','chapter')),
    volume_id       TEXT REFERENCES volumes(volume_id) ON DELETE CASCADE,
    chapter_id      TEXT REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    covers_from     INTEGER,
    covers_to       INTEGER,
    content         TEXT NOT NULL,
    payload         TEXT NOT NULL DEFAULT '{}',
    status          TEXT NOT NULL DEFAULT 'plan'
                    CHECK (status IN ('canon','plan','candidate')),
    revision        INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_narrative_lines_project
    ON narrative_lines(project_id, status);
CREATE INDEX IF NOT EXISTS idx_narrative_lines_stall
    ON narrative_lines(project_id, status, last_active_chapter);
CREATE INDEX IF NOT EXISTS idx_outlines_project_level
    ON outlines(project_id, level, revision DESC);
