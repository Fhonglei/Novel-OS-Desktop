"""知识库：导入外部资料，解析、切分、向量化。

规格依据：25.2（上传落盘位置）、23.1（中文错误说明怎么做）、19.3（列表接口
不返回正文）、最高原则 14（向量库是可重建索引）、17（外部资料不自动进小说记忆）。

## 为什么不走 vector_outbox

`vector_outbox` 是**提交后**闭环的队列。它存在的理由是「Canon 写入不能被索引
失败拖住」（原则 14）：章节提交是事务性的事实写入，索引只是派生物，
所以排进队列异步消费。

知识库导入不是那种场景：用户点了「导入」正站在屏幕前等结果。同步索引反而更好
——失败能立刻说清是哪一块、为什么。而且 `vector_outbox.source_type` 被
CHECK 约束死在四个值（`chapter` / `bible_asset` / `lorebook` / `summary`，
见迁移 002）。要挤进去只有两条路：重建那张表（不幂等，而且它是有活数据的
队列），或者把知识库的块伪装成别的来源类型（那会让 outbox 的排障从此不可信）。
两条都比「不用它」差。

每块的状态记在 `knowledge_chunks.index_status` 上——那本来就是 outbox 会
承载的东西，只是现在直接落在块上，少一层间接。

## embedding 未绑定不是失败

向量检索是可选槽位（规格 3.1）。未绑定时导入照样进行：文件落盘、文本解析、
切块入库，全部完成，只是块停在 `pending` 并在概览里说明「语义检索不可用，
因为还没绑 embedding 模型」。绑上之后可以重建索引。

反过来做（未绑定就拒绝导入）会让用户以为知识库要先配模型才能用，
而实际上标签检索与全文都还在。
"""

from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path
from typing import Any

from database.connection import Database
from schemas.knowledge import (
    KnowledgeCategoryCount,
    KnowledgeChunkView,
    KnowledgeDeleteResult,
    KnowledgeDocumentView,
    KnowledgeImportResult,
    KnowledgeOverview,
    KnowledgeSearchHit,
    KnowledgeSearchResult,
)
from services.knowledge_chunker import (
    KnowledgeParseError,
    SUPPORTED_FORMATS,
    parse_text_file,
    plan_chunks,
)
# new_id / utcnow_iso 住在 state_manager 里（不是 utils/）。从那里取而不是
# 自己再写一份 uuid4/isoformat：ID 格式与时间戳格式在库里必须一致，
# 两份实现迟早分叉。
from database.state_manager import new_id, utcnow_iso

logger = logging.getLogger("novel_os.knowledge")

#: 左栏分类。key 存库，label 给界面。
#:
#: 分类是**用户组织资料的方式**，不是系统语义——所以库里那一列没有 CHECK
#: 约束（迁移 016 写了理由）。这份清单只是默认提供的几类，
#: 用户传别的 category 值一样能存。
KNOWLEDGE_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("novel", "小说资料"),
    ("character", "人物资料"),
    ("worldbuilding", "世界观"),
    ("chapter", "章节"),
    ("external", "外部资料"),
)

#: 文件名里不允许的字符。与归档服务的 `_safe_filename` 同一套。
_UNSAFE_CHARS = re.compile(r"[<>:\\/*?\"|\x00-\x1f]")


def _relevance_of(distance: float) -> float:
    """把 Chroma 的距离换算成 0–1 的相关度。

    ## 为什么在后端换算

    Chroma 默认用 L2 平方距离，取值范围没有上界，直接显示给用户没有意义
    （「距离 0.37」回答不了「这条像不像」）。所以换成 `1 / (1 + d)`：
    距离 0 → 1.0，距离越大越趋近 0，单调且不会越界。

    换算放后端而不是前端：前端各算一遍时，算出来的百分比与后端的排序依据
    可能不一致，于是出现「相关度低的排在前面」这种看起来像 bug 的现象。

    **这不是余弦相似度**，不要把它当成百分比精度的语义相似度用。它的用途
    只有一个：让检索测试的几条结果之间可比较。
    """
    if distance <= 0:
        return 1.0
    return round(1.0 / (1.0 + distance), 4)


