"""Canon 变更确认与显式原子提交（规格 16 章、18.4、26.6、10.1）。

## 这一层为什么存在

生产工作流跑到 `prepare_canon_proposals` 就停下，只置
`awaiting_explicit_commit=True`（规格 8.1 第 16 步）。真正的 Canon 写入必须由
用户在确认界面逐项勾选后触发，因此需要一层服务把「界面上的一行」翻译成
`StateManager` 的写入参数。

## 硬约束

1. 本模块**不写任何 Canon SQL**。唯一的写入动作是调用
   `StateManager.commit_chapter()`（规格最高原则 11）。
2. 提交的内容一律由服务端从数据库反查，不接受前端传来的 payload——
   否则确认界面就成了绕过审校的正文与事实写入口。前端只能传
   「勾选了哪些 proposal_id」。
3. 冲突项默认不勾选（规格 1114 行）。这条在服务端强制：
   `selected_by_default=False`，前端的全选按钮也只能选中默认可选项。
4. 草稿不是事实（规格最高原则 13）。提交前必须校验 `base_draft_hash`
   与当前草稿一致，过期一律 409。
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from database.connection import Database
from database.repositories import BibleRepository, FactRepository
from database.state_manager import (
    AssetChange,
    CanonWriteError,
    ChapterCommitConflictError,
    CommitResult,
    FactAssertionInput,
    StateManager,
    TruthEventInput,
    utcnow_iso,
)
from schemas.commit import (
    CanonChangeProposal,
    CommitChapterResponse,
    ConflictView,
    MemoryPatchUpdate,
    PrepareCommitResponse,
)

logger = logging.getLogger("novel_os.commit")


class CommitError(RuntimeError):
    """可映射为 4xx 的提交领域错误。"""


class CommitNotFoundError(CommitError):
    pass


class CommitConflictError(CommitError):
    """过期、重复或状态冲突。映射 409。"""


class CommitBlockedError(CommitError):
    """未处理 blocker 或未显式确认。映射 422。"""


@dataclass(frozen=True)
class GateState:
    """人审与提交闸门的状态快照（Phase 7/8 语义，本阶段只读不改）。"""

    awaiting_explicit_commit: bool
    human_review_decision: str | None
    selected_draft_hash: str | None
    reviewed_draft_hash: str | None = None
    operation: str | None = None


class CheckpointGateReader:
    """从 workflow 检查点读取闸门状态。

    读检查点而不是自己存一份：`awaiting_explicit_commit` 与
    `human_review_decision` 是 Phase 7 的既有契约，复制一份到别的表
    会立刻产生两个事实源。
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    def read(self, *, job_id: str | None, thread_id: str | None) -> GateState:
        if not thread_id:
            return GateState(False, None, None)
        try:
            from workflows.checkpointer import NovelOSCheckpointer

            checkpointer = NovelOSCheckpointer(self._db, job_id=job_id)
            tuple_ = checkpointer.get_tuple(
                {"configurable": {"thread_id": thread_id}}
            )
        except Exception as exc:  # noqa: BLE001
            # 检查点读不出来不能伪装成「已批准」——那会让提交闸门失效。
            logger.warning("读取检查点失败，按未批准处理：%s", exc)
            return GateState(False, None, None)
        if tuple_ is None:
            return GateState(False, None, None)
        values = dict(tuple_.checkpoint.get("channel_values") or {})
        return GateState(
            awaiting_explicit_commit=bool(values.get("awaiting_explicit_commit")),
            human_review_decision=values.get("human_review_decision"),
            selected_draft_hash=values.get("selected_draft_hash"),
            reviewed_draft_hash=(hashlib.sha256(values["prose_draft"].encode("utf-8")).hexdigest()
                                 if values.get("prose_draft") is not None else None),
            operation=(values.get("intent_request") or {}).get("operation"),
        )


def proposal_id_for(kind: str, source_id: str, attribute: str | None = None) -> str:
    """稳定提案标识。

    同一条提案在两次 prepare 之间必须得到同一个 id，否则用户勾选后
    再刷新界面，勾选状态就对不上任何一行。用内容摘要而非随机 id。
    """
    raw = f"{kind}|{source_id}|{attribute or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


