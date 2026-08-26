-- 014：章节目标勾选清单
--
-- 背景：`chapters.chapter_goal` 是一段自由文本，经 ContextBuilder 以
-- 「本章目标：…」注入每次生成（`services/context_builder.py` 第 2 组来源）。
-- 它能表达「这一章要干什么」，但表达不了「其中哪几条已经写到了」——
-- 而后者是用户在写一章的过程中反复要确认的事。
--
-- ## 为什么不是把自由文本按行拆开
--
-- 最省事的做法是把 chapter_goal 按换行切成条目，不加表。但那样存不下
-- 勾选状态，除非约定「- [x] …」这类文本标记。那个约定很脆：用户随手
-- 打的一行「- 想想开头怎么写」会被解析成一个目标项，而回写时又会把
-- 他原本的排版改掉。用文本格式承载结构化状态，迟早两边都不对。
--
-- ## 为什么保留 chapter_goal 不动
--
-- 已有项目里那一列有真实内容，且它是生成指令的一部分。**不做任何自动
-- 拆分**：把一段散文静默切成清单项，会产出一堆读不通的条目，而用户看到
-- 的是「系统把我写的东西弄乱了」。转换由用户在界面上显式发起，
-- 拆不好可以撤。两者在注入时合并成同一段 CHAPTER_GOAL 上下文。
--
-- ## 勾选由用户点，不由 AI 判定
--
-- 「这条目标写到了没有」是判断，不是确定性计算。做成自动勾选，就是把一个
-- 模型意见显示成事实——用户会据此认为某条已经交代过，然后不再检查。
-- 所以 done 只由用户操作改变（与最高原则 13 同一个道理：只有用户确认过的
-- 东西才算数）。表里刻意没有 `detected_by` 或 `confidence` 之类的字段。

-- ============================================================================

CREATE TABLE IF NOT EXISTS chapter_goal_items (
    item_id     TEXT PRIMARY KEY,
    chapter_id  TEXT NOT NULL REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    -- 显示顺序。刻意**不加** UNIQUE (chapter_id, position)：
    -- 重排时任何一步中间态都会撞唯一约束，而 SQLite 没有可延迟约束，
    -- 只能靠临时偏移绕过——那是为了一个纯展示字段付真实的复杂度。
    -- 顺序由服务层在每次增删改后归一化为 0..n-1。
    position    INTEGER NOT NULL DEFAULT 0,
    text        TEXT NOT NULL,
    -- 0/1。只由用户勾选改变，见文件头。
    done        INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0, 1)),
    -- 勾上的时间。用户想知道「这条是什么时候确认的」。
    -- 取消勾选时置回 NULL，不留旧值——留着会让人以为它还是勾上的。
    done_at     TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chapter_goal_items
    ON chapter_goal_items(chapter_id, position);
