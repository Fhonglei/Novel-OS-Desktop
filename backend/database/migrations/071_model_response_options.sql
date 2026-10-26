-- 明确区分结构化格式与完整回复的传输选择；旧模型继续使用原行为。
CREATE TABLE IF NOT EXISTS model_response_options (
    model_config_id TEXT PRIMARY KEY REFERENCES model_configs(model_config_id) ON DELETE CASCADE,
    structured_output_mode TEXT NOT NULL DEFAULT 'json_schema'
        CHECK (structured_output_mode IN ('json_schema', 'json_object')),
    completion_transport TEXT NOT NULL DEFAULT 'default'
        CHECK (completion_transport IN ('default', 'stream')),
    updated_at TEXT NOT NULL
);
