-- 020：设定批量导入会话
--
-- ## 这张表补的是哪个缺口
--
-- `setting_structuring` 槽位、`SettingStructurerAgent`、`AssetExtractionService`、
-- 「candidate → 用户确认 → Canon」这道闸门，全部早就存在。缺的只有一件事：
-- **从一份 markdown 文件到结构化设定的入口**。
--
-- 在此之前唯一的触发点是
-- `POST /api/projects/{id}/chapters/{cid}/extract-assets`，它读的是**已确认
-- 章节正文**（最高原则 13）。所以「我手上有八份写好的设定文档」这件事，
-- 系统里没有任何一条路能处理 —— 用户只能对着几百个表单手工录入。
--
-- ## 为什么需要落库，不能一次请求做完
--
-- 实测用户的四份设定文档（22k–98k 字符）按标题切块后共 75 块，一块一次
-- 模型调用。按每次十秒算是十二分钟，撑不住一个同步 HTTP 请求，而且：
--
-- 1. **进度必须可见。** 十二分钟里没有任何反馈，用户会以为卡死了。
-- 2. **第 60 块失败不能让前 59 块白费。** 模型输出不合结构是常态
--    （`StructurerOutputError` 就是为它准备的），必须能只重跑失败的块。
-- 3. **计划要先给用户看。** 「这份文件会花 35 次模型调用」是他有权在
--    开跑之前知道的事，尤其是按量计费的模型。
--
-- 做成后台任务队列也能满足前两条，但那要为「提取任务失败了怎么重试」
-- 再造一套 UI，而这里的重试粒度是**块**而不是任务，与 `jobs` 表的语义
-- 不吻合。逐块状态落在块上，与迁移 016 的 `knowledge_chunks.index_status`
-- 是同一个已验证的形状。
--
-- ## 为什么源文本存在会话上，块只存偏移量
--
-- 与迁移 016 同一条理由：一份 98k 字符的文档，若每块各存一份自己的文本，
-- 库里就有两份全文。偏移量口径也沿用同一套 —— **纯字符串字符偏移量**，
-- 服务层用 `source_text[start:end]` 取。不引入第二种偏移量语义。
--
-- ## 这张表不是 Canon，也不通向 Canon
--
-- 抽取产物一律落 `bible_assets` 的 **candidate** 层（最高原则 12、13、17），
-- 由用户在待确认列表里逐条拍板。本表只记「这次导入跑到哪了」，
-- 删掉整张表不影响任何已确认的设定 —— 只是失去重跑失败块的能力。
--
-- ## 为什么不用 ALTER TABLE
--
-- 与 013、014、015、016 同一条：`ALTER TABLE ADD COLUMN` **不幂等**，
-- 重跑会报 duplicate column name，而 `runner.py` 在「脚本成功但版本记录失败」
-- 时会重跑整个脚本。本迁移只有 `CREATE TABLE IF NOT EXISTS` 与
-- `CREATE INDEX IF NOT EXISTS`。

-- ============================================================================

