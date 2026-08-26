-- 018：章节回收站（软删除）
--
-- ## 为什么用侧表而不是给 chapters 加 deleted_at
--
-- 两条理由，第二条是决定性的：
--
-- 1. `ALTER TABLE ADD COLUMN` 不幂等（runner.py 的重跑窗口），而 SQLite 没有
--    `ADD COLUMN IF NOT EXISTS`。这与迁移 004、013、014、015、016 同一条。
-- 2. 加列就得**重建 chapters 表**，而那张表是全库最不该重建的一张：
--    19 处外键引用它，还挂着三个 FTS5 同步触发器
--    （`chapters_fts_insert` / `_delete` / `_update`，迁移 002）。
--    重建要先删触发器、删虚拟表、复制、改名、再全部重建——任何一步顺序错了
--    都会让全文检索静默失效（FTS 表还在，只是不再同步）。
--
-- 侧表方案完全不动 chapters 的结构与外键图，且天然幂等。
-- 这就是迁移 004 给 bible_assets 做软删除时选的路，这里照抄它。
--
-- ## 只有被删的章节才有行
--
-- 没有行即表示未删除。这样绝大多数章节不占额外空间，且「默认可见」不依赖任何
-- 默认值——一张空的 lifecycle 表天然意味着「没有任何东西被删过」。
--
-- ## 第一版只收未提交章节
--
-- 已提交 = Canon。软删一个已提交章节意味着 `fact_assertions` 里那一章提取出的
-- 事实**仍然在 Canon 里**，而用户以为那一章已经删了——后续生成会引用「已删除
-- 章节」的事实，且这种矛盾不会报错。
--
-- 所以 CHECK 约束不管这件事（它管不了跨表条件），由服务层强制：已提交章节走
-- 今天的 `force=true` 真删路径。这条约束写在服务层的注释里，测试守住。
--
-- ## FTS5 在软删时删索引，不在查询时过滤
--
-- 软删后要把该章从 `chapters_fts` 里删掉，恢复时重插。不这么做的话每一处全文
-- 检索都要自己 JOIN 一次 lifecycle 表去排除——那正是「几十处查询逐个加条件，
-- 一定漏一处，而漏的那处不报错」的形状。
--
-- 触发器管不了这件事：软删只往 lifecycle 表插一行，chapters 表没有任何变化，
-- 三个 FTS 触发器（都挂在 chapters 上）一个都不会触发。所以由服务层显式操作
-- FTS 表，测试守住往返一致。

-- ============================================================================

-- 只有已删除的章节才有行。没有行即表示未删除，见文件头。
CREATE TABLE IF NOT EXISTS chapter_lifecycle (
    chapter_id   TEXT PRIMARY KEY
                 REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    -- 目前只有 deleted 一个值。留成 CHECK 约束而不是布尔列：将来若要区分
    -- 「用户删的」与「导入时跳过的」，加值仍然要重建表，但至少语义位置是对的。
    lifecycle    TEXT NOT NULL CHECK (lifecycle IN ('deleted')),
    -- 为什么删。回收站列表里显示给用户看，也便于日后回溯。
    reason       TEXT,
    -- 与 Canon 写入同一套来源约束：只能是用户动作或导入，不能是 Agent。
    -- Agent 不得删章节（最高原则 11、12）。
    changed_by   TEXT NOT NULL CHECK (changed_by IN ('user', 'import')),
    changed_at   TEXT NOT NULL
);

-- 回收站列表按删除时间倒序：最近删的最可能是误删。
CREATE INDEX IF NOT EXISTS idx_chapter_lifecycle_deleted_at
    ON chapter_lifecycle(changed_at DESC);

-- 正常查询的入口。
--
-- 所有对外读取都走这个视图，而不是在每处 WHERE 里手写 `deleted_at IS NULL`
-- ——本项目里读 chapters 的地方有几十处，逐个加条件一定漏一处，
-- 而漏的那处不报错：它只是把一个已删除的章节当成正常章节读进上下文。
--
-- `c.*` 在建视图时展开成当时的列清单，所以将来改 chapters 的列必须重建这个
-- 视图。这与 active_bible_assets 是同一条约束（迁移 009 踩过）。
CREATE VIEW IF NOT EXISTS active_chapters AS
SELECT c.*
FROM chapters AS c
WHERE NOT EXISTS (
    SELECT 1 FROM chapter_lifecycle AS l WHERE l.chapter_id = c.chapter_id
);
