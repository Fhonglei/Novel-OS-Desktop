"""提交后十项闭环与 vector_outbox 的可测试执行器（规格第 16 章）。

这不是 Canon 写入路径。章节正文、资产、TruthEvent、FactAssertion 的原子写入只由
`StateManager.commit_chapter()` 完成；本服务只消费提交后队列、写派生数据或提案。

执行由显式调用驱动（`run_once()` / `run_task()` / `run_pending()`），
不依赖常驻线程、sidecar、真实 Provider 或网络。桌面单机场景刻意不引入常驻
worker，理由见 docs/phase-9-report.md 的「postcommit 触发方式」一节。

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
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import uuid4

from database.connection import Database
from database.postcommit_audit_store import PostcommitAuditStore, TaskAuditDraft
from database.postcommit_store import PostcommitStore
from database.repositories import BibleRepository
from database.state_manager import StateManager, count_chinese_words, utcnow_iso

logger = logging.getLogger("novel_os.postcommit_service")


class PostcommitExecutionError(RuntimeError):
    """单项后处理失败。被 worker 捕获并写入 task.last_error。"""


class VectorIndexAdapter(Protocol):
    """可删除可重建的派生索引端口，不暴露任何 Canon 写能力。"""

    def upsert(self, *, project_id: str, source_type: str, source_id: str, text: str) -> None: ...

    def delete(self, *, project_id: str, source_type: str, source_id: str) -> None: ...

    def drop_project(self, *, project_id: str) -> None: ...


class InMemoryVectorIndex:
    """本地测试 adapter；不联网、不依赖 Chroma。

    真正的 Chroma adapter 必须实现同一个端口，不能成为事实源。
    """

    def __init__(self) -> None:
        self.records: dict[tuple[str, str, str], str] = {}

    def upsert(self, *, project_id: str, source_type: str, source_id: str, text: str) -> None:
        self.records[(project_id, source_type, source_id)] = text

    def delete(self, *, project_id: str, source_type: str, source_id: str) -> None:
        self.records.pop((project_id, source_type, source_id), None)

    def drop_project(self, *, project_id: str) -> None:
        for key in [key for key in self.records if key[0] == project_id]:
            del self.records[key]


#: handler 从 task 字典里取审计草稿用的键。带下划线前缀表示它不是数据库列。
_AUDIT_KEY = "_audit_draft"

#: 章节摘要（规格第 16 章第 1 项）。返回 `ChapterSummary` 形状的字典，
#: 至少要有非空的 `summary`。未注入时任务失败且可重试，**不写节选顶替**，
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
        summary = self._require_model_summary(chapter)
        provenance: dict[str, Any] = {
            "computed_by": "summarizer_agent",
            "is_model_generated": True,
        }

        # 卷摘要用已提交章节摘要的滚动拼接，不另造一份事实表。
        # 本章摘要还没落库，因此先算出「加上本章之后」的结果再一起写。
        previous = self._db.query_all(
            """
            SELECT chapter_id, chapter_number, summary FROM active_chapters
            WHERE volume_id = ? AND status = 'committed' AND summary IS NOT NULL
            ORDER BY chapter_number
            """,
            (chapter["volume_id"],),
        )
        labelled = [
            (int(row["chapter_number"]), str(row["summary"]))
            for row in previous
            if row["chapter_id"] != chapter["chapter_id"]
        ]
        labelled.append((int(chapter["chapter_number"]), summary))
        volume_summary = self._compose_volume_summary(labelled)

        # 章节表属于 Canon 记录，写入必须经 State Manager（最高原则 11）。
        StateManager(self._db).save_chapter_summary(
            chapter["chapter_id"], summary, volume_summary=volume_summary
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

    def _require_model_summary(self, chapter: dict[str, Any]) -> str:
        """调摘要 Agent 并校验产出。

        产出空摘要时报错，不写任何顶替内容：宁可让 `ContextBuilder` 记一条
        `no_data`（用户看得见），也不要往 `chapters.summary` 里塞一段不是摘要
        的文本（会被当成有内容注入）。失败可重试。
        """
        raw = self._summarizer(chapter) if self._summarizer is not None else {}
        if not isinstance(raw, dict):
            raise PostcommitExecutionError("摘要器返回的不是对象。")
        summary = str(raw.get("summary") or "").strip()
        if not summary:
            raise PostcommitExecutionError(
                "摘要器没有给出摘要内容。任务保留为 failed，可以重试。"
            )
        return summary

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
        """7. 消费该章的 vector_outbox；索引失败只影响 outbox，不影响 Canon。

        队列级去重发生在**入队**时（`PostcommitStore.enqueue_vector_op`），
        所以这里通常只会看到该章的一条待消费意图。
        """
        chapter = self._chapter(task)
        pending = self._store.list_vector_ops(project_id=chapter["project_id"])
        consumed: list[dict[str, str]] = []
        for op in pending:
            if op["source_id"] != chapter["chapter_id"]:
                continue
            if op["status"] not in ("pending", "failed"):
                continue
            self.consume_vector_op(op["outbox_id"])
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
                (SELECT COUNT(*) FROM fact_conflicts
                   WHERE project_id = ? AND resolution = 'open') AS open_conflicts,
                (SELECT COUNT(*) FROM fact_conflicts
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
            return str(row["content"] or "")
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
            row = self._db.query_one(
                "SELECT summary FROM chapters WHERE chapter_id = ?", (op["source_id"],)
            )
            if row is None:
                raise PostcommitExecutionError("向量索引来源摘要不存在。")
            return str(row["summary"] or "")
        raise PostcommitExecutionError(f"未知向量来源类型：{op['source_type']}")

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
        return self._store.enqueue_rebuild(project_id, sources)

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