class KnowledgeError(RuntimeError):
    """面向用户的中文错误（规格 23.1）。"""


class KnowledgeService:
    def __init__(
        self,
        db: Database,
        *,
        knowledge_dir: Path,
        vector_index: Any = None,
        embedding: Any = None,
    ) -> None:
        """
        Args:
            knowledge_dir: 原始文件落盘目录（规格 25.2，D 盘运行数据目录下）。
            vector_index: 向量索引。None 表示不索引，只入库。
            embedding: 已解析的 embedding 端口。用来读它声明的输入上限，
                以及判断有没有绑定。
        """
        self._db = db
        self._dir = knowledge_dir
        self._vector_index = vector_index
        self._embedding = embedding

    # ------------------------------------------------------------------
    # 导入
    # ------------------------------------------------------------------

    def import_document(
        self,
        *,
        project_id: str,
        filename: str,
        raw: bytes,
        category: str = "external",
    ) -> KnowledgeImportResult:
        """导入一份资料：落盘 → 解析 → 切分 → 尝试索引。

        Raises:
            KnowledgeError: 项目不存在、格式不支持、解析失败、或同一份文件
                已经导过。
        """
        if self._db.query_one(
            "SELECT project_id FROM projects WHERE project_id = ?", (project_id,)
        ) is None:
            raise KnowledgeError("找不到这个项目，可能已被删除。请刷新后重试。")

        try:
            parsed = parse_text_file(raw, filename=filename)
        except KnowledgeParseError as exc:
            # 解析失败**不入库**：一条 parse_status='failed' 的空记录会出现在
            # 列表里占位，而用户能做的只有删掉它。直接告诉他哪里不对更有用。
            raise KnowledgeError(str(exc)) from exc

        content_hash = hashlib.sha256(raw).hexdigest()
        existing = self._db.query_one(
            "SELECT document_id, title FROM knowledge_documents "
            "WHERE project_id = ? AND content_hash = ?",
            (project_id, content_hash),
        )
        if existing is not None:
            # 按内容判重而不是文件名：用户会把「设定.txt」改名后再导一次。
            raise KnowledgeError(
                f"这份资料已经导入过了（当前叫「{existing['title']}」）。"
                "内容完全相同的文件不会重复入库。要重新切分请先删掉旧的那一份。"
            )

        stored_name = self._store_file(project_id, filename, raw)
        now = utcnow_iso()
        document_id = new_id()
        source_format = filename.rpartition(".")[2].lower()

        plan = plan_chunks(parsed.text, max_input_tokens=self._max_input_tokens())

        with self._db.transaction():
            self._db.execute(
                """
                INSERT INTO knowledge_documents
                       (document_id, project_id, category, title, stored_path,
                        source_format, byte_size, extracted_text, char_count,
                        content_hash, parse_status, parse_error, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'parsed', NULL, ?, ?)
                """,
                (
                    document_id, project_id, category, filename, stored_name,
                    source_format, len(raw), parsed.text, parsed.char_count,
                    content_hash, now, now,
                ),
            )
            for chunk in plan.chunks:
                self._db.execute(
                    """
                    INSERT INTO knowledge_chunks
                           (chunk_id, document_id, project_id, seq,
                            start_offset, end_offset, char_count, estimated_tokens,
                            index_status, index_error, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, ?, ?)
                    """,
                    (
                        new_id(), document_id, project_id, chunk.seq,
                        chunk.start, chunk.end, chunk.char_count,
                        chunk.estimated_tokens, now, now,
                    ),
                )

        indexed, failed = self.index_document(document_id)

        notes = list(parsed.notes)
        if plan.limit_is_default:
            notes.append(
                f"embedding 模型没填最大输入长度，按保守默认 {plan.max_input_tokens} "
                "token 切分。在「模型与设置 → 模型管理」里填上之后重新导入会切得更合适。"
            )

        document = self._document_view(document_id)
        return KnowledgeImportResult(
            document=document,
            chunk_count=len(plan.chunks),
            notes=notes,
            message=self._import_message(len(plan.chunks), indexed, failed),
        )

    def _import_message(self, total: int, indexed: int, failed: int) -> str:
        """导入之后下一步做什么。四种情况各说各的。"""
        if total == 0:
            return "这份资料没有可切分的内容，检索不会命中它。"
        if indexed == 0 and failed == 0:
            return (
                f"已导入并切成 {total} 块，但都还没建索引："
                "向量检索还没绑定 embedding 模型。"
                "到「模型与设置 → 记忆系统」绑一个，然后回来重建索引。"
            )
        if failed == 0:
            return f"已导入并切成 {total} 块，全部建好索引，现在可以被检索到。"
        return (
            f"已导入并切成 {total} 块，其中 {indexed} 块建好索引、{failed} 块失败。"
            "失败的块可以单独重试，原因在每一块的说明里。"
        )

    def _store_file(self, project_id: str, filename: str, raw: bytes) -> str:
        """原始文件落盘，返回相对 knowledge_dir 的路径。

        文件名不直接用用户给的：那是攻击面。清洗特殊字符之后再前置一个
        随机 id，避免同名覆盖，也避免 `..` 之类的路径穿越
        （与 project_archive_service 的 `_safe_filename` 同一条防线）。
        """
        safe = _UNSAFE_CHARS.sub("_", filename).strip(". ") or "document"
        safe = safe[:80]
        target_dir = self._dir / project_id
        target_dir.mkdir(parents=True, exist_ok=True)
        stored = f"{new_id()}_{safe}"
        (target_dir / stored).write_bytes(raw)
        return f"{project_id}/{stored}"

    def _max_input_tokens(self) -> int | None:
        """已绑 embedding 模型声明的最大输入长度。取不到时 None（不猜）。"""
        if self._embedding is None:
            return None
        resolution = getattr(self._embedding, "resolution", None)
        resolved = resolution() if callable(resolution) else None
        if resolved is None:
            return None
        window = getattr(resolved.resolved_model, "context_window", None)
        return int(window) if window else None

    # ------------------------------------------------------------------
    # 索引
    # ------------------------------------------------------------------

    def index_document(self, document_id: str) -> tuple[int, int]:
        """把这份资料还没索引的块送进向量库。返回 (成功数, 失败数)。

        embedding 未绑定时**什么都不做并返回 (0, 0)**，块保持 pending。
        这不是失败：向量检索是可选槽位，未绑定时降级运行并在 UI 明示
        （规格 3.1、3.2）。
        """
        # 先查资料存不存在，再看 embedding 绑没绑。
        #
        # 顺序反过来的话，一个不存在的 document_id 在未绑定 embedding 时会得到
        # (0, 0)，端点回一句「没有可索引的块」——用户以为是「已经索引好了」，
        # 而实际那份资料根本不在库里（比如他刚在另一个窗口删掉了它）。
        # 「查不到」与「没什么可做」必须是两种回答。
        document = self._db.query_one(
            "SELECT project_id, extracted_text FROM knowledge_documents WHERE document_id = ?",
            (document_id,),
        )
        if document is None:
            raise KnowledgeError("找不到这份资料，可能已被删除。")

        if self._vector_index is None or not self._embedding_bound():
            return (0, 0)

        text = str(document["extracted_text"] or "")
        rows = self._db.query_all(
            "SELECT chunk_id, seq, start_offset, end_offset FROM knowledge_chunks "
            "WHERE document_id = ? AND index_status != 'indexed' ORDER BY seq",
            (document_id,),
        )

        indexed = failed = 0
        for row in rows:
            piece = text[int(row["start_offset"]):int(row["end_offset"])]
            try:
                # source_type 用 `lorebook`？不。它会污染 outbox 的排障语义。
                # 知识库块直接写向量库，不经 outbox——见模块文档。
                self._vector_index.upsert(
                    project_id=str(document["project_id"]),
                    source_type="knowledge_chunk",
                    source_id=str(row["chunk_id"]),
                    text=piece,
                )
            except Exception as exc:  # noqa: BLE001
                # 一块失败不影响别的块：413（单条超限）通常只发生在个别块上，
                # 整份放弃会让其余可用的内容也检索不到。
                failed += 1
                self._mark_chunk(str(row["chunk_id"]), "failed", str(exc))
                logger.warning("知识库切块 %s 索引失败：%s", row["chunk_id"], exc)
                continue
            indexed += 1
            self._mark_chunk(str(row["chunk_id"]), "indexed", None)
        return (indexed, failed)

    def _mark_chunk(self, chunk_id: str, status: str, error: str | None) -> None:
        with self._db.transaction():
            self._db.execute(
                "UPDATE knowledge_chunks SET index_status = ?, index_error = ?, "
                "updated_at = ? WHERE chunk_id = ?",
                (status, error, utcnow_iso(), chunk_id),
            )

    def _embedding_bound(self) -> bool:
        if self._embedding is None:
            return False
        bound = getattr(self._embedding, "bound", False)
        return bool(bound)

    # ------------------------------------------------------------------
    # 读
    # ------------------------------------------------------------------

    def overview(self, project_id: str) -> KnowledgeOverview:
        """知识库一页的全部状态。"""
        documents = [
            self._row_to_document(row)
            for row in self._db.query_all(
                """
                SELECT d.*,
                       (SELECT COUNT(*) FROM knowledge_chunks c
                         WHERE c.document_id = d.document_id) AS chunk_count,
                       (SELECT COUNT(*) FROM knowledge_chunks c
                         WHERE c.document_id = d.document_id
                           AND c.index_status = 'indexed') AS indexed_count,
                       (SELECT COUNT(*) FROM knowledge_chunks c
                         WHERE c.document_id = d.document_id
                           AND c.index_status = 'failed') AS failed_count
                  FROM knowledge_documents d
                 WHERE d.project_id = ?
                 ORDER BY d.created_at DESC
                """,
                (project_id,),
            )
        ]

        counts: dict[str, int] = {}
        for document in documents:
            counts[document.category] = counts.get(document.category, 0) + 1
        categories = [
            KnowledgeCategoryCount(category=key, label=label, document_count=counts.get(key, 0))
            for key, label in KNOWLEDGE_CATEGORIES
        ]
        # 用户自定义的分类也要出现，否则那些资料在左栏里没有归属，
        # 看起来像丢了。
        for key, count in sorted(counts.items()):
            if all(item.category != key for item in categories):
                categories.append(
                    KnowledgeCategoryCount(category=key, label=key, document_count=count)
                )

        wire, enabled, reason = self._embedding_state()
        limit = self._max_input_tokens()
        return KnowledgeOverview(
            project_id=project_id,
            documents=documents,
            categories=categories,
            embedding_wire_model_id=wire,
            semantic_search_enabled=enabled,
            degraded_reason=reason,
            max_input_tokens=limit,
            max_input_tokens_is_default=limit is None,
            message=self._overview_message(documents, enabled),
        )

    def _overview_message(
        self, documents: list[KnowledgeDocumentView], enabled: bool
    ) -> str:
        """空态与降级要分开说：两者的下一步动作不同。"""
        if not documents:
            return (
                "还没有导入任何资料。可以导入参考小说、别人的设定集、"
                f"自己以前写的章节或文风样本（当前支持 "
                f"{'、'.join('.' + item for item in SUPPORTED_FORMATS)}）。"
                "导入的资料只作检索用，不会自动成为本作的设定。"
            )
        total_chunks = sum(item.chunk_count for item in documents)
        indexed = sum(item.indexed_chunk_count for item in documents)
        failed = sum(item.failed_chunk_count for item in documents)
        if not enabled:
            return (
                f"{len(documents)} 份资料、{total_chunks} 块已入库，但语义检索不可用，"
                "所以这些内容现在检索不到。"
            )
        if failed:
            return (
                f"{len(documents)} 份资料、{total_chunks} 块，其中 {indexed} 块可检索、"
                f"{failed} 块索引失败。"
            )
        return f"{len(documents)} 份资料、{total_chunks} 块，全部可检索。"

    def _embedding_state(self) -> tuple[str | None, bool, str | None]:
        """(wire ID, 语义检索是否真的可用, 不可用原因)。

        绑定成功不等于在工作——这与记忆系统页同一条判据。
        """
        if self._embedding is None or not self._embedding_bound():
            return (
                None,
                False,
                "向量检索能力还没绑定 embedding 模型。到「模型与设置 → 记忆系统」"
                "选一个 embedding 模型，然后回来重建索引。",
            )
        resolution = self._embedding.resolution()
        wire = resolution.resolved_model.wire_model_id if resolution else None
        if self._vector_index is None:
            return (wire, False, "向量索引没有就绪，请重启应用后重试。")
        return (wire, True, None)

    def search(
        self, project_id: str, query: str, *, limit: int = 5
    ) -> KnowledgeSearchResult:
        """检索测试：拿一句查询词真跑一次语义检索（规格 25.1.1 第 4 条的同一精神）。

        ## 为什么这个功能有存在的必要

        「已导入」不等于「能检索到」：中间隔着切块、embedding、向量索引三步，
        每一步都可能静默失败。这个测试是唯一能证明整条链通了的手段——
        它真发一次检索并要求返回有内容，而不是只看状态灯。

        ## 未绑定时报原因，不返回空列表

        空列表和「检索到 0 条」长得一样，用户会以为资料没导进去，
        而真正的原因是没绑 embedding 模型（规格 3.2：不静默降级）。
        """
        wire, enabled, reason = self._embedding_state()
        if not enabled or self._vector_index is None:
            return KnowledgeSearchResult(
                project_id=project_id,
                query=query,
                available=False,
                unavailable_reason=reason,
                message=(
                    "语义检索没开，所以这次没有真发检索。"
                    "标签命中与全文检索不受影响，仍然可用。"
                ),
            )

        try:
            raw_hits = self._vector_index.search(
                project_id=project_id, query=query, limit=limit
            )
        except Exception as exc:  # noqa: BLE001 —— 检索失败不该让整页 500
            logger.warning("检索测试失败：%s", exc)
            return KnowledgeSearchResult(
                project_id=project_id,
                query=query,
                available=False,
                unavailable_reason=str(exc),
                message=(
                    "检索请求发出去了但失败了。资料与索引都没有被改动，"
                    "可以重试；若一直失败，看一眼 embedding 模型的连接测试。"
                ),
            )

        hits = [
            KnowledgeSearchHit(
                source_type=hit.source_type,
                source_id=hit.source_id,
                snippet=hit.text[:200],
                distance=hit.distance,
                relevance=_relevance_of(hit.distance),
            )
            for hit in raw_hits
        ]
        return KnowledgeSearchResult(
            project_id=project_id,
            query=query,
            available=True,
            hits=hits,
            message=(
                f"用 {wire or 'embedding 模型'} 真发了一次检索，命中 {len(hits)} 条。"
                if hits
                else (
                    "检索跑通了，但没有命中任何条目。可能是还没导入资料、"
                    "索引还没建，或者这句查询词与已有资料确实无关。"
                )
            ),
        )

    def list_chunks(self, document_id: str) -> list[KnowledgeChunkView]:
        """一份资料的切块状态。不返回正文（规格 19.3）。"""
        return [
            KnowledgeChunkView(
                chunk_id=str(row["chunk_id"]),
                seq=int(row["seq"]),
                char_count=int(row["char_count"] or 0),
                estimated_tokens=int(row["estimated_tokens"] or 0),
                index_status=str(row["index_status"]),
                index_error=row["index_error"],
            )
            for row in self._db.query_all(
                "SELECT * FROM knowledge_chunks WHERE document_id = ? ORDER BY seq",
                (document_id,),
            )
        ]

    def _document_view(self, document_id: str) -> KnowledgeDocumentView:
        row = self._db.query_one(
            """
            SELECT d.*,
                   (SELECT COUNT(*) FROM knowledge_chunks c
                     WHERE c.document_id = d.document_id) AS chunk_count,
                   (SELECT COUNT(*) FROM knowledge_chunks c
                     WHERE c.document_id = d.document_id
                       AND c.index_status = 'indexed') AS indexed_count,
                   (SELECT COUNT(*) FROM knowledge_chunks c
                     WHERE c.document_id = d.document_id
                       AND c.index_status = 'failed') AS failed_count
              FROM knowledge_documents d
             WHERE d.document_id = ?
            """,
            (document_id,),
        )
        if row is None:
            raise KnowledgeError("找不到这份资料，可能已被删除。")
        return self._row_to_document(row)

    @staticmethod
    def _row_to_document(row: Any) -> KnowledgeDocumentView:
        return KnowledgeDocumentView(
            document_id=str(row["document_id"]),
            project_id=str(row["project_id"]),
            category=str(row["category"]),
            title=str(row["title"]),
            source_format=str(row["source_format"]),
            byte_size=int(row["byte_size"] or 0),
            char_count=int(row["char_count"] or 0),
            parse_status=str(row["parse_status"]),
            parse_error=row["parse_error"],
            chunk_count=int(row["chunk_count"] or 0),
            indexed_chunk_count=int(row["indexed_count"] or 0),
            failed_chunk_count=int(row["failed_count"] or 0),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    # ------------------------------------------------------------------
    # 删
    # ------------------------------------------------------------------

    def delete_document(self, document_id: str) -> KnowledgeDeleteResult:
        """删掉一份资料：向量、切块、库记录、原始文件。

        原始文件删不掉（被用户挪走、或被别的程序占用）**不算失败**：
        库里的记录已经清了，检索不会再命中它。为一个磁盘上的孤儿文件
        让整个删除失败，用户就卡住了。
        """
        row = self._db.query_one(
            "SELECT project_id, stored_path, title FROM knowledge_documents "
            "WHERE document_id = ?",
            (document_id,),
        )
        if row is None:
            raise KnowledgeError("找不到这份资料，可能已经删掉了。")

        chunk_ids = [
            str(item["chunk_id"])
            for item in self._db.query_all(
                "SELECT chunk_id FROM knowledge_chunks WHERE document_id = ?",
                (document_id,),
            )
        ]

        # 先删向量，再删库。反过来的话库记录没了而向量还在，
        # 检索会命中一条查不到出处的结果。
        if self._vector_index is not None:
            for chunk_id in chunk_ids:
                try:
                    self._vector_index.delete(
                        project_id=str(row["project_id"]),
                        source_type="knowledge_chunk",
                        source_id=chunk_id,
                    )
                except Exception as exc:  # noqa: BLE001
                    # 向量库是可重建索引（原则 14），删不掉不阻断。
                    logger.warning("删除知识库向量 %s 失败：%s", chunk_id, exc)

        with self._db.transaction():
            # knowledge_chunks 有 ON DELETE CASCADE，删文档即连带。
            self._db.execute(
                "DELETE FROM knowledge_documents WHERE document_id = ?", (document_id,)
            )

        removed_file = False
        stored = self._dir / str(row["stored_path"])
        try:
            if stored.is_file():
                stored.unlink()
                removed_file = True
        except OSError as exc:
            logger.warning("删除知识库原始文件 %s 失败：%s", stored, exc)

        message = f"已删除「{row['title']}」及它的 {len(chunk_ids)} 个切块。"
        if not removed_file:
            message += "原始文件没能删掉（可能已被移走），但它不会再被检索。"
        return KnowledgeDeleteResult(
            document_id=document_id,
            removed_chunks=len(chunk_ids),
            removed_file=removed_file,
            message=message,
        )
