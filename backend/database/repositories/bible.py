"""Bible 资产只读访问。

从原 `database/repositories.py` 按领域拆出，行为不变；设计约束见包的 `__init__.py`。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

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


def _escape_like(raw: str) -> str:
    """转义 LIKE 的通配符。

    与 `search.py` 里的同名逻辑一致：用户搜「50%」不该匹配任意内容。
    这里单独实现一份而不是从 search.py 导入，是因为那边的函数同时
    返回 escape 字符并加了首尾 `%`，签名对不上；两处都只有三个 replace。
    """
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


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
