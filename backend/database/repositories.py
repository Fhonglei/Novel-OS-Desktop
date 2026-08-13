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
        row = self._db.query_one(
            "SELECT * FROM chapters WHERE chapter_id = ?", (chapter_id,)
        )
        return dict(row) if row else None

    def list_by_project(self, project_id: str) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            """
            SELECT chapter_id, volume_id, chapter_number, title, word_count,
                   status, summary, committed_at
            FROM chapters
            WHERE project_id = ?
            ORDER BY chapter_number
            """,
            (project_id,),
        )
        return [dict(row) for row in rows]

    def get_committed_content(self, project_id: str, chapter_number: int) -> str | None:
        """取已提交章节的正文。

        只返回 status='committed' 的内容——草稿不是事实
        （规格最高原则 13），上下文组装时不能把草稿当前文用。
        """
        return self._db.query_scalar(
            """
            SELECT content FROM chapters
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
            FROM chapters
            WHERE project_id = ? AND chapter_number < ? AND status = 'committed'
            ORDER BY chapter_number DESC
            LIMIT ?
            """,
            (project_id, before_chapter, limit),
        )
        # 反转成正序，符合阅读顺序。
        return [dict(row) for row in reversed(rows)]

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
            FROM chapters
            WHERE volume_id = ?
            ORDER BY chapter_number
            """,
            (volume_id,),
        )
        return [dict(row) for row in rows]

    def get_next_chapter_number(self, project_id: str) -> int:
        """下一个可用章节号。

        章节号在整个项目内连续唯一（`UNIQUE(project_id, chapter_number)`），
        跨卷也不重复——网文的章节编号是全书连续的。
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
                   (SELECT COUNT(*) FROM chapters WHERE project_id = p.project_id)
                       AS chapter_count,
                   (SELECT COUNT(*) FROM chapters
                        WHERE project_id = p.project_id AND status = 'committed')
                       AS committed_chapter_count,
                   (SELECT COALESCE(SUM(word_count), 0) FROM chapters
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
                (SELECT COUNT(*) FROM chapters WHERE project_id = ?) AS chapter_count,
                (SELECT COUNT(*) FROM chapters WHERE project_id = ? AND status = 'committed')
                    AS committed_chapter_count,
                (SELECT COALESCE(SUM(word_count), 0) FROM chapters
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
                   (SELECT COUNT(*) FROM chapters WHERE volume_id = v.volume_id)
                       AS chapter_count,
                   (SELECT COALESCE(SUM(word_count), 0) FROM chapters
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

    def list_unfinished(self) -> list[dict[str, Any]]:
        """崩溃恢复：列出可续跑任务。

        规格 9.2：应用崩溃或退出后，重启必须能列出未完成任务并支持续跑。
        规格 26.5 `GET /api/jobs/unfinished`。
        """
        rows = self._db.query_all(
            """
            SELECT job_id, project_id, chapter_id, job_type, status,
                   current_node, thread_id, revision_round, updated_at
            FROM jobs
            WHERE status IN ('running', 'paused', 'awaiting_user')
            ORDER BY updated_at DESC
            """
        )
        return [dict(row) for row in rows]

    def list_findings(self, job_id: str, *, severity: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM findings WHERE job_id = ?"
        params: list[Any] = [job_id]
        if severity is not None:
            sql += " AND severity = ?"
            params.append(severity)
        sql += """ ORDER BY CASE severity
                     WHEN 'blocker' THEN 0 WHEN 'major' THEN 1 ELSE 2 END, created_at"""
        return [dict(row) for row in self._db.query_all(sql, params)]

    def count_blockers(self, job_id: str) -> int:
        """未解决的 blocker 数量。

        规格 17.2：门禁只看 blocker 数量与用户确认，
        不使用无法校准的百分制总分。
        """
        return int(
            self._db.query_scalar(
                """
                SELECT COUNT(*) FROM findings
                WHERE job_id = ? AND severity = 'blocker' AND resolved = 0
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
        """规格 26.5 `GET /api/jobs/{job_id}/context-packet`。"""
        row = self._db.query_one(
            """
            SELECT * FROM context_packets WHERE job_id = ?
            ORDER BY built_at DESC LIMIT 1
            """,
            (job_id,),
        )
        return dict(row) if row else None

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
                (SELECT COALESCE(MAX(updated_at), '') FROM chapters
                     WHERE project_id = ?) AS chapter_ts,
                (SELECT COUNT(*) FROM chapters WHERE project_id = ?) AS chapter_n,
                (SELECT COALESCE(updated_at, '') FROM projects
                     WHERE project_id = ?) AS project_ts
        """
        # 占位符数量从 SQL 里数出来，不手写常量：加一个子查询就要改两处，
        # 而漏改的表现是运行时 ProgrammingError（实测踩过一次）。
        row = self._db.query_one(sql, (project_id,) * sql.count("?"))

        parts = [str(value) for value in (dict(row).values() if row else ())]
        digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
        return f"fp:{digest[:32]}"
