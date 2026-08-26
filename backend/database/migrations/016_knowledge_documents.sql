-- 016：知识库文档与切块
--
-- ## 知识库不是设定
--
-- 这是本迁移存在的唯一理由。两者的写入闸门完全不同：
--
-- * **设定**（`bible_assets` / `lorebook_entries`）是小说本体的结构化数据。
--   改动要走 Canon 确认，只有用户确认后的修订才能成为事实
--   （最高原则 11、12、13）。
-- * **知识库**是用户导进来的**外部资料**——参考小说、别人的设定集、自己以前
--   写的章节、文风样本。它只是检索材料，本身**不进小说记忆**（最高原则 17：
--   自然语言设定输入不能自动污染小说记忆）。
--
-- 所以不能给 `bible_assets` 加一个 `asset_type='external_doc'` 了事。那样做
-- 会让「导进去的参考小说自动成了自己的设定」在**数据层**就有了可能——
-- 一段错误的 asset_type 判断，或者一个漏了过滤条件的查询，就足以让别人小说里
-- 的设定进入本作的生成上下文。而这类错误不会立刻报错，会在几十章之后表现为
-- 「设定莫名其妙变了」。用两张独立的表，那条路根本不存在。
--
-- ## 为什么正文存在文档上，切块只存偏移量
--
-- 一份参考小说 20 万字。如果每个切块各存一份自己的文本，库里就有两份全文
-- （文档一份 + 所有切块拼起来又一份）。所以：
--
-- * `knowledge_documents.extracted_text` 存解析出来的**全文**，一份。
-- * `knowledge_chunks` 只存 `start_offset` / `end_offset`，取文本时切片。
--
-- 偏移量口径与 `revision_patches` 一致：**纯字符串字符偏移量**，
-- 服务层用 `extracted_text[start:end]` 取。这条口径 A 块已经定过一次
-- （那是选 CodeMirror 6 而不是 Tiptap 的决定因素），这里沿用同一套，
-- 不引入第二种偏移量语义。
--
-- ## 为什么解析结果落库而不是只留磁盘文件
--
-- 原始文件落在 D 盘运行数据目录（规格 25.2），但解析结果必须落库：
-- 文件被用户挪走或删掉之后，已经建好的索引仍然要能回答「这一段出自哪里」。
-- 只留文件路径会让知识库在用户整理硬盘之后整体失效，而且失效时毫无征兆。
--
-- ## 为什么不用 ALTER TABLE
--
-- 与 013、014、015 同一条：`ALTER TABLE ADD COLUMN` **不幂等**，重跑会报
-- duplicate column name，而 `runner.py` 在「脚本成功但版本记录失败」时
-- 会重跑整个脚本。本迁移只有 `CREATE TABLE IF NOT EXISTS` 与
-- `CREATE INDEX IF NOT EXISTS`。

-- ============================================================================

CREATE TABLE IF NOT EXISTS knowledge_documents (
    document_id     TEXT PRIMARY KEY,
    -- 知识库按项目隔离：别的项目的参考资料不该出现在本作的检索结果里。
    project_id      TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    -- 用户给的分类。自由文本而不是 CHECK 约束：分类是用户组织资料的方式，
    -- 不是系统语义，写死几个值会让「我想再建一类」变成一次迁移。
    category        TEXT NOT NULL DEFAULT 'external',
    -- 用户看到的名字，默认取原始文件名。
    title           TEXT NOT NULL,
    -- 原始文件在 D 盘运行数据目录下的相对路径（相对 knowledge/）。
    -- 存相对路径而不是绝对路径：数据目录可以整体搬走（规格 25.2 允许
    -- NOVEL_OS_DATA_DIR 指到别处），绝对路径搬完就全断了。
    stored_path     TEXT NOT NULL,
    -- 原始扩展名，小写不带点。用来在 UI 上标出这是 txt 还是 md。
    source_format   TEXT NOT NULL,
    byte_size       INTEGER NOT NULL DEFAULT 0,
    -- 解析出来的全文。切块只存偏移量，见文件头。
    extracted_text  TEXT NOT NULL DEFAULT '',
    -- 去空白字符数。UI 上显示「这份资料有多少字」，与章节字数同一口径。
    char_count      INTEGER NOT NULL DEFAULT 0,
    -- 原始文件的 SHA-256。用来认出「同一份文件又导了一次」，
    -- 而不是靠文件名——用户会把 `设定.txt` 改名后再导一次。
    content_hash    TEXT NOT NULL,
    -- pending / parsed / failed。解析是同步的，但向量化不是，
    -- 所以「解析成功」与「索引建好」是两件事，各有自己的状态。
    parse_status    TEXT NOT NULL DEFAULT 'pending'
                    CHECK (parse_status IN ('pending', 'parsed', 'failed')),
    -- 解析失败的中文原因（规格 23.1）。成功时为 NULL。
    parse_error     TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    -- 同一个项目里同一份文件不重复入库。按内容而不是文件名判重。
    UNIQUE (project_id, content_hash)
);

CREATE INDEX IF NOT EXISTS idx_knowledge_documents_project
    ON knowledge_documents(project_id, category);

CREATE TABLE IF NOT EXISTS knowledge_chunks (
    chunk_id        TEXT PRIMARY KEY,
    document_id     TEXT NOT NULL
                    REFERENCES knowledge_documents(document_id) ON DELETE CASCADE,
    -- 冗余一份 project_id：检索时按项目过滤是最频繁的查询，
    -- 每次都 JOIN 回文档表只为拿这一个值不值得。
    project_id      TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    -- 0 起，同一文档内递增。给用户看「第几块」，也给重建索引时排序。
    seq             INTEGER NOT NULL,
    -- 纯字符串字符偏移量，取文本时 extracted_text[start:end]。见文件头。
    start_offset    INTEGER NOT NULL,
    end_offset      INTEGER NOT NULL,
    char_count      INTEGER NOT NULL DEFAULT 0,
    -- 这一块估算的 token 数。切分时用它对着 embedding 模型的最大输入长度判断，
    -- 存下来是为了在 UI 上解释「为什么这一块被切得这么小」。
    -- 估算值，不是上游返回的真实 token 数——切分发生在调用之前。
    estimated_tokens INTEGER NOT NULL DEFAULT 0,
    -- pending / indexed / failed。向量本身在 Chroma 里，这里只记状态：
    -- SQLite 是唯一事实源，向量库是可删除可重建的索引（最高原则 14）。
    index_status    TEXT NOT NULL DEFAULT 'pending'
                    CHECK (index_status IN ('pending', 'indexed', 'failed')),
    -- 向量化失败的中文原因。上游 413（单条超限）要能从这里读出来。
    index_error     TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    -- 同一文档内块序号唯一。切分是一次性的（重切会先删旧块），
    -- 不存在 014/015 那种「重排时撞唯一约束」的中间态，所以这一条可以安全加。
    UNIQUE (document_id, seq)
);

CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_document
    ON knowledge_chunks(document_id, seq);

-- 重建索引时按状态扫全项目的待办块，所以这个索引带 index_status。
CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_pending
    ON knowledge_chunks(project_id, index_status);
