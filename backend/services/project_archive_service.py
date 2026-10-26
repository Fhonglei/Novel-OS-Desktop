"""安全、版本化的本地项目归档服务。

这个模块只负责归档读取、校验和协调；所有导入写入最终只能交给
``StateManager.import_project_archive``。归档不包含密钥、启动令牌、日志、
全局模型配置、FTS 索引或运行中的工作流状态。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tempfile
import zipfile
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from database.connection import Database
from database.state_manager import StateManager, new_id
from schemas.bible import validate_payload
from schemas.project_archive import (
    ARCHIVE_FORMAT,
    ARCHIVE_FORMAT_VERSION,
    ArchiveFile,
    ArchiveManifest,
    ArchivePreviewChangedError,
    ArchiveSecurityError,
    ArchiveValidationError,
    ProjectArchiveBundle,
    ProjectExportResult,
    ProjectImportResult,
)

# 这是可移植项目的闭包，而不是整个 application database。活动运行态、检查点、
# Agent 运行原始记录、ContextPacket、队列和 FTS 均不输出；jobs 仅保留终态历史，
# 使 findings/revision/memory 的项目审计关系仍可安全重映射。
TABLE_ORDER: tuple[str, ...] = (
    "projects",
    "volumes",
    "chapters",
    # 回收站（迁移 018）。必须导出：不导的话还原之后被删的章节会**全部复活**
    # ——因为「没有 lifecycle 行」就等于「没删过」。
    # 排在 chapters 之后：它的外键指向 chapters。
    "chapter_lifecycle",
    "chapter_summary_evidence",
    "chapter_versions",
    # 章节目标清单（迁移 014）。是用户写下的计划，属于可移植事实。
    "chapter_goal_items",
    # 章节级目标字数（迁移 027）。同样是用户对这一章的计划；不导的话还原后
    # 每章都退回作品默认，写手按错的篇幅写、详情页按错的数字判。
    "chapter_word_targets",
    "bible_assets",
    "asset_tags",
    "bible_asset_history",
    "bible_asset_lifecycle",
    "lorebook_entries",
    "lorebook_tags",
    "narrative_lines",
    "narrative_line_links",
    "outlines",
    "outline_narrative_line_links",
    "outline_patch_proposals",
    "outline_asset_projections",
    "truth_events",
    "truth_event_causes",
    "fact_assertions",
    "fact_assertion_sources",
    "fact_conflicts",
    "fact_review_rounds", "fact_review_events", "fact_review_conflicts",
    "chapter_metrics",
    "jobs",
    # 「用户已经把这条从待办里划掉了」（迁移 023）。必须紧跟 jobs 之后：
    # 它有指向 jobs 的外键，导入按这个顺序逐表插入。
    #
    # 为什么要导出而不是排除：它记的是这段历史的一部分。导出终态 job 却丢掉这个
    # 标记，换台机器导入后那些早就看过的失败会重新爬回首页待办，用户得再划一遍。
    "job_dismissals",
    "findings",
    "finding_supersessions",
    "finding_review_rounds",
    "finding_review_provenance",
    "finding_review_members",
    "memory_patches",
    "revision_patches",
    "canon_change_decisions",
    "chat_sessions",
    "chat_messages",
    "chat_action_cards",
    "chat_action_requests",
    # 知识库文档（迁移 016）。自带 extracted_text，所以是自洽的可移植数据：
    # 换台机器之后原始文件不在了，检索仍然能用。
    "knowledge_documents",
    "chapter_references",
    # 命名知识库（迁移 021）。必须导出：用户自建库的名字与说明只存在这里，
    # 而 `knowledge_documents.category` 指向的是它的 library_id。不导的话
    # 导入端只能懒补出五个内置库，用户那些自建库下的资料会全部变成
    # 「名字就是一串随机 id」的孤儿分组。
    #
    # `library_id` 刻意**不在** `relation_columns` 里，所以导入时不重写它——
    # 重写了就与文档上那一列对不上了。而 `project_id` 在里面，
    # 所以库行会跟着落到新项目下。
    "knowledge_libraries",
)

# 旧归档没有失效元数据；按空旁表读取，仍逐字验证原 manifest 和摘要。
OPTIONAL_ARCHIVE_TABLES = {
    "chapter_references",
    "chapter_summary_evidence",
    "fact_review_rounds", "fact_review_events", "fact_review_conflicts",
    "finding_supersessions", "finding_review_rounds", "finding_review_provenance", "finding_review_members",
}

EXCLUDED_ENTITIES: dict[str, str] = {
    "chat_candidate_batch_items": "本机逐项批准与重试凭据，项目导入不得继续执行。",
    "chat_action_receipts": "本机审批执行凭据，项目导入不得重放。",
    "workspace_assistant_tasks": "本机助手任务与预算，项目导入不得创建可执行任务。",
    "workspace_assistant_actions": "本机操作执行凭据，项目导入不得重放。",
    "workspace_assistant_revisions": "本机运行任务修订历史，不属于可移植小说事实。",
    "workspace_assistant_steps": "本机助手任务与步骤的关联，项目导入不得重放。",
    "workspace_assistant_dependencies": "本机子任务启动意图，项目导入不得重放。",
    "workspace_assistant_child_calls": "本机父子任务累计预算凭据，不可移植。",
    "workspace_assistant_command_claims": "本机界面命令派发凭据，项目导入不得重放。",
    "workspace_assistant_operation_receipts": "本机业务执行回执，项目导入不得重放。",
    "workspace_agent_steps": "本机助手执行审计，含工作台级操作和旧对象 ID；作品导入不得重放这些操作，全库备份仍保留。",
    "workspace_agent_attachments": "本机会话上传暂存文件的引用，不属于作品内容；正式导入的知识库资料由 knowledge_documents 导出。",
    "project_visibility": "作品隐藏状态是工作台偏好；导入的新作品默认显示，全库还原点保留该偏好。",
    "knowledge_index_routes": "索引身份属于本机派生状态，导入后重建",
    "knowledge_vector_cleanup": "旧向量清理队列属于本机索引，不随项目迁移",
    "api_keys": "密钥只保存在本机 secrets/，不得进入项目归档",
    "model_providers": "全局模型配置和凭据引用不属于项目数据",
    "model_configs": "全局模型配置不属于项目数据",
    # 迁移 013 引入这两张表时漏了表态，由 test_project_archive.py 的
    # 表集合守卫抓出来。它们分别挂在 model_configs 与 model_providers 上，
    # 与主表同属全局配置。
    "model_config_identity": "模型 wire ID 与来源属于全局模型配置，不属于项目数据",
    "model_request_options": "模型的额外请求参数属于全局模型配置，不属于项目数据",
    "model_response_options": "模型响应格式与传输选择属于全局模型配置，不属于项目数据",
    "provider_model_listings": "上游模型列表缓存属于本机运行态，可重新拉取",
    "capability_bindings": "全局能力槽位字典由迁移提供，不属于项目数据",
    "capability_fallbacks": "备用候选属于全局模型配置，不属于项目数据",
    "agents": "全局 Agent 注册表由迁移提供，不属于项目数据",
    "agent_model_bindings": "全局 Agent-模型绑定由本机配置提供，不属于项目数据",
    "agent_run_overrides": "运行期模型覆盖不属于项目事实",
    "model_test_results": "模型连通性测试结果属于本机运行态",
    "agent_runs": "运行记录可能含模型/输出元数据，属于运行审计而非可移植事实",
    "workflow_checkpoints": "运行中的检查点不可安全跨实例恢复",
    "workflow_checkpoint_writes": "运行中的检查点写入不可安全跨实例恢复",
    "context_packets": "ContextPacket 是可重建的运行快照",
    "context_packet_sections": "ContextPacket 是可重建的运行快照",
    "context_packet_cache": "ContextPacket 缓存可重建",
    "postcommit_tasks": "提交后运行队列不可导入，目标实例应按事实重建",
    "postcommit_task_audits": "依赖运行队列的终态审计本轮不跨实例携带，避免伪造重跑关系",
    "vector_outbox": "向量派生索引队列可从 SQLite 事实源重建",
    # 迁移 016：切块是派生数据。偏移量只对本机那份 extracted_text 成立，
    # index_status 描述的是本机 Chroma 的状态——带到别的机器上那里一个向量
    # 都还没有，却显示 indexed，比不带更糟。导入后重新切分即可。
    "knowledge_chunks": "知识库切块与索引状态是派生数据，导入后按文档重新切分",
    # 迁移 020：批量导入设定的过程记录。**产物不受影响**——抽出的设定在
    # `bible_assets`，出处那句话在 `bible_asset_history`，两张表都在导出清单里。
    #
    # 决定性的理由是 `created_asset_ids`：它是 TEXT 列里的一个 JSON 数组，
    # 而导入端的 ID 重写只认 `relation_columns` 里的**列名**，够不到 JSON
    # 内部。导过去那一列会指向一批在目标实例里不存在的 asset_id，比不导更糟。
    #
    # 另一层理由是 `source_text`：一份最长 40 万字符的文档原文，每导出一次
    # 项目就重复带一份，而用户本机就有那个文件。
    "setting_import_sessions": (
        "设定导入的过程记录，含源文档原文；抽出的设定与出处已随 "
        "bible_assets、bible_asset_history 导出"
    ),
    "setting_import_chunks": (
        "切块状态是过程记录，且 created_asset_ids 是 JSON 内的 ID，"
        "导入端的 ID 重写够不到，带过去会指向不存在的资产"
    ),
    # 迁移 022：每个库绑哪个 embedding 模型。
    #
    # 决定性的理由是外键：`model_config_id` 指向 `model_configs`，而那张表
    # 就在这份清单里（全局模型配置不属于项目数据）。连接上 `PRAGMA
    # foreign_keys=ON` 是开着的，所以把绑定导过去、目标实例又没有那份配置时，
    # 导入会直接以外键失败告终——为一个可选功能让整次导入失败。
    #
    # 代价说清楚：同机备份还原之后，各库会回到「跟随全局」，用户得重新选一次。
    # 这是可接受的，因为向量本来也不随归档走（`knowledge_chunks` 同样排除），
    # 导入端无论如何都要重建一次索引；而且状态是**如实显示**的——左栏那个
    # 下拉会显示「跟随全局」，不会假装还绑着。反过来（带上一个目标实例查不到
    # 的 config id）才是真的坏：那种库的文档一条都进不了索引，界面上却看不出。
    "knowledge_library_embeddings": (
        "每个库的 embedding 绑定指向全局 model_configs，而后者不随项目归档；"
        "带过去会外键失败，导入后各库回到跟随全局并重建索引"
    ),
    "chapters_fts": "FTS 是可重建派生索引",
    "chat_action_status": "全局静态字典，由迁移 006 提供，不属于项目归档闭包",
    "chat_action_operation": "全局静态字典，由迁移 006 提供，不属于项目归档闭包",
    "schema_migrations": "数据库迁移元数据由目标实例维护，不属于项目数据",
    "secrets": "DPAPI/本地密钥文件不得进入项目归档",
    "launch_token": "启动令牌只存在进程内存，不得进入项目归档",
    "logs": "日志文件不是项目事实，不得进入项目归档",
}

MANIFEST_NAME = "manifest.json"
DATA_PREFIX = "data/"
MAX_ENTRIES = len(TABLE_ORDER) + 1
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
MAX_MEMBER_BYTES = 128 * 1024 * 1024
MAX_EXPANSION_RATIO = 1_000
_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")


class ProjectArchiveService:
    def __init__(self, db: Database, *, app_version: str = "0.1.0") -> None:
        self._db = db
        self._app_version = app_version

    def export_project(self, project_id: str, destination_dir: Path) -> ProjectExportResult:
        """导出一份项目逻辑快照，先写 partial 后原子改名。"""
        project = self._db.query_one("SELECT * FROM projects WHERE project_id = ?", (project_id,))
        if project is None:
            raise ArchiveValidationError("项目不存在，无法导出。")
        tables = self._read_project_tables(project_id)
        destination_dir.mkdir(parents=True, exist_ok=True)
        archive_id = new_id()
        created_at = datetime.now(timezone.utc).isoformat()
        encoded: dict[str, bytes] = {
            f"{DATA_PREFIX}{table}.json": self._json_bytes(rows)
            for table, rows in tables.items()
        }
        files = [
            ArchiveFile(
                path=path,
                sha256=hashlib.sha256(content).hexdigest(),
                bytes=len(content),
                records=len(tables[path.removeprefix(DATA_PREFIX).removesuffix(".json")]),
            )
            for path, content in encoded.items()
        ]
        digest_source = "\n".join(f"{item.path}:{item.sha256}" for item in files).encode("utf-8")
        manifest = ArchiveManifest(
            created_at=created_at,
            app_version=self._app_version,
            project_id=project_id,
            project_title=str(project["title"]),
            archive_id=archive_id,
            table_counts={table: len(rows) for table, rows in tables.items()},
            files=files,
            content_digest=hashlib.sha256(digest_source).hexdigest(),
            optional_entities=[
                table for table in TABLE_ORDER
                if table not in {"projects", "volumes", "chapters", "chapter_versions"}
            ],
            excluded_entities=EXCLUDED_ENTITIES,
        )
        manifest_bytes = self._json_bytes(manifest.model_dump(mode="json"))
        safe_stem = self._safe_filename(str(project["title"]))
        final_path = destination_dir / f"{safe_stem}-{archive_id[:8]}.novel-os-export.zip"
        partial_path = final_path.with_suffix(final_path.suffix + ".partial")
        try:
            with zipfile.ZipFile(partial_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr(MANIFEST_NAME, manifest_bytes)
                for path, content in encoded.items():
                    archive.writestr(path, content)
            # 用同一份安全读取逻辑回读一次，避免输出损坏或写入中断的文件。
            self.inspect_archive(partial_path)
            os.replace(partial_path, final_path)
        finally:
            partial_path.unlink(missing_ok=True)
        return ProjectExportResult(
            path=str(final_path), archive_id=archive_id, bytes=final_path.stat().st_size,
            table_counts=manifest.table_counts, content_digest=manifest.content_digest,
        )

    def inspect_archive(self, archive_path: Path) -> ProjectArchiveBundle:
        """完全只读地校验 ZIP、manifest、哈希和项目内部引用。"""
        if not archive_path.is_file():
            raise ArchiveValidationError("导入文件不存在。")
        if archive_path.stat().st_size > MAX_ARCHIVE_BYTES:
            raise ArchiveSecurityError("导入文件过大，已拒绝处理。")
        try:
            with zipfile.ZipFile(archive_path, "r") as archive:
                infos = archive.infolist()
                self._validate_members(infos)
                names = {item.filename for item in infos}
                if MANIFEST_NAME not in names:
                    raise ArchiveValidationError("导入包缺少 manifest.json。")
                manifest_raw = self._read_member(archive, MANIFEST_NAME)
                try:
                    manifest = ArchiveManifest.model_validate_json(manifest_raw)
                except Exception as exc:  # Pydantic gives implementation-detail English errors.
                    raise ArchiveValidationError("导入包 manifest 格式无效。") from exc
                if manifest.format != ARCHIVE_FORMAT:
                    raise ArchiveValidationError("导入包格式不属于 Novel OS 项目归档。")
                if manifest.format_version != ARCHIVE_FORMAT_VERSION:
                    raise ArchiveValidationError("不支持该导入包格式版本。")
                expected_paths = {MANIFEST_NAME, *(entry.path for entry in manifest.files)}
                if names != expected_paths:
                    raise ArchiveSecurityError("导入包包含未声明文件或缺少数据文件。")
                tables: dict[str, list[dict[str, Any]]] = {}
                digest_parts: list[str] = []
                for entry in manifest.files:
                    if not entry.path.startswith(DATA_PREFIX) or not entry.path.endswith(".json"):
                        raise ArchiveSecurityError("导入包数据文件路径不合法。")
                    table = entry.path[len(DATA_PREFIX):-len(".json")]
                    if table not in TABLE_ORDER:
                        raise ArchiveSecurityError("导入包声明了不允许的数据表。")
                    raw = self._read_member(archive, entry.path)
                    if len(raw) != entry.bytes or hashlib.sha256(raw).hexdigest() != entry.sha256:
                        raise ArchiveValidationError("导入包数据校验失败，文件可能已损坏或被篡改。")
                    try:
                        parsed = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                        raise ArchiveValidationError("导入包数据不是有效 UTF-8 JSON。") from exc
                    if not isinstance(parsed, list) or not all(isinstance(row, dict) for row in parsed):
                        raise ArchiveValidationError("导入包数据结构无效。")
                    if len(parsed) != entry.records:
                        raise ArchiveValidationError("导入包记录数与 manifest 不一致。")
                    tables[table] = parsed
                    digest_parts.append(f"{entry.path}:{entry.sha256}")
                if hashlib.sha256("\n".join(digest_parts).encode("utf-8")).hexdigest() != manifest.content_digest:
                    raise ArchiveValidationError("导入包内容摘要不一致。")
        except zipfile.BadZipFile as exc:
            raise ArchiveValidationError("导入文件不是有效的 ZIP 归档。") from exc
        self._validate_tables(manifest, tables)
        for table in OPTIONAL_ARCHIVE_TABLES:
            tables.setdefault(table, [])
        return ProjectArchiveBundle(manifest=manifest, tables=tables)

    def import_archive(
        self, archive_path: Path, *, title: str | None = None, expected_digest: str | None = None,
    ) -> ProjectImportResult:
        bundle = self.inspect_archive(archive_path)
        if expected_digest is not None and bundle.manifest.content_digest != expected_digest:
            raise ArchivePreviewChangedError("归档内容已变化，请重新校验并确认预览后再导入。")
        with self._db.transaction():
            result = StateManager(self._db).import_project_archive(bundle.tables, title=title)
            from services.knowledge_service import KnowledgeService
            knowledge = KnowledgeService(self._db, knowledge_dir=self._db.path.parent / "knowledge")
            for row in self._db.query_all("SELECT document_id FROM knowledge_documents WHERE project_id = ?", (result["project_id"],)):
                knowledge.rebuild_document_chunks(str(row["document_id"]))
        return ProjectImportResult(**result)

    def _read_project_tables(self, project_id: str) -> dict[str, list[dict[str, Any]]]:
        # 用 `read_snapshot()`（独立只读连接 + BEGIN DEFERRED）而不是 `db.lock`。
        #
        # 一致性要求没变：这几十条 SELECT 之间不能夹着别人的提交，否则会导出
        # 「章节是新的、事实是旧的」这种自相矛盾的归档。变的是实现代价——
        # 原先持 `db.lock` 会把整个应用停住（那把锁同时管着所有读写与检查点
        # 写入），导出期间前端轮询、自动保存、生成任务的检查点一起排队，
        # 用户看到的是「点了导出界面就全死了」且不报错。WAL 下换一条连接读，
        # 快照一样牢固，但读不阻塞写。理由详见 `Database.read_snapshot`。
        #
        # 运行态 jobs 只携带终态历史；pending/running/paused/awaiting_user 不会进入归档。
        with self._db.read_snapshot() as snapshot:
            def query(sql: str, params: Sequence[Any] = ()) -> list[Any]:
                cur = snapshot.execute(sql, params)
                try:
                    return cur.fetchall()
                finally:
                    cur.close()

            table_rows: dict[str, list[dict[str, Any]]] = {}
            chapter_ids = "SELECT chapter_id FROM chapters WHERE project_id = ?"
            asset_ids = "SELECT asset_id FROM bible_assets WHERE project_id = ?"
            line_ids = "SELECT line_id FROM narrative_lines WHERE project_id = ?"
            outline_ids = "SELECT outline_id FROM outlines WHERE project_id = ?"
            job_ids = "SELECT job_id FROM jobs WHERE project_id = ? AND status IN ('completed','failed','cancelled')"
            session_ids = "SELECT session_id FROM chat_sessions WHERE project_id = ?"
            message_ids = f"SELECT message_id FROM chat_messages WHERE session_id IN ({session_ids})"
            request_ids = f"SELECT request_id FROM chat_action_requests WHERE project_id = ?"

            table_rows["projects"] = self._rows(query("SELECT * FROM projects WHERE project_id = ?", (project_id,)))
            table_rows["volumes"] = self._rows(query("SELECT * FROM volumes WHERE project_id = ? ORDER BY volume_number", (project_id,)))
            table_rows["chapters"] = self._rows(query("SELECT * FROM chapters WHERE project_id = ? ORDER BY chapter_number", (project_id,)))
            table_rows["chapter_lifecycle"] = self._rows(query(f"SELECT * FROM chapter_lifecycle WHERE chapter_id IN ({chapter_ids})", (project_id,)))
            table_rows["chapter_summary_evidence"] = self._rows(query(f"SELECT * FROM chapter_summary_evidence WHERE chapter_id IN ({chapter_ids})", (project_id,)))
            table_rows["chapter_versions"] = self._rows(query(f"SELECT * FROM chapter_versions WHERE chapter_id IN ({chapter_ids})", (project_id,)))
            table_rows["chapter_goal_items"] = self._rows(query(f"SELECT * FROM chapter_goal_items WHERE chapter_id IN ({chapter_ids}) ORDER BY chapter_id, position", (project_id,)))
            table_rows["chapter_word_targets"] = self._rows(query(f"SELECT * FROM chapter_word_targets WHERE chapter_id IN ({chapter_ids})", (project_id,)))
            table_rows["bible_assets"] = self._rows(query("SELECT * FROM bible_assets WHERE project_id = ?", (project_id,)))
            table_rows["asset_tags"] = self._rows(query(f"SELECT * FROM asset_tags WHERE asset_id IN ({asset_ids})", (project_id,)))
            table_rows["bible_asset_history"] = self._rows(query(f"SELECT * FROM bible_asset_history WHERE asset_id IN ({asset_ids})", (project_id,)))
            table_rows["bible_asset_lifecycle"] = self._rows(query(f"SELECT * FROM bible_asset_lifecycle WHERE asset_id IN ({asset_ids})", (project_id,)))
            table_rows["lorebook_entries"] = self._rows(query("SELECT * FROM lorebook_entries WHERE project_id = ?", (project_id,)))
            table_rows["lorebook_tags"] = self._rows(query("SELECT * FROM lorebook_tags WHERE entry_id IN (SELECT entry_id FROM lorebook_entries WHERE project_id = ?)", (project_id,)))
            table_rows["narrative_lines"] = self._rows(query("SELECT * FROM narrative_lines WHERE project_id = ?", (project_id,)))
            table_rows["narrative_line_links"] = self._rows(query(f"SELECT * FROM narrative_line_links WHERE line_id IN ({line_ids})", (project_id,)))
            table_rows["outlines"] = self._rows(query("SELECT * FROM outlines WHERE project_id = ?", (project_id,)))
            table_rows["outline_narrative_line_links"] = self._rows(query(f"SELECT * FROM outline_narrative_line_links WHERE outline_id IN ({outline_ids})", (project_id,)))
            table_rows["outline_patch_proposals"] = self._rows(query("SELECT * FROM outline_patch_proposals WHERE project_id = ? AND request_id IN (SELECT request_id FROM chat_action_requests WHERE project_id = ?)", (project_id, project_id)))
            table_rows["outline_asset_projections"] = self._rows(query("SELECT * FROM outline_asset_projections WHERE project_id = ?", (project_id,)))
            table_rows["truth_events"] = self._rows(query("SELECT * FROM truth_events WHERE project_id = ?", (project_id,)))
            table_rows["truth_event_causes"] = self._rows(query(f"SELECT * FROM truth_event_causes WHERE event_id IN (SELECT event_id FROM truth_events WHERE project_id = ?)", (project_id,)))
            table_rows["fact_assertions"] = self._rows(query("SELECT * FROM fact_assertions WHERE project_id = ?", (project_id,)))
            table_rows["fact_assertion_sources"] = self._rows(query(f"SELECT * FROM fact_assertion_sources WHERE assertion_id IN (SELECT assertion_id FROM fact_assertions WHERE project_id = ?)", (project_id,)))
            table_rows["fact_conflicts"] = self._rows(query("SELECT * FROM fact_conflicts WHERE project_id = ?", (project_id,)))
            table_rows["fact_review_rounds"] = self._rows(query("SELECT * FROM fact_review_rounds WHERE project_id = ?", (project_id,)))
            for table in ("fact_review_events", "fact_review_conflicts"):
                table_rows[table] = self._rows(query(f"SELECT * FROM {table} WHERE round_id IN (SELECT round_id FROM fact_review_rounds WHERE project_id = ?)", (project_id,)))
            table_rows["chapter_metrics"] = self._rows(query(f"SELECT * FROM chapter_metrics WHERE chapter_id IN ({chapter_ids})", (project_id,)))
            table_rows["jobs"] = self._rows(query(f"SELECT * FROM jobs WHERE job_id IN ({job_ids})", (project_id,)))
            # 用同一个 job_ids：只导出那批终态 job 的划掉标记。范围放宽会带出
            # 指向未导出 job 的行，导入时外键直接失败。
            table_rows["job_dismissals"] = self._rows(query(f"SELECT * FROM job_dismissals WHERE job_id IN ({job_ids})", (project_id,)))
            table_rows["findings"] = self._rows(query(f"SELECT * FROM findings WHERE job_id IN ({job_ids})", (project_id,)))
            table_rows["finding_supersessions"] = self._rows(query(f"SELECT * FROM finding_supersessions WHERE finding_id IN (SELECT finding_id FROM findings WHERE job_id IN ({job_ids}))", (project_id,)))
            table_rows["finding_review_rounds"] = self._rows(query(f"SELECT * FROM finding_review_rounds WHERE job_id IN ({job_ids})", (project_id,)))
            table_rows["finding_review_provenance"] = self._rows(query(f"SELECT * FROM finding_review_provenance WHERE review_id IN (SELECT review_id FROM finding_review_rounds WHERE job_id IN ({job_ids}))", (project_id,)))
            table_rows["finding_review_members"] = self._rows(query(f"SELECT * FROM finding_review_members WHERE review_id IN (SELECT review_id FROM finding_review_rounds WHERE job_id IN ({job_ids}))", (project_id,)))
            table_rows["memory_patches"] = self._rows(query(f"SELECT * FROM memory_patches WHERE chapter_id IN ({chapter_ids}) AND (job_id IS NULL OR job_id IN ({job_ids}))", (project_id, project_id)))
            table_rows["revision_patches"] = self._rows(query(f"SELECT * FROM revision_patches WHERE chapter_id IN ({chapter_ids}) AND (job_id IS NULL OR job_id IN ({job_ids}))", (project_id, project_id)))
            table_rows["canon_change_decisions"] = self._rows(query(f"SELECT * FROM canon_change_decisions WHERE project_id = ?", (project_id,)))
            table_rows["chat_sessions"] = self._rows(query("SELECT * FROM chat_sessions WHERE project_id = ?", (project_id,)))
            table_rows["chat_messages"] = self._rows(query(f"SELECT * FROM chat_messages WHERE session_id IN ({session_ids})", (project_id,)))
            table_rows["chat_action_cards"] = self._rows(query(f"SELECT * FROM chat_action_cards WHERE message_id IN ({message_ids})", (project_id,)))
            table_rows["chat_action_requests"] = self._rows(query("SELECT * FROM chat_action_requests WHERE project_id = ?", (project_id,)))
            # 知识库文档（迁移 016）。按 seq 无关，按创建时间排以让归档内容稳定
            # ——同一个项目导出两次应该得到逐字节相同的成员文件。
            table_rows["knowledge_documents"] = self._rows(query("SELECT * FROM knowledge_documents WHERE project_id = ? ORDER BY created_at, document_id", (project_id,)))
            table_rows["chapter_references"] = self._rows(query("SELECT * FROM chapter_references WHERE project_id = ? ORDER BY reference_id", (project_id,)))
            # 命名知识库（迁移 021）。按 library_id 排：sort_order 会重复
            # （用户自建库都是 100），只按它排两次导出的顺序可能不同，
            # 那就破坏了「同一项目导出两次逐字节相同」。
            table_rows["knowledge_libraries"] = self._rows(query("SELECT * FROM knowledge_libraries WHERE project_id = ? ORDER BY library_id", (project_id,)))
            return table_rows

    @staticmethod
    def _rows(rows: list[Any]) -> list[dict[str, Any]]:
        return [dict(row) for row in rows]

    @staticmethod
    def _json_bytes(value: Any) -> bytes:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")

    @staticmethod
    def _safe_filename(value: str) -> str:
        value = re.sub(r"[<>:\\/*?\"|\x00-\x1f]", "_", value).strip(". ")
        return value[:80] or "novel-os-project"

    def _validate_members(self, infos: list[zipfile.ZipInfo]) -> None:
        if not infos or len(infos) > MAX_ENTRIES:
            raise ArchiveSecurityError("导入包文件数量不合法。")
        if sum(info.file_size for info in infos) > MAX_ARCHIVE_BYTES:
            raise ArchiveSecurityError("导入包解压后的总大小超过允许范围。")
        names: set[str] = set()
        for info in infos:
            name = info.filename
            if name in names:
                raise ArchiveSecurityError("导入包中存在重复文件名。")
            names.add(name)
            if (
                not name or name.startswith(("/", "\\")) or "\\" in name
                or _DRIVE_PREFIX.match(name) or "\x00" in name
                or any(part in {"", ".", ".."} for part in name.split("/"))
            ):
                raise ArchiveSecurityError("导入包包含不安全的文件路径。")
            if info.is_dir() or ((info.external_attr >> 16) & 0o170000) == 0o120000:
                raise ArchiveSecurityError("导入包不能包含目录或符号链接。")
            if info.flag_bits & 1:
                raise ArchiveValidationError("暂不支持加密 ZIP，请选择 Novel OS 直接导出的归档文件。")
            if info.file_size > MAX_MEMBER_BYTES or info.file_size > MAX_ARCHIVE_BYTES:
                raise ArchiveSecurityError("导入包包含过大的数据文件。")
            if info.compress_size and info.file_size / info.compress_size > MAX_EXPANSION_RATIO:
                raise ArchiveSecurityError("导入包压缩比异常，已拒绝处理。")

    @staticmethod
    def _read_member(archive: zipfile.ZipFile, name: str) -> bytes:
        with archive.open(name, "r") as source:
            data = source.read(MAX_MEMBER_BYTES + 1)
        if len(data) > MAX_MEMBER_BYTES:
            raise ArchiveSecurityError("导入包数据文件超过允许大小。")
        return data

    @staticmethod
    def _validate_tables(manifest: ArchiveManifest, tables: dict[str, list[dict[str, Any]]]) -> None:
        projects = tables.get("projects", [])
        if len(projects) != 1 or projects[0].get("project_id") != manifest.project_id:
            raise ArchiveValidationError("导入包必须恰好包含一个与 manifest 一致的项目。")
        if not (set(TABLE_ORDER) - OPTIONAL_ARCHIVE_TABLES <= set(tables) <= set(TABLE_ORDER)):
            raise ArchiveValidationError("导入包缺少必要项目数据表。")
        ids: set[str] = set()
        for table, rows in tables.items():
            for row in rows:
                for key, value in row.items():
                    if key.endswith("_id") and key not in {"proposed_by_agent", "proposed_in_run"} and value:
                        if key in {"project_id", "volume_id", "chapter_id", "version_id", "asset_id", "history_id", "entry_id", "line_id", "outline_id", "event_id", "assertion_id", "conflict_id"}:
                            if not isinstance(value, str):
                                raise ArchiveValidationError("导入包中的标识符类型无效。")
                            # 多次外键引用当然允许；只对对应主表的实际主键去重，
                            # 由导入前的表级校验补足。
                if table == "bible_assets":
                    try:
                        payload = json.loads(row.get("payload") or "{}")
                        validate_payload(row.get("asset_type", ""), payload)
                    except Exception as exc:
                        raise ArchiveValidationError("导入包包含不合法的 Story Bible 资产。") from exc
        # manifest 是输出时的权威统计；逐表检查能在写库前发现截断。
        if {name: len(rows) for name, rows in tables.items()} != manifest.table_counts:
            raise ArchiveValidationError("导入包统计值与实际数据不一致。")
        # 审校历史只能引用同一归档中的记录，不能借本机已有外键通过导入。
        # 旧归档可缺少新增旁表；空审校轮也不要求存在任何意见。
        for table, column, target_table in (
            ("finding_supersessions", "finding_id", "findings"),
            ("finding_review_rounds", "job_id", "jobs"),
            ("finding_review_rounds", "chapter_id", "chapters"),
            ("finding_review_provenance", "review_id", "finding_review_rounds"),
            ("finding_review_members", "review_id", "finding_review_provenance"),
            ("finding_review_members", "finding_id", "findings"),
        ):
            archived_ids = {
                row[column] for row in tables.get(target_table, [])
                if isinstance(row.get(column), str) and row[column]
            }
            for row in tables.get(table, []):
                reference = row.get(column)
                if not isinstance(reference, str) or not reference or reference not in archived_ids:
                    raise ArchiveValidationError("导入包的审校历史引用了未归档的记录。")
