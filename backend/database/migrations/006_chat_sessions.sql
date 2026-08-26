-- ============================================================================
-- 迁移 006：AI Studio 对话会话与操作确认闸门
--
-- 规格依据：
-- - 第 4 章开头：对话模式与创作模式必须历史独立、状态独立、权限独立、
--   可切换、可分别清空。`chat_sessions.mode` 是这五条的落点。
-- - 第 4.3 节：10 类可触发操作全部需用户确认。`chat_action_requests`
--   就是那道确认闸门。
-- - 第 4.4 节：对话模式不得自动提交 Canon、不得绕过 State Manager。
-- - 第 4.5 节：`unknown` 意图必须反问用户，不得猜测执行。
-- - 第 4.6 节：对话输出必须支持结构化操作卡，不能只是文本。
-- - 第 26.4 节：8 个对话接口，会话创建时指定 mode 为 chat 或 create。
--
-- ## 为什么模式隔离靠一列 mode 而不是两套表
--
-- 「历史独立」的最小实现是消息只挂在 session 上、session 只属于一个 mode：
-- 查某个模式的历史就是按 (project_id, mode) 过滤，两个模式的消息在
-- 任何查询里都不会相遇。切换模式是换一个 session_id，不是改同一行的 mode ——
-- 因此本表的 mode 一旦写入就不该被 UPDATE，否则一段对话历史会整体
-- 「变成」另一个模式的历史，这正是规格要禁止的串味。
--
-- 「可分别清空」同理：按 (project_id, mode) 删消息，另一个模式一行不动。
--
-- ## 为什么状态取值同时用查表和触发器守
--
-- 外键是连接级 PRAGMA（connection.py 里显式打开）。任何绕过 Database 类的
-- 连接 —— sqlite3 命令行、图形化浏览器、以后某个一次性排查脚本 ——
-- 默认 foreign_keys=OFF，那时外键静默失效，非法状态就能落库。
-- 触发器不吃这一套，无条件生效。
--
-- 所以分工是：查表负责「取值集合是什么」并作为将来加值的落点
-- （一句 INSERT OR IGNORE，不必重建表）；触发器负责「非法取值与非法流转
-- 一律拒绝」。列上不写 CHECK：SQLite 改不了列的 CHECK，将来加一个状态
-- 就要走 12 步表重建，而触发器可以在后续迁移里 DROP 掉重建，成本为零。
--
-- ## 幂等
--
-- executescript 每条语句自动提交，脚本中途失败时前面的语句已落库且不回滚，
-- 下次启动整份重跑。因此建表、建索引、建触发器全部 IF NOT EXISTS，
-- 种子数据用 INSERT OR IGNORE，全文不含 ALTER TABLE ... ADD COLUMN。
-- ============================================================================

-- ============================================================================
-- 会话
-- ============================================================================

CREATE TABLE IF NOT EXISTS chat_sessions (
    session_id      TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    -- 规格 26.4：新建会话时指定 mode。两个取值是规格明文的封闭集合，
    -- 不会增长，因此这一列用 CHECK 而不是查表。
    mode            TEXT NOT NULL CHECK (mode IN ('chat', 'create')),
    title           TEXT,
    -- 清空历史后 session 行保留（cleared_at 记下时点），便于用户看到
    -- 「这里曾经有一段对话、于何时被清空」，而不是凭空少了东西。
    cleared_at      TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    last_message_at TEXT
);

-- 按模式列会话（规格 26.4 GET /api/chat/sessions）。
-- mode 进索引是因为「列出某模式的会话」是本表最高频的查询，
-- 也是模式隔离在读路径上的体现。
CREATE INDEX IF NOT EXISTS idx_chat_sessions_project_mode
    ON chat_sessions(project_id, mode, updated_at DESC);

-- ============================================================================
-- 消息
-- ============================================================================

