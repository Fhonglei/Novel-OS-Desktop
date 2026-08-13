-- 事实级校验、工作流检查点、审计与派生索引
--
-- 规格依据：docs/phase-0-design.md 第 3.6 到 3.9 项。
-- 幂等：全部 IF NOT EXISTS。

-- ============================================================================
-- 六、TruthEvent 与 FactAssertion（规格第 14 章）
--
-- 长篇不崩的关键。不能只靠语义检索判断矛盾。
-- ============================================================================

CREATE TABLE IF NOT EXISTS truth_events (
    event_id          TEXT PRIMARY KEY,
    project_id        TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    chapter_id        TEXT NOT NULL REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    scene_index       INTEGER,
    event_type        TEXT NOT NULL CHECK (event_type IN (
                          'state_change','relation_change','item_gained','item_lost',
                          'info_learned','death','location_move','power_up','oath','betrayal')),
    subject_id        TEXT NOT NULL REFERENCES bible_assets(asset_id) ON DELETE CASCADE,
    object_id         TEXT REFERENCES bible_assets(asset_id) ON DELETE SET NULL,
    predicate         TEXT NOT NULL,
    value_before      TEXT,
    value_after       TEXT,
    timeline_position INTEGER,
    confidence        REAL NOT NULL DEFAULT 1.0,
    -- 正文中的字符区间，用于点回原文。
    source_span_start INTEGER,
    source_span_end   INTEGER,
    -- 草稿提取的事件先落 candidate，用户在 Canon 变更确认界面勾选后才转 canon。
    -- 未确认的事件不参与冲突检测，否则草稿里的错误事实会污染事实网关。
    status            TEXT NOT NULL DEFAULT 'candidate'
                      CHECK (status IN ('canon','candidate')),
    created_at        TEXT NOT NULL
);

-- 因果链。规格 14.1 的 caused_by 是 event_id 数组，
-- 用连接表实现，便于双向追溯「这个事件导致了什么」。
CREATE TABLE IF NOT EXISTS truth_event_causes (
    event_id        TEXT NOT NULL REFERENCES truth_events(event_id) ON DELETE CASCADE,
    caused_by_id    TEXT NOT NULL REFERENCES truth_events(event_id) ON DELETE CASCADE,
    PRIMARY KEY (event_id, caused_by_id)
);

