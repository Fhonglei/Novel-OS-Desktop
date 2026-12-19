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
from urllib.parse import urlparse

from database.connection import Database
from schemas.knowledge import (
    KnowledgeCategoryCount,
    KnowledgeChunkView,
    KnowledgeDeleteResult,
    KnowledgeDocumentContent,
    KnowledgeDocumentView,
    KnowledgeEmbeddingOption,
    KnowledgeImportResult,
    KnowledgeLibraryDeleteResult,
    KnowledgeLibraryEmbeddingResult,
    KnowledgeLibraryView,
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
from services.web_fetcher import WebFetchError, fetch_page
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

#: 内置库的 key 集合。内置库不能删（删了没有资料的归属地），只能改名与关检索。
BUILTIN_LIBRARY_IDS: frozenset[str] = frozenset(key for key, _ in KNOWLEDGE_CATEGORIES)

#: 没有归属时资料落到哪个库。删库时资料迁到这里，导入不指定 category 时也是它。
FALLBACK_LIBRARY_ID = "external"

#: 检索范围被开关缩小时，向量库要多取几条再过滤（见 `search` 的文档）。
_OVERFETCH_FACTOR = 4
_OVERFETCH_CEILING = 60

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
        embedding_router: Any = None,
    ) -> None:
        """
        Args:
            knowledge_dir: 原始文件落盘目录（规格 25.2，位于配置的运行数据目录下）。
            vector_index: 向量索引。None 表示不索引，只入库。
            embedding: 已解析的 embedding 端口。用来读它声明的输入上限，
                以及判断有没有绑定。
            embedding_router: 按库路由 embedding 与 collection（迁移 022）。
                None 表示「所有库都用全局槽位」—— 也就是 022 之前的行为。
                这个参数可选是刻意的：绝大多数既有测试与调用点不关心按库绑定，
                强制传会让它们全部要造一个 router。
        """
        self._db = db
        self._dir = knowledge_dir
        self._vector_index = vector_index
        self._embedding = embedding
        self._embedding_router = embedding_router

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
            from services.workspace_invocation import require_invocation, record_operation_receipt
            require_invocation(self._db)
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

            # 文本、切块与来源凭据同事务。索引有独立状态，尚未完成也不能丢失导入事实。
            stored_document = self._document_view(document_id)
            record_operation_receipt(self._db, KnowledgeImportResult(document=stored_document, chunk_count=len(plan.chunks),
                notes=list(parsed.notes), message="资料已保存，索引状态请按文档详情核对。").model_dump(mode="json"), status_code=201)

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

    async def import_from_url(
        self,
        *,
        project_id: str,
        url: str,
        category: str = "external",
        transport: Any = None,
    ) -> KnowledgeImportResult:
        """把一个网页的正文导入成一份资料。

        ## 为什么落盘存的是抽出来的正文，不是原始 HTML

        存原始 HTML 的好处是「以后换个更好的正文抽取器还能重抽一遍」。代价是
        那份 HTML 里带着追踪脚本、广告标记与整站导航 —— 而 `stored_path` 指的
        文件是用户可以在资源管理器里打开的东西（规格 25.2 落在运行数据目录）。
        存一份带追踪脚本的页面到用户的数据目录，收益抵不上这个别扭。

        ## 为什么正文开头补一行来源

        `knowledge_documents` 上没有「来源网址」这一列，加列要重建那张带
        `extracted_text` 的大表（与迁移 021 同一笔账，理由记在 021 的表头）。
        写进正文第一行的代价是它会进第一个切块，检索时可能命中这一行；
        收益是三个月后用户还能知道这份资料是从哪儿来的。

        Raises:
            KnowledgeError: 地址不合法、取不回来、抽不出正文，或者这份内容
                已经导过（判重按内容，所以同一页改了地址再导也会被认出来）。
        """
        try:
            page = await fetch_page(url, transport=transport)
        except WebFetchError as exc:
            raise KnowledgeError(str(exc)) from exc

        # 标题取不到时用域名：文件名里出现一串随机 id 的话，用户在列表里
        # 认不出这是哪一页。
        host = urlparse(page.final_url).hostname or "网页"
        title = page.title if page.title != "" else host
        body = f"> 来源：{page.final_url}\n\n{page.text}"

        result = self.import_document(
            project_id=project_id,
            # 后缀必须是受支持的两种之一（`parse_text_file` 按扩展名判），
            # 而抽出来的正文保留了段落换行，按 .md 存最贴近它的实际形态。
            filename=f"{_UNSAFE_CHARS.sub('_', title)[:80] or host}.md",
            raw=body.encode("utf-8"),
            category=category,
        )
        # 取页过程中的说明要接在前面：用户最先要知道的是「跳转到别处了」
        # 或者「按 GBK 解码的」，那决定他要不要怀疑这份内容。
        return result.model_copy(update={"notes": [*page.notes, *result.notes]})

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
            "SELECT project_id, category, extracted_text FROM knowledge_documents "
            "WHERE document_id = ?",
            (document_id,),
        )
        if document is None:
            raise KnowledgeError("找不到这份资料，可能已被删除。")

        self.rebuild_document_chunks(document_id)

        # 这份资料属于哪个库决定用哪个 embedding 与哪个 collection（迁移 022）。
        # `category` 就是 library_id（见迁移 021 文件头）。
        project_id = str(document["project_id"])
        library_id = str(document["category"] or FALLBACK_LIBRARY_ID)
        target = self._index_for_library(project_id, library_id)

        # 未绑定判据要跟着库走：库自己绑了模型时，全局槽位没绑不影响它。
        # 反过来漏掉这一步，会让「全局没绑但某个库绑了本机小模型」这种配置
        # 直接返回 (0, 0)，表现为「明明选了模型却一块都不索引」。
        if target is None or not self._library_embedding_bound(project_id, library_id):
            return (0, 0)

        text = str(document["extracted_text"] or "")
        rows = self._db.query_all(
            "SELECT chunk_id, seq, start_offset, end_offset, index_status FROM knowledge_chunks "
            "WHERE document_id = ? AND index_status != 'indexed' ORDER BY seq",
            (document_id,),
        )

        # Chroma 的批量入口同时批量嵌入和落盘，不能失败后再自动逐块重发：
        # 上游可能已计费，只是本地落盘失败。失败批保留为 failed，由作者重试。
        # 同时限制条数和文本总量，避免把整本资料塞进一次嵌入请求。
        from services.vector_index import VectorUpsertItem
        bulk_upsert = getattr(target, "upsert_many", None)
        batches: list[list[VectorUpsertItem]] = []
        batch: list[VectorUpsertItem] = []
        batch_chars = 0
        for row in rows:
            piece = text[int(row["start_offset"]):int(row["end_offset"])]
            item = VectorUpsertItem(project_id=project_id, source_type="knowledge_chunk",
                                    source_id=str(row["chunk_id"]), text=piece)
            # 作者再次点击重试时才拆开旧失败批，隔离永久超限等单块错误。
            # 同一次请求内绝不从批量失败自动降为逐块，避免隐含的重复计费。
            if row["index_status"] == "failed":
                if batch:
                    batches.append(batch)
                    batch = []
                    batch_chars = 0
                batches.append([item])
                continue
            if batch and (not callable(bulk_upsert) or len(batch) >= 32 or batch_chars + len(piece) > 4096):
                batches.append(batch)
                batch = []
                batch_chars = 0
            batch.append(item)
            batch_chars += len(piece)
        if batch:
            batches.append(batch)

        indexed = failed = 0
        for batch in batches:
            try:
                if len(batch) > 1 and callable(bulk_upsert):
                    bulk_upsert(batch)
                else:
                    item = batch[0]
                    target.upsert(project_id=item.project_id, source_type=item.source_type,
                                  source_id=item.source_id, text=item.text)
            except Exception as exc:  # noqa: BLE001
                # 其他批仍可完成；当前批不能假定部分向量已成功，需明确标记待重试。
                failed += len(batch)
                with self._db.transaction():
                    for item in batch:
                        self._mark_chunk(item.source_id, "failed", str(exc))
                logger.warning("知识库一批 %s 个切块索引失败：%s", len(batch), exc)
                continue
            indexed += len(batch)
            with self._db.transaction():
                for item in batch:
                    self._mark_chunk(item.source_id, "indexed", None)
        if failed == 0 and self._embedding_binding(project_id, library_id) is None:
            from services.vector_index import LazyVectorIndex
            if isinstance(self._vector_index, LazyVectorIndex):
                from services.memory_service import MemoryService
                memory = MemoryService(self._db, indexes_dir=self._vector_index.chroma_dir.parent)
                model = memory._bound_model()
                if model is not None:
                    memory.write_fingerprint(wire_model_id=model.wire_model_id, dimensions=model.embedding_dimensions)
        return (indexed, failed)

    def rebuild_document_chunks(self, document_id: str) -> int:
        """从 SQLite 提取文本幂等补齐切块，归档没有原文件也能恢复检索。"""
        with self._db.transaction():
            row = self._db.query_one(
                "SELECT project_id, extracted_text FROM knowledge_documents WHERE document_id = ?",
                (document_id,),
            )
            if row is None:
                raise KnowledgeError("找不到这份资料，可能已被删除。")
            count = self._db.query_scalar("SELECT COUNT(*) FROM knowledge_chunks WHERE document_id = ?", (document_id,))
            if count:
                return int(count)
            plan = plan_chunks(str(row["extracted_text"] or ""), max_input_tokens=self._max_input_tokens())
            now = utcnow_iso()
            for chunk in plan.chunks:
                self._db.execute(
                    "INSERT INTO knowledge_chunks (chunk_id, document_id, project_id, seq, "
                    "start_offset, end_offset, char_count, estimated_tokens, index_status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                    (new_id(), document_id, row["project_id"], chunk.seq, chunk.start, chunk.end,
                     chunk.char_count, chunk.estimated_tokens, now, now),
                )
            return len(plan.chunks)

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

    def _library_embedding_bound(self, project_id: str, library_id: str) -> bool:
        """这个库有没有可用的 embedding —— 自己绑的，或者全局槽位（迁移 022）。

        与 `_embedding_bound()` 分开而不是替换它：后者回答的是「全局槽位绑没绑」，
        那个问题在概览的状态灯上仍然要如实回答。一个库绑了本机小模型，
        不等于全局槽位绑好了。

        没有 router、或者这个库没有自己的绑定时，答案就是全局槽位的答案。
        不去问 router 的 `embedding_for`：它在没绑时返回的正是全局那个，
        绕一圈得到同一个结论，却让「测试把假 embedding 挂在 app.state 上」
        这条路多一个失效点。
        """
        binding = self._embedding_binding(project_id, library_id)
        if binding is None or self._embedding_router is None:
            return self._embedding_bound()
        embedding = self._embedding_router.embedding_for(project_id, library_id)
        return bool(getattr(embedding, "bound", False))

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

        libraries = self.list_libraries(project_id)
        # label 从库行里取而不是从 KNOWLEDGE_CATEGORIES 取死值：迁移 021 起
        # 内置库可以改名，两处各读一份的话左栏显示旧名、库列表显示新名。
        renamed = {item.library_id: item.name for item in libraries}
        categories = [
            KnowledgeCategoryCount(
                category=key,
                label=renamed.get(key, label),
                document_count=counts.get(key, 0),
            )
            for key, label in KNOWLEDGE_CATEGORIES
        ]
        # 用户自定义的分类也要出现，否则那些资料在左栏里没有归属，
        # 看起来像丢了。
        for key, count in sorted(counts.items()):
            if all(item.category != key for item in categories):
                categories.append(
                    KnowledgeCategoryCount(
                        category=key, label=renamed.get(key, key), document_count=count
                    )
                )

        wire, enabled, reason = self._embedding_state()
        limit = self._max_input_tokens()
        return KnowledgeOverview(
            project_id=project_id,
            documents=documents,
            categories=categories,
            libraries=self.list_libraries(project_id),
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

    # ------------------------------------------------------------------
    # 命名知识库（迁移 021）
    # ------------------------------------------------------------------

    def list_libraries(self, project_id: str) -> list[KnowledgeLibraryView]:
        """这个项目的全部知识库，含各自的资料数与索引进度。

        调用前先补种（`_ensure_libraries`）：内置库要按项目补，而迁移跑的时候
        项目可能一个都还没有，所以种子不在 SQL 里。
        """
        self._ensure_libraries(project_id)
        rows = self._db.query_all(
            """
            SELECT l.*,
                   (SELECT COUNT(*) FROM knowledge_documents d
                     WHERE d.project_id = l.project_id AND d.category = l.library_id)
                   AS document_count,
                   (SELECT COUNT(*) FROM knowledge_chunks c
                     JOIN knowledge_documents d ON d.document_id = c.document_id
                    WHERE d.project_id = l.project_id AND d.category = l.library_id)
                   AS chunk_count,
                   (SELECT COUNT(*) FROM knowledge_chunks c
                     JOIN knowledge_documents d ON d.document_id = c.document_id
                    WHERE d.project_id = l.project_id AND d.category = l.library_id
                      AND c.index_status = 'indexed')
                   AS indexed_count
              FROM knowledge_libraries l
             WHERE l.project_id = ?
             ORDER BY l.sort_order, l.name
            """,
            (project_id,),
        )
        # 按库绑定的 embedding（迁移 022）。一次查完两张表，不在循环里逐库查：
        # 左栏每次渲染都会走这里，逐库查就是 N+1。
        bindings = self._library_bindings(project_id)
        return [
            KnowledgeLibraryView(
                library_id=str(row["library_id"]),
                project_id=str(row["project_id"]),
                name=str(row["name"]),
                description=str(row["description"] or ""),
                retrieval_enabled=bool(row["retrieval_enabled"]),
                document_count=int(row["document_count"] or 0),
                chunk_count=int(row["chunk_count"] or 0),
                indexed_chunk_count=int(row["indexed_count"] or 0),
                sort_order=int(row["sort_order"] or 100),
                is_builtin=str(row["library_id"]) in BUILTIN_LIBRARY_IDS,
                created_at=str(row["created_at"]),
                updated_at=str(row["updated_at"]),
                **bindings.get(str(row["library_id"]), {}),
            )
            for row in rows
        ]

    def _library_bindings(self, project_id: str) -> dict[str, dict[str, Any]]:
        """library_id → 那四个 embedding 字段（迁移 022）。没绑的库不出现在结果里。

        ## 为什么在这里 JOIN 而不是走 router

        router 负责的是「用哪个句柄」，它不该知道 UI 要显示什么。而这里要的是
        展示名与「配置是否被原地改过」，都得联 `model_configs`。

        ## 为什么不过滤 enabled

        `load_resolved_model` 只返回 enabled 的组合，但这里要的正好相反：
        一个库绑着的配置被停用了，界面上必须显示「它绑的是这个、现在用不了」，
        而不是显示「跟随全局」—— 后者是假信息，用户会以为这个库正常在用全局模型，
        而实际它的索引写不进去。
        """
        rows = self._db.query_all(
            """
            SELECT e.library_id      AS library_id,
                   e.model_config_id AS model_config_id,
                   e.wire_model_id   AS bound_wire,
                   mc.model_name     AS current_wire,
                   mc.display_name   AS display_name
              FROM knowledge_library_embeddings e
              LEFT JOIN model_configs mc ON mc.model_config_id = e.model_config_id
             WHERE e.project_id = ?
            """,
            (project_id,),
        )
        result: dict[str, dict[str, Any]] = {}
        for row in rows:
            bound_wire = str(row["bound_wire"])
            current = row["current_wire"]
            result[str(row["library_id"])] = {
                "embedding_model_config_id": str(row["model_config_id"]),
                "embedding_wire_model_id": bound_wire,
                "embedding_display_name": str(row["display_name"] or "") or None,
                # 配置还在且 wire ID 变了 = 原地换了模型，这个库的向量过期了。
                # 配置没了（current is None）不算 stale：那是「绑定坏了」，
                # 是另一件事，由 usable 那条路径报。
                "embedding_stale": current is not None and str(current) != bound_wire,
            }
        return result

    def _ensure_libraries(self, project_id: str) -> None:
        """把该项目缺的库行补出来。幂等。

        两类要补：

        1. **内置库**（016 那五个 key）。每个项目都要有，否则左栏是空的。
        2. **孤儿 category**。016 允许用户传任意 category 值，那些值在 021 之前
           没有对应的库行。不补的话那些资料在左栏里没有归属 —— 看起来像丢了。
           这与 021 之前 `overview()` 里那段「用户自定义的分类也要出现」
           同一个理由，只是现在补成真实的行而不是临时拼出来的视图。

        用 `INSERT OR IGNORE`：并发两个请求同时补种时后一个静默跳过，
        而不是撞主键报 500。

        项目不存在时**静默返回**，不抛错。这个方法是每次读知识库都会走的
        前置步骤，而 `overview()` 对一个不存在的项目本来回的是空态 200
        （前端刚删掉项目、页面还没刷新时就是这条路）。在这里抛错会把那个
        空态变成 500。真正需要拒绝的是「往不存在的项目里建库」，
        那条检查在 `create_library` 自己身上。
        """
        if self._db.query_one(
            "SELECT project_id FROM projects WHERE project_id = ?", (project_id,)
        ) is None:
            return

        now = utcnow_iso()
        rows: list[tuple[str, str, str, int, str, str]] = []
        for index, (key, label) in enumerate(KNOWLEDGE_CATEGORIES):
            rows.append((project_id, key, label, index * 10, now, now))

        orphans = self._db.query_all(
            """
            SELECT DISTINCT d.category AS category
              FROM knowledge_documents d
             WHERE d.project_id = ?
               AND d.category NOT IN (
                   SELECT library_id FROM knowledge_libraries WHERE project_id = ?
               )
            """,
            (project_id, project_id),
        )
        for row in orphans:
            key = str(row["category"])
            if key in BUILTIN_LIBRARY_IDS:
                continue
            # 名字用 key 本身：那是用户当初填进 category 的字符串，
            # 对他来说就是这个库的名字。
            rows.append((project_id, key, key, 100, now, now))

        if not rows:
            return
        with self._db.transaction():
            for values in rows:
                self._db.execute(
                    """
                    INSERT OR IGNORE INTO knowledge_libraries
                           (project_id, library_id, name, description,
                            retrieval_enabled, sort_order, created_at, updated_at)
                    VALUES (?, ?, ?, '', 1, ?, ?, ?)
                    """,
                    values,
                )

    def create_library(
        self,
        *,
        project_id: str,
        name: str,
        description: str = "",
        retrieval_enabled: bool = True,
    ) -> KnowledgeLibraryView:
        """新建一个知识库。

        Raises:
            KnowledgeError: 项目不存在，或已经有同名的库。
        """
        if self._db.query_one(
            "SELECT project_id FROM projects WHERE project_id = ?", (project_id,)
        ) is None:
            raise KnowledgeError("找不到这个项目，可能已被删除。请刷新后重试。")
        self._ensure_libraries(project_id)
        self._reject_duplicate_name(project_id, name, exclude_library_id=None)

        library_id = new_id()
        now = utcnow_iso()
        with self._db.transaction():
            from services.workspace_invocation import require_invocation, record_operation_receipt
            require_invocation(self._db)
            self._db.execute(
                """
                INSERT INTO knowledge_libraries
                       (project_id, library_id, name, description,
                        retrieval_enabled, sort_order, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 100, ?, ?)
                """,
                (
                    project_id, library_id, name, description,
                    1 if retrieval_enabled else 0, now, now,
                ),
            )
            result = self._library_view(project_id, library_id)
            record_operation_receipt(self._db, result.model_dump(mode="json"), status_code=201)
        return result

    def update_library(
        self,
        *,
        project_id: str,
        library_id: str,
        name: str | None = None,
        description: str | None = None,
        retrieval_enabled: bool | None = None,
    ) -> KnowledgeLibraryView:
        """改一个知识库。只改传进来的字段。

        内置库也能改名与关检索 —— 改的是这一个项目里的显示名，不影响别的项目，
        也不影响文档关联（关联走 library_id）。只是不能删。

        ## 为什么这里也要先补种

        内置库的行是**懒补**出来的（`_ensure_libraries`）。不先补就改的话，
        一个刚建好的项目里「点一下内置库的检索开关」会得到 400
        「找不到这个知识库」—— 而那个库明明在界面上列着。触发条件是前端还没
        调过 `list_libraries` 就先发了 PATCH，而那在「概览里直接点开关」
        这个交互下是常态。
        """
        self._ensure_libraries(project_id)
        existing = self._db.query_one(
            "SELECT library_id FROM knowledge_libraries "
            "WHERE project_id = ? AND library_id = ?",
            (project_id, library_id),
        )
        if existing is None:
            raise KnowledgeError("找不到这个知识库，可能已被删除。请刷新后重试。")

        if name is not None:
            self._reject_duplicate_name(project_id, name, exclude_library_id=library_id)

        updates: list[str] = []
        values: list[Any] = []
        if name is not None:
            updates.append("name = ?")
            values.append(name)
        if description is not None:
            updates.append("description = ?")
            values.append(description)
        if retrieval_enabled is not None:
            updates.append("retrieval_enabled = ?")
            values.append(1 if retrieval_enabled else 0)

        if updates:
            updates.append("updated_at = ?")
            values.append(utcnow_iso())
            values.extend([project_id, library_id])
            with self._db.transaction():
                self._db.execute(
                    f"UPDATE knowledge_libraries SET {', '.join(updates)} "
                    "WHERE project_id = ? AND library_id = ?",
                    tuple(values),
                )
        return self._library_view(project_id, library_id)

    def delete_library(self, *, project_id: str, library_id: str) -> KnowledgeLibraryDeleteResult:
        """删掉一个知识库。**里面的资料不删**，迁到「外部资料」。

        ## 为什么不连带删资料

        因为那是不可逆的：一份 20 万字的参考小说，用户重新找到那个文件、
        重新导入、重新等索引建完，代价远大于「左栏少一个分组」。而删一个分组
        这个动作，在别的软件里也不意味着删内容。

        真想删资料，逐份删 —— 那条路有自己的确认与说明。

        Raises:
            KnowledgeError: 库不存在，或它是内置库。
        """
        self._ensure_libraries(project_id)
        if library_id in BUILTIN_LIBRARY_IDS:
            raise KnowledgeError(
                "内置知识库不能删除，因为没有归属的资料需要一个落脚处。"
                "可以改名，或者关掉它的检索开关。"
            )
        row = self._db.query_one(
            "SELECT name FROM knowledge_libraries WHERE project_id = ? AND library_id = ?",
            (project_id, library_id),
        )
        if row is None:
            raise KnowledgeError("找不到这个知识库，可能已经删掉了。")

        moved = self._db.query_all(
            "SELECT document_id FROM knowledge_documents "
            "WHERE project_id = ? AND category = ?",
            (project_id, library_id),
        )
        self._drop_library_vectors(project_id, library_id)
        with self._db.transaction():
            self._db.execute(
                "UPDATE knowledge_chunks SET index_status = 'pending', index_error = NULL "
                "WHERE document_id IN (SELECT document_id FROM knowledge_documents WHERE project_id = ? AND category = ?)",
                (project_id, library_id),
            )
            self._db.execute(
                "DELETE FROM knowledge_library_embeddings WHERE project_id = ? AND library_id = ?",
                (project_id, library_id),
            )
            self._db.execute(
                "UPDATE knowledge_documents SET category = ?, updated_at = ? "
                "WHERE project_id = ? AND category = ?",
                (FALLBACK_LIBRARY_ID, utcnow_iso(), project_id, library_id),
            )
            self._db.execute(
                "DELETE FROM knowledge_libraries WHERE project_id = ? AND library_id = ?",
                (project_id, library_id),
            )
            self._db.execute("DELETE FROM knowledge_index_routes WHERE project_id = ? AND library_id = ?", (project_id, library_id))

        message = f"已删除知识库「{row['name']}」。"
        if moved:
            message += f"它下面的 {len(moved)} 份资料已移到「外部资料」，没有被删掉；切块已标为待索引，请按目标库模型重建。"
        else:
            message += "它下面没有资料。"
        return KnowledgeLibraryDeleteResult(
            library_id=library_id, moved_documents=len(moved), message=message
        )

    # ------------------------------------------------------------------
    # 按库绑定 embedding 模型（迁移 022）
    # ------------------------------------------------------------------

    def list_embedding_options(self) -> list[KnowledgeEmbeddingOption]:
        """能给知识库绑的模型配置。

        列出全部配置（含被停用的），由 `usable` 标注是否可用。不过滤掉不可用的：
        一个库正绑着它的时候，不列会让界面在下拉里找不到当前值，于是显示成
        「跟随全局」—— 那是假信息。

        不做任何「推荐」或「这个像是 embedding 模型」的筛选：代码里不出现真实
        模型名（最高原则 15、16），而按名字猜哪个是 embedding 模型正是一种
        硬编码。用户配了什么就列什么，选错了由连接测试与索引失败告诉他。
        """
        rows = self._db.query_all(
            """
            SELECT mc.model_config_id      AS model_config_id,
                   mc.model_name           AS wire_model_id,
                   mc.display_name         AS display_name,
                   mc.enabled              AS model_enabled,
                   mc.supports_embedding   AS declares_embedding,
                   mc.embedding_dimensions AS dimensions,
                   mp.display_name         AS provider_name,
                   mp.enabled              AS provider_enabled
              FROM model_configs mc
              JOIN model_providers mp ON mp.provider_id = mc.provider_id
             ORDER BY mc.supports_embedding DESC,
                      mp.display_name, mc.display_name, mc.model_name
            """,
        )
        return [
            KnowledgeEmbeddingOption(
                model_config_id=str(row["model_config_id"]),
                wire_model_id=str(row["wire_model_id"]),
                display_name=str(row["display_name"] or ""),
                provider_name=str(row["provider_name"] or ""),
                usable=bool(row["model_enabled"]) and bool(row["provider_enabled"]),
                declares_embedding=bool(row["declares_embedding"]),
                dimensions=int(row["dimensions"]) if row["dimensions"] is not None else None,
            )
            for row in rows
        ]

    def set_library_embedding(
        self, *, project_id: str, library_id: str, model_config_id: str | None
    ) -> KnowledgeLibraryEmbeddingResult:
        """给一个库单独指定 embedding 模型，`None` = 改回跟随全局槽位。

        ## 改绑必然要重建这个库的索引

        新模型的向量空间与旧的不可比，而旧向量还留在上一个 collection 里。
        两件事都要做，且顺序不能反：

        1. 先把旧 collection 里这个库的向量删掉。**不删的话**它们还在，
           而那个 collection 仍会被别的库（或全局槽位）用到 —— 检索时按
           chunk_id 反查库归属，这些残留向量会被认成本库的命中，
           于是结果里混进上一个模型算出来的条目。表现是「改了模型之后
           检索结果一半对一半不对」，极难追查。
        2. 再把切块标成待索引（`pending`），让用户能重建。

        删向量失败不阻断改绑：原则 14 允许向量库降级（它是可重建的索引，
        不是事实源）。但要如实回报删掉了多少条。

        ## 为什么不在这里直接重建

        重建要对整个库的每一块发一次 embedding 请求 —— 一个 20 万字的库是
        上千次网络调用。放在一个 PUT 请求里会超时，且中断之后状态不明。
        所以这里只标记，重建走既有的「重建索引」入口（有进度、可中断）。

        Raises:
            KnowledgeError: 库不存在，或指定的模型配置不存在。
        """
        self._ensure_libraries(project_id)
        row = self._db.query_one(
            "SELECT name FROM knowledge_libraries WHERE project_id = ? AND library_id = ?",
            (project_id, library_id),
        )
        if row is None:
            raise KnowledgeError("找不到这个知识库，可能已被删除。请刷新后重试。")
        library_name = str(row["name"])

        wire: str | None = None
        if model_config_id is not None:
            config = self._db.query_one(
                "SELECT model_name FROM model_configs WHERE model_config_id = ?",
                (model_config_id,),
            )
            if config is None:
                raise KnowledgeError(
                    "找不到这个模型配置，可能已经被删掉了。请在「模型与设置」里"
                    "重新选一个，或者把这个库改回跟随全局 embedding 模型。"
                )
            wire = str(config["model_name"])

        previous = self._embedding_binding(project_id, library_id)
        if previous is not None and previous["model_config_id"] == model_config_id:
            # 绑的还是同一个配置：不动向量，也不标待重建。
            #
            # 这条分支存在是因为前端的下拉在「选中当前值」时也会发一次请求。
            # 不判断的话，用户只是打开下拉又选回原来那个，整个库的索引就被
            # 标成待重建了 —— 一个 20 万字的库要重跑上千次 embedding。
            return KnowledgeLibraryEmbeddingResult(
                library=self._library_view(project_id, library_id),
                message=f"「{library_name}」的 embedding 模型没有变化，索引不受影响。",
            )

        removed = self._drop_library_vectors(project_id, library_id)
        now = utcnow_iso()
        with self._db.transaction():
            if model_config_id is None:
                self._db.execute(
                    "DELETE FROM knowledge_library_embeddings "
                    "WHERE project_id = ? AND library_id = ?",
                    (project_id, library_id),
                )
            else:
                # INSERT OR REPLACE 而不是先查再分支：主键是 (project_id,
                # library_id)，改绑与首次绑定在 SQL 上是同一件事。
                # dimensions 刻意不带过来 —— 换了模型，旧维度就是过期信息。
                self._db.execute(
                    """
                    INSERT OR REPLACE INTO knowledge_library_embeddings
                           (project_id, library_id, model_config_id, wire_model_id,
                            dimensions, created_at, updated_at)
                    VALUES (?, ?, ?, ?, NULL, ?, ?)
                    """,
                    (project_id, library_id, model_config_id, wire, now, now),
                )
            invalidated = self._db.execute(
                """
                UPDATE knowledge_chunks
                   SET index_status = 'pending', index_error = NULL, updated_at = ?
                 WHERE document_id IN (
                       SELECT document_id FROM knowledge_documents
                        WHERE project_id = ? AND category = ?
                 )
                """,
                (now, project_id, library_id),
            )

        count = int(invalidated or 0)
        if model_config_id is None:
            head = f"「{library_name}」改回跟随全局 embedding 模型。"
        else:
            head = f"「{library_name}」现在用 {wire} 生成向量。"
        tail = (
            f"这个库的 {count} 块已标为待索引，需要重建一次才能检索到；"
            f"已清理旧向量 {removed} 条。"
            if count
            else "这个库还没有切块，不需要重建。"
        )
        return KnowledgeLibraryEmbeddingResult(
            library=self._library_view(project_id, library_id),
            invalidated_chunks=count,
            removed_vectors=removed,
            message=head + tail,
        )

    def _embedding_binding(self, project_id: str, library_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            "SELECT model_config_id, wire_model_id FROM knowledge_library_embeddings "
            "WHERE project_id = ? AND library_id = ?",
            (project_id, library_id),
        )
        if row is None:
            return None
        return {
            "model_config_id": str(row["model_config_id"]),
            "wire_model_id": str(row["wire_model_id"]),
        }

    def _drop_library_vectors(self, project_id: str, library_id: str) -> int:
        """把这个库的向量从它**当前**所在的 collection 里删掉。

        必须在改绑定之前调用：删除要走旧绑定对应的那个 collection，
        改完再删就删到新 collection 里去了（那里本来是空的），旧向量原地留下。

        逐条删而不是整个 collection 删：一个 collection 可能装着多个库的向量
        （绑同一个模型的库共用），整删会把别的库的索引一起清掉，
        而那个库不会有任何提示，只会在下次检索时命中 0 条。
        """
        chunks = self._db.query_all(
            """
            SELECT c.chunk_id AS chunk_id
              FROM knowledge_chunks c
              JOIN knowledge_documents d ON d.document_id = c.document_id
             WHERE d.project_id = ? AND d.category = ?
            """,
            (project_id, library_id),
        )
        if not chunks:
            return 0
        index = self._index_for_library(project_id, library_id)
        return self._queue_vector_cleanup(project_id, library_id, [str(row["chunk_id"]) for row in chunks], index)

    def _queue_vector_cleanup(self, project_id: str, library_id: str, chunk_ids: list[str], index: Any) -> int:
        from services.library_embedding import collection_name_for
        from services.vector_index import DEFAULT_COLLECTION
        route = self._db.query_one(
            "SELECT collection_name FROM knowledge_index_routes WHERE project_id = ? AND library_id = ?",
            (project_id, library_id),
        )
        binding = self._embedding_binding(project_id, library_id)
        legacy = collection_name_for(binding["model_config_id"]) if binding else DEFAULT_COLLECTION
        name = str(route["collection_name"]) if route else getattr(index, "collection_name", legacy)
        for chunk_id in chunk_ids:
            self._db.execute(
                "INSERT OR IGNORE INTO knowledge_vector_cleanup (project_id, source_id, collection_name) VALUES (?, ?, ?)",
                (project_id, chunk_id, name),
            )
        return self._drain_vector_cleanup(project_id, index)

    def _drain_vector_cleanup(self, project_id: str, index: Any) -> int:
        if index is None:
            return 0
        removed = 0
        for row in self._db.query_all("SELECT * FROM knowledge_vector_cleanup WHERE project_id = ?", (project_id,)):
            try:
                kwargs = dict(project_id=project_id, source_type="knowledge_chunk", source_id=str(row["source_id"]))
                if hasattr(index, "delete_from_collection"):
                    index.delete_from_collection(str(row["collection_name"]), **kwargs)
                elif str(row["collection_name"]) == getattr(index, "collection_name", str(row["collection_name"])):
                    index.delete(**kwargs)
                else:
                    continue
                self._db.execute("DELETE FROM knowledge_vector_cleanup WHERE project_id = ? AND source_id = ? AND collection_name = ?",
                                 (project_id, row["source_id"], row["collection_name"]))
                removed += 1
            except Exception as exc:
                self._db.execute("UPDATE knowledge_vector_cleanup SET last_error = ? WHERE project_id = ? AND source_id = ? AND collection_name = ?",
                                 (str(exc), project_id, row["source_id"], row["collection_name"]))
        return removed

    def _sync_library_route(self, project_id: str, library_id: str, index: Any) -> Any:
        if index is None:
            return None
        from services.library_embedding import collection_name_for
        from services.vector_index import DEFAULT_COLLECTION
        name = getattr(index, "collection_name", DEFAULT_COLLECTION)
        with self._db.transaction():
            route = self._db.query_one("SELECT collection_name FROM knowledge_index_routes WHERE project_id = ? AND library_id = ?", (project_id, library_id))
            binding = self._embedding_binding(project_id, library_id)
            old = str(route["collection_name"]) if route else (collection_name_for(binding["model_config_id"]) if binding else DEFAULT_COLLECTION)
            if old != name:
                self._db.execute(
                    "INSERT OR IGNORE INTO knowledge_vector_cleanup (project_id, source_id, collection_name) "
                    "SELECT c.project_id, c.chunk_id, ? FROM knowledge_chunks c JOIN knowledge_documents d ON d.document_id = c.document_id "
                    "WHERE d.project_id = ? AND d.category = ?", (old, project_id, library_id),
                )
                self._db.execute(
                    "UPDATE knowledge_chunks SET index_status = 'pending', index_error = NULL WHERE document_id IN "
                    "(SELECT document_id FROM knowledge_documents WHERE project_id = ? AND category = ?)", (project_id, library_id),
                )
            self._db.execute("INSERT OR REPLACE INTO knowledge_index_routes (project_id, library_id, collection_name) VALUES (?, ?, ?)", (project_id, library_id, name))
        self._drain_vector_cleanup(project_id, index)
        return index

    def _index_for_library(self, project_id: str, library_id: str) -> Any:
        """这个库该用哪个索引句柄。

        ## 没绑模型的库一定走 `self._vector_index`

        不是走 router 的全局 collection —— 那会给同一个 `chroma.sqlite3` 开出
        第二个句柄（`library_embedding.index_for` 的文档记了后果），
        也会绕过测试注入在 `app.state.vector_index` 上的假索引，
        表现为「向量一条都没写进去」而没有任何报错。

        取不到句柄时返回 None 而不是抛异常：调用方要么是索引路径（那里本来就
        有「未绑定就跳过」的分支），要么是清理路径（删不掉不该阻断改绑）。
        """
        from services.vector_index import LazyVectorIndex
        if isinstance(self._vector_index, LazyVectorIndex):
            from services.memory_service import MemoryService
            MemoryService(self._db, indexes_dir=self._vector_index.chroma_dir.parent).synchronize_index_identity()
        if self._embedding_router is None:
            return self._sync_library_route(project_id, library_id, self._vector_index)
        try:
            routed = self._embedding_router.index_for(project_id, library_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("取索引句柄失败（library=%s）：%s", library_id, exc)
            return None
        return self._sync_library_route(project_id, library_id, routed if routed is not None else self._vector_index)

    def _reject_duplicate_name(
        self, project_id: str, name: str, *, exclude_library_id: str | None
    ) -> None:
        """同项目内不许重名。

        约束放服务层而不是数据库上：懒补种用的是 `INSERT OR IGNORE`，
        数据库上有 UNIQUE(name) 时一次撞名的补种会被静默跳过，
        那份资料就在左栏里没有归属（见迁移 021 文件头）。
        """
        rows = self._db.query_all(
            "SELECT library_id, name FROM knowledge_libraries WHERE project_id = ?",
            (project_id,),
        )
        target = name.strip()
        for row in rows:
            if str(row["library_id"]) == exclude_library_id:
                continue
            if str(row["name"]).strip() == target:
                raise KnowledgeError(
                    f"已经有一个叫「{target}」的知识库了。"
                    "重名的库在左栏里分不出来，请换一个名字。"
                )

    def _library_view(self, project_id: str, library_id: str) -> KnowledgeLibraryView:
        for item in self.list_libraries(project_id):
            if item.library_id == library_id:
                return item
        raise KnowledgeError("找不到这个知识库，可能已被删除。")

    # ------------------------------------------------------------------
    # 检索
    # ------------------------------------------------------------------

    def search(
        self,
        project_id: str,
        query: str,
        *,
        limit: int = 5,
        library_ids: list[str] | None = None,
        include_project_content: bool = False,
    ) -> KnowledgeSearchResult:
        """检索测试：拿一句查询词真跑一次语义检索（规格 25.1.1 第 4 条的同一精神）。

        ## 为什么这个功能有存在的必要

        「已导入」不等于「能检索到」：中间隔着切块、embedding、向量索引三步，
        每一步都可能静默失败。这个测试是唯一能证明整条链通了的手段——
        它真发一次检索并要求返回有内容，而不是只看状态灯。

        ## 未绑定时报原因，不返回空列表

        空列表和「检索到 0 条」长得一样，用户会以为资料没导进去，
        而真正的原因是没绑 embedding 模型（规格 3.2：不静默降级）。

        ## 分域是后过滤，不是向量库的 where 条件

        向量条目的 metadata 里只有 `{project_id, source_type, source_id}`
        （`vector_index.upsert`），没有 library 这一维。要让 Chroma 自己过滤，
        就得给 metadata 加字段 —— 而**已经建好的索引里没有那个字段**，
        于是「打开分域检索」会让老索引整体检索不到，直到用户重建。那是一种
        「功能上线之后东西反而少了」的失败，且没有任何提示。

        所以在这里按 chunk_id 反查它属于哪个库，再过滤。代价是要多取几条
        （`_OVERFETCH_FACTOR`）以免过滤后不够 `limit`；多取不到时如实说明，
        不假装「就这么多」。

        Args:
            library_ids: 只在这几个库里检索。None = 用各库的检索开关。
                显式传值时不看开关 —— 那是用户这一次明确要的范围。
            include_project_content: 也返回本项目章节与设定的命中。
        """
        wire, enabled, reason = self._embedding_state()
        scope, excluded_names = self._resolve_scope(project_id, library_ids)

        # 可用性判断要在算出范围**之后**（迁移 022）。
        #
        # 022 之前只有一个全局槽位，「没绑」与「检索不了」是同一件事，所以可以
        # 先判后算。现在一个库可以自己绑模型：全局槽位空着、而范围内的库绑了
        # 本机小模型时，检索是可用的。先判的话会直接回「语义检索没开」，
        # 而用户明明给那个库选了模型 —— 那是一句假信息。
        bound_libraries = self._bound_libraries_in(project_id, scope)
        if bound_libraries:
            enabled = enabled or any(
                self._library_embedding_bound(project_id, item) for item in bound_libraries
            )

        if not enabled or (self._vector_index is None and self._embedding_router is None):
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
        if not scope and not include_project_content:
            return KnowledgeSearchResult(
                project_id=project_id,
                query=query,
                available=True,
                searched_library_ids=[],
                excluded_library_names=excluded_names,
                message=(
                    "没有任何知识库参与检索，所以这次没有可检索的范围。"
                    + (
                        "以下库的检索开关是关着的：" + "、".join(excluded_names) + "。"
                        if excluded_names
                        else "先导入一份资料，或者新建一个知识库。"
                    )
                ),
            )

        # 后过滤会丢掉一部分命中，所以多取几条。上界是为了别让一次检索测试
        # 把整个索引拉回来 —— 这个端点的用途是验证链路，不是分页浏览。
        fetch = min(max(int(limit) * _OVERFETCH_FACTOR, int(limit)), _OVERFETCH_CEILING)
        models_used = 1
        group_problems: list[str] = []
        # 分组只在**真有库绑了自己的模型**时才走（迁移 022）。
        #
        # 一个库都没绑的时候，全项目仍然是一个 collection，那条老路径要保持
        # 逐字不变：它是 022 之前唯一的路径，也是绝大多数用户的路径。
        # 按「router 在不在」分叉会让所有装配了 router 的部署都换到新代码上，
        # 而新代码此时做的事与老代码完全一样 —— 那是白担的风险。
        if not bound_libraries or self._embedding_router is None:
            try:
                raw_hits = self._vector_index.search(
                    project_id=project_id, query=query, limit=fetch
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
        else:
            raw_hits, models_used, group_problems = self._search_across_models(
                project_id=project_id,
                scope=scope,
                query=query,
                fetch=fetch,
                include_project_content=include_project_content,
            )
            if not raw_hits and group_problems:
                # 每一组都失败了才算整体失败。有一组成功就照常出结果，
                # 失败的那组写进 message —— 一个库绑的模型挂了，
                # 不该让其余库也检索不到。
                return KnowledgeSearchResult(
                    project_id=project_id,
                    query=query,
                    available=False,
                    unavailable_reason=group_problems[0],
                    message=(
                        "检索请求发出去了但失败了。资料与索引都没有被改动，"
                        "可以重试；若一直失败，看一眼 embedding 模型的连接测试。"
                    ),
                )

        chunk_sources = self._sources_of_chunks(project_id,
            [hit.source_id for hit in raw_hits if hit.source_type == "knowledge_chunk"]
        )
        hits: list[KnowledgeSearchHit] = []
        dropped = 0
        for hit in raw_hits:
            source = chunk_sources.get(hit.source_id) if hit.source_type == "knowledge_chunk" else None
            if hit.source_type == "knowledge_chunk":
                owner = source["category"] if source else None
                if owner is None or owner not in scope:
                    # owner is None：向量还在但块记录没了（删除时向量删失败，
                    # 原则 14 允许那样降级）。命中一条查不到出处的结果比少一条差。
                    dropped += 1
                    continue
            elif not include_project_content:
                dropped += 1
                continue
            hits.append(
                KnowledgeSearchHit(
                    source_type=hit.source_type,
                    source_id=hit.source_id,
                    document_id=str(source["document_id"]) if source else None,
                    title=str(source["title"]) if source else None,
                    library_name=str(source["library_name"] or source["category"]) if source else None,
                    chunk_seq=int(source["seq"]) if source else None,
                    source_url=self._source_url(str(source["source_hint"] or "")) if source else None,
                    snippet=hit.text[:200],
                    distance=hit.distance,
                    relevance=_relevance_of(hit.distance),
                )
            )
            if len(hits) >= limit:
                break

        return KnowledgeSearchResult(
            project_id=project_id,
            query=query,
            available=True,
            hits=hits,
            searched_library_ids=sorted(scope),
            excluded_library_names=excluded_names,
            message=self._search_message(
                wire=wire,
                hit_count=len(hits),
                limit=limit,
                truncated=len(raw_hits) >= fetch and len(hits) < limit,
                excluded_names=excluded_names,
                dropped=dropped,
                models_used=models_used,
                group_problems=group_problems,
            ),
        )

    def _bound_libraries_in(self, project_id: str, scope: set[str]) -> list[str]:
        """范围里哪些库绑了自己的 embedding 模型（迁移 022）。

        直接查表而不是走 router：这个判断决定「走不走分组检索」，
        而它必须在没有 router 的装配里也给出正确答案（那时答案恒为空，
        于是走老路径）。让它依赖 router 就是把「有没有装 router」
        和「用户有没有绑库」这两件无关的事绑在一起。
        """
        if not scope:
            return []
        placeholders = ", ".join("?" for _ in scope)
        rows = self._db.query_all(
            f"SELECT library_id FROM knowledge_library_embeddings "
            f"WHERE project_id = ? AND library_id IN ({placeholders})",
            (project_id, *sorted(scope)),
        )
        return [str(row["library_id"]) for row in rows]

    def _search_across_models(
        self,
        *,
        project_id: str,
        scope: set[str],
        query: str,
        fetch: int,
        include_project_content: bool,
    ) -> tuple[list[Any], int, list[str]]:
        """范围里的库绑着不同模型时，按模型各查一遍再归并。

        返回 (命中列表, 用到的模型数, 失败说明)。

        ## 归并了，但没有宣称跨模型可比

        不同模型的距离是两把不同的尺子：模型 A 的 0.3 与模型 B 的 0.3 不代表
        同样的相似程度。这里按距离排只是为了让「取前 N 条」有个确定的规则 ——
        否则谁被截掉取决于 collection 名的字典序，同一次检索两次跑出不同结果。

        `models_used` 回给调用方写进 message，让用户知道这个排序该信到什么程度。
        假装能合并排序的表现是「相关度 80% 排在 95% 后面」，看起来像排序有 bug。

        ## 一组失败不影响别的组

        一个库绑的模型挂了（配置被停用、本机模型没起来），不该让其余库也
        检索不到。失败原因收集起来由调用方汇总。
        """
        groups = self._embedding_router.group_by_model(project_id, sorted(scope))
        hits: list[Any] = []
        problems: list[str] = []
        used = 0
        global_queried = False
        for model_config_id, members in groups:
            try:
                if model_config_id is None:
                    # 跟随全局的那一组走 self._vector_index —— 全局 collection
                    # 的所有者是它，不是 router（见 `_index_for_library`）。
                    index = self._vector_index
                    global_queried = True
                else:
                    index = self._embedding_router.index_for(project_id, members[0])
                if index is None:
                    continue
                hits.extend(index.search(project_id=project_id, query=query, limit=fetch))
            except Exception as exc:  # noqa: BLE001 —— 一组失败不该让整页 500
                logger.warning("分组检索失败（库 %s）：%s", members[0], exc)
                problems.append(str(exc))
                continue
            used += 1

        # 章节与设定的向量始终在全局 collection 里（它们不属于任何知识库）。
        # 上面若已经查过全局那一组，就不能再查一次 —— 否则同一条命中出现两遍，
        # 看起来像索引里有重复数据。
        if include_project_content and not global_queried and self._vector_index is not None:
            try:
                hits.extend(
                    self._vector_index.search(
                        project_id=project_id, query=query, limit=fetch
                    )
                )
                used += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning("检索本项目章节与设定失败：%s", exc)
                problems.append(str(exc))

        hits.sort(key=lambda item: item.distance)
        return (hits, max(used, 1), problems)

    def _search_message(
        self,
        *,
        wire: str | None,
        hit_count: int,
        limit: int,
        truncated: bool,
        excluded_names: list[str],
        dropped: int,
        models_used: int = 1,
        group_problems: list[str] | None = None,
    ) -> str:
        """检索之后用户需要知道的事。范围、截断、跨模型都要说。"""
        model = wire or "embedding 模型"
        if hit_count == 0:
            base = (
                "检索跑通了，但在当前范围内没有命中任何条目。可能是还没导入资料、"
                "索引还没建，或者这句查询词与已有资料确实无关。"
            )
        else:
            base = f"用 {model} 真发了一次检索，命中 {hit_count} 条。"
        if excluded_names:
            base += (
                "检索范围不含这些库（它们的检索开关关着）："
                + "、".join(excluded_names) + "。"
            )
        if truncated:
            # 不说这句的话，「只有 2 条」看起来像是索引里只有 2 条相关内容，
            # 而实际是取回来的那一批里大部分不在范围内、又没有更多可取。
            base += (
                f"取回的一批里符合范围的不足 {limit} 条，"
                f"实际过滤掉了 {dropped} 条不在范围内的命中。"
                "把范围放宽或者提高条数上限可以看到更多。"
            )
        if models_used > 1:
            # 必须说这句（迁移 022）。跨模型的距离不可比：模型 A 的 0.3 和
            # 模型 B 的 0.3 不代表同样的相似程度，连度量口径都可能不同。
            # 不说的话，这一页的「相关度 92%」看起来是一把尺子上的读数，
            # 而实际是几把尺子的读数混排 —— 用户会据此判断「这个库的资料没用」，
            # 而真正的原因只是两个模型的距离分布不一样。
            base += (
                f"这次范围里的库用了 {models_used} 个不同的 embedding 模型，"
                "所以排序只在同一个模型的结果之间可比，跨模型的相关度数值"
                "不能直接比大小。要横向比较，把这些库绑成同一个模型再重建索引。"
            )
        for problem in group_problems or []:
            base += f"有一组检索失败了：{problem}"
        return base

    def _resolve_scope(
        self, project_id: str, library_ids: list[str] | None
    ) -> tuple[set[str], list[str]]:
        """算出这次检索覆盖哪些库，以及哪些库被开关挡在外面。

        显式传 `library_ids` 时只按它取交集（不存在的 id 直接忽略：那通常是
        前端拿着一个刚被删掉的库在查，报错不如照常检索剩下的）。
        """
        libraries = self.list_libraries(project_id)
        if library_ids is not None:
            wanted = set(library_ids)
            scope = {item.library_id for item in libraries if item.library_id in wanted}
            return (scope, [])

        scope = {item.library_id for item in libraries if item.retrieval_enabled}
        excluded = [
            item.name
            for item in libraries
            if not item.retrieval_enabled and item.document_count > 0
        ]
        return (scope, excluded)

    def _sources_of_chunks(self, project_id: str, chunk_ids: list[str]) -> dict[str, dict[str, Any]]:
        """一次取得命中块的标题和出处，避免逐条查询或返回整份原文。"""
        if not chunk_ids:
            return {}
        placeholders = ", ".join("?" for _ in chunk_ids)
        rows = self._db.query_all(
            f"""
            SELECT c.chunk_id, c.seq, d.document_id, d.category, d.title,
                   l.name AS library_name, substr(d.extracted_text, 1, 2048) AS source_hint
              FROM knowledge_chunks c
              JOIN knowledge_documents d ON d.document_id = c.document_id
              LEFT JOIN knowledge_libraries l ON l.project_id = d.project_id
                   AND l.library_id = d.category
             WHERE d.project_id = ? AND c.chunk_id IN ({placeholders})
            """,
            (project_id, *chunk_ids),
        )
        return {str(row["chunk_id"]): dict(row) for row in rows}

    @staticmethod
    def _source_url(text: str) -> str | None:
        """复用链接导入已有的首行出处，不给旧资料编造来源。"""
        first_line = text.split("\n", 1)[0].strip()
        if not first_line.startswith("> 来源："):
            return None
        candidate = first_line.removeprefix("> 来源：").strip()
        try:
            parsed = urlparse(candidate)
            return candidate if parsed.scheme in {"http", "https"} and parsed.hostname else None
        except ValueError:
            return None

    def document_content(self, project_id: str, document_id: str) -> KnowledgeDocumentContent:
        """只读取当前作品的一份资料，既不读任意路径，也不修改设定或正文。"""
        row = self._db.query_one(
            "SELECT document_id, project_id, title, extracted_text FROM knowledge_documents "
            "WHERE document_id = ? AND project_id = ?",
            (document_id, project_id),
        )
        if row is None:
            raise KnowledgeError("找不到这份资料，可能已被删除或不属于当前作品。")
        body = str(row["extracted_text"] or "")
        return KnowledgeDocumentContent(
            document_id=str(row["document_id"]), project_id=str(row["project_id"]),
            title=str(row["title"]), text=body, source_url=self._source_url(body),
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
            "SELECT project_id, category, stored_path, title FROM knowledge_documents "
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
        project_id, library_id = str(row["project_id"]), str(row["category"] or FALLBACK_LIBRARY_ID)
        index = self._index_for_library(project_id, library_id)
        self._queue_vector_cleanup(project_id, library_id, chunk_ids, index)

        with self._db.transaction():
            # knowledge_chunks 有 ON DELETE CASCADE，删文档即连带。
            self._db.execute(
                "DELETE FROM knowledge_documents WHERE document_id = ?", (document_id,)
            )

        removed_file = False
        relative = str(row["stored_path"] or "")
        stored = (self._dir / relative).resolve()
        owner = (self._dir / project_id).resolve()
        try:
            # 旧归档可能仍含源项目路径；仅删除本作品目录内且没有其他记录引用的文件。
            shared = self._db.query_scalar("SELECT COUNT(*) FROM knowledge_documents WHERE stored_path = ?", (relative,))
            if relative and stored.is_relative_to(owner) and not shared and stored.is_file():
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