CREATE TABLE IF NOT EXISTS chat_messages (
    message_id      TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL
                    REFERENCES chat_sessions(session_id) ON DELETE CASCADE,
    -- seq 而不是靠 created_at 排序：同一秒内的多条消息用时间戳排不稳定，
    -- 而消息顺序错了整段对话就读不通。
    seq             INTEGER NOT NULL,
    role            TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content         TEXT NOT NULL,
    -- 意图分类结果（规格 4.5）。只在 role='user' 的行上有值。
    -- 存下来的用途：调试接口要能回看「这句话当时被判成了什么」，
    -- 以及统计哪些意图经常被判成 unknown。
    intent          TEXT,
    intent_confidence REAL,
    -- unknown 意图的反问文案（规格 4.5「必须反问用户，不得猜测执行」）。
    -- 落一列而不是塞进 content：反问是系统行为，与用户原话要能分开看。
    clarifying_question TEXT,
    -- 溯源：这条回复用了哪份上下文、由哪次 Agent 运行产生（规格 17.1）。
    -- 都可空 —— 纯本地渲染的系统消息不经模型。
    packet_id       TEXT REFERENCES context_packets(packet_id) ON DELETE SET NULL,
    run_id          TEXT REFERENCES agent_runs(run_id) ON DELETE SET NULL,
    job_id          TEXT REFERENCES jobs(job_id) ON DELETE SET NULL,
    created_at      TEXT NOT NULL,
    UNIQUE (session_id, seq)
);

-- ============================================================================
-- 操作卡（规格 4.6，15 种）
--
-- 卡片挂在产生它的那条 assistant 消息上。card_type 的取值集合由契约层的
-- Pydantic 判别联合负责校验 —— 卡片是展示层产物，写错了顶多显示不出来，
-- 不会污染数据。真正需要数据库兜底的是下面 chat_action_requests。
-- ============================================================================

CREATE TABLE IF NOT EXISTS chat_action_cards (
    card_id         TEXT PRIMARY KEY,
    message_id      TEXT NOT NULL
                    REFERENCES chat_messages(message_id) ON DELETE CASCADE,
    card_type       TEXT NOT NULL,
    -- 卡片在消息内的展示顺序。
    position        INTEGER NOT NULL DEFAULT 0,
    title           TEXT NOT NULL,
    -- 结构化载荷（规格 4.6「输出不能只是文本」）。JSON 文本。
    payload         TEXT NOT NULL DEFAULT '{}',
    -- 点这张卡是否会触发需确认的操作。冗余存一份是给 UI 用的：
    -- 按钮要不要显示成「需确认」不该让前端自己按 card_type 推。
    -- 真正的闸门在 chat_action_requests，这一列只影响显示。
    requires_confirmation INTEGER NOT NULL DEFAULT 0
                    CHECK (requires_confirmation IN (0, 1)),
    created_at      TEXT NOT NULL,
    UNIQUE (message_id, position)
);

-- ============================================================================
-- 两张取值查表
--
-- 存在的意义有两个：把合法取值集合放在数据库里（可被测试断言、可被
-- 排查时直接查看），以及给将来加值留一个不必重建表的落点。
-- ============================================================================

-- 确认闸门的状态集合。
CREATE TABLE IF NOT EXISTS chat_action_status (
    status          TEXT PRIMARY KEY,
    description     TEXT NOT NULL,
    -- 终态不允许再流转出去。放一列而不是写死在触发器里，
    -- 是为了让「哪些是终态」这件事可查询、可测试。
    is_terminal     INTEGER NOT NULL DEFAULT 0 CHECK (is_terminal IN (0, 1))
);

INSERT OR IGNORE INTO chat_action_status (status, description, is_terminal) VALUES
    ('pending',   '已提出，等待用户确认。此状态下不得执行任何写库动作。', 0),
    ('confirmed', '用户已确认，可以执行。', 0),
    ('rejected',  '用户已拒绝。终态。', 1),
    ('executed',  '已执行完毕。终态，只能由 confirmed 迁移而来。', 1);

