"""只读数据访问。

规格依据：最高原则 11（State Manager 是唯一 Canon 写入口）、
第 7.5 节（Agent 只能读取 Context Builder 提供的 ContextPacket，不得自行查库）。

## 这个模块为什么只有读方法

写方法全在 state_manager.py。业务代码、API 层、Context Builder 导入本模块，
拿不到任何写能力——这是让「只有 State Manager 能写 Canon」从约定变成
代码结构的手段。

注意：Agent 实现（`backend/agents/`）连本模块也不该导入。
Agent 只读 ContextPacket，由 Context Builder 在节点外组装好。
架构守卫测试会检查这一点。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from typing import Any, Literal

from database.connection import Database


@dataclass(frozen=True)
class AssetRecord:
    asset_id: str
    project_id: str
    asset_type: str
    name: str
    summary: str | None
    payload: dict[str, Any]
    status: str
    proposed_by_agent: str | None
    canon_since_chapter: int | None
    tags: tuple[str, ...]
    #: 生命周期（迁移 004）。正常查询返回的都是 'active'；
    #: 只有回收站查询（`list_archived`）会返回 'rejected' / 'deleted'。
    lifecycle: str = "active"
    proposed_in_run: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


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
        """项目里有没有「已写过的章」：已提交，或有字数。

        空壳章节（`status='planned'`、字数 0）不算——那是排了个章节号，
        不是已有旧文。LIMIT 1 让它在第一条命中就停，不必扫完全表。
        """
        return self._db.query_scalar(
            """
            SELECT 1 FROM active_chapters
            WHERE project_id = ? AND (status = 'committed' OR word_count > 0)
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
            SELECT chapter_number, title, summary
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


