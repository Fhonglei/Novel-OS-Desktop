"""RevisionPatch 的严格定点应用服务。

补丁只修改章节 draft_content，不调用 StateManager 的 Canon 正文写入口；
用户确认后仍需由 Phase 9 Canon 确认流程提交正式正文。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from database.connection import Database
from database.state_manager import CanonWriteError, new_id, utcnow_iso
from schemas.writing import RevisionPatch, RevisionPatchStatus


class RevisionPatchError(RuntimeError):
    """可映射为 4xx 的补丁领域错误。"""


class RevisionPatchNotFoundError(RevisionPatchError):
    pass


class RevisionPatchConflictError(RevisionPatchError):
    pass


class RevisionPatchService:
    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def draft_hash(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def create(
        self,
        *,
        chapter_id: str,
        target_finding_id: str,
        original_text: str,
        replacement_text: str,
        start_offset: int,
        end_offset: int,
        reason: str,
        base_draft_hash: str,
        job_id: str | None = None,
    ) -> RevisionPatch:
        """保存一个 pending 补丁；创建前验证正文版本和重叠区间。"""
        if self._superseded_reason(target_finding_id) is not None:
            raise RevisionPatchConflictError("该审校意见因切换候选已失效，请根据当前稿的新意见生成修订。")
        current = self._chapter_text(chapter_id)
        if self.draft_hash(current) != base_draft_hash:
            # 同 CommitService：浏览器模式的多标签页是最常见成因，要点名，
            # 否则用户只看到「哈希已变化」这种实现术语（规格 23.1）。
            raise RevisionPatchConflictError(
                "草稿哈希已变化，无法创建基于旧版本的补丁。"
                "常见原因是本章在另一个标签页或窗口里被改过。"
                "请刷新本章正文后重新生成补丁。"
            )
        patch = RevisionPatch(
            patch_id=new_id(), target_finding_id=target_finding_id,
            original_text=original_text, replacement_text=replacement_text,
            start_offset=start_offset, end_offset=end_offset, reason=reason,
            base_draft_hash=base_draft_hash,
            created_at=datetime.now(timezone.utc),
        )
        self._validate_against_text(patch, current)
        self._validate_no_overlap(chapter_id, patch)
        self._insert(chapter_id=chapter_id, job_id=job_id, patch=patch)
        return patch

    def get(self, patch_id: str) -> RevisionPatch:
        row = self._db.query_one("SELECT * FROM revision_patches WHERE patch_id = ?", (patch_id,))
        if row is None:
            raise RevisionPatchNotFoundError(f"RevisionPatch {patch_id} 不存在。")
        return self._from_row(row)

    def list_for_chapter(self, chapter_id: str) -> list[RevisionPatch]:
        rows = self._db.query_all(
            "SELECT * FROM revision_patches WHERE chapter_id = ? ORDER BY created_at, patch_id",
            (chapter_id,),
        )
        return [self._from_row(row) for row in rows]

    def confirm(self, patch_id: str) -> tuple[RevisionPatch, str]:
        patch = self.get(patch_id)
        if patch.status is not RevisionPatchStatus.PENDING:
            raise RevisionPatchConflictError(
                f"补丁当前状态为 {patch.status.value}，不能重复确认。"
            )
        # 读正文、校验 hash、整章覆写 draft_content 必须在同一个事务里：
        # 事务持有连接锁，否则读完到写入之间用户的一次自动保存会被这里
        # 用「旧正文 + 补丁」整段盖掉——hash 校验在读的那一刻是对的，
        # 写的那一刻已经过期。标记失效要在事务外做，否则随回滚一起丢掉。
        conflict: RevisionPatchConflictError | None = None
        with self._db.transaction():
            current = self._chapter_text_for_patch(patch_id)
            try:
                self._validate_against_text(patch, current)
                self._validate_no_overlap(chapter_id=None, patch_id=patch_id, patch=patch)
            except RevisionPatchConflictError as exc:
                conflict = exc
            else:
                updated = (
                    current[:patch.start_offset] + patch.replacement_text
                    + current[patch.end_offset:]
                )
                new_hash = self.draft_hash(updated)
                self._write_confirmed(patch_id, updated)
        if conflict is not None:
            self._mark_stale(patch_id)
            raise conflict
        patch.status = RevisionPatchStatus.APPLIED
        return patch, new_hash

    def _write_confirmed(self, patch_id: str, updated: str) -> None:
        with self._db.transaction():
            self._db.execute(
                "UPDATE chapters SET draft_content = ?, updated_at = ? WHERE chapter_id = "
                "(SELECT chapter_id FROM revision_patches WHERE patch_id = ?)",
                (updated, utcnow_iso(), patch_id),
            )
            self._db.execute(
                "UPDATE revision_patches SET user_decision = 'accepted', decided_at = ? "
                "WHERE patch_id = ? AND user_decision = 'pending'",
                (utcnow_iso(), patch_id),
            )

    def reject(self, patch_id: str, reason: str) -> RevisionPatch:
        if not reason.strip():
            raise RevisionPatchError("拒绝补丁必须填写原因。")
        patch = self.get(patch_id)
        if patch.status is not RevisionPatchStatus.PENDING:
            raise RevisionPatchConflictError(
                f"补丁当前状态为 {patch.status.value}，不能重复拒绝。"
            )
        with self._db.transaction():
            raw = json.loads(self._db.query_scalar("SELECT edits FROM revision_patches WHERE patch_id = ?", (patch_id,)) or "[]")
            if raw:
                raw[0]["reject_reason"] = reason.strip()
            self._db.execute(
                "UPDATE revision_patches SET edits = ?, user_decision = 'rejected', decided_at = ? "
                "WHERE patch_id = ? AND user_decision = 'pending'",
                (json.dumps(raw, ensure_ascii=False), utcnow_iso(), patch_id),
            )
        patch.status = RevisionPatchStatus.REJECTED
        patch.reject_reason = reason.strip()
        return patch

    def _chapter_text(self, chapter_id: str) -> str:
        row = self._db.query_one(
            "SELECT content, draft_content FROM chapters WHERE chapter_id = ?", (chapter_id,)
        )
        if row is None:
            raise RevisionPatchNotFoundError(f"章节 {chapter_id} 不存在。")
        return row["draft_content"] or row["content"] or ""

    def _chapter_text_for_patch(self, patch_id: str) -> str:
        row = self._db.query_one(
            "SELECT c.content, c.draft_content FROM chapters c "
            "JOIN revision_patches p ON p.chapter_id = c.chapter_id WHERE p.patch_id = ?",
            (patch_id,),
        )
        if row is None:
            raise RevisionPatchNotFoundError(f"RevisionPatch {patch_id} 不存在。")
        return row["draft_content"] or row["content"] or ""

    def _validate_against_text(self, patch: RevisionPatch, current: str) -> None:
        if self.draft_hash(current) != patch.base_draft_hash:
            raise RevisionPatchConflictError(
                "草稿哈希冲突，补丁已过期，请重新生成。"
                "本章正文在补丁生成之后被改过——可能来自另一个标签页、"
                "也可能是先应用了另一个补丁。"
            )
        if patch.end_offset > len(current):
            raise RevisionPatchConflictError("补丁 offset 越界，无法应用。")
        if patch.original_text != current[patch.start_offset:patch.end_offset]:
            raise RevisionPatchConflictError("补丁 original_text 与当前正文不匹配。")
        if patch.start_offset == 0 and patch.end_offset == len(current):
            raise RevisionPatchConflictError("禁止使用 RevisionPatch 整章替换正文。")

    def _validate_no_overlap(self, chapter_id: str | None, patch: RevisionPatch, *, patch_id: str | None = None) -> None:
        rows = self._db.query_all(
            "SELECT patch_id, edits, user_decision FROM revision_patches WHERE chapter_id = ? "
            "AND user_decision = 'pending'", (chapter_id if patch_id is None else self._chapter_id(patch_id),),
        )
        for row in rows:
            if row["patch_id"] == patch.patch_id:
                continue
            other = self._from_row(row)
            if other.status is RevisionPatchStatus.STALE:
                continue
            if max(patch.start_offset, other.start_offset) < min(patch.end_offset, other.end_offset):
                raise RevisionPatchConflictError("补丁与已有 pending 补丁的 offset 区间重叠。")

    def _chapter_id(self, patch_id: str) -> str:
        row = self._db.query_one("SELECT chapter_id FROM revision_patches WHERE patch_id = ?", (patch_id,))
        if row is None:
            raise RevisionPatchNotFoundError(f"RevisionPatch {patch_id} 不存在。")
        return str(row["chapter_id"])

    def _insert(self, *, chapter_id: str, job_id: str | None, patch: RevisionPatch) -> None:
        with self._db.transaction():
            self._db.execute(
                "INSERT INTO revision_patches "
                "(patch_id, job_id, chapter_id, based_on_findings, edits, unresolved_findings, user_decision, created_at) "
                "VALUES (?, ?, ?, ?, ?, '[]', 'pending', ?)",
                (patch.patch_id, job_id, chapter_id,
                 json.dumps([patch.target_finding_id], ensure_ascii=False),
                 json.dumps([patch.model_dump(mode="json")], ensure_ascii=False),
                 patch.created_at.isoformat()),
            )

    def _mark_stale(self, patch_id: str) -> None:
        with self._db.transaction():
            self._db.execute(
                "UPDATE revision_patches SET user_decision = 'rejected', decided_at = ? "
                "WHERE patch_id = ? AND user_decision = 'pending'",
                (utcnow_iso(), patch_id),
            )

    def _superseded_reason(self, finding_id: str) -> str | None:
        row = self._db.query_one(
            "SELECT superseded_reason FROM finding_supersessions WHERE finding_id = ?",
            (finding_id,),
        )
        return (str(row["superseded_reason"] or "来源意见已因换稿失效。") if row is not None else None)

    def _from_row(self, row: Any) -> RevisionPatch:
        raw = json.loads(row["edits"] or "[]")
        if not raw:
            raise RevisionPatchError("数据库中的 RevisionPatch 缺少 edits 数据。")
        payload = dict(raw[0])
        decision = row["user_decision"]
        payload["status"] = {
            "pending": RevisionPatchStatus.PENDING.value,
            "accepted": RevisionPatchStatus.APPLIED.value,
            "rejected": RevisionPatchStatus.REJECTED.value,
        }.get(decision, RevisionPatchStatus.STALE.value)
        if decision == "pending":
            superseded_reason = self._superseded_reason(str(payload.get("target_finding_id", "")))
            if superseded_reason is not None:
                # 失效来自换稿，不伪造用户拒绝；列表和确认接口读到同一种状态。
                payload["status"] = RevisionPatchStatus.STALE.value
                payload["stale_reason"] = superseded_reason
                payload["reject_reason"] = None
        if decision == "rejected" and not payload.get("reject_reason"):
            # 不能用 setdefault：入库的 edits JSON **带着** `reject_reason: null`
            # 这个键，所以 setdefault 认为它已有值，不会填。
            #
            # 后果是实打实的用户可见故障，而且界面上不报错：
            # `_mark_stale` 把 user_decision 改成 'rejected' 但不写原因
            # （它表达的是「补丁过期」，不是「用户拒绝」），于是那一行读回来时
            # status=REJECTED 而 reject_reason=None，撞上 RevisionPatch 的
            # 「拒绝状态必须提供 reject_reason」校验直接抛 ValidationError。
            # 而 `list_for_chapter` 是逐行映射的——**一条过期补丁会让整章的补丁
            # 列表读不出来**，修订记录面板整块打不开，正文标红全部消失。
            #
            # 触发路径很日常：正文改动之后才去确认一条补丁，confirm 里校验失败
            # 就会 `_mark_stale`。
            #
            # 文案说「位置已失效」而不是「用户拒绝了」：库里区分不了这两件事
            # （user_decision 的 CHECK 锁死在四个值里，没有 'stale'），但用户
            # 主动拒绝时 `reject` 一定把原因写进 edits JSON，所以走到这里的
            # 只剩过期这一种。
            payload["reject_reason"] = "该补丁的位置已失效（正文在生成之后改过），已作废。"
        return RevisionPatch.model_validate(payload)


__all__ = ["RevisionPatchConflictError", "RevisionPatchError", "RevisionPatchNotFoundError", "RevisionPatchService"]