-- 规格 4.3 的 10 类可触发操作。
--
-- 这是闸门的作用域定义：只有这 10 个值能进 chat_action_requests.action_type。
-- 有人想让对话模式直接干别的事情，会在插入时就被拒绝，
-- 而不是等到执行阶段才发现。
CREATE TABLE IF NOT EXISTS chat_action_operation (
    action_type     TEXT PRIMARY KEY,
    description     TEXT NOT NULL
);

INSERT OR IGNORE INTO chat_action_operation (action_type, description) VALUES
    ('create_plan_proposal',      '创建 Plan 提案'),
    ('create_candidate_proposal', '创建 Candidate 设定提案'),
    ('create_chapter_goal_draft', '创建章节目标草案'),
    ('create_blueprint_draft',    '创建 Chapter Blueprint 草案'),
    ('start_chapter_creation',    '触发创作模式'),
    ('start_review_workflow',     '触发审校工作流'),
    ('start_polish_workflow',     '触发润色工作流'),
    ('start_rewrite_workflow',    '触发重写选区工作流'),
    ('extract_memory_patch',      '触发 MemoryPatch 提取'),
    ('open_canon_confirm_ui',     '打开 Canon 变更确认界面');

-- ============================================================================
-- 确认闸门（规格 4.3、4.4）
--
-- 这是整个 Phase 5 的安全边界。对话模式想做任何写操作，必须先在这张表里
-- 留下一条 pending 单据，由用户显式确认后才可能执行。
--
-- session_id 用 ON DELETE SET NULL 而不是 CASCADE：已执行的单据是审计记录，
-- 它对应着库里真实存在的资产（比如某条 Candidate 提案）。
-- 用户删掉一个会话不该让「这条设定当初是谁批准写进去的」一起消失。
-- 因此另存 project_id（NOT NULL），会话没了仍能按项目查回全部单据。
-- ============================================================================

CREATE TABLE IF NOT EXISTS chat_action_requests (
    request_id      TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    session_id      TEXT REFERENCES chat_sessions(session_id) ON DELETE SET NULL,
    -- 发起这次请求的卡片。卡片可能随消息被清空，故可空。
    card_id         TEXT REFERENCES chat_action_cards(card_id) ON DELETE SET NULL,
    -- 只能是 chat_action_operation 里的 10 个值。外键 + 触发器双守。
    action_type     TEXT NOT NULL REFERENCES chat_action_operation(action_type),
    -- 只能是 chat_action_status 里的 4 个值。外键 + 触发器双守。
    status          TEXT NOT NULL DEFAULT 'pending'
                    REFERENCES chat_action_status(status),
    -- 执行这次操作所需的参数。JSON 文本，由各操作自己的契约校验。
    payload         TEXT NOT NULL DEFAULT '{}',
    -- 给用户看的一句话说明：确认界面上必须能说清「你正在批准什么」，
    -- 而不是让用户去读 JSON（规格 23.1 面向用户的信息必须是中文）。
    summary         TEXT NOT NULL,
    -- 执行结果。成功时记下产出的资产 id 等，失败时记中文原因。
    result_ref      TEXT,
    result_note     TEXT,
    -- 拒绝原因。
    reject_reason   TEXT,
    created_at      TEXT NOT NULL,
    confirmed_at    TEXT,
    rejected_at     TEXT,
    executed_at     TEXT
);

-- 待确认清单：UI 要显示「有几件事等着你批」。
CREATE INDEX IF NOT EXISTS idx_chat_action_requests_pending
    ON chat_action_requests(project_id, status, created_at DESC);

-- 按会话回看这段对话触发过哪些操作。
CREATE INDEX IF NOT EXISTS idx_chat_action_requests_session
    ON chat_action_requests(session_id, created_at DESC);