class ProjectRepository:
    """项目与卷的只读访问（规格 26.2、29.2）。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, project_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            "SELECT * FROM projects WHERE project_id = ?", (project_id,)
        )
        return dict(row) if row else None

    def exists(self, project_id: str) -> bool:
        return (
            self._db.query_one("SELECT 1 FROM projects WHERE project_id = ?", (project_id,))
            is not None
        )

    def list_all(self) -> list[dict[str, Any]]:
        """项目列表（规格 26.2 `GET /api/projects`）。

        带上卷数、章节数与已提交字数——项目列表页需要这些概览数字，
        让前端对每个项目再查三次是不必要的往返。
        """
        rows = self._db.query_all(
            """
            SELECT p.*,
                   (SELECT COUNT(*) FROM volumes WHERE project_id = p.project_id)
                       AS volume_count,
                   (SELECT COUNT(*) FROM active_chapters WHERE project_id = p.project_id)
                       AS chapter_count,
                   (SELECT COUNT(*) FROM active_chapters
                        WHERE project_id = p.project_id AND status = 'committed')
                       AS committed_chapter_count,
                   (SELECT COALESCE(SUM(word_count), 0) FROM active_chapters
                        WHERE project_id = p.project_id AND status = 'committed')
                       AS committed_word_count
            FROM projects AS p
            ORDER BY p.updated_at DESC
            """
        )
        return [dict(row) for row in rows]

    def get_stats(self, project_id: str) -> dict[str, Any]:
        """单个项目的概览统计。"""
        row = self._db.query_one(
            """
            SELECT
                (SELECT COUNT(*) FROM volumes WHERE project_id = ?) AS volume_count,
                (SELECT COUNT(*) FROM active_chapters WHERE project_id = ?) AS chapter_count,
                (SELECT COUNT(*) FROM active_chapters WHERE project_id = ? AND status = 'committed')
                    AS committed_chapter_count,
                (SELECT COALESCE(SUM(word_count), 0) FROM active_chapters
                     WHERE project_id = ? AND status = 'committed') AS committed_word_count,
                (SELECT COUNT(*) FROM active_bible_assets WHERE project_id = ?) AS asset_count,
                (SELECT COUNT(*) FROM active_bible_assets
                     WHERE project_id = ? AND status = 'candidate') AS pending_proposal_count
            """,
            (project_id,) * 6,
        )
        return dict(row) if row else {}

    def list_volumes(self, project_id: str) -> list[dict[str, Any]]:
        """卷列表（规格 26.2 `GET /api/projects/{id}/volumes`）。"""
        rows = self._db.query_all(
            """
            SELECT v.*,
                   (SELECT COUNT(*) FROM active_chapters WHERE volume_id = v.volume_id)
                       AS chapter_count,
                   (SELECT COALESCE(SUM(word_count), 0) FROM active_chapters
                        WHERE volume_id = v.volume_id AND status = 'committed')
                       AS committed_word_count
            FROM volumes AS v
            WHERE v.project_id = ?
            ORDER BY v.volume_number
            """,
            (project_id,),
        )
        return [dict(row) for row in rows]

    def get_volume(self, volume_id: str) -> dict[str, Any] | None:
        row = self._db.query_one("SELECT * FROM volumes WHERE volume_id = ?", (volume_id,))
        return dict(row) if row else None

    def get_next_volume_number(self, project_id: str) -> int:
        current = self._db.query_scalar(
            "SELECT COALESCE(MAX(volume_number), 0) FROM volumes WHERE project_id = ?",
            (project_id,),
        )
        return int(current or 0) + 1

    def list_previous_volume_summaries(
        self, project_id: str, *, before_volume_id: str
    ) -> list[dict[str, Any]]:
        """当前卷**之前**各卷的卷摘要，用于规格 11.2 第 9 项的最外层。

        `volumes.summary` 由提交后闭环写入（`postcommit_service._handle_summary`），
        在此之前它有生产端却没有任何读取点——卷一到卷二的内容对第三卷的生成
        完全不可见。

        **必须排除当前卷。** 当前卷的 `volumes.summary` 是本卷已提交章节摘要的
        滚动拼接，与同一次组装里按章注入的本卷摘要内容重复，会白占预算。

        只返回 summary 非空的卷；同时带出该卷已提交章节的章号区间，
        让渲染层能标出「第几卷（第 X-Y 章）」这样的时间标记。

        Args:
            before_volume_id: 当前章所属卷的 volume_id。比它 volume_number 小的
                卷才算「之前各卷」。
        """
        rows = self._db.query_all(
            """
            SELECT v.volume_id, v.volume_number, v.title, v.summary,
                   (SELECT MIN(chapter_number) FROM active_chapters
                        WHERE volume_id = v.volume_id AND status = 'committed')
                       AS first_chapter,
                   (SELECT MAX(chapter_number) FROM active_chapters
                        WHERE volume_id = v.volume_id AND status = 'committed')
                       AS last_chapter
            FROM volumes AS v
            WHERE v.project_id = ?
              AND v.summary IS NOT NULL AND TRIM(v.summary) != ''
              AND v.volume_number < (
                    SELECT volume_number FROM volumes WHERE volume_id = ?
              )
            ORDER BY v.volume_number DESC
            """,
            (project_id, before_volume_id),
        )
        return [dict(row) for row in rows]


class BibleRepository:
    """Story Bible 只读访问。

    ## 所有正常查询都走 active_bible_assets 视图

    视图排除了被拒绝与已删除的资产（迁移 004）。不在每个方法里手写
    排除条件，是因为漏一处就会让回收站里的设定重新进入 Canon 上下文，
    而这类错误在几十章之后才会表现为「设定莫名其妙变了」，极难追查。

    只有 `list_archived()` 与 `get_including_archived()` 查基表——
    它们的用途正是看被移除的东西。
    """

    #: 正常查询的数据源。查视图而非基表，见类文档。
    ACTIVE_SOURCE = "active_bible_assets"

    def __init__(self, db: Database) -> None:
        self._db = db

    def _to_record(self, row: Any, *, lifecycle: str = "active") -> AssetRecord:
        tags = self._db.query_all(
            "SELECT tag FROM asset_tags WHERE asset_id = ? ORDER BY tag", (row["asset_id"],)
        )
        keys = row.keys() if hasattr(row, "keys") else ()
        return AssetRecord(
            asset_id=row["asset_id"],
            project_id=row["project_id"],
            asset_type=row["asset_type"],
            name=row["name"],
            summary=row["summary"],
            payload=json.loads(row["payload"]),
            status=row["status"],
            proposed_by_agent=row["proposed_by_agent"],
            canon_since_chapter=row["canon_since_chapter"],
            tags=tuple(t["tag"] for t in tags),
            lifecycle=row["lifecycle"] if "lifecycle" in keys else lifecycle,
            proposed_in_run=row["proposed_in_run"] if "proposed_in_run" in keys else None,
            created_at=row["created_at"] if "created_at" in keys else None,
            updated_at=row["updated_at"] if "updated_at" in keys else None,
        )

    def get(self, asset_id: str) -> AssetRecord | None:
        """取单个资产。已拒绝 / 已删除的返回 None。"""
        row = self._db.query_one(
            f"SELECT * FROM {self.ACTIVE_SOURCE} WHERE asset_id = ?", (asset_id,)
        )
        return self._to_record(row) if row else None

    def get_including_archived(self, asset_id: str) -> AssetRecord | None:
        """取单个资产，含已拒绝与已删除的。

        用于「恢复」操作与变更历史查看：资产已被移除时，用户仍然
        需要能看到它是什么、为什么被移除。
        """
        row = self._db.query_one(
            """
            SELECT a.*, COALESCE(l.lifecycle, 'active') AS lifecycle
            FROM bible_assets AS a
            LEFT JOIN bible_asset_lifecycle AS l ON l.asset_id = a.asset_id
            WHERE a.asset_id = ?
            """,
            (asset_id,),
        )
        return self._to_record(row) if row else None

    def list_by_type(
        self,
        project_id: str,
        asset_type: str,
        *,
        status: str | None = None,
        name_contains: str | None = None,
        limit: int | None = None,
    ) -> list[AssetRecord]:
        """列出某类资产。

        `status=None` 返回全部三层。UI 的设定库浏览器需要看到全部，
        Context Builder 才只要 Canon（用 `list_canon()`）。
        """
        sql = f"SELECT * FROM {self.ACTIVE_SOURCE} WHERE project_id = ? AND asset_type = ?"
        params: list[Any] = [project_id, asset_type]
        if status is not None:
            sql += " AND status = ?"
            params.append(status)
        if name_contains:
            # 资产名不进 FTS5（那张虚拟表只索引章节正文），
            # 名称过滤走 LIKE + idx_bible_name。
            sql += " AND name LIKE ? ESCAPE '\\'"
            params.append(f"%{_escape_like(name_contains)}%")
        sql += " ORDER BY name"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(max(1, limit))
        return [self._to_record(row) for row in self._db.query_all(sql, params)]

    def list_canon(self, project_id: str, asset_type: str) -> list[AssetRecord]:
        """只取 Canon。

        Context Builder 注入设定时用这个：candidate 绝不能自动进上下文
        （规格最高原则 17），否则一次随口的头脑风暴就会影响后续所有生成。
        """
        return self.list_by_type(project_id, asset_type, status="canon")

    def list_generation_visible(
        self, project_id: str, asset_type: str
    ) -> list[AssetRecord]:
        """取会影响后续生成的资产：canon + plan（规格 10.1 表格第 4 列）。

        Canon 排在前面。prompt 里 plan 必须标注「计划中，可被推翻」，
        顺序固定能让 Context Builder 直接按序注入。
        """
        rows = self._db.query_all(
            f"""
            SELECT * FROM {self.ACTIVE_SOURCE}
            WHERE project_id = ? AND asset_type = ? AND status IN ('canon', 'plan')
            ORDER BY CASE status WHEN 'canon' THEN 0 ELSE 1 END, name
            """,
            (project_id, asset_type),
        )
        return [self._to_record(row) for row in rows]

    def list_pending_proposals(
        self, project_id: str, *, asset_type: str | None = None
    ) -> list[AssetRecord]:
        """待确认提案列表（规格 26.3 `GET /api/projects/{id}/proposals`）。

        走视图，因此已拒绝的提案不会再出现——Phase 1 的实现只写 history、
        status 仍是 candidate，被拒提案会一直挂在这个列表里。
        """
        sql = f"SELECT * FROM {self.ACTIVE_SOURCE} WHERE project_id = ? AND status = 'candidate'"
        params: list[Any] = [project_id]
        if asset_type is not None:
            sql += " AND asset_type = ?"
            params.append(asset_type)
        sql += " ORDER BY created_at DESC"
        return [self._to_record(row) for row in self._db.query_all(sql, params)]

    def list_archived(
        self, project_id: str, *, lifecycle: str | None = None
    ) -> list[AssetRecord]:
        """回收站：已拒绝与已删除的资产。

        软删除只有在能看到、能恢复时才算「可逆」。
        """
        sql = """
            SELECT a.*, l.lifecycle AS lifecycle
            FROM bible_assets AS a
            JOIN bible_asset_lifecycle AS l ON l.asset_id = a.asset_id
            WHERE a.project_id = ?
        """
        params: list[Any] = [project_id]
        if lifecycle is not None:
            sql += " AND l.lifecycle = ?"
            params.append(lifecycle)
        sql += " ORDER BY l.changed_at DESC"
        return [self._to_record(row) for row in self._db.query_all(sql, params)]

    def find_by_tags(
        self,
        project_id: str,
        tags: list[str],
        *,
        status: str | None = "canon",
        match_all: bool = False,
        asset_type: str | None = None,
    ) -> list[AssetRecord]:
        """按标签命中资产。

        规格 11.2：标签命中优先于语义检索。这是 Context Builder 的主检索路径。

        Args:
            match_all: False（默认）命中任一标签即返回；True 要求全部标签
                都命中。前者用于上下文组装（本章出场角色的标签是并集），
                后者用于用户在 UI 里做交叉筛选。
            status: None 表示不限分层。默认 'canon' 保持 Context Builder
                的安全默认值——调用方必须显式要求才能看到 candidate。
        """
        cleaned = sorted({tag.strip() for tag in tags if tag and tag.strip()})
        if not cleaned:
            return []

        placeholders = ",".join("?" for _ in cleaned)
        sql = f"""
            SELECT a.* FROM {self.ACTIVE_SOURCE} AS a
            JOIN asset_tags AS t ON t.asset_id = a.asset_id
            WHERE a.project_id = ? AND t.tag IN ({placeholders})
        """
        params: list[Any] = [project_id, *cleaned]
        if status is not None:
            sql += " AND a.status = ?"
            params.append(status)
        if asset_type is not None:
            sql += " AND a.asset_type = ?"
            params.append(asset_type)

        # GROUP BY 去重，match_all 时用 HAVING 数命中的不同标签数。
        # 用 COUNT(DISTINCT t.tag) 而非 COUNT(*)：asset_tags 的主键是
        # (asset_id, tag)，理论上不会有重复行，但显式 DISTINCT 让
        # 这条判定不依赖那个约束。
        sql += " GROUP BY a.asset_id"
        if match_all:
            sql += " HAVING COUNT(DISTINCT t.tag) = ?"
            params.append(len(cleaned))
        sql += " ORDER BY a.name"

        return [self._to_record(row) for row in self._db.query_all(sql, params)]

    def list_tags(self, project_id: str) -> list[dict[str, Any]]:
        """项目内的全部标签及使用次数。

        UI 的标签筛选器与 Context Builder 的标签匹配都需要先知道有哪些标签。
        已拒绝 / 已删除资产的标签不计入。
        """
        rows = self._db.query_all(
            f"""
            SELECT t.tag AS tag, COUNT(*) AS asset_count
            FROM asset_tags AS t
            JOIN {self.ACTIVE_SOURCE} AS a ON a.asset_id = t.asset_id
            WHERE a.project_id = ?
            GROUP BY t.tag
            ORDER BY asset_count DESC, t.tag
            """,
            (project_id,),
        )
        return [dict(row) for row in rows]

    def count_by_type_and_status(self, project_id: str) -> dict[str, dict[str, int]]:
        """按 (asset_type, status) 统计数量。

        返回 {asset_type: {status: count}}。UI 左栏的设定树用它显示计数，
        一次查询拿到全部 16 类，不必对每类各查一次。
        """
        rows = self._db.query_all(
            f"""
            SELECT asset_type, status, COUNT(*) AS n
            FROM {self.ACTIVE_SOURCE}
            WHERE project_id = ?
            GROUP BY asset_type, status
            """,
            (project_id,),
        )
        result: dict[str, dict[str, int]] = {}
        for row in rows:
            result.setdefault(row["asset_type"], {})[row["status"]] = int(row["n"])
        return result

    def find_by_name(
        self, project_id: str, name: str, *, asset_type: str | None = None
    ) -> list[AssetRecord]:
        """按精确名称查资产。

        命名归一化 Agent（规格 7.3）与自然语言设定录入都需要
        「这个名字是否已经有对应资产」这个判断，避免同一个角色被建两次。
        """
        sql = f"SELECT * FROM {self.ACTIVE_SOURCE} WHERE project_id = ? AND name = ?"
        params: list[Any] = [project_id, name]
        if asset_type is not None:
            sql += " AND asset_type = ?"
            params.append(asset_type)
        sql += " ORDER BY asset_type"
        return [self._to_record(row) for row in self._db.query_all(sql, params)]

    def get_history(self, asset_id: str) -> list[dict[str, Any]]:
        """变更历史（规格 26.3 `GET /api/bible/{type}/{id}/history`）。

        含 `payload_changed`：前端据此决定是否显示 diff 入口。
        不返回完整的 old_payload / new_payload——历史列表可能很长，
        全量载荷会让响应体膨胀。需要看具体内容时单独取。
        """
        rows = self._db.query_all(
            """
            SELECT history_id, change_type, old_status, new_status,
                   changed_by, reason, chapter_id, changed_at,
                   (old_payload IS NOT new_payload) AS payload_changed
            FROM bible_asset_history
            WHERE asset_id = ?
            ORDER BY changed_at DESC, history_id
            """,
            (asset_id,),
        )
        return [dict(row) for row in rows]

    def get_history_entry(self, history_id: str) -> dict[str, Any] | None:
        """取单条历史的完整载荷，用于显示 diff。"""
        row = self._db.query_one(
            "SELECT * FROM bible_asset_history WHERE history_id = ?", (history_id,)
        )
        return dict(row) if row else None

    def get_lifecycle(self, asset_id: str) -> dict[str, Any] | None:
        """取生命周期记录。None 表示 active（没有行即 active，见迁移 004）。"""
        row = self._db.query_one(
            "SELECT * FROM bible_asset_lifecycle WHERE asset_id = ?", (asset_id,)
        )
        return dict(row) if row else None

    # ------------------------------------------------------------------
    # Context Builder 的取数入口（规格 11.2）
    #
    # 这些方法把「哪些记录与本章相关」的判定下推到 SQL。
    # 在 Python 侧过滤要先把全部资产连 payload 一起读出来再逐条解析 JSON，
    # 在 2000 资产的规模下那是几 MB 的无用 IO。
    #
    # 全部查 active_bible_assets 视图，并限定 status IN ('canon','plan')：
    # 两层过滤保证 candidate 与已移除资产都进不了上下文
    # （规格最高原则 17）。
    # ------------------------------------------------------------------

    def list_applicable_redlines(
        self, project_id: str, *, chapter_number: int, volume_id: str | None = None,
        cast_asset_ids: list[str] | None = None,
    ) -> list[AssetRecord]:
        """本章实际生效的红线（规格 11.2 第 1 项）。

        两个维度的过滤：

        **时效**：`applies_until_chapter` 为空表示全程有效；给了数字 N
        表示「第 N 章前不得……」，所以第 N 章及以后不再适用。

        **范围**：`global` 恒生效；`volume` 只在指定卷内；
        `character` 只在该角色出场时；`plot` 不做机械过滤——
        「与本章情节相关」无法靠字段判断，宁可多注入。

        `character` 范围的红线在角色未出场时排除，是因为红线不可裁剪：
        每条都要占预算，塞进一堆与本章无关的角色红线会挤掉真正有用的上下文。
        """
        conditions = [
            "project_id = ?",
            "asset_type = 'redline'",
            "status IN ('canon', 'plan')",
            # 时效：NULL 或尚未到期。
            "(json_extract(payload, '$.applies_until_chapter') IS NULL"
            " OR json_extract(payload, '$.applies_until_chapter') > ?)",
        ]
        params: list[Any] = [project_id, chapter_number]

        scope_clauses = ["json_extract(payload, '$.scope') = 'global'",
                         "json_extract(payload, '$.scope') IS NULL",
                         "json_extract(payload, '$.scope') = 'plot'"]
        if volume_id:
            scope_clauses.append(
                "(json_extract(payload, '$.scope') = 'volume'"
                " AND json_extract(payload, '$.scope_ref_id') = ?)"
            )
            params.append(volume_id)
        if cast_asset_ids:
            placeholders = ",".join("?" for _ in cast_asset_ids)
            scope_clauses.append(
                "(json_extract(payload, '$.scope') = 'character'"
                f" AND json_extract(payload, '$.scope_ref_id') IN ({placeholders}))"
            )
            params.extend(cast_asset_ids)

        conditions.append("(" + " OR ".join(scope_clauses) + ")")

        rows = self._db.query_all(
            f"""
            SELECT * FROM {self.ACTIVE_SOURCE}
            WHERE {' AND '.join(conditions)}
            ORDER BY CASE status WHEN 'canon' THEN 0 ELSE 1 END, name
            """,
            params,
        )
        return [self._to_record(row) for row in rows]

    def list_due_foreshadows(
        self, project_id: str, *, chapter_number: int, lookahead: int = 10
    ) -> list[AssetRecord]:
        """到期或临近到期的伏笔（规格 11.2 第 7 项）。

        排除已回收与已放弃的：规格 24.3 验收清单要求
        「已回收伏笔不再被当作未回收」。

        「临近到期」= `expected_payoff_chapter` 落在
        `[当前章, 当前章 + lookahead]` 内。已过期的（预期回收章早于当前章）
        也返回，且排在最前——那是最该处理的。
        """
        rows = self._db.query_all(
            f"""
            SELECT * FROM {self.ACTIVE_SOURCE}
            WHERE project_id = ?
              AND asset_type = 'foreshadow'
              AND status IN ('canon', 'plan')
              AND COALESCE(json_extract(payload, '$.state'), 'planned')
                  NOT IN ('paid_off', 'abandoned')
              AND (json_extract(payload, '$.expected_payoff_chapter') IS NULL
                   OR json_extract(payload, '$.expected_payoff_chapter') <= ?)
            ORDER BY
                CASE WHEN json_extract(payload, '$.expected_payoff_chapter') < ?
                     THEN 0 ELSE 1 END,
                json_extract(payload, '$.expected_payoff_chapter'),
                name
            """,
            (project_id, chapter_number + lookahead, chapter_number),
        )
        return [self._to_record(row) for row in rows]

    def list_active_narrative_lines(self, project_id: str) -> list[AssetRecord]:
        """进行中与暂停的叙事线（规格 11.2 第 8 项）。

        未启动的线还没进入故事，已收束与已废弃的不再需要推进——
        都不占上下文预算。
        """
        rows = self._db.query_all(
            f"""
            SELECT * FROM {self.ACTIVE_SOURCE}
            WHERE project_id = ?
              AND asset_type = 'narrative_line'
              AND status IN ('canon', 'plan')
              AND COALESCE(json_extract(payload, '$.state'), 'not_started')
                  IN ('active', 'paused')
            ORDER BY
                CASE COALESCE(json_extract(payload, '$.line_type'), 'sub')
                     WHEN 'main' THEN 0 ELSE 1 END,
                name
            """,
            (project_id,),
        )
        return [self._to_record(row) for row in rows]

    def list_knowledge_for_characters(
        self, project_id: str, character_asset_ids: list[str]
    ) -> list[AssetRecord]:
        """指定角色的知识状态（规格 11.2 第 5 项「含知识状态」）。

        规格第 20 章第 7 项：显式建模每个角色知道什么，防止越权知情。
        """
        if not character_asset_ids:
            return []
        placeholders = ",".join("?" for _ in character_asset_ids)
        rows = self._db.query_all(
            f"""
            SELECT * FROM {self.ACTIVE_SOURCE}
            WHERE project_id = ?
              AND asset_type = 'character_knowledge'
              AND status IN ('canon', 'plan')
              AND json_extract(payload, '$.character_asset_id') IN ({placeholders})
            ORDER BY json_extract(payload, '$.character_asset_id'), name
            """,
            [project_id, *character_asset_ids],
        )
        return [self._to_record(row) for row in rows]

    def list_chapter_outlines(
        self, project_id: str, *, chapter_number: int
    ) -> list[AssetRecord]:
        """覆盖本章的单章纲与近纲（规格 11.2 第 2 项）。"""
        rows = self._db.query_all(
            f"""
            SELECT * FROM {self.ACTIVE_SOURCE}
            WHERE project_id = ?
              AND asset_type = 'outline'
              AND status IN ('canon', 'plan')
              AND json_extract(payload, '$.level') IN ('chapter', 'near_term')
              AND COALESCE(json_extract(payload, '$.covers_from'), ?) <= ?
              AND COALESCE(json_extract(payload, '$.covers_to'), ?) >= ?
            ORDER BY
                CASE json_extract(payload, '$.level')
                     WHEN 'chapter' THEN 0 ELSE 1 END,
                name
            """,
            (project_id, chapter_number, chapter_number, chapter_number, chapter_number),
        )
        return [self._to_record(row) for row in rows]

    def list_outline_projections(
        self,
        project_id: str,
        *,
        level: str | None = None,
        status: str | None = None,
        chapter_from: int | None = None,
        chapter_to: int | None = None,
    ) -> list[dict[str, Any]]:
        """读取权威大纲资产对应的运行态投影，绝不写库。

        筛选全部在 Repository 完成，避免 Router 或 Service 复制 SQL。
        不传 status 时只返回 generation-visible 的 canon / plan；candidate
        仅在调用方明确请求时返回，因其不能混入生成可见集合。
        """
        clauses = ["p.project_id = ?"]
        params: list[Any] = [project_id]
        if level is not None:
            clauses.append("o.level = ?")
            params.append(level)
        if status is None:
            clauses.append("o.status IN ('canon', 'plan')")
        else:
            clauses.append("o.status = ?")
            params.append(status)
        if chapter_from is not None:
            clauses.append("COALESCE(o.covers_to, ?) >= ?")
            params.extend([chapter_from, chapter_from])
        if chapter_to is not None:
            clauses.append("COALESCE(o.covers_from, ?) <= ?")
            params.extend([chapter_to, chapter_to])
        rows = self._db.query_all(
            f"""
            SELECT p.asset_id, p.outline_id, p.revision, p.confirmed_request_id,
                   o.level, o.volume_id, o.chapter_id, o.covers_from, o.covers_to,
                   o.content, o.payload, o.status, o.updated_at
            FROM outline_asset_projections AS p
            JOIN outlines AS o ON o.outline_id = p.outline_id
            WHERE {' AND '.join(clauses)}
            ORDER BY o.level, o.covers_from, p.revision DESC
            """,
            params,
        )
        return [dict(row) for row in rows]

    def get_outline_projection(self, asset_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            """
            SELECT p.asset_id, p.outline_id, p.project_id, p.revision, p.confirmed_request_id,
                   o.level, o.volume_id, o.chapter_id, o.covers_from, o.covers_to,
                   o.content, o.payload, o.status, o.updated_at
            FROM outline_asset_projections AS p
            JOIN outlines AS o ON o.outline_id = p.outline_id
            WHERE p.asset_id = ?
            """,
            (asset_id,),
        )
        return dict(row) if row else None

    def get_outline_projection_by_outline_id(self, outline_id: str) -> dict[str, Any] | None:
        """按运行态 outline_id 反查权威 asset_id，兼容旧链接。

        调用方仍应把返回的 asset_id 当作后续提案与确认流程的唯一主键；
        outline_id 只是运行态投影的标识，不能成为第二个权威写入入口。
        """
        row = self._db.query_one(
            """
            SELECT p.asset_id, p.outline_id, p.project_id, p.revision, p.confirmed_request_id,
                   o.level, o.volume_id, o.chapter_id, o.covers_from, o.covers_to,
                   o.content, o.payload, o.status, o.updated_at
            FROM outline_asset_projections AS p
            JOIN outlines AS o ON o.outline_id = p.outline_id
            WHERE p.outline_id = ?
            """,
            (outline_id,),
        )
        return dict(row) if row else None

    def list_outline_line_links(self, asset_id: str) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            """
            SELECT l.line_asset_id, l.role
            FROM outline_asset_projections AS p
            JOIN outline_narrative_line_links AS l ON l.outline_id = p.outline_id
            WHERE p.asset_id = ? ORDER BY l.line_asset_id
            """,
            (asset_id,),
        )
        return [dict(row) for row in rows]

    def list_narrative_line_projections(self, project_id: str) -> list[dict[str, Any]]:
        """读取叙事线运行态投影（规格 12.2 的字段）。

        与 `list_active_narrative_lines` 的区别：那个读的是**权威**
        `bible_assets`，这个读的是**投影**表 `narrative_lines`。
        一致性校验要同时拿到两边才能比对，所以两个方法都得存在。
        绝不写库。
        """
        rows = self._db.query_all(
            """
            SELECT line_id, project_id, line_type, title, description, status,
                   current_stage, target_stage, last_active_chapter,
                   stall_threshold, updated_at
            FROM narrative_lines
            WHERE project_id = ?
            ORDER BY title
            """,
            (project_id,),
        )
        return [dict(row) for row in rows]

    def get_outline_patch_proposal(self, patch_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            "SELECT * FROM outline_patch_proposals WHERE patch_id = ?", (patch_id,)
        )
        return dict(row) if row else None

    def list_narrative_line_projection(self, project_id: str) -> list[dict[str, Any]]:
        """读取叙事线资产的 Phase 6 运行态投影。"""
        rows = self._db.query_all(
            """
            SELECT n.line_id, n.project_id, n.line_type, n.title, n.description, n.status,
                   n.current_stage, n.target_stage, n.last_active_chapter, n.stall_threshold,
                   a.asset_id, a.status AS asset_status
            FROM narrative_lines AS n
            JOIN bible_assets AS a ON a.asset_id = n.line_id
            WHERE n.project_id = ?
            ORDER BY n.title
            """,
            (project_id,),
        )
        return [dict(row) for row in rows]


def _escape_like(raw: str) -> str:
    """转义 LIKE 的通配符。

    与 `search.py` 里的同名逻辑一致：用户搜「50%」不该匹配任意内容。
    这里单独实现一份而不是从 search.py 导入，是因为那边的函数同时
    返回 escape 字符并加了首尾 `%`，签名对不上；两处都只有三个 replace。
    """
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class FactRepository:
    """事实断言与事件的只读访问（规格第 14 章）。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def get_active_facts(
        self, project_id: str, entity_id: str, *, as_of_chapter: int | None = None
    ) -> list[dict[str, Any]]:
        """取实体在指定章节时点的有效事实。

        规格 26.3 `GET /api/characters/{id}/facts`。

        时间旅行查询：valid_from <= N AND (valid_to IS NULL OR valid_to > N)。
        as_of_chapter 为 None 表示取当前最新状态。
        """
        if as_of_chapter is None:
            rows = self._db.query_all(
                """
                SELECT assertion_id, attribute, value, valid_from_chapter
                FROM fact_assertions
                WHERE project_id = ? AND entity_id = ? AND status = 'canon'
                  AND valid_to_chapter IS NULL
                ORDER BY attribute
                """,
                (project_id, entity_id),
            )
        else:
            rows = self._db.query_all(
                """
                SELECT assertion_id, attribute, value, valid_from_chapter
                FROM fact_assertions
                WHERE project_id = ? AND entity_id = ? AND status = 'canon'
                  AND valid_from_chapter <= ?
                  AND (valid_to_chapter IS NULL OR valid_to_chapter > ?)
                ORDER BY attribute
                """,
                (project_id, entity_id, as_of_chapter, as_of_chapter),
            )
        return [dict(row) for row in rows]

    def get_fact_value(
        self, project_id: str, entity_id: str, attribute: str, *, as_of_chapter: int | None = None
    ) -> str | None:
        """取单个属性的值。连续性检查的主要查询形态。"""
        facts = self.get_active_facts(project_id, entity_id, as_of_chapter=as_of_chapter)
        for fact in facts:
            if fact["attribute"] == attribute:
                return fact["value"]
        return None

    def list_events_for_chapter(self, chapter_id: str) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            """
            SELECT * FROM truth_events
            WHERE chapter_id = ?
            ORDER BY scene_index, created_at
            """,
            (chapter_id,),
        )
        return [dict(row) for row in rows]

    def list_open_conflicts(self, project_id: str) -> list[dict[str, Any]]:
        """未处理的冲突。

        规格 14.4：blocker 必须阻断提交。事实网关查这个。
        标记为 intentional 的不再返回。
        """
        rows = self._db.query_all(
            """
            SELECT * FROM fact_conflicts
            WHERE project_id = ? AND resolution = 'open'
            ORDER BY CASE severity
                       WHEN 'blocker' THEN 0 WHEN 'major' THEN 1 ELSE 2 END,
                     created_at
            """,
            (project_id,),
        )
        return [dict(row) for row in rows]
    def asset_refs(self, project_id: str) -> tuple[set[str], dict[str, str]]:
        """本项目有效设定的 (全部 asset_id, 唯一名字 → asset_id)。

        走 active_bible_assets 视图：事实不该挂到回收站里或已拒绝的设定上。

        重名的名字不进映射：两个「青岚宗」对应哪一个没有唯一答案，
        猜错会把事实挂到另一个实体上，比丢掉这条更难发现。
        """
        rows = self._db.query_all(
            "SELECT asset_id, name FROM active_bible_assets WHERE project_id = ?", (project_id,)
        )
        ids = {row["asset_id"] for row in rows}
        seen: dict[str, list[str]] = {}
        for row in rows:
            name = (row["name"] or "").strip()
            if name:
                seen.setdefault(name, []).append(row["asset_id"])
        return ids, {name: found[0] for name, found in seen.items() if len(found) == 1}

    def existing_event_ids(self, event_ids: list[str]) -> set[str]:
        if not event_ids:
            return set()
        placeholders = ", ".join("?" for _ in event_ids)
        return {
            row["event_id"]
            for row in self._db.query_all(
                f"SELECT event_id FROM truth_events WHERE event_id IN ({placeholders})",
                list(event_ids),
            )
        }

    def insert_candidate_events(
        self, *, events: list[dict[str, Any]], causes: list[tuple[str, str]]
    ) -> None:
        """写入草稿事件；status 固定为 candidate，绝不提升 Canon。"""
        with self._db.transaction():
            if events:
                self._db.execute_many(
                    """
                    INSERT OR IGNORE INTO truth_events
                        (event_id, project_id, chapter_id, scene_index, event_type,
                         subject_id, object_id, predicate, value_before, value_after,
                         timeline_position, confidence, source_span_start, source_span_end,
                         status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'candidate', ?)
                    """,
                    [
                        (
                            item["event_id"], item["project_id"], item["chapter_id"],
                            item.get("scene_index"), item["event_type"], item["subject_id"],
                            item.get("object_id"), item["predicate"], item.get("value_before"),
                            item.get("value_after"), item.get("timeline_position"),
                            item["confidence"], item["source_span_start"],
                            item["source_span_end"], item["created_at"],
                        )
                        for item in events
                    ],
                )
            if causes:
                self._db.execute_many(
                    """
                    INSERT OR IGNORE INTO truth_event_causes (event_id, caused_by_id)
                    VALUES (?, ?)
                    """,
                    causes,
                )

    def list_effective_assertions(self, project_id: str, chapter_number: int) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            """
            SELECT * FROM fact_assertions
            WHERE project_id = ? AND status = 'canon'
              AND valid_from_chapter <= ?
              AND (valid_to_chapter IS NULL OR valid_to_chapter > ?)
            ORDER BY entity_id, attribute
            """,
            (project_id, chapter_number, chapter_number),
        )
        return [dict(row) for row in rows]

    def list_assertion_sources(self, assertion_id: str) -> list[str]:
        rows = self._db.query_all(
            "SELECT event_id FROM fact_assertion_sources WHERE assertion_id = ? ORDER BY event_id",
            (assertion_id,),
        )
        return [row["event_id"] for row in rows]

    def create_conflict(self, conflict: dict[str, Any]) -> str:
        self._db.execute(
            """
            INSERT INTO fact_conflicts
                (conflict_id, project_id, chapter_id, conflict_type, severity,
                 description, new_event_id, existing_assertion_id, resolution,
                 resolution_reason, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', NULL, ?)
            """,
            (
                conflict["conflict_id"], conflict["project_id"], conflict["chapter_id"],
                conflict["conflict_type"], conflict["severity"], conflict["description"],
                conflict.get("new_event_id"), conflict.get("existing_assertion_id"),
                conflict["created_at"],
            ),
        )
        return conflict["conflict_id"]

    def find_conflict(self, *, project_id: str, chapter_id: str, conflict_type: str,
                      new_event_id: str | None, existing_assertion_id: str | None) -> dict[str, Any] | None:
        row = self._db.query_one(
            """
            SELECT * FROM fact_conflicts
            WHERE project_id = ? AND chapter_id = ? AND conflict_type = ?
              AND (new_event_id IS ? OR new_event_id = ?)
              AND (existing_assertion_id IS ? OR existing_assertion_id = ?)
            ORDER BY created_at DESC LIMIT 1
            """,
            (project_id, chapter_id, conflict_type, new_event_id, new_event_id,
             existing_assertion_id, existing_assertion_id),
        )
        return dict(row) if row else None

    def mark_conflict_intentional(self, conflict_id: str, reason: str, resolved_at: str) -> None:
        if not reason.strip():
            raise ValueError("有意为之例外必须记录原因。")
        affected = self._db.execute(
            """
            UPDATE fact_conflicts
            SET resolution = 'intentional', resolution_reason = ?, resolved_at = ?
            WHERE conflict_id = ? AND resolution = 'open'
            """,
            (reason, resolved_at, conflict_id),
        )
        if affected != 1:
            raise ValueError("冲突不存在或已处理，无法标记有意为之。")


