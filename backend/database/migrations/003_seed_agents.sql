-- 预置 9 个能力槽位与 30 个 Agent
--
-- 规格依据：第 3.1 节（能力槽位）、第 7 章（Agent 职责表）、
-- 第 27 章（agent_id 命名表，共 30 个）。
--
-- 规格第 27 章末句：「新增 Agent 时必须同时更新第 7 章表格和本章命名表，
-- 并在数据库的 Agent 注册表中插入记录。」本脚本就是那个注册表的来源。
--
-- 全部用 INSERT OR IGNORE 保证幂等。
-- capability_bindings 只插槽位行，model_config_id 留 NULL——
-- 系统不得指定默认模型（规格第 3 章），必须由用户在 UI 中配置。

-- ============================================================================
-- 九个能力槽位（规格 3.1）
-- ============================================================================

INSERT OR IGNORE INTO capability_bindings (capability_slot, model_config_id, context_budget, updated_at)
VALUES
    ('conversation_reasoning', NULL, NULL, '1970-01-01T00:00:00+00:00'),
    ('setting_structuring',    NULL, NULL, '1970-01-01T00:00:00+00:00'),
    ('creative_longform',      NULL, NULL, '1970-01-01T00:00:00+00:00'),
    ('planning_reasoning',     NULL, NULL, '1970-01-01T00:00:00+00:00'),
    ('review_reasoning',       NULL, NULL, '1970-01-01T00:00:00+00:00'),
    ('extraction_structured',  NULL, NULL, '1970-01-01T00:00:00+00:00'),
    ('continuity_check',       NULL, NULL, '1970-01-01T00:00:00+00:00'),
    ('ai_style_detection',     NULL, NULL, '1970-01-01T00:00:00+00:00'),
    ('embedding',              NULL, NULL, '1970-01-01T00:00:00+00:00');

-- ============================================================================
-- 三十个 Agent（规格第 27 章）
--
-- requires_structured_output 的判定依据：
--   规格第 17 章要求所有 Agent 输出结构化 JSON。
--   例外是直接产出正文的写手——它们的产物是小说正文本身，需要流式输出
--   （规格 8.1 第 9 步、9.5 节「正文写手的 token 流」），
--   由节点在流式结束后包装成 ChapterDraft 契约。
--   这几个 Agent 设 requires_structured_output=0 且 requires_streaming=1。
--
-- 注意 skeleton_writer 产出的是 SceneSkeleton（结构化场景骨架），
-- style_enforcer 产出风格修订建议，reviser 产出 RevisionPatch，
-- 三者都是结构化输出，不是裸正文。
-- ============================================================================

-- ---------- 规划与决策组（规格 27.1，8 个） ----------

INSERT OR IGNORE INTO agents
    (agent_id, agent_name, agent_group, capability_slot,
     requires_structured_output, requires_streaming, temperature)
VALUES
    ('chief_editor',          '总编',       'planning', 'planning_reasoning',    1, 0, 0.3),
    ('outline_director',      '大纲导演',   'planning', 'planning_reasoning',    1, 0, 0.6),
    ('plot_planner',          '剧情策划',   'planning', 'planning_reasoning',    1, 0, 0.8),
    ('character_keeper',      '人物',       'planning', 'planning_reasoning',    1, 0, 0.5),
    ('worldbuilding_keeper',  '世界观',     'planning', 'planning_reasoning',    1, 0, 0.4),
    ('pacing_controller',     '连载节奏',   'planning', 'planning_reasoning',    1, 0, 0.5),
    -- 伏笔 Agent 的槽位是 extraction_structured，不是 planning_reasoning（规格 7.1）。
    ('foreshadow_tracker',    '伏笔',       'planning', 'extraction_structured', 1, 0, 0.3),
    ('narrative_line_keeper', '叙事线',     'planning', 'planning_reasoning',    1, 0, 0.4);

-- ---------- 写作组（规格 27.2，8 个） ----------

INSERT OR IGNORE INTO agents
    (agent_id, agent_name, agent_group, capability_slot,
     requires_structured_output, requires_streaming, temperature)
VALUES
    ('skeleton_writer',   '骨架写手',       'writing', 'creative_longform', 1, 0, 0.7),
    ('prose_writer',      '正文写手',       'writing', 'creative_longform', 0, 1, 0.9),
    ('dialogue_writer',   '对话专精写手',   'writing', 'creative_longform', 0, 1, 0.9),
    ('action_writer',     '动作场面写手',   'writing', 'creative_longform', 0, 1, 0.9),
    ('psychology_writer', '心理描写写手',   'writing', 'creative_longform', 0, 1, 0.9),
    ('ambience_writer',   '环境氛围写手',   'writing', 'creative_longform', 0, 1, 0.9),
    ('scene_integrator',  '分镜整合',       'writing', 'creative_longform', 0, 1, 0.7),
    ('style_enforcer',    '文风',           'writing', 'creative_longform', 1, 0, 0.6);

-- ---------- 审校组（规格 27.3，7 个） ----------

INSERT OR IGNORE INTO agents
    (agent_id, agent_name, agent_group, capability_slot,
     requires_structured_output, requires_streaming, temperature)
VALUES
    ('reviewer_reader',       '读者视角审校', 'review', 'review_reasoning',      1, 0, 0.6),
    ('reviewer_professional', '专业视角审校', 'review', 'review_reasoning',      1, 0, 0.4),
    ('reviewer_editor',       '编辑视角审校', 'review', 'review_reasoning',      1, 0, 0.4),
    ('continuity_checker',    '连续性',       'review', 'continuity_check',      1, 0, 0.1),
    ('redline_checker',       '红线检测',     'review', 'continuity_check',      1, 0, 0.1),
    ('ai_style_detector',     'AI 味检测',    'review', 'ai_style_detection',    1, 0, 0.3),
    ('naming_normalizer',     '命名归一化',   'review', 'extraction_structured', 1, 0, 0.1);

-- ---------- 记忆与后处理组（规格 27.4，7 个） ----------

INSERT OR IGNORE INTO agents
    (agent_id, agent_name, agent_group, capability_slot,
     requires_structured_output, requires_streaming, temperature)
VALUES
    ('memory_extractor',   '记忆',        'memory', 'extraction_structured',  1, 0, 0.2),
    ('reviser',            '修订',        'memory', 'creative_longform',      1, 0, 0.7),
    ('summarizer',         '摘要',        'memory', 'extraction_structured',  1, 0, 0.3),
    ('roundtable_host',    '圆桌主持',    'memory', 'planning_reasoning',     1, 0, 0.6),
    ('setting_structurer', '设定整理',    'memory', 'setting_structuring',    1, 0, 0.3),
    ('intent_dispatcher',  '意图分发',    'memory', 'conversation_reasoning', 1, 0, 0.1),
    ('agent_router',       'Agent Router','memory', 'planning_reasoning',     1, 0, 0.2);