CREATE TABLE IF NOT EXISTS setting_import_sessions (
    session_id      TEXT PRIMARY KEY,
    -- 设定属于某一部小说。跨项目引用会让 A 书的设定进 B 书，
    -- 而那种污染事后极难分辨。
    project_id      TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    -- 用户看到的名字，默认取原始文件名。
    title           TEXT NOT NULL,
    -- 原始扩展名，小写不带点。粘贴文本时是 'text'。
    source_format   TEXT NOT NULL DEFAULT 'md',
    -- 解析后的全文。块只存偏移量，见文件头。
    source_text     TEXT NOT NULL DEFAULT '',
    char_count      INTEGER NOT NULL DEFAULT 0,
    -- 源文本的 SHA-256。认出「同一份文件又导了一次」，
    -- 而不是靠文件名 —— 用户会把 `设定.md` 改名后再导一次。
    --
    -- 与 016 不同，这里**不加 UNIQUE 约束**：同一份文件重导一次是合理操作
    -- （上一次抽取效果不好，换个模型再来）。判重只用来提示，不用来拒绝。
    content_hash    TEXT NOT NULL,
    -- 限定只抽这一类资产。NULL = 不限定。取值对齐 schemas.bible.AssetType，
    -- 不在这里写 CHECK：那份枚举有 16 个成员且由 001 的 CHECK 约束管着，
    -- 在这里复制一遍必然与那边漂移。
    target_asset_type TEXT,
    -- planning：算好了计划，还没开跑（用户还在看要花多少次调用）。
    -- running：至少跑了一块。
    -- done：所有块都不再是 pending。
    -- cancelled：用户中途停了。剩下的块留在 pending，可以继续。
    --
    -- 没有 'failed' 这个整体状态：一次导入里有的块成功有的失败是**常态**
    -- （`schemas/extraction.py` 写了这条），把整次标成失败会让用户以为
    -- 已经抽出来的那些提案也没了。
    status          TEXT NOT NULL DEFAULT 'planning'
                    CHECK (status IN ('planning', 'running', 'done', 'cancelled')),
    -- 切块用的参数。存下来是为了让界面回答「为什么切成了这么多块」，
    -- 也为了在重跑时用同一套参数 —— 换了参数偏移量就全对不上了。
    target_chars    INTEGER NOT NULL DEFAULT 3000,
    hard_chars      INTEGER NOT NULL DEFAULT 6000,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_setting_import_sessions_project
    ON setting_import_sessions(project_id, created_at DESC);

CREATE TABLE IF NOT EXISTS setting_import_chunks (
    chunk_id        TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL
                    REFERENCES setting_import_sessions(session_id) ON DELETE CASCADE,
    -- 冗余一份 project_id：按项目查待办块是最频繁的查询，
    -- 每次 JOIN 回会话表只为拿这一个值不值得。与 016 的 knowledge_chunks 同一做法。
    project_id      TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    -- 0 起，同一会话内递增。
    seq             INTEGER NOT NULL,
    -- 标题面包屑，JSON 数组。存数组而不是拼好的字符串：界面上要按层级
    -- 缩进显示，拼成一行之后再拆会在标题本身含分隔符时拆错
    -- （用户文档里就有「边界清晰 / 中速 / 不可复制」这种标题内容）。
    heading_path    TEXT NOT NULL DEFAULT '[]',
    -- 纯字符串字符偏移量，取文本时 source_text[start:end]。见文件头。
    start_offset    INTEGER NOT NULL,
    end_offset      INTEGER NOT NULL,
    char_count      INTEGER NOT NULL DEFAULT 0,
    -- 这一块是不是因为超硬上限、又没有更深的标题而被按段落硬切的。
    -- 硬切块的抽取结果更可能残缺（一份档案被切两半），界面要标出来，
    -- 用户复核时优先看这几块。
    was_force_split INTEGER NOT NULL DEFAULT 0 CHECK (was_force_split IN (0, 1)),
    -- pending / done / failed / skipped。
    --
    -- skipped 与 done 分开：一块里确实没有可结构化的设定（索引表、卷首
    -- 编辑说明）是正常结果，不是失败。合成一个 done 会让用户以为
    -- 「抽出来了 0 条」和「这里本来就没有设定」是同一件事，
    -- 于是去反复重跑那些永远抽不出东西的块。
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'done', 'failed', 'skipped')),
    -- 这一块落成了几条 candidate 提案 / 抽出来但没能存下几条。
    -- 分开记的理由见 schemas/extraction.py：部分成功是这条链路的正常结果。
    created_count   INTEGER NOT NULL DEFAULT 0,
    skipped_count   INTEGER NOT NULL DEFAULT 0,
    -- 失败的中文原因（规格 23.1）。成功时为 NULL。
    error           TEXT,
    -- Agent 抽取时的疑问，JSON 数组。有疑问要问，不替用户填默认值（规格 4.5）。
    open_questions  TEXT NOT NULL DEFAULT '[]',
    -- 这一块产出的 candidate 资产 id，JSON 数组。
    --
    -- 存在这里而不只靠 bible_assets 反查：资产的变更历史里记的是
    -- 「从《02_文明档案》第 3 块提取」这样的人类可读原因，没有会话 id
    -- 可供机器聚合。要在界面上回答「这次导入产出了哪些提案」，
    -- 得有一条能直接查的边。
    created_asset_ids TEXT NOT NULL DEFAULT '[]',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    -- 同一会话内块序号唯一。切分是一次性的（重算计划会先删旧块），
    -- 不存在 014/015 那种「重排时撞唯一约束」的中间态。
    UNIQUE (session_id, seq)
);

CREATE INDEX IF NOT EXISTS idx_setting_import_chunks_session
    ON setting_import_chunks(session_id, seq);

-- 找「还有哪些块要跑」是这条链路最频繁的查询（前端逐块推进时每次都要问）。
CREATE INDEX IF NOT EXISTS idx_setting_import_chunks_pending
    ON setting_import_chunks(session_id, status);
