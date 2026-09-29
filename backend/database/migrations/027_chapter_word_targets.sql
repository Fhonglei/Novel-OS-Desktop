-- 027：章节级目标字数（用户为某一章单独设定写多少字）
--
-- ## 补的是什么
--
-- 目标字数此前只有两处：`projects.chapter_target_words`（作品默认）与向导里
-- 「本次生成」的临时覆盖（只进这一次任务的 payload，不落在章节上）。
-- 后果是：在向导里把这一章设成 5000 字，写出 4800 字，章节详情仍按作品默认
-- 3000 判它「超长」；从正文页或对话再生成一次，写手又回到 3000。
-- 用户没有办法说「这一章就是要写短/写长」。
--
-- 取值优先级（由读取方实现，本表只存本章设定）：
--   本次生成的临时覆盖 > 本章设定（本表） > 作品默认。
--
-- ## 为什么是侧表
--
-- 与 018 的 chapter_lifecycle 同形：主键即外键，一对一挂在 chapters 上，
-- 只有真正设过的章节才有一行，删掉这一行就是「跟随作品默认」。
-- 不用 ALTER TABLE ADD COLUMN——它不幂等，runner 重跑脚本会让后端起不来
-- （见 023 的说明）。
--
-- 它是这一章的计划，与 chapters.chapter_goal 同类，写入口在 State Manager；
-- 属于项目数据，进项目归档。

CREATE TABLE IF NOT EXISTS chapter_word_targets (
    chapter_id    TEXT PRIMARY KEY
                  REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    -- 与 GenerationOptions.chapter_target_words、projects 的校验同一区间。
    target_words  INTEGER NOT NULL CHECK (target_words BETWEEN 200 AND 50000),
    updated_at    TEXT NOT NULL
);
