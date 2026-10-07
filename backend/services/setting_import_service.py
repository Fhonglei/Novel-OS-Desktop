"""批量导入设定文档：切块、逐块抽取、落成待确认提案。

规格依据：5.2（设定整理链路）、23.1（中文错误说清怎么做）、
最高原则 11、12、13、17（抽取产物只能是待确认提案）。

## 这一层不新造抽取实现

抽取本身走 `AssetExtractionService.extract_from_text()` —— 与「从章节正文
提取」同一份代码，只是源文本换成设定文档的某一块。这一层做的是那份实现
**外面**的事：把长文档切成块、记住跑到哪了、把部分失败如实报出来。

## 为什么部分成功是这条链路的正常结果

两层部分成功，都不能当整体失败处理：

* **块内**：`SettingProposalItem.payload` 在提案阶段不校验、落库时才校验
  （见 `schemas/chat.py`），所以一块里抽出 5 条、存下 3 条是常态。
* **块间**：75 块里有几块模型输出不合结构，是模型的常态而不是异常。

把任一层当整体失败回滚，用户会连已经抽出来的那些都拿不到。

## 「这块没有设定」不是失败

索引表、卷首编辑说明、修改记录这类块确实抽不出设定。它们落 `skipped`
而不是 `failed`：合成一个状态会让用户去反复重跑那些永远抽不出东西的块。

判据是 `created` 与 `skipped` 都为空 —— 也就是 Agent 返回了合法的空提案
（`SettingProposal.items` 允许为空但必须带解释，见那个字段的说明）。

## 这一层不写 Canon

产物一律落 `bible_assets` 的 candidate 层，由用户在待确认列表里逐条拍板。
这一层没有任何路径能把东西写成 Canon（最高原则 12、13、17）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from contextlib import contextmanager
from typing import Any

from database.connection import Database
from database.state_manager import new_id, utcnow_iso
from schemas.bible import AssetType
from schemas.setting_import import (
    SettingImportChunkResult,
    SettingImportChunkStatus,
    SettingImportChunkView,
    SettingImportSessionView,
    SettingImportStatus,
    SettingImportSummary,
)
from services.asset_extraction_service import (
    AssetExtractionService,
    StructurerOutputError,
)
from services.setting_chunker import (
    DEFAULT_TARGET_CHARS,
    plan_setting_chunks,
)

logger = logging.getLogger("novel_os.setting_import")

#: 单份源文本的字符上限。
#:
#: 与知识库的 `MAX_FILE_BYTES`（20 MB 字节）不同口径，因为这里的代价不是
#: 磁盘也不是内存，而是**模型调用次数**：40 万字符按默认切块是一百三十多块。
#: 超过它几乎一定是用户传错了文件（把整本小说当设定文档导了）。
MAX_SOURCE_CHARS = 400_000


class SettingImportError(RuntimeError):
    """导入无法进行。面向用户的信息必须是中文（规格 23.1）。"""


class SessionNotFoundError(SettingImportError):
    """会话不存在。与「块不存在」分开，因为下一步动作不同。"""


# 路由每次请求会重建服务，锁必须跨服务实例共享。模型调用期间不持数据库锁，
# 其他作品可继续保存；同一会话的并发推进与删除明确报忙而不重复扣费。
_SESSION_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_SESSION_LOCKS_GUARD = threading.Lock()


@contextmanager
def _session_operation(db: Database, session_id: str):
    key = (str(db.path.resolve()), session_id)
    with _SESSION_LOCKS_GUARD:
        lock = _SESSION_LOCKS.setdefault(key, threading.Lock())
        acquired = lock.acquire(blocking=False)
    if not acquired:
        raise SettingImportError("这次导入正在处理，请等待当前块完成后再操作。")
    try:
        yield
    finally:
        with _SESSION_LOCKS_GUARD:
            lock.release()
            _SESSION_LOCKS.pop(key, None)


class SettingImportService:
    def __init__(
        self,
        db: Database,
        *,
        extraction: AssetExtractionService,
    ) -> None:
        """`extraction` 由调用方组装后注入。

        与 `api/bible_router._extraction_service` 同一做法：模型解析要留在
        实际调用那一刻，未绑定「设定整理」槽位时错误发生在 run 的瞬间，
        接口才能如实回 503 而不是在装配阶段就整体不可用。
        """
        self._db = db
        self._extraction = extraction

    # ---------- 建会话与计划 ----------

    def create_session(
        self,
        *,
        project_id: str,
        source_text: str,
        title: str = "",
        source_format: str = "md",
        target_asset_type: AssetType | None = None,
        target_chars: int | None = None,
    ) -> SettingImportSessionView:
        """建一次导入会话并算好切块计划。**不调用任何模型。**

        计划先算好落库，是为了让「这份文件要花多少次模型调用」在开跑之前
        就能给用户看。这个数字对按量计费的模型是真金白银。
        """
        self._require_project(project_id)

        text = (source_text or "").replace("\r\n", "\n").replace("\r", "\n")
        if not text.strip():
            raise SettingImportError(
                "源文本是空的，没有可导入的内容。"
                "如果是从文件读进来的，先确认那个文件不是空文件。"
            )
        if len(text) > MAX_SOURCE_CHARS:
            raise SettingImportError(
                f"源文本 {len(text):,} 字符，超过单次 {MAX_SOURCE_CHARS:,} 字符的上限。"
                "这个上限不是磁盘限制，而是模型调用次数——再长下去一次导入要跑"
                "上百次调用。请按章节或按类别拆成几份分别导入。"
            )

        plan = plan_setting_chunks(
            text,
            target_chars=target_chars if target_chars else DEFAULT_TARGET_CHARS,
        )
        if not plan.chunks:
            raise SettingImportError(
                "这份文本切不出任何可抽取的块，通常是因为它只有空白字符或分隔线。"
            )

        session_id = new_id()
        now = utcnow_iso()
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()

        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO setting_import_sessions (
                    session_id, project_id, title, source_format, source_text,
                    char_count, content_hash, target_asset_type, status,
                    target_chars, hard_chars, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'planning', ?, ?, ?, ?)
                """,
                (
                    session_id, project_id,
                    (title or "").strip() or "未命名设定文档",
                    (source_format or "md").strip().lower() or "md",
                    text, len("".join(text.split())), digest,
                    target_asset_type.value if target_asset_type else None,
                    plan.target_chars, plan.hard_chars, now, now,
                ),
            )
            conn.executemany(
                """
                INSERT INTO setting_import_chunks (
                    chunk_id, session_id, project_id, seq, heading_path,
                    start_offset, end_offset, char_count, was_force_split,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                [
                    (
                        new_id(), session_id, project_id, chunk.seq,
                        json.dumps(list(chunk.heading_path), ensure_ascii=False),
                        chunk.start, chunk.end, chunk.char_count,
                        1 if chunk.was_force_split else 0,
                        now, now,
                    )
                    for chunk in plan.chunks
                ],
            )
        return self.get_session(session_id)

    # ---------- 逐块推进 ----------

    def run_chunk(
        self, session_id: str, *, chunk_id: str | None = None
    ) -> SettingImportChunkResult:
        with _session_operation(self._db, session_id):
            return self._run_chunk(session_id, chunk_id=chunk_id)

    def _run_chunk(
        self, session_id: str, *, chunk_id: str | None = None
    ) -> SettingImportChunkResult:
        """跑一块。不指定 `chunk_id` 时取序号最小的待办块。

        一次只跑一块，由前端循环推进。这样进度天然可见，失败也天然只影响
        一块——不需要任务队列，也不需要为「任务失败了怎么重试」再造一套 UI。
        """
        session = self._session_row(session_id)
        chunk = (
            self._chunk_row(chunk_id, session_id) if chunk_id is not None
            else self._next_pending(session_id)
        )
        if chunk is None:
            return SettingImportChunkResult(
                session_id=session_id,
                chunk=_empty_chunk_view(),
                session_status=SettingImportStatus(session["status"]),
                pending_count=0,
                message=(
                    "没有待处理的块了。抽出来的提案都在设定库的待确认列表里，"
                    "逐条确认之后才会成为正式设定。"
                ),
            )

        source_text = session["source_text"][chunk["start_offset"]:chunk["end_offset"]]
        heading_path = _load_json_list(chunk["heading_path"])
        label = _chunk_label(session["title"], chunk["seq"], heading_path)
        target = (
            AssetType(session["target_asset_type"])
            if session["target_asset_type"] else None
        )

        # 面包屑要跟着送进模型：`### 1.1 宇宙的六纪` 单独喂过去，「六纪」
        # 属于什么范畴就丢了。切块器算 `SettingChunk.text` 时已经拼过一次，
        # 但那个对象是一次性的，落库只存偏移量，所以这里重拼。
        prompt_text = (
            f"所属层级：{' › '.join(heading_path)}\n\n{source_text}"
            if heading_path else source_text
        )

        try:
            outcome = self._extraction.extract_from_text(
                project_id=session["project_id"],
                source_text=prompt_text,
                source_label=label,
                target_asset_type=target,
            )
        except StructurerOutputError as exc:
            # 这一块失败，不是整次失败。记下原因让用户能只重跑它。
            self._mark_chunk(
                chunk["chunk_id"],
                status=SettingImportChunkStatus.FAILED,
                error=str(exc),
            )
            self._touch_session(session_id)
            state = self._counts(session_id)
            return SettingImportChunkResult(
                session_id=session_id,
                chunk=self._chunk_view(chunk["chunk_id"]),
                session_status=state["status"],
                pending_count=state["pending"],
                message=(
                    f"第 {chunk['seq'] + 1} 块（{label}）抽取失败，"
                    "其余块不受影响，可以继续，也可以稍后只重跑这一块。"
                ),
            )

        # 两者都空 = Agent 给了合法的空提案，也就是「这块确实没有设定」。
        # 与失败分开，理由见模块注释。
        empty = not outcome.created and not outcome.skipped
        self._mark_chunk(
            chunk["chunk_id"],
            status=(
                SettingImportChunkStatus.SKIPPED if empty
                else SettingImportChunkStatus.DONE
            ),
            error=None,
            created_count=len(outcome.created),
            skipped_count=len(outcome.skipped),
            open_questions=outcome.open_questions,
            created_asset_ids=[asset.asset_id for asset in outcome.created],
        )
        self._touch_session(session_id)
        state = self._counts(session_id)

        return SettingImportChunkResult(
            session_id=session_id,
            chunk=self._chunk_view(chunk["chunk_id"]),
            created=outcome.created,
            skipped=outcome.skipped,
            session_status=state["status"],
            pending_count=state["pending"],
            message=_chunk_message(
                chunk["seq"], label, outcome, empty, state["pending"]
            ),
        )

    def cancel(self, session_id: str) -> SettingImportSessionView:
        with _session_operation(self._db, session_id):
            return self._cancel(session_id)

    def _cancel(self, session_id: str) -> SettingImportSessionView:
        """停下这次导入。已抽出的提案不动，剩下的块留在 pending。

        不删已抽出的提案：它们是用户的东西，删掉等于替他决定了「这些不要」。
        想丢掉的话在待确认列表里拒绝就是，那条路上有变更历史。
        """
        self._session_row(session_id)
        self._db.execute(
            "UPDATE setting_import_sessions SET status = 'cancelled', updated_at = ? "
            "WHERE session_id = ?",
            (utcnow_iso(), session_id),
        )
        return self.get_session(session_id)

    def retry_failed(self, session_id: str) -> SettingImportSessionView:
        with _session_operation(self._db, session_id):
            return self._retry_failed(session_id)

    def _retry_failed(self, session_id: str) -> SettingImportSessionView:
        """把失败的块放回待办。

        只重置 `failed`，不动 `skipped`：skipped 意味着那块确实没有设定，
        重跑它只会再花一次调用换同一个结论。用户真想重跑 skipped 的块，
        可以按 chunk_id 单点。
        """
        self._session_row(session_id)
        self._db.execute(
            """
            UPDATE setting_import_chunks
               SET status = 'pending', error = NULL, updated_at = ?
             WHERE session_id = ? AND status = 'failed'
            """,
            (utcnow_iso(), session_id),
        )
        self._touch_session(session_id)
        return self.get_session(session_id)

    def delete_session(self, session_id: str) -> str:
        with _session_operation(self._db, session_id):
            return self._delete_session(session_id)

    def _delete_session(self, session_id: str) -> str:
        """删掉这次导入的记录。已抽出的提案**不删**。

        提案已经是设定库里的 candidate，属于用户；导入会话只是「怎么抽出来的」
        这条过程记录。删过程记录不该带走产物 —— 那会让用户点一下「清理导入
        历史」就丢掉几十条还没确认的设定。

        代价是删掉之后不能再重跑失败的块。所以返回的话里要说清。
        """
        row = self._session_row(session_id)
        pending = self._db.query_scalar(
            "SELECT COUNT(*) FROM setting_import_chunks "
            "WHERE session_id = ? AND status IN ('pending', 'failed')",
            (session_id,),
        )
        # 切块表有 ON DELETE CASCADE，删会话一起走。
        self._db.execute(
            "DELETE FROM setting_import_sessions WHERE session_id = ?", (session_id,)
        )
        tail = (
            f"还有 {int(pending or 0)} 块没跑完，删掉之后不能再重跑它们"
            "（要重新导入一次这份文件）。"
            if pending else ""
        )
        return (
            f"已删除导入记录「{row['title']}」。"
            "已经抽出来的提案都还在设定库的待确认列表里，没有被删。" + tail
        )

    # ---------- 读 ----------

    def get_session(self, session_id: str) -> SettingImportSessionView:
        row = self._session_row(session_id)
        chunks = [
            self._row_to_chunk_view(item)
            for item in self._db.query_all(
                "SELECT * FROM setting_import_chunks WHERE session_id = ? ORDER BY seq",
                (session_id,),
            )
        ]
        created_total = sum(c.created_count for c in chunks)
        skipped_total = sum(c.skipped_count for c in chunks)
        pending = sum(
            1 for c in chunks if c.status is SettingImportChunkStatus.PENDING
        )
        failed = sum(1 for c in chunks if c.status is SettingImportChunkStatus.FAILED)
        status = SettingImportStatus(row["status"])

        return SettingImportSessionView(
            session_id=row["session_id"],
            project_id=row["project_id"],
            title=row["title"],
            source_format=row["source_format"],
            char_count=row["char_count"],
            target_asset_type=(
                AssetType(row["target_asset_type"]) if row["target_asset_type"] else None
            ),
            status=status,
            target_chars=row["target_chars"],
            hard_chars=row["hard_chars"],
            chunks=chunks,
            created_total=created_total,
            skipped_total=skipped_total,
            pending_count=pending,
            failed_count=failed,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            message=_session_message(
                len(chunks), pending, failed, created_total, skipped_total, status
            ),
        )

    def list_sessions(self, project_id: str) -> list[SettingImportSummary]:
        rows = self._db.query_all(
            """
            SELECT s.*,
                   (SELECT COUNT(*) FROM setting_import_chunks c
                     WHERE c.session_id = s.session_id) AS chunk_count,
                   (SELECT COUNT(*) FROM setting_import_chunks c
                     WHERE c.session_id = s.session_id AND c.status = 'pending')
                     AS pending_count,
                   (SELECT COALESCE(SUM(c.created_count), 0) FROM setting_import_chunks c
                     WHERE c.session_id = s.session_id) AS created_total
              FROM setting_import_sessions AS s
             WHERE s.project_id = ?
             ORDER BY s.created_at DESC
            """,
            (project_id,),
        )
        return [
            SettingImportSummary(
                session_id=row["session_id"],
                title=row["title"],
                source_format=row["source_format"],
                char_count=row["char_count"],
                status=SettingImportStatus(row["status"]),
                chunk_count=int(row["chunk_count"]),
                pending_count=int(row["pending_count"]),
                created_total=int(row["created_total"]),
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
            for row in rows
        ]

    def chunk_source(self, session_id: str, chunk_id: str) -> str:
        """取一块的原文。给「这块抽错了，我看看它到底写了什么」用。"""
        session = self._session_row(session_id)
        chunk = self._chunk_row(chunk_id, session_id)
        if chunk is None:
            raise SessionNotFoundError(
                "这一块不存在，或者不属于这次导入。可能是导入记录已经被删了。"
            )
        return session["source_text"][chunk["start_offset"]:chunk["end_offset"]]

    # ---------- 内部 ----------

    def _require_project(self, project_id: str) -> None:
        exists = self._db.query_scalar(
            "SELECT 1 FROM projects WHERE project_id = ?", (project_id,)
        )
        if not exists:
            raise SettingImportError(
                f"项目 {project_id} 不存在。设定属于某一部小说，"
                "导入前要先在顶栏选好项目。"
            )

    def _session_row(self, session_id: str) -> Any:
        row = self._db.query_one(
            "SELECT * FROM setting_import_sessions WHERE session_id = ?", (session_id,)
        )
        if row is None:
            raise SessionNotFoundError(
                "这次导入的记录不存在，可能已经被删掉了。"
                "已经抽出来的提案不受影响，仍在设定库的待确认列表里。"
            )
        return row

    def _chunk_row(self, chunk_id: str, session_id: str) -> Any:
        return self._db.query_one(
            "SELECT * FROM setting_import_chunks WHERE chunk_id = ? AND session_id = ?",
            (chunk_id, session_id),
        )

    def _next_pending(self, session_id: str) -> Any:
        return self._db.query_one(
            "SELECT * FROM setting_import_chunks "
            "WHERE session_id = ? AND status = 'pending' ORDER BY seq LIMIT 1",
            (session_id,),
        )

    def _mark_chunk(
        self,
        chunk_id: str,
        *,
        status: SettingImportChunkStatus,
        error: str | None,
        created_count: int = 0,
        skipped_count: int = 0,
        open_questions: list[str] | None = None,
        created_asset_ids: list[str] | None = None,
    ) -> None:
        self._db.execute(
            """
            UPDATE setting_import_chunks
               SET status = ?, error = ?, created_count = ?, skipped_count = ?,
                   open_questions = ?, created_asset_ids = ?, updated_at = ?
             WHERE chunk_id = ?
            """,
            (
                status.value, error, created_count, skipped_count,
                json.dumps(open_questions or [], ensure_ascii=False),
                json.dumps(created_asset_ids or [], ensure_ascii=False),
                utcnow_iso(), chunk_id,
            ),
        )

    def _touch_session(self, session_id: str) -> None:
        """更新会话状态：还有 pending 就 running，没有就 done。

        `cancelled` 不被覆盖：用户明确停过，即使后来手点了某一块，
        也不该悄悄回到 running —— 那会让「我停了」这个动作看起来没生效。
        """
        pending = self._db.query_scalar(
            "SELECT COUNT(*) FROM setting_import_chunks "
            "WHERE session_id = ? AND status = 'pending'",
            (session_id,),
        )
        self._db.execute(
            """
            UPDATE setting_import_sessions
               SET status = CASE WHEN status = 'cancelled' THEN 'cancelled'
                                 WHEN ? > 0 THEN 'running' ELSE 'done' END,
                   updated_at = ?
             WHERE session_id = ?
            """,
            (int(pending or 0), utcnow_iso(), session_id),
        )

    def _counts(self, session_id: str) -> dict[str, Any]:
        row = self._db.query_one(
            """
            SELECT
              (SELECT COUNT(*) FROM setting_import_chunks
                WHERE session_id = ? AND status = 'pending') AS pending,
              (SELECT status FROM setting_import_sessions
                WHERE session_id = ?) AS status
            """,
            (session_id, session_id),
        )
        return {
            "pending": int(row["pending"]) if row else 0,
            "status": SettingImportStatus(row["status"]) if row else SettingImportStatus.DONE,
        }

    def _chunk_view(self, chunk_id: str) -> SettingImportChunkView:
        row = self._db.query_one(
            "SELECT * FROM setting_import_chunks WHERE chunk_id = ?", (chunk_id,)
        )
        if row is None:
            return _empty_chunk_view()
        return self._row_to_chunk_view(row)

    @staticmethod
    def _row_to_chunk_view(row: Any) -> SettingImportChunkView:
        return SettingImportChunkView(
            chunk_id=row["chunk_id"],
            seq=int(row["seq"]),
            heading_path=_load_json_list(row["heading_path"]),
            char_count=int(row["char_count"]),
            was_force_split=bool(row["was_force_split"]),
            status=SettingImportChunkStatus(row["status"]),
            created_count=int(row["created_count"]),
            created_asset_ids=_load_json_list(row["created_asset_ids"]),
            skipped_count=int(row["skipped_count"]),
            error=row["error"],
            open_questions=_load_json_list(row["open_questions"]),
        )


# ---------- 模块级辅助 ----------


def _load_json_list(raw: Any) -> list[str]:
    """读 JSON 数组列。坏数据不让整页 500。

    库里的这两列由本模块自己写入，理论上永远是合法 JSON。兜底是因为
    用户可能拿 SQLite 工具直接改过库 —— 那时宁可少显示一条面包屑，
    也不要整个导入页打不开。
    """
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning("导入会话里有一列不是合法 JSON，已当成空列表：%r", raw)
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


def _chunk_label(title: str, seq: int, heading_path: list[str]) -> str:
    """写进资产变更历史的那句话里，用来指明这条设定出自哪里。

    带上文档名与块序号，而不只有面包屑：用户会分几次导入好几份文档，
    只写「01 人类」的话，几十章后回看分不清是哪一份文件里的那一节。
    """
    where = " › ".join(heading_path) if heading_path else "文档开头"
    return f"《{title}》第 {seq + 1} 块「{where}」"


def _empty_chunk_view() -> SettingImportChunkView:
    """没有块可跑时的占位。

    返回占位而不是让 `chunk` 变成 `None`：前端拿到的形状恒定，
    少一个空值分支。`seq = -1` 是这个占位的标记。
    """
    return SettingImportChunkView(chunk_id="", seq=-1, char_count=0)


def _chunk_message(
    seq: int, label: str, outcome: Any, empty: bool, pending: int
) -> str:
    """跑完一块给用户看的一句话。

    「等你确认」必须出现在有产出的时候：抽出来的是提案不是已生效的设定。
    少了这半句，用户会以为设定库已经更新，接着按它去写后续章节
    （最高原则 17 要防的正是这个）。
    """
    head = f"第 {seq + 1} 块（{label}）"
    tail = f"还剩 {pending} 块。" if pending else "全部块都跑完了。"
    if empty:
        return (
            f"{head}里没有可结构化的设定——这一块大概是索引、目录或写作说明。"
            f"不算失败，不用重跑。{tail}"
        )
    parts = []
    if outcome.created:
        parts.append(f"抽出 {len(outcome.created)} 条提案，已存成待确认，等你逐条拍板")
    if outcome.skipped:
        parts.append(f"另有 {len(outcome.skipped)} 条没能存下（下面列了原因与已抽到的字段）")
    return f"{head}：" + "；".join(parts) + f"。{tail}"


def _session_message(
    total: int,
    pending: int,
    failed: int,
    created: int,
    skipped: int,
    status: SettingImportStatus,
) -> str:
    """会话概览的一句话。

    刚建好还没跑时，这句话的主要任务是**报出要花多少次模型调用**——
    那是用户在点「开始」之前唯一需要知道的数字。
    """
    if status is SettingImportStatus.PLANNING:
        return (
            f"已切成 {total} 块，一块一次模型调用，所以这次导入大约要 {total} 次调用。"
            "抽出来的每一条都是待确认提案，要你逐条拍板才会成为正式设定。"
        )
    if status is SettingImportStatus.CANCELLED:
        return (
            f"这次导入已停止。已抽出 {created} 条提案（在设定库的待确认列表里），"
            f"还有 {pending} 块没跑。想继续的话点「继续导入」。"
        )
    parts = [f"{total} 块里已处理 {total - pending} 块，抽出 {created} 条待确认提案"]
    if skipped:
        parts.append(f"{skipped} 条没能存下")
    if failed:
        parts.append(f"{failed} 块抽取失败，可以只重跑它们")
    if pending:
        parts.append(f"还剩 {pending} 块")
    return "；".join(parts) + "。"


__all__ = [
    "MAX_SOURCE_CHARS",
    "SessionNotFoundError",
    "SettingImportError",
    "SettingImportService",
]
