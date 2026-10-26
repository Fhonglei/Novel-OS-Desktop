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
（`database/repositories/` 包）只读访问，没有写方法。`backend/agents/` 与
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

import hashlib
import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, TYPE_CHECKING

if TYPE_CHECKING:
    from schemas.project_archive import ProjectArchiveBundle

from database.connection import Database
from database.finding_store import FindingStore
from database.postcommit_store import PostcommitStore
from utils.summary_evidence import (
    EVIDENCE_VERSION, SummaryEvidenceError, render_memory, text_hash, verify_evidence,
)
from schemas.bible import (
    ALLOWED_TRANSITIONS,
    ASSET_TYPE_LABELS,
    CANON_FORBIDDEN_TYPES,
)
from schemas.bible import AssetStatus as AssetStatusEnum
from schemas.bible import AssetType as AssetTypeEnum
#: 卡片 → 需确认操作的映射。`append_chat_message` 用它决定哪张卡要配一张
#: 待确认单据。放在 schemas 而不是这里：它是规格 4.6 的契约，前后端共用。
#: `schemas.chat` 只导 `schemas.bible`，不会与本模块成环。
from schemas.chat import CARD_TO_ACTION, CardType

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

#: 资产来源（迁移 009 的 bible_assets.origin，增补文档 10.4.2）。
#: 四取值，与数据库 CHECK 约束一致。
AssetOrigin = Literal["imported", "inferred", "generated", "user_edited"]

#: 允许作为 `inferred` 推导依据的来源。
#:
#: 硬规则一（增补文档 10.4.2）：`inferred` 只能基于 `imported` 或已确认
#: canon 推导，不得基于另一条未确认的 `inferred`。
#: 理由是漂移放大——A 推出 B、B 再推出 C，每一步的偏差都会被下一步当成
#: 事实继续放大，而用户从 C 完全看不出它其实是两层猜测的结果。
INFERENCE_ALLOWED_SOURCE_ORIGINS: frozenset[str] = frozenset({"imported"})

#: 推理深度上限（硬规则二）。
#:
#: 1 = 直接基于 imported / canon 推出来的。深度 2 = 基于一条深度 1 的
#: inferred 再推——但那条 inferred 必须已经被用户确认成 canon，
#: 否则被硬规则一挡住。因此实际链路是「推一层、确认、再推一层」，
#: 最多两层。
MAX_INFERENCE_DEPTH = 2

#: payload 里记录推理来源与深度的保留键。
#:
#: 为什么放 payload 而不是新开列：本轮迁移额度只有三项（硬约束 11），
#: 推理链是 E4 设定导入功能的内部记账，不是单向门字段——它可以事后重建
#: （origin 在，就能重新推断链路），因此不占额度。
INFERENCE_SOURCES_KEY = "_inferred_from"
INFERENCE_DEPTH_KEY = "_inference_depth"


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


class ChapterCommitConflictError(CanonWriteError):
    """提交预检后正文或提交状态发生变化，调用方应刷新确认界面。"""


class AssetStatusTransitionError(CanonWriteError):
    """非法的分层迁移（规格 10.1、phase-0-design 第 4.2 项）。

    单独一个异常类型是为了让 API 层能区分「这个操作在当前状态下不允许」
    （409 Conflict）与「参数有问题」（400 Bad Request）——
    两者对用户意味着完全不同的下一步动作。
    """


