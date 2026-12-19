"""记忆系统状态与 embedding 槽位管理。

规格依据：3.1（embedding 可选槽位）、11.2（语义检索是补充）、
最高原则 14（向量库是可删除可重建的派生索引）、23.1（空态说明原因）、
25.2（索引落运行数据目录的 `indexes\\`）。

## 这个服务的核心职责：如实报告语义检索到底有没有在工作

「绑定成功」与「在工作」是两件事。本服务把三个条件分开检查：

1. `embedding` 槽位绑了一个启用的模型配置；
2. 向量索引目录存在且能打开；
3. 索引里记录的维度与当前模型声明的维度一致。

三者同时成立才报 `semantic_search_enabled=True`。任一不成立都给出
`degraded_reason` 指明是哪一项——界面显示已启用而后端什么都没做，
是 CLAUDE.md 交付纪律明令禁止的静默失败。

## 索引指纹文件

Chroma 不记录「这些向量是谁算的」。换 embedding 模型后维度或语义空间都会变，
旧向量与新查询不可比，但从 Chroma 里读不出这件事。所以本服务在索引目录旁写一个
`embedding-fingerprint.json`，记录建索引时用的 wire model ID 与维度。
换了模型就能检出来并要求重建。

指纹文件不是事实源，删掉它只会让「是否需要重建」判定不出来（此时保守报
需要重建），不影响任何 Canon。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from database.connection import Database
from schemas.memory import (
    EmbeddingModelView,
    KnowledgeCategory,
    MemorySystemStatus,
    ProjectMemoryStatus,
    VectorIndexStatus,
)
from schemas.model_config import CapabilitySlot
from services.vector_index import CHROMA_SUBDIR

logger = logging.getLogger("novel_os.memory")

#: 索引指纹文件名。见模块文档。
FINGERPRINT_FILE = "embedding-fingerprint.json"

#: 知识库分类。键是 `bible_assets.asset_type`，标签给 UI 用。
#:
#: 这里刻意不覆盖全部 16 类资产：这一页要回答的是「记忆库里有多少东西」，
#: 列出 16 行会把重点冲掉。选的这几类是章节生成时实际会被检索到的。
_KNOWLEDGE_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("character", "人物"),
    ("location", "地点"),
    ("faction", "势力"),
    ("world_rule", "世界规则"),
    ("item", "物品"),
    ("term", "术语"),
    ("foreshadow", "伏笔"),
    ("timeline_event", "时间线事件"),
)


class MemoryService:
    """记忆系统的只读状态聚合 + embedding 槽位绑定。"""

    def __init__(self, db: Database, *, indexes_dir: Path) -> None:
        self._db = db
        self._indexes_dir = Path(indexes_dir)

    # ------------------------------------------------------------------
    # 状态
    # ------------------------------------------------------------------

    def status(self, project_id: str | None = None) -> MemorySystemStatus:
        self.synchronize_index_identity()
        bound = self._bound_model()
        index = self._index_status(bound)
        available = self._available_models()
        knowledge = self._knowledge_counts()

        enabled, degraded, dimension_note, rebuild = self._judge(bound, index)

        return MemorySystemStatus(
            slot_bound=bound is not None,
            embedding_model=bound,
            vector_index=index,
            semantic_search_enabled=enabled,
            degraded_reason=degraded,
            dimension_note=dimension_note,
            rebuild_required=rebuild,
            knowledge=knowledge,
            available_models=available,
            project=self._project_status(project_id) if project_id else None,
            message=self._message(bound, enabled, degraded, available),
        )

    def _project_status(self, project_id: str) -> ProjectMemoryStatus:
        project = self._db.query_one("SELECT title FROM projects WHERE project_id = ?", (project_id,))
        if project is None:
            raise MemoryConfigError("作品不存在，请重新选择作品。")
        outbox = self._outbox_counts(project_id)
        return ProjectMemoryStatus(
            project_id=project_id, project_title=project["title"],
            indexed_count=self._count_index_entries(self._chroma_dir() / "chroma.sqlite3", project_id),
            pending_count=outbox["pending"], failed_count=outbox["failed"],
            knowledge=self._knowledge_counts(project_id),
        )

    def _judge(
        self, bound: EmbeddingModelView | None, index: VectorIndexStatus
    ) -> tuple[bool, str | None, str | None, bool]:
        """三条件判定。返回（已启用, 降级原因, 维度说明, 需要重建）。"""
        if bound is None:
            return (
                False,
                "向量检索能力未绑定 embedding 模型，语义检索不可用。"
                "标签命中与全文检索仍然工作，所以这不阻塞写作"
                "（规格 11.2：语义检索只是补充）。",
                None,
                False,
            )

        if not bound.supports_embedding:
            return (
                False,
                f"绑定的模型「{bound.wire_model_id}」在模型配置里没有勾选"
                "「支持 embedding」。请确认这是一个 embedding 模型，"
                "或改绑到正确的模型。",
                None,
                False,
            )

        dimension_note: str | None = None
        rebuild = False

        if bound.embedding_dimensions is None:
            dimension_note = (
                "这个模型配置没填向量维度，因此无法校验索引一致性。"
                "建议在模型配置里补上维度，或用「测试」实测一次。"
            )
        elif index.indexed_dimensions is not None \
                and index.indexed_dimensions != bound.embedding_dimensions:
            rebuild = True
            dimension_note = (
                f"索引里的向量是 {index.indexed_dimensions} 维，"
                f"当前模型是 {bound.embedding_dimensions} 维，两者不可比。"
                "需要重建索引后语义检索才准确。"
            )

        fingerprint = self._read_fingerprint()
        identity = self._current_identity()
        if index.available and (fingerprint is None or fingerprint.get("identity") != identity):
            rebuild = True
            dimension_note = (dimension_note or "") + (
                "索引的模型身份与当前绑定不一致或尚未记录；即使维度相同，向量也不能混用。"
                "请逐个重建受影响作品和知识资料的索引。"
            )

        if not index.available:
            return (
                False,
                "向量索引还没有建立，语义检索暂不可用。"
                "提交章节后会自动写入索引，也可以手动重建。",
                dimension_note,
                rebuild,
            )

        if rebuild:
            return False, dimension_note, dimension_note, True

        return True, None, dimension_note, False

    def _message(
        self,
        bound: EmbeddingModelView | None,
        enabled: bool,
        degraded: str | None,
        available: list[EmbeddingModelView],
    ) -> str:
        if bound is None:
            if not available:
                return (
                    "还没有可用的 embedding 模型。先在「模型」页添加一个"
                    "勾选了「支持 embedding」的模型配置，再回来绑定。"
                )
            return "选一个 embedding 模型即可启用语义检索。"
        if enabled:
            return f"语义检索已启用，使用 {bound.wire_model_id}。"
        return degraded or "语义检索当前不可用。"

    # ------------------------------------------------------------------
    # 绑定
    # ------------------------------------------------------------------

    def bind(self, model_config_id: str | None) -> None:
        """绑定或解绑 embedding 槽位。

        解绑（传 None）不删索引：索引是可重建的派生数据，但删除它是一个
        独立的显式动作（规格 30.5）。

        Raises:
            MemoryConfigError: 模型不存在、未启用，或没勾「支持 embedding」。
        """
        if model_config_id is not None:
            row = self._db.query_one(
                """
                SELECT mc.model_config_id, mc.enabled, mc.supports_embedding,
                       COALESCE(mci.wire_model_id, mc.model_name) AS wire_model_id,
                       p.enabled AS provider_enabled
                  FROM model_configs mc
                  LEFT JOIN model_config_identity mci
                         ON mci.model_config_id = mc.model_config_id
                  JOIN model_providers p ON p.provider_id = mc.provider_id
                 WHERE mc.model_config_id = ?
                """,
                (model_config_id,),
            )
            if row is None:
                raise MemoryConfigError("找不到这个模型配置，可能已被删除。请刷新后重试。")
            if not bool(row["enabled"]):
                raise MemoryConfigError(
                    f"模型「{row['wire_model_id']}」已被禁用，不能绑定。请先启用它。"
                )
            if not bool(row["provider_enabled"]):
                raise MemoryConfigError(
                    f"模型「{row['wire_model_id']}」所属的 Provider 已被禁用，不能绑定。"
                )
            if not bool(row["supports_embedding"]):
                # 这一条是硬拦：把聊天模型绑到 embedding 槽位，上游会返回
                # 「不支持该端点」，而错误会在几十章之后表现为「检索不到东西」。
                raise MemoryConfigError(
                    f"模型「{row['wire_model_id']}」没有勾选「支持 embedding」，"
                    "不能绑定到向量检索。请确认这是一个 embedding 模型。"
                )

        now = datetime.now(timezone.utc).isoformat()
        with self._db.transaction():
            self._db.execute(
                """
                INSERT INTO capability_bindings
                       (capability_slot, model_config_id, context_budget, updated_at)
                VALUES (?, ?, NULL, ?)
                ON CONFLICT(capability_slot) DO UPDATE
                   SET model_config_id = excluded.model_config_id,
                       updated_at = excluded.updated_at
                """,
                (CapabilitySlot.EMBEDDING.value, model_config_id, now),
            )
        self.synchronize_index_identity()

    def _current_identity(self) -> str | None:
        from database.model_config_store import ModelConfigStore
        from services.vector_index import model_index_identity
        model = self._bound_model()
        resolved = ModelConfigStore(self._db).load_resolved_model(model.model_config_id) if model else None
        return model_index_identity(resolved) if resolved is not None else None

    def synchronize_index_identity(self) -> None:
        """模型切换覆盖所有作品，只排待建任务；绝不在绑定时自动调用模型。"""
        identity = self._current_identity()
        if identity is None:
            return
        name = f"novel_os_global_{identity}"
        with self._db.transaction():
            old = self._db.query_scalar(
                "SELECT collection_name FROM knowledge_index_routes WHERE project_id = '' AND library_id = ''"
            )
            if old == name:
                return
            from database.postcommit_store import PostcommitStore
            store = PostcommitStore(self._db)
            sources = self._db.query_all(
                "SELECT project_id, 'chapter' AS source_type, chapter_id AS source_id FROM chapters WHERE status = 'committed' "
                "UNION ALL SELECT project_id, 'summary', chapter_id FROM chapters WHERE summary IS NOT NULL AND TRIM(summary) != '' "
                "UNION ALL SELECT project_id, 'bible_asset', asset_id FROM active_bible_assets WHERE status = 'canon' "
                "UNION ALL SELECT project_id, 'lorebook', entry_id FROM lorebook_entries WHERE enabled = 1"
            )
            for row in sources:
                store.enqueue_vector_op(project_id=row["project_id"], source_type=row["source_type"],
                                        source_id=row["source_id"], operation="upsert")
            self._db.execute(
                "UPDATE knowledge_chunks SET index_status = 'pending', index_error = NULL WHERE document_id IN "
                "(SELECT d.document_id FROM knowledge_documents d WHERE NOT EXISTS "
                "(SELECT 1 FROM knowledge_library_embeddings e WHERE e.project_id = d.project_id AND e.library_id = d.category))"
            )
            self._db.execute("INSERT OR REPLACE INTO knowledge_index_routes (project_id, library_id, collection_name) VALUES ('', '', ?)", (name,))

    # ------------------------------------------------------------------
    # 指纹
    # ------------------------------------------------------------------

    def write_fingerprint(self, *, wire_model_id: str, dimensions: int | None) -> None:
        """记录当前索引是谁算的。重建索引后调用。"""
        path = self._chroma_dir() / FINGERPRINT_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "wire_model_id": wire_model_id,
            "dimensions": dimensions,
            "identity": self._current_identity(),
            "written_at": datetime.now(timezone.utc).isoformat(),
        }
        pending = self._db.query_scalar("SELECT COUNT(*) FROM vector_outbox WHERE status IN ('pending', 'failed', 'processing')")
        knowledge_pending = self._db.query_scalar(
            "SELECT COUNT(*) FROM knowledge_chunks c JOIN knowledge_documents d ON d.document_id = c.document_id "
            "WHERE c.index_status != 'indexed' AND NOT EXISTS (SELECT 1 FROM knowledge_library_embeddings e "
            "WHERE e.project_id = d.project_id AND e.library_id = d.category)"
        )
        if pending or knowledge_pending:
            return
        partial = path.with_suffix(".json.partial")
        partial.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        partial.replace(path)

    def _read_fingerprint(self) -> dict[str, Any] | None:
        path = self._chroma_dir() / FINGERPRINT_FILE
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            # 指纹读不出来不是致命错误：保守当成「不知道是谁算的」。
            logger.warning("读取索引指纹失败：%s", exc)
            return None

    # ------------------------------------------------------------------
    # 内部查询
    # ------------------------------------------------------------------

    def _chroma_dir(self) -> Path:
        return self._indexes_dir / CHROMA_SUBDIR

    def _bound_model(self) -> EmbeddingModelView | None:
        row = self._db.query_one(
            """
            SELECT mc.model_config_id, mc.display_name,
                   mc.context_window, mc.supports_embedding, mc.embedding_dimensions,
                   mc.price_input_per_1m, mc.enabled,
                   COALESCE(mci.wire_model_id, mc.model_name) AS wire_model_id,
                   p.provider_id, p.display_name AS provider_display_name,
                   p.provider_type, p.enabled AS provider_enabled
              FROM capability_bindings cb
              JOIN model_configs mc ON mc.model_config_id = cb.model_config_id
              LEFT JOIN model_config_identity mci
                     ON mci.model_config_id = mc.model_config_id
              JOIN model_providers p ON p.provider_id = mc.provider_id
             WHERE cb.capability_slot = ?
            """,
            (CapabilitySlot.EMBEDDING.value,),
        )
        if row is None:
            return None
        # 绑了但被禁用：当作未绑定处理，让 UI 走「未绑定」分支去重新选。
        # 这不是静默降级——`_judge` 的降级原因里会说明语义检索不可用。
        if not bool(row["enabled"]) or not bool(row["provider_enabled"]):
            return None
        return self._to_view(row)

    def _available_models(self) -> list[EmbeddingModelView]:
        """可绑到 embedding 槽位的模型配置。

        只列勾了 `supports_embedding` 的：把聊天模型混进下拉框会让用户绑错，
        而绑错的后果（上游报不支持该端点）要到实际索引时才暴露。
        """
        rows = self._db.query_all(
            """
            SELECT mc.model_config_id, mc.display_name,
                   mc.context_window, mc.supports_embedding, mc.embedding_dimensions,
                   mc.price_input_per_1m,
                   COALESCE(mci.wire_model_id, mc.model_name) AS wire_model_id,
                   p.provider_id, p.display_name AS provider_display_name,
                   p.provider_type
              FROM model_configs mc
              LEFT JOIN model_config_identity mci
                     ON mci.model_config_id = mc.model_config_id
              JOIN model_providers p ON p.provider_id = mc.provider_id
             WHERE mc.supports_embedding = 1
               AND mc.enabled = 1
               AND p.enabled = 1
             ORDER BY p.display_name, wire_model_id
            """
        )
        return [self._to_view(row) for row in rows]

    @staticmethod
    def _to_view(row: Any) -> EmbeddingModelView:
        return EmbeddingModelView(
            model_config_id=row["model_config_id"],
            wire_model_id=row["wire_model_id"],
            display_name=row["display_name"],
            provider_id=row["provider_id"],
            provider_display_name=row["provider_display_name"],
            provider_type=row["provider_type"],
            embedding_dimensions=row["embedding_dimensions"],
            max_input_tokens=row["context_window"],
            price_input_per_1m=row["price_input_per_1m"],
            supports_embedding=bool(row["supports_embedding"]),
        )

    def _index_status(self, bound: EmbeddingModelView | None) -> VectorIndexStatus:
        """向量索引的落盘状态。

        刻意**不打开 Chroma** 来数条目：`chromadb.PersistentClient` 的构造会
        拉起 numpy 与 onnxruntime，一次几百毫秒，而这个接口会被界面频繁轮询。
        条目数从 Chroma 自己的 sqlite 文件读，读不到就如实报 None。
        """
        chroma_dir = self._chroma_dir()
        outbox = self._outbox_counts()
        fingerprint = self._read_fingerprint()

        indexed_dimensions = None
        if fingerprint is not None:
            raw = fingerprint.get("dimensions")
            indexed_dimensions = int(raw) if isinstance(raw, int) else None

        sqlite_path = chroma_dir / "chroma.sqlite3"
        if not sqlite_path.is_file():
            return VectorIndexStatus(
                available=False,
                directory=str(chroma_dir),
                entry_count=None,
                indexed_dimensions=indexed_dimensions,
                pending_outbox_count=outbox["pending"],
                failed_outbox_count=outbox["failed"],
                message="向量索引还没有建立。提交章节后会自动写入，也可以手动重建。",
            )

        entry_count = self._count_index_entries(sqlite_path)
        return VectorIndexStatus(
            available=True,
            directory=str(chroma_dir),
            entry_count=entry_count,
            indexed_dimensions=indexed_dimensions,
            pending_outbox_count=outbox["pending"],
            failed_outbox_count=outbox["failed"],
            message=(
                f"索引已就绪，{entry_count} 条条目。"
                if entry_count is not None
                else "索引目录存在，但条目数读不出来。可以重建索引以确保一致。"
            ),
        )

    @staticmethod
    def _count_index_entries(sqlite_path: Path, project_id: str | None = None) -> int | None:
        """从 Chroma 自己的 sqlite 里读条目数。

        只读、独立连接、失败即返回 None：这是别人的数据库文件，schema 可能随
        Chroma 版本变。读不到就如实说读不到，不猜一个数字。

        用 `mode=ro` 打开，保证不会因为我们的读取而给它建 WAL 或改动任何东西。

        ## 必须用 closing() 包一层

        `with sqlite3.connect(...)` **不关连接**——那个上下文管理器只管提交或
        回滚事务，退出后连接仍然开着。曾经这里就是那么写的，于是每次读条目数
        都留下一个指向 `chroma.sqlite3` 的句柄。Windows 上这会让索引目录删不掉，
        而重建索引与还原点恢复都要能删它（`main.py` 退出时关索引句柄同理）。
        只读连接也一样占句柄。
        """
        import sqlite3
        from contextlib import closing

        try:
            uri = f"file:{sqlite_path.as_posix()}?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=2.0)) as conn:
                # 向量 ID 由 VectorIndex._doc_id 按作品前缀构造；只读失败仍返回未知。
                if project_id is None:
                    row = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()
                else:
                    prefix = f"{project_id}:"
                    row = conn.execute(
                        "SELECT COUNT(*) FROM embeddings WHERE substr(embedding_id, 1, ?) = ?",
                        (len(prefix), prefix),
                    ).fetchone()
                return int(row[0]) if row else None
        except sqlite3.Error as exc:
            logger.debug("读取向量索引条目数失败：%s", exc)
            return None

    def _outbox_counts(self, project_id: str | None = None) -> dict[str, int]:
        row = self._db.query_one(
            """
            SELECT SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending,
                   SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed
              FROM vector_outbox
             WHERE (? IS NULL OR project_id = ?)
            """, (project_id, project_id),
        )
        if row is None:
            return {"pending": 0, "failed": 0}
        return {
            "pending": int(row["pending"] or 0),
            "failed": int(row["failed"] or 0),
        }

    def _knowledge_counts(self, project_id: str | None = None) -> list[KnowledgeCategory]:
        """知识库分类计数。

        数的是 **Canon**（`status='canon'`）：候选提案还没被确认，不算记忆
        （最高原则 13、10.1）。数来自 SQLite 而不是向量库——SQLite 是唯一事实源。
        """
        rows = self._db.query_all(
            """
            SELECT asset_type, COUNT(*) AS n
              FROM bible_assets
             WHERE status = 'canon'
               AND (? IS NULL OR project_id = ?)
             GROUP BY asset_type
            """, (project_id, project_id),
        )
        counts = {row["asset_type"]: int(row["n"] or 0) for row in rows}

        categories = [
            KnowledgeCategory(key=key, label=label, count=counts.get(key, 0))
            for key, label in _KNOWLEDGE_CATEGORIES
        ]

        # 章节摘要单独算：它不在 bible_assets 里，但是检索时最常命中的一类。
        summary_count = self._db.query_scalar(
            "SELECT COUNT(*) FROM active_chapters WHERE summary IS NOT NULL AND summary != ''"
            " AND (? IS NULL OR project_id = ?)", (project_id, project_id),
        )
        categories.append(
            KnowledgeCategory(
                key="chapter_summary", label="章节摘要", count=int(summary_count or 0)
            )
        )
        return categories


class MemoryConfigError(RuntimeError):
    """记忆系统配置错误。面向用户的中文错误（规格 23.1）。"""
