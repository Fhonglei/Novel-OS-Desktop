"""章节只读访问。

从原 `database/repositories.py` 按领域拆出，行为不变；设计约束见包的 `__init__.py`。
"""

from __future__ import annotations

from typing import Any

from database.connection import Database


class ChapterRepository:
    """章节只读访问。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, chapter_id: str) -> dict[str, Any] | None:
        """按 id 取一章。**包含回收站里的**。

        这里读基表是有意的：回收站界面要显示被删章节的标题与字数，
        而恢复操作也得先确认它存在。调用方拿着一个具体的 chapter_id，
        说明它已经知道自己要哪一章。

        「不许打开回收站里的章节」是另一层判断，属于打开那条路径
        （`ChapterService.open` 一类），不该由这个取数函数越权决定——
        那样回收站列表自己就读不到数据了。
        """
        row = self._db.query_one(
            "SELECT * FROM chapters WHERE chapter_id = ?", (chapter_id,)
        )
        return dict(row) if row else None

    def get_active(self, chapter_id: str) -> dict[str, Any] | None:
        """按 id 取一章，**回收站里的当作不存在**。

        与 `get()` 分开而不是加参数：两者的调用场景是对立的。回收站界面必须
        看见被删章节，而「拿这一章的正文去做点什么」的路径必须看不见——
        从已删章节提取设定，等于把用户删掉的内容又搬回设定库，而且是以
        「新提案」的面目出现，用户根本不会联想到那是被自己删掉的那一章。
        """
        row = self._db.query_one(
            "SELECT * FROM active_chapters WHERE chapter_id = ?", (chapter_id,)
        )
        return dict(row) if row else None

    def get_target_words(self, chapter_id: str) -> int | None:
        """本章单独设定的目标字数；没设过返回 None（迁移 027）。

        只返回本章那一行，不在这里回退到作品默认：「本章没设」与「本章设成
        3000」要让调用方分得清——界面要显示「跟随作品默认」，而且作品默认
        改了之后，没设过的章节应当跟着变。回退由 `effective_target_words` 做。
        """
        value = self._db.query_scalar(
            "SELECT target_words FROM chapter_word_targets WHERE chapter_id = ?",
            (chapter_id,),
        )
        return int(value) if value is not None else None

    def effective_target_words(
        self, chapter_id: str, project: dict[str, Any] | None
    ) -> tuple[int | None, str | None]:
        """本章实际采用的目标字数与来源：`("chapter"|"project"|None)`。

        写手收到的、审校判的、详情页比的、状态栏显示的必须是同一个数，所以
        这条回退规则只写在这里。
        """
        own = self.get_target_words(chapter_id)
        if own is not None:
            return own, "chapter"
        default = (project or {}).get("chapter_target_words")
        if default:
            return int(default), "project"
        return None, None

    def list_goal_items(self, chapter_id: str) -> list[dict[str, Any]]:
        """章节目标清单，按显示顺序（迁移 014）。

        与 `chapters.chapter_goal` 并存：那一列是一段自由文本，这里是可逐条
        勾选的条目。两者在 ContextBuilder 里合并成同一段 CHAPTER_GOAL 上下文，
        理由见迁移 014 的文件头。

        次序键带上 rowid：`position` 刻意没有唯一约束，重复值时靠插入顺序
        兜底，否则同 position 的条目每次查询顺序可能不同，界面上会跳。
        """
        rows = self._db.query_all(
            """
            SELECT item_id, chapter_id, position, text, done, done_at,
                   created_at, updated_at
            FROM chapter_goal_items
            WHERE chapter_id = ?
            ORDER BY position, rowid
            """,
            (chapter_id,),
        )
        return [dict(row) for row in rows]

    def get_goal_item(self, item_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            "SELECT * FROM chapter_goal_items WHERE item_id = ?", (item_id,)
        )
        return dict(row) if row else None

    def list_by_project(self, project_id: str) -> list[dict[str, Any]]:
        """项目全部章节的元数据（不含正文，但**含 summary**）。

        `summary` 是这个方法唯一的重量级列：一章几百字，百万字规模的书
        有几百章，一次全取是几十万字符。只有真的要摘要时才用它——
        只需要章号、状态或字数的地方走下面那三个专用方法。
        """
        rows = self._db.query_all(
            """
            SELECT chapter_id, volume_id, chapter_number, title, word_count,
                   status, summary, committed_at
            FROM active_chapters
            WHERE project_id = ?
            ORDER BY chapter_number
            """,
            (project_id,),
        )
        return [dict(row) for row in rows]

    def list_numbers_by_status(self, project_id: str, status: str) -> list[int]:
        """某状态的章号，升序。

        替代「全取再在 Python 里筛 status」：那个写法为了几百个整数
        把几百段摘要一起读出来，而调用点（卷纲滚动窗口、改写保护）
        在写作过程中会反复触发。
        """
        rows = self._db.query_all(
            """
            SELECT chapter_number FROM active_chapters
            WHERE project_id = ? AND status = ?
            ORDER BY chapter_number
            """,
            (project_id, status),
        )
        return [int(row["chapter_number"]) for row in rows]

    def max_chapter_number(self, project_id: str) -> int:
        """项目内最大章号。没有章节时返回 0。"""
        value = self._db.query_scalar(
            "SELECT MAX(chapter_number) FROM active_chapters WHERE project_id = ?",
            (project_id,),
        )
        return int(value) if value is not None else 0

    def has_written_chapter(self, project_id: str) -> bool:
        """项目里有没有「已写过的章」：已提交，或有字数，或有草稿正文。

        空壳章节（`status='planned'`、字数 0、无草稿）不算——那是排了个章节号，
        不是已有旧文。LIMIT 1 让它在第一条命中就停，不必扫完全表。

        草稿必须算：导入旧稿（冷启动第 2 步 c）写的是草稿，`word_count` 只统计
        已确认正文，仍是 0。不认草稿的话，刚导入五十章的项目还会被告知
        「还没有创作起点」。
        """
        return self._db.query_scalar(
            """
            SELECT 1 FROM active_chapters
            WHERE project_id = ?
              AND (status = 'committed' OR word_count > 0
                   OR (draft_content IS NOT NULL AND draft_content != ''))
            LIMIT 1
            """,
            (project_id,),
        ) is not None

    def get_meta_by_number(
        self, project_id: str, chapter_number: int
    ) -> dict[str, Any] | None:
        """按章号取单章元数据（不含正文）。"""
        row = self._db.query_one(
            """
            SELECT chapter_id, volume_id, chapter_number, title, word_count,
                   status, summary, committed_at
            FROM active_chapters
            WHERE project_id = ? AND chapter_number = ?
            """,
            (project_id, chapter_number),
        )
        return dict(row) if row else None

    def get_committed_content(self, project_id: str, chapter_number: int) -> str | None:
        """取已提交章节的正文。

        只返回 status='committed' 的内容——草稿不是事实
        （规格最高原则 13），上下文组装时不能把草稿当前文用。
        """
        return self._db.query_scalar(
            """
            SELECT content FROM active_chapters
            WHERE project_id = ? AND chapter_number = ? AND status = 'committed'
            """,
            (project_id, chapter_number),
        )

    def get_recent_committed(self, project_id: str, *, before_chapter: int, limit: int = 3
                             ) -> list[dict[str, Any]]:
        """取最近 N 章已提交内容。

        用于规格 11.2 第 9 项「滚动摘要 + 最近 N 章原文尾部」。
        """
        rows = self._db.query_all(
            """
            SELECT chapter_number, title, content, summary
            FROM active_chapters
            WHERE project_id = ? AND chapter_number < ? AND status = 'committed'
            ORDER BY chapter_number DESC
            LIMIT ?
            """,
            (project_id, before_chapter, limit),
        )
        # 反转成正序，符合阅读顺序。
        return [dict(row) for row in reversed(rows)]

    def list_committed_summaries_in_volume(
        self, volume_id: str, *, before_chapter: int
    ) -> list[dict[str, Any]]:
        """本卷内、指定章号之前各已提交章节的摘要。

        用于规格 11.2 第 9 项的中间层：最近 N 章给全文，本卷更早的章节给摘要。
        没有这一层时，写到第 30 章模型只看得见第 28、29 章，
        前 27 章完全不在上下文里——这是长篇「AI 忘了前面写过什么」的直接来源。

        **`summary IS NULL` 的行照样返回。** 已提交但没有摘要，说明提交后闭环的
        摘要任务没跑或失败了，那是记忆链上一个真实的洞。这里过滤掉就等于让
        Context Builder 无法把它记进 manifest，用户永远看不见这个洞
        （规格 23.1 禁止静默失败）。是否注入由调用方决定。

        只取 `status='committed'`：草稿不是事实（规格最高原则 13）。
        """
        rows = self._db.query_all(
            """
            SELECT chapter_id, chapter_number, title, summary
            FROM active_chapters
            WHERE volume_id = ? AND chapter_number < ? AND status = 'committed'
            ORDER BY chapter_number DESC
            """,
            (volume_id, before_chapter),
        )
        return [dict(row) for row in rows]

    def list_versions(self, chapter_id: str) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            """
            SELECT version_id, version_number, word_count, source, source_detail, created_at
            FROM chapter_versions
            WHERE chapter_id = ?
            ORDER BY version_number DESC
            """,
            (chapter_id,),
        )
        return [dict(row) for row in rows]

    def get_version(self, version_id: str) -> dict[str, Any] | None:
        """取单个历史版本的完整正文，用于版本对比。"""
        row = self._db.query_one(
            "SELECT * FROM chapter_versions WHERE version_id = ?", (version_id,)
        )
        return dict(row) if row else None

    def find_version_number_by_content(
        self, chapter_id: str, content: str
    ) -> int | None:
        """这段文本是否已经作为某条版本存在。存在则返回版本号。

        回滚前要给当前内容留一条快照，但如果这段内容已经是某条版本
        （典型场景：连续回滚两次，第二次的「当前内容」正是上一次回滚
        取回的那一版），再留一条就是纯重复记录，会让版本列表越滚越长。
        用 SQL 直接比对 TEXT 列，不必把各版本正文读进 Python。
        """
        return self._db.query_scalar(
            "SELECT version_number FROM chapter_versions "
            "WHERE chapter_id = ? AND content = ? ORDER BY version_number DESC LIMIT 1",
            (chapter_id, content),
        )

    def list_by_volume(self, volume_id: str) -> list[dict[str, Any]]:
        """列出某卷的章节（规格 26.2 `GET /api/volumes/{id}/chapters`）。

        不返回 content：章节列表可能有几百条，每条几千字会让响应体到几 MB。
        正文由 `GET /api/chapters/{id}` 单独取。
        """
        rows = self._db.query_all(
            """
            SELECT chapter_id, volume_id, project_id, chapter_number, title,
                   chapter_goal, word_count, status, summary, committed_at,
                   (draft_content IS NOT NULL AND draft_content != '') AS has_draft,
                   created_at, updated_at
            FROM active_chapters
            WHERE volume_id = ?
            ORDER BY chapter_number
            """,
            (volume_id,),
        )
        return [dict(row) for row in rows]

    def search_fulltext(
        self,
        project_id: str,
        query: str,
        *,
        limit: int = 50,
        include_drafts: bool = False,
    ) -> list[Any]:
        """搜索项目章节正文，策略由 FTS5 搜索模块决定。"""
        from database.search import search_chapters

        return search_chapters(
            self._db,
            query,
            project_id=project_id,
            limit=limit,
            include_drafts=include_drafts,
        )

    def count_by_volume_including_recycled(self, project_id: str) -> dict[str, int]:
        """每卷的章节数，**含回收站**。

        给旧稿导入判断「能不能追加到这一卷」用：回收站里的章仍占着章节号，
        恢复后会回到原卷，所以它们也算「这一卷后面还有章节」。
        """
        rows = self._db.query_all(
            "SELECT volume_id, COUNT(*) AS n FROM chapters WHERE project_id = ? GROUP BY volume_id",
            (project_id,),
        )
        return {row["volume_id"]: int(row["n"]) for row in rows}

    def get_next_chapter_number(self, project_id: str) -> int:
        """下一个可用章节号。

        章节号在整个项目内连续唯一（`UNIQUE(project_id, chapter_number)`），
        跨卷也不重复——网文的章节编号是全书连续的。

        ## 这里刻意读基表而不是 active_chapters

        回收站里的章节**仍然占着章节号**：那个 UNIQUE 约束建在 chapters 上，
        视图管不到它。按视图取最大值的话，删掉第 5 章之后新建的一章也会拿到 5，
        插入时撞 UNIQUE 直接失败——而更糟的情况是它插进去了，
        然后用户从回收站恢复第 5 章，那一步才失败。
        """
        current = self._db.query_scalar(
            "SELECT COALESCE(MAX(chapter_number), 0) FROM chapters WHERE project_id = ?",
            (project_id,),
        )
        return int(current or 0) + 1