-- ============================================================================
-- 状态机触发器
--
-- 三条硬规则：
--   1  新建只能是 pending。不允许一步到位插一条 executed ——
--      那等于「没经过确认就执行了」，是规格 4.4 要禁的行为。
--   2  状态流转走白名单，只有下面四条边合法，其余一律拒绝。
--   3  一旦离开 pending，批准对象（payload / summary / action_type）冻结。
--      用户批准的是「把设定甲写成 Plan 提案」，执行器就必须执行这件事；
--      改掉内容而不碰 status 等于偷换批准对象，是比非法流转更隐蔽的绕过。
--
-- 合法迁移图（白名单本体，触发器里逐条枚举）：
--   pending   -> confirmed | rejected
--   confirmed -> executed  | rejected
--   rejected  -> 终态（无出边）
--   executed  -> 终态（无出边）
--
-- 为什么用白名单而不是枚举非法情形：黑名单漏掉的边默认放行，
-- 而「漏掉一条边」的表现是某个非法流转静默通过 —— 例如
-- confirmed -> pending 会让用户的确认被悄悄撤回。终态无出边这件事
-- 在白名单下是自动成立的，不需要单独写规则。
--
-- 为什么不带 OF 子句：BEFORE UPDATE OF a, b 只在 a 或 b 出现在 SET 子句里
-- 才触发。闸门要守的不只是「有没有改状态」，还有「批准对象有没有被换掉」，
-- 后者的 UPDATE 语句里可能完全不出现 status。因此必须守整行。
--
-- 执行结果列（result_ref / result_note / executed_at / confirmed_at 等）
-- 不在冻结范围内 —— 执行完必须能回填，否则单据没法收尾。
--
-- 为什么用 RAISE(ABORT) 而不是 FAIL/ROLLBACK：ABORT 撤销当前语句并保持
-- 外层事务可控，由 State Manager 的 transaction() 决定整体回滚，
-- 契合规格 23.1「数据库写入必须用事务，失败回滚」。
-- ROLLBACK 会直接掀掉整个事务，让调用方无法在同一事务里做补偿。
--
-- 取值校验也放在这里：外键只在 PRAGMA foreign_keys=ON 时生效，
-- 而那是连接级设置。触发器无条件生效，是非法取值的最后一道防线。
-- ============================================================================

CREATE TRIGGER IF NOT EXISTS chat_action_requests_insert_guard
BEFORE INSERT ON chat_action_requests
BEGIN
    SELECT CASE
        WHEN NEW.status IS NULL OR NEW.status <> 'pending' THEN
            RAISE(ABORT, '新建操作请求的状态只能是 pending。任何写库动作都必须先经用户确认（规格 4.3、4.4）。')
        WHEN NOT EXISTS (
            SELECT 1 FROM chat_action_status WHERE status = NEW.status
        ) THEN
            RAISE(ABORT, '操作请求的状态取值非法，必须是 chat_action_status 表中已登记的值。')
        WHEN NOT EXISTS (
            SELECT 1 FROM chat_action_operation WHERE action_type = NEW.action_type
        ) THEN
            RAISE(ABORT, '操作类型非法。对话模式只能触发规格 4.3 列出的 10 类操作。')
    END;
END;

