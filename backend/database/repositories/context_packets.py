"""ContextPacket 只读访问。

从原 `database/repositories.py` 按领域拆出，行为不变；设计约束见包的 `__init__.py`。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from database.connection import Database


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
        # 这两列在库里是 JSON 文本。原样返回的话调用方拿到的是字符串 "[]"：
        # `.length` 是 2，界面会谎称「2 条来源被裁掉」，`.filter` 直接报错——
        # 而 `/api/context-packets/{id}` 那条路给的是解析好的列表，同一个
        # 包两种形状（e2e 长跑驱动撞到的）。
        for column in ("truncated_sources", "source_manifest"):
            value = packet.get(column)
            if isinstance(value, str):
                packet[column] = json.loads(value or "[]")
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
        # 摘要证据是信任边界，不能只靠最大更新时间：导入或同时间戳修改也要失效。
        summary_rows = self._db.query_all(
            """SELECT c.chapter_id, c.content, c.summary, c.status, e.source_content_hash,
                      e.summary_hash, e.memory_text, e.evidence_json, e.verification_version
               FROM active_chapters c LEFT JOIN chapter_summary_evidence e
                 ON e.chapter_id = c.chapter_id
               WHERE c.project_id = ? ORDER BY c.chapter_id""",
            (project_id,),
        )
        parts.append(json.dumps([dict(item) for item in summary_rows], ensure_ascii=False, sort_keys=True))
        references = self._db.query_all("""SELECT r.*, d.extracted_text FROM chapter_references r
            LEFT JOIN knowledge_documents d ON d.document_id=r.document_id AND d.project_id=r.project_id
            WHERE r.project_id=? ORDER BY r.reference_id""", (project_id,))
        parts.append(json.dumps([dict(item) for item in references], ensure_ascii=False, sort_keys=True))
        digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
        return f"fp:{digest[:32]}"