class UsageRepository:
    """token 与费用用量的只读聚合（`agent_runs` 的真实 usage）。

    ## 数据来自哪里，以及为什么这件事必须说清楚

    `agent_runs` 的 `input_tokens` / `output_tokens` / `cached_tokens` / `cost`
    由 BaseAgent 在每次调用后写入，值来自 Provider 返回的真实 usage，
    不是本地估算。所以这里的数字可以直接给用户看。

    但反过来也成立：**没有 run 记录就没有用量**。未接线的能力槽位、
    纯本地计算的节点都不会产生行，聚合结果自然为 0。UI 必须把「统计到 0」
    与「功能没接」区分开——前者是事实，后者是缺陷，混在一起会让用户
    以为自己没花钱。

    `cost` 依赖 model_configs 上的价格配置。用户没填价格时 Provider 算不出
    金额，`cost` 会是 0 而 token 数正常。因此聚合额外返回
    `runs_without_cost`：它大于 0 就说明金额被低估了，UI 得如实说明，
    不能把一个偏低的数字当成账单。
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    #: 与 jobs 关联的过滤条件。agent_runs 自身没有 project_id
    #: （迁移 002 的形态），只能经 job_id 反查——因此没有 job 的 run
    #: （例如对话模式里的意图分发）在按项目过滤时不会被计入。
    _PROJECT_JOIN = """
        LEFT JOIN jobs AS j ON j.job_id = r.job_id
    """

    def _scope(
        self, project_id: str | None, since: str | None
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if project_id is not None:
            clauses.append("j.project_id = ?")
            params.append(project_id)
        if since is not None:
            clauses.append("r.created_at >= ?")
            params.append(since)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def summarize_totals(
        self, *, project_id: str | None = None, since: str | None = None
    ) -> dict[str, Any]:
        """总量：token、费用、调用次数、失败次数。"""
        where, params = self._scope(project_id, since)
        row = self._db.query_one(
            f"""
            SELECT
                COUNT(*)                                   AS run_count,
                COALESCE(SUM(r.input_tokens), 0)           AS input_tokens,
                COALESCE(SUM(r.output_tokens), 0)          AS output_tokens,
                COALESCE(SUM(r.cached_tokens), 0)          AS cached_tokens,
                COALESCE(SUM(r.cost), 0)                   AS cost,
                COALESCE(SUM(r.retry_count), 0)            AS retry_count,
                SUM(CASE WHEN r.status != 'ok' THEN 1 ELSE 0 END) AS failed_runs,
                SUM(CASE WHEN r.cost = 0 AND (r.input_tokens > 0 OR r.output_tokens > 0)
                         THEN 1 ELSE 0 END)                AS runs_without_cost,
                MIN(r.created_at)                          AS first_run_at,
                MAX(r.created_at)                          AS last_run_at
            FROM agent_runs AS r
            {self._PROJECT_JOIN}
            {where}
            """,
            params,
        )
        return dict(row) if row is not None else {}

    def summarize_by_agent(
        self, *, project_id: str | None = None, since: str | None = None
    ) -> list[dict[str, Any]]:
        """按 Agent 分组。用户想知道钱花在哪个环节上。

        同时带出 `capability_slot` 与 `model_name`：定位「哪个槽位在烧钱」
        比只看 agent_id 更直接。`model_name` 取最近一次运行的值——
        历史上换过模型时，显示当前在用的那个更有意义。
        """
        where, params = self._scope(project_id, since)
        rows = self._db.query_all(
            f"""
            SELECT
                r.agent_id,
                r.capability_slot,
                COUNT(*)                          AS run_count,
                COALESCE(SUM(r.input_tokens), 0)  AS input_tokens,
                COALESCE(SUM(r.output_tokens), 0) AS output_tokens,
                COALESCE(SUM(r.cached_tokens), 0) AS cached_tokens,
                COALESCE(SUM(r.cost), 0)          AS cost,
                SUM(CASE WHEN r.status != 'ok' THEN 1 ELSE 0 END) AS failed_runs,
                COALESCE(AVG(r.latency_ms), 0)    AS avg_latency_ms,
                MAX(r.created_at)                 AS last_run_at,
                (SELECT r2.model_name FROM agent_runs AS r2
                   WHERE r2.agent_id = r.agent_id
                   ORDER BY r2.created_at DESC LIMIT 1) AS model_name
            FROM agent_runs AS r
            {self._PROJECT_JOIN}
            {where}
            GROUP BY r.agent_id, r.capability_slot
            ORDER BY cost DESC, input_tokens + output_tokens DESC, r.agent_id
            """,
            params,
        )
        return [dict(row) for row in rows]

    def summarize_by_day(
        self, *, project_id: str | None = None, since: str | None = None, limit: int = 30
    ) -> list[dict[str, Any]]:
        """按天分组，最近的在前。

        `created_at` 是 ISO 8601 文本，取前 10 位就是日期——
        比 `date()` 函数更稳：后者对带时区偏移的串会做 UTC 归一化，
        导致本地深夜的调用被算到前一天。
        """
        where, params = self._scope(project_id, since)
        rows = self._db.query_all(
            f"""
            SELECT
                substr(r.created_at, 1, 10)       AS day,
                COUNT(*)                          AS run_count,
                COALESCE(SUM(r.input_tokens), 0)  AS input_tokens,
                COALESCE(SUM(r.output_tokens), 0) AS output_tokens,
                COALESCE(SUM(r.cost), 0)          AS cost
            FROM agent_runs AS r
            {self._PROJECT_JOIN}
            {where}
            GROUP BY day
            ORDER BY day DESC
            LIMIT ?
            """,
            [*params, limit],
        )
        return [dict(row) for row in rows]

    def list_runs_by_chapter(
        self, chapter_id: str, *, limit: int = 100, status: str | None = None
    ) -> list[dict[str, Any]]:
        """某一章的调用记录，倒序，带上 Agent 的中文名与分组。

        ## 与 `list_recent_runs` 的分工

        那个按**项目**过滤，服务于控制台的用量账单，显示的是原始 `agent_id`。
        这个按**章节**过滤并 JOIN `agents` 取中文名，服务于创作日志——
        用户在写第 35 章时想知道「刚才这一章都发生了什么」，
        而不是「这个项目一共花了多少钱」。

        `agent_runs` 自身没有 chapter_id（迁移 002 的形态），只能经 job_id
        反查 `jobs.chapter_id`。因此**没有 job 的 run 不会出现在这里**——
        对话模式里的意图分发就属于这一类。这不是遗漏：那些调用不属于
        某一章的创作过程。

        不返回 `output_payload` 与 `evidence`：它们可能有几万字，
        而这是个列表接口（规格 19.3 也要求不记录完整 prompt）。
        """
        clauses = ["j.chapter_id = ?"]
        params: list[Any] = [chapter_id]
        if status is not None:
            clauses.append("r.status = ?")
            params.append(status)

        rows = self._db.query_all(
            f"""
            SELECT
                r.run_id, r.job_id, r.agent_id, r.node_name, r.capability_slot,
                r.provider, r.model_name, r.input_tokens, r.output_tokens,
                r.cached_tokens, r.cost, r.latency_ms, r.status,
                r.error_type, r.error_detail, r.retry_count, r.created_at,
                j.project_id, j.job_type,
                a.agent_name, a.agent_group
            FROM agent_runs AS r
            JOIN jobs AS j ON j.job_id = r.job_id
            LEFT JOIN agents AS a ON a.agent_id = r.agent_id
            WHERE {' AND '.join(clauses)}
            ORDER BY r.created_at DESC, r.rowid DESC
            LIMIT ?
            """,
            [*params, limit],
        )
        return [dict(row) for row in rows]

    def list_runs_by_job(self, job_id: str, *, limit: int = 200) -> list[dict[str, Any]]:
        """一次任务的调用记录，**正序**，带 Agent 中文名与分组。

        与 `list_runs_by_chapter` 的分工：那个按章节倒序，回答「这一章
        最近发生了什么」；这个按任务正序，服务于工作流时间线——
        时间线是从头到尾读的（总编先跑、审校后跑），倒序会把因果读反。

        只返回**确实发生过的调用**。还没跑到的节点这里没有，也不该有：
        后端没有「计划节点清单」，编一份等待中的节点列表出来是交接文档
        明令禁止的（设计稿旁注也写了「不显示百分比，后端只给阶段与耗时」）。

        不返回 `output_payload` 与 `evidence`：可能有几万字，列表接口
        不带（规格 19.3）。
        """
        rows = self._db.query_all(
            """
            SELECT
                r.run_id, r.job_id, r.agent_id, r.node_name, r.capability_slot,
                r.provider, r.model_name, r.input_tokens, r.output_tokens,
                r.cached_tokens, r.cost, r.latency_ms, r.status,
                r.error_type, r.error_detail, r.retry_count, r.created_at,
                j.project_id, j.job_type,
                a.agent_name, a.agent_group
            FROM agent_runs AS r
            JOIN jobs AS j ON j.job_id = r.job_id
            LEFT JOIN agents AS a ON a.agent_id = r.agent_id
            WHERE r.job_id = ?
            ORDER BY r.created_at ASC, r.rowid ASC
            LIMIT ?
            """,
            (job_id, limit),
        )
        return [dict(row) for row in rows]

    def count_runs_by_job(self, job_id: str) -> int:
        """一次任务的调用总条数，不受 limit 影响，给截断判断用。"""
        value = self._db.query_scalar(
            "SELECT COUNT(*) FROM agent_runs WHERE job_id = ?", (job_id,)
        )
        return int(value or 0)

    def count_runs_by_chapter_status(self, chapter_id: str) -> dict[str, int]:
        """某一章各状态的条数。

        给筛选器上的计数用。前端不能拿已截断的列表去数——
        `limit` 之外还有记录时，数出来的是「这一页有几条」而不是「一共有几条」，
        而筛选器上的数字必须是后者。
        """
        rows = self._db.query_all(
            """
            SELECT r.status, COUNT(*) AS count
            FROM agent_runs AS r
            JOIN jobs AS j ON j.job_id = r.job_id
            WHERE j.chapter_id = ?
            GROUP BY r.status
            """,
            (chapter_id,),
        )
        return {str(row["status"]): int(row["count"]) for row in rows}

    def list_recent_runs(
        self, *, project_id: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        """最近的调用明细。

        **不返回 `output_payload` 与 `evidence`**：它们可能有几万字，
        而这个接口是给控制台列表用的。需要详情时另查单条。
        规格 19.3 也要求不记录完整 prompt，只留 hash。
        """
        where, params = self._scope(project_id, None)
        rows = self._db.query_all(
            f"""
            SELECT
                r.run_id, r.job_id, r.agent_id, r.node_name, r.capability_slot,
                r.provider, r.model_name, r.input_tokens, r.output_tokens,
                r.cached_tokens, r.cost, r.latency_ms, r.status,
                r.error_type, r.error_detail, r.retry_count, r.created_at,
                j.project_id
            FROM agent_runs AS r
            {self._PROJECT_JOIN}
            {where}
            ORDER BY r.created_at DESC
            LIMIT ?
            """,
            [*params, limit],
        )
        return [dict(row) for row in rows]


class StoryHealthRepository:
    """故事健康的确定性统计（右栏健康报告的数据源）。

    ## 这里给的是计数，不是诊断

    规格第 16 章第 8 项要求「更新故事健康报告」，但迁移 001-013 没有健康
    报告载体，本轮也不新增表——`postcommit_service._handle_health_report`
    已经为此写下判断：产出确定性快照，并用 `is_model_generated=False`
    标注它不是模型评估。这个仓储沿用同一口径与同一批计数项，
    让面板显示的数字与提交后闭环审计里的数字对得上。

    绝不把计数包装成「健康分」：一个无法校准的百分制总分会被用户当作
    可信结论（规格 17.2 已经为 findings 拒绝过同样的东西）。
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    def summarize(self, project_id: str) -> dict[str, Any]:
        """项目级确定性快照。

        与 postcommit 健康快照相同的四项在前（未处理冲突、blocker 冲突、
        已提交章节、有效事实断言），后面几项是面板额外需要的规模信息。
        """
        row = self._db.query_one(
            """
            SELECT
                (SELECT COUNT(*) FROM fact_conflicts
                   WHERE project_id = ? AND resolution = 'open') AS open_conflicts,
                (SELECT COUNT(*) FROM fact_conflicts
                   WHERE project_id = ? AND resolution = 'open'
                     AND severity = 'blocker') AS open_blocker_conflicts,
                (SELECT COUNT(*) FROM active_chapters
                   WHERE project_id = ? AND status = 'committed') AS committed_chapters,
                (SELECT COUNT(*) FROM fact_assertions
                   WHERE project_id = ? AND status = 'canon'
                     AND valid_to_chapter IS NULL) AS active_assertions,
                (SELECT COUNT(*) FROM active_chapters WHERE project_id = ?) AS total_chapters,
                (SELECT COALESCE(SUM(word_count), 0) FROM active_chapters
                   WHERE project_id = ? AND status = 'committed') AS committed_words
            """,
            (project_id,) * 6,
        )
        return dict(row) if row is not None else {}

    def count_unresolved_findings(self, project_id: str) -> dict[str, int]:
        """按严重度统计未解决意见。

        经 jobs 反查项目：findings 自身只有 job_id 与 chapter_id。
        """
        rows = self._db.query_all(
            """
            SELECT f.severity, COUNT(*) AS count
            FROM findings AS f
            JOIN jobs AS j ON j.job_id = f.job_id
            WHERE j.project_id = ? AND f.resolved = 0
              AND NOT EXISTS (SELECT 1 FROM finding_supersessions s WHERE s.finding_id = f.finding_id)
            GROUP BY f.severity
            """,
            (project_id,),
        )
        return {str(row["severity"]): int(row["count"]) for row in rows}

    def count_pending_proposals(self, project_id: str) -> int:
        """待确认的设定提案数（`candidate` 层）。

        走 `active_bible_assets` 视图：已拒绝与已删除的不该算成待办
        （架构守卫 `test_active_asset_reads_go_through_the_view` 钉住了这条）。
        """
        return int(
            self._db.query_scalar(
                """
                SELECT COUNT(*) FROM active_bible_assets
                WHERE project_id = ? AND status = 'candidate'
                """,
                (project_id,),
            )
            or 0
        )

    def latest_chapter_metrics(self, project_id: str, *, limit: int = 5) -> list[dict[str, Any]]:
        """最近几章的确定性文本指标（`chapter_metrics`）。

        这些是统计量而非评价：字数、场景数、是否有钩子、句长方差等。
        面板用它们展示趋势，不做好坏判断。
        """
        rows = self._db.query_all(
            """
            SELECT c.chapter_number, c.title, m.*
            FROM chapter_metrics AS m
            JOIN chapters AS c ON c.chapter_id = m.chapter_id
            WHERE c.project_id = ?
            ORDER BY c.chapter_number DESC
            LIMIT ?
            """,
            (project_id, limit),
        )
        return [dict(row) for row in rows]