CREATE TRIGGER IF NOT EXISTS chat_action_requests_status_guard
BEFORE UPDATE ON chat_action_requests
BEGIN
    SELECT CASE
        -- 取值校验。外键只在 PRAGMA foreign_keys=ON 时生效，这里无条件生效。
        WHEN NOT EXISTS (
            SELECT 1 FROM chat_action_status WHERE status = NEW.status
        ) THEN
            RAISE(ABORT, '操作请求的状态取值非法，必须是 chat_action_status 表中已登记的值。')

        -- 操作类型永不可改：用户确认的是原来那件事。
        WHEN NEW.action_type <> OLD.action_type THEN
            RAISE(ABORT, '不允许修改操作请求的类型。用户确认的是原来那件事，换掉等于偷换批准对象（规格 4.3）。')

        -- 内容冻结：离开 pending 之后，批准对象的全部构成要素都不可再改。
        --
        -- pending 阶段允许改 —— 用户还没批，措辞与参数都可以再调整。
        --
        -- 冻结范围不止 payload / summary，还包括归属列。理由是同一类绕过：
        -- 用户在项目甲批准的事，若 project_id 可改就能被搬到项目乙去执行，
        -- 而执行器只看 project_id。批准对象是「在哪个项目、哪次会话里、
        -- 对什么参数、做哪件事」的整体，少盖一列就少一条边。
        --
        -- payload / summary / project_id / created_at 是 NOT NULL，直接 <> 比。
        WHEN OLD.status <> 'pending'
             AND (NEW.payload <> OLD.payload
                  OR NEW.summary <> OLD.summary
                  OR NEW.project_id <> OLD.project_id
                  OR NEW.created_at <> OLD.created_at) THEN
            RAISE(ABORT, '已提交确认的请求内容不可修改。用户批准的是原来的内容，如需变更请新建一条请求（规格 4.3、4.4）。')

        -- session_id 与 card_id 可空，且都是 ON DELETE SET NULL：
        -- 删会话或删卡片时数据库会把它们置空，那是级联清理不是偷换批准对象，
        -- 必须放行 —— 否则删一个会话会因为挂着已确认单据而整体失败。
        -- 因此判据是「非空被改成另一个非空值」才拒。
        WHEN OLD.status <> 'pending'
             AND OLD.session_id IS NOT NULL
             AND NEW.session_id IS NOT NULL
             AND NEW.session_id <> OLD.session_id THEN
            RAISE(ABORT, '已提交确认的请求不可改挂到另一个会话。如需变更请新建一条请求（规格 4.3）。')
        WHEN OLD.status <> 'pending'
             AND OLD.card_id IS NOT NULL
             AND NEW.card_id IS NOT NULL
             AND NEW.card_id <> OLD.card_id THEN
            RAISE(ABORT, '已提交确认的请求不可改挂到另一张操作卡。如需变更请新建一条请求（规格 4.3）。')

        -- confirmed_at / rejected_at / executed_at 刻意不冻结：
        -- reject_action_request 会在 confirmed 之后写 rejected_at，
        -- 盖住会挡死这条合法路径。这三列的正确性由状态白名单间接保证。

        -- 状态流转白名单。同值自更新放行（整行 UPDATE 回填执行结果时会带上
        -- 未变化的 status），四条合法边逐条列出，其余一律拒绝。
        WHEN NEW.status = OLD.status THEN NULL
        WHEN OLD.status = 'pending'   AND NEW.status = 'confirmed' THEN NULL
        WHEN OLD.status = 'pending'   AND NEW.status = 'rejected'  THEN NULL
        WHEN OLD.status = 'confirmed' AND NEW.status = 'executed'  THEN NULL
        WHEN OLD.status = 'confirmed' AND NEW.status = 'rejected'  THEN NULL
        ELSE
            RAISE(ABORT, '非法的操作请求状态流转：' || OLD.status || ' -> ' || NEW.status ||
                         '。合法流转只有 pending->confirmed、pending->rejected、confirmed->executed、confirmed->rejected（规格 4.3、4.4）。')
    END;
END;

-- ============================================================================
-- 会话模式不可变更
--
-- 规格第 4 章要求两个模式历史独立。一句 UPDATE chat_sessions SET mode
-- 就能把整段历史从一个模式搬到另一个模式 —— 按 (project_id, mode) 过滤的
-- 查询会跟着变，「独立」形同不存在。切换模式的正确做法是新建会话。
--
-- 相同值的自更新放行：整行 UPDATE（比如只想改 title 或 last_message_at）
-- 会带上未变化的 mode，不该被误伤。
-- ============================================================================

CREATE TRIGGER IF NOT EXISTS chat_sessions_mode_guard
BEFORE UPDATE OF mode ON chat_sessions
BEGIN
    SELECT CASE
        WHEN NEW.mode <> OLD.mode THEN
            RAISE(ABORT, '会话模式不可变更。切换模式请新建会话（规格第 4 章：对话模式与创作模式历史独立）。')
    END;
END;
