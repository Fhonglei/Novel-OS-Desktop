"""State Manager：唯一 Canon 写入口。

规格依据：
- 最高原则 11：State Manager 是唯一 Canon 写入口。
- 最高原则 12：Agent 只能输出结构化结果、审稿意见或变更提案，
  不能直接修改正式数据库 Canon。
- 最高原则 13：草稿不是事实。只有用户确认后的章节修订才能成为 Canon。
- 第 23.1 节：数据库写入必须用事务，失败回滚并保留草稿。
- 第 25.1 节「不可放宽项」：只有 State Manager 能写 Canon。

## 这个模块的边界

**只有这个模块能把 status 写成 'canon'。** 其他模块通过 Repository
（repositories.py）只读访问，没有写方法。`backend/agents/` 与
`backend/workflows/crews/` 不得导入本模块——有一条架构守卫测试
（tests/test_architecture_guards.py）用 ast 解析强制这一点。

## Canon 写入的两条硬规则

1. **必须有用户确认来源。** 每个 Canon 写入方法都要求传入 `confirmed_by`，
   取值只能是 'user'（用户在确认界面勾选）或 'import'（用户主动导入旧文）。
   没有第三个选项——Agent 无法表达「请直接写入 Canon」。
2. **必须同时写变更历史。** Canon 变更不留痕视为 bug。
   `_write_asset_history()` 与业务写入在同一事务，无法只写一半。
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from database.connection import Database
from schemas.bible import (
    ALLOWED_TRANSITIONS,
    ASSET_TYPE_LABELS,
    CANON_FORBIDDEN_TYPES,
)
from schemas.bible import AssetStatus as AssetStatusEnum
from schemas.bible import AssetType as AssetTypeEnum

logger = logging.getLogger("novel_os.state_manager")

#: Canon 写入的合法来源。刻意不含 'agent'。
ConfirmedBy = Literal["user", "import"]

#: 三层分层的取值（规格 10.1）。
#:
#: 这里用 Literal 而不是 schemas.bible.AssetStatus 枚举：本模块是数据层，
#: 参数直接落进 SQL，用字符串少一层转换。分层的**规则**（哪些迁移合法、
#: 哪些类型不能进 Canon）仍然只有一份，在 schemas/bible.py 里，
#: 本模块导入使用，不复制。
AssetStatus = Literal["canon", "plan", "candidate"]

#: 生命周期取值（迁移 004 的 bible_asset_lifecycle 表）。
#: 与 status 正交：status 管分层，lifecycle 管这条记录是否还可见。
AssetLifecycle = Literal["active", "rejected", "deleted"]


def utcnow_iso() -> str:
    """统一的时间戳格式。全库用 ISO 8601 UTC 字符串。"""
    return datetime.now(timezone.utc).isoformat()


def new_id() -> str:
    """生成主键。用 uuid4 的十六进制串，无连字符，便于拼接与日志。"""
    return uuid.uuid4().hex


def count_chinese_words(text: str) -> int:
    """中文字数统计。

    规格 29.3：字数是确定性任务，用代码统计，不做成 Agent。
    「中文字数按字符数计，排除空白与常见标点」。
    """
    excluded = set(" \t\n\r　")
    punctuation = set("，。！？；：、“”‘’（）《》〈〉—…·「」『』【】,.!?;:\"'()<>-[]{}")
    return sum(1 for ch in text if ch not in excluded and ch not in punctuation)


class CanonWriteError(RuntimeError):
    """Canon 写入被拒绝。面向用户的错误信息必须是中文（规格 23.1）。"""


class AssetStatusTransitionError(CanonWriteError):
    """非法的分层迁移（规格 10.1、phase-0-design 第 4.2 项）。

    单独一个异常类型是为了让 API 层能区分「这个操作在当前状态下不允许」
    （409 Conflict）与「参数有问题」（400 Bad Request）——
    两者对用户意味着完全不同的下一步动作。
    """


@dataclass
class AssetChange:
    """一项待写入的资产变更。

    对应规格 18.4 的 Canon 变更确认界面里的一行。
    """
    asset_id: str
    #: 新的 payload。None 表示只改 status 不改内容。
    new_payload: dict[str, Any] | None = None
    new_status: AssetStatus | None = None
    reason: str | None = None


@dataclass
class TruthEventInput:
    """一条待写入的 TruthEvent（规格 14.1）。"""
    chapter_id: str
    event_type: str
    subject_id: str
    predicate: str
    object_id: str | None = None
    value_before: str | None = None
    value_after: str | None = None
    scene_index: int | None = None
    timeline_position: int | None = None
    confidence: float = 1.0
    source_span_start: int | None = None
    source_span_end: int | None = None
    caused_by: list[str] = field(default_factory=list)


@dataclass
class FactAssertionInput:
    """一条待写入的 FactAssertion（规格 14.2）。"""
    entity_id: str
    attribute: str
    value: str
    valid_from_chapter: int
    derived_from_events: list[str] = field(default_factory=list)


@dataclass
class CommitResult:
    """提交结果，用于向用户报告实际写入了什么。"""
    chapter_id: str
    word_count: int
    version_number: int
    assets_updated: int
    truth_events_written: int
    fact_assertions_written: int
    assertions_closed: int
    postcommit_tasks_scheduled: int


class StateManager:
    """唯一 Canon 写入口。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    # ========================================================================
    # 章节正文
    # ========================================================================

    def save_chapter_draft(self, chapter_id: str, draft_content: str) -> None:
        """保存草稿。

        草稿不是事实（规格最高原则 13），所以：
        - 写 draft_content，不动 content
        - 不改 status 为 committed
        - 不写 chapter_versions（草稿不产生正式版本）
        - 不触发 FTS5 更新（触发器只监听 content 所在行的变化，
          这里改的是 draft_content，正文列未变，FTS 索引内容不受影响）
        """
        with self._db.transaction():
            affected = self._db.execute(
                """
                UPDATE chapters
                SET draft_content = ?, updated_at = ?
                WHERE chapter_id = ?
                """,
                (draft_content, utcnow_iso(), chapter_id),
            )
        if affected == 0:
            raise CanonWriteError(f"章节 {chapter_id} 不存在，无法保存草稿。")

    def save_chapter_content(
        self,
        chapter_id: str,
        content: str,
        *,
        source: Literal["user", "agent", "commit", "import"],
        source_detail: str | None = None,
    ) -> int:
        """写入章节正文并生成一个历史版本。返回新版本号。

        `source='user'` 是用户手动编辑（规格 26.2 `PUT /api/chapters/{id}`）。
        `source='agent'` 是用户确认了 RevisionPatch 后应用修订——
        注意即使标 agent，也必须是用户确认过的（规格第 6 章：
        所有 AI 修改必须先显示 diff，用户确认后才写入正文）。
        """
        word_count = count_chinese_words(content)
        now = utcnow_iso()

        with self._db.transaction():
            row = self._db.query_one(
                "SELECT chapter_id FROM chapters WHERE chapter_id = ?", (chapter_id,)
            )
            if row is None:
                raise CanonWriteError(f"章节 {chapter_id} 不存在，无法写入正文。")

            next_version = (
                self._db.query_scalar(
                    "SELECT COALESCE(MAX(version_number), 0) + 1 FROM chapter_versions WHERE chapter_id = ?",
                    (chapter_id,),
                )
                or 1
            )

            self._db.execute(
                """
                INSERT INTO chapter_versions
                    (version_id, chapter_id, version_number, content, word_count,
                     source, source_detail, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (new_id(), chapter_id, next_version, content, word_count,
                 source, source_detail, now),
            )

            # 更新正文。FTS5 触发器会自动同步索引。
            self._db.execute(
                """
                UPDATE chapters
                SET content = ?, word_count = ?, updated_at = ?
                WHERE chapter_id = ?
                """,
                (content, word_count, now, chapter_id),
            )

        return int(next_version)

    # ========================================================================
    # Story Bible 资产
    # ========================================================================

    def create_asset(
        self,
        *,
        project_id: str,
        asset_type: str,
        name: str,
        payload: dict[str, Any],
        summary: str | None = None,
        status: AssetStatus = "candidate",
        proposed_by_agent: str | None = None,
        proposed_in_run: str | None = None,
        tags: list[str] | None = None,
        confirmed_by: ConfirmedBy | None = None,
        reason: str | None = None,
        canon_since_chapter: int | None = None,
    ) -> str:
        """创建资产。返回 asset_id。

        默认 status='candidate'：Agent 生成的提案一律先落 candidate，
        不影响后续生成（规格 10.1）。

        若要直接创建为 canon（用户手动录入表单、或导入旧文），
        必须显式传 status='canon' 并给出 confirmed_by。
        """
        if status == "canon" and confirmed_by is None:
            raise CanonWriteError(
                "创建 Canon 资产必须提供 confirmed_by（'user' 或 'import'）。"
                "Agent 不能直接创建 Canon —— 请先创建 candidate 提案，由用户确认。"
            )
        if status == "canon":
            self._reject_canon_forbidden_type(asset_type)

        asset_id = new_id()
        now = utcnow_iso()
        payload_json = json.dumps(payload, ensure_ascii=False)

        with self._db.transaction():
            self._db.execute(
                """
                INSERT INTO bible_assets
                    (asset_id, project_id, asset_type, name, summary, payload, status,
                     proposed_by_agent, proposed_in_run, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (asset_id, project_id, asset_type, name, summary, payload_json,
                 status, proposed_by_agent, proposed_in_run, now, now),
            )

            if canon_since_chapter is not None:
                self._db.execute(
                    "UPDATE bible_assets SET canon_since_chapter = ? WHERE asset_id = ?",
                    (canon_since_chapter, asset_id),
                )

            if tags:
                self._db.execute_many(
                    "INSERT OR IGNORE INTO asset_tags (asset_id, tag) VALUES (?, ?)",
                    [(asset_id, tag) for tag in tags],
                )

            self._write_asset_history(
                asset_id=asset_id,
                change_type="create",
                old_payload=None,
                new_payload=payload_json,
                old_status=None,
                new_status=status,
                # 归因按实际来源写：用户手工录入是 'user'，导入旧文是 'import'，
                # Agent 提案落 candidate 是 'state_manager'（不是用户直接动作，
                # 但也不是 Agent 自己写的——是本模块代 Agent 落库）。
                changed_by=confirmed_by or "state_manager",
                reason=reason,
                chapter_id=None,
                now=now,
            )

        return asset_id

    def update_asset(
        self,
        asset_id: str,
        *,
        name: str | None = None,
        summary: str | None = None,
        payload: dict[str, Any] | None = None,
        tags: list[str] | None = None,
        confirmed_by: ConfirmedBy | None = None,
        reason: str | None = None,
        chapter_id: str | None = None,
    ) -> None:
        """修改资产内容（规格 26.3 `PUT /api/bible/{asset_type}/{asset_id}`）。

        **不改 status。** 分层迁移走 `change_asset_status()`——
        把两件事合成一个方法会让「这次调用到底改了什么」难以从
        变更历史里读出来。

        改 Canon 资产是 Canon 写入，因此要求 `confirmed_by` 与 `reason`：
        几十章后回看历史时，没有原因的 Canon 变更等于没有留痕。

        `payload` 是整体替换而非合并。合并语义无法表达「删掉某个字段」，
        且会让校验结果依赖历史状态。

        `tags=None` 表示不动标签，`tags=[]` 表示清空。
        """
        now = utcnow_iso()

        with self._db.transaction():
            row = self._require_asset(asset_id, action="修改")
            old_status = row["status"]
            old_payload = row["payload"]

            # 什么都没传就什么都不做。一条没有实际变化的历史记录只会
            # 让审计日志变长而不增加任何信息——空 PUT 请求不该留痕。
            # 这个判断必须在 Canon 确认要求之前：无变更时没理由要求确认。
            if name is None and summary is None and payload is None and tags is None:
                return

            if old_status == "canon":
                if confirmed_by is None:
                    raise CanonWriteError(
                        "修改 Canon 资产必须提供 confirmed_by（'user' 或 'import'）。"
                        "Canon 是已确认的事实，只有用户能改（规格最高原则 11、13）。"
                    )
                if not (reason or "").strip():
                    raise CanonWriteError(
                        "修改 Canon 资产必须填写变更原因。"
                        "没有原因的 Canon 变更在几十章后无法回溯，等于没有留痕。"
                    )

            payload_json = (
                json.dumps(payload, ensure_ascii=False) if payload is not None else old_payload
            )

            self._db.execute(
                """
                UPDATE bible_assets
                SET name = COALESCE(?, name),
                    summary = CASE WHEN ? THEN ? ELSE summary END,
                    payload = ?,
                    updated_at = ?
                WHERE asset_id = ?
                """,
                # summary 用显式开关而非 COALESCE：None 在这里是「不改」，
                # 但用户也可能想把 summary 清空成 NULL，两者必须能区分。
                (name, summary is not None, summary, payload_json, now, asset_id),
            )

            if tags is not None:
                self._replace_asset_tags(asset_id, tags)

            self._write_asset_history(
                asset_id=asset_id,
                change_type="update",
                old_payload=old_payload,
                new_payload=payload_json,
                old_status=old_status,
                new_status=old_status,
                changed_by=confirmed_by or "state_manager",
                reason=reason,
                chapter_id=chapter_id,
                now=now,
            )

    def change_asset_status(
        self,
        asset_id: str,
        target_status: AssetStatus,
        *,
        confirmed_by: ConfirmedBy,
        reason: str | None = None,
        chapter_id: str | None = None,
        canon_since_chapter: int | None = None,
        new_payload: dict[str, Any] | None = None,
    ) -> None:
        """变更分层（规格 10.1、26.3 `POST /api/proposals/{id}/accept`）。

        合法迁移由 `schemas.bible.ALLOWED_TRANSITIONS` 定义，本方法与
        Service 层查的是同一份表——规则只有一处定义，不复制。

            candidate ──> canon / plan
            plan      ──> canon / candidate
            canon     ──> 无出边

        `canon` 没有出边是刻意的。要更正一条错误的 Canon，走
        `update_asset()`（改内容，带用户确认与原因）或 `delete_asset()`
        （软删除），而不是把它降回 candidate——后者会让
        「Canon 是已确认的事实」这条保证失效（规格最高原则 13）。

        `confirmed_by` 必填且只能是 'user' / 'import'：任何分层变更都是
        用户动作，Agent 在类型层面无法表达越权意图（规格最高原则 12）。
        """
        now = utcnow_iso()

        with self._db.transaction():
            row = self._require_asset(asset_id, action="变更分层")
            old_status: str = row["status"]
            old_payload: str = row["payload"]
            asset_type: str = row["asset_type"]

            if target_status == "canon":
                self._reject_canon_forbidden_type(asset_type)

            if old_status == target_status:
                # 同层不算迁移。有内容变更就当作一次 update，
                # 没有则什么都不做——这让 commit_chapter 重复勾选同一项时幂等。
                if new_payload is None:
                    logger.info(
                        "资产 %s 已处于 %s 层，无变更需要写入。", asset_id, target_status
                    )
                    return
                payload_json = json.dumps(new_payload, ensure_ascii=False)
                self._db.execute(
                    """
                    UPDATE bible_assets
                    SET payload = ?,
                        canon_since_chapter = COALESCE(?, canon_since_chapter),
                        updated_at = ?
                    WHERE asset_id = ?
                    """,
                    (payload_json, canon_since_chapter, now, asset_id),
                )
                self._write_asset_history(
                    asset_id=asset_id,
                    change_type="update",
                    old_payload=old_payload,
                    new_payload=payload_json,
                    old_status=old_status,
                    new_status=target_status,
                    changed_by=confirmed_by,
                    reason=reason,
                    chapter_id=chapter_id,
                    now=now,
                )
                return

            self._require_legal_transition(old_status, target_status)

            payload_json = (
                json.dumps(new_payload, ensure_ascii=False)
                if new_payload is not None
                else old_payload
            )

            self._db.execute(
                """
                UPDATE bible_assets
                SET status = ?,
                    payload = ?,
                    canon_since_chapter = COALESCE(?, canon_since_chapter),
                    updated_at = ?
                WHERE asset_id = ?
                """,
                (target_status, payload_json, canon_since_chapter, now, asset_id),
            )

            self._write_asset_history(
                asset_id=asset_id,
                change_type="status_change" if new_payload is None else "update",
                old_payload=old_payload,
                new_payload=payload_json,
                old_status=old_status,
                new_status=target_status,
                changed_by=confirmed_by,
                reason=reason,
                chapter_id=chapter_id,
                now=now,
            )

    def promote_asset_to_canon(
        self,
        asset_id: str,
        *,
        confirmed_by: ConfirmedBy,
        chapter_id: str | None = None,
        canon_since_chapter: int | None = None,
        reason: str | None = None,
        new_payload: dict[str, Any] | None = None,
    ) -> None:
        """把资产提升为 Canon（规格 26.3 `POST /api/proposals/{id}/accept`）。

        这是 candidate/plan -> canon 的唯一路径。
        `change_asset_status()` 的便捷包装，`commit_chapter()` 用它。
        """
        self.change_asset_status(
            asset_id,
            "canon",
            confirmed_by=confirmed_by,
            reason=reason,
            chapter_id=chapter_id,
            canon_since_chapter=canon_since_chapter,
            new_payload=new_payload,
        )

    def reject_asset(
        self,
        asset_id: str,
        *,
        reason: str | None = None,
        confirmed_by: ConfirmedBy = "user",
    ) -> None:
        """拒绝提案（规格 26.3 `POST /api/proposals/{id}/reject`）。

        不物理删除：保留记录便于回溯「当时否掉了什么」。
        写 `bible_asset_lifecycle` 的 `rejected` 行，资产随即从所有正常
        查询（`active_bible_assets` 视图）里消失，但内容与历史完整保留，
        可用 `restore_asset()` 恢复。

        Phase 1 的实现只写 history、status 仍是 candidate，
        于是被拒提案会继续出现在待确认列表里。迁移 004 的侧表修正了这点。

        `canon` 资产不能被「拒绝」——它已经是确认过的事实，
        要移除请用 `delete_asset()`，语义更准确也更醒目。
        """
        now = utcnow_iso()

        with self._db.transaction():
            row = self._require_asset(asset_id, action="拒绝")
            if row["status"] == "canon":
                raise AssetStatusTransitionError(
                    "这条设定已是 Canon（已确认的事实），不能作为提案拒绝。"
                    "如果确实要移除它，请使用删除操作——那会保留变更历史与关联事实。"
                )
            if row["lifecycle"] == "rejected":
                logger.info("资产 %s 已是被拒绝状态，无需重复拒绝。", asset_id)
                return

            self._set_asset_lifecycle(
                asset_id,
                lifecycle="rejected",
                reason=reason or "用户拒绝该提案",
                changed_by=confirmed_by,
                now=now,
            )

            self._write_asset_history(
                asset_id=asset_id,
                change_type="status_change",
                old_payload=row["payload"],
                new_payload=row["payload"],
                old_status=row["status"],
                new_status=row["status"],
                changed_by=confirmed_by,
                reason=reason or "用户拒绝该提案",
                chapter_id=None,
                now=now,
            )

    def delete_asset(
        self,
        asset_id: str,
        *,
        confirmed_by: ConfirmedBy = "user",
        reason: str | None = None,
    ) -> None:
        """删除资产（规格 26.3 `DELETE /api/bible/{asset_type}/{asset_id}`）。

        **软删除。** 理由是外键：`bible_assets` 是 `truth_events.subject_id`
        与 `fact_assertions.entity_id` 的上游，两者都是 ON DELETE CASCADE。
        硬删一个角色资产会静默删掉关于他的全部 TruthEvent 与 FactAssertion，
        `bible_asset_history` 也会一并消失——审计链断裂，用户收不到任何提示。

        软删除后资产从所有正常查询里消失，外键关系与历史完整保留，
        可用 `restore_asset()` 恢复。
        """
        now = utcnow_iso()

        with self._db.transaction():
            row = self._require_asset(asset_id, action="删除")
            if row["lifecycle"] == "deleted":
                logger.info("资产 %s 已删除，无需重复删除。", asset_id)
                return

            self._set_asset_lifecycle(
                asset_id,
                lifecycle="deleted",
                reason=reason,
                changed_by=confirmed_by,
                now=now,
            )

            self._write_asset_history(
                asset_id=asset_id,
                change_type="delete",
                old_payload=row["payload"],
                new_payload=None,
                old_status=row["status"],
                new_status=row["status"],
                changed_by=confirmed_by,
                reason=reason,
                chapter_id=None,
                now=now,
            )

        logger.info(
            "资产 %s 已删除（软删除，可恢复），原状态 %s。", asset_id, row["status"]
        )

    def restore_asset(
        self,
        asset_id: str,
        *,
        confirmed_by: ConfirmedBy = "user",
        reason: str | None = None,
    ) -> None:
        """恢复被拒绝或已删除的资产。

        规格没有明确要求这个接口，但既然拒绝与删除都是可逆的软操作，
        提供恢复路径才让「可逆」成立——否则用户误删一条角色设定后，
        数据其实还在库里，却没有任何办法拿回来。
        """
        now = utcnow_iso()

        with self._db.transaction():
            row = self._require_asset(asset_id, action="恢复")
            if row["lifecycle"] == "active":
                logger.info("资产 %s 未被拒绝或删除，无需恢复。", asset_id)
                return

            previous = row["lifecycle"]
            self._db.execute(
                "DELETE FROM bible_asset_lifecycle WHERE asset_id = ?", (asset_id,)
            )
            self._db.execute(
                "UPDATE bible_assets SET updated_at = ? WHERE asset_id = ?", (now, asset_id)
            )

            self._write_asset_history(
                asset_id=asset_id,
                change_type="status_change",
                old_payload=row["payload"],
                new_payload=row["payload"],
                old_status=row["status"],
                new_status=row["status"],
                changed_by=confirmed_by,
                reason=reason or f"用户恢复了此前被标记为「{previous}」的资产",
                chapter_id=None,
                now=now,
            )

    def set_asset_tags(
        self,
        asset_id: str,
        tags: list[str],
        *,
        confirmed_by: ConfirmedBy = "user",
        reason: str | None = None,
    ) -> None:
        """整体替换资产标签（规格 11.2 标签命中检索的数据来源）。

        标签会决定这条设定是否被注入上下文，因此改标签也要留痕——
        「为什么第 40 章之后这个角色的设定不再出现在上下文里」
        这类问题只能靠历史回答。
        """
        now = utcnow_iso()
        with self._db.transaction():
            row = self._require_asset(asset_id, action="修改标签")
            old_tags = self._current_tags(asset_id)
            new_tags = self._normalize_tags(tags)
            if old_tags == new_tags:
                return

            self._replace_asset_tags(asset_id, tags)
            self._db.execute(
                "UPDATE bible_assets SET updated_at = ? WHERE asset_id = ?", (now, asset_id)
            )

            self._write_asset_history(
                asset_id=asset_id,
                change_type="update",
                old_payload=row["payload"],
                new_payload=row["payload"],
                old_status=row["status"],
                new_status=row["status"],
                changed_by=confirmed_by,
                reason=reason
                or f"标签变更：{'、'.join(old_tags) or '(无)'} → {'、'.join(new_tags) or '(无)'}",
                chapter_id=None,
                now=now,
            )

    # ---------- 资产内部辅助 ----------

    def _require_asset(self, asset_id: str, *, action: str) -> dict[str, Any]:
        """取资产及其生命周期状态，不存在就报错。

        必须在事务内调用：读出来的状态紧接着被用于写入判定，
        中间不能有其他写入插进来。
        """
        row = self._db.query_one(
            """
            SELECT a.asset_id, a.project_id, a.asset_type, a.name, a.summary,
                   a.payload, a.status, a.canon_since_chapter,
                   COALESCE(l.lifecycle, 'active') AS lifecycle
            FROM bible_assets AS a
            LEFT JOIN bible_asset_lifecycle AS l ON l.asset_id = a.asset_id
            WHERE a.asset_id = ?
            """,
            (asset_id,),
        )
        if row is None:
            raise CanonWriteError(f"资产 {asset_id} 不存在，无法{action}。")
        return dict(row)

    def _require_legal_transition(self, old_status: str, target_status: str) -> None:
        """校验分层迁移合法（规格 10.1）。"""
        try:
            old = AssetStatusEnum(old_status)
            target = AssetStatusEnum(target_status)
        except ValueError as exc:
            raise AssetStatusTransitionError(
                f"分层取值非法：{old_status} → {target_status}。"
                "规格 10.1 只定义了 canon、plan、candidate 三层。"
            ) from exc

        if target in ALLOWED_TRANSITIONS[old]:
            return

        if old is AssetStatusEnum.CANON:
            raise AssetStatusTransitionError(
                "这条设定已是 Canon（已确认的事实），不能降级为计划或提案。"
                "Canon 一旦确立就不可自动降级（规格最高原则 13）。"
                "如果内容需要更正，请直接修改它并填写变更原因；"
                "如果整条设定不该存在，请删除它——两种做法都会留下变更历史。"
            )

        allowed = "、".join(sorted(s.value for s in ALLOWED_TRANSITIONS[old])) or "(无)"
        raise AssetStatusTransitionError(
            f"不允许从「{old_status}」迁移到「{target_status}」。"
            f"当前允许的迁移目标：{allowed}。"
        )

    def _reject_canon_forbidden_type(self, asset_type: str) -> None:
        """拦住不该成为 Canon 的类型。

        `reference`（参考素材与灵感片段）是外部素材，不是小说内的事实。
        让它进 Canon 会让「Canon 是已确认的小说事实」这条定义变模糊，
        也会把参考素材注入到正文生成的上下文里——
        规格 11.2 的固定注入清单里没有这一类。
        """
        try:
            kind = AssetTypeEnum(asset_type)
        except ValueError:
            # 未知类型由数据库的 CHECK 约束拦下，这里不重复报错。
            return
        if kind in CANON_FORBIDDEN_TYPES:
            label = ASSET_TYPE_LABELS[kind]
            raise AssetStatusTransitionError(
                f"「{label}」不能成为 Canon。它是外部素材与灵感，"
                "不是小说内已确认的事实，也不会被注入正文生成的上下文。"
                "如果其中的内容确实要成为设定，请据它新建对应类型的资产。"
            )

    @staticmethod
    def _normalize_tags(tags: list[str]) -> list[str]:
        """去空白、去空串、去重、排序。

        排序让「标签是否变化」的比较稳定：用户调整标签顺序不该产生一条
        毫无信息量的变更历史。
        """
        cleaned = {tag.strip() for tag in tags if tag and tag.strip()}
        return sorted(cleaned)

    def _current_tags(self, asset_id: str) -> list[str]:
        rows = self._db.query_all(
            "SELECT tag FROM asset_tags WHERE asset_id = ? ORDER BY tag", (asset_id,)
        )
        return [row["tag"] for row in rows]

    def _replace_asset_tags(self, asset_id: str, tags: list[str]) -> None:
        """整体替换标签。必须在事务内调用。"""
        self._db.execute("DELETE FROM asset_tags WHERE asset_id = ?", (asset_id,))
        normalized = self._normalize_tags(tags)
        if normalized:
            self._db.execute_many(
                "INSERT OR IGNORE INTO asset_tags (asset_id, tag) VALUES (?, ?)",
                [(asset_id, tag) for tag in normalized],
            )

    def _set_asset_lifecycle(
        self,
        asset_id: str,
        *,
        lifecycle: Literal["rejected", "deleted"],
        reason: str | None,
        changed_by: ConfirmedBy,
        now: str,
    ) -> None:
        """写生命周期侧表。必须在事务内调用。

        只有非 active 状态才有行；恢复时删行而不是写 'active'
        （见迁移 004 的说明）。
        """
        self._db.execute(
            """
            INSERT INTO bible_asset_lifecycle
                (asset_id, lifecycle, reason, changed_by, changed_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(asset_id) DO UPDATE SET
                lifecycle = excluded.lifecycle,
                reason = excluded.reason,
                changed_by = excluded.changed_by,
                changed_at = excluded.changed_at
            """,
            (asset_id, lifecycle, reason, changed_by, now),
        )

    def _write_asset_history(
        self,
        *,
        asset_id: str,
        change_type: str,
        old_payload: str | None,
        new_payload: str | None,
        old_status: str | None,
        new_status: str | None,
        changed_by: str,
        reason: str | None,
        chapter_id: str | None,
        now: str,
    ) -> None:
        """写变更历史。

        Canon 变更不留痕视为 bug，因此这个方法与业务写入在同一事务，
        无法只写一半。所有对外方法都必须调它。
        """
        self._db.execute(
            """
            INSERT INTO bible_asset_history
                (history_id, asset_id, change_type, old_payload, new_payload,
                 old_status, new_status, changed_by, reason, chapter_id, changed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (new_id(), asset_id, change_type, old_payload, new_payload,
             old_status, new_status, changed_by, reason, chapter_id, now),
        )

    # ========================================================================
    # 原子提交（规格 8.1 第 16 步、第 16 章）
    # ========================================================================

    def commit_chapter(
        self,
        chapter_id: str,
        *,
        content: str,
        confirmed_by: ConfirmedBy = "user",
        asset_changes: list[AssetChange] | None = None,
        truth_events: list[TruthEventInput] | None = None,
        fact_assertions: list[FactAssertionInput] | None = None,
        schedule_postcommit: bool = True,
    ) -> CommitResult:
        """提交章节：在同一事务内写入正文与全部 Canon 变更。

        规格 8.1 第 16 步「用户确认后 State Manager 原子提交」，
        第 16 章「必须在同一事务内写入 Canon，然后异步执行后处理」。

        这是整个项目最关键的写入路径。要么全成功，要么全回滚——
        不允许出现「正文提交了但事实没写」或「事实写了但正文是旧的」。

        Args:
            content: 用户确认后的最终正文。
            asset_changes: 用户在 Canon 变更确认界面勾选的资产变更
                （规格 18.4）。未勾选的项不传进来。
            truth_events: 本章提取的事实事件，将写为 status='canon'。
            fact_assertions: 派生的事实断言。写入时会自动关闭同一
                (entity_id, attribute) 的上一条断言（设 valid_to_chapter）。
            schedule_postcommit: 是否排入提交后闭环任务（规格第 16 章 10 项）。

        Returns:
            CommitResult，用于向用户报告实际写入了什么。
        """
        asset_changes = asset_changes or []
        truth_events = truth_events or []
        fact_assertions = fact_assertions or []
        now = utcnow_iso()

        with self._db.transaction():
            chapter = self._db.query_one(
                """
                SELECT chapter_id, project_id, chapter_number, status
                FROM chapters WHERE chapter_id = ?
                """,
                (chapter_id,),
            )
            if chapter is None:
                raise CanonWriteError(f"章节 {chapter_id} 不存在，无法提交。")

            project_id = chapter["project_id"]
            chapter_number = chapter["chapter_number"]

            # 1 正文与版本
            version_number = self.save_chapter_content(
                chapter_id, content, source="commit",
                source_detail=f"用户确认提交，来源 {confirmed_by}",
            )
            word_count = count_chinese_words(content)

            # 2 章节状态转为已提交
            self._db.execute(
                """
                UPDATE chapters
                SET status = 'committed', committed_at = ?, draft_content = NULL, updated_at = ?
                WHERE chapter_id = ?
                """,
                (now, now, chapter_id),
            )

            # 3 资产变更（用户勾选的项）
            for change in asset_changes:
                self.promote_asset_to_canon(
                    change.asset_id,
                    confirmed_by=confirmed_by,
                    chapter_id=chapter_id,
                    canon_since_chapter=chapter_number,
                    reason=change.reason,
                    new_payload=change.new_payload,
                )

            # 4 TruthEvent 写为 canon
            event_id_map: dict[int, str] = {}
            for index, event in enumerate(truth_events):
                event_id = new_id()
                event_id_map[index] = event_id
                self._db.execute(
                    """
                    INSERT INTO truth_events
                        (event_id, project_id, chapter_id, scene_index, event_type,
                         subject_id, object_id, predicate, value_before, value_after,
                         timeline_position, confidence, source_span_start, source_span_end,
                         status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'canon', ?)
                    """,
                    (event_id, project_id, event.chapter_id, event.scene_index,
                     event.event_type, event.subject_id, event.object_id, event.predicate,
                     event.value_before, event.value_after, event.timeline_position,
                     event.confidence, event.source_span_start, event.source_span_end, now),
                )

            # 5 因果链。在所有事件插入后再写，避免引用尚不存在的 event_id。
            for index, event in enumerate(truth_events):
                if not event.caused_by:
                    continue
                self._db.execute_many(
                    """
                    INSERT OR IGNORE INTO truth_event_causes (event_id, caused_by_id)
                    VALUES (?, ?)
                    """,
                    [(event_id_map[index], cause_id) for cause_id in event.caused_by],
                )

            # 6 FactAssertion，并关闭被取代的旧断言
            assertions_closed = 0
            for assertion in fact_assertions:
                # 同一实体同一属性的上一条 canon 断言在本章失效。
                # 这是时间旅行查询能正确工作的前提：
                # 任一时刻每个 (entity, attribute) 只有一条有效断言。
                closed = self._db.execute(
                    """
                    UPDATE fact_assertions
                    SET valid_to_chapter = ?
                    WHERE project_id = ?
                      AND entity_id = ?
                      AND attribute = ?
                      AND status = 'canon'
                      AND valid_to_chapter IS NULL
                      AND valid_from_chapter < ?
                    """,
                    (assertion.valid_from_chapter, project_id, assertion.entity_id,
                     assertion.attribute, assertion.valid_from_chapter),
                )
                assertions_closed += closed

                assertion_id = new_id()
                self._db.execute(
                    """
                    INSERT INTO fact_assertions
                        (assertion_id, project_id, entity_id, attribute, value,
                         valid_from_chapter, valid_to_chapter, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, NULL, 'canon', ?)
                    """,
                    (assertion_id, project_id, assertion.entity_id, assertion.attribute,
                     assertion.value, assertion.valid_from_chapter, now),
                )

                if assertion.derived_from_events:
                    self._db.execute_many(
                        """
                        INSERT OR IGNORE INTO fact_assertion_sources (assertion_id, event_id)
                        VALUES (?, ?)
                        """,
                        [(assertion_id, eid) for eid in assertion.derived_from_events],
                    )

            # 7 排入提交后闭环任务（规格第 16 章的 10 项）
            scheduled = 0
            if schedule_postcommit:
                scheduled = self._schedule_postcommit_tasks(chapter_id, now)

            # 8 章节正文进向量索引队列（规格 16 章第 7 项）
            self._db.execute(
                """
                INSERT INTO vector_outbox
                    (outbox_id, project_id, source_type, source_id, operation,
                     status, created_at, updated_at)
                VALUES (?, ?, 'chapter', ?, 'upsert', 'pending', ?, ?)
                """,
                (new_id(), project_id, chapter_id, now, now),
            )

        logger.info(
            "章节 %s 已提交：正文 %s 字，版本 %s，资产变更 %s 项，"
            "事实事件 %s 条，事实断言 %s 条（关闭旧断言 %s 条）",
            chapter_id, word_count, version_number, len(asset_changes),
            len(truth_events), len(fact_assertions), assertions_closed,
        )

        return CommitResult(
            chapter_id=chapter_id,
            word_count=word_count,
            version_number=version_number,
            assets_updated=len(asset_changes),
            truth_events_written=len(truth_events),
            fact_assertions_written=len(fact_assertions),
            assertions_closed=assertions_closed,
            postcommit_tasks_scheduled=scheduled,
        )

    #: 规格第 16 章的 10 项后处理。顺序即执行优先级。
    POSTCOMMIT_TASK_TYPES: tuple[str, ...] = (
        "summary",
        "memory_patch",
        "foreshadow_status",
        "narrative_line_status",
        "truth_events",
        "pacing_data",
        "vector_outbox",
        "health_report",
        "near_term_outline",
        "author_preference",
    )

    def _schedule_postcommit_tasks(self, chapter_id: str, now: str) -> int:
        """把 10 项后处理排入队列。

        规格第 16 章：「每一项都要独立容错，单项失败不得回滚已提交的章节」。
        因此这里只排队，不执行。执行由后台 worker 负责，
        失败项进重试队列并在 UI 后台任务面板可见、可手动重跑。

        用 INSERT OR IGNORE + UNIQUE(chapter_id, task_type)：
        重复提交同一章不会产生重复任务。
        """
        return self._db.execute_many(
            """
            INSERT OR IGNORE INTO postcommit_tasks
                (task_id, chapter_id, task_type, status, created_at, updated_at)
            VALUES (?, ?, ?, 'pending', ?, ?)
            """,
            [(new_id(), chapter_id, task_type, now, now)
             for task_type in self.POSTCOMMIT_TASK_TYPES],
        )

    # ========================================================================
    # 冲突处理（规格 14.4、26.6）
    # ========================================================================

    def mark_conflict_intentional(self, conflict_id: str, *, reason: str) -> None:
        """标记冲突为「有意为之」（规格 14.4、26.6）。

        记录例外原因后不再重复告警。
        """
        if not reason.strip():
            raise CanonWriteError("标记冲突为有意为之时必须填写原因，便于日后回溯。")

        with self._db.transaction():
            affected = self._db.execute(
                """
                UPDATE fact_conflicts
                SET resolution = 'intentional', resolution_reason = ?, resolved_at = ?
                WHERE conflict_id = ?
                """,
                (reason, utcnow_iso(), conflict_id),
            )
        if affected == 0:
            raise CanonWriteError(f"冲突记录 {conflict_id} 不存在。")

    # ========================================================================
    # 项目、卷、章节结构（规格 26.2、29.2）
    #
    # 为什么这些也在 State Manager 里，而模型配置在独立的 ModelConfigStore：
    # 章节正文是 Canon（`save_chapter_content`、`commit_chapter` 本来就在这里），
    # 项目与卷是它的容器，同属「小说数据」。模型配置是「应用设置」——
    # 没有 status 列、不参与三层分层、不进 ContextPacket，
    # 混进来会让「只有 State Manager 能写 Canon」这条边界变模糊
    # （phase-2-report 第 1.3 节已确认这个区分）。
    # ========================================================================

    #: 规格 29.2 的项目级创作参数。这些是普通配置项，不是 Agent 决策。
    #: 用显式白名单而非 **kwargs 直接拼 SQL：后者会让任何拼错的字段名
    #: 变成一次静默无效的更新，或者更糟——变成 SQL 注入面。
    PROJECT_UPDATABLE_FIELDS: tuple[str, ...] = (
        "title",
        "genre",
        "target_total_words",
        "chapter_target_words",
        "chapter_word_tolerance",
        "scenes_per_chapter_min",
        "scenes_per_chapter_max",
        "hook_required",
        "pov_mode",
        "revision_max_rounds",
        "candidate_count",
        "chapter_token_budget",
    )

    def create_project(self, *, title: str, **params: Any) -> str:
        """新建项目（规格 26.2 `POST /api/projects`、29.2 创作参数）。

        创作参数不传就用数据库默认值（见 `001_initial_schema.sql`）。
        参数的取值范围校验在 `schemas/project.py` 的 DTO 里，
        这里只负责落库与拦下未知字段名。
        """
        if not title.strip():
            raise CanonWriteError("项目标题不能为空。")

        unknown = set(params) - set(self.PROJECT_UPDATABLE_FIELDS)
        if unknown:
            raise CanonWriteError(
                f"不认识这些项目字段：{'、'.join(sorted(unknown))}。"
                f"可用字段见规格 29.2。"
            )

        project_id = new_id()
        now = utcnow_iso()
        fields: dict[str, Any] = {"project_id": project_id, "title": title.strip()}
        fields.update({k: v for k, v in params.items() if v is not None})
        fields["created_at"] = now
        fields["updated_at"] = now

        columns = ", ".join(fields)
        placeholders = ", ".join("?" for _ in fields)
        with self._db.transaction():
            self._db.execute(
                f"INSERT INTO projects ({columns}) VALUES ({placeholders})",
                list(fields.values()),
            )

        logger.info("项目已创建：%s（%s）", title, project_id)
        return project_id

    def update_project(self, project_id: str, **params: Any) -> None:
        """修改项目与创作参数（规格 26.2 `PUT /api/projects/{id}`）。

        只更新显式传入且非 None 的字段。
        """
        unknown = set(params) - set(self.PROJECT_UPDATABLE_FIELDS)
        if unknown:
            raise CanonWriteError(
                f"不认识这些项目字段：{'、'.join(sorted(unknown))}。可用字段见规格 29.2。"
            )

        changes = {k: v for k, v in params.items() if v is not None}
        if not changes:
            return

        assignments = ", ".join(f"{column} = ?" for column in changes)
        with self._db.transaction():
            affected = self._db.execute(
                f"UPDATE projects SET {assignments}, updated_at = ? WHERE project_id = ?",
                [*changes.values(), utcnow_iso(), project_id],
            )
        if affected == 0:
            raise CanonWriteError(f"项目 {project_id} 不存在。")

    def create_volume(
        self,
        *,
        project_id: str,
        volume_number: int,
        title: str,
        summary: str | None = None,
    ) -> str:
        """新建卷（规格 26.2 `POST /api/projects/{id}/volumes`）。"""
        if not title.strip():
            raise CanonWriteError("卷标题不能为空。")
        if volume_number < 1:
            raise CanonWriteError(f"卷号必须从 1 起算，收到 {volume_number}。")

        if self._db.query_one(
            "SELECT 1 FROM projects WHERE project_id = ?", (project_id,)
        ) is None:
            raise CanonWriteError(f"项目 {project_id} 不存在，无法新建卷。")

        existing = self._db.query_scalar(
            "SELECT title FROM volumes WHERE project_id = ? AND volume_number = ?",
            (project_id, volume_number),
        )
        if existing is not None:
            raise CanonWriteError(
                f"第 {volume_number} 卷已存在（《{existing}》）。卷号在同一项目内必须唯一。"
            )

        volume_id = new_id()
        now = utcnow_iso()
        with self._db.transaction():
            self._db.execute(
                """
                INSERT INTO volumes
                    (volume_id, project_id, volume_number, title, summary, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (volume_id, project_id, volume_number, title.strip(), summary, now, now),
            )
        return volume_id

    def update_volume(
        self,
        volume_id: str,
        *,
        title: str | None = None,
        summary: str | None = None,
        status: str | None = None,
    ) -> None:
        """修改卷。"""
        with self._db.transaction():
            affected = self._db.execute(
                """
                UPDATE volumes
                SET title = COALESCE(?, title),
                    summary = CASE WHEN ? THEN ? ELSE summary END,
                    status = COALESCE(?, status),
                    updated_at = ?
                WHERE volume_id = ?
                """,
                (title, summary is not None, summary, status, utcnow_iso(), volume_id),
            )
        if affected == 0:
            raise CanonWriteError(f"卷 {volume_id} 不存在。")

    def create_chapter(
        self,
        *,
        volume_id: str,
        chapter_number: int,
        title: str,
        chapter_goal: str | None = None,
    ) -> str:
        """新建章节（规格 26.2 `POST /api/volumes/{id}/chapters`）。

        新章节的 `content` 为空、`status='planned'`。正文只能经
        `save_chapter_draft()`（草稿）、`save_chapter_content()`（正文）
        或 `commit_chapter()`（提交）写入——建章节时不接受正文，
        避免绕过「草稿不是事实」的路径（规格最高原则 13）。
        """
        if not title.strip():
            raise CanonWriteError("章节标题不能为空。")
        if chapter_number < 1:
            raise CanonWriteError(f"章节号必须从 1 起算，收到 {chapter_number}。")

        volume = self._db.query_one(
            "SELECT project_id FROM volumes WHERE volume_id = ?", (volume_id,)
        )
        if volume is None:
            raise CanonWriteError(f"卷 {volume_id} 不存在，无法新建章节。")
        project_id = volume["project_id"]

        # UNIQUE(project_id, chapter_number) 会拦下重复，但 IntegrityError
        # 的原文对用户没有意义。先查一次，给出能直接照做的提示。
        existing = self._db.query_one(
            """
            SELECT c.title, v.title AS volume_title
            FROM chapters AS c JOIN volumes AS v ON v.volume_id = c.volume_id
            WHERE c.project_id = ? AND c.chapter_number = ?
            """,
            (project_id, chapter_number),
        )
        if existing is not None:
            raise CanonWriteError(
                f"第 {chapter_number} 章已存在（《{existing['title']}》，"
                f"位于《{existing['volume_title']}》）。"
                "章节号在整个项目内连续唯一，跨卷也不能重复。"
            )

        chapter_id = new_id()
        now = utcnow_iso()
        with self._db.transaction():
            self._db.execute(
                """
                INSERT INTO chapters
                    (chapter_id, volume_id, project_id, chapter_number, title,
                     content, draft_content, chapter_goal, word_count, status,
                     created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, '', NULL, ?, 0, 'planned', ?, ?)
                """,
                (chapter_id, volume_id, project_id, chapter_number,
                 title.strip(), chapter_goal, now, now),
            )
        return chapter_id

    #: 章节状态机的合法取值（`001_initial_schema.sql` 的 CHECK）。
    #: `committed` 不在用户可直接设置的清单里：提交必须走
    #: `commit_chapter()`，那里才有原子写入与 Canon 变更（规格 8.1 第 16 步）。
    CHAPTER_USER_SETTABLE_STATUSES: frozenset[str] = frozenset(
        {"planned", "drafting", "reviewing", "revising", "awaiting_confirm"}
    )

    def update_chapter_meta(
        self,
        chapter_id: str,
        *,
        title: str | None = None,
        chapter_goal: str | None = None,
        summary: str | None = None,
        status: str | None = None,
    ) -> None:
        """修改章节元数据。**不动正文。**

        正文走 `save_chapter_draft()` / `save_chapter_content()` /
        `commit_chapter()`。分开是因为正文变更要生成历史版本、要更新字数、
        要同步 FTS5 索引，而改标题不需要这些。
        """
        if status is not None and status not in self.CHAPTER_USER_SETTABLE_STATUSES:
            if status == "committed":
                raise CanonWriteError(
                    "不能直接把章节状态改成「已提交」。"
                    "提交必须经过 Canon 变更确认流程，由 commit_chapter 原子写入"
                    "（规格 8.1 第 16 步）。"
                )
            allowed = "、".join(sorted(self.CHAPTER_USER_SETTABLE_STATUSES))
            raise CanonWriteError(f"章节状态「{status}」非法。可用取值：{allowed}。")

        with self._db.transaction():
            affected = self._db.execute(
                """
                UPDATE chapters
                SET title = COALESCE(?, title),
                    chapter_goal = CASE WHEN ? THEN ? ELSE chapter_goal END,
                    summary = CASE WHEN ? THEN ? ELSE summary END,
                    status = COALESCE(?, status),
                    updated_at = ?
                WHERE chapter_id = ?
                """,
                (title,
                 chapter_goal is not None, chapter_goal,
                 summary is not None, summary,
                 status, utcnow_iso(), chapter_id),
            )
        if affected == 0:
            raise CanonWriteError(f"章节 {chapter_id} 不存在。")

    def delete_chapter(self, chapter_id: str, *, force: bool = False) -> None:
        """删除章节（规格 26.2 `DELETE /api/chapters/{id}`）。

        已提交章节默认拒绝删除：它的正文是 Canon，且 `truth_events`、
        `fact_assertions`、`chapter_versions`、`findings` 都以
        ON DELETE CASCADE 挂在它下面——删一章会连带删掉本章产生的全部事实
        与审计记录。要真删必须显式传 `force=True`，由上层确保用户已确认
        （规格 30.5：涉及删除数据、重写正文、修改 Canon 都要先确认）。
        """
        with self._db.transaction():
            row = self._db.query_one(
                "SELECT chapter_number, status, word_count FROM chapters WHERE chapter_id = ?",
                (chapter_id,),
            )
            if row is None:
                raise CanonWriteError(f"章节 {chapter_id} 不存在。")

            if row["status"] == "committed" and not force:
                raise CanonWriteError(
                    f"第 {row['chapter_number']} 章已提交（{row['word_count']} 字），"
                    "删除它会同时删掉本章产生的事实事件、事实断言与历史版本。"
                    "这个操作不可撤销。确认要删除请再次提交并明确表示强制删除。"
                )

            self._db.execute("DELETE FROM chapters WHERE chapter_id = ?", (chapter_id,))

        logger.warning(
            "章节 %s（第 %s 章）已删除，状态 %s，字数 %s。",
            chapter_id, row["chapter_number"], row["status"], row["word_count"],
        )

    # ========================================================================
    # Lorebook（规格 11.1、26.3）
    #
    # Lorebook 是**注入规则**，不是设定本身：它回答「什么时候把哪段文字塞进
    # prompt」，而 bible_assets 回答「这本书里有什么设定」。
    #
    # 为什么写入也在 State Manager：Lorebook 直接决定注入什么内容给模型，
    # 属于小说数据而非应用设置（对比 Phase 2 的 ModelConfigStore）。
    # 但它没有 canon / plan / candidate 分层——它不是事实，
    # 只有「启用」与「不启用」，因此不写 bible_asset_history。
    # ========================================================================

    def create_lorebook_entry(
        self,
        *,
        project_id: str,
        title: str,
        content: str,
        tags: list[str] | None = None,
        weight: int = 100,
        scope: str = "global",
        scope_ref_id: str | None = None,
        always_on: bool = False,
        max_tokens: int | None = None,
        enabled: bool = True,
        source_asset_id: str | None = None,
    ) -> str:
        """新建 Lorebook 条目。返回 entry_id。"""
        if not title.strip():
            raise CanonWriteError("Lorebook 条目标题不能为空。")
        if not content.strip():
            raise CanonWriteError("Lorebook 条目内容不能为空。")

        if self._db.query_one(
            "SELECT 1 FROM projects WHERE project_id = ?", (project_id,)
        ) is None:
            raise CanonWriteError(f"项目 {project_id} 不存在，无法新建 Lorebook 条目。")

        entry_id = new_id()
        now = utcnow_iso()

        with self._db.transaction():
            self._db.execute(
                """
                INSERT INTO lorebook_entries
                    (entry_id, project_id, title, content, weight, scope, scope_ref_id,
                     always_on, max_tokens, enabled, source_asset_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (entry_id, project_id, title.strip(), content, weight, scope, scope_ref_id,
                 int(always_on), max_tokens, int(enabled), source_asset_id, now, now),
            )
            if tags:
                self._replace_lorebook_tags(entry_id, tags)

        return entry_id

    def update_lorebook_entry(
        self,
        entry_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        tags: list[str] | None = None,
        weight: int | None = None,
        scope: str | None = None,
        scope_ref_id: str | None = None,
        clear_scope_ref: bool = False,
        always_on: bool | None = None,
        max_tokens: int | None = None,
        clear_max_tokens: bool = False,
        enabled: bool | None = None,
    ) -> None:
        """修改 Lorebook 条目。

        `tags=None` 表示不动标签，`tags=[]` 表示清空。
        `scope_ref_id` 与 `max_tokens` 用独立的 clear 开关区分
        「不改」与「改成空」——`None` 无法同时表达这两种意图。
        """
        with self._db.transaction():
            row = self._db.query_one(
                "SELECT entry_id FROM lorebook_entries WHERE entry_id = ?", (entry_id,)
            )
            if row is None:
                raise CanonWriteError(f"Lorebook 条目 {entry_id} 不存在。")

            self._db.execute(
                """
                UPDATE lorebook_entries
                SET title = COALESCE(?, title),
                    content = COALESCE(?, content),
                    weight = COALESCE(?, weight),
                    scope = COALESCE(?, scope),
                    scope_ref_id = CASE
                        WHEN ? THEN NULL
                        WHEN ? IS NOT NULL THEN ?
                        ELSE scope_ref_id END,
                    always_on = COALESCE(?, always_on),
                    max_tokens = CASE
                        WHEN ? THEN NULL
                        WHEN ? IS NOT NULL THEN ?
                        ELSE max_tokens END,
                    enabled = COALESCE(?, enabled),
                    updated_at = ?
                WHERE entry_id = ?
                """,
                (
                    title.strip() if title is not None else None,
                    content,
                    weight,
                    scope,
                    int(clear_scope_ref), scope_ref_id, scope_ref_id,
                    None if always_on is None else int(always_on),
                    int(clear_max_tokens), max_tokens, max_tokens,
                    None if enabled is None else int(enabled),
                    utcnow_iso(),
                    entry_id,
                ),
            )

            if tags is not None:
                self._replace_lorebook_tags(entry_id, tags)

    def delete_lorebook_entry(self, entry_id: str) -> None:
        """删除 Lorebook 条目。

        **硬删除**，与 Story Bible 资产的软删除不同。理由：Lorebook 是注入
        规则，没有下游外键引用它（`truth_events` 与 `fact_assertions` 挂的是
        `bible_assets`），也没有变更历史表要保护。删掉一条注入规则不会
        连带丢失任何事实。

        用户若只想临时停用，应该用 `enabled=false` 而不是删除。
        """
        with self._db.transaction():
            affected = self._db.execute(
                "DELETE FROM lorebook_entries WHERE entry_id = ?", (entry_id,)
            )
        if affected == 0:
            raise CanonWriteError(f"Lorebook 条目 {entry_id} 不存在。")

    def _replace_lorebook_tags(self, entry_id: str, tags: list[str]) -> None:
        """整体替换条目标签。必须在事务内调用。

        复用 `_normalize_tags()`：与资产标签同一套归一化规则
        （去空白、去空串、去重、排序），否则「资产标签写『青岚宗 』
        而 Lorebook 标签写『青岚宗』」会匹配不上。
        """
        self._db.execute("DELETE FROM lorebook_tags WHERE entry_id = ?", (entry_id,))
        normalized = self._normalize_tags(tags)
        if normalized:
            self._db.execute_many(
                "INSERT OR IGNORE INTO lorebook_tags (entry_id, tag) VALUES (?, ?)",
                [(entry_id, tag) for tag in normalized],
            )

    # ========================================================================
    # ContextPacket 落库（规格 11.3）
    #
    # packet 是**派生数据**：由 Canon、Lorebook 与章节正文组装而来，
    # 删掉可以重建。存下来的目的是溯源与复现（规格 11.3 的 content_hash），
    # 以及规格 26.5 的 GET /api/jobs/{job_id}/context-packet。
    # ========================================================================

    def save_context_packet(
        self,
        *,
        packet_id: str,
        project_id: str,
        chapter_id: str | None,
        job_id: str | None,
        total_tokens: int,
        budget_limit: int,
        truncated_sources_json: str,
        source_manifest_json: str,
        content_hash: str,
        builder_version: str,
        built_at: str,
        sections: list[tuple[int, str, str | None, str, int]],
        cache_key: str | None = None,
        source_fingerprint: str | None = None,
    ) -> None:
        """保存一份 ContextPacket 及其 sections。

        `sections` 是 `(section_idx, source_type, source_id, content, token_count)`
        元组列表，与 `context_packet_sections` 的列一一对应。

        `cache_key` 与 `source_fingerprint` 都给出时，顺带写缓存索引
        （迁移 005 的 `context_packet_cache`）。
        """
        with self._db.transaction():
            self._db.execute(
                """
                INSERT INTO context_packets
                    (packet_id, job_id, chapter_id, total_tokens, budget_limit,
                     truncated_sources, source_manifest, content_hash,
                     builder_version, built_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (packet_id, job_id, chapter_id, total_tokens, budget_limit,
                 truncated_sources_json, source_manifest_json, content_hash,
                 builder_version, built_at),
            )

            if sections:
                self._db.execute_many(
                    """
                    INSERT INTO context_packet_sections
                        (packet_id, section_idx, source_type, source_id, content, token_count)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    [(packet_id, idx, stype, sid, content, tokens)
                     for idx, stype, sid, content, tokens in sections],
                )

            if cache_key and source_fingerprint:
                # 同一个请求键只保留最新一条：旧 packet 仍留在
                # context_packets 里可供溯源，只是不再被缓存命中。
                self._db.execute(
                    """
                    INSERT INTO context_packet_cache
                        (request_key, packet_id, source_fingerprint, project_id,
                         chapter_id, hit_count, created_at)
                    VALUES (?, ?, ?, ?, ?, 0, ?)
                    ON CONFLICT(request_key) DO UPDATE SET
                        packet_id = excluded.packet_id,
                        source_fingerprint = excluded.source_fingerprint,
                        chapter_id = excluded.chapter_id,
                        hit_count = 0,
                        created_at = excluded.created_at,
                        last_hit_at = NULL
                    """,
                    (cache_key, packet_id, source_fingerprint, project_id,
                     chapter_id, built_at),
                )

    def record_context_cache_hit(self, cache_key: str) -> None:
        """记一次缓存命中。

        计数存下来是为了能回答「这个缓存到底有没有用」，
        而不是凭感觉认为它有用。
        """
        self._db.execute(
            """
            UPDATE context_packet_cache
            SET hit_count = hit_count + 1, last_hit_at = ?
            WHERE request_key = ?
            """,
            (utcnow_iso(), cache_key),
        )