class AgentRepository:
    """Agent 注册表与模型绑定的只读访问（规格 3.2、3.5）。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, agent_id: str) -> dict[str, Any] | None:
        row = self._db.query_one("SELECT * FROM agents WHERE agent_id = ?", (agent_id,))
        return dict(row) if row else None

    def list_all(self) -> list[dict[str, Any]]:
        rows = self._db.query_all("SELECT * FROM agents ORDER BY agent_group, agent_id")
        return [dict(row) for row in rows]

    def list_capability_bindings(self) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            """
            SELECT cb.capability_slot, cb.model_config_id, cb.context_budget,
                   mc.model_name, mc.provider_id, mp.display_name AS provider_name
            FROM capability_bindings AS cb
            LEFT JOIN model_configs AS mc ON mc.model_config_id = cb.model_config_id
            LEFT JOIN model_providers AS mp ON mp.provider_id = mc.provider_id
            ORDER BY cb.capability_slot
            """
        )
        return [dict(row) for row in rows]

    def list_unbound_slots(self) -> list[str]:
        """未绑定模型的槽位。

        规格 18.5：未绑定必需槽位时相关功能按钮置灰并提示需要先配置，
        不得静默失败或回退到任何内置模型。`GET /api/readiness` 用这个。
        """
        rows = self._db.query_all(
            "SELECT capability_slot FROM capability_bindings WHERE model_config_id IS NULL"
        )
        return [row["capability_slot"] for row in rows]


class JobRepository:
    """任务只读访问（规格 26.5）。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, job_id: str) -> dict[str, Any] | None:
        row = self._db.query_one("SELECT * FROM jobs WHERE job_id = ?", (job_id,))
        return dict(row) if row else None

    def list(
        self,
        *,
        project_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """分页读取任务及所属作品、章节名称；此类仍然只读。"""
        clauses: list[str] = []
        params: list[Any] = []
        if project_id is not None:
            clauses.append("jobs.project_id = ?")
            params.append(project_id)
        if status is not None:
            clauses.append("jobs.status = ?")
            params.append(status)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        total = int(self._db.query_scalar(f"SELECT COUNT(*) FROM jobs{where}", params) or 0)
        # LEFT JOIN 带出 dismissed_at（迁移 023 的 job_dismissals）。
        # 这个列表不按它过滤——划掉只影响首页待办，运行日志要能翻到所有任务；
        # 但要把值报出来，界面才能标出「这条已经划掉了」。
        # 名称一起读取，避免界面逐行请求；缺失或不属于本作品的章节不应隐藏任务。
        rows = self._db.query_all(
            f"SELECT jobs.*, d.dismissed_at, p.title AS project_title,"
            f" c.title AS chapter_title, c.chapter_number FROM jobs"
            f" LEFT JOIN job_dismissals AS d ON d.job_id = jobs.job_id"
            f" LEFT JOIN projects AS p ON p.project_id = jobs.project_id"
            f" LEFT JOIN chapters AS c ON c.chapter_id = jobs.chapter_id"
            f" AND c.project_id = jobs.project_id"
            f"{where} ORDER BY jobs.created_at DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        )
        return [dict(row) for row in rows], total

    def list_unfinished(self) -> list[dict[str, Any]]:
        """崩溃恢复：列出可续跑任务。

        规格 9.2：应用崩溃或退出后，重启必须能列出未完成任务并支持续跑。
        规格 26.5 `GET /api/jobs/unfinished`。
        """
        rows = self._db.query_all(
            """
            SELECT *
            FROM jobs
            WHERE status IN ('running', 'paused', 'awaiting_user')
            ORDER BY updated_at DESC
            """
        )
        return [dict(row) for row in rows]

    def list_findings(self, job_id: str, *, severity: str | None = None) -> list[dict[str, Any]]:
        sql = ("SELECT f.*, s.superseded_at, s.superseded_reason FROM findings f "
               "LEFT JOIN finding_supersessions s ON s.finding_id = f.finding_id WHERE f.job_id = ?")
        params: list[Any] = [job_id]
        if severity is not None:
            sql += " AND severity = ?"
            params.append(severity)
        sql += """ ORDER BY CASE severity
                     WHEN 'blocker' THEN 0 WHEN 'major' THEN 1 ELSE 2 END, created_at"""
        return [dict(row) for row in self._db.query_all(sql, params)]

    def list_findings_by_chapter(
        self,
        chapter_id: str,
        *,
        category: str | None = None,
        source_agent: str | None = None,
        include_resolved: bool = False,
        revision_round: int | None = None,
        source_candidate_id: str | None = None,
        source_draft_hash: str | None = None,
        unrecorded_version: bool = False,
    ) -> list[dict[str, Any]]:
        """某章的全部 findings，跨 job 汇总（右栏审校面板的数据源）。

        ## 为什么不能只按 job_id 查

        `list_findings` 是工作流内部视角：一次运行产出一批意见。但右栏面板
        的视角是「我现在打开的这一章有哪些待处理意见」——用户不知道也不该
        知道 job_id。一章可能被生成、审校、修订多轮，每轮一个 job，
        只查最后一个 job 会漏掉前几轮尚未解决的意见。

        默认排除已处理或已失效意见。换候选让意见失效，不会改写用户的
        resolved 决定；需要回看全部历史时显式传 `include_resolved=True`。

        `revision_round` 降序在前：同一处问题的最新一轮意见更准，
        旧轮次的表述可能已经被修订过程作废。
        """
        sql = ("SELECT f.*, s.superseded_at, s.superseded_reason, p.review_id, p.review_batch_id, "
               "p.source_candidate_id, p.source_draft_hash FROM findings f "
               "LEFT JOIN finding_supersessions s ON s.finding_id = f.finding_id "
               "LEFT JOIN finding_review_members m ON m.finding_id = f.finding_id "
               "LEFT JOIN finding_review_provenance p ON p.review_id = m.review_id WHERE f.chapter_id = ?")
        params: list[Any] = [chapter_id]
        if not include_resolved:
            sql += " AND f.resolved = 0 AND s.superseded_at IS NULL"
        if category is not None:
            sql += " AND f.category = ?"
            params.append(category)
        if source_agent is not None:
            sql += " AND f.source_agent = ?"
            params.append(source_agent)
        if revision_round is not None:
            sql += " AND f.revision_round = ?"
            params.append(revision_round)
        if source_candidate_id is not None:
            sql += " AND COALESCE(p.source_candidate_id, '') = ?"
            params.append(source_candidate_id)
        if source_draft_hash is not None:
            sql += " AND p.source_draft_hash = ?"
            params.append(source_draft_hash)
        if unrecorded_version:
            sql += " AND p.review_id IS NULL"
        sql += """ ORDER BY CASE f.severity
                     WHEN 'blocker' THEN 0 WHEN 'major' THEN 1 ELSE 2 END,
                   f.revision_round DESC, f.created_at"""
        return [dict(row) for row in self._db.query_all(sql, params)]

    def list_finding_review_rounds(
        self, chapter_id: str, *, include_history: bool = False,
    ) -> list[dict[str, Any]]:
        """返回实际完成轮次，包括零意见轮；不从意见数量推断查验覆盖。"""
        sql = (
            "SELECT r.*, p.review_batch_id, p.source_candidate_id, p.source_draft_hash, "
            "p.revision_round, p.checked_sources, p.superseded_at FROM finding_review_rounds r "
            "LEFT JOIN finding_review_provenance p ON p.review_id = r.review_id "
            "WHERE r.chapter_id = ?"
        )
        if not include_history:
            sql += (
                " AND p.superseded_at IS NULL AND (p.review_id IS NOT NULL OR NOT EXISTS "
                "(SELECT 1 FROM finding_review_rounds newer WHERE newer.job_id = r.job_id "
                "AND newer.completed_at > r.completed_at))"
            )
        sql += " ORDER BY r.completed_at DESC, r.review_id"
        result = []
        for row in self._db.query_all(sql, (chapter_id,)):
            item = dict(row)
            try:
                sources = json.loads(item.get("checked_sources") or "[]")
            except (TypeError, json.JSONDecodeError):
                sources = []
            item["checked_sources"] = [value for value in sources if isinstance(value, str)] if isinstance(sources, list) else []
            result.append(item)
        return result

    def count_blockers(self, job_id: str) -> int:
        """未解决的 blocker 数量。

        规格 17.2：门禁只看 blocker 数量与用户确认，
        不使用无法校准的百分制总分。
        """
        return int(
            self._db.query_scalar(
                """
                SELECT COUNT(*) FROM findings f
                WHERE job_id = ? AND severity = 'blocker' AND resolved = 0
                  AND NOT EXISTS (SELECT 1 FROM finding_supersessions s WHERE s.finding_id = f.finding_id)
                """,
                (job_id,),
            )
            or 0
        )


class PostcommitRepository:
    """提交后闭环任务只读访问（规格第 16 章、26.6）。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def list_for_chapter(self, chapter_id: str) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            "SELECT * FROM postcommit_tasks WHERE chapter_id = ? ORDER BY created_at",
            (chapter_id,),
        )
        return [dict(row) for row in rows]

    def list_pending(self, *, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            """
            SELECT * FROM postcommit_tasks
            WHERE status IN ('pending', 'failed')
            ORDER BY created_at
            LIMIT ?
            """,
            (limit,),
        )
        return [dict(row) for row in rows]

    def list_pending_vector_ops(self, *, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            """
            SELECT * FROM vector_outbox
            WHERE status IN ('pending', 'failed')
            ORDER BY created_at
            LIMIT ?
            """,
            (limit,),
        )
        return [dict(row) for row in rows]


class LorebookRepository:
    """Lorebook 只读访问（规格 11.1、11.2）。

    规格 11.2 给了两条注入路径，第 3 项「标签命中的 Lorebook 按 weight 降序」
    与第 4 项「always_on 的 Lorebook 按 weight 降序」。两者都在这里，
    且都按 weight 降序返回——Context Builder 直接按返回顺序注入。
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    def _to_dict(self, row: Any) -> dict[str, Any]:
        entry = dict(row)
        tags = self._db.query_all(
            "SELECT tag FROM lorebook_tags WHERE entry_id = ? ORDER BY tag",
            (row["entry_id"],),
        )
        entry["tags"] = [t["tag"] for t in tags]
        entry["always_on"] = bool(entry["always_on"])
        entry["enabled"] = bool(entry["enabled"])
        return entry

    def get(self, entry_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            "SELECT * FROM lorebook_entries WHERE entry_id = ?", (entry_id,)
        )
        return self._to_dict(row) if row else None

    def list_by_project(
        self, project_id: str, *, enabled_only: bool = False
    ) -> list[dict[str, Any]]:
        """项目内全部条目，按 weight 降序。

        管理界面要看到禁用的条目（否则用户找不到自己停用过什么），
        所以 `enabled_only` 默认 False。Context Builder 传 True。
        """
        sql = "SELECT * FROM lorebook_entries WHERE project_id = ?"
        params: list[Any] = [project_id]
        if enabled_only:
            sql += " AND enabled = 1"
        # 末位按 title 排序让同权重条目的顺序稳定——否则两次组装可能
        # 产生不同的 content_hash，缓存与复现都会失效。
        sql += " ORDER BY weight DESC, title"
        return [self._to_dict(row) for row in self._db.query_all(sql, params)]

    def find_by_tags(
        self,
        project_id: str,
        tags: list[str],
        *,
        enabled_only: bool = True,
    ) -> list[dict[str, Any]]:
        """标签命中的条目，按 weight 降序（规格 11.2 第 3 项）。

        命中任一标签即返回（OR 语义）：本章出场角色的标签是并集，
        要求全部命中会让绝大多数条目落空。
        """
        cleaned = sorted({t.strip() for t in tags if t and t.strip()})
        if not cleaned:
            return []

        placeholders = ",".join("?" for _ in cleaned)
        sql = f"""
            SELECT e.* FROM lorebook_entries AS e
            JOIN lorebook_tags AS t ON t.entry_id = e.entry_id
            WHERE e.project_id = ? AND t.tag IN ({placeholders})
        """
        params: list[Any] = [project_id, *cleaned]
        if enabled_only:
            sql += " AND e.enabled = 1"
        sql += " GROUP BY e.entry_id ORDER BY e.weight DESC, e.title"

        return [self._to_dict(row) for row in self._db.query_all(sql, params)]

    def list_always_on(
        self, project_id: str, *, enabled_only: bool = True
    ) -> list[dict[str, Any]]:
        """常驻注入的条目，按 weight 降序（规格 11.2 第 4 项）。"""
        sql = "SELECT * FROM lorebook_entries WHERE project_id = ? AND always_on = 1"
        params: list[Any] = [project_id]
        if enabled_only:
            sql += " AND enabled = 1"
        sql += " ORDER BY weight DESC, title"
        return [self._to_dict(row) for row in self._db.query_all(sql, params)]

    def list_tags(self, project_id: str) -> list[dict[str, Any]]:
        """项目内的 Lorebook 标签及使用次数。"""
        rows = self._db.query_all(
            """
            SELECT t.tag AS tag, COUNT(*) AS entry_count
            FROM lorebook_tags AS t
            JOIN lorebook_entries AS e ON e.entry_id = t.entry_id
            WHERE e.project_id = ?
            GROUP BY t.tag
            ORDER BY entry_count DESC, t.tag
            """,
            (project_id,),
        )
        return [dict(row) for row in rows]

    def count_by_project(self, project_id: str) -> dict[str, int]:
        row = self._db.query_one(
            """
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN enabled = 1 THEN 1 ELSE 0 END) AS enabled_count,
                   SUM(CASE WHEN always_on = 1 AND enabled = 1 THEN 1 ELSE 0 END)
                       AS always_on_count
            FROM lorebook_entries WHERE project_id = ?
            """,
            (project_id,),
        )
        return {
            "total": int(row["total"] or 0),
            "enabled": int(row["enabled_count"] or 0),
            "always_on": int(row["always_on_count"] or 0),
        }


class ContextPacketRepository:
    """ContextPacket 只读访问（规格 11.3、26.5）。

    packet 是派生数据，删掉可以重建。存下来的目的是溯源与复现。
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, packet_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            "SELECT * FROM context_packets WHERE packet_id = ?", (packet_id,)
        )
        return dict(row) if row else None

    def list_sections(self, packet_id: str) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            """
            SELECT section_idx, source_type, source_id, content, token_count
            FROM context_packet_sections
            WHERE packet_id = ?
            ORDER BY section_idx
            """,
            (packet_id,),
        )
        return [dict(row) for row in rows]

    def list_by_chapter(self, chapter_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        """某章历史上组装过的 packet，最新在前。

        UI 要能显示「这一章每次生成分别注入了什么」。
        不返回 sections——那是详情接口的事。
        """
        rows = self._db.query_all(
            """
            SELECT p.*,
                   (SELECT COUNT(*) FROM context_packet_sections
                        WHERE packet_id = p.packet_id) AS section_count
            FROM context_packets AS p
            WHERE p.chapter_id = ?
            ORDER BY p.built_at DESC
            LIMIT ?
            """,
            (chapter_id, limit),
        )
        return [dict(row) for row in rows]

    def get_by_job(self, job_id: str) -> dict[str, Any] | None:
        """规格 26.5 `GET /api/jobs/{job_id}/context-packet`，含 `sections`。

        ## 为什么必须带 sections

        原先只 SELECT `context_packets` 一行，响应里没有 `sections` 键——
        于是这个接口只能回答「组装过一个包、多少 token」，回答不了
        「哪些设定被注入了」。而后者正是它唯一不可替代的用途：一段正文写得
        不好时，要先分清是**设定压根没进 prompt** 还是**进了但模型不行**。
        拿不到分档就分不清，只能对着烂正文猜。规格 26.5 声称这个接口给出
        上下文包，不带分档是名不副实。

        实测过一次这个缺口的代价：`scripts/e2e/write_chapter.py` 据此断言
        「第 2 章的包里没有前面章节的内容、记忆链断了」，而库里那一档在
        （`source_type=rolling_summary`、`source_id=chapter:1`）——
        接口的缺口让诊断工具谎报了病因，比它不工作更糟。

        ## 两条查询，不是 JOIN

        JOIN 会把 packet 的每一列在每个 section 上重复一遍，然后还要在 Python
        里去重还原成「一个包 + 一组分档」。这里只取**一个**包，所以复用
        `list_sections()` 各查一次更省也更直白，且不存在 N+1——
        循环里查库才是 N+1，而这里没有循环。

        `/api/context-packets/{packet_id}` 早就带 sections（走
        `ContextBuilder.load()`），所以这次改动是把两个接口拉回一致，
        不是新增一种形状。
        """
        row = self._db.query_one(
            """
            SELECT * FROM context_packets WHERE job_id = ?
            ORDER BY built_at DESC LIMIT 1
            """,
            (job_id,),
        )
        if row is None:
            return None
        packet = dict(row)
        packet["sections"] = self.list_sections(packet["packet_id"])
        return packet

    def find_by_content_hash(self, content_hash: str) -> list[dict[str, Any]]:
        """按 content_hash 找 packet（规格 11.3：用于缓存与复现）。

        同一个哈希出现多次说明两次组装的内容完全一致——
        这正是「复现」要证明的事。
        """
        rows = self._db.query_all(
            """
            SELECT packet_id, chapter_id, job_id, total_tokens, budget_limit, built_at
            FROM context_packets WHERE content_hash = ?
            ORDER BY built_at DESC
            """,
            (content_hash,),
        )
        return [dict(row) for row in rows]

    def get_cache_entry(self, request_key: str) -> dict[str, Any] | None:
        """取缓存索引记录（迁移 005）。"""
        row = self._db.query_one(
            "SELECT * FROM context_packet_cache WHERE request_key = ?", (request_key,)
        )
        return dict(row) if row else None

    def get_cache_entry_by_packet(self, packet_id: str) -> dict[str, Any] | None:
        """反查缓存索引。

        用途：`context_packets` 没有 project_id（迁移 002 的遗留），
        而缓存索引有——从 packet 回推所属项目时走这条路。
        """
        row = self._db.query_one(
            """
            SELECT * FROM context_packet_cache WHERE packet_id = ?
            ORDER BY created_at DESC LIMIT 1
            """,
            (packet_id,),
        )
        return dict(row) if row else None

    def compute_source_fingerprint(self, project_id: str) -> str:
        """算项目数据源的状态指纹。

        缓存有效性判定靠它：请求参数没变但设定改了时，缓存必须失效。
        用陈旧上下文继续生成是这个缓存最危险的失败形态——
        用户以为自己的修改已经生效，实际上模型看到的还是旧设定。

        **必须包含 `bible_asset_lifecycle`。** 软删除只写那张表的
        `changed_at`，不动 `bible_assets.updated_at`（见 Phase 3 的
        `delete_asset()`）。漏掉它意味着删掉的设定会继续被注入。

        用 `MAX(时间戳)` 加行数：时间戳捕捉修改，行数捕捉
        「删一条又加一条」这种时间戳可能相同的情况。
        """
        sql = """
            SELECT
                (SELECT COALESCE(MAX(updated_at), '') FROM bible_assets
                     WHERE project_id = ?) AS asset_ts,
                (SELECT COUNT(*) FROM bible_assets WHERE project_id = ?) AS asset_n,
                (SELECT COALESCE(MAX(l.changed_at), '') FROM bible_asset_lifecycle AS l
                     JOIN bible_assets AS a ON a.asset_id = l.asset_id
                     WHERE a.project_id = ?) AS lifecycle_ts,
                (SELECT COUNT(*) FROM bible_asset_lifecycle AS l
                     JOIN bible_assets AS a ON a.asset_id = l.asset_id
                     WHERE a.project_id = ?) AS lifecycle_n,
                (SELECT COUNT(*) FROM asset_tags AS t
                     JOIN bible_assets AS a ON a.asset_id = t.asset_id
                     WHERE a.project_id = ?) AS tag_n,
                (SELECT COALESCE(MAX(updated_at), '') FROM lorebook_entries
                     WHERE project_id = ?) AS lore_ts,
                (SELECT COUNT(*) FROM lorebook_entries WHERE project_id = ?) AS lore_n,
                (SELECT COUNT(*) FROM lorebook_tags AS t
                     JOIN lorebook_entries AS e ON e.entry_id = t.entry_id
                     WHERE e.project_id = ?) AS lore_tag_n,
                (SELECT COALESCE(MAX(updated_at), '') FROM active_chapters
                     WHERE project_id = ?) AS chapter_ts,
                (SELECT COUNT(*) FROM active_chapters WHERE project_id = ?) AS chapter_n,
                (SELECT COALESCE(updated_at, '') FROM projects
                     WHERE project_id = ?) AS project_ts
        """
        # 占位符数量从 SQL 里数出来，不手写常量：加一个子查询就要改两处，
        # 而漏改的表现是运行时 ProgrammingError（实测踩过一次）。
        row = self._db.query_one(sql, (project_id,) * sql.count("?"))

        parts = [str(value) for value in (dict(row).values() if row else ())]
        digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
        return f"fp:{digest[:32]}"


class ChatRepository:
    """AI Studio 对话的只读访问（迁移 006）。

    规格依据：第 4 章（两个模式历史独立、可分别清空）、4.3 节
    （10 类可触发操作需用户确认）、26.4 节的 8 个接口。

    **本类没有写方法**，与其他 Repository 一致：写入一律经 State Manager
    （规格最高原则 11）。对话表本身不是 Canon，但 `chat_action_requests`
    是通往 Canon 的闸门，写入口必须只有一个才谈得上审计。

    模式隔离体现在读路径上：凡是列会话、查历史、统计条数的方法都要求
    传 `mode`，没有「把两个模式一起查出来」的方法——那种方法一旦存在，
    调用方就会顺手用它，规格第 4 章的「历史独立」会从边缘慢慢失效。
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    # ---------- 会话 ----------

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            "SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)
        )
        return dict(row) if row else None

    def list_sessions(
        self, project_id: str, *, mode: str, limit: int = 50
    ) -> list[dict[str, Any]]:
        """列出某个模式的会话（规格 26.4 `GET /api/chat/sessions`）。

        `mode` 是必填而非可选：见类文档。
        """
        rows = self._db.query_all(
            """
            SELECT s.*,
                   (SELECT COUNT(*) FROM chat_messages m
                        WHERE m.session_id = s.session_id) AS message_count
            FROM chat_sessions AS s
            WHERE s.project_id = ? AND s.mode = ?
            ORDER BY COALESCE(s.last_message_at, s.updated_at) DESC
            LIMIT ?
            """,
            (project_id, mode, limit),
        )
        return [dict(row) for row in rows]

    def count_sessions(self, project_id: str, *, mode: str) -> int:
        return int(
            self._db.query_scalar(
                "SELECT COUNT(*) FROM chat_sessions WHERE project_id = ? AND mode = ?",
                (project_id, mode),
            )
            or 0
        )

    # ---------- 消息 ----------

    def list_messages(
        self, session_id: str, *, limit: int = 200, before_seq: int | None = None
    ) -> list[dict[str, Any]]:
        """按 seq 升序取消息（规格 26.4 `GET /api/chat/sessions/{id}/messages`）。

        `before_seq` 用于往前翻页。按 seq 而不是 created_at 排序：
        同一秒内的多条消息用时间戳排不稳定。
        """
        """
        ## 为什么要 JOIN 一次 context_packets

        「这句话是在哪一章说的」此前只活在前端内存里（`AiDock` 的
        `messageChapters`），刷新或换会话就没了，历史消息的章节标签集体消失。

        章节归属其实已经在库里：`chat_messages.packet_id` 指向
        `context_packets`，而那张表有 `chapter_id`。所以不需要加列，
        沿这条链取出来即可——加列要动迁移、归档表清单与两份写死列表，
        代价远大于一次 LEFT JOIN。

        用 LEFT JOIN 而不是 INNER：纯本地渲染的系统消息不经模型，
        没有 packet，INNER 会把它们整行滤掉。
        """
        select = """
            SELECT m.*, p.chapter_id AS context_chapter_id
            FROM chat_messages AS m
            LEFT JOIN context_packets AS p ON p.packet_id = m.packet_id
        """
        if before_seq is None:
            rows = self._db.query_all(
                f"{select} WHERE m.session_id = ? ORDER BY m.seq ASC LIMIT ?",
                (session_id, limit),
            )
        else:
            rows = self._db.query_all(
                f"{select} WHERE m.session_id = ? AND m.seq < ? ORDER BY m.seq ASC LIMIT ?",
                (session_id, before_seq, limit),
            )
        return [dict(row) for row in rows]

    def get_message(self, message_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            "SELECT * FROM chat_messages WHERE message_id = ?", (message_id,)
        )
        return dict(row) if row else None

    def count_messages(self, project_id: str, *, mode: str) -> int:
        """某个模式下的消息总数。清空功能的测试靠它证明另一个模式没被动。"""
        return int(
            self._db.query_scalar(
                """
                SELECT COUNT(*) FROM chat_messages
                WHERE session_id IN (
                    SELECT session_id FROM chat_sessions
                    WHERE project_id = ? AND mode = ?
                )
                """,
                (project_id, mode),
            )
            or 0
        )

    def list_recent_turns(self, session_id: str, *, limit: int = 10) -> list[dict[str, Any]]:
        """取最近若干条消息，按 seq 升序返回。

        用途是给 Agent 拼对话历史。**历史不进 ContextPacket** ——
        规格 11.2 的 10 类来源是封闭集合，对话历史作为独立的 prompt 变量
        注入（见 `ContextBuilder.build_for_chat()` 的说明）。
        """
        rows = self._db.query_all(
            """
            SELECT * FROM (
                SELECT * FROM chat_messages WHERE session_id = ?
                ORDER BY seq DESC LIMIT ?
            ) ORDER BY seq ASC
            """,
            (session_id, limit),
        )
        return [dict(row) for row in rows]

    # ---------- 操作卡 ----------

    #: 卡片连带它的待确认单据一起读。
    #:
    #: `request_id` 与 `request_status` 不在 `chat_action_cards` 表上——单据是
    #: 独立的一张表，反向持有 `card_id` 外键（迁移 006）。前端要靠 `request_id`
    #: 决定审批钮能不能点，所以读卡片时必须把它带上，否则刷新页面后按钮就成了
    #: 死钮（发送那一刻的响应里有，重新拉历史就没了——这种「刷新后失效」比
    #: 一直失效更难查）。
    #:
    #: LEFT JOIN 而不是 INNER：只读卡（`CARD_TO_ACTION` 映射 `None` 的 3 张）
    #: 本来就没有单据，INNER 会把它们整行丢掉。
    #:
    #: 一张卡最多一条单据，所以不必去重。`chat_action_requests.card_id` 上没有
    #: UNIQUE 约束，真出现两条时按 `created_at` 取最新的那条——重放场景下旧单据
    #: 已经 executed，拿它给前端会让按钮显示成「已处理」。
    _CARD_SELECT = """
        SELECT c.*, r.request_id AS request_id, r.status AS request_status,
               r.result_note AS result_note, r.result_ref AS result_ref,
               r.reject_reason AS reject_reason
        FROM chat_action_cards c
        LEFT JOIN chat_action_requests r ON r.request_id = (
            SELECT request_id FROM chat_action_requests
            WHERE card_id = c.card_id
            ORDER BY created_at DESC, rowid DESC
            LIMIT 1
        )
    """

    @staticmethod
    def _card_row_to_contract(row: Any) -> dict[str, Any]:
        """把库里那一行还原成卡片契约的形状。

        ## 为什么要展开 payload

        存储把卡片参数塞进一个 `payload` TEXT 列，但契约里它们是**顶层字段**
        —— `ChapterWizardCard.chapter_id`、`ViewCharacterCard.target_id` 都是
        `_CardBase` 子类上的字段。发送响应那条路由由服务层直接返回内存里的
        dict，历史那条路由从库里读；两条路必须给出同一个形状，否则「刚发出来
        能点、刷新一下变死钮」——这种半失效比一直失效难查得多。

        展开而不是让前端自己解 JSON 字符串：前端拿到的应该是契约，
        `payload` 是哪一列存的属于存储细节。

        顶层同名键优先：`request_id` 来自 JOIN，真在表上，不该被 payload 里
        万一同名的键盖掉。
        """
        card = dict(row)
        raw = card.pop("payload", None)
        if isinstance(raw, str) and raw:
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                # 存进去时是 json.dumps 的产物，解不开说明库被外部改过。
                # 这时给出没有参数的卡，让前端按「缺参数」置灰并说明，
                # 而不是让整条历史消息读取失败。
                parsed = {}
        elif isinstance(raw, dict):
            parsed = raw
        else:
            parsed = {}
        if isinstance(parsed, dict):
            for key, value in parsed.items():
                card.setdefault(key, value)
        return card

    def list_cards(self, message_id: str) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            f"{self._CARD_SELECT} WHERE c.message_id = ? ORDER BY c.position ASC",
            (message_id,),
        )
        return [self._card_row_to_contract(row) for row in rows]

    def get_card(self, card_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            f"{self._CARD_SELECT} WHERE c.card_id = ?", (card_id,)
        )
        return dict(row) if row else None

    # ---------- 确认闸门 ----------

    def get_action_request(self, request_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            "SELECT * FROM chat_action_requests WHERE request_id = ?", (request_id,)
        )
        return dict(row) if row else None

    def list_action_requests(
        self, project_id: str, *, status: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        """列出操作请求。不传 status 就是全部。

        UI 的「有几件事等着你批」用 `status='pending'`。
        """
        if status is None:
            rows = self._db.query_all(
                """
                SELECT * FROM chat_action_requests WHERE project_id = ?
                ORDER BY created_at DESC LIMIT ?
                """,
                (project_id, limit),
            )
        else:
            rows = self._db.query_all(
                """
                SELECT * FROM chat_action_requests
                WHERE project_id = ? AND status = ?
                ORDER BY created_at DESC LIMIT ?
                """,
                (project_id, status, limit),
            )
        return [dict(row) for row in rows]

    def count_pending_actions(self, project_id: str) -> int:
        return int(
            self._db.query_scalar(
                """
                SELECT COUNT(*) FROM chat_action_requests
                WHERE project_id = ? AND status = 'pending'
                """,
                (project_id,),
            )
            or 0
        )

    def list_allowed_operations(self) -> list[dict[str, Any]]:
        """规格 4.3 的 10 类可触发操作（迁移 006 的 `chat_action_operation`）。

        取值集合放在库里而不是代码常量：闸门的作用域是数据约束，
        应当可被查询、可被测试断言。
        """
        rows = self._db.query_all(
            "SELECT action_type, description FROM chat_action_operation ORDER BY action_type"
        )
        return [dict(row) for row in rows]

    def list_action_statuses(self) -> list[dict[str, Any]]:
        """确认闸门的状态集合（迁移 006 的 `chat_action_status`）。"""
        rows = self._db.query_all(
            "SELECT status, description, is_terminal FROM chat_action_status ORDER BY status"
        )
        return [dict(row) for row in rows]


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
