-- 013：模型身份三层拆分 + 模型发现缓存
--
-- 背景：一次真实故障。用户在 UI 里把人类可读的显示名当成模型 ID 填进
-- model_configs.model_name，请求发到中转站后上游返回 503
-- "No available channel for model <显示名> under group default"。
-- 请求已到达上游、鉴权通过、路径正确 —— 失败原因是 wire ID 用了显示名，
-- 中转站按字面值找不到渠道。
--
-- 根因是数据模型缺一层：model_configs 只有 model_name 一个字段同时承担
-- 「发给上游的 wire ID」与「给人看的名字」两种职责，而 UI 让用户手输它。
-- 成熟客户端普遍做三层拆分（内部 ID / wire ID / 显示名），本迁移补上这一层。
--
-- ## 为什么用副表而不是 ALTER TABLE ADD COLUMN
--
-- 两个理由，第一个是硬约束：
--
-- 1. ADD COLUMN **不是幂等的**，重跑会报 duplicate column name。而
--    runner.py 在「脚本成功但版本记录失败」的极端情况下会重跑整个脚本
--    （见 runner.py 第 170-177 行的注释），所以迁移脚本必须写成幂等的。
--    要让 ADD COLUMN 幂等就得在 runner 里按 SQLite 的错误消息文本做豁免 ——
--    那是在「已应用迁移不可改动」这个信任根上开一个依赖错误消息格式的口子，
--    SQLite 改措辞就静默失效。不做。
--
-- 2. 就算不管幂等，也不能就地把 UNIQUE (provider_id, model_name) 改成
--    UNIQUE (provider_id, wire_model_id)：SQLite 不支持改约束，只能整表重建，
--    而重建过程中删旧表那一刻，capability_bindings / agent_model_bindings /
--    agent_run_overrides / model_test_results / agent_runs 五张表的
--    ON DELETE CASCADE 会级联清空用户的全部绑定。那是数据损毁。
--
-- 代价：读模型配置的查询多一个 JOIN。这个代价是局部的、可见的、可测的，
-- 且已收敛到 model_config_store.py 的两个 SQL 常量里，不在 6 处各写一遍。
--
-- ## model_configs.model_name 的语义变更
--
-- 本迁移后 model_name **降级为历史字段**，wire_model_id 是唯一真相。
-- 写入时两者同值，读取时一律读 wire_model_id。
-- model_configs 的建表语句在 001 里，不能改，所以这条说明写在这里 ——
-- 另有一条测试断言两者恒等，防止将来只更新一列造成漂移。

-- ============================================================================
-- 一、模型身份副表（与 model_configs 一对一）
-- ============================================================================

CREATE TABLE IF NOT EXISTS model_config_identity (
    model_config_id   TEXT PRIMARY KEY
                      REFERENCES model_configs(model_config_id) ON DELETE CASCADE,
    -- 发给上游的 wire model ID，原样进请求体的 model 字段。
    -- 必须是服务商 API 要求的精确 ID，不是显示名。
    wire_model_id     TEXT NOT NULL,
    -- 这条配置的 wire ID 是怎么来的：用户手填，还是从上游 /v1/models 拉取后选的。
    -- 手填的更可能出错（本次故障就是手填），UI 可据此给出提示。
    discovered_from   TEXT NOT NULL DEFAULT 'manual'
                      CHECK (discovered_from IN ('manual', 'provider_listing')),
    updated_at        TEXT NOT NULL
);

-- 回填已有数据：wire_model_id 沿用旧 model_name。
--
-- 这是唯一安全的填充策略 —— 我们无法知道用户填的到底是 wire ID 还是显示名
-- （那需要联网问上游，迁移里不能做）。沿用旧值保证：原本能用的配置继续能用，
-- 原本填错的配置继续报同样的错，不会因为迁移变出新的失败模式。
-- 填错的那些，用户用新 UI 的「获取模型列表」重选一次即可修正。
--
-- INSERT OR IGNORE 让本段可重复执行：已有身份行的不动。
INSERT OR IGNORE INTO model_config_identity
    (model_config_id, wire_model_id, discovered_from, updated_at)
SELECT model_config_id,
       model_name,
       'manual',
       COALESCE(updated_at, created_at)
FROM model_configs;

-- 显示名兜底：为空时用 model_name 填，保证 UI 永远有东西可显示。
-- 幂等：只改仍为空的行。
UPDATE model_configs
SET display_name = model_name
WHERE display_name IS NULL OR trim(display_name) = '';

-- ============================================================================
-- 二、模型发现缓存
-- ============================================================================

-- 上游 GET {base}/v1/models 的结果。
--
-- 缓存的意义：用户重开设置面板时不必重新拉一次（每次拉取都是一次真实的
-- 上游请求，可能计费也可能限流）。这张表是纯派生数据，可随时清空重建，
-- 不是事实源 —— 用户选定的模型会写进 model_configs + model_config_identity。
CREATE TABLE IF NOT EXISTS provider_model_listings (
    listing_id      TEXT PRIMARY KEY,
    provider_id     TEXT NOT NULL
                    REFERENCES model_providers(provider_id) ON DELETE CASCADE,
    -- 上游返回的真实 model id，原样存，不做任何规范化或大小写转换。
    wire_model_id   TEXT NOT NULL,
    -- OpenAI /v1/models 的 owned_by 字段。可能为空，仅供 UI 分组显示。
    owned_by        TEXT,
    -- 上游返回的原始顺序。UI 按此排序，保持与用户在其他客户端看到的次序一致。
    raw_index       INTEGER NOT NULL,
    fetched_at      TEXT NOT NULL,
    UNIQUE (provider_id, wire_model_id)
);

CREATE INDEX IF NOT EXISTS idx_provider_model_listings_provider
    ON provider_model_listings(provider_id, raw_index);