class CommitService:
    """Canon 变更确认清单、逐项裁决与原子提交。"""

    def __init__(
        self,
        db: Database,
        *,
        state_manager: StateManager | None = None,
        gate_reader: CheckpointGateReader | None = None,
    ) -> None:
        self._db = db
        self._state = state_manager or StateManager(db)
        self._facts = FactRepository(db)
        self._bible = BibleRepository(db)
        self._gate = gate_reader or CheckpointGateReader(db)

    # ------------------------------------------------------------------
    # 读取
    # ------------------------------------------------------------------

    @staticmethod
    def draft_hash(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def _chapter(self, chapter_id: str) -> dict[str, Any]:
        row = self._db.query_one(
            """
            SELECT chapter_id, project_id, chapter_number, status,
                   content, draft_content
            FROM chapters WHERE chapter_id = ?
            """,
            (chapter_id,),
        )
        if row is None:
            raise CommitNotFoundError(f"章节 {chapter_id} 不存在。")
        return dict(row)

    def _latest_job(self, chapter_id: str, project_id: str) -> dict[str, Any] | None:
        rows = self._db.query_all(
            """
            SELECT job_id, thread_id, project_id, chapter_id, status, job_type
            FROM jobs
            WHERE chapter_id = ? AND project_id = ?
              AND job_type IN ('chapter_generate', 'chapter_review', 'chapter_revise')
            ORDER BY created_at DESC, job_id DESC
            """,
            (chapter_id, project_id),
        )
        for row in rows:
            gate = self._gate.read(job_id=row["job_id"], thread_id=row["thread_id"])
            if gate.operation != "blueprint_generate":
                return dict(row)
        return None

    def _decisions(self, chapter_id: str) -> dict[str, dict[str, Any]]:
        rows = self._db.query_all(
            "SELECT * FROM canon_change_decisions WHERE chapter_id = ?",
            (chapter_id,),
        )
        return {row["proposal_id"]: dict(row) for row in rows}

    def _current_text(self, chapter: dict[str, Any]) -> str:
        return chapter["draft_content"] if chapter["draft_content"] is not None else chapter["content"] or ""

    def _review_changed(self, chapter: dict[str, Any], gate: GateState) -> bool:
        return bool(gate.reviewed_draft_hash and gate.reviewed_draft_hash != self.draft_hash(self._current_text(chapter)))

    # ------------------------------------------------------------------
    # prepare-commit
    # ------------------------------------------------------------------

    def prepare_commit(self, chapter_id: str) -> PrepareCommitResponse:
        """返回待写入的 Canon 变更清单与冲突（规格 26.6 第 1 个接口）。"""
        chapter = self._chapter(chapter_id)
        project_id = chapter["project_id"]
        job = self._latest_job(chapter_id, project_id)
        gate = self._gate.read(
            job_id=job["job_id"] if job else None,
            thread_id=job["thread_id"] if job else None,
        )

        conflicts = [
            ConflictView(
                conflict_id=row["conflict_id"],
                project_id=row["project_id"],
                chapter_id=row["chapter_id"],
                conflict_type=row["conflict_type"],
                severity=row["severity"],
                description=row["description"],
                resolution=row["resolution"],
                resolution_reason=row["resolution_reason"],
                created_at=row["created_at"],
            )
            for row in ([] if self._review_changed(chapter, gate) else self._facts.current_conflicts(
                project_id, chapter_id, self.draft_hash(self._current_text(chapter))))
        ]
        blocker_count = sum(1 for item in conflicts if item.severity == "blocker")

        proposals = [] if self._review_changed(chapter, gate) and chapter["status"] != "committed" else self._collect_proposals(chapter, conflicts)
        text = self._current_text(chapter)

        return PrepareCommitResponse(
            chapter_id=chapter_id,
            project_id=project_id,
            job_id=job["job_id"] if job else None,
            draft_hash=self.draft_hash(text),
            chapter_status=chapter["status"],
            awaiting_explicit_commit=gate.awaiting_explicit_commit,
            proposals=proposals,
            conflicts=conflicts,
            blocker_count=blocker_count,
            message=self._prepare_message(
                chapter, gate, proposals, blocker_count, text
            ),
        )

    def _prepare_message(
        self,
        chapter: dict[str, Any],
        gate: GateState,
        proposals: list[CanonChangeProposal],
        blocker_count: int,
        text: str,
    ) -> str | None:
        """空集合必须能与「功能没做」区分开（规格 23.1 不静默失败）。"""
        if chapter["status"] == "committed":
            pending = sum(
                1 for item in proposals
                if item.kind == "memory_patch" and item.status == "candidate"
            )
            if pending:
                return (
                    f"本章已提交。还有 {pending} 笔记忆更新（提交后闭环提取）待你确认，"
                    "勾选后点「应用记忆更新」写入。"
                )
            return "本章已提交。重复提交会返回幂等结果，不会重复写入 Canon。"
        if not text:
            return "本章还没有草稿正文，无法提交。请先生成或手工填写正文。"
        if not gate.awaiting_explicit_commit:
            return (
                "本章尚未通过人审网关，或人审后未准备提交数据，"
                "因此不能提交 Canon。生成的章节请在生成流程中完成人审并批准；"
                "手写或导入的章节先「审校本章」（只审不改），审完在人审里批准。"
            )
        if blocker_count:
            return (
                f"存在 {blocker_count} 条 blocker 级事实冲突，必须先逐条处理"
                "（修改正文或标记为有意为之）才能提交。"
            )
        if gate.reviewed_draft_hash and gate.reviewed_draft_hash != self.draft_hash(text):
            return (
                "当前草稿在审稿后有修改，旧审稿意见与候选事实不再适用于当前版本。"
                "你可以重新审稿，也可以核对当前正文后明确确认提交；不会沿用旧稿事实。"
            )
        if not proposals:
            return (
                "本章没有待确认的 Canon 变更提案。"
                "事实提案由审校与提交后闭环流程产出，当前章节尚无记录，"
                "可以只提交正文。"
            )
        return None

    def _collect_proposals(
        self, chapter: dict[str, Any], conflicts: list[ConflictView]
    ) -> list[CanonChangeProposal]:
        chapter_id = chapter["chapter_id"]
        project_id = chapter["project_id"]
        decided = self._decisions(chapter_id)
        conflict_by_event: dict[str, ConflictView] = {}
        for row in self._db.query_all(
            """
            SELECT conflict_id, new_event_id FROM fact_conflicts
            WHERE chapter_id = ? AND new_event_id IS NOT NULL
            """,
            (chapter_id,),
        ):
            match = next(
                (c for c in conflicts if c.conflict_id == row["conflict_id"]), None
            )
            if match is not None:
                conflict_by_event[row["new_event_id"]] = match

        proposals: list[CanonChangeProposal] = []

        # 1 候选 TruthEvent（规格 14.1）。只取 candidate：canon 的已经写过了。
        for event in self._facts.current_candidate_events(chapter_id, self.draft_hash(self._current_text(chapter))):
            conflict = conflict_by_event.get(event["event_id"])
            proposals.append(
                self._make_proposal(
                    kind="truth_event",
                    project_id=project_id,
                    chapter_id=chapter_id,
                    source_id=event["event_id"],
                    attribute=event["predicate"],
                    entity_label=self._entity_name(event["subject_id"]),
                    old_value=event["value_before"],
                    new_value=event["value_after"],
                    source=self._event_source_note(event),
                    created_at=event["created_at"],
                    conflict=conflict,
                    decided=decided,
                )
            )

        # 2 本次生成产出的资产提案（规格 18.4 的设定行）。
        #    用 proposed_in_run 绑定到本章的 job，避免把别章的待确认提案
        #    混进来——那会让用户在第 12 章确认掉第 30 章的设定。
        job = self._latest_job(chapter_id, project_id)
        run_id = job["job_id"] if job else None
        for asset in self._bible.list_pending_proposals(project_id):
            if run_id is None or asset.proposed_in_run != run_id:
                continue
            proposals.append(
                self._make_proposal(
                    kind="asset",
                    project_id=project_id,
                    chapter_id=chapter_id,
                    source_id=asset.asset_id,
                    attribute=asset.asset_type,
                    entity_label=asset.name,
                    old_value=None,
                    new_value=asset.summary or asset.name,
                    source=f"本章生成提案（{asset.asset_type}）",
                    created_at=asset.created_at,
                    conflict=None,
                    decided=decided,
                )
            )

        # 3 MemoryPatch 的字段级更新（规格 17.3）。只取未应用的候选提案。
        for patch in self._memory_patches(chapter_id, applied=False):
            for update in patch.updates:
                proposals.append(
                    self._make_proposal(
                        kind="memory_patch",
                        project_id=project_id,
                        chapter_id=chapter_id,
                        source_id=f"{patch.patch_id}|{update.entity_id}|{update.field}",
                        attribute=update.field,
                        entity_label=self._entity_name(update.entity_id),
                        old_value=update.old_value,
                        new_value=update.new_value,
                        source=update.source or f"MemoryPatch {patch.patch_id}",
                        created_at=patch.created_at,
                        conflict=self._memory_conflict(patch, update, conflicts),
                        decided=decided,
                    )
                )

        proposals.sort(key=lambda item: (item.kind, item.created_at, item.proposal_id))
        return proposals

    def _entity_name(self, entity_id: str) -> str:
        """实体的展示名。

        `truth_events.subject_id` 与 `fact_assertions.entity_id` 都是
        `bible_assets.asset_id` 外键，界面上直接显示 id 对用户没有意义
        （规格 18.4 的示例显示的是「林烬」）。因此展示用名字、写入用
        `source_id` 里保留的 id——两者不能混用，否则会写出外键失败。
        """
        name = self._db.query_scalar(
            "SELECT name FROM bible_assets WHERE asset_id = ?", (entity_id,)
        )
        return str(name) if name else entity_id

    @staticmethod
    def _event_source_note(event: dict[str, Any]) -> str:
        scene = event.get("scene_index")
        if scene is None:
            return "本章事实提取"
        return f"本章 第 {scene} 场景"

    @staticmethod
    def _memory_conflict(
        patch: Any, update: MemoryPatchUpdate, conflicts: list[ConflictView]
    ) -> ConflictView | None:
        """MemoryPatch 自带的 conflicts[] 与 fact_conflicts 的关联。

        17.3 的 conflicts[] 是 Agent 自报的冲突项，可能没有对应的
        fact_conflicts 行。两种来源都要让这一行默认不勾选。
        """
        for raw in patch.conflicts:
            if not isinstance(raw, dict):
                continue
            if raw.get("entity_id") != update.entity_id:
                continue
            if raw.get("field") not in (None, update.field):
                continue
            conflict_id = raw.get("conflict_id")
            if isinstance(conflict_id, str):
                match = next(
                    (c for c in conflicts if c.conflict_id == conflict_id), None
                )
                if match is not None:
                    return match
            return ConflictView(
                conflict_id=str(conflict_id) if conflict_id else f"memory:{patch.patch_id}",
                project_id="",
                chapter_id=patch.chapter_id,
                conflict_type="timeline_contradiction",
                severity=str(raw.get("severity") or "major"),  # type: ignore[arg-type]
                description=str(raw.get("description") or "MemoryPatch 自报的冲突项。"),
                resolution="open",
                resolution_reason=None,
                created_at=patch.created_at,
            )
        return None

    def _make_proposal(
        self,
        *,
        kind: str,
        project_id: str,
        chapter_id: str,
        source_id: str,
        attribute: str | None,
        entity_label: str | None,
        old_value: str | None,
        new_value: str | None,
        source: str | None,
        created_at: str,
        conflict: ConflictView | None,
        decided: dict[str, dict[str, Any]],
    ) -> CanonChangeProposal:
        pid = proposal_id_for(kind, source_id, attribute)
        record = decided.get(pid)
        if record is not None:
            status = record["decision"]
        else:
            status = "candidate"
        # 冲突项默认不勾选（规格 1114 行）。已裁决的项也不再默认勾选，
        # 避免重复转换状态。
        selected = conflict is None and status == "candidate"
        return CanonChangeProposal(
            proposal_id=pid,
            kind=kind,  # type: ignore[arg-type]
            project_id=project_id,
            chapter_id=chapter_id,
            source_id=source_id,
            entity_label=entity_label,
            attribute=attribute,
            old_value=old_value,
            new_value=new_value,
            source=source,
            conflict_id=conflict.conflict_id if conflict else None,
            conflict_status=conflict.resolution if conflict else "none",
            status=status,  # type: ignore[arg-type]
            created_at=created_at,
            selected_by_default=selected,
        )

    def _memory_patches(self, chapter_id: str, *, applied: bool | None = None) -> list[Any]:
        from schemas.commit import MemoryPatchView

        sql = "SELECT * FROM memory_patches WHERE chapter_id = ?"
        params: list[Any] = [chapter_id]
        if applied is not None:
            sql += " AND applied = ?"
            params.append(1 if applied else 0)
        sql += " ORDER BY created_at, patch_id"
        views: list[MemoryPatchView] = []
        for row in self._db.query_all(sql, params):
            views.append(
                MemoryPatchView(
                    patch_id=row["patch_id"],
                    job_id=row["job_id"],
                    chapter_id=row["chapter_id"],
                    adds=json.loads(row["adds"] or "[]"),
                    updates=[
                        MemoryPatchUpdate.model_validate(item)
                        for item in json.loads(row["updates"] or "[]")
                    ],
                    removes=json.loads(row["removes"] or "[]"),
                    conflicts=json.loads(row["conflicts"] or "[]"),
                    requires_user_confirm=bool(row["requires_user_confirm"]),
                    applied=bool(row["applied"]),
                    created_at=row["created_at"],
                )
            )
        return views

    def list_memory_patches(self, chapter_id: str) -> list[Any]:
        """章节的 MemoryPatch 候选提案，供 UI 与测试检查 17.3 字段。"""
        self._chapter(chapter_id)
        return self._memory_patches(chapter_id)

    def list_unapplied_memory_updates(self, project_id: str) -> list[Any]:
        """全项目未应用的 MemoryPatch 字段更新，按实体聚合。

        ## 为什么需要一个跨章视图

        补丁的确认入口只有一个：**提交某一章时**的确认面板，而它只列该章的提案
        （`prepare_commit` 按 chapter_id 取数）。提交第 5 章时没勾的更新，此后
        再没有任何界面会提到它。补丁在库里静静累积，而角色的修为、存活状态就停在
        旧值，正文继续往前写——写到第几十章才会表现为「这个角色的状态怎么没变过」。

        ## 为什么不做「跨章批量应用」

        一个跨章批量写入接口等于跳过逐章确认，与最高原则 12、13 直接冲突。
        所以这里只**呈现**：告诉用户有哪些笔、涉及谁、在哪一章，让他逐章去处理。

        补丁由提交后闭环产出，挂在已提交的章上，所以「去那一章处理」走的是
        `apply_memory_updates`（按章、逐项确认），而不是章提交——后者对已提交
        章节只返回幂等结果，曾让这里指向一条走不通的路。

        按实体聚合而不是按章：用户关心的是「林烬的修为到底是哪个值」，
        而那笔更新可能散在第 12、40、97 章。按章列会让同一个实体的三笔更新
        出现在三个相隔很远的位置。
        """
        from schemas.commit import UnappliedEntityUpdates, UnappliedMemoryUpdate

        # 先确认项目存在：项目 id 写错时空列表会被读成「没有待处理的更新」，
        # 那正是这个接口要消灭的误判，不能自己制造一个。
        if self._db.query_scalar(
            "SELECT 1 FROM projects WHERE project_id = ?", (project_id,)
        ) is None:
            raise CommitNotFoundError(f"项目 {project_id} 不存在。")

        rows = self._db.query_all(
            """
            SELECT p.patch_id, p.chapter_id, p.updates, p.created_at,
                   c.chapter_number
              FROM memory_patches p
              JOIN chapters c ON c.chapter_id = p.chapter_id
             WHERE c.project_id = ? AND p.applied = 0
             ORDER BY c.chapter_number, p.created_at, p.patch_id
            """,
            (project_id,),
        )

        # 已应用或已拒绝的单笔不再算积压：一份补丁里拒了一笔、另一笔还没处理时，
        # 补丁整体仍是 applied=0，但被拒的那笔不该继续催用户。
        settled = {
            (row["chapter_id"], row["source_id"])
            for row in self._db.query_all(
                """
                SELECT d.chapter_id, d.source_id FROM canon_change_decisions d
                WHERE d.project_id = ? AND d.kind = 'memory_patch'
                  AND d.decision IN ('applied', 'rejected')
                """,
                (project_id,),
            )
        }

        by_entity: dict[str, list[UnappliedMemoryUpdate]] = {}
        for row in rows:
            for item in json.loads(row["updates"] or "[]"):
                update = MemoryPatchUpdate.model_validate(item)
                source_id = f"{row['patch_id']}|{update.entity_id}|{update.field}"
                if (row["chapter_id"], source_id) in settled:
                    continue
                by_entity.setdefault(update.entity_id, []).append(
                    UnappliedMemoryUpdate(
                        patch_id=row["patch_id"],
                        chapter_id=row["chapter_id"],
                        chapter_number=int(row["chapter_number"]),
                        field=update.field,
                        old_value=update.old_value,
                        new_value=update.new_value,
                        source=update.source,
                        created_at=row["created_at"],
                    )
                )

        result: list[UnappliedEntityUpdates] = []
        for entity_id, updates in by_entity.items():
            result.append(
                UnappliedEntityUpdates(
                    entity_id=entity_id,
                    entity_label=self._entity_name(entity_id),
                    updates=updates,
                    # 最早那一笔的章号：用来排序，越早没处理的越该先看
                    # ——它被后续章节引用的次数最多。
                    earliest_chapter=min(item.chapter_number for item in updates),
                )
            )
        result.sort(key=lambda item: (item.earliest_chapter, item.entity_label))
        return result

    # ------------------------------------------------------------------
    # 逐项裁决
    # ------------------------------------------------------------------

    def decide_proposal(
        self, chapter_id: str, proposal_id: str, *, decision: str, reason: str | None = None
    ) -> CanonChangeProposal:
        """单项确认或拒绝（规格 18.4）。

        已确认、已拒绝、已应用的提案不得重复转换状态——这条同时由
        `canon_change_decisions` 的 UNIQUE(chapter_id, proposal_id) 兜底。
        """
        if decision not in ("confirmed", "rejected"):
            raise CommitBlockedError("裁决只能是确认或拒绝。")
        prepared = self.prepare_commit(chapter_id)
        target = next(
            (item for item in prepared.proposals if item.proposal_id == proposal_id), None
        )
        if target is None:
            raise CommitNotFoundError(f"Canon 变更提案 {proposal_id} 不在本章待确认清单里。")
        if target.status != "candidate":
            raise CommitConflictError(
                f"该提案当前状态为「{target.status}」，不能重复裁决。"
            )
        if decision == "confirmed" and target.conflict_id is not None:
            raise CommitBlockedError(
                "这是冲突项，必须先处理冲突（修改正文或标记为有意为之）才能确认。"
            )

        with self._db.transaction():
            self._db.execute(
                """
                INSERT INTO canon_change_decisions
                    (decision_id, project_id, chapter_id, proposal_id, kind,
                     source_id, decision, reason, decided_at, committed_chapter_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    uuid4().hex,
                    target.project_id,
                    chapter_id,
                    proposal_id,
                    target.kind,
                    target.source_id,
                    decision,
                    (reason or "").strip() or None,
                    utcnow_iso(),
                ),
            )
        if target.kind == "memory_patch" and decision == "rejected":
            # 拒绝不写 Canon，但那一笔已有去向；整份补丁都有去向时要离开积压。
            self._state.sync_memory_patch_applied(chapter_id)
        return target.model_copy(update={"status": decision, "selected_by_default": False})

    def apply_memory_updates(
        self, chapter_id: str, *, selected_proposal_ids: list[str]
    ) -> tuple[int, int]:
        """已提交章节的记忆更新：用户勾选后写入 Canon（见 StateManager 同名方法）。

        与 `commit_chapter` 共用确认与反查逻辑（`_ensure_confirmed`、
        `_to_write_inputs`），差别只在不重写正文、不排闭环：那一章已经提交过了。
        """
        chapter = self._chapter(chapter_id)
        if chapter["status"] != "committed":
            raise CommitBlockedError(
                "本章还没提交。记忆更新请在提交本章时一并勾选。"
            )
        if not selected_proposal_ids:
            raise CommitBlockedError("没有勾选任何记忆更新。")

        prepared = self.prepare_commit(chapter_id)
        by_id = {item.proposal_id: item for item in prepared.proposals}
        unknown = [pid for pid in selected_proposal_ids if pid not in by_id]
        if unknown:
            raise CommitNotFoundError(
                f"以下提案不在本章清单里：{'、'.join(unknown)}。请重新读取确认清单。"
            )
        selected = [by_id[pid] for pid in selected_proposal_ids]
        for item in selected:
            if item.kind != "memory_patch":
                raise CommitBlockedError(
                    "已提交章节只能补应用记忆更新；资产与事实事件只能随章提交写入。"
                )
            if item.conflict_id is not None:
                raise CommitBlockedError(
                    f"「{item.entity_label or item.source_id}」是冲突项，"
                    "必须先处理冲突才能写入。"
                )
            if item.status == "rejected":
                raise CommitConflictError("已拒绝的更新不能写入 Canon。")
            if item.status == "applied":
                raise CommitConflictError("该更新已写入 Canon，不能重复应用。")

        decision_ids = self._ensure_confirmed(chapter, selected)
        _, _, assertions = self._to_write_inputs(chapter, selected)
        try:
            return self._state.apply_memory_updates(
                chapter_id, fact_assertions=assertions, proposal_decision_ids=decision_ids
            )
        except CanonWriteError as exc:
            raise CommitBlockedError(str(exc)) from exc

    # ------------------------------------------------------------------
    # commit
    # ------------------------------------------------------------------

    def commit_chapter(
        self,
        chapter_id: str,
        *,
        base_draft_hash: str,
        selected_proposal_ids: list[str],
        confirmed_by: str = "user",
    ) -> CommitChapterResponse:
        """提交，body 含用户勾选的变更项（规格 26.6 第 2 个接口）。"""
        chapter = self._chapter(chapter_id)
        text = self._current_text(chapter)

        # 幂等：同一份正文重复提交返回明确结果，不再写一次 Canon。
        if chapter["status"] == "committed":
            if self.draft_hash(chapter["content"] or "") == base_draft_hash:
                return self._idempotent_response(chapter)
            raise CommitConflictError(
                "本章已提交，且当前正文与提交时的版本不一致。"
                "请重新拉取最新正文后再决定是否修订。"
            )

        if not text:
            raise CommitBlockedError("本章没有正文，无法提交。")
        if self.draft_hash(text) != base_draft_hash:
            # 点名「另一个标签页」：浏览器模式下地址可收藏，用户会真的开多个
            # 标签页，而每页各自缓存了自己那一刻的 draft_hash。此时最常见的
            # 成因就是在另一页改过或提交过——原文案只说「刷新后重试」，用户
            # 照做后又撞一次（因为那一页还开着），会以为是 bug。
            # 规格 23.1：错误信息要说明「发生了什么、可以怎么做」。
            raise CommitConflictError(
                "草稿已变化，提交请求基于旧版本。"
                "常见原因是本章在另一个标签页或窗口里被改过、提交过，"
                "也可能是修订补丁刚刚应用。"
                "请关掉其他正在编辑本章的标签页，刷新确认界面后重新提交。"
            )

        job = self._latest_job(chapter_id, chapter["project_id"])
        gate = self._gate.read(
            job_id=job["job_id"] if job else None,
            thread_id=job["thread_id"] if job else None,
        )
        if not gate.awaiting_explicit_commit:
            raise CommitBlockedError(
                "本章尚未通过人审并准备提交数据，不能提交 Canon。"
            )
        if gate.human_review_decision != "approved":
            raise CommitBlockedError(
                f"人审决策为「{gate.human_review_decision or '未决'}」，"
                "只有已批准的章节才能提交。"
            )
        if gate.selected_draft_hash and gate.selected_draft_hash != base_draft_hash:
            # 抽卡选定的候选与当前草稿不一致：可能选了 A 却提交了 B。
            logger.info(
                "章节 %s 选定候选 hash 与提交 hash 不同，按修订后正文处理", chapter_id
            )

        conflicts = [
            item
            for item in ([] if self._review_changed(chapter, gate) else self._facts.current_conflicts(chapter["project_id"], chapter_id, base_draft_hash))
        ]
        blockers = [item for item in conflicts if item["severity"] == "blocker"]
        if blockers:
            raise CommitBlockedError(
                f"存在 {len(blockers)} 条未处理的 blocker 级冲突，必须先处理才能提交。"
            )

        prepared = self.prepare_commit(chapter_id)
        by_id = {item.proposal_id: item for item in prepared.proposals}
        unknown = [pid for pid in selected_proposal_ids if pid not in by_id]
        if unknown:
            raise CommitNotFoundError(
                f"以下 Canon 变更提案不在本章清单里：{'、'.join(unknown)}。"
            )
        selected = [by_id[pid] for pid in selected_proposal_ids]
        for item in selected:
            if item.conflict_id is not None:
                raise CommitBlockedError(
                    f"提案「{item.entity_label or item.source_id}」是冲突项，"
                    "必须显式处理冲突后才能提交，不能随批量提交一起写入。"
                )
            if item.status == "rejected":
                raise CommitConflictError("已拒绝的提案不能写入 Canon。")
            if item.status == "applied":
                raise CommitConflictError("该提案已写入 Canon，不能重复应用。")

        decision_ids = self._ensure_confirmed(chapter, selected)
        asset_changes, truth_events, fact_assertions = self._to_write_inputs(
            chapter, selected
        )

        try:
            result = self._state.commit_chapter(
                chapter_id,
                content=text,
                confirmed_by=confirmed_by,  # type: ignore[arg-type]
                asset_changes=asset_changes,
                truth_events=truth_events,
                fact_assertions=fact_assertions,
                proposal_decision_ids=decision_ids,
                expected_draft_hash=base_draft_hash,
            )
        except ChapterCommitConflictError as exc:
            raise CommitConflictError(str(exc)) from exc
        except CanonWriteError as exc:
            raise CommitBlockedError(str(exc)) from exc

        return self._to_response(result)

    def _ensure_confirmed(
        self, chapter: dict[str, Any], selected: list[CanonChangeProposal]
    ) -> list[str]:
        """把勾选项落成 confirmed 决策，返回决策 id。

        `commit_chapter` 会在事务内把它们改成 applied。分两步是为了让
        「用户确认过什么」在提交失败后依然可查——决策本身不是 Canon。
        """
        ids: list[str] = []
        now = utcnow_iso()
        with self._db.transaction():
            for item in selected:
                existing = self._db.query_one(
                    """
                    SELECT decision_id, decision FROM canon_change_decisions
                    WHERE chapter_id = ? AND proposal_id = ?
                    """,
                    (chapter["chapter_id"], item.proposal_id),
                )
                if existing is None:
                    decision_id = uuid4().hex
                    self._db.execute(
                        """
                        INSERT INTO canon_change_decisions
                            (decision_id, project_id, chapter_id, proposal_id, kind,
                             source_id, decision, reason, decided_at, committed_chapter_id)
                        VALUES (?, ?, ?, ?, ?, ?, 'confirmed', NULL, ?, NULL)
                        """,
                        (
                            decision_id,
                            item.project_id,
                            chapter["chapter_id"],
                            item.proposal_id,
                            item.kind,
                            item.source_id,
                            now,
                        ),
                    )
                    ids.append(decision_id)
                    continue
                if existing["decision"] == "rejected":
                    raise CommitConflictError("已拒绝的提案不能写入 Canon。")
                if existing["decision"] == "applied":
                    raise CommitConflictError("该提案已写入 Canon，不能重复应用。")
                ids.append(existing["decision_id"])
        return ids

    def _to_write_inputs(
        self, chapter: dict[str, Any], selected: list[CanonChangeProposal]
    ) -> tuple[list[AssetChange], list[TruthEventInput], list[FactAssertionInput]]:
        """把界面行反查成 StateManager 的写入参数。

        全部字段都从数据库重读，不用前端传来的值：前端只提供 proposal_id。
        """
        chapter_id = chapter["chapter_id"]
        chapter_number = chapter["chapter_number"]
        project_id = chapter["project_id"]

        assets: list[AssetChange] = []
        events: list[TruthEventInput] = []
        assertions: list[FactAssertionInput] = []

        for item in selected:
            if item.kind == "asset":
                row = self._db.query_one(
                    "SELECT asset_id, project_id FROM bible_assets WHERE asset_id = ?",
                    (item.source_id,),
                )
                if row is None:
                    raise CommitNotFoundError(f"资产 {item.source_id} 不存在。")
                if row["project_id"] != project_id:
                    raise CommitBlockedError("资产提案不属于本项目，拒绝提交。")
                assets.append(
                    AssetChange(
                        asset_id=item.source_id,
                        reason=f"第 {chapter_number} 章 Canon 变更确认",
                    )
                )
            elif item.kind == "truth_event":
                row = self._db.query_one(
                    "SELECT * FROM truth_events WHERE event_id = ?", (item.source_id,)
                )
                if row is None:
                    raise CommitNotFoundError(f"事实事件 {item.source_id} 不存在。")
                if row["chapter_id"] != chapter_id or row["project_id"] != project_id:
                    raise CommitBlockedError("事实事件不属于本章，拒绝提交。")
                events.append(
                    TruthEventInput(
                        chapter_id=chapter_id,
                        event_type=row["event_type"],
                        subject_id=row["subject_id"],
                        predicate=row["predicate"],
                        object_id=row["object_id"],
                        value_before=row["value_before"],
                        value_after=row["value_after"],
                        scene_index=row["scene_index"],
                        timeline_position=row["timeline_position"],
                        confidence=row["confidence"],
                        source_span_start=row["source_span_start"],
                        source_span_end=row["source_span_end"],
                    )
                )
            elif item.kind == "memory_patch":
                parts = item.source_id.split("|")
                if len(parts) != 3:
                    raise CommitBlockedError("MemoryPatch 提案标识不完整，无法写入。")
                patch_id, entity_id, field = parts
                row = self._db.query_one(
                    "SELECT chapter_id FROM memory_patches WHERE patch_id = ?", (patch_id,)
                )
                if row is None:
                    raise CommitNotFoundError(f"MemoryPatch {patch_id} 不存在。")
                if row["chapter_id"] != chapter_id:
                    raise CommitBlockedError("MemoryPatch 不属于本章，拒绝提交。")
                if item.new_value is None:
                    raise CommitBlockedError(
                        f"提案「{field}」没有新值，无法写入 Canon。"
                    )
                # entity_id 必须是本项目的既有资产：FactAssertion 的外键指向
                # bible_assets，凭 Agent 自报的名字直接写会外键失败。
                owner = self._db.query_scalar(
                    "SELECT project_id FROM bible_assets WHERE asset_id = ?", (entity_id,)
                )
                if owner is None:
                    raise CommitBlockedError(
                        f"提案指向的实体 {entity_id} 不是已登记的设定，无法写入事实。"
                        "请先在 Story Bible 中创建该实体。"
                    )
                if owner != project_id:
                    raise CommitBlockedError("提案指向的实体不属于本项目，拒绝提交。")
                assertions.append(
                    FactAssertionInput(
                        entity_id=entity_id,
                        attribute=field,
                        value=item.new_value,
                        valid_from_chapter=chapter_number,
                    )
                )
            else:
                raise CommitBlockedError(f"未知的提案类型：{item.kind}")

        return assets, events, assertions

    def _to_response(self, result: CommitResult) -> CommitChapterResponse:
        return CommitChapterResponse(
            chapter_id=result.chapter_id,
            word_count=result.word_count,
            version_number=result.version_number,
            assets_updated=result.assets_updated,
            truth_events_written=result.truth_events_written,
            fact_assertions_written=result.fact_assertions_written,
            assertions_closed=result.assertions_closed,
            postcommit_tasks_scheduled=result.postcommit_tasks_scheduled,
            idempotent=False,
            message=None,
        )

    def _idempotent_response(self, chapter: dict[str, Any]) -> CommitChapterResponse:
        version = (
            self._db.query_scalar(
                "SELECT MAX(version_number) FROM chapter_versions WHERE chapter_id = ?",
                (chapter["chapter_id"],),
            )
            or 0
        )
        applied = (
            self._db.query_scalar(
                """
                SELECT COUNT(*) FROM canon_change_decisions
                WHERE chapter_id = ? AND decision = 'applied'
                """,
                (chapter["chapter_id"],),
            )
            or 0
        )
        from database.state_manager import count_chinese_words

        return CommitChapterResponse(
            chapter_id=chapter["chapter_id"],
            word_count=count_chinese_words(chapter["content"] or ""),
            version_number=int(version),
            assets_updated=0,
            truth_events_written=0,
            fact_assertions_written=0,
            assertions_closed=0,
            postcommit_tasks_scheduled=0,
            idempotent=True,
            message=(
                f"本章已提交过，未重复写入 Canon（已应用变更 {applied} 项）。"
            ),
        )

    # ------------------------------------------------------------------
    # 冲突
    # ------------------------------------------------------------------

    def mark_conflict_intentional(self, conflict_id: str, reason: str) -> ConflictView:
        """标记冲突为有意为之（规格 26.6 第 3 个接口）。"""
        row = self._db.query_one(
            "SELECT * FROM fact_conflicts WHERE conflict_id = ?", (conflict_id,)
        )
        if row is None:
            raise CommitNotFoundError(f"冲突记录 {conflict_id} 不存在。")
        if row["resolution"] != "open":
            raise CommitConflictError(
                f"该冲突已处理（{row['resolution']}），不能重复标记。"
            )
        try:
            self._state.mark_conflict_intentional(conflict_id, reason=reason)
        except CanonWriteError as exc:
            raise CommitBlockedError(str(exc)) from exc
        updated = self._db.query_one(
            "SELECT * FROM fact_conflicts WHERE conflict_id = ?", (conflict_id,)
        )
        assert updated is not None
        return ConflictView(
            conflict_id=updated["conflict_id"],
            project_id=updated["project_id"],
            chapter_id=updated["chapter_id"],
            conflict_type=updated["conflict_type"],
            severity=updated["severity"],
            description=updated["description"],
            resolution=updated["resolution"],
            resolution_reason=updated["resolution_reason"],
            created_at=updated["created_at"],
        )


__all__ = [
    "CheckpointGateReader",
    "CommitBlockedError",
    "CommitConflictError",
    "CommitError",
    "CommitNotFoundError",
    "CommitService",
    "GateState",
    "proposal_id_for",
]