CREATE TABLE IF NOT EXISTS fact_assertions (
    assertion_id        TEXT PRIMARY KEY,
    project_id          TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    entity_id           TEXT NOT NULL REFERENCES bible_assets(asset_id) ON DELETE CASCADE,
    -- 如 所在位置 / 是否存活 / 修为等级 / 是否知道真实血脉。
    attribute           TEXT NOT NULL,
    value               TEXT NOT NULL,
    valid_from_chapter  INTEGER NOT NULL,
    -- NULL 表示仍然有效。这是时间旅行查询的关键：
    -- 「第 N 章时这个角色在哪」= valid_from <= N AND (valid_to IS NULL OR valid_to > N)。
    valid_to_chapter    INTEGER,
    status              TEXT NOT NULL DEFAULT 'candidate'
                        CHECK (status IN ('canon','candidate')),
    created_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fact_assertion_sources (
    assertion_id  TEXT NOT NULL REFERENCES fact_assertions(assertion_id) ON DELETE CASCADE,
    event_id      TEXT NOT NULL REFERENCES truth_events(event_id) ON DELETE CASCADE,
    PRIMARY KEY (assertion_id, event_id)
);

-- 冲突记录。规格 14.4：用户可手动标记为「有意为之」，记录例外原因后不再告警。
CREATE TABLE IF NOT EXISTS fact_conflicts (
    conflict_id       TEXT PRIMARY KEY,
    project_id        TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    chapter_id        TEXT NOT NULL REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    -- 规格 14.3 的 9 类可检测问题。
    conflict_type     TEXT NOT NULL CHECK (conflict_type IN (
                          'dead_revived','item_lost_but_used','character_in_two_places',
                          'knows_forbidden_info','power_regression','relation_without_cause',
                          'oath_or_redline_violated','timeline_contradiction',
                          'foreshadow_already_paid')),
    severity          TEXT NOT NULL CHECK (severity IN ('blocker','major','minor')),
    description       TEXT NOT NULL,
    new_event_id      TEXT REFERENCES truth_events(event_id) ON DELETE CASCADE,
    existing_assertion_id TEXT REFERENCES fact_assertions(assertion_id) ON DELETE CASCADE,
    resolution        TEXT NOT NULL DEFAULT 'open'
                      CHECK (resolution IN ('open','intentional','fixed','ignored')),
    resolution_reason TEXT,
    resolved_at       TEXT,
    created_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_truth_events_chapter
    ON truth_events(chapter_id, scene_index);
CREATE INDEX IF NOT EXISTS idx_truth_events_subject
    ON truth_events(project_id, subject_id, status);
-- 事实查询主索引：按实体 + 属性 + 有效区间。
CREATE INDEX IF NOT EXISTS idx_fact_assertions_lookup
    ON fact_assertions(project_id, entity_id, attribute, valid_from_chapter);
CREATE INDEX IF NOT EXISTS idx_fact_assertions_active
    ON fact_assertions(project_id, entity_id, valid_to_chapter);
CREATE INDEX IF NOT EXISTS idx_fact_conflicts_open
    ON fact_conflicts(project_id, resolution, severity);

-- ============================================================================
-- 七、任务与工作流检查点（规格 9.2、9.6、26.5）
-- ============================================================================

CREATE TABLE IF NOT EXISTS jobs (
    job_id          TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    chapter_id      TEXT REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    job_type        TEXT NOT NULL CHECK (job_type IN (
                        'chapter_generate','chapter_review','chapter_revise',
                        'selection_polish','selection_rewrite','selection_expand',
                        'chat_message','memory_extract','import')),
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

-- 自定义 Checkpointer 的落地表（规格 9.6）。
-- 不用 langgraph-checkpoint-sqlite 的默认表结构：检查点必须和章节、任务、
-- 运行日志在同一个 SQLite 文件、同一套事务里，否则崩溃恢复会不一致。
CREATE TABLE IF NOT EXISTS workflow_checkpoints (
    thread_id            TEXT NOT NULL,
    checkpoint_ns        TEXT NOT NULL DEFAULT '',
    checkpoint_id        TEXT NOT NULL,
    parent_checkpoint_id TEXT,
    -- LangGraph 的 serde.dumps_typed() 返回 (type_str, bytes)，
    -- msgpack 分支是二进制，所以用 BLOB 而非 TEXT。
    checkpoint_type      TEXT NOT NULL,
    checkpoint_blob      BLOB NOT NULL,
    metadata_type        TEXT NOT NULL,
    metadata_blob        BLOB NOT NULL,
    -- 业务关联：把检查点和章节绑在一起，这是规格 9.6 的理由所在。
    job_id               TEXT REFERENCES jobs(job_id) ON DELETE CASCADE,
    created_at           TEXT NOT NULL,
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
);

-- put_writes 的落地表。
-- idx 允许负数：LangGraph 的 WRITES_IDX_MAP 用 -1..-4 表示
-- ERROR / SCHEDULED / INTERRUPT / RESUME 这些特殊写入，
-- 每个 Checkpointer 实现都必须照用，否则特殊写入会和普通写入撞主键。
CREATE TABLE IF NOT EXISTS workflow_checkpoint_writes (
    thread_id      TEXT NOT NULL,
    checkpoint_ns  TEXT NOT NULL DEFAULT '',
    checkpoint_id  TEXT NOT NULL,
    task_id        TEXT NOT NULL,
    idx            INTEGER NOT NULL,
    channel        TEXT NOT NULL,
    value_type     TEXT NOT NULL,
    value_blob     BLOB,
    task_path      TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL,
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
);

CREATE INDEX IF NOT EXISTS idx_jobs_unfinished
    ON jobs(status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_project
    ON jobs(project_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_checkpoints_thread
    ON workflow_checkpoints(thread_id, checkpoint_ns, checkpoint_id DESC);
CREATE INDEX IF NOT EXISTS idx_checkpoints_job
    ON workflow_checkpoints(job_id);

-- ============================================================================
-- 八、Agent 运行记录、ContextPacket、Findings、Patch（规格 3.6、17 章）
-- ============================================================================

CREATE TABLE IF NOT EXISTS agent_runs (
    run_id            TEXT PRIMARY KEY,
    job_id            TEXT REFERENCES jobs(job_id) ON DELETE CASCADE,
    -- agents 是预置注册表，不删，因此这里不加级联。
    agent_id          TEXT NOT NULL REFERENCES agents(agent_id),
    node_name         TEXT,
    -- 规格 17.1 统一信封 + 3.6 运行记录字段。
    contract_version  TEXT NOT NULL,
    schema_version    TEXT NOT NULL,
    prompt_version    TEXT NOT NULL,
    provider          TEXT NOT NULL,
    model_name        TEXT NOT NULL,
    -- 历史运行记录必须保留，即使模型配置已删。
    model_config_id   TEXT REFERENCES model_configs(model_config_id) ON DELETE SET NULL,
    capability_slot   TEXT NOT NULL,
    -- 规格 19.3：不记录完整 prompt，只记录 hash。
    input_packet_hash TEXT,
    output_payload    TEXT,
    evidence          TEXT,
    input_tokens      INTEGER NOT NULL DEFAULT 0,
    output_tokens     INTEGER NOT NULL DEFAULT 0,
    cached_tokens     INTEGER NOT NULL DEFAULT 0,
    cost              REAL NOT NULL DEFAULT 0,
    latency_ms        INTEGER,
    status            TEXT NOT NULL
                      CHECK (status IN ('ok','schema_error','model_error','blocked')),
    error_type        TEXT,
    error_detail      TEXT,
    retry_count       INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL
);

-- ContextPacket（规格 11.3）。存下来用于溯源与复现。
CREATE TABLE IF NOT EXISTS context_packets (
    packet_id         TEXT PRIMARY KEY,
    job_id            TEXT REFERENCES jobs(job_id) ON DELETE CASCADE,
    chapter_id        TEXT REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    total_tokens      INTEGER NOT NULL,
    budget_limit      INTEGER NOT NULL,
    -- 被裁剪的来源与完整来源清单，UI 必须可见（规格 11.4）。
    truncated_sources TEXT NOT NULL DEFAULT '[]',
    source_manifest   TEXT NOT NULL DEFAULT '[]',
    content_hash      TEXT NOT NULL,
    builder_version   TEXT NOT NULL,
    built_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS context_packet_sections (
    packet_id    TEXT NOT NULL REFERENCES context_packets(packet_id) ON DELETE CASCADE,
    section_idx  INTEGER NOT NULL,
    -- 对应规格 11.2 固定检索顺序的 10 类来源。
    source_type  TEXT NOT NULL,
    source_id    TEXT,
    content      TEXT NOT NULL,
    token_count  INTEGER NOT NULL,
    PRIMARY KEY (packet_id, section_idx)
);

CREATE TABLE IF NOT EXISTS findings (
    finding_id     TEXT PRIMARY KEY,
    job_id         TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    chapter_id     TEXT REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    source_agent   TEXT NOT NULL REFERENCES agents(agent_id),
    -- 规格 17.2。注意没有 score 字段：
    -- 「不使用无法校准的百分制总分作为唯一门禁，门禁只看 blocker 数量与用户确认」。
    category       TEXT NOT NULL CHECK (category IN (
                       'logic','character','pacing','style','fact','redline','ai_style','naming')),
    severity       TEXT NOT NULL CHECK (severity IN ('blocker','major','minor')),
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

CREATE TABLE IF NOT EXISTS memory_patches (
    patch_id              TEXT PRIMARY KEY,
    job_id                TEXT REFERENCES jobs(job_id) ON DELETE CASCADE,
    chapter_id            TEXT NOT NULL REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    adds                  TEXT NOT NULL DEFAULT '[]',
    updates               TEXT NOT NULL DEFAULT '[]',
    removes               TEXT NOT NULL DEFAULT '[]',
    conflicts             TEXT NOT NULL DEFAULT '[]',
    requires_user_confirm INTEGER NOT NULL DEFAULT 1
                          CHECK (requires_user_confirm IN (0,1)),
    applied               INTEGER NOT NULL DEFAULT 0 CHECK (applied IN (0,1)),
    created_at            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS revision_patches (
    patch_id            TEXT PRIMARY KEY,
    job_id              TEXT REFERENCES jobs(job_id) ON DELETE CASCADE,
    chapter_id          TEXT NOT NULL REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    based_on_findings   TEXT NOT NULL DEFAULT '[]',
    edits               TEXT NOT NULL DEFAULT '[]',
    unresolved_findings TEXT NOT NULL DEFAULT '[]',
    -- 规格 17.4：必须以 diff 形式呈现，用户逐条或整体确认。
    user_decision       TEXT NOT NULL DEFAULT 'pending'
                        CHECK (user_decision IN ('pending','accepted','rejected','partial')),
    accepted_edit_ids   TEXT NOT NULL DEFAULT '[]',
    created_at          TEXT NOT NULL,
    decided_at          TEXT
);

CREATE INDEX IF NOT EXISTS idx_agent_runs_job
    ON agent_runs(job_id, created_at);
CREATE INDEX IF NOT EXISTS idx_agent_runs_agent
    ON agent_runs(agent_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_findings_job_severity
    ON findings(job_id, severity, resolved);
CREATE INDEX IF NOT EXISTS idx_context_packets_hash
    ON context_packets(content_hash);

-- ============================================================================
-- 九、提交后闭环与派生索引（规格第 16 章）
-- ============================================================================

CREATE TABLE IF NOT EXISTS postcommit_tasks (
    task_id       TEXT PRIMARY KEY,
    chapter_id    TEXT NOT NULL REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    -- 规格 16 章的 10 项后处理。每项独立容错，失败进重试队列。
    task_type     TEXT NOT NULL CHECK (task_type IN (
                      'summary','memory_patch','foreshadow_status','narrative_line_status',
                      'truth_events','pacing_data','vector_outbox','health_report',
                      'near_term_outline','author_preference')),
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending','running','completed','failed')),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    UNIQUE (chapter_id, task_type)
);

-- 向量索引待办队列（规格 16 章第 7 项）。
-- Chroma 是可删除、可重建的派生索引，删掉目录后靠这张表 + 正文重建。
CREATE TABLE IF NOT EXISTS vector_outbox (
    outbox_id     TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    source_type   TEXT NOT NULL
                  CHECK (source_type IN ('chapter','bible_asset','lorebook','summary')),
    source_id     TEXT NOT NULL,
    operation     TEXT NOT NULL CHECK (operation IN ('upsert','delete')),
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending','processing','done','failed')),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

-- 节奏与情绪曲线（规格 16 章第 6 项、第 20 章第 2 项）。
-- 规则层与统计层的 AI 味指标（规格 15.1）全部由代码算，不经模型。
CREATE TABLE IF NOT EXISTS chapter_metrics (
    chapter_id             TEXT PRIMARY KEY
                           REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    word_count             INTEGER NOT NULL,
    scene_count            INTEGER,
    has_hook               INTEGER CHECK (has_hook IN (0,1)),
    sentence_len_variance  REAL,
    paragraph_len_variance REAL,
    idiom_density          REAL,
    repeated_pattern_count INTEGER,
    vocabulary_richness    REAL,
    style_deviation        REAL,
    payload                TEXT NOT NULL DEFAULT '{}',
    computed_at            TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_postcommit_pending
    ON postcommit_tasks(status, created_at);
CREATE INDEX IF NOT EXISTS idx_vector_outbox_pending
    ON vector_outbox(status, created_at);

-- ============================================================================
-- 十、FTS5 全文检索（规格 21.1 第 4 项）
--
-- 用外部内容表模式，避免正文存两份。
--
-- 分词器选 trigram 而非 unicode61：后者把连续汉字当一个大词，
-- 搜「林烬」搜不到「林烬睁开眼」。
--
-- 重要限制（Phase 1 实测）：trigram 索引 3 字符片段，
-- 因此 MATCH 查询少于 3 字必然 0 命中——而中文人名多为 2 字。
-- 应对：检索层按查询长度分派，>=3 字走 MATCH，<=2 字走 LIKE。
-- trigram 索引对两者都生效（LIKE '%…%' 会被 trigram 加速）。
-- 详见 database/search.py。
-- ============================================================================

CREATE VIRTUAL TABLE IF NOT EXISTS chapters_fts USING fts5(
    title,
    content,
    content='chapters',
    content_rowid='rowid',
    tokenize='trigram'
);

CREATE TRIGGER IF NOT EXISTS chapters_fts_insert
AFTER INSERT ON chapters BEGIN
    INSERT INTO chapters_fts(rowid, title, content)
        VALUES (new.rowid, new.title, new.content);
END;

CREATE TRIGGER IF NOT EXISTS chapters_fts_delete
AFTER DELETE ON chapters BEGIN
    INSERT INTO chapters_fts(chapters_fts, rowid, title, content)
        VALUES ('delete', old.rowid, old.title, old.content);
END;

CREATE TRIGGER IF NOT EXISTS chapters_fts_update
AFTER UPDATE ON chapters BEGIN
    INSERT INTO chapters_fts(chapters_fts, rowid, title, content)
        VALUES ('delete', old.rowid, old.title, old.content);
    INSERT INTO chapters_fts(rowid, title, content)
        VALUES (new.rowid, new.title, new.content);
END;
