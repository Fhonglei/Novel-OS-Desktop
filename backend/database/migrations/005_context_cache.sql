-- ============================================================================
-- 迁移 005：ContextPacket 缓存索引
--
-- 规格依据：
-- - 第 11.3 节：ContextPacket 的 content_hash「用于缓存与复现」。
-- - 第 11.4 节：预算裁剪必须记录，UI 可见。
-- - 第 26.5 节：POST /api/jobs/{job_id}/rerun-node 重跑当前节点；
--   第 6 章：抽卡生成多个候选。两者都会用同一份上下文反复调用模型。
--
-- ## 为什么 content_hash 一个字段不够
--
-- content_hash 是对**已组装好**的 sections 求哈希，用于「复现」与「去重」：
-- 同样的输入必然得到同样的哈希，事后能证明两次生成用的是同一份上下文。
--
-- 但它无法避免重复组装 —— 要算出这个哈希，必须先把 10 类来源全查出来、
-- 逐条估算 token、跑完裁剪。在 300 章 / 2000 资产的规模下这不是免费的，
-- 而重跑节点与抽卡候选恰恰会反复触发同一次组装。
--
-- 因此需要一个**组装之前**就能算出的键：
--
--   request_key        本次请求的参数指纹（章节、预算、槽位、标签、版本…）
--   source_fingerprint 数据源的状态指纹（各表的 MAX(时间戳) 与行数）
--
-- 两者都命中 -> 直接复用已存的 packet，完全跳过组装。
-- 任一变化 -> 重新组装。source_fingerprint 的作用是保证
-- 「设定改了但请求参数没变」时缓存必须失效 —— 这是缓存最危险的失败形态：
-- 用陈旧的上下文继续生成，而用户以为自己的修改已经生效。
--
-- ## 为什么用侧表而不是给 context_packets 加列
--
-- 与迁移 004 同一个理由：runner.py 要求迁移脚本幂等（脚本执行成功但版本
-- 记录失败时会重跑），而 SQLite 没有 ADD COLUMN IF NOT EXISTS，
-- 重跑会因「duplicate column name」整体失败。
-- CREATE TABLE / CREATE INDEX 都支持 IF NOT EXISTS。
--
-- 侧表还顺带补上一个缺口：context_packets 没有 project_id
-- （只有可空的 job_id 与 chapter_id），因此无法按项目检索历史 packet。
-- 对话模式的 packet（Phase 5）没有章节，只有项目。
-- ============================================================================

CREATE TABLE IF NOT EXISTS context_packet_cache (
    -- 本次请求的参数指纹。同一个请求键只保留最新一条记录。
    request_key        TEXT PRIMARY KEY,
    packet_id          TEXT NOT NULL
                       REFERENCES context_packets(packet_id) ON DELETE CASCADE,
    -- 数据源状态指纹。与 request_key 都命中才算缓存有效。
    source_fingerprint TEXT NOT NULL,
    -- context_packets 缺这一列，按项目检索历史 packet 要靠它。
    project_id         TEXT NOT NULL
                       REFERENCES projects(project_id) ON DELETE CASCADE,
    chapter_id         TEXT REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    -- 命中次数与最近命中时间。用于判断缓存是否真的有用，
    -- 而不是凭感觉认为它有用。
    hit_count          INTEGER NOT NULL DEFAULT 0,
    created_at         TEXT NOT NULL,
    last_hit_at        TEXT
);

-- 按项目清理与检索。
CREATE INDEX IF NOT EXISTS idx_context_cache_project
    ON context_packet_cache(project_id, created_at DESC);

-- 反查：某个 packet 被哪些请求键引用（删 packet 前确认影响面）。
CREATE INDEX IF NOT EXISTS idx_context_cache_packet
    ON context_packet_cache(packet_id);

-- context_packets 原本只有 content_hash 上的索引（idx_context_packets_hash，
-- 见迁移 002）。按章节查历史 packet 也是高频操作：UI 要显示
-- 「这一章每次生成分别注入了什么」（规格 26.5
-- GET /api/jobs/{job_id}/context-packet 的数据来源）。
CREATE INDEX IF NOT EXISTS idx_context_packets_chapter
    ON context_packets(chapter_id, built_at DESC);
