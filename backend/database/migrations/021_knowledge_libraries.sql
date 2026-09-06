-- 021：命名知识库
--
-- ## 补的是什么
--
-- 016 给了 `knowledge_documents.category` —— 一个自由文本列。它能把资料分组，
-- 但**分组本身没有身份**：没有名字之外的属性，没有说明，没有开关，也没有
-- 「这一组当前参与不参与检索」这种状态。用户想区分「我自己的旧稿」与
-- 「别人的小说，只作文风参考、别混进检索」，016 的模型表达不了。
--
-- 021 给分组一个实体：一行 = 一个知识库。
--
-- ## 为什么复用 `category` 列作为外键，而不是给文档加 `library_id`
--
-- 因为 `ALTER TABLE ADD COLUMN` 不幂等（`runner.py` 有「脚本成功但版本记录
-- 失败」的重跑窗口，013、015、016、020 都为此绕开过它），而为一个列去重建
-- `knowledge_documents` 意味着搬走一张带 `extracted_text` 的表 —— 那列存的是
-- 几十万字全文，重建一次要整份读写。
--
-- 而 `category` 本来就在承担这个职责：它已经是文档的分组键，已经有索引
-- （`idx_knowledge_documents_project`），值也已经是 016 那五个内置 key。
-- 所以这里不动文档表，只是把 `category` 的**语义**从「一个字符串标签」升级为
-- 「指向 knowledge_libraries.library_id」。
--
-- 代价记在这里，免得后来的人以为是疏忽：列名叫 `category` 而含义是
-- `library_id`，两者不一致。改列名要重建那张大表，收益只有可读性，不值。
--
-- ## 为什么主键是 (project_id, library_id) 复合
--
-- 内置库的 key 是 `novel` / `character` / … 这些固定值，每个项目都要有一份
-- （知识库按项目隔离，016 已经定了这条）。单列主键会让第二个项目插 `novel`
-- 时撞主键。文档表本来就带 `project_id`，所以关联是
-- `(project_id, category) → (project_id, library_id)`，复合主键正好覆盖。
--
-- ## 为什么 name 上没有 UNIQUE 约束
--
-- 重名的库在左栏里无法区分，所以「不许重名」是对的 —— 但这条检查放在服务层，
-- 不放在数据库上。
--
-- 理由是**懒补种**：内置库与用户自建库都由服务层在读取时 `INSERT OR IGNORE`
-- 补出来，其中包括「文档的 category 值在库表里没有对应行」这种情况（016 允许
-- 用户传任意 category）。如果数据库上有 UNIQUE(project_id, name)，一次撞名的
-- 懒补种会被 `OR IGNORE` 静默跳过，那份资料就在左栏里没有归属 —— 表现为
-- 「我导进去的资料不见了」，而这正是 016 时代的代码专门绕过的一个坑
-- （见 `knowledge_service.overview` 里那段注释）。
--
-- 让撞名在**用户主动命名**时报错（服务层，中文说明），而不是在补种时吞掉。
--
-- ## 为什么不用 ALTER TABLE
--
-- 与 013、015、016、020 同一条。本迁移只有 `CREATE TABLE IF NOT EXISTS` 与
-- `CREATE INDEX IF NOT EXISTS`，没有种子数据 —— 种子由服务层懒补，
-- 因为内置库要按项目补，而迁移跑的时候项目可能一个都还没有。

-- ============================================================================

CREATE TABLE IF NOT EXISTS knowledge_libraries (
    -- 按项目隔离，与 knowledge_documents 同一条（016）。
    project_id     TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    -- 与 knowledge_documents.category 对应的键。内置库用固定 key
    -- （novel / character / worldbuilding / chapter / external），
    -- 用户自建库用随机 id —— 不用用户输入的名字当键：改名就会断开所有文档。
    library_id     TEXT NOT NULL,
    -- 左栏显示的名字。可改，改名不影响文档关联（因为关联走 library_id）。
    name           TEXT NOT NULL,
    -- 这个库放的是什么。给用户自己看的备忘，也解释「为什么这个库不参与检索」。
    description    TEXT NOT NULL DEFAULT '',
    -- 这个库是否参与检索。
    --
    -- 默认 1（参与）：016 之前所有资料都参与检索，默认 0 会让升级上来的用户
    -- 发现资料突然检索不到，而原因是一个他没见过的新开关。
    --
    -- 关掉它的用途是「这份资料我要留着，但现在别让它出现在检索结果里」——
    -- 典型是别人的小说（只作文风参考）与自己废弃的旧稿。这不是权限，
    -- 是检索范围：外部资料在任何情况下都不会成为 Canon（最高原则 17），
    -- 那条边界由 knowledge_documents 与 bible_assets 是两张表来保证，
    -- 不靠这个开关。
    retrieval_enabled INTEGER NOT NULL DEFAULT 1
                      CHECK (retrieval_enabled IN (0, 1)),
    -- 左栏排序。内置库用 0–40 占前面，用户自建库默认 100，同序按名字排。
    sort_order     INTEGER NOT NULL DEFAULT 100,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    PRIMARY KEY (project_id, library_id)
);

-- 检索时要按项目拿「哪些库参与检索」，这是每次检索都要走的查询。
CREATE INDEX IF NOT EXISTS idx_knowledge_libraries_retrieval
    ON knowledge_libraries(project_id, retrieval_enabled);
