"""提交后十项闭环与 vector_outbox 的可测试执行器（规格第 16 章）。

这不是 Canon 写入路径。章节正文、资产、TruthEvent、FactAssertion 的原子写入只由
`StateManager.commit_chapter()` 完成；本服务只消费提交后队列、写派生数据或提案。

执行由显式调用驱动（`run_once()` / `run_task()` / `run_pending()`），
不依赖常驻线程、sidecar、真实 Provider 或网络。桌面单机场景刻意不引入常驻
worker，理由见 docs/history/phase-9-report.md 的「postcommit 触发方式」一节。

## 结构化审计（迁移 012）

每次执行都往 `postcommit_task_audits` 追加一条记录：成功记结构化结果摘要与
实际写入项，失败记原因。审计与任务状态转换在同一次调用里完成，因此
「completed 却没有成功审计」或「failed 却没有原因」都不会出现。审计是执行
记录，不是事实源——删掉它不影响任何 Canon。
"""
from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import uuid4

from database.connection import Database
from database.postcommit_audit_store import PostcommitAuditStore, TaskAuditDraft
from database.postcommit_store import PostcommitStore
from database.repositories import BibleRepository
from database.repositories.summary_evidence import SummaryEvidenceRepository
from database.state_manager import StateManager, count_chinese_words, utcnow_iso
from utils.summary_evidence import (
    SummaryEvidenceError, compose_volume_memory, render_memory, text_hash, verify_evidence,
)
# 从 chunker 里取而不是各写一份：同一份文本走知识库那条路与走小说这条路，
# 必须算出同一个长度上限，否则「为什么这段被截了那段没被截」无从解释。
from services.knowledge_chunker import (
    DEFAULT_MAX_INPUT_TOKENS,
    _CHARS_PER_TOKEN,
    _TARGET_RATIO as _EMBEDDING_TARGET_RATIO,
)

logger = logging.getLogger("novel_os.postcommit_service")


class PostcommitExecutionError(RuntimeError):
    """单项后处理失败。被 worker 捕获并写入 task.last_error。"""


class VectorIndexAdapter(Protocol):
    """可删除可重建的派生索引端口，不暴露任何 Canon 写能力。"""

    def upsert(self, *, project_id: str, source_type: str, source_id: str, text: str) -> None: ...

    def delete(self, *, project_id: str, source_type: str, source_id: str) -> None: ...

    def drop_project(self, *, project_id: str) -> None: ...


#: 重建时一次 embedding 请求塞多少条。
#:
#: 两个上限同时管：条数与总字符数，哪个先到就切批。只限条数不够——
#: 章节摘要几百字，Lorebook 条目可能几千字，同样 32 条的 token 量差一个量级，
#: 而 embedding 接口按 token 限流。
VECTOR_BATCH_SIZE = 32
VECTOR_BATCH_CHARS = 20_000


class InMemoryVectorIndex:
    """本地测试 adapter；不联网、不依赖 Chroma。

    真正的 Chroma adapter 必须实现同一个端口，不能成为事实源。
    """

    def __init__(self) -> None:
        self.records: dict[tuple[str, str, str], str] = {}
        #: 每次批量写入的条数，按调用顺序。测试用它断言「真的批了」——
        #: 只验最终记录数的话，逐条写和批量写的结果一模一样。
        self.batch_sizes: list[int] = []

    def upsert(self, *, project_id: str, source_type: str, source_id: str, text: str) -> None:
        self.records[(project_id, source_type, source_id)] = text

    def upsert_many(self, items: Sequence[Any]) -> None:
        self.batch_sizes.append(len(items))
        for item in items:
            self.upsert(
                project_id=item.project_id,
                source_type=item.source_type,
                source_id=item.source_id,
                text=item.text,
            )

    def delete(self, *, project_id: str, source_type: str, source_id: str) -> None:
        self.records.pop((project_id, source_type, source_id), None)

    def drop_project(self, *, project_id: str) -> None:
        for key in [key for key in self.records if key[0] == project_id]:
            del self.records[key]


#: handler 从 task 字典里取审计草稿用的键。带下划线前缀表示它不是数据库列。
_AUDIT_KEY = "_audit_draft"

#: 章节摘要（规格第 16 章第 1 项）。返回 `ChapterSummary` 形状的字典，
#: 必须有非空的展示 summary 与可逐字核对的 evidence。未注入时任务失败且可重试，
#: 原因见 `_handle_summary`。
ChapterSummarizer = Callable[[dict[str, Any]], dict[str, Any]]
MemoryPatchExtractor = Callable[[dict[str, Any]], dict[str, Any]]
#: 近纲滚动更新（规格第 16 章第 9 项）。返回值只作审计，提案由实现方
#: 经既有 OutlineDirector 提案流程落库，绝不直接写大纲 Canon。
NearTermOutlineUpdater = Callable[[dict[str, Any]], dict[str, Any]]
TaskHandler = Callable[[dict[str, Any]], None]


@dataclass(frozen=True)
class PostcommitRunResult:
    task_id: str
    task_type: str
    status: str
    error: str | None = None
    #: 本次执行写出的审计 id。任务未被抢到（无实际执行）时为 None。
    audit_id: str | None = None
    #: 本次执行是该任务的第几次尝试，与 attempt_count 同源。
    attempt_no: int | None = None


@dataclass(frozen=True)
class PostcommitBatchResult:
    """一次受控前台批量执行的结果（规格第 16 章「失败项可手动重跑」）。

    `pending_remaining` 让调用方与界面能明确知道「还有多少没做完」，
    不会出现「界面上看不到 pending 却以为闭环已完成」。
    """

    executed: tuple[PostcommitRunResult, ...]
    completed: int
    failed: int
    pending_remaining: int
    limit: int
    message: str


#: 一次前台批量执行的任务数上限。刻意有界：无界执行会在大量积压时把一次
#: 请求变成不可取消的长任务，而规格第 16 章要求后处理可在面板上逐项观察。
MAX_BATCH_LIMIT = 50