class AssetOriginError(CanonWriteError):
    """违反 origin 的推理规则（增补文档 10.4.2 的两条硬规则）。

    三种触发情形：
    1. `inferred` 的推导依据是另一条未确认的 `inferred`（漂移放大）。
    2. 推理深度超过 `MAX_INFERENCE_DEPTH`。
    3. 试图用推理结果改写 `imported` 条目（用户写的东西优先级最高）。

    第 3 种情形值得特别说明：系统**可以**提示某条 imported 设定有问题
    （产出 Finding、在 UI 上标注），但不得因为「推理结果更自洽」
    就自行改写它。判断权在用户，不在模型。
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


@dataclass(frozen=True)
class ImportedChapterInput:
    """旧稿导入的一章：标题与正文。正文落草稿，不落 content。"""
    title: str
    body: str


@dataclass(frozen=True)
class ImportedVolumeInput:
    """旧稿导入的一组章节，归到一卷下。

    `volume_id` 有值 = 追加到这个已有卷的卷末；为 None = 按 `title` 新建一卷。
    """
    chapters: list[ImportedChapterInput]
    volume_id: str | None = None
    title: str | None = None


@dataclass(frozen=True)
class ManuscriptImportWrite:
    """一次旧稿导入实际写了什么。"""
    created_volume_ids: list[str]
    chapter_ids: list[str]
    first_chapter_number: int
    last_chapter_number: int
    drafted_count: int
    empty_count: int


class StateManager:
    """唯一 Canon 写入口。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def record_review_findings(
        self,
        *,
        project_id: str,
        chapter_id: str | None,
        job_id: str,
        review_id: str,
        findings: list[dict[str, Any]],
        review_provenance: dict[str, Any] | None = None,
    ) -> None:
        """持久化完整审校轮，保留历次意见与作者决定，不写正文或 Canon。"""
        FindingStore(self._db).record_review(
            project_id=project_id,
            chapter_id=chapter_id,
            job_id=job_id,
            review_id=review_id,
            findings=findings,
            review_provenance=review_provenance,
        )

    def import_project_archive(
        self,
        tables: dict[str, list[dict[str, Any]]],
        *,
        title: str | None = None,
    ) -> dict[str, Any]:
        """原子地把已校验的项目归档导入为一个新项目。

        这是导入逻辑唯一允许写入项目/章节/Canon 表的入口。调用方必须先用
        ``ProjectArchiveService.inspect_archive`` 校验 ZIP、manifest、哈希与
        Story Bible payload；这里仍在一个最外层事务中重写全部项目域 ID，
        因而既不会覆盖已有项目，也不会留下半成品。
        """
        # 这个集合与导出端的 TABLE_ORDER 严格相等比对（下面那个 `!=`）。
        # 导出多一张表、这里没加，导入会整体失败并只报「数据不完整」——
        # 所以加表时两边必须一起改。有一条守卫测试钉住这件事。
        required = {
            "projects", "volumes", "chapters",
            # 回收站（迁移 018）。必须导入：不导的话还原之后被删的章节会**全部
            # 复活**——「没有 lifecycle 行」就等于「没删过」。
            "chapter_lifecycle", "chapter_summary_evidence",
            "chapter_versions", "chapter_goal_items",
            # 章节级目标字数（迁移 027）。不导的话还原后每章退回作品默认。
            "chapter_word_targets",
            "bible_assets",
            "asset_tags", "bible_asset_history", "bible_asset_lifecycle",
            "lorebook_entries", "lorebook_tags", "narrative_lines",
            "narrative_line_links", "outlines", "outline_narrative_line_links",
            "outline_patch_proposals", "outline_asset_projections", "truth_events",
            "truth_event_causes", "fact_assertions", "fact_assertion_sources",
            "fact_conflicts", "fact_review_rounds", "fact_review_events", "fact_review_conflicts", "chapter_metrics", "jobs",
            # 待办里划掉的标记（迁移 023）。必须导入：不导的话导入端那些早就看过
            # 的失败会重新爬回首页待办，用户得把同一批任务再划一遍。
            "job_dismissals",
            "findings", "finding_supersessions", "finding_review_rounds",
            "finding_review_provenance", "finding_review_members", "memory_patches",
            "revision_patches", "canon_change_decisions", "chat_sessions", "chat_messages",
            "chat_action_cards", "chat_action_requests",
            # 知识库文档（迁移 016）。切块刻意不在这里：它是派生数据，
            # 导入后按文档重新切分（见 project_archive_service 的排除说明）。
            "knowledge_documents", "chapter_references",
            # 命名知识库（迁移 021）。必须导入：不导的话导入端只能懒补出五个
            # 内置库，用户自建库下的资料会变成「名字就是一串随机 id」的孤儿分组。
            "knowledge_libraries",
        }
        # 兼容新增旁表之前的归档；不要修改调用方用于核验 manifest 的原始数据。
        tables = {
            "chapter_references": [],
            "chapter_summary_evidence": [],
            "fact_review_rounds": [], "fact_review_events": [], "fact_review_conflicts": [],
            "finding_supersessions": [], "finding_review_rounds": [],
            "finding_review_provenance": [], "finding_review_members": [], **tables,
        }
        if set(tables) != required or len(tables["projects"]) != 1:
            raise CanonWriteError("导入数据不完整，拒绝写入数据库。")

        primary_keys = {
            "projects": "project_id", "volumes": "volume_id", "chapters": "chapter_id",
            "chapter_versions": "version_id", "chapter_goal_items": "item_id",
            "bible_assets": "asset_id",
            "bible_asset_history": "history_id", "lorebook_entries": "entry_id",
            "narrative_lines": "line_id", "outlines": "outline_id",
            "outline_patch_proposals": "patch_id", "truth_events": "event_id",
            "fact_assertions": "assertion_id", "fact_conflicts": "conflict_id",
            "jobs": "job_id", "findings": "finding_id", "memory_patches": "patch_id",
            "finding_review_rounds": "review_id", "fact_review_rounds": "round_id",
            "revision_patches": "patch_id", "canon_change_decisions": "decision_id",
            "chat_sessions": "session_id", "chat_messages": "message_id",
            "chat_action_cards": "card_id", "chat_action_requests": "request_id",
            "knowledge_documents": "document_id",
            "chapter_references": "reference_id",
        }
        table_primary_keys = {table: key for table, key in primary_keys.items()}
        id_map: dict[str, str] = {}
        for table, key in primary_keys.items():
            for row in tables[table]:
                source = row.get(key)
                if not isinstance(source, str) or not source:
                    raise CanonWriteError("导入数据存在无效标识符。")
                map_key = f"{table}:{source}"
                if map_key in id_map:
                    raise CanonWriteError("导入数据存在重复标识符。")
                id_map[map_key] = new_id()

        source_project = tables["projects"][0]
        source_project_id = source_project["project_id"]
        target_project_id = id_map[f"projects:{source_project_id}"]
        relation_columns = {
            "project_id", "volume_id", "chapter_id", "version_id", "asset_id", "history_id",
            "entry_id", "line_id", "outline_id", "event_id", "assertion_id", "conflict_id",
            "job_id", "finding_id", "patch_id", "decision_id", "session_id", "message_id",
            "card_id", "request_id", "caused_by_id", "subject_id", "object_id", "entity_id",
            "new_event_id", "existing_assertion_id", "source_asset_id", "line_asset_id",
            "committed_chapter_id", "confirmed_request_id", "task_id", "packet_id", "run_id",
            "item_id", "review_id", "round_id",
        }
        id_table_by_column = {
            "project_id": "projects", "volume_id": "volumes", "chapter_id": "chapters",
            "version_id": "chapter_versions", "item_id": "chapter_goal_items",
            "asset_id": "bible_assets", "history_id": "bible_asset_history",
            "entry_id": "lorebook_entries", "line_id": "narrative_lines", "outline_id": "outlines",
            "event_id": "truth_events", "assertion_id": "fact_assertions", "conflict_id": "fact_conflicts",
            "job_id": "jobs", "finding_id": "findings", "decision_id": "canon_change_decisions",
            "session_id": "chat_sessions", "message_id": "chat_messages", "card_id": "chat_action_cards",
            "request_id": "chat_action_requests", "task_id": "postcommit_tasks",
            "review_id": "finding_review_rounds", "round_id": "fact_review_rounds",
        }
        order = (
            "projects", "volumes", "chapters",
            # 回收站（迁移 018）。**不进 primary_keys**：它的主键就是外键
            # （chapter_id），没有自己的新 id 要生成——chapter_id 由
            # relation_columns 那一套重映射。与 bible_asset_lifecycle 同一形态。
            # 排在 chapters 之后：外键指向它。
            "chapter_lifecycle", "chapter_summary_evidence",
            "chapter_versions", "chapter_goal_items",
            # 章节级目标字数（迁移 027）。**不进 primary_keys**：主键就是外键
            # （chapter_id），由 relation_columns 重映射。与 chapter_lifecycle 同形。
            "chapter_word_targets",
            "bible_assets",
            "asset_tags", "bible_asset_history", "bible_asset_lifecycle", "lorebook_entries",
            "lorebook_tags", "narrative_lines", "narrative_line_links", "outlines",
            "outline_narrative_line_links", "truth_events", "truth_event_causes",
            "fact_assertions", "fact_assertion_sources", "fact_conflicts",
            "fact_review_rounds", "fact_review_events", "fact_review_conflicts", "chapter_metrics",
            "jobs",
            # 待办划掉标记（迁移 023）。**不进 primary_keys**：主键就是外键
            # （job_id），没有自己的新 id 要生成——job_id 由 relation_columns
            # 那一套重映射。与 chapter_lifecycle 同一形态。
            # 排在 jobs 之后：外键指向它。
            "job_dismissals",
            "findings", "finding_supersessions", "finding_review_rounds",
            "finding_review_provenance", "finding_review_members",
            "memory_patches", "revision_patches", "canon_change_decisions",
            "chat_sessions", "chat_messages", "chat_action_cards", "chat_action_requests",
            "outline_patch_proposals", "outline_asset_projections",
            # 知识库文档只外键到 projects，所以插在哪都行，放最后。
            "knowledge_documents", "chapter_references",
            # 命名知识库（迁移 021）。**不进 primary_keys**：主键是
            # (project_id, library_id) 复合，而 library_id 不能重写——
            # 文档上的 `category` 列存的就是它，重写一边不重写另一边会让
            # 那些资料全部失去归属。project_id 走 relation_columns，
            # 所以库行会跟着落到新项目下。与 chapter_lifecycle 同一形态。
            "knowledge_libraries",
        )
        history_id_columns = {
            **id_table_by_column,
            "document_id": "knowledge_documents",
            "patch_id": "outline_patch_proposals", "confirmed_request_id": "chat_action_requests",
            "blueprint_job_id": "jobs", "task_id": "jobs", "parent_task_id": "jobs",
            "line_asset_id": "bible_assets", "target_line_asset_id": "bible_assets",
            "source_message_id": "chat_messages", "source_asset_id": "bible_assets",
            "attachment_id": "chat_attachments",
        }
        history_targets: dict[str, str | None] = {}
        for source, mapped in id_map.items():
            source_id = source.split(":", 1)[1]
            history_targets[source_id] = None if source_id in history_targets else mapped

        def remap_history(value: Any, key: str = "") -> Any:
            # 历史卡仍有查看入口，结构化引用必须指向副本；不改写正文中的原始证据。
            if isinstance(value, dict):
                return {name: remap_history(item, name) for name, item in value.items()}
            if isinstance(value, list):
                singular = key[:-1] if key.endswith("_ids") else key
                return [remap_history(item, singular) for item in value]
            target_table = history_id_columns.get(key)
            if isinstance(value, str) and target_table:
                return id_map.get(f"{target_table}:{value}")
            if isinstance(value, str) and key in {"target_id", "result_ref"}:
                return history_targets.get(value)
            return value

        counts: dict[str, int] = {}
        with self._db.transaction():
            for table in order:
                inserted = 0
                for original in tables[table]:
                    row = dict(original)
                    for column in relation_columns:
                        value = row.get(column)
                        if not isinstance(value, str):
                            continue
                        lookup_column = {
                            "caused_by_id": "event_id", "subject_id": "asset_id", "object_id": "asset_id",
                            "entity_id": "asset_id", "new_event_id": "event_id",
                            "existing_assertion_id": "assertion_id", "source_asset_id": "asset_id",
                            "line_asset_id": "asset_id", "committed_chapter_id": "chapter_id",
                            "confirmed_request_id": "request_id",
                        }.get(column, column)
                        target_table = id_table_by_column.get(lookup_column)
                        if target_table is None:
                            continue
                        mapped = id_map.get(f"{target_table}:{value}")
                        if mapped is not None:
                            row[column] = mapped
                        elif table == "chat_messages" and column == "job_id":
                            # 运行态 Job 不属于可迁移闭包；保留聊天正文，但解除对
                            # pending/running/paused/awaiting_user 任务的陈旧引用。
                            row[column] = None
                        elif column in {"project_id", "volume_id", "chapter_id", "asset_id", "line_id", "outline_id", "event_id", "assertion_id", "conflict_id", "job_id", "finding_id", "review_id", "round_id", "session_id", "message_id", "card_id", "request_id"}:
                            # 不得沿用本机已有 ID，否则旁表可能改变原项目记录的状态。
                            raise CanonWriteError("导入数据包含无法安全映射的外键。")
                    primary_key = table_primary_keys.get(table)
                    if primary_key is not None:
                        row[primary_key] = id_map[f"{table}:{original[primary_key]}"]
                    if table == "projects":
                        row["project_id"] = target_project_id
                        row["title"] = title or f"{source_project['title']}（导入）"
                        row["created_at"] = utcnow_iso()
                        row["updated_at"] = utcnow_iso()
                    elif table == "jobs":
                        # thread_id 是运行实例标识，不能与本机既有任务冲突。
                        row["thread_id"] = f"import_{new_id()}"
                    elif table == "chat_messages":
                        # 运行快照和 Agent run 不属于可移植闭包，消息正文仍可保留。
                        row["packet_id"] = None
                        row["run_id"] = None
                    elif table in {"chat_action_cards", "chat_action_requests", "outline_patch_proposals"}:
                        payload_column = "patch_json" if table == "outline_patch_proposals" else "payload"
                        row[payload_column] = json.dumps(
                            remap_history(json.loads(row.get(payload_column) or "{}")), ensure_ascii=False,
                        )
                        if table == "chat_action_requests":
                            archive_action_status = row.get("status")
                            if archive_action_status not in {"pending", "confirmed", "rejected", "executed"}:
                                raise CanonWriteError("归档中的操作请求状态无效，拒绝导入。")
                            # 迁移 006 的确认闸门始终生效；在同一事务内落到历史终态，
                            # 不经过执行服务，也不把源作品的未完成授权带到新作品。
                            row["status"] = "pending"
                            if archive_action_status in {"pending", "confirmed"}:
                                row["reject_reason"] = "归档导入只保留历史，原审批已失效；如需执行，请重新提出请求。"
                                row["rejected_at"] = utcnow_iso()
                            if row.get("result_ref"):
                                row["result_ref"] = history_targets.get(row["result_ref"])
                    elif table == "canon_change_decisions":
                        source_table = {
                            "asset": "bible_assets", "truth_event": "truth_events",
                            "fact_assertion": "fact_assertions", "memory_patch": "memory_patches",
                        }.get(row.get("kind"))
                        source_id = row.get("source_id")
                        if source_table is None or not isinstance(source_id, str):
                            raise CanonWriteError("Canon 决策缺少可安全映射的来源。")
                        mapped_source = id_map.get(f"{source_table}:{source_id}")
                        if mapped_source is None:
                            raise CanonWriteError("Canon 决策引用了未导出的来源。")
                        row["source_id"] = mapped_source
                    elif table == "chapter_versions":
                        # 归档是用户发起的导入来源；不伪造成原机用户或 Agent 写入。
                        row["source"] = "import"
                        row["source_detail"] = "本地项目归档导入"
                    elif table == "bible_assets":
                        row["proposed_by_agent"] = None
                        row["proposed_in_run"] = None
                        if row.get("asset_type") == "outline":
                            row["payload"] = json.dumps(remap_history(json.loads(row["payload"])), ensure_ascii=False)
                    elif table == "outlines":
                        row["payload"] = json.dumps(remap_history(json.loads(row["payload"])), ensure_ascii=False)
                    elif table == "bible_asset_history":
                        # 历史描述原作者与原文依据；导入归因不能覆盖既有证据。
                        pass
                    elif table == "knowledge_documents":
                        # ZIP 只携带提取文本，原文件仍属于源项目。
                        row["stored_path"] = ""
                    elif table == "chapter_references":
                        # 已删除资料仍保留失效摘录，但绝不能沿用原 ID 误连本机资料。
                        row["document_id"] = id_map.get(f"knowledge_documents:{original['document_id']}", new_id())
                    elif table == "bible_asset_lifecycle":
                        row["changed_by"] = "import"

                    columns = list(row)
                    placeholders = ", ".join("?" for _ in columns)
                    self._db.execute(
                        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})",
                        tuple(row[column] for column in columns),
                    )
                    if table == "chat_action_requests":
                        statuses = ("confirmed", "executed") if archive_action_status == "executed" else ("rejected",)
                        for status in statuses:
                            self._db.execute(
                                "UPDATE chat_action_requests SET status=? WHERE request_id=?",
                                (status, row["request_id"]),
                            )
                    inserted += 1
                counts[table] = inserted

            # 导入 Canon 资产的历史必须可审计。源包若是早期版本没有历史，补一条
            # 明确 attribution 的历史记录，而不是无痕地把它们写成 Canon。
            history_assets = {
                row["asset_id"] for row in tables["bible_asset_history"] if row.get("asset_id")
            }
            for asset in tables["bible_assets"]:
                if asset.get("status") == "canon" and asset.get("asset_id") not in history_assets:
                    target_asset = id_map[f"bible_assets:{asset['asset_id']}"]
                    self._write_asset_history(
                        asset_id=target_asset,
                        change_type="create",
                        old_payload=None,
                        new_payload=asset.get("payload"),
                        old_status=None,
                        new_status="canon",
                        changed_by="import",
                        reason="本地项目归档导入",
                        chapter_id=None,
                    )
                    counts["bible_asset_history"] += 1

        return {
            "project_id": target_project_id,
            "title": title or f"{source_project['title']}（导入）",
            "imported_counts": counts,
        }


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

    # ------------------------------------------------------------------
    # 章节目标清单（迁移 014）
    # ------------------------------------------------------------------

    def add_goal_item(self, chapter_id: str, text: str) -> str:
        """追加一条章节目标。返回 item_id。

        写入口放这里而不是仓储层：目标清单与 `chapters.chapter_goal` 是同一类
        数据（这一章的计划），而后者经 `update_chapter_meta` 写。
        「谁能改一章的什么」收在一个地方，架构守卫也钉住了这一点
        （`chapter_goal_items` 已列入 CHAPTER_CANON_TABLES）。
        """
        cleaned = text.strip()
        if not cleaned:
            raise CanonWriteError("目标内容不能为空。")

        now = utcnow_iso()
        item_id = new_id()
        with self._db.transaction():
            if self._db.query_one(
                "SELECT chapter_id FROM chapters WHERE chapter_id = ?", (chapter_id,)
            ) is None:
                raise CanonWriteError(f"章节 {chapter_id} 不存在，无法添加目标。")
            next_position = self._db.query_scalar(
                "SELECT COALESCE(MAX(position), -1) + 1 FROM chapter_goal_items "
                "WHERE chapter_id = ?",
                (chapter_id,),
            ) or 0
            self._db.execute(
                """
                INSERT INTO chapter_goal_items
                    (item_id, chapter_id, position, text, done, done_at,
                     created_at, updated_at)
                VALUES (?, ?, ?, ?, 0, NULL, ?, ?)
                """,
                (item_id, chapter_id, int(next_position), cleaned, now, now),
            )
        return item_id

    def update_goal_item(
        self,
        item_id: str,
        *,
        text: str | None = None,
        done: bool | None = None,
        position: int | None = None,
    ) -> None:
        """改一条目标：内容、勾选状态、位置。三者可单独改。

        `done_at` 跟着 `done` 走：取消勾选时置回 NULL，不留旧值——
        留着会让人以为它还是勾上的。
        """
        now = utcnow_iso()
        with self._db.transaction():
            row = self._db.query_one(
                "SELECT chapter_id FROM chapter_goal_items WHERE item_id = ?", (item_id,)
            )
            if row is None:
                raise CanonWriteError(f"目标 {item_id} 不存在。")

            if text is not None:
                cleaned = text.strip()
                if not cleaned:
                    raise CanonWriteError("目标内容不能为空。")
                self._db.execute(
                    "UPDATE chapter_goal_items SET text = ?, updated_at = ? "
                    "WHERE item_id = ?",
                    (cleaned, now, item_id),
                )
            if done is not None:
                self._db.execute(
                    "UPDATE chapter_goal_items SET done = ?, done_at = ?, updated_at = ? "
                    "WHERE item_id = ?",
                    (1 if done else 0, now if done else None, now, item_id),
                )
            if position is not None:
                self._db.execute(
                    "UPDATE chapter_goal_items SET position = ?, updated_at = ? "
                    "WHERE item_id = ?",
                    (max(0, position), now, item_id),
                )
            if position is not None:
                self._renumber_goal_items(str(row["chapter_id"]), moved=item_id)

    def delete_goal_item(self, item_id: str) -> None:
        with self._db.transaction():
            row = self._db.query_one(
                "SELECT chapter_id FROM chapter_goal_items WHERE item_id = ?", (item_id,)
            )
            if row is None:
                raise CanonWriteError(f"目标 {item_id} 不存在。")
            self._db.execute(
                "DELETE FROM chapter_goal_items WHERE item_id = ?", (item_id,)
            )
            self._renumber_goal_items(str(row["chapter_id"]))

    def _renumber_goal_items(self, chapter_id: str, *, moved: str | None = None) -> None:
        """把 position 归一化成 0..n-1。必须在事务内调用。

        `position` 没有唯一约束（见迁移 014），所以插入或移动后可能出现重复值。
        归一化让顺序稳定，也让「移到第 2 位」这种操作不必先给别人腾位置。

        `moved` 是刚被移动的那一条：同 position 时它排在前面，
        否则「往上移一位」会因为 rowid 更大而看不出效果。
        """
        rows = self._db.query_all(
            "SELECT item_id, position, rowid FROM chapter_goal_items "
            "WHERE chapter_id = ? ORDER BY position, rowid",
            (chapter_id,),
        )
        ordered = sorted(
            rows,
            key=lambda row: (
                int(row["position"]),
                0 if moved is not None and row["item_id"] == moved else 1,
                int(row["rowid"]),
            ),
        )
        for index, row in enumerate(ordered):
            if int(row["position"]) != index:
                self._db.execute(
                    "UPDATE chapter_goal_items SET position = ? WHERE item_id = ?",
                    (index, row["item_id"]),
                )

    def snapshot_chapter_text_as_version(
        self, chapter_id: str, text: str, *, source_detail: str
    ) -> int:
        """把一段文本追加成一条历史版本，**不改动 content**。返回新版本号。

        ## 为什么需要一个不写正文的版本写入口

        正常写作时用户的内容全在 `draft_content`，而草稿刻意不产生版本
        （见上面 `save_chapter_draft`，最高原则 13）。于是「回滚到某个历史
        版本」会把用户尚未成为任何版本的全部草稿抹掉，且无从恢复——写作
        软件里最不能原谅的就是弄丢用户写的字。所以回滚前必须先给当前内容
        留一条版本，而这条快照不该顺手改写正文。

        ## 代价：「最新版本 == 当前正文」不再恒成立

        查过全部读 `chapter_versions` 的地方，没有一处依赖这条：

        - `dashboard_service` 用相邻版本 `word_count` 差分算今日新增字数。
          这条快照的差值正好是用户自上一条版本以来真写的字，统计变准而非变差。
        - `commit_service._idempotent_response` 只取 `MAX(version_number)`。
        - `postcommit_service` 只数条数。
        - `project_archive_service` 整表搬运。

        `source` 固定为 `'user'`：这条快照记的就是用户自己写的内容。
        """
        word_count = count_chinese_words(text)
        now = utcnow_iso()

        with self._db.transaction():
            row = self._db.query_one(
                "SELECT chapter_id FROM chapters WHERE chapter_id = ?", (chapter_id,)
            )
            if row is None:
                raise CanonWriteError(f"章节 {chapter_id} 不存在，无法留存版本快照。")

            next_version = (
                self._db.query_scalar(
                    "SELECT COALESCE(MAX(version_number), 0) + 1 FROM chapter_versions "
                    "WHERE chapter_id = ?",
                    (chapter_id,),
                )
                or 1
            )
            self._db.execute(
                """
                INSERT INTO chapter_versions
                    (version_id, chapter_id, version_number, content, word_count,
                     source, source_detail, created_at)
                VALUES (?, ?, ?, ?, ?, 'user', ?, ?)
                """,
                (new_id(), chapter_id, next_version, text, word_count,
                 source_detail, now),
            )

        return int(next_version)

    def save_chapter_content(
        self,
        chapter_id: str,
        content: str,
        *,
        source: Literal["user", "agent", "commit", "import"],
        source_detail: str | None = None,
    ) -> int:
        """写入章节正文并生成一个历史版本。返回新版本号。

        实际用到的三个取值：

        - `'user'`   用户手动编辑（规格 26.2 `PUT /api/chapters/{id}`）
        - `'commit'` 用户确认提交入库
        - `'import'` 归档还原与外部导入

        ## `'agent'` 在 CHECK 约束里，但生产代码不写它

        补丁应用只改 `draft_content`，不在版本表留版本
        （见 `revision_patch_service` 模块文档），所以 AI 改写的正文最终随
        提交以 `'commit'` 落库，与「用户自己手写完提交」是同一种记录。

        这是一个决定而不是遗漏：让改写也留一版就能区分二者，但那会让
        「回退到某一版」从「回到我确认过的正文」变成「回到某次改写的中途」，
        而版本表的语义是**正文的历史**，不该塞进草稿中间态。代价是「AI 生成
        字数」这个指标算不出来——改用修订接受率衡量改写贡献，数据源是
        `revision_patches.user_decision`（见 `schemas/stats.py`）。

        `tests/test_stats.py::test_production_never_writes_agent_source`
        守住这条：CHECK 约束仍允许 `'agent'`（改 CHECK 要重建表，代价大于
        收益），所以拦住误写靠的是那条测试。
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
        origin: AssetOrigin = "generated",
        inferred_from: list[str] | None = None,
        protagonist_knows_from_chapter: int | None = None,
    ) -> str:
        """创建资产。返回 asset_id。

        默认 status='candidate'：Agent 生成的提案一律先落 candidate，
        不影响后续生成（规格 10.1）。

        若要直接创建为 canon（用户手动录入表单、或导入旧文），
        必须显式传 status='canon' 并给出 confirmed_by。

        Args:
            origin: 来源标记（迁移 009，增补文档 10.4.2）。默认 'generated'。
                `inferred` 必须同时给 `inferred_from`。
            inferred_from: 推导依据的 asset_id 列表，仅 origin='inferred' 时用。
                校验见 `_validate_inference_rules`。
            protagonist_knows_from_chapter: 从第几章起主角已知这条设定。
                None 表示主角未知或不适用——正文写手组装上下文时会过滤掉
                这类条目，防止视角越界（增补文档附录 A.2）。
                **必须在写入这一刻给出**，事后无法推断。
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

        # 推理规则校验必须在写入之前：校验要读依据条目的当前 origin/status，
        # 写完再查就晚了。
        depth = self._validate_inference_rules(
            origin=origin, inferred_from=inferred_from, project_id=project_id
        )
        payload_to_write = dict(payload)
        if origin == "inferred":
            payload_to_write[INFERENCE_SOURCES_KEY] = list(inferred_from or [])
            payload_to_write[INFERENCE_DEPTH_KEY] = depth
        payload_json = json.dumps(payload_to_write, ensure_ascii=False)

        with self._db.transaction():
            self._db.execute(
                """
                INSERT INTO bible_assets
                    (asset_id, project_id, asset_type, name, summary, payload, status,
                     proposed_by_agent, proposed_in_run, created_at, updated_at,
                     origin, protagonist_knows_from_chapter)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (asset_id, project_id, asset_type, name, summary, payload_json,
                 status, proposed_by_agent, proposed_in_run, now, now,
                 origin, protagonist_knows_from_chapter),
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

            # 直接以 canon 建的资产（用户手工录入表单、导入旧文）也要进索引。
            #
            # 这里刻意**只在 canon 时排队**，与 `update_asset` /
            # `change_asset_status` 不同：那两处即使目标不是 canon 也要排
            # delete，因为资产可能已经在索引里；而新建的 asset_id 从未进过
            # 索引，给每条 candidate 提案都排一次 delete 只会让 outbox 里堆满
            # 对不存在 id 的删除。candidate 想进索引必须先经
            # `change_asset_status()`，那条路上已经有入队。
            if status == "canon":
                self._enqueue_asset_vector_op(project_id, asset_id, status, now)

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
        origin: AssetOrigin | None = None,
        inferred_from: list[str] | None = None,
        protagonist_knows_from_chapter: int | None = None,
        set_protagonist_knows: bool = False,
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

        Args:
            origin: 新的来源标记。None 表示不改。
                imported → inferred 的改写被拒（增补文档 10.4.2）。
            inferred_from: origin='inferred' 时的推导依据。
            protagonist_knows_from_chapter: 新的认知章节。
            set_protagonist_knows: 是否要改认知字段。
                单独一个开关是因为 None 在这里有两种含义——
                「不改」与「改成主角未知」，两者必须能区分
                （与 summary 的处理同构）。
        """
        now = utcnow_iso()

        with self._db.transaction():
            row = self._require_asset(asset_id, action="修改")
            old_status = row["status"]
            old_payload = row["payload"]

            # 什么都没传就什么都不做。一条没有实际变化的历史记录只会
            # 让审计日志变长而不增加任何信息——空 PUT 请求不该留痕。
            # 这个判断必须在 Canon 确认要求之前：无变更时没理由要求确认。
            if (
                name is None
                and summary is None
                and payload is None
                and tags is None
                and origin is None
                and not set_protagonist_knows
            ):
                return

            # imported 不得被推理结果改写（增补文档 10.4.2 第三条）。
            self._reject_inferred_overwriting_imported(
                current_origin=row["origin"],
                new_origin=origin,
                asset_id=asset_id,
            )
            depth = self._validate_inference_rules(
                origin=origin or row["origin"],
                inferred_from=(
                    inferred_from
                    if origin == "inferred"
                    else self._inference_sources_of(old_payload)
                ),
                project_id=row["project_id"],
            ) if origin == "inferred" else 0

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

            if payload is not None:
                payload_to_write = dict(payload)
                if origin == "inferred":
                    payload_to_write[INFERENCE_SOURCES_KEY] = list(inferred_from or [])
                    payload_to_write[INFERENCE_DEPTH_KEY] = depth
                payload_json = json.dumps(payload_to_write, ensure_ascii=False)
            else:
                payload_json = old_payload

            self._db.execute(
                """
                UPDATE bible_assets
                SET name = COALESCE(?, name),
                    summary = CASE WHEN ? THEN ? ELSE summary END,
                    payload = ?,
                    origin = COALESCE(?, origin),
                    protagonist_knows_from_chapter = CASE WHEN ? THEN ?
                        ELSE protagonist_knows_from_chapter END,
                    updated_at = ?
                WHERE asset_id = ?
                """,
                # summary 与认知字段都用显式开关而非 COALESCE：None 在这里是
                # 「不改」，但用户也可能想清空成 NULL，两者必须能区分。
                (name, summary is not None, summary, payload_json,
                 origin, set_protagonist_knows, protagonist_knows_from_chapter,
                 now, asset_id),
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

            # 改的是内容，分层没动 —— 但索引里那份文本（name + summary +
            # payload）已经过时了。传 old_status 是因为本方法不改 status。
            self._enqueue_asset_vector_op(
                str(row["project_id"]), asset_id, old_status, now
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
                self._enqueue_asset_vector_op(
                    str(row["project_id"]), asset_id, target_status, now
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

            self._enqueue_asset_vector_op(
                str(row["project_id"]), asset_id, target_status, now
            )

    def _enqueue_asset_vector_op(
        self, project_id: str, asset_id: str, new_status: str, now: str
    ) -> None:
        """按资产的新分层排队索引。必须在事务内调用。

        ## 只索引 Canon

        `active_bible_assets` 里 candidate 与 plan 也在，但**只有 canon 该进
        索引**：检索是为了让 AI 参考已确认的设定，把候选或计划层喂进去等于
        让未确认的内容以「查到的设定」身份影响正文，违反最高原则 13
        （草稿不是事实）。所以非 canon 一律排 delete —— 不是「跳过」：
        资产可能刚从 canon 改成别的分层，那时索引里已经有它，跳过就留成陈旧项。

        ## 为什么原先只有整库重建才索引它

        `rebuild_project_index()` 会把 canon 资产排一遍，所以**手动重建之后**
        设定确实进得去；但新增或改动一条设定不会触发任何排队，于是索引一直
        停在上一次重建的状态。用户感知是「刚写的设定 AI 不知道，重建一下就
        知道了」—— 一个没人会想到去按的按钮。
        """
        PostcommitStore(self._db).enqueue_vector_op(
            project_id=project_id,
            source_type="bible_asset",
            source_id=asset_id,
            operation="upsert" if new_status == "canon" else "delete",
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

            # 软删除对索引是硬删除：资产从所有正常查询里消失了，检索却还能
            # 命中它的话，等于把用户已经删掉的设定继续喂给 AI。
            # Canon 不受影响（向量库只是可重建的派生索引，最高原则 14），
            # 恢复时 restore_asset 会重新排 upsert。
            self._enqueue_asset_vector_op(
                str(row["project_id"]), asset_id, "deleted", now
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

            # 恢复的是生命周期，分层没动，所以按它原本的 status 决定索不索引
            # —— 恢复一条 candidate 不该让它进索引。
            self._enqueue_asset_vector_op(
                str(row["project_id"]), asset_id, str(row["status"]), now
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

    # ---------- Phase 6 大纲权威资产与运行态投影 ----------

    def create_outline_patch_proposal(self, patch: Any, *, on_created=None) -> str:
        """创建待确认大纲 Patch 单据；此时不写 Canon 与运行态投影。"""
        from schemas.outline import OutlinePatch

        if not isinstance(patch, OutlinePatch):
            raise CanonWriteError("大纲 Patch 契约无效，请使用 OutlinePatch 创建提案。")
        if patch.request_id is not None:
            raise CanonWriteError("新建大纲 Patch 不得预先指定 request_id。")
        target_statuses = {
            item.target_status.value if hasattr(item.target_status, "value") else str(item.target_status)
            for item in patch.items
        }
        if "canon" in target_statuses:
            raise CanonWriteError("大纲 Patch 不得请求直接写入 Canon。请先创建 Plan 或 Candidate 提案。")

        now = utcnow_iso()
        request_id = new_id()
        payload = patch.model_dump(mode="json")
        with self._db.transaction():
            self._db.execute(
                """
                INSERT INTO chat_action_requests
                    (request_id, project_id, action_type, status, payload, summary, created_at)
                VALUES (?, ?, 'create_plan_proposal', 'pending', ?, ?, ?)
                """,
                (request_id, patch.project_id, json.dumps(payload, ensure_ascii=False),
                 f"应用大纲 Patch：{patch.reason}", now),
            )
            self._db.execute(
                """
                INSERT INTO outline_patch_proposals
                    (patch_id, project_id, request_id, target_status, patch_json, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (patch.patch_id, patch.project_id, request_id,
                 "plan" if "plan" in target_statuses else "candidate",
                 json.dumps(payload, ensure_ascii=False), patch.reason, now),
            )
            if on_created is not None:
                # 凭据与提案共用提交边界；回调只能保存同步本地数据。
                on_created(request_id)
        return request_id

    def apply_confirmed_outline_patch(self, request_id: str) -> list[str]:
        """在单一事务内应用已确认 Patch，写权威资产、投影、关联与历史。"""
        from schemas.outline import OutlinePatch

        now = utcnow_iso()
        with self._db.transaction():
            request = self._db.query_one(
                """SELECT request_id, project_id, status FROM chat_action_requests
                   WHERE request_id = ?""", (request_id,)
            )
            if request is None:
                raise CanonWriteError(f"大纲变更确认请求 {request_id} 不存在。")
            if request["status"] != "confirmed":
                raise CanonWriteError(
                    f"大纲变更请求当前状态为「{request['status']}」，只有用户确认后的 confirmed 请求可以应用。"
                )
            proposal = self._db.query_one(
                "SELECT patch_id, project_id, patch_json, applied_at FROM outline_patch_proposals WHERE request_id = ?",
                (request_id,),
            )
            if proposal is None:
                raise CanonWriteError("该确认请求不是有效的大纲 Patch 提案，无法应用。")
            if proposal["applied_at"] is not None:
                raise CanonWriteError("该大纲 Patch 已应用，不能重复写入。")
            patch = OutlinePatch.model_validate_json(proposal["patch_json"])
            if patch.project_id != request["project_id"] or patch.project_id != proposal["project_id"]:
                raise CanonWriteError("大纲 Patch 的项目归属不一致，已拒绝写入以保护项目数据。")

            asset_ids: list[str] = []
            for item in patch.items:
                if item.target_status.value == "canon":
                    raise CanonWriteError("大纲 Patch 不得通过 payload 指定 Canon 状态。")
                payload = item.draft.model_dump(mode="json")
                payload["revision"] = item.expected_revision + 1 if item.expected_revision else 1
                payload["target_line_asset_ids"] = [link.line_asset_id for link in item.draft.narrative_lines]
                for link in item.draft.narrative_lines:
                    line = self._require_asset(link.line_asset_id, action="关联叙事线")
                    if line["project_id"] != patch.project_id or line["asset_type"] != "narrative_line":
                        raise CanonWriteError("大纲只能关联同一项目内的叙事线资产。")
                    self._upsert_narrative_line_projection(line, now)

                if item.operation.value == "create":
                    asset_id = new_id()
                    status = item.target_status.value
                    payload_json = json.dumps(payload, ensure_ascii=False)
                    self._db.execute(
                        """INSERT INTO bible_assets
                            (asset_id, project_id, asset_type, name, payload, status, created_at, updated_at)
                           VALUES (?, ?, 'outline', ?, ?, ?, ?, ?)""",
                        (asset_id, patch.project_id, item.draft.name, payload_json, status, now, now),
                    )
                    self._write_asset_history(asset_id=asset_id, change_type="create", old_payload=None,
                        new_payload=payload_json, old_status=None, new_status=status, changed_by="state_manager",
                        reason=f"用户确认的大纲 Patch：{patch.reason}", chapter_id=None, now=now)
                    outline_id = new_id()
                    self._db.execute(
                        """INSERT INTO outlines (outline_id, project_id, level, volume_id, chapter_id,
                            covers_from, covers_to, content, payload, status, revision, created_at, updated_at)
                           VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, 1, ?, ?)""",
                        (outline_id, patch.project_id, item.draft.level.value, item.draft.volume_id,
                         item.draft.covers_from, item.draft.covers_to, item.draft.content, payload_json,
                         status, now, now),
                    )
                    self._db.execute(
                        """INSERT INTO outline_asset_projections
                            (asset_id, outline_id, project_id, revision, confirmed_request_id, updated_at)
                           VALUES (?, ?, ?, 1, ?, ?)""",
                        (asset_id, outline_id, patch.project_id, request_id, now),
                    )
                else:
                    asset_id = item.asset_id
                    row = self._require_asset(asset_id, action="更新大纲")
                    if row["project_id"] != patch.project_id or row["asset_type"] != "outline":
                        raise CanonWriteError("待更新资产不是当前项目的大纲资产。")
                    projection = self._db.query_one(
                        "SELECT outline_id, revision FROM outline_asset_projections WHERE asset_id = ?", (asset_id,)
                    )
                    if projection is None:
                        raise CanonWriteError("大纲运行态投影缺失，无法安全更新。请先修复投影一致性。")
                    if projection["revision"] != item.expected_revision:
                        raise CanonWriteError("大纲版本已变化，请刷新后基于最新 revision 重新提交。")
                    if row["status"] == "canon":
                        raise CanonWriteError("本轮 Patch 不得直接修改 Canon 大纲，请走 Canon 变更确认流程。")
                    if item.draft.level.value != "volume":
                        self._reject_committed_chapter_rewrite(
                            patch.project_id, item.draft.covers_from, item.draft.covers_to
                        )
                    payload_json = json.dumps(payload, ensure_ascii=False)
                    revision = int(projection["revision"]) + 1
                    self._db.execute("UPDATE bible_assets SET name=?, payload=?, status=?, updated_at=? WHERE asset_id=?",
                        (item.draft.name, payload_json, item.target_status.value, now, asset_id))
                    self._write_asset_history(asset_id=asset_id, change_type="update", old_payload=row["payload"],
                        new_payload=payload_json, old_status=row["status"], new_status=item.target_status.value,
                        changed_by="state_manager", reason=f"用户确认的大纲 Patch：{patch.reason}", chapter_id=None, now=now)
                    self._db.execute(
                        """UPDATE outlines SET level=?, volume_id=?, covers_from=?, covers_to=?, content=?,
                            payload=?, status=?, revision=?, updated_at=? WHERE outline_id=?""",
                        (item.draft.level.value, item.draft.volume_id, item.draft.covers_from, item.draft.covers_to,
                         item.draft.content, payload_json, item.target_status.value, revision, now, projection["outline_id"]),
                    )
                    self._db.execute("UPDATE outline_asset_projections SET revision=?, confirmed_request_id=?, updated_at=? WHERE asset_id=?",
                        (revision, request_id, now, asset_id))
                    outline_id = projection["outline_id"]

                self._db.execute("DELETE FROM outline_narrative_line_links WHERE outline_id = ?", (outline_id,))
                if item.draft.narrative_lines:
                    self._db.execute_many(
                        "INSERT INTO outline_narrative_line_links (outline_id, line_asset_id, role) VALUES (?, ?, ?)",
                        [(outline_id, link.line_asset_id, link.role) for link in item.draft.narrative_lines],
                    )
                asset_ids.append(asset_id)

            self._db.execute("UPDATE outline_patch_proposals SET applied_at=? WHERE request_id=?", (now, request_id))
        return asset_ids

    def _reject_committed_chapter_rewrite(
        self, project_id: str, covers_from: int | None, covers_to: int | None
    ) -> None:
        """已提交章节对应的大纲不得被 Patch 静默改写（规格 13 章「允许根据已写内容修改未写计划」）。

        必须在事务内调用。范围空值按无界处理会把整本书都算成受保护范围，
        因此只在两端都给定时判定——近纲与单章纲在契约层已强制带范围。
        """
        if covers_from is None or covers_to is None:
            return
        row = self._db.query_one(
            """
            SELECT GROUP_CONCAT(chapter_number) AS numbers FROM (
                SELECT chapter_number FROM chapters
                WHERE project_id = ? AND status = 'committed'
                  AND chapter_number BETWEEN ? AND ?
                ORDER BY chapter_number
            )
            """,
            (project_id, covers_from, covers_to),
        )
        numbers = (row["numbers"] if row else None) or ""
        if not numbers:
            return
        chapters = "、".join(f"第 {n} 章" for n in numbers.split(","))
        raise CanonWriteError(
            f"这条大纲覆盖了已提交章节（{chapters}），不能被滚动更新改写。"
            "已提交章节是既成事实，请只更新尚未写作的章节范围。"
        )

    def rebuild_narrative_line_projections(self, project_id: str) -> list[str]:
        """按权威 bible_assets 重建项目内全部叙事线运行态投影。

        **只能由显式调用触发。** 读路径与一致性校验都不得顺手调它：
        静默修复会让「投影和权威数据不一致」这个事实永远不被发现，
        而不一致往往意味着有第二条写入路径在绕过 State Manager
        （规格最高原则 11）。校验只报告，修不修由用户决定。

        这里不是第二条 Canon 写入路径：`bible_assets` 一个字节都不动，
        只把权威 payload 投影到 `narrative_lines` 运行态表。

        Returns:
            被重建的 line_asset_id 列表。

        Raises:
            CanonWriteError: 项目不存在。
        """
        now = utcnow_iso()
        with self._db.transaction():
            if self._db.query_one(
                "SELECT project_id FROM projects WHERE project_id = ?", (project_id,)
            ) is None:
                raise CanonWriteError(f"项目 {project_id} 不存在，无法重建叙事线投影。")

            rows = self._db.query_all(
                """
                SELECT a.asset_id, a.project_id, a.name, a.payload
                FROM bible_assets AS a
                LEFT JOIN bible_asset_lifecycle AS l ON l.asset_id = a.asset_id
                WHERE a.project_id = ?
                  AND a.asset_type = 'narrative_line'
                  AND COALESCE(l.lifecycle, 'active') = 'active'
                ORDER BY a.name
                """,
                (project_id,),
            )
            rebuilt: list[str] = []
            for row in rows:
                self._upsert_narrative_line_projection(dict(row), now)
                rebuilt.append(row["asset_id"])

        logger.info("项目 %s 重建了 %s 条叙事线投影", project_id, len(rebuilt))
        return rebuilt

    def _upsert_narrative_line_projection(self, line: dict[str, Any], now: str) -> None:
        """让叙事线运行态严格由权威 Bible 资产投影得来。"""
        payload = json.loads(line["payload"])
        self._db.execute(
            """INSERT INTO narrative_lines (line_id, project_id, line_type, title, description, status,
                current_stage, target_stage, last_active_chapter, stall_threshold, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(line_id) DO UPDATE SET line_type=excluded.line_type, title=excluded.title,
                description=excluded.description, status=excluded.status, current_stage=excluded.current_stage,
                target_stage=excluded.target_stage, last_active_chapter=excluded.last_active_chapter,
                stall_threshold=excluded.stall_threshold, updated_at=excluded.updated_at""",
            (line["asset_id"], line["project_id"], payload.get("line_type", "sub"), line["name"],
             payload.get("description"), payload.get("state", "not_started"), payload.get("current_stage"),
             payload.get("target_stage"), payload.get("last_active_chapter"), payload.get("stall_threshold", 10), now, now),
        )

    # ---------- 资产内部辅助 ----------

    # ------------------------------------------------------------------
    # origin 校验（增补文档 10.4.2 的两条硬规则）
    #
    # 为什么在 State Manager 而不在 Agent 里：Agent 拿不到数据库，
    # 无从知道「我引用的这条依据当前是什么 origin、什么 status」。
    # 把校验放 Agent 里等于让它自证清白（规格最高原则 11、12）。
    # ------------------------------------------------------------------

    def _validate_inference_rules(
        self,
        *,
        origin: str,
        inferred_from: list[str] | None,
        project_id: str | None = None,
    ) -> int:
        """校验 `inferred` 的推导依据合法，返回本次的推理深度。

        Args:
            origin: 本次写入的来源。非 `inferred` 时直接返回深度 0。
            inferred_from: 推导依据的 asset_id 列表。
            project_id: 期望的项目 ID。给定时校验依据不跨项目——
                跨项目推导等于把另一本书的设定当依据，一定是 bug。

        Returns:
            本次写入的推理深度（1 表示直接基于 imported/canon）。

        Raises:
            AssetOriginError: 依据缺失、依据不合法、或深度超限。
        """
        if origin != "inferred":
            return 0

        if not inferred_from:
            raise AssetOriginError(
                "origin='inferred' 必须给出推导依据（inferred_from）。"
                "没有依据的推理无法追溯，也无法判断推理深度"
                "（增补文档 10.4.2）。"
            )

        max_source_depth = 0
        for source_id in inferred_from:
            row = self._db.query_one(
                """
                SELECT a.asset_id, a.project_id, a.origin, a.status, a.payload,
                       COALESCE(l.lifecycle, 'active') AS lifecycle
                FROM bible_assets AS a
                LEFT JOIN bible_asset_lifecycle AS l ON l.asset_id = a.asset_id
                WHERE a.asset_id = ?
                """,
                (source_id,),
            )
            if row is None:
                raise AssetOriginError(
                    f"推导依据 {source_id} 不存在，无法作为 inferred 的基础。"
                )
            if row["lifecycle"] != "active":
                raise AssetOriginError(
                    f"推导依据 {source_id} 已被拒绝或删除"
                    f"（lifecycle={row['lifecycle']}），不能作为推理基础。"
                )
            if project_id is not None and row["project_id"] != project_id:
                raise AssetOriginError(
                    f"推导依据 {source_id} 属于项目 {row['project_id']}，"
                    f"与本次写入的项目 {project_id} 不同，拒绝跨项目推理。"
                )

            source_origin = row["origin"]
            source_status = row["status"]

            # 硬规则一：只能基于 imported 或**已确认 canon**推导。
            # 一条 inferred 只有在被用户确认成 canon 之后才能当依据——
            # 那时它已经过人工判断，不再是纯猜测。
            is_allowed = (
                source_origin in INFERENCE_ALLOWED_SOURCE_ORIGINS
                or source_status == "canon"
            )
            if not is_allowed:
                raise AssetOriginError(
                    f"推导依据 {source_id} 的来源是 {source_origin}、"
                    f"分层是 {source_status}，不能作为 inferred 的基础。"
                    "inferred 只能基于 imported 或已确认 canon 推导，"
                    "不得基于另一条未确认的 inferred——"
                    "A 推 B、B 再推 C 会把每一步的偏差逐级放大，"
                    "而从 C 完全看不出它是两层猜测的结果"
                    "（增补文档 10.4.2）。"
                )

            max_source_depth = max(
                max_source_depth, self._inference_depth_of(row["payload"])
            )

        depth = max_source_depth + 1
        if depth > MAX_INFERENCE_DEPTH:
            raise AssetOriginError(
                f"推理深度 {depth} 超过上限 {MAX_INFERENCE_DEPTH}。"
                "越深的推理链越难验证，偏差也越大；"
                "请先把中间结论确认为 Canon，再从它继续推导"
                "（增补文档 10.4.2）。"
            )
        return depth

    @staticmethod
    def _inference_sources_of(payload_json: str | None) -> list[str]:
        """读一条资产 payload 里记录的推导依据。读不出就当空列表。"""
        if not payload_json:
            return []
        try:
            payload = json.loads(payload_json)
        except (TypeError, ValueError):
            return []
        if not isinstance(payload, dict):
            return []
        value = payload.get(INFERENCE_SOURCES_KEY)
        return [str(v) for v in value] if isinstance(value, list) else []

    @staticmethod
    def _inference_depth_of(payload_json: str | None) -> int:
        """读一条资产 payload 里记录的推理深度。读不出就当 0。"""
        if not payload_json:
            return 0
        try:
            payload = json.loads(payload_json)
        except (TypeError, ValueError):
            return 0
        if not isinstance(payload, dict):
            return 0
        value = payload.get(INFERENCE_DEPTH_KEY)
        return value if isinstance(value, int) and value > 0 else 0

    def _reject_inferred_overwriting_imported(
        self, *, current_origin: str, new_origin: str | None, asset_id: str
    ) -> None:
        """imported 的优先级永远高于 inferred（增补文档 10.4.2）。

        系统可以提示某条 imported 设定有问题，但不得因为「推理结果更自洽」
        而改写用户写的条目。判断权在用户。
        """
        if current_origin == "imported" and new_origin == "inferred":
            raise AssetOriginError(
                f"资产 {asset_id} 的来源是 imported（用户提供），"
                "不能被改写成 inferred（系统推理）。"
                "imported 的优先级永远高于 inferred：系统可以提示这条设定"
                "可能有问题，但改不改由用户决定，不得因为「推理结果更自洽」"
                "就自行覆盖（增补文档 10.4.2）。"
            )

    def _require_asset(self, asset_id: str, *, action: str) -> dict[str, Any]:
        """取资产及其生命周期状态，不存在就报错。

        必须在事务内调用：读出来的状态紧接着被用于写入判定，
        中间不能有其他写入插进来。
        """
        row = self._db.query_one(
            """
            SELECT a.asset_id, a.project_id, a.asset_type, a.name, a.summary,
                   a.payload, a.status, a.canon_since_chapter,
                   a.origin, a.protagonist_knows_from_chapter,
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

    def save_chapter_summary(
        self, chapter_id: str, summary: str, *, volume_summary: str | None = None,
        evidence: list[dict[str, Any]] | None = None,
        source_content_hash: str | None = None,
    ) -> None:
        """写章节摘要，并可一并刷新卷摘要（规格第 16 章第 1 项）。

        摘要挂在 `chapters` 行上，属于章节记录的一部分，因此写入必须走
        State Manager——提交后闭环任务不得直接写章节表（最高原则 11）。

        与 `save_chapter_content` 的区别：摘要是已提交正文的派生物，
        不产生新的正文版本，也不改章节状态。
        """
        if not summary.strip():
            raise CanonWriteError("章节摘要不能为空。")

        now = utcnow_iso()
        with self._db.transaction():
            row = self._db.query_one(
                "SELECT volume_id, project_id, content, status FROM chapters WHERE chapter_id = ?", (chapter_id,)
            )
            if row is None:
                raise CanonWriteError(f"章节 {chapter_id} 不存在，无法写入摘要。")
            verified = None
            if evidence is not None:
                if row["status"] != "committed":
                    raise CanonWriteError("只有已提交正文可以生成可追溯摘要记忆。")
                if source_content_hash != text_hash(row["content"] or ""):
                    raise CanonWriteError("摘要生成期间正文已经变化，请基于当前正文重新生成。")
                try:
                    verified = verify_evidence(row["content"] or "", evidence)
                except SummaryEvidenceError as error:
                    raise CanonWriteError(str(error)) from error
            self._db.execute(
                "UPDATE chapters SET summary = ?, updated_at = ? WHERE chapter_id = ?",
                (summary, now, chapter_id),
            )
            # 摘要、证据与版本核对必须同事务；手工/旧调用只保存展示摘要，不沿用旧证据。
            self._db.execute("DELETE FROM chapter_summary_evidence WHERE chapter_id = ?", (chapter_id,))
            if verified is not None:
                self._db.execute(
                    """INSERT INTO chapter_summary_evidence
                       (chapter_id, source_content_hash, summary_hash, memory_text,
                        evidence_json, verification_version, verified_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (chapter_id, source_content_hash, text_hash(summary), render_memory(verified),
                     json.dumps(verified, ensure_ascii=False), EVIDENCE_VERSION, now),
                )
            if volume_summary is not None:
                self._db.execute(
                    "UPDATE volumes SET summary = ?, updated_at = ? WHERE volume_id = ?",
                    (volume_summary, now, row["volume_id"]),
                )

            # 摘要进向量索引队列。
            #
            # `vector_outbox.source_type` 的 CHECK 从迁移 002 起就有 `summary`
            # 这一档，`PostcommitService._vector_source_text()` 也一直认得它，
            # 但**在此之前没有任何地方生产这种行**——那一档是死代码。
            #
            # 为什么它值得接上：`ChromaVectorIndex.upsert()` 一个来源存一条
            # 文档，不切块。所以一章三千字被压成**一个**向量，语义被摊平；
            # 而且整章原文发给 embedding 端点时截不截、截在哪由上游决定，
            # 我们这边没有任何截断处理。两百字的摘要不吃这两个问题，
            # 它是章节这一层真正可检索的粒度。
            #
            # 与正文那条不冲突：两者 source_type 不同，doc id 也就不同，
            # 各自独立存在。检索时正文命中给原话、摘要命中给「那一章讲了什么」。
            PostcommitStore(self._db).enqueue_vector_op(
                project_id=str(row["project_id"]),
                source_type="summary",
                source_id=chapter_id,
                operation="upsert",
                now=now,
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
        proposal_decision_ids: list[str] | None = None,
        schedule_postcommit: bool = True,
        expected_draft_hash: str | None = None,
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
            proposal_decision_ids: `canon_change_decisions` 里本次要标记为
                applied 的决策 id（规格 18.4）。必须已是 `confirmed`，
                且属于本章——否则整体回滚。
            schedule_postcommit: 是否排入提交后闭环任务（规格第 16 章 10 项）。
            expected_draft_hash: 提交确认时的草稿哈希，交互式提交必须提供。
                在写事务内复核，避免预检之后的自动保存被旧正文覆盖。

        Returns:
            CommitResult，用于向用户报告实际写入了什么。
        """
        asset_changes = asset_changes or []
        truth_events = truth_events or []
        fact_assertions = fact_assertions or []
        proposal_decision_ids = proposal_decision_ids or []
        now = utcnow_iso()

        with self._db.transaction():
            chapter = self._db.query_one(
                """
                SELECT chapter_id, project_id, chapter_number, status, content, draft_content
                FROM chapters WHERE chapter_id = ?
                """,
                (chapter_id,),
            )
            if chapter is None:
                raise CanonWriteError(f"章节 {chapter_id} 不存在，无法提交。")

            if expected_draft_hash is not None:
                # 预检与写入之间另一窗口仍可能保存。BEGIN IMMEDIATE 和连接锁
                # 让这次复核与后续正文、事实、版本写入处于同一不可插入写入的事务。
                if chapter["status"] == "committed":
                    raise ChapterCommitConflictError("本章已由其他提交请求完成，请刷新确认界面。")
                current_text = chapter["draft_content"] if chapter["draft_content"] is not None else chapter["content"] or ""
                if hashlib.sha256(current_text.encode("utf-8")).hexdigest() != expected_draft_hash:
                    raise ChapterCommitConflictError(
                        "草稿已变化，提交已取消，新保存的正文已保留。请刷新确认界面后重新提交。"
                    )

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
                assertions_closed += self._insert_fact_assertion(project_id, assertion, now)

            # 7 排入提交后闭环任务（规格第 16 章的 10 项）
            scheduled = 0
            if schedule_postcommit:
                scheduled = self._schedule_postcommit_tasks(chapter_id, now)

            # 8 Canon 提案决策与章节提交保持同一事务。
            # CommitService 已在事务外校验过一遍；这里再校验 chapter 归属与
            # confirmed 状态，因为「决策」与「写 Canon」必须同生同死——
            # 提交回滚了却留下 applied 决策，界面会把没写进去的变更显示成已应用。
            if proposal_decision_ids:
                placeholders = ", ".join("?" for _ in proposal_decision_ids)
                decision_rows = self._db.query_all(
                    f"""
                    SELECT decision_id, chapter_id, decision
                    FROM canon_change_decisions
                    WHERE decision_id IN ({placeholders})
                    """,
                    proposal_decision_ids,
                )
                found = {row["decision_id"]: dict(row) for row in decision_rows}
                if len(found) != len(set(proposal_decision_ids)):
                    raise CanonWriteError("待应用的 Canon 变更决策记录不存在，提交已整体回滚。")
                if any(row["chapter_id"] != chapter_id for row in found.values()):
                    raise CanonWriteError("待应用的 Canon 变更决策不属于本章，提交已整体回滚。")
                if any(row["decision"] != "confirmed" for row in found.values()):
                    raise CanonWriteError(
                        "只有用户已确认的 Canon 变更才能写入，提交已整体回滚。"
                    )
                self._db.execute(
                    f"""
                    UPDATE canon_change_decisions
                    SET decision = 'applied', committed_chapter_id = ?, decided_at = ?
                    WHERE decision_id IN ({placeholders})
                      AND chapter_id = ? AND decision = 'confirmed'
                    """,
                    [chapter_id, now, *proposal_decision_ids, chapter_id],
                )

            # 9 章节正文进向量索引队列（规格 16 章第 7 项）。
            #
            # 走 PostcommitStore 的队列入口而不是在这里拼 SQL，理由有两条：
            # 一是队列级去重规则只有一份实现（同一来源的未消费意图只保留最后
            # 一次）；二是本模块不该出现任何针对 vector_outbox 的读或删——
            # 派生索引队列不是 Canon，也不是本模块的事实来源（架构守卫钉住）。
            #
            # 它内部的 `with transaction()` 复用这里的最外层事务，因此 Canon
            # 回滚时 outbox 一并回滚，不留残留行。
            PostcommitStore(self._db).enqueue_vector_op(
                project_id=project_id,
                source_type="chapter",
                source_id=chapter_id,
                operation="upsert",
                now=now,
            )

            # 10 本章补丁里每一笔都有了去向（应用或拒绝）的，整份标为已处理。
            self._sync_memory_patch_applied(chapter_id)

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

    def _insert_fact_assertion(
        self, project_id: str, assertion: FactAssertionInput, now: str
    ) -> int:
        """按区间插入一条 canon 断言，返回被截断的旧断言数。

        断言区间是左闭右开 `[valid_from, valid_to)`，`valid_to IS NULL` 表示至今有效
        （读取侧见 `repositories/facts.py` 的 `valid_to_chapter > ?`）。时间旅行查询成立的
        前提是：任一章里每个 (entity, attribute) 只有一条有效断言。

        ## 为什么不能只「关掉上一条开着的」

        写入不保证按章号顺序到达：章节可以乱序提交，记忆补丁更是在章提交**之后**
        才补写（`apply_memory_updates`）。第 12 章的值在第 40 章已有新值之后才落库时，
        只关 `valid_to IS NULL` 的那条会漏掉两件事——
        一是第 5 章那条已被第 40 章截到 40，它仍盖着 12~40，与新值重叠；
        二是新值自己不能开到「至今」，否则与第 40 章那条同时有效。
        所以这里做通用的区间插入：盖住 N 的都截到 N，新值截到下一条的起点。
        """
        n = assertion.valid_from_chapter
        closed = self._db.execute(
            """
            UPDATE fact_assertions
            SET valid_to_chapter = ?
            WHERE project_id = ?
              AND entity_id = ?
              AND attribute = ?
              AND status = 'canon'
              AND valid_from_chapter <= ?
              AND (valid_to_chapter IS NULL OR valid_to_chapter > ?)
            """,
            (n, project_id, assertion.entity_id, assertion.attribute, n, n),
        )
        next_from = self._db.query_scalar(
            """
            SELECT MIN(valid_from_chapter) FROM fact_assertions
            WHERE project_id = ? AND entity_id = ? AND attribute = ?
              AND status = 'canon' AND valid_from_chapter > ?
            """,
            (project_id, assertion.entity_id, assertion.attribute, n),
        )

        assertion_id = new_id()
        self._db.execute(
            """
            INSERT INTO fact_assertions
                (assertion_id, project_id, entity_id, attribute, value,
                 valid_from_chapter, valid_to_chapter, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'canon', ?)
            """,
            (assertion_id, project_id, assertion.entity_id, assertion.attribute,
             assertion.value, n, next_from, now),
        )

        if assertion.derived_from_events:
            self._db.execute_many(
                """
                INSERT OR IGNORE INTO fact_assertion_sources (assertion_id, event_id)
                VALUES (?, ?)
                """,
                [(assertion_id, eid) for eid in assertion.derived_from_events],
            )
        return closed

    def _sync_memory_patch_applied(self, chapter_id: str) -> int:
        """把「每一笔更新都已应用或已拒绝」的补丁标为 applied，返回标记数。

        此前全库没有任何地方把 `memory_patches.applied` 置 1：应用过的补丁
        会永远留在「历史遗留」积压里，用户以为没生效又去点一次。

        按决策表的 (kind, source_id) 匹配，而不是算 proposal_id：数据库层
        不该反向依赖 service 层的哈希约定。source_id 的形状
        `patch_id|entity_id|field` 由 CommitService 定义并写进决策表。

        没有字段更新的补丁（只有 adds/removes）不动：那两类目前没有任何
        应用路径，标成已处理等于替用户宣布「已处理」。
        """
        rows = self._db.query_all(
            "SELECT patch_id, updates FROM memory_patches WHERE chapter_id = ? AND applied = 0",
            (chapter_id,),
        )
        if not rows:
            return 0
        settled = {
            row["source_id"]
            for row in self._db.query_all(
                """
                SELECT source_id FROM canon_change_decisions
                WHERE chapter_id = ? AND kind = 'memory_patch'
                  AND decision IN ('applied', 'rejected')
                """,
                (chapter_id,),
            )
        }
        marked = 0
        for row in rows:
            updates = json.loads(row["updates"] or "[]")
            keys = {
                f"{row['patch_id']}|{item.get('entity_id')}|{item.get('field')}"
                for item in updates
                if isinstance(item, dict)
            }
            if keys and keys <= settled:
                self._db.execute(
                    "UPDATE memory_patches SET applied = 1 WHERE patch_id = ?",
                    (row["patch_id"],),
                )
                marked += 1
        return marked

    def sync_memory_patch_applied(self, chapter_id: str) -> int:
        """拒绝一笔更新后调用：拒绝不写 Canon，但同样让那份补丁有了去向。"""
        with self._db.transaction():
            return self._sync_memory_patch_applied(chapter_id)

    def apply_memory_updates(
        self,
        chapter_id: str,
        *,
        fact_assertions: list[FactAssertionInput],
        proposal_decision_ids: list[str],
    ) -> tuple[int, int]:
        """把已提交章节里用户勾选的记忆更新写成 Canon，返回 (写入数, 截断数)。

        ## 为什么需要这个入口

        MemoryPatch 由提交后闭环产出，挂在**刚提交的那一章**上；而此前它进 Canon
        的唯一入口是「提交那一章」——那一章已是 committed，再提交只会返回幂等结果。
        于是角色状态、关系、知识状态的更新永远停在候选表里，写到几十章后表现为
        「这个角色的状态怎么一直没变」。

        ## 为什么这不是绕开闸门

        原先拒绝的是**跨章批量**写入（最高原则 12、13）。这里仍然：
        - 按章：只收属于本章的决策与补丁；
        - 用户逐项确认：决策必须已是 confirmed（CommitService 从用户勾选落成）；
        - 只收已提交章节：该章正文已过人审闸门成为 Canon，补丁是对它的派生；
        - 走 State Manager、同一事务：断言、决策 applied、补丁标记同生同死。
        """
        now = utcnow_iso()
        with self._db.transaction():
            chapter = self._db.query_one(
                "SELECT project_id, status FROM chapters WHERE chapter_id = ?",
                (chapter_id,),
            )
            if chapter is None:
                raise CanonWriteError(f"章节 {chapter_id} 不存在，无法应用记忆更新。")
            if chapter["status"] != "committed":
                raise CanonWriteError(
                    "只有已提交的章节才能单独应用记忆更新；未提交的章节请在提交时一并勾选。"
                )
            if not proposal_decision_ids:
                raise CanonWriteError("没有勾选任何记忆更新。")

            placeholders = ", ".join("?" for _ in proposal_decision_ids)
            found = {
                row["decision_id"]: dict(row)
                for row in self._db.query_all(
                    f"""
                    SELECT decision_id, chapter_id, kind, decision
                    FROM canon_change_decisions WHERE decision_id IN ({placeholders})
                    """,
                    proposal_decision_ids,
                )
            }
            if len(found) != len(set(proposal_decision_ids)):
                raise CanonWriteError("待应用的决策记录不存在，本次没有写入任何东西。")
            if any(row["chapter_id"] != chapter_id for row in found.values()):
                raise CanonWriteError("待应用的决策不属于本章，本次没有写入任何东西。")
            if any(row["kind"] != "memory_patch" for row in found.values()):
                raise CanonWriteError(
                    "这个入口只应用记忆更新；资产与事实事件只能随章提交写入。"
                )
            if any(row["decision"] != "confirmed" for row in found.values()):
                raise CanonWriteError("只有用户已确认的更新才能写入，本次没有写入任何东西。")

            closed = 0
            for assertion in fact_assertions:
                closed += self._insert_fact_assertion(chapter["project_id"], assertion, now)

            self._db.execute(
                f"""
                UPDATE canon_change_decisions
                SET decision = 'applied', committed_chapter_id = ?, decided_at = ?
                WHERE decision_id IN ({placeholders}) AND decision = 'confirmed'
                """,
                [chapter_id, now, *proposal_decision_ids],
            )
            self._sync_memory_patch_applied(chapter_id)

        logger.info(
            "章节 %s 应用记忆更新 %s 条（截断旧断言 %s 条）",
            chapter_id, len(fact_assertions), closed,
        )
        return len(fact_assertions), closed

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

        只更新显式传入字段；两个可空上限允许 None，其余字段保持旧语义。
        """
        unknown = set(params) - set(self.PROJECT_UPDATABLE_FIELDS)
        if unknown:
            raise CanonWriteError(
                f"不认识这些项目字段：{'、'.join(sorted(unknown))}。可用字段见规格 29.2。"
            )

        # API 与持久化层必须同时支持清空，否则前端会收到“成功”却仍读回旧值。
        nullable_fields = {"target_total_words", "chapter_token_budget"}
        changes = {
            key: value for key, value in params.items()
            if value is not None or key in nullable_fields
        }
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

    def set_project_visibility(self, project_id: str, is_hidden: bool, *, control_job_id: str | None = None) -> None:
        """仅收起日常入口；恢复不需要重建任何数据。"""
        with self._db.transaction():
            if is_hidden and self._db.query_one(
                "SELECT 1 FROM jobs WHERE project_id = ? AND job_id != COALESCE(?, '') AND status IN ('pending','running','paused','awaiting_user') LIMIT 1",
                (project_id, control_job_id),
            ):
                raise CanonWriteError("作品还有未结束的任务，请先完成或取消任务，再隐藏作品。")
            self._db.execute(
                "INSERT OR IGNORE INTO project_visibility (project_id, is_hidden) VALUES (?, 0)",
                (project_id,),
            )
            self._db.execute(
                "UPDATE project_visibility SET is_hidden = ? WHERE project_id = ? AND is_hidden != ?",
                (int(is_hidden), project_id, int(is_hidden)),
            )
            self._db.execute(
                "UPDATE projects SET updated_at = ? WHERE project_id = ?",
                (utcnow_iso(), project_id),
            )

    def move_uncommitted_chapter(self, chapter_id: str, volume_id: str, expected_volume_id: str) -> None:
        """保留章号、正文和历史；已定稿章的卷摘要语义不能靠改外键迁移。"""
        with self._db.transaction():
            chapter = self._db.query_one("SELECT * FROM active_chapters WHERE chapter_id = ?", (chapter_id,))
            target = self._db.query_one("SELECT * FROM volumes WHERE volume_id = ?", (volume_id,))
            if chapter is None or target is None:
                raise CanonWriteError("章节或目标卷不存在，请刷新目录后重试。")
            if chapter["volume_id"] != expected_volume_id:
                raise CanonWriteError("章节所属卷已变化，请刷新目录后重试。")
            if chapter["project_id"] != target["project_id"]:
                raise CanonWriteError("章节只能移动到同一作品的卷中。")
            if chapter["status"] == "committed" or chapter["committed_at"] is not None:
                raise CanonWriteError("已定稿章节关联正式事实与卷摘要，暂不支持跨卷移动。")
            if chapter["volume_id"] == volume_id:
                return
            # 暂停和待确认任务仍保存旧卷上下文，不能在恢复时继续写入旧位置。
            if self._db.query_one(
                "SELECT 1 FROM jobs WHERE chapter_id = ? AND status IN ('pending','running','paused','awaiting_user') LIMIT 1",
                (chapter_id,),
            ):
                raise CanonWriteError("章节还有未结束的任务，请先完成或取消任务，再移动。")
            # 目录移动不改变正文版本锁，避免后台自动保存因纯目录变化被误拒绝。
            self._db.execute("UPDATE chapters SET volume_id = ? WHERE chapter_id = ?", (volume_id, chapter_id))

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
        #
        # 这里必须读基表而不是 active_chapters：回收站里的章节**仍然占着章节
        # 号**（那个 UNIQUE 建在 chapters 上，视图管不到）。按视图查的话，
        # 第 5 章在回收站里时新建第 5 章会通过这一关，然后撞 UNIQUE 报英文
        # IntegrityError——恰好是这段代码要避免的那种错误信息。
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

    def import_chapter_drafts(
        self, project_id: str, groups: list[ImportedVolumeInput]
    ) -> ManuscriptImportWrite:
        """把切好的旧稿一次性写成草稿章节（规格 5.3、29.1 第 2 步 c）。

        ## 导入的章是草稿，不是 Canon

        最高原则 13：只有用户确认后的章节修订才能成为 Canon。「把文件拖进来」
        不是对每一章的逐章确认——旧稿里可能有作者自己都想改的设定、写崩的
        章节、贴错的段落。所以正文落 `draft_content`、状态 `drafting`，
        `content` 保持空：不进 FTS 正文索引、不产生版本、不触发提交后闭环，
        生成下一章时上下文也读不到它们（`context_builder` 只取 committed）。

        已知缺口：现有提交入口（`CommitService.commit_chapter`）要求章节生成
        工作流的人审闸门已通过，而那条工作流会重写正文。所以导入的旧章目前
        没有路径成为 Canon——要补的是一条「逐章确认已写好的草稿」的提交入口，
        而不是在这里放宽成直接写 Canon。

        不写 `chapter_versions` 还有一个具体理由：驾驶舱与数据统计的「今日
        新增字数」是按相邻版本差分算的（`dashboard_service`），导入几十万字
        会被算成今天写的。

        ## 只追加，不覆盖

        - 新章节号从项目现有最大章号（含回收站，它们仍占着号）往后排。
        - 追加到已有卷时，这一卷之后的卷里不能有任何章节：章节号全书连续，
          插到中间一卷会让第 3 卷里出现比第 4 卷还大的章号。
        - 新卷排在现有卷之后。
        - 只有标题没有正文的章建成空章（`planned`），不写空串草稿。

        ## 要么全写要么全不写

        整个导入在一个事务里；内部调用的 `create_volume` / `create_chapter` /
        `save_chapter_draft` 各自的 `transaction()` 会复用这一层（可重入），
        任何一章失败都整体回滚。
        """
        if not groups or not any(group.chapters for group in groups):
            raise CanonWriteError("没有要导入的章节。")
        for position, group in enumerate(groups):
            if group.volume_id is not None and position != 0:
                raise CanonWriteError("只有第一组章节可以追加到已有卷，其余只能新建卷。")
            if group.volume_id is None and not (group.title or "").strip():
                raise CanonWriteError("新建卷需要卷标题。")

        with self._db.transaction():
            if self._db.query_one(
                "SELECT 1 FROM projects WHERE project_id = ?", (project_id,)
            ) is None:
                raise CanonWriteError(f"项目 {project_id} 不存在，无法导入章节。")

            first = groups[0]
            if first.volume_id is not None:
                volume = self._db.query_one(
                    "SELECT project_id, volume_number, title FROM volumes WHERE volume_id = ?",
                    (first.volume_id,),
                )
                if volume is None or volume["project_id"] != project_id:
                    raise CanonWriteError("目标卷不存在或不属于当前项目。")
                later = self._db.query_one(
                    """
                    SELECT v.volume_number, v.title
                    FROM chapters AS c JOIN volumes AS v ON v.volume_id = c.volume_id
                    WHERE c.project_id = ? AND v.volume_number > ?
                    ORDER BY v.volume_number LIMIT 1
                    """,
                    (project_id, volume["volume_number"]),
                )
                if later is not None:
                    raise CanonWriteError(
                        f"第 {volume['volume_number']} 卷《{volume['title']}》后面的"
                        f"第 {later['volume_number']} 卷《{later['title']}》已经有章节。"
                        "章节号全书连续，追加到这里会让章节号乱序。"
                        "请选最后一卷，或让导入新建卷。"
                    )

            next_number = int(self._db.query_scalar(
                "SELECT COALESCE(MAX(chapter_number), 0) FROM chapters WHERE project_id = ?",
                (project_id,),
            ) or 0) + 1
            next_volume = int(self._db.query_scalar(
                "SELECT COALESCE(MAX(volume_number), 0) FROM volumes WHERE project_id = ?",
                (project_id,),
            ) or 0) + 1

            first_number = next_number
            created_volumes: list[str] = []
            chapter_ids: list[str] = []
            drafted = empty = 0
            for group in groups:
                if group.volume_id is not None:
                    volume_id = group.volume_id
                else:
                    volume_id = self.create_volume(
                        project_id=project_id,
                        volume_number=next_volume,
                        title=(group.title or "").strip(),
                    )
                    created_volumes.append(volume_id)
                    next_volume += 1
                for chapter in group.chapters:
                    chapter_id = self.create_chapter(
                        volume_id=volume_id,
                        chapter_number=next_number,
                        title=chapter.title.strip() or f"第 {next_number} 章",
                    )
                    if chapter.body.strip():
                        self.save_chapter_draft(chapter_id, chapter.body)
                        self.update_chapter_meta(chapter_id, status="drafting")
                        drafted += 1
                    else:
                        empty += 1
                    chapter_ids.append(chapter_id)
                    next_number += 1

        logger.info(
            "旧稿导入：项目 %s 写入 %d 章草稿（第 %d–%d 章），新建 %d 卷",
            project_id, len(chapter_ids), first_number, next_number - 1, len(created_volumes),
        )
        return ManuscriptImportWrite(
            created_volume_ids=created_volumes,
            chapter_ids=chapter_ids,
            first_chapter_number=first_number,
            last_chapter_number=next_number - 1,
            drafted_count=drafted,
            empty_count=empty,
        )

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

    #: 与 GenerationOptions / 作品参数同一区间，也是迁移 027 的 CHECK 约束。
    CHAPTER_TARGET_WORDS_RANGE = (200, 50_000)

    def set_chapter_target_words(self, chapter_id: str, target_words: int | None) -> None:
        """设定本章目标字数；传 None 表示回到「跟随作品默认」（迁移 027）。

        **不推进 `chapters.updated_at`。** 那一列是正文乐观锁的基线，编辑器只在
        自己保存正文时更新它手里的 base。改标题曾经推进它却不更新 base，结果
        下一次保存永久 409、横幅还谎称「被别处更新」。目标字数与正文无关，
        没有理由让它参与正文的冲突判定。
        """
        low, high = self.CHAPTER_TARGET_WORDS_RANGE
        if target_words is not None and not (low <= target_words <= high):
            raise CanonWriteError(
                f"本章目标字数应在 {low} 到 {high} 之间，收到 {target_words}。"
                "不想单独设定时选「跟随作品默认」。"
            )
        with self._db.transaction():
            if self._db.query_one(
                "SELECT 1 FROM chapters WHERE chapter_id = ?", (chapter_id,)
            ) is None:
                raise CanonWriteError(f"章节 {chapter_id} 不存在。")
            if target_words is None:
                self._db.execute(
                    "DELETE FROM chapter_word_targets WHERE chapter_id = ?", (chapter_id,)
                )
            else:
                self._db.execute(
                    """
                    INSERT INTO chapter_word_targets (chapter_id, target_words, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(chapter_id) DO UPDATE SET
                        target_words = excluded.target_words,
                        updated_at = excluded.updated_at
                    """,
                    (chapter_id, int(target_words), utcnow_iso()),
                )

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
    # 章节回收站（K-3，迁移 018）
    #
    # ## 为什么软删除只收未提交章节
    #
    # 已提交 = Canon。软删一个已提交章节意味着 `fact_assertions` 里那一章提取出
    # 的事实**仍然在 Canon 里**，而用户以为那一章已经删了——后续生成会引用「已
    # 删除章节」的事实，且这种矛盾不报错，只会在几十章之后表现为「设定莫名其妙
    # 变了」。
    #
    # 已提交章节保持 `delete_chapter(force=True)` 那条真删路径：它会连带删掉
    # 本章产生的事实与审计记录，是一致的（代价是不可撤销，所以要显式确认）。
    #
    # 这条约束是跨表的，CHECK 管不了，所以在这里强制，并由测试守住。
    #
    # ## FTS5 由这里显式维护
    #
    # 软删只往 `chapter_lifecycle` 插一行，`chapters` 表**没有任何变化**，
    # 所以挂在 chapters 上的三个 FTS 触发器一个都不会触发。不显式删索引的话，
    # 已删除章节的正文仍然能被全文检索命中——而检索结果会进生成上下文。
    #
    # 反过来也要成立：恢复时必须重插，否则恢复回来的章节从此搜不到，
    # 而这件事用户不会立刻发现。
    # ========================================================================

    def soft_delete_chapter(self, chapter_id: str, *, reason: str | None = None) -> None:
        """把章节移进回收站（K-3）。

        只收未提交章节，理由见上面那段分节注释。
        """
        with self._db.transaction():
            row = self._db.query_one(
                "SELECT rowid, chapter_number, status, title, content FROM chapters "
                "WHERE chapter_id = ?",
                (chapter_id,),
            )
            if row is None:
                raise CanonWriteError(f"章节 {chapter_id} 不存在。")

            if row["status"] == "committed":
                raise CanonWriteError(
                    f"第 {row['chapter_number']} 章已提交，不能放进回收站。"
                    "它的正文是 Canon，本章提取的事实仍在生效——"
                    "放进回收站会让后续生成引用一个你以为已删除的章节。"
                    "要彻底删除请用强制删除，那会一并删掉本章产生的事实。"
                )

            existing = self._db.query_scalar(
                "SELECT 1 FROM chapter_lifecycle WHERE chapter_id = ?", (chapter_id,)
            )
            if existing is not None:
                raise CanonWriteError(
                    f"第 {row['chapter_number']} 章已经在回收站里了。"
                )

            self._db.execute(
                "INSERT INTO chapter_lifecycle "
                "(chapter_id, lifecycle, reason, changed_by, changed_at) "
                "VALUES (?, 'deleted', ?, 'user', ?)",
                (chapter_id, reason, utcnow_iso()),
            )
            # 从全文索引里摘掉。触发器不会替我们做这件事，见上面的说明。
            self._db.execute(
                "INSERT INTO chapters_fts(chapters_fts, rowid, title, content) "
                "VALUES ('delete', ?, ?, ?)",
                (row["rowid"], row["title"], row["content"]),
            )

        logger.info(
            "章节 %s（第 %s 章）已放进回收站。", chapter_id, row["chapter_number"]
        )

    def restore_chapter(self, chapter_id: str) -> None:
        """从回收站恢复章节。"""
        with self._db.transaction():
            row = self._db.query_one(
                "SELECT c.rowid, c.chapter_number, c.title, c.content, l.chapter_id "
                "FROM chapters AS c "
                "LEFT JOIN chapter_lifecycle AS l ON l.chapter_id = c.chapter_id "
                "WHERE c.chapter_id = ?",
                (chapter_id,),
            )
            if row is None:
                raise CanonWriteError(f"章节 {chapter_id} 不存在。")
            if row["chapter_id"] is None:
                raise CanonWriteError(
                    f"第 {row['chapter_number']} 章不在回收站里，无需恢复。"
                )

            self._db.execute(
                "DELETE FROM chapter_lifecycle WHERE chapter_id = ?", (chapter_id,)
            )
            # 重插全文索引。不重插的话恢复回来的章节从此搜不到，
            # 而这件事用户不会立刻发现。
            self._db.execute(
                "INSERT INTO chapters_fts(rowid, title, content) VALUES (?, ?, ?)",
                (row["rowid"], row["title"], row["content"]),
            )

        logger.info(
            "章节 %s（第 %s 章）已从回收站恢复。", chapter_id, row["chapter_number"]
        )

    def list_deleted_chapters(self, project_id: str) -> list[dict[str, Any]]:
        """回收站列表。按删除时间倒序——最近删的最可能是误删。"""
        return [
            dict(row)
            for row in self._db.query_all(
                """
                SELECT c.chapter_id, c.volume_id, c.chapter_number, c.title,
                       c.word_count, c.status, l.reason, l.changed_at
                FROM chapter_lifecycle AS l
                JOIN chapters AS c ON c.chapter_id = l.chapter_id
                WHERE c.project_id = ?
                ORDER BY l.changed_at DESC
                """,
                (project_id,),
            )
        ]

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

            # 停用的条目不进索引，所以新建时就停用的没什么可排 —— 索引里还
            # 没有它，排 delete 只是一次空转。
            if enabled:
                self._enqueue_lorebook_vector_op(project_id, entry_id, "upsert", now)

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
                "SELECT entry_id, project_id FROM lorebook_entries WHERE entry_id = ?",
                (entry_id,),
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

            # 改了标题或正文，索引里那份就过时了。这里不判「哪些字段变了才排队」：
            # 判据要跟着字段增删走，漏一个就是索引静默陈旧；而队列本身对同一
            # 来源的未消费意图只保留最后一次（见 enqueue_vector_op），
            # 多排一次的代价只是重算一次向量。
            #
            # 读回 enabled 而不是用入参：入参 None 表示「不改」，而这里要的是
            # 改完之后的值。停用一条已索引的条目必须排 delete —— 留在索引里
            # 就是绕过了用户的停用动作。判据与 `rebuild_project_index` 的
            # `enabled = 1` 必须一致，否则重建会与增量互相覆盖。
            after = self._db.query_one(
                "SELECT enabled FROM lorebook_entries WHERE entry_id = ?", (entry_id,)
            )
            still_enabled = after is not None and bool(after["enabled"])
            self._enqueue_lorebook_vector_op(
                str(row["project_id"]),
                entry_id,
                "upsert" if still_enabled else "delete",
                utcnow_iso(),
            )

    def delete_lorebook_entry(self, entry_id: str) -> None:
        """删除 Lorebook 条目。

        **硬删除**，与 Story Bible 资产的软删除不同。理由：Lorebook 是注入
        规则，没有下游外键引用它（`truth_events` 与 `fact_assertions` 挂的是
        `bible_assets`），也没有变更历史表要保护。删掉一条注入规则不会
        连带丢失任何事实。

        用户若只想临时停用，应该用 `enabled=false` 而不是删除。
        """
        with self._db.transaction():
            # 先取 project_id 再删：删完就查不到它属于哪个项目了，而排队要用。
            row = self._db.query_one(
                "SELECT project_id FROM lorebook_entries WHERE entry_id = ?", (entry_id,)
            )
            affected = self._db.execute(
                "DELETE FROM lorebook_entries WHERE entry_id = ?", (entry_id,)
            )
            if affected and row is not None:
                self._enqueue_lorebook_vector_op(
                    str(row["project_id"]), entry_id, "delete", utcnow_iso()
                )
        if affected == 0:
            raise CanonWriteError(f"Lorebook 条目 {entry_id} 不存在。")

    def _enqueue_lorebook_vector_op(
        self, project_id: str, entry_id: str, operation: str, now: str
    ) -> None:
        """把一条 Lorebook 变更排进向量索引队列。必须在事务内调用。

        ## 为什么原先没有这一步

        `PostcommitService._vector_source_text()` 早就认识 `source_type ==
        "lorebook"`（读 title + content），但**全仓库没有任何一处产出这种
        队列项** —— 消费者写好了、测过了，生产者根本不存在。于是用户把
        embedding 模型绑上、界面显示「已绑定」，设定库那半边一个向量都不会
        产生，而检索不到只会表现为「AI 好像不知道我写过这条设定」。

        这正是 `services/embedding_provider.py` 文件头点名禁止的那种静默失败，
        只是漏在了另一半：那边接通了知识库，这边的设定库没接。

        走 `PostcommitStore` 而不是在这里拼 SQL，与章节提交同一个理由
        （见 `commit_chapter` 里那段）：去重规则只有一份实现，且本模块不该
        出现针对 `vector_outbox` 的读写 —— 架构守卫钉着。
        """
        PostcommitStore(self._db).enqueue_vector_op(
            project_id=project_id,
            source_type="lorebook",
            source_id=entry_id,
            operation=operation,
            now=now,
        )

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

    # ================================================================
    # AI Studio 对话（迁移 006）
    #
    # 规格依据：第 4 章（两个模式历史独立、状态独立、权限独立、可切换、
    # 可分别清空）、4.3 节（10 类可触发操作需用户确认）、26.4 节。
    #
    # 为什么对话的写入也走 State Manager：这些表本身不是 Canon，但
    # `chat_action_requests` 是通往 Canon 的唯一入口 —— 确认闸门若能被
    # 别处直接写，规格 4.4「不绕过 State Manager」就没有落点。写入口只有
    # 一个，才谈得上审计。
    #
    # 本节所有方法**只用显式 INSERT 与显式 UPDATE，绝不用 REPLACE**。
    # REPLACE 的语义是 DELETE + INSERT：BEFORE UPDATE 触发器看不到旧行，
    # 一条已 executed 的单据会被静默重置成 pending，确认时间与执行结果
    # 一起变 NULL，审计记录凭空消失。数据库堵不住这个（迁移 006 的注释
    # 已说明原因），因此它是本模块的纪律，并由架构守卫测试扫源码钉住。
    # ================================================================

    def create_chat_session(
        self,
        *,
        project_id: str,
        mode: Literal["chat", "create"],
        title: str | None = None,
    ) -> str:
        """新建会话（规格 26.4 `POST /api/chat/sessions`）。返回 session_id。

        `mode` 写入后不可变更 —— 迁移 006 的 `chat_sessions_mode_guard`
        会拒绝任何改动。切换模式是新建一个会话，不是改这一行
        （规格第 4 章：两个模式历史独立）。
        """
        session_id = new_id()
        now = utcnow_iso()
        with self._db.transaction():
            self._db.execute(
                """
                INSERT INTO chat_sessions
                    (session_id, project_id, mode, title, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (session_id, project_id, mode, title, now, now),
            )
        logger.info("新建对话会话 %s（项目 %s，模式 %s）", session_id, project_id, mode)
        return session_id

    #: 会话标题的字符上限。够看清是哪一段对话，又不至于把侧栏撑开。
    _SESSION_TITLE_MAX = 24

    def name_session_from_first_message(self, session_id: str, first_message: str) -> str | None:
        """用第一句话给会话起名，返回最终标题（没改动则返回 None）。

        ## 为什么需要它

        `chat_sessions.title` 这一列从迁移 006 就在，但没有任何地方写过它，
        前端那一行也写死了「会话」两个字——于是会话列表里每一行长得一模一样，
        只有时间戳不同。用户有三段对话时已经分不清哪段在说什么。

        ## 只在标题还空着时写

        写之前先判空：以后用户若能自己改名，这里不该把他起的名字冲掉。
        同理，这个方法**只在一个会话的第一条用户消息**上调用有意义；
        重复调用是安全的（第二次会看到标题已有而跳过）。

        取整句的前若干字，不做摘要：摘要要多花一次模型调用与一次等待，
        而「第一句话的前一截」在对话列表这个场景里已经足够辨认。
        用户想要更准的名字，改名比等摘要快。
        """
        cleaned = " ".join(first_message.split()).strip()
        if not cleaned:
            return None
        title = cleaned[: self._SESSION_TITLE_MAX]
        if len(cleaned) > self._SESSION_TITLE_MAX:
            title += "…"
        now = utcnow_iso()
        with self._db.transaction():
            current = self._db.query_one(
                "SELECT title FROM chat_sessions WHERE session_id = ?", (session_id,)
            )
            if current is None:
                return None
            existing = (current["title"] or "").strip()
            if existing:
                return None
            self._db.execute(
                "UPDATE chat_sessions SET title = ?, updated_at = ? WHERE session_id = ?",
                (title, now, session_id),
            )
        return title

    def append_chat_message(
        self,
        *,
        session_id: str,
        role: Literal["user", "assistant", "system"],
        content: str,
        intent: str | None = None,
        intent_confidence: float | None = None,
        clarifying_question: str | None = None,
        packet_id: str | None = None,
        run_id: str | None = None,
        job_id: str | None = None,
        cards: list[dict[str, Any]] | None = None,
    ) -> str:
        """追加一条消息，可同时挂操作卡。返回 message_id。

        `seq` 在事务内用 `MAX(seq)+1` 算出，与插入同一事务 ——
        `chat_messages` 上有 `UNIQUE (session_id, seq)`，并发下最坏是
        一方拿到约束冲突并回滚，不会出现两条消息共用一个序号
        （序号错了整段对话的顺序就读不出来）。

        `cards` 每项含 `card_type`、`title`，可选 `payload`、
        `requires_confirmation`。卡片与消息同事务写入：一条 assistant 消息
        与它的操作卡是一个整体，只落一半会让 UI 显示出没有按钮的建议。

        ## 会确认操作的卡同时配一张待确认单据

        `CARD_TO_ACTION` 里映射到某个动作的卡（15 张里的 12 张），在这里同步
        建一条 `chat_action_requests`（status=pending），并把 `request_id`
        **写回传入的 card 字典**，好让调用方原样返回给前端。

        为什么必须在这里、必须同事务：前端拿 `card.request_id` 决定审批钮能不能
        点，拿不到就是一个点了没反应的死钮。而这条链路原先整个缺失——
        `chat_action_cards` 表没有 `request_id` 列（迁移 006，到 018 也没谁加），
        生产代码里没有一处调用 `create_action_request`，于是**所有**卡片的审批钮
        都是死的。分两步写（先落卡、再建单据）会在中间失败时留下同样的死钮，
        那正是要修掉的状态。

        单据的 `summary` 取卡片 `title`：确认界面上要回答「你正在批准什么」
        （规格 23.1），卡片标题本就是为此写的。

        需要 `project_id` 而入参只有 `session_id`，所以在事务内回查一次会话。
        """
        message_id = new_id()
        now = utcnow_iso()

        with self._db.transaction():
            next_seq = self._db.query_scalar(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM chat_messages WHERE session_id = ?",
                (session_id,),
            )
            self._db.execute(
                """
                INSERT INTO chat_messages
                    (message_id, session_id, seq, role, content, intent,
                     intent_confidence, clarifying_question,
                     packet_id, run_id, job_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (message_id, session_id, next_seq, role, content, intent,
                 intent_confidence, clarifying_question,
                 packet_id, run_id, job_id, now),
            )

            #: 建单据要 project_id。只有挂了卡才查，纯文本消息不付这次代价。
            project_id: str | None = None
            if cards:
                project_id = self._db.query_scalar(
                    "SELECT project_id FROM chat_sessions WHERE session_id = ?",
                    (session_id,),
                )

            for position, card in enumerate(cards or []):
                card_id = card.get("card_id") or new_id()
                self._db.execute(
                    """
                    INSERT INTO chat_action_cards
                        (card_id, message_id, card_type, position, title,
                         payload, requires_confirmation, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        card_id,
                        message_id,
                        card["card_type"],
                        position,
                        card["title"],
                        json.dumps(card.get("payload") or {}, ensure_ascii=False),
                        1 if card.get("requires_confirmation") else 0,
                        now,
                    ),
                )

                action_type = self._action_for_card_type(card["card_type"])
                if action_type is None or project_id is None:
                    continue
                #: 写回 card 字典，供调用方原样返回前端。用 setdefault：
                #: 调用方已经自带 request_id 的话（重放、测试夹具）不覆盖。
                card.setdefault(
                    "request_id",
                    self.create_action_request(
                        project_id=project_id,
                        action_type=action_type,
                        summary=card["title"],
                        payload=card.get("payload") or {},
                        session_id=session_id,
                        card_id=card_id,
                    ),
                )

            # 会话的活跃时间跟着消息走，列表页按它排序。
            self._db.execute(
                "UPDATE chat_sessions SET updated_at = ?, last_message_at = ? WHERE session_id = ?",
                (now, now, session_id),
            )

        return message_id

    @staticmethod
    def _action_for_card_type(raw_card_type: str) -> str | None:
        """这个 card_type 该配哪种待确认操作。不认识就返回 None。

        入参是字符串而不是 `CardType`：`append_chat_message` 的 `cards` 是
        裸字典（调用方从 Agent 输出拼出来的），值可能是任何东西。

        **不认识的值刻意不抛异常。** 卡片本身已经落库了，为一个认不出的
        card_type 让整条消息回滚，代价是用户丢掉一整轮回复，而他能看到的
        只是「发送失败」。这里退化成「这张卡没有审批钮」——前端已会把钮
        置灰并说明原因（`ProposalCard` 的 `actionlessReason`），是可见的降级
        而不是静默失败。真正的取值合法性由 `chat_action_cards.card_type` 的
        CHECK 约束与契约测试守住。
        """
        try:
            action = CARD_TO_ACTION[CardType(raw_card_type)]
        except (ValueError, KeyError):
            logger.warning(
                "认不出的操作卡类型 %s：这张卡不会有待确认单据，审批钮将置灰。",
                raw_card_type,
            )
            return None
        return action.value if action is not None else None

    def clear_chat_history(
        self, *, project_id: str, mode: Literal["chat", "create"]
    ) -> int:
        """清空**某一个模式**的对话历史。返回删除的消息条数。

        规格第 4 章要求两个模式「可分别清空」，所以按 (project_id, mode)
        过滤 —— 清对话模式时创作模式一行不动，这一点由测试钉住。

        会话行保留并记下 `cleared_at`：用户应当看到「这里曾经有过对话、
        于何时被清空」，而不是凭空少了东西。操作卡随消息级联删除。

        **已提出的操作请求不在清空范围内。** 它们是审计记录，
        对应库里真实存在的资产（某条 Candidate 提案当初是谁批准的）。
        `chat_action_requests.session_id` 用的是 ON DELETE SET NULL，
        本方法连会话都不删，因此单据完整保留。
        """
        now = utcnow_iso()
        with self._db.transaction():
            removed = self._db.execute(
                """
                DELETE FROM chat_messages
                WHERE session_id IN (
                    SELECT session_id FROM chat_sessions
                    WHERE project_id = ? AND mode = ?
                )
                """,
                (project_id, mode),
            )
            self._db.execute(
                """
                UPDATE chat_sessions SET cleared_at = ?, updated_at = ?, last_message_at = NULL
                WHERE project_id = ? AND mode = ?
                """,
                (now, now, project_id, mode),
            )
        logger.info(
            "已清空项目 %s 的 %s 模式历史，删除 %s 条消息", project_id, mode, removed
        )
        return removed

    def delete_chat_session(self, session_id: str) -> None:
        """删除会话（规格 26.4 `DELETE /api/chat/sessions/{id}`）。

        消息与操作卡级联删除；操作请求的 `session_id` 置 NULL 后仍在，
        因为它们是审计记录（见迁移 006 的说明）。
        """
        with self._db.transaction():
            affected = self._db.execute(
                "DELETE FROM chat_sessions WHERE session_id = ?", (session_id,)
            )
        if affected == 0:
            raise CanonWriteError(f"会话 {session_id} 不存在，无法删除。")
        logger.info("已删除对话会话 %s", session_id)

    def create_action_request(
        self,
        *,
        project_id: str,
        action_type: str,
        summary: str,
        payload: dict[str, Any] | None = None,
        session_id: str | None = None,
        card_id: str | None = None,
    ) -> str:
        """提出一条待确认的操作请求。返回 request_id。

        **只能建成 pending。** 状态参数刻意不暴露：允许调用方指定初始状态，
        就等于允许「直接建一条 executed」——那正是规格 4.4 要禁的绕过确认。
        迁移 006 的 `chat_action_requests_insert_guard` 会拒绝任何非
        pending 的插入，这里连表达它的入口都不给。

        `summary` 是确认界面上给用户看的那句话，必须说清「你正在批准什么」
        （规格 23.1：面向用户的信息必须是中文且说明发生了什么）。
        """
        if not summary.strip():
            raise CanonWriteError(
                "操作请求必须带一句中文说明，否则用户在确认界面上看不出自己在批准什么。"
            )

        request_id = new_id()
        with self._db.transaction():
            self._db.execute(
                """
                INSERT INTO chat_action_requests
                    (request_id, project_id, session_id, card_id, action_type,
                     status, payload, summary, created_at)
                VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)
                """,
                (request_id, project_id, session_id, card_id, action_type,
                 json.dumps(payload or {}, ensure_ascii=False), summary,
                 utcnow_iso()),
            )
        logger.info(
            "已提出操作请求 %s（%s），等待用户确认", request_id, action_type
        )
        return request_id

    def update_pending_chat_action(self, request_id: str, *, payload: dict[str, Any]) -> None:
        """编辑未批准提案时同步卡片与执行单据，避免卡面与实际批准内容不一致。"""
        with self._db.transaction():
            row = self._db.query_one(
                "SELECT status, card_id FROM chat_action_requests WHERE request_id = ?", (request_id,),
            )
            if row is None or row["status"] != "pending":
                raise CanonWriteError("这条提案已被处理，不能修改已批准内容。请刷新后查看最新状态。")
            encoded = json.dumps(payload, ensure_ascii=False)
            self._db.execute(
                "UPDATE chat_action_requests SET payload = ? WHERE request_id = ?", (encoded, request_id),
            )
            if row["card_id"] is not None:
                self._db.execute(
                    "UPDATE chat_action_cards SET payload = ? WHERE card_id = ?", (encoded, row["card_id"]),
                )

    def confirm_action_request(self, request_id: str, *, confirmed_by: ConfirmedBy = "user") -> None:
        """用户确认一条操作请求：pending -> confirmed。

        `confirmed_by` 与 Canon 写入用同一套取值，刻意不含 'agent'：
        Agent 无法表达「我自己批准了」。当前只用于日志归因——
        单据的执行者身份由后续执行阶段落在 `result_note` 里。
        """
        self._transition_action_request(
            request_id, target="confirmed", column="confirmed_at",
            expected="pending", actor=confirmed_by,
        )

    def reject_action_request(self, request_id: str, *, reason: str) -> None:
        """用户拒绝一条操作请求。pending 或 confirmed 都可拒绝。

        不走 `_transition_action_request`：那个函数只支持单一 `expected`
        状态，而拒绝有两个合法来源。硬套会让签名变复杂，因此这里自己
        判一次前置状态。

        判这一次的目的和别处一样，是错误文案的口径：触发器拦得住非法流转，
        但它的报错是给开发者看的（「非法的操作请求状态流转：executed ->
        rejected」）。规格 23.1 要求面向用户的错误说明发生了什么、
        可以怎么做。
        """
        if not reason.strip():
            raise CanonWriteError("拒绝操作请求必须给出原因，便于日后回溯当时否掉了什么。")
        with self._db.transaction():
            current = self._require_action_request(request_id)
            if current["status"] not in ("pending", "confirmed"):
                raise CanonWriteError(
                    f"这条请求已被处理过（当前状态「{current['status']}」），无需再拒绝。"
                    "如需撤销已执行的结果，请到对应的设定或章节里单独处理。"
                )
            self._db.execute(
                """
                UPDATE chat_action_requests
                SET status = 'rejected', rejected_at = ?, reject_reason = ?
                WHERE request_id = ?
                """,
                (utcnow_iso(), reason, request_id),
            )
        logger.info("操作请求 %s 已被用户拒绝：%s", request_id, reason)

    def mark_action_request_executed(
        self, request_id: str, *, result_ref: str | None = None, result_note: str | None = None
    ) -> None:
        """标记执行完毕：confirmed -> executed。

        未经 confirmed 的单据走到这里会被数据库触发器拒绝，
        本方法不重复判断状态——那样只是把同一条规则写两遍，
        且两份实现迟早会不一致。让触发器做唯一裁判。
        """
        with self._db.transaction():
            self._require_action_request(request_id)
            self._db.execute(
                """
                UPDATE chat_action_requests
                SET status = 'executed', executed_at = ?, result_ref = ?, result_note = ?
                WHERE request_id = ?
                """,
                (utcnow_iso(), result_ref, result_note, request_id),
            )
        logger.info("操作请求 %s 已执行完毕（结果 %s）", request_id, result_ref or "-")

    def record_action_request_failure(
        self, request_id: str, *, result_note: str
    ) -> None:
        """记下这次执行失败，**但保持 confirmed，不转 executed**。

        ## 为什么失败不能标成 executed

        `executed` 是终态：迁移 006 的白名单里没有任何一条从它出去的边。
        把失败标成 executed，等于「这件事永远做不了了」——用户看到的是
        「审批钮点了报错，再点变成『已执行过』」，而那件事其实一次都没做成。

        失败的成因大多是**可修复的当下状态**：这一章还没有正文、必需槽位没绑
        模型、上游超时。修好之后原来那次批准仍然有效，应该能直接重试。所以
        状态留在 confirmed，只把原因写进 `result_note`。

        同值自更新是触发器明确放行的（迁移 006 第 323 行），`result_note`
        也不在冻结列里，因此这条更新合法。
        """
        with self._db.transaction():
            row = self._require_action_request(request_id)
            if row["status"] != "confirmed":
                #: 只在 confirmed 上记失败。别的状态走到这里说明调用方搞错了
                #: 阶段，静默改 result_note 会掩盖那个 bug。
                raise CanonWriteError(
                    f"操作请求 {request_id} 当前状态「{row['status']}」，"
                    "不是待执行状态，无法记录执行失败。"
                )
            self._db.execute(
                "UPDATE chat_action_requests SET result_note = ? WHERE request_id = ?",
                (result_note, request_id),
            )
        logger.warning("操作请求 %s 执行失败，保持待执行以便重试：%s", request_id, result_note)

    # ---------- 对话内部辅助 ----------

    def _require_action_request(self, request_id: str) -> dict[str, Any]:
        """取出单据，不存在就报中文错误。"""
        row = self._db.query_one(
            "SELECT request_id, status, action_type FROM chat_action_requests WHERE request_id = ?",
            (request_id,),
        )
        if row is None:
            raise CanonWriteError(f"操作请求 {request_id} 不存在。")
        return dict(row)

    def _transition_action_request(
        self, request_id: str, *, target: str, column: str, expected: str, actor: str
    ) -> None:
        """状态流转的公共实现。

        合法性由迁移 006 的触发器裁定；这里先查一次当前状态，
        目的只是把错误信息写得能看懂——触发器的报错文案面向开发者，
        而这一层要告诉用户「这条请求已经被处理过了」。
        """
        with self._db.transaction():
            current = self._require_action_request(request_id)
            if current["status"] != expected:
                raise CanonWriteError(
                    f"操作请求当前状态是「{current['status']}」，"
                    f"无法{'确认' if target == 'confirmed' else target}。"
                    f"只有「{expected}」状态的请求可以执行此动作。"
                )
            self._db.execute(
                f"UPDATE chat_action_requests SET status = ?, {column} = ? WHERE request_id = ?",
                (target, utcnow_iso(), request_id),
            )
        logger.info("操作请求 %s 状态变为 %s（来源 %s）", request_id, target, actor)
