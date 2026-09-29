"""章节聚合上下文的只读查询。

从原 `database/repositories.py` 按领域拆出，行为不变；设计约束见包的 `__init__.py`。
"""

from __future__ import annotations

import sqlite3

from database.connection import Database


class ChapterContextRepository:
    """章节聚合上下文的只读查询（`GET /api/chapters/{id}/context`）。

    ## 为什么出场角色是从事实反查的

    数据库里没有 chapter_entity_links 这类关联表。能把章节与实体连起来的
    只有 truth_events：它有 chapter_id、subject_id、object_id 与
    status('canon'|'candidate')。

    只取 canon：草稿里提取出的 candidate 事实还没被用户确认，把它算作
    「出场」会让用户把提案当既有事实去写后续章节（最高原则 17）。

    ## 为什么查 active_bible_assets 而不是基表

    那个视图用 NOT EXISTS 把 bible_asset_lifecycle 里有记录的资产整行
    排除了。直接查基表会把用户已经归档的角色重新显示出来。
    已归档的资产在视图里是缺失的行，不是带某个 lifecycle 值的行——
    所以这里不需要再写一遍 lifecycle 条件。
    """

    ACTIVE_SOURCE = "active_bible_assets"

    def __init__(self, db: Database) -> None:
        self._db = db

    def fetch_identity(self, chapter_id: str) -> sqlite3.Row | None:
        """章节身份。找不到返回 None，由 router 翻成 404。

        本章目标字数与作品默认分两列取（迁移 027）：前者没设过就是 NULL，
        不在 SQL 里 COALESCE 成一个数——界面要分得清「本章定了 3000」与
        「本章跟随作品默认 3000」。
        """
        return self._db.query_one(
            """
            SELECT c.chapter_id, c.project_id, c.volume_id, c.chapter_number,
                   c.title, c.status, c.word_count, c.draft_content,
                   v.volume_number, v.title AS volume_title,
                   t.target_words,
                   p.chapter_target_words AS default_target_words
              FROM active_chapters c
              JOIN volumes  v ON v.volume_id = c.volume_id
              JOIN projects p ON p.project_id = c.project_id
              LEFT JOIN chapter_word_targets t ON t.chapter_id = c.chapter_id
             WHERE c.chapter_id = ?
            """,
            (chapter_id,),
        )

    def fetch_entities(self, chapter_id: str) -> list[sqlite3.Row]:
        """本章出场实体，按提及次数降序。

        ## 为什么是 UNION ALL 而不是 UNION

        subject_id 与 object_id 各算一次提及，所以要把两列摊成一列再聚合。
        UNION 会去重——那样一个角色在本章被提及十次也只算一次，
        mentions 降序排序就失去意义了。

        ## 为什么先聚合再 JOIN

        在 JOIN 之后 COUNT(*) 数的是连接结果的行数，只有在
        active_bible_assets 每个 asset_id 恰好一行时才等于提及次数。
        先在 tally 里聚合，语义就不依赖那个外部条件——视图定义变了
        也不会静默算出一个偏大的数字。

        ## 为什么只取 canon

        candidate 事实是草稿里提取出来、用户还没确认的。算进「出场角色」
        会让用户把提案当既有事实去写后续章节（最高原则 17）。这条错误
        不会立刻报错，几十章后才表现为「这个角色我没让他在第 3 章出现」。

        object_id 可空（002:21），那一支滤掉 NULL —— NULL 匹配不上任何
        asset_id，留着只是多一次无效比较。

        被提及但已归档的资产会在 JOIN 处消失，这是期望行为：视图不含它，
        它就不该算「本章出场」。
        """
        return self._db.query_all(
            f"""
            WITH mentioned(asset_id) AS (
                SELECT subject_id FROM truth_events
                 WHERE chapter_id = ? AND status = 'canon'
                UNION ALL
                SELECT object_id  FROM truth_events
                 WHERE chapter_id = ? AND status = 'canon'
                   AND object_id IS NOT NULL
            ),
            tally AS (
                SELECT asset_id, COUNT(*) AS mentions
                  FROM mentioned
                 GROUP BY asset_id
            )
            SELECT a.asset_id, a.asset_type, a.name, t.mentions
              FROM tally t
              JOIN {self.ACTIVE_SOURCE} a ON a.asset_id = t.asset_id
             ORDER BY t.mentions DESC, a.name ASC
            """,
            (chapter_id, chapter_id),
        )

    def fetch_outlines(
        self, chapter_id: str, chapter_number: int, project_id: str
    ) -> list[sqlite3.Row]:
        """本章大纲：直接挂在本章的，加上覆盖区间包含本章的近纲。

        candidate 不返回：同伏笔，未确认的提案不该以「本章大纲」的身份
        出现——用户会照着它写。

        level='chapter' 排在前：它比近纲具体，用户先看它。

        covers_from / covers_to 显式判空是必要的：这两列可空，
        NULL <= 5 求值为 NULL，不判空会让近纲被静默漏掉。
        """
        return self._db.query_all(
            """
            SELECT outline_id, level, content, status
              FROM outlines
             WHERE status != 'candidate'
               AND (
                     chapter_id = ?
                  OR (level = 'near_term'
                      AND project_id = ?
                      AND covers_from IS NOT NULL
                      AND covers_to   IS NOT NULL
                      AND covers_from <= ?
                      AND covers_to   >= ?)
               )
             ORDER BY CASE level WHEN 'chapter' THEN 0 ELSE 1 END, outline_id
            """,
            (chapter_id, project_id, chapter_number, chapter_number),
        )

    def count_redlines(self, project_id: str) -> int:
        """生效中的红线条数。

        只数 canon：plan 与 candidate 还没生效。把它们数进去会让用户
        以为有 N 条在约束生成，实际只有一部分。
        """
        value = self._db.query_scalar(
            f"""
            SELECT COUNT(*) FROM {self.ACTIVE_SOURCE}
             WHERE project_id = ? AND asset_type = 'redline' AND status = 'canon'
            """,
            (project_id,),
        )
        return int(value) if value else 0

    def fetch_neighbors(
        self, project_id: str, chapter_number: int
    ) -> tuple[sqlite3.Row | None, sqlite3.Row | None]:
        """项目内按 chapter_number 排序的前后一章。

        刻意不按 volume_id 分组：跨卷也算相邻。写完一卷最后一章，
        下一步就是下一卷第一章。chapters 上有
        UNIQUE(project_id, chapter_number)（001:177），
        所以这个序在项目内是全序，不会有并列。
        """
        previous = self._db.query_one(
            """
            SELECT chapter_id, chapter_number, title FROM active_chapters
             WHERE project_id = ? AND chapter_number < ?
             ORDER BY chapter_number DESC LIMIT 1
            """,
            (project_id, chapter_number),
        )
        following = self._db.query_one(
            """
            SELECT chapter_id, chapter_number, title FROM active_chapters
             WHERE project_id = ? AND chapter_number > ?
             ORDER BY chapter_number ASC LIMIT 1
            """,
            (project_id, chapter_number),
        )
        return previous, following