class PostcommitService:
    """按 `StateManager.POSTCOMMIT_TASK_TYPES` 顺序执行后处理。"""

    def __init__(
        self,
        db: Database,
        *,
        store: PostcommitStore | None = None,
        audit_store: PostcommitAuditStore | None = None,
        vector_index: VectorIndexAdapter | None = None,
        summarizer: ChapterSummarizer | None = None,
        memory_patch_extractor: MemoryPatchExtractor | None = None,
        near_term_outline_updater: NearTermOutlineUpdater | None = None,
        handlers: dict[str, TaskHandler] | None = None,
    ) -> None:
        self._db = db
        self._store = store or PostcommitStore(db)
        self._audits = audit_store or PostcommitAuditStore(db)
        self._vector_index = vector_index or InMemoryVectorIndex()
        self._summarizer = summarizer
        self._memory_patch_extractor = memory_patch_extractor
        self._near_term_outline_updater = near_term_outline_updater
        self._handlers: dict[str, TaskHandler] = {
            "summary": self._handle_summary,
            "memory_patch": self._handle_memory_patch,
            "foreshadow_status": self._handle_foreshadow_status,
            "narrative_line_status": self._handle_narrative_line_status,
            "truth_events": self._handle_truth_events,
            "pacing_data": self._handle_pacing_data,
            "vector_outbox": self._handle_vector_outbox,
            "health_report": self._handle_health_report,
            "near_term_outline": self._handle_near_term_outline,
            "author_preference": self._handle_author_preference,
        }
        if handlers:
            unknown = set(handlers) - set(StateManager.POSTCOMMIT_TASK_TYPES)
            if unknown:
                raise ValueError(f"未知的提交后任务类型：{'、'.join(sorted(unknown))}")
            self._handlers.update(handlers)

    def run_once(self, *, limit: int = 100) -> list[PostcommitRunResult]:
        """按规格顺序尝试所有 pending/failed 项，一项失败不阻断后续项。"""
        results: list[PostcommitRunResult] = []
        for task in self._runnable_tasks()[:limit]:
            results.append(self.run_task(task["task_id"]))
        return results

    def _runnable_tasks(
        self, *, chapter_id: str | None = None, project_id: str | None = None
    ) -> list[dict[str, Any]]:
        """待执行任务，按规格第 16 章的 10 项顺序排列。"""
        order = {kind: idx for idx, kind in enumerate(StateManager.POSTCOMMIT_TASK_TYPES)}
        tasks = [
            task
            for task in self._store.list_tasks(chapter_id=chapter_id, project_id=project_id)
            if task["status"] in ("pending", "failed")
        ]
        tasks.sort(
            key=lambda task: (order[task["task_type"]], task["created_at"], task["task_id"])
        )
        return tasks

    # ---------- 显式触发入口（规格第 16 章，方案 A + B） ----------

    def pending_count(
        self, *, chapter_id: str | None = None, project_id: str | None = None
    ) -> int:
        """还有多少项后处理没有成功完成。

        `pending` 与 `failed` 都算未完成：失败项仍需处理，把它算成「已完成」
        就成了「界面上看不到 pending 却以为闭环已完成」。
        """
        return len(self._runnable_tasks(chapter_id=chapter_id, project_id=project_id))

    def run_pending(
        self,
        *,
        chapter_id: str | None = None,
        project_id: str | None = None,
        limit: int = 10,
    ) -> PostcommitBatchResult:
        """受控的前台批量执行入口（方案 B）。

        四条纪律：
        - **有上限。** `limit` 被夹进 1..`MAX_BATCH_LIMIT`，不做无界执行。
        - **单项失败隔离。** 每项走 `run_task()`，异常在那一层被吞进该任务的
          failed 状态，后续项照常执行。
        - **不起后台线程或进程。** 本方法在调用者线程内同步跑完就返回。
        - **结果可查询。** 返回逐项结果、成功/失败计数与剩余未完成数，
          且每项都在 `postcommit_task_audits` 留下审计。

        可重复调用且幂等：已 completed 的项不在待执行集合里，不会被重跑；
        各 handler 自身也幂等（摘要与指标覆盖写、MemoryPatch 指纹去重）。
        """
        bounded = min(max(int(limit), 1), MAX_BATCH_LIMIT)
        candidates = self._runnable_tasks(chapter_id=chapter_id, project_id=project_id)
        executed = [self.run_task(task["task_id"]) for task in candidates[:bounded]]
        completed = sum(1 for item in executed if item.status == "completed")
        failed = sum(1 for item in executed if item.status == "failed")
        remaining = self.pending_count(chapter_id=chapter_id, project_id=project_id)
        return PostcommitBatchResult(
            executed=tuple(executed),
            completed=completed,
            failed=failed,
            pending_remaining=remaining,
            limit=bounded,
            message=self._batch_message(len(executed), completed, failed, remaining, bounded),
        )

    @staticmethod
    def _batch_message(
        attempted: int, completed: int, failed: int, remaining: int, limit: int
    ) -> str:
        """中文结果说明。空结果必须与「功能没做」可区分（规格 23.1）。"""
        if attempted == 0:
            return (
                "没有待执行的提交后闭环任务。任务在章节提交时入队，"
                "未提交的章节不会有记录。"
            )
        parts = [f"本次执行 {attempted} 项（上限 {limit}）：成功 {completed} 项"]
        if failed:
            parts.append(f"失败 {failed} 项，可在任务面板逐项重试")
        if remaining:
            parts.append(f"仍有 {remaining} 项未完成，可再次触发执行")
        else:
            parts.append("已无未完成任务")
        return "，".join(parts) + "。"

    def run_task_of_type(
        self, *, chapter_id: str, task_type: str
    ) -> PostcommitRunResult | None:
        """执行某一章的某一类后处理任务；没有这类待执行任务时返回 `None`。

        给「用户在对话里点确认，要求现在就提取本章事实变更」这类定点触发用
        （规格 4.3 的 `extract_memory_patch`）。不能用 `run_pending`：那会把这
        一章排在前面的其它九类任务一并跑掉，而用户批准的只是其中一件事——
        多做的那几件同样会改数据，属于超出批准范围（规格 4.3、4.4）。

        返回 `None` 与「执行失败」是两件不同的事，调用方要能区分：前者意味着
        这一章根本没有这类待执行任务（多半是章节还没提交，任务在提交时才入队），
        后者意味着任务跑了但没成。混成一个返回值会让「没做」被报成「做成了」。
        """
        if task_type not in StateManager.POSTCOMMIT_TASK_TYPES:
            raise ValueError(f"未知的提交后任务类型：{task_type}")
        for task in self._runnable_tasks(chapter_id=chapter_id):
            if task["task_type"] == task_type:
                return self.run_task(task["task_id"])
        return None

    def run_task(self, task_id: str) -> PostcommitRunResult:
        """执行一项任务；异常只落本任务的失败状态，不触碰已提交章节。

        审计与状态转换成对发生：成功走 `complete()` + success 审计，
        失败走 `fail()` + failed 审计（带原因）。`attempt_no` 取
        `claim()` 递增后的 `attempt_count`，所以 retry 之后写出的是一条
        attempt_no 更大的新审计，两次执行可区分而不是互相覆盖。
        """
        if not self._store.claim(task_id):
            current = self._store.get(task_id)
            return PostcommitRunResult(
                task_id=task_id,
                task_type=current["task_type"],
                status=current["status"],
                error="任务未被抢到，可能正在被另一个执行器处理。",
            )
        task = self._store.get(task_id)
        attempt_no = int(task["attempt_count"] or 1)
        handler = self._handlers[task["task_type"]]
        draft = TaskAuditDraft()
        # handler 通过 task 字典上的这个键把结构化结果交回来。用字典传递而不是
        # 改 handler 返回类型：既有注入 handler 的契约是返回 None，改签名会
        # 让外部注入的 handler 全部失效。
        task[_AUDIT_KEY] = draft
        try:
            handler(task)
        except Exception as exc:  # noqa: BLE001 - 必须独立容错
            message = str(exc) or exc.__class__.__name__
            logger.warning("提交后任务 %s(%s) 失败：%s", task_id, task["task_type"], message)
            audit_id = self._transition_with_audit(
                task,
                draft,
                target="failed",
                attempt_no=attempt_no,
                error=message,
            )
            return PostcommitRunResult(
                task_id, task["task_type"], "failed", message,
                audit_id=audit_id, attempt_no=attempt_no,
            )
        audit_id = self._transition_with_audit(
            task,
            draft,
            target="completed",
            attempt_no=attempt_no,
            error=None,
        )
        return PostcommitRunResult(
            task_id, task["task_type"], "completed",
            audit_id=audit_id, attempt_no=attempt_no,
        )

    def _transition_with_audit(
        self,
        task: dict[str, Any],
        draft: TaskAuditDraft,
        *,
        target: str,
        attempt_no: int,
        error: str | None,
    ) -> str:
        """在同一事务内推进任务状态并追加对应审计。

        `Database.transaction()` 可重入，所以 `PostcommitStore.complete/fail()` 与
        `PostcommitAuditStore.record()` 各自的事务上下文复用这里的最外层事务。
        任一步失败都会让两步一起回滚：不可能出现 `completed` 没有成功审计，
        也不可能出现 `failed` 却没有失败原因。
        """
        with self._db.transaction():
            if target == "completed":
                self._store.complete(task["task_id"])
                outcome = "success"
            elif target == "failed":
                assert error is not None
                self._store.fail(task["task_id"], error)
                outcome = "failed"
            else:
                raise ValueError(f"未知的任务目标状态：{target}。")
            return self._audits.record(
                task_id=task["task_id"],
                task_type=task["task_type"],
                project_id=task["project_id"],
                chapter_id=task["chapter_id"],
                outcome=outcome,
                attempt_no=attempt_no,
                draft=draft,
                error_message=error,
            )

    def list_audits(self, **filters: Any) -> list[dict[str, Any]]:
        """查询执行审计。审计可查询是它存在的理由（不能只在日志里）。"""
        return self._audits.list_audits(**filters)

    # ---------- 10 个 handler（顺序以 StateManager 常量为准） ----------

    def _chapter(self, task: dict[str, Any]) -> dict[str, Any]:
        row = self._db.query_one(
            "SELECT * FROM chapters WHERE chapter_id = ?", (task["chapter_id"],)
        )
        if row is None:
            raise PostcommitExecutionError("关联章节不存在，无法执行提交后任务。")
        return dict(row)

    def _handle_summary(self, task: dict[str, Any]) -> None:
        """1. 由摘要 Agent 生成章节摘要，并刷新卷摘要/滚动摘要的最小投影。

        ## 为什么这一项必须走模型

        `chapters.summary` 有消费端：`ContextBuilder` 第 9b 档把它渲染成
        「### 第 N 章 标题（摘要）」直接喂给后续章节（context_builder.py:623）。

        这一项原先写的是**正文前 500 字**（`deterministic_truncation`），于是模型
        读到的每一条「第 N 章摘要」其实都是那一章的开头——它永远不知道任何一章
        是怎么收尾的。写到几十章之后表现为「设定莫名其妙变了」，而真正的原因在
        这里。审计里那句 `is_model_generated=False` 拦不住它：审计行不进 prompt。

        ## 未注入摘要器时失败，不写节选顶替

        与第 2、9 项一致。曾经考虑过「写一段带『这只是开头节选』前缀的文本」，
        但那比缺失更坏：`ContextBuilder` 对**缺失**的摘要有专门处理——记一条
        `excluded_reason="no_data"` 进 manifest，用户看得见自己的记忆链上有个洞
        （`test_context_rolling_summary.py` 钉住这条）。而节选会被当成有内容注入，
        那个洞就此不可见了。
        """
        chapter = self._chapter(task)
        text = chapter["content"] or ""
        compact = " ".join(text.split())
        if not compact:
            raise PostcommitExecutionError("正文为空，无法生成章节摘要。")
        if self._summarizer is None:
            raise PostcommitExecutionError(
                "章节摘要需要摘要 Agent，当前未配置摘要器。"
                "任务保留为 failed，为 extraction_structured 槽位绑定模型后可重试。"
            )
        summary, evidence = self._require_model_summary(chapter)
        memory = render_memory(evidence)
        provenance: dict[str, Any] = {
            "computed_by": "summarizer_agent",
            "is_model_generated": True,
            "memory_verification": "exact_source_paragraphs",
            "source_content_hash": text_hash(text),
            "summary_hash": text_hash(summary),
            "evidence_count": len(evidence),
            "memory_chars": len(memory),
        }

        # 卷摘要用已提交章节摘要的滚动拼接，不另造一份事实表。
        # 本章摘要还没落库，因此先算出「加上本章之后」的结果再一起写。
        previous = SummaryEvidenceRepository(self._db).list_volume(chapter["volume_id"])
        labelled = [
            (int(row["chapter_number"]), row["memory"].text)
            for row in previous
            if row["chapter_id"] != chapter["chapter_id"] and row["memory"].text
        ]
        labelled.append((int(chapter["chapter_number"]), memory))
        volume_summary = compose_volume_memory(labelled)

        # 章节表属于 Canon 记录，写入必须经 State Manager（最高原则 11）。
        StateManager(self._db).save_chapter_summary(
            chapter["chapter_id"], summary, volume_summary=volume_summary,
            evidence=evidence, source_content_hash=text_hash(text),
        )
        # 审计只记事实与长度，不复制正文（规格 19.3 不记录完整正文）。
        self._record_task_note(
            task,
            {
                **provenance,
                "chapter_summary_chars": len(summary),
                "volume_summary_chars": len(volume_summary),
                #: 卷里有几章有摘要，与卷摘要**实际保留**了几章。两者不等
                #: 说明前面的章节被裁掉了，用户在审计里看得见裁了多少。
                "volume_chapters_with_summary": len(labelled),
                "volume_summary_chapter_count": volume_summary.count("【第"),
                "source_chars": len(compact),
            },
            written={
                "chapters.summary": {
                    "chapter_id": chapter["chapter_id"],
                    "chars": len(summary),
                    "via": "StateManager.save_chapter_summary",
                },
                "volumes.summary": {
                    "volume_id": chapter["volume_id"],
                    "chars": len(volume_summary),
                    "via": "StateManager.save_chapter_summary",
                },
            },
        )

    #: 卷摘要的字数上限。它进 ContextBuilder 第 9a 档（之前各卷的卷摘要），
    #: 是最先被裁的一层，所以这里先自己收敛，别把预算问题推给下游。
    VOLUME_SUMMARY_BUDGET = 4000

    @classmethod
    def _compose_volume_summary(cls, labelled: list[tuple[int, str]]) -> str:
        """把各章摘要拼成卷摘要，**按章边界**裁，每段标章号。

        ## 为什么不能直接尾切

        原先这里是 `"\\n".join(parts)[-4000:]`。两个问题，都不报错：

        1. **切口落在某一章摘要中间**，于是卷摘要的第一行是个残句。模型读到的
           是一段没有开头的叙述，却没有任何迹象表明它是残的。
        2. **各段没有章号**，拼起来是一堵散文。模型分不出哪句属于哪一章，也就
           无法把「谁在哪里」定位到时间线上——而这正是卷摘要唯一的用处。

        所以改成：每段带 `【第 N 章】` 前缀，超预算时**整章整章地从最早处丢**。
        丢掉哪些是可见的——第 9a 档的渲染文案已经写明「可能只保留了靠后部分」
        （`context_builder._render_volume_summary`），章号前缀让它变得可核对。

        ## 单章摘要本身就超预算时才硬切

        这时保留最后一章、切掉它的开头，并加 `…（前略）` 标出来。宁可标出来也
        不能静默：一段不知道自己是残的文本，会被当成完整前情使用。
        """
        parts = [f"【第 {number} 章】{text.strip()}" for number, text in labelled]
        # 从最新一章往前收，收满即止——越近的章节对续写越要紧。
        kept: list[str] = []
        used = 0
        for part in reversed(parts):
            extra = len(part) + (1 if kept else 0)
            if used + extra > cls.VOLUME_SUMMARY_BUDGET:
                break
            kept.append(part)
            used += extra
        if kept:
            return "\n".join(reversed(kept))
        # 一章都放不下：只可能是最后一章的摘要本身超了预算。
        tail = parts[-1][-cls.VOLUME_SUMMARY_BUDGET :] if parts else ""
        return f"…（前略）{tail}" if tail else ""

    def _require_model_summary(self, chapter: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
        """同次取得展示摘要及原文证据；不因自由摘要附带引文就认定其内容为事实。"""
        raw = self._summarizer(chapter) if self._summarizer is not None else {}
        if not isinstance(raw, dict):
            raise PostcommitExecutionError("摘要器返回的不是对象。")
        summary = str(raw.get("summary") or "").strip()
        if not summary:
            raise PostcommitExecutionError(
                "摘要器没有给出摘要内容。任务保留为 failed，可以重试。"
            )
        try:
            evidence = verify_evidence(str(chapter.get("content") or ""), raw.get("evidence"))
        except SummaryEvidenceError as error:
            raise PostcommitExecutionError(str(error)) from error
        return summary, evidence

    def _handle_memory_patch(self, task: dict[str, Any]) -> None:
        """2. 提取候选 MemoryPatch，绝不直接写 Canon。"""
        chapter = self._chapter(task)
        if self._memory_patch_extractor is None:
            raise PostcommitExecutionError(
                "MemoryPatch 提取器未配置；任务已保留为 failed，可在配置本地提取器后重试。"
            )
        raw = self._memory_patch_extractor(chapter)
        patch = self._validate_memory_patch(raw, chapter)
        # 空 patch 仍记一条候选：它是「已检查，无变更」的审计记录，
        # 并非假装找到了事实；服务端不会把它投影成可确认行。
        fingerprint = hashlib.sha256(
            json.dumps(patch, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        exists = self._db.query_scalar(
            "SELECT 1 FROM memory_patches WHERE chapter_id = ? AND adds = ? AND updates = ? AND removes = ? AND conflicts = ?",
            (
                chapter["chapter_id"],
                json.dumps(patch["adds"], ensure_ascii=False, sort_keys=True),
                json.dumps(patch["updates"], ensure_ascii=False, sort_keys=True),
                json.dumps(patch["removes"], ensure_ascii=False, sort_keys=True),
                json.dumps(patch["conflicts"], ensure_ascii=False, sort_keys=True),
            ),
        )
        counts = {key: len(patch[key]) for key in ("adds", "updates", "removes", "conflicts")}
        if exists:
            self._record_task_note(
                task,
                {
                    "extractor": "injected",
                    "deduplicated": True,
                    "fingerprint": fingerprint[:12],
                    **counts,
                },
                written={},
            )
            return
        patch_id = uuid4().hex
        with self._db.transaction():
            self._db.execute(
                """
                INSERT INTO memory_patches
                    (patch_id, job_id, chapter_id, adds, updates, removes, conflicts,
                     requires_user_confirm, applied, created_at)
                VALUES (?, NULL, ?, ?, ?, ?, ?, 1, 0, ?)
                """,
                (
                    patch_id,
                    chapter["chapter_id"],
                    json.dumps(patch["adds"], ensure_ascii=False, sort_keys=True),
                    json.dumps(patch["updates"], ensure_ascii=False, sort_keys=True),
                    json.dumps(patch["removes"], ensure_ascii=False, sort_keys=True),
                    json.dumps(patch["conflicts"], ensure_ascii=False, sort_keys=True),
                    utcnow_iso(),
                ),
            )
        self._record_task_note(
            task,
            {
                "extractor": "injected",
                "deduplicated": False,
                "fingerprint": fingerprint[:12],
                "requires_user_confirm": True,
                "applied": False,
                **counts,
            },
            written={
                "memory_patches": {
                    "patch_id": patch_id,
                    "layer": "candidate_proposal",
                    "updates": counts["updates"],
                }
            },
        )
        logger.info("MemoryPatch 候选已提取：chapter=%s fingerprint=%s", chapter["chapter_id"], fingerprint[:12])

    @staticmethod
    def _validate_memory_patch(raw: dict[str, Any], chapter: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
        if not isinstance(raw, dict):
            raise PostcommitExecutionError("MemoryPatch 提取器返回的不是对象。")
        normalized: dict[str, list[dict[str, Any]]] = {}
        for key in ("adds", "updates", "removes", "conflicts"):
            value = raw.get(key, [])
            if not isinstance(value, list):
                raise PostcommitExecutionError(f"MemoryPatch 的 {key} 必须是列表。")
            if not all(isinstance(item, dict) for item in value):
                raise PostcommitExecutionError(f"MemoryPatch 的 {key} 必须只含对象。")
            normalized[key] = value
        for update in normalized["updates"]:
            required = {"entity_id", "field", "old_value", "new_value"}
            missing = required - set(update)
            if missing:
                raise PostcommitExecutionError(
                    f"MemoryPatch 字段更新缺少：{'、'.join(sorted(missing))}。"
                )
        return normalized

    def _handle_foreshadow_status(self, task: dict[str, Any]) -> None:
        """3. 伏笔状态投影与到期提醒。

        现有 Canon 伏笔由 StateManager 管理；此任务只计算并记录提醒，
        不提升任何 candidate，也不改 Canon payload。
        """
        chapter = self._chapter(task)
        due = BibleRepository(self._db).list_due_foreshadows(
            chapter["project_id"],
            chapter_number=chapter["chapter_number"],
            lookahead=0,
        )
        self._record_task_note(
            task,
            {
                "due_foreshadows": [item.asset_id for item in due],
                "due_count": len(due),
                "promoted_candidates": 0,
            },
            written={},
        )

    def _handle_narrative_line_status(self, task: dict[str, Any]) -> None:
        """4. 重建既有叙事线投影。StateManager 是 Canon 容器写入口。"""
        chapter = self._chapter(task)
        rebuilt = StateManager(self._db).rebuild_narrative_line_projections(
            chapter["project_id"]
        )
        self._record_task_note(
            task,
            {"project_id": chapter["project_id"], "rebuilt_lines": len(rebuilt)},
            written={
                "narrative_lines": {
                    "line_asset_ids": list(rebuilt),
                    "via": "StateManager.rebuild_narrative_line_projections",
                }
            } if rebuilt else {},
        )

    def _handle_truth_events(self, task: dict[str, Any]) -> None:
        """5. TruthEvent/FactAssertion 已在 commit 原子事务中写入；此项只审计。"""
        chapter = self._chapter(task)
        counts = self._db.query_one(
            """
            SELECT
                (SELECT COUNT(*) FROM truth_events WHERE chapter_id = ? AND status = 'canon') AS events,
                (SELECT COUNT(*) FROM fact_assertions WHERE project_id = ? AND status = 'canon'
                   AND valid_from_chapter = ?) AS assertions
            """,
            (chapter["chapter_id"], chapter["project_id"], chapter["chapter_number"]),
        )
        self._record_task_note(
            task,
            {
                "events": counts["events"],
                "assertions": counts["assertions"],
                "written_by": "StateManager.commit_chapter",
                "audit_only": True,
            },
            written={},
        )

    def _handle_pacing_data(self, task: dict[str, Any]) -> None:
        """6. 写入确定性的字数/段落节奏指标。"""
        chapter = self._chapter(task)
        text = chapter["content"] or ""
        paragraphs = [part for part in text.splitlines() if part.strip()]
        word_count = count_chinese_words(text)
        payload = {
            "paragraph_count": len(paragraphs),
            "average_paragraph_length": (len(text) / len(paragraphs)) if paragraphs else 0,
            "computed_by": "phase9_deterministic",
        }
        with self._db.transaction():
            self._db.execute(
                """
                INSERT INTO chapter_metrics (chapter_id, word_count, scene_count, payload, computed_at)
                VALUES (?, ?, NULL, ?, ?)
                ON CONFLICT(chapter_id) DO UPDATE SET
                    word_count = excluded.word_count,
                    payload = excluded.payload,
                    computed_at = excluded.computed_at
                """,
                (
                    chapter["chapter_id"],
                    word_count,
                    json.dumps(payload, ensure_ascii=False, sort_keys=True),
                    utcnow_iso(),
                ),
            )
        self._record_task_note(
            task,
            {"word_count": word_count, **payload},
            written={
                "chapter_metrics": {
                    "chapter_id": chapter["chapter_id"],
                    "word_count": word_count,
                    "paragraph_count": len(paragraphs),
                }
            },
        )

    def _handle_vector_outbox(self, task: dict[str, Any]) -> None:
        """7. 消费本项目待索引的 vector_outbox；索引失败只影响 outbox，不影响 Canon。

        队列级去重发生在**入队**时（`PostcommitStore.enqueue_vector_op`），
        所以该章通常只有一条待消费意图。

        ## 为什么不只消费本章那一条

        原先这里按 `source_id == chapter_id` 过滤，只清该章自己的那条。那在
        「章节是唯一生产者」时是对的，但设定与 Lorebook 现在也会入队，而
        **它们没有任何别的消费者**：`rebuild_project_index()` 在生产代码里零
        调用者，也没有后台 drain 线程。结果是设定排进队之后一直躺在 pending，
        写入侧看着通了，检索侧永远命不中 —— 又一次「不报错的坏」。

        所以这里顺带把本项目积压的都清掉。章节提交是写作循环里必然发生的
        动作，挂在它上面不需要引入调度器。

        ## 本章那条与顺带清的那些，失败处理刻意不同

        本章的向量失败照旧抛出去，让这个任务显式失败 —— 那是本次提交的
        直接产物，用户该立刻知道。顺带清的那些只记进 outbox 不抛：一条几个月前
        的陈旧设定嵌入失败，不该把今天这次章节提交拖成失败状态。
        `consume_vector_op` 在抛之前已经 `fail_vector_op` 落了原因，
        status 停在 failed 可被重试，不会静默丢数据。
        """
        chapter = self._chapter(task)
        pending = self._store.list_vector_ops(project_id=chapter["project_id"])
        consumed: list[dict[str, str]] = []
        for op in pending:
            if op["status"] not in ("pending", "failed"):
                continue
            is_own = op["source_id"] == chapter["chapter_id"]
            if is_own:
                self.consume_vector_op(op["outbox_id"])
            else:
                try:
                    self.consume_vector_op(op["outbox_id"])
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "顺带索引 %s/%s 失败，已记进 outbox：%s",
                        op["source_type"], op["source_id"], exc,
                    )
                    continue
            consumed.append({"outbox_id": op["outbox_id"], "operation": op["operation"]})
        self._record_task_note(
            task,
            {"consumed_count": len(consumed), "consumed_ops": consumed},
            written={
                "vector_outbox": {
                    "completed_outbox_ids": [item["outbox_id"] for item in consumed]
                }
            } if consumed else {},
        )

    def _handle_health_report(self, task: dict[str, Any]) -> None:
        """8. 写确定性健康快照到执行审计，不伪装模型评估。

        规格第 16 章第 8 项是「更新故事健康报告」。现有 schema 没有独立的健康
        报告载体（迁移 001-012 里没有这张表，本轮也不为它新增），因此这一项
        产出的是**确定性快照审计**：未处理冲突数、blocker 数、已提交章节数、
        当前有效事实断言数。审计里 `is_model_generated=False` 明确标注它不是
        模型评估——绝不把确定性计数写成 Agent 的健康诊断。
        """
        chapter = self._chapter(task)
        project_id = chapter["project_id"]
        row = self._db.query_one(
            """
            SELECT
                (SELECT COUNT(*) FROM active_fact_conflicts
                   WHERE project_id = ? AND resolution = 'open') AS open_conflicts,
                (SELECT COUNT(*) FROM active_fact_conflicts
                   WHERE project_id = ? AND resolution = 'open'
                     AND severity = 'blocker') AS open_blockers,
                (SELECT COUNT(*) FROM chapters
                   WHERE project_id = ? AND status = 'committed') AS committed_chapters,
                (SELECT COUNT(*) FROM fact_assertions
                   WHERE project_id = ? AND status = 'canon'
                     AND valid_to_chapter IS NULL) AS active_assertions
            """,
            (project_id, project_id, project_id, project_id),
        )
        snapshot = dict(row) if row is not None else {}
        self._record_task_note(
            task,
            {
                "chapter_number": chapter["chapter_number"],
                "computed_by": "phase9_deterministic",
                "is_model_generated": False,
                **{key: int(value or 0) for key, value in snapshot.items()},
            },
            # 第 8 项不落任何业务表：没有健康报告载体，也不该借用别的表。
            written={},
        )

    def _handle_near_term_outline(self, task: dict[str, Any]) -> None:
        """9. 由大纲导演 Agent 滚动更新近纲。

        这一项按规格明文需要大纲导演 Agent，不能用确定性代码假装完成
        （规格 7.5：确定性任务才用普通代码）。因此未注入更新器时
        必须失败并可重试，而不是写一条「已处理」的假审计。

        更新器内部走既有 OutlineDirectorService 的提案流程：
        产出 OutlinePatch 提案交用户确认，绝不自动改大纲 Canon
        （Phase 6 完成标准第 3 条）。
        """
        chapter = self._chapter(task)
        if self._near_term_outline_updater is None:
            raise PostcommitExecutionError(
                "近纲滚动更新需要大纲导演 Agent，当前未配置更新器。"
                "任务保留为 failed，配置模型槽位后可重试。"
            )
        result = self._near_term_outline_updater(chapter)
        if not isinstance(result, dict):
            raise PostcommitExecutionError("近纲更新器返回的不是对象。")
        self._record_task_note(
            task,
            {"near_term_outline": result, "updater": "injected"},
            # 更新器负责走既有提案流程；本服务不声称自己写了大纲。
            written={},
        )

    def _handle_author_preference(self, task: dict[str, Any]) -> None:
        """10. 记录用户确认行为；不把它伪装成 Agent 偏好推断。

        规格第 16 章第 10 项是「更新 AuthorPreferenceProfile，记录用户这次改了
        什么」。现有 schema 没有 AuthorPreferenceProfile 载体，本轮也不为它新增
        业务表，因此这一项产出的是**用户裁决行为的确定性计数审计**：本章接受了
        多少条 Canon 变更、拒绝了多少条、正文相对草稿被改了多少字。
        审计里 `is_inferred_preference=False` 明确标注它不是模型推断出的偏好。
        """
        chapter = self._chapter(task)
        chapter_id = chapter["chapter_id"]
        row = self._db.query_one(
            """
            SELECT
                (SELECT COUNT(*) FROM canon_change_decisions
                   WHERE chapter_id = ? AND decision = 'applied') AS applied_changes,
                (SELECT COUNT(*) FROM canon_change_decisions
                   WHERE chapter_id = ? AND decision = 'rejected') AS rejected_changes,
                (SELECT COUNT(*) FROM chapter_versions
                   WHERE chapter_id = ?) AS version_count,
                (SELECT COUNT(*) FROM revision_patches
                   WHERE chapter_id = ? AND user_decision IN ('accepted','partial'))
                   AS accepted_revision_patches
            """,
            (chapter_id, chapter_id, chapter_id, chapter_id),
        )
        snapshot = {key: int(value or 0) for key, value in dict(row or {}).items()}
        self._record_task_note(
            task,
            {
                "chapter_number": chapter["chapter_number"],
                "computed_by": "phase9_deterministic",
                "is_inferred_preference": False,
                "final_word_count": count_chinese_words(chapter["content"] or ""),
                **snapshot,
            },
            # 第 10 项不落任何业务表：没有 AuthorPreferenceProfile 载体。
            written={},
        )

    # ---------- vector outbox ----------

    def consume_vector_op(self, outbox_id: str) -> None:
        if not self._store.claim_vector_op(outbox_id):
            return
        rows = self._db.query_all(
            "SELECT * FROM vector_outbox WHERE outbox_id = ?", (outbox_id,)
        )
        if not rows:
            return
        op = dict(rows[0])
        try:
            if op["operation"] == "delete":
                self._vector_index.delete(
                    project_id=op["project_id"], source_type=op["source_type"], source_id=op["source_id"]
                )
            else:
                text = self._vector_source_text(op)
                if op["source_type"] == "summary" and not text:
                    self._vector_index.delete(
                        project_id=op["project_id"], source_type="summary", source_id=op["source_id"]
                    )
                else:
                    self._vector_index.upsert(
                        project_id=op["project_id"],
                        source_type=op["source_type"],
                        source_id=op["source_id"],
                        text=text,
                    )
        except Exception as exc:  # noqa: BLE001
            self._store.fail_vector_op(outbox_id, str(exc))
            raise
        self._store.complete_vector_op(outbox_id)

    def _vector_source_text(self, op: dict[str, Any]) -> str:
        if op["source_type"] == "chapter":
            row = self._db.query_one(
                "SELECT content FROM chapters WHERE chapter_id = ?", (op["source_id"],)
            )
            if row is None:
                raise PostcommitExecutionError("向量索引来源章节不存在。")
            return self._bounded_for_embedding(str(row["content"] or ""))
        if op["source_type"] == "bible_asset":
            row = self._db.query_one(
                "SELECT name, summary, payload FROM active_bible_assets WHERE asset_id = ?",
                (op["source_id"],),
            )
            if row is None:
                raise PostcommitExecutionError("向量索引来源设定不存在。")
            return "\n".join(str(row[key] or "") for key in ("name", "summary", "payload"))
        if op["source_type"] == "lorebook":
            row = self._db.query_one(
                "SELECT title, content FROM lorebook_entries WHERE entry_id = ?",
                (op["source_id"],),
            )
            if row is None:
                raise PostcommitExecutionError("向量索引来源 Lorebook 不存在。")
            return f"{row['title']}\n{row['content']}"
        if op["source_type"] == "summary":
            # 旧索引即使仍命中，读取时也不能绕过证据核验。空文本会走删除路径。
            return SummaryEvidenceRepository(self._db).get(
                op["source_id"], project_id=op.get("project_id")
            ).text
        raise PostcommitExecutionError(f"未知向量来源类型：{op['source_type']}")

    def _bounded_for_embedding(self, text: str) -> str:
        """把整章正文截到 embedding 模型的输入上限之内。

        ## 为什么只有这一档需要

        另外三档（设定、Lorebook、摘要）天然是短文本，几百字量级。只有
        `chapter` 是整章正文——三千字是常态，导入的旧稿里上万字的章节很常见。
        知识库那条路早就有这道闸（`plan_chunks`，见 knowledge_chunker.py），
        小说这条路一直没有：全文原样交给 embedding 接口。

        后果分两种，都不好查：上限小的模型直接 413，一整章索引不进去，而
        UI 上只显示「重建失败 1 条」；上限够但是很长时，一整章压成**一个**
        向量，那个向量是全章语义的质心，检索时既不像开头也不像结尾。

        ## 为什么是截断而不是切块

        切块要让一个 `vector_outbox` 条目产出多个向量，而 outbox 的
        `(project_id, source_type, source_id)` 是向量 id 的唯一键——
        改成一对多要动 outbox 契约与全部四档的消费路径。

        而这一档的实际用途撑不起那个改动：写作上下文的语义检索**刻意不接**
        `chapter`（见 context_builder._render_semantic_hit 的结尾），远处章节
        走摘要那一档。它现在唯一的消费者是知识库检索测试页
        （`include_project_content=True`），那是排障用的，前段足够定位到章。

        真要让整章正文可被语义检索，正确做法是给它切块并按块存 id，
        那是另一件事，不该顺手塞进这里。

        ## 上限取不到时按保守默认

        与知识库同一套（`DEFAULT_MAX_INPUT_TOKENS`）：宁可多截一点，
        也不要让重建在真实模型上 413。
        """
        if not text:
            return text
        limit = self._embedding_input_limit()
        # 与 knowledge_chunker 同一个口径：那里的估算器按字符数保守估高，
        # 这里不能换一套，否则同一份文本两条路算出两个长度。
        target_chars = max(1, int(limit * _EMBEDDING_TARGET_RATIO * _CHARS_PER_TOKEN))
        if len(text) <= target_chars:
            return text
        # 保留开头而不是结尾：这一档的用途是「定位到是哪一章」，
        # 而章节开头通常有场景与人物的交代，比结尾更能指认本章。
        # （摘要那一档才是「这章讲了什么」的正解。）
        return text[:target_chars]

    def _embedding_input_limit(self) -> int:
        """已绑 embedding 模型声明的最大输入 token 数，取不到时给保守默认。

        从库里读而不是从注入的 index 上读：`VectorIndexAdapter` 端口没有
        「你的上限是多少」这一面，而给它加一面会让每个测试桩都要跟着实现。
        """
        window = self._db.query_scalar(
            """
            SELECT mc.context_window
              FROM capability_bindings cb
              JOIN model_configs mc ON mc.model_config_id = cb.model_config_id
             WHERE cb.capability_slot = 'embedding'
            """
        )
        return int(window) if window else DEFAULT_MAX_INPUT_TOKENS

    def delete_project_index(self, project_id: str) -> int:
        """删除派生索引并清掉未消费队列，Canon 不受影响。"""
        self._vector_index.drop_project(project_id=project_id)
        return self._store.drop_pending_ops(project_id)

    def rebuild_project_index(self, project_id: str) -> int:
        """从已提交正文与 Canon 资产重新排队（规格第 2 章）。"""
        sources: list[tuple[str, str]] = []
        for row in self._db.query_all(
            # 读基表而不是 active_chapters：这里只取已提交章节，而已提交章节
            # 进不了回收站（软删只收未提交章节，见 StateManager 那段说明），
            # 所以两者结果恒等。保持基表是因为有一条守卫按字面量钉住这句 SQL
            # ——它验的是「重建读 Canon 而不是读索引」，改表名会让它失效。
            "SELECT chapter_id FROM chapters WHERE project_id = ? AND status = 'committed'",
            (project_id,),
        ):
            sources.append(("chapter", row["chapter_id"]))
        for row in self._db.query_all(
            "SELECT asset_id FROM active_bible_assets WHERE project_id = ? AND status = 'canon'",
            (project_id,),
        ):
            sources.append(("bible_asset", row["asset_id"]))
        # Lorebook 也要在册，否则重建会**倒退**：增量写入已经把条目送进索引，
        # 而重建只排章节与资产，重建完 Lorebook 那部分就从索引里少了一半
        # （旧向量还在，但新增的永远补不上）。只取 enabled 的：停用的条目
        # 本来就不注入上下文，检索到它等于绕过用户的停用动作。
        for row in self._db.query_all(
            "SELECT entry_id FROM lorebook_entries WHERE project_id = ? AND enabled = 1",
            (project_id,),
        ):
            sources.append(("lorebook", row["entry_id"]))
        # 章节摘要也要在册，理由与 Lorebook 那条完全相同：增量通道已经把摘要
        # 送进索引，重建只排前三种的话，重建反而让索引**倒退**——旧摘要向量
        # 还在（重建不删已有条目），但此后新增的摘要在下一次重建时又被漏掉，
        # 于是「重建一次」变成一个让索引时新时旧的操作。
        #
        # 只取非空摘要：`upsert()` 遇空文本会转成 delete，排一条空摘要等于
        # 排一次删除，白跑一趟 embedding 调用之前的那些流程。
        for row in self._db.query_all(
            "SELECT chapter_id FROM chapters "
            "WHERE project_id = ? AND summary IS NOT NULL AND TRIM(summary) != ''",
            (project_id,),
        ):
            sources.append(("summary", row["chapter_id"]))
        return self._store.enqueue_rebuild(project_id, sources)

    def rebuild_project_index_now(self, project_id: str) -> dict[str, int]:
        """重建并**立即消费**，返回 `{queued, indexed, failed}`。

        入队与消费分成两个方法，是因为「重建索引」这个用户动作要的是结果，
        而 `rebuild_project_index()` 只排队。只入队的接口会返回「已排 5 条」
        然后什么都不发生 —— 用户看到成功提示、检索照样命不中，比报错更难查。

        同步跑而不是丢给后台：本项目是单机自用工具，没有任务队列基础设施，
        而重建的量级是一本书的 canon 条目，不是无界的。用户点了按钮该等着看
        结果，而不是拿到一个「已开始」然后无从知道有没有成。

        单条失败不中断其余：一条坏数据不该让整次重建半途而废。失败原因记进
        outbox，status 停在 failed 可重试。

        ## 为什么要批量

        逐条消费时每条都是一次 embedding HTTP 往返。一本百万字的书重建时
        待索引条目有几百条（每章一份摘要，加上全部 Canon 资产与 Lorebook），
        按每次 300ms 算要几分钟，而用户面前只有一个转圈的按钮。
        批量把同一批文本合成一次请求，往返次数降到几十分之一。
        """
        queued = self.rebuild_project_index(project_id)
        pending = [
            op
            for op in self._store.list_vector_ops(project_id=project_id, limit=100000)
            if op["status"] in ("pending", "failed")
        ]
        # `upsert_many` 是可选端口：外部注入的 adapter（含既有测试桩）没有它
        # 也要能重建，所以这里探测而不是要求。
        if not hasattr(self._vector_index, "upsert_many"):
            return {"queued": queued, **self._consume_one_by_one(pending)}
        return {"queued": queued, **self._consume_batched(pending)}

    def _consume_one_by_one(self, ops: Sequence[dict[str, Any]]) -> dict[str, int]:
        """逐条消费。批量不可用、或批量整体失败后的退路。"""
        indexed = 0
        failed = 0
        for op in ops:
            try:
                self.consume_vector_op(op["outbox_id"])
                indexed += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "重建索引时 %s/%s 失败：%s", op["source_type"], op["source_id"], exc
                )
                failed += 1
        return {"indexed": indexed, "failed": failed}

    def _consume_batched(self, ops: Sequence[dict[str, Any]]) -> dict[str, int]:
        """把 upsert 攒成批，每批一次 embedding 调用。

        取文本在进批之前逐条做：`_vector_source_text()` 会因为来源行不存在
        而抛错，那是**这一条**的问题，不能让它把同批其余几十条一起判失败。
        """
        from services.vector_index import VectorUpsertItem

        indexed = 0
        failed = 0
        batch: list[tuple[dict[str, Any], VectorUpsertItem]] = []
        chars = 0

        def flush() -> None:
            nonlocal batch, chars, indexed, failed
            if not batch:
                return
            current, batch, chars = batch, [], 0
            ok, bad = self._write_batch(current)
            indexed += ok
            failed += bad

        for op in ops:
            # delete 不经 embedding，批量对它没有收益，也不该被同批一次失败的
            # embedding 请求牵连成 failed。走既有逐条路径。
            if op["operation"] == "delete":
                result = self._consume_one_by_one([op])
                indexed += result["indexed"]
                failed += result["failed"]
                continue
            if not self._store.claim_vector_op(op["outbox_id"]):
                continue
            try:
                text = self._vector_source_text(op)
                if op["source_type"] == "summary" and not text:
                    self._vector_index.delete(
                        project_id=op["project_id"], source_type="summary", source_id=op["source_id"]
                    )
                    self._store.complete_vector_op(op["outbox_id"])
                    indexed += 1
                    continue
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "重建索引取文本失败 %s/%s：%s", op["source_type"], op["source_id"], exc
                )
                self._store.fail_vector_op(op["outbox_id"], str(exc))
                failed += 1
                continue
            # 先判是否要切批再放进去，且只在批非空时切：单条本身就超字符上限
            # （长 Lorebook 条目）时它自己成一批，不能因为放不下而被丢掉。
            if batch and (
                len(batch) >= VECTOR_BATCH_SIZE or chars + len(text) > VECTOR_BATCH_CHARS
            ):
                flush()
            batch.append((
                op,
                VectorUpsertItem(
                    project_id=op["project_id"],
                    source_type=op["source_type"],
                    source_id=op["source_id"],
                    text=text,
                ),
            ))
            chars += len(text)
        flush()
        return {"indexed": indexed, "failed": failed}

    def _write_batch(
        self, entries: Sequence[tuple[dict[str, Any], Any]]
    ) -> tuple[int, int]:
        """写一批，返回 `(成功数, 失败数)`。条目已 claim 过。

        ## 批量整体失败后退回逐条

        一次批量请求失败可能是其中某一条太长或含非法字符，也可能是整体限流。
        把整批标成 failed 会让一条坏数据毁掉几十条好数据（它们要等下一次重建
        才有机会）。退回逐条能把失败精确定位到那一条，其余照常写入。
        代价是这一批多花一轮往返，而这只在出错时发生。

        退回前先把状态从 processing 改成 failed：`consume_vector_op` 里的
        `claim_vector_op` 只接受 pending / failed，不放开的话它会返回 False，
        那些条目被静默跳过、outbox 永远停在 processing——界面上看不出
        还有东西没写进去。
        """
        ops = [op for op, _ in entries]
        items = [item for _, item in entries]
        try:
            self._vector_index.upsert_many(items)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "批量写入向量索引失败（%d 条），退回逐条：%s", len(items), exc
            )
            for op in ops:
                self._store.fail_vector_op(op["outbox_id"], str(exc))
            result = self._consume_one_by_one(ops)
            return result["indexed"], result["failed"]

        for op in ops:
            self._store.complete_vector_op(op["outbox_id"])
        return len(ops), 0

    def _record_task_note(
        self,
        task: dict[str, Any],
        payload: dict[str, Any],
        *,
        written: dict[str, Any] | None = None,
    ) -> None:
        """把结构化执行结果交给本次执行的审计草稿。

        `payload` 是结果摘要，`written` 是实际写入或更新了什么。两者都进
        `postcommit_task_audits`（迁移 012），由 `run_task()` 在任务状态转换的
        同一时刻落库——因此不存在「completed 但查不到做了什么」。

        日志仍然照写：日志便于实时排查，审计表负责可查询。审计**不是**事实源，
        `written` 里只放受影响的键与条数，不复制正文（规格 19.3）。

        草稿可能不存在——外部注入的 handler 直接调用本方法时 task 里没有那个键。
        这种情况下只写日志，不报错：审计缺失不该让一个成功的后处理变成失败。
        """
        draft = task.get(_AUDIT_KEY)
        if isinstance(draft, TaskAuditDraft):
            draft.note(payload)
            for target, detail in (written or {}).items():
                draft.wrote(target, detail)
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        logger.info("提交后任务 %s(%s) 结果：%s", task["task_id"], task["task_type"], encoded)


__all__ = [
    "MAX_BATCH_LIMIT",
    "InMemoryVectorIndex",
    "PostcommitBatchResult",
    "PostcommitExecutionError",
    "PostcommitRunResult",
    "PostcommitService",
    "VectorIndexAdapter",
]
