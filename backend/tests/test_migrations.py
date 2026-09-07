"""迁移机制与 schema 结构测试。

规格依据：第 21.1 节第 3 项、第 22 章 Phase 1 完成标准。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from database.connection import Database
from database.migrations.runner import (
    MigrationError,
    discover_migrations,
    get_applied_migrations,
    get_current_version,
    init_database,
    migrate,
)
from tests.conftest_db import make_test_db


class TestMigrationDiscovery:
    def test_discovers_all_migrations_in_order(self) -> None:
        migrations = discover_migrations()
        assert len(migrations) >= 3
        versions = [m.version for m in migrations]
        assert versions == sorted(versions), "迁移必须按版本号升序返回"

    def test_checksum_is_stable(self) -> None:
        first = discover_migrations()
        second = discover_migrations()
        assert [m.checksum for m in first] == [m.checksum for m in second]

    def test_checksum_ignores_line_ending_differences(self) -> None:
        """CRLF 与 LF 的差异不应改变 checksum。

        否则同一份迁移在 Windows 与 Git 之间往返一次就会误报「迁移被改动」。
        """
        from database.migrations.runner import Migration

        lf = Migration(version=99, name="probe", path=Path("x.sql"), sql="SELECT 1;\nSELECT 2;\n")
        crlf = Migration(version=99, name="probe", path=Path("x.sql"), sql="SELECT 1;\r\nSELECT 2;\r\n")
        assert lf.checksum == crlf.checksum


class TestMigrationApplication:
    def test_fresh_database_reaches_latest_version(self, tmp_path: Path) -> None:
        db = make_test_db(tmp_path, fresh=True)
        try:
            expected = max(m.version for m in discover_migrations())
            assert get_current_version(db) == expected
        finally:
            db.close()

    def test_empty_database_starts_at_version_zero(self, tmp_path: Path) -> None:
        db = Database(tmp_path / "empty.db")
        try:
            assert get_current_version(db) == 0
        finally:
            db.close()

    def test_migration_is_idempotent(self, tmp_path: Path) -> None:
        """重跑迁移不应有任何变化。

        这条很重要：runner 在「脚本成功但版本记录失败」的极端情况下会重跑，
        所以每个脚本都必须幂等。
        """
        db = make_test_db(tmp_path, fresh=True)
        try:
            applied_again = migrate(db)
            assert applied_again == []
            # 31 = 迁移 003 的 30 个 + 迁移 019 的 conversation_responder。
            # 这条测试的重点是「重跑不会插出重复行」，所以数字要写死：
            # 换成 COUNT 对 COUNT 就永远相等，等于什么都没验。
            assert db.query_scalar("SELECT COUNT(*) FROM agents") == 31
        finally:
            db.close()

    def test_records_checksum_and_name(self, tmp_path: Path) -> None:
        db = make_test_db(tmp_path, fresh=True)
        try:
            applied = get_applied_migrations(db)
            available = {m.version: m for m in discover_migrations()}
            for version, (name, checksum) in applied.items():
                assert available[version].name == name
                assert available[version].checksum == checksum
        finally:
            db.close()

    def test_modified_applied_migration_is_rejected(self, tmp_path: Path) -> None:
        """已应用的迁移被改动后必须报错，不能静默重跑。"""
        db = make_test_db(tmp_path, fresh=True)
        try:
            db.execute(
                "UPDATE schema_migrations SET checksum = 'tampered' WHERE version = 1"
            )
            with pytest.raises(MigrationError, match="内容已被修改"):
                migrate(db)
        finally:
            db.close()

    def test_target_version_stops_early(self, tmp_path: Path) -> None:
        db = Database(tmp_path / "partial.db")
        try:
            migrate(db, target_version=1)
            assert get_current_version(db) == 1
            # 版本 1 建了 chapters，但版本 2 的 jobs 还不该存在。
            assert db.query_one(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='chapters'"
            ) is not None
            assert db.query_one(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='jobs'"
            ) is None
        finally:
            db.close()

    def test_init_database_migrates_and_returns_open_db(self, tmp_path: Path) -> None:
        db = init_database(tmp_path / "init.db")
        try:
            assert get_current_version(db) > 0
            assert db.integrity_check() == []
        finally:
            db.close()

    def test_upgrade_from_version_11_to_12_preserves_existing_tasks(self, tmp_path: Path) -> None:
        """覆盖真实用户库从迁移 011 增量升级到 012 的路径。

        现有测试只覆盖「新库停在版本 1」和「已到最新版重跑」。这里先建一个
        真实的 011 数据库，写入项目、卷、章节和后处理任务，再只应用 012，
        验证新增审计表不会破坏既有任务数据与外键完整性。
        """
        db = Database(tmp_path / "upgrade_11_to_12.db")
        try:
            migrate(db, target_version=11)
            assert get_current_version(db) == 11
            assert db.query_one(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name='postcommit_task_audits'"
            ) is None

            db.execute(
                """
                INSERT INTO projects (project_id, title, created_at, updated_at)
                VALUES ('upgrade-project', '升级测试项目', '2026-01-01', '2026-01-01')
                """
            )
            db.execute(
                """
                INSERT INTO volumes
                    (volume_id, project_id, volume_number, title, created_at, updated_at)
                VALUES ('upgrade-volume', 'upgrade-project', 1, '第一卷', '2026-01-01', '2026-01-01')
                """
            )
            db.execute(
                """
                INSERT INTO chapters
                    (chapter_id, volume_id, project_id, chapter_number, title,
                     content, word_count, status, created_at, updated_at)
                VALUES
                    ('upgrade-chapter', 'upgrade-volume', 'upgrade-project', 1,
                     '第一章', '升级正文', 4, 'committed', '2026-01-01', '2026-01-01')
                """
            )
            db.execute(
                """
                INSERT INTO postcommit_tasks
                    (task_id, chapter_id, task_type, status, attempt_count,
                     last_error, created_at, updated_at)
                VALUES
                    ('upgrade-task', 'upgrade-chapter', 'summary', 'failed', 2,
                     '旧库保留的失败原因', '2026-01-01', '2026-01-02')
                """
            )
            task_before = dict(
                db.query_one(
                    "SELECT * FROM postcommit_tasks WHERE task_id = 'upgrade-task'"
                )
            )

            migrate(db, target_version=12)
            assert get_current_version(db) == 12
            assert db.query_one(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name='postcommit_task_audits'"
            ) is not None
            for index_name in (
                "idx_postcommit_audits_task",
                "idx_postcommit_audits_scope",
                "idx_postcommit_audits_outcome",
            ):
                assert db.query_one(
                    "SELECT name FROM sqlite_master WHERE type='index' AND name = ?",
                    (index_name,),
                ) is not None, f"012 索引不存在：{index_name}"

            task_after = dict(
                db.query_one(
                    "SELECT * FROM postcommit_tasks WHERE task_id = 'upgrade-task'"
                )
            )
            assert task_after == task_before
            assert db.integrity_check() == []
            assert db.query_all("PRAGMA foreign_key_check") == []

            audit_base = (
                "upgrade-audit-1", "upgrade-task", "summary", "upgrade-project",
                "upgrade-chapter", "success", 1, '{}', '{}', None,
                "2026-01-03", "2026-01-03",
            )
            db.execute(
                """
                INSERT INTO postcommit_task_audits
                    (audit_id, task_id, task_type, project_id, chapter_id, outcome,
                     attempt_no, summary_json, written_json, error_message,
                     started_at, finished_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                audit_base,
            )

            with pytest.raises(Exception):
                db.execute(
                    """
                    INSERT INTO postcommit_task_audits
                        (audit_id, task_id, task_type, project_id, chapter_id, outcome,
                         attempt_no, summary_json, written_json, error_message,
                         started_at, finished_at)
                    VALUES
                        ('upgrade-audit-duplicate', 'upgrade-task', 'summary',
                         'upgrade-project', 'upgrade-chapter', 'success', 1,
                         '{}', '{}', NULL, '2026-01-03', '2026-01-03')
                    """
                )

            with pytest.raises(Exception):
                db.execute(
                    """
                    INSERT INTO postcommit_task_audits
                        (audit_id, task_id, task_type, project_id, chapter_id, outcome,
                         attempt_no, summary_json, written_json, error_message,
                         started_at, finished_at)
                    VALUES
                        ('upgrade-audit-success-error', 'upgrade-task', 'summary',
                         'upgrade-project', 'upgrade-chapter', 'success', 2,
                         '{}', '{}', '不允许', '2026-01-03', '2026-01-03')
                    """
                )

            with pytest.raises(Exception):
                db.execute(
                    """
                    INSERT INTO postcommit_task_audits
                        (audit_id, task_id, task_type, project_id, chapter_id, outcome,
                         attempt_no, summary_json, written_json, error_message,
                         started_at, finished_at)
                    VALUES
                        ('upgrade-audit-failed-no-error', 'upgrade-task', 'summary',
                         'upgrade-project', 'upgrade-chapter', 'failed', 2,
                         '{}', '{}', NULL, '2026-01-03', '2026-01-03')
                    """
                )
        finally:
            db.close()


class TestSchemaStructure:
    """schema 结构核对。"""

    @pytest.fixture
    def db(self, tmp_path: Path):
        database = make_test_db(tmp_path)
        yield database
        database.close()

    def test_wal_mode_enabled(self, db: Database) -> None:
        """规格第 25 章：启用 WAL 模式。"""
        assert db.query_scalar("PRAGMA journal_mode") == "wal"

    def test_foreign_keys_enforced(self, db: Database) -> None:
        """外键必须实际生效，不只是声明了。"""
        assert db.query_scalar("PRAGMA foreign_keys") == 1

        with pytest.raises(Exception):
            # volumes.project_id 引用不存在的项目，应被拒绝。
            db.execute(
                """
                INSERT INTO volumes (volume_id, project_id, volume_number, title,
                                     created_at, updated_at)
                VALUES ('v1', 'no-such-project', 1, '卷一', '2026-01-01', '2026-01-01')
                """
            )

    def test_integrity_check_passes(self, db: Database) -> None:
        assert db.integrity_check() == []

    @pytest.mark.parametrize(
        "table",
        [
            # 模型配置（规格 3.5）
            "model_providers", "model_configs", "capability_bindings",
            # 备用候选（迁移 015）。属全局模型配置，不进项目归档。
            "capability_fallbacks",
            "agents", "agent_model_bindings", "agent_run_overrides", "model_test_results",
            # 项目与章节
            "projects", "volumes", "chapters", "chapter_versions",
            # Story Bible
            "bible_assets", "bible_asset_history", "asset_tags",
            # Lorebook
            "lorebook_entries", "lorebook_tags",
            # 叙事线与大纲
            "narrative_lines", "narrative_line_links", "outlines",
            # 事实级校验（规格第 14 章）
            "truth_events", "truth_event_causes", "fact_assertions",
            "fact_assertion_sources", "fact_conflicts",
            # 工作流
            "jobs", "workflow_checkpoints", "workflow_checkpoint_writes",
            # 审计
            "agent_runs", "context_packets", "context_packet_sections",
            "findings", "memory_patches", "revision_patches",
            # 闭环
            "postcommit_tasks", "vector_outbox", "chapter_metrics",
            # Canon 变更确认决策（迁移 011，规格 18.4、26.6）
            "canon_change_decisions",
            # 提交后任务执行审计（迁移 012，规格第 16 章）
            "postcommit_task_audits",
            # AI Studio 对话（迁移 006，规格第 4 章、26.4 节）
            "chat_sessions", "chat_messages", "chat_action_cards",
            "chat_action_requests", "chat_action_status", "chat_action_operation",
            # 知识库（迁移 016）。外部导入资料，与 bible_assets 刻意分表——
            # 它不是小说本体数据，不能自动进小说记忆（最高原则 17）。
            "knowledge_documents", "knowledge_chunks",
            # 章节回收站（迁移 018）。软删除用侧表而不是给 chapters 加列——
            # 那张表有 19 处外键引用与三个 FTS 触发器，重建风险最高。
            "chapter_lifecycle",
            # 迁移自身
            "schema_migrations",
        ],
    )
    def test_table_exists(self, db: Database, table: str) -> None:
        row = db.query_one(
            "SELECT name FROM sqlite_master WHERE type='table' AND name = ?", (table,)
        )
        assert row is not None, f"表 {table} 不存在"

    def test_fts_virtual_table_exists(self, db: Database) -> None:
        row = db.query_one(
            "SELECT name FROM sqlite_master WHERE name='chapters_fts'"
        )
        assert row is not None

    @pytest.mark.parametrize(
        "trigger",
        ["chapters_fts_insert", "chapters_fts_delete", "chapters_fts_update"],
    )
    def test_fts_triggers_exist(self, db: Database, trigger: str) -> None:
        row = db.query_one(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND name = ?", (trigger,)
        )
        assert row is not None, f"FTS 同步触发器 {trigger} 不存在"

    @pytest.mark.parametrize(
        "index",
        [
            "idx_chapters_project_number",
            "idx_bible_project_type_status",
            "idx_asset_tags_tag",
            "idx_lorebook_weight",
            "idx_narrative_lines_stall",
            # 事实查询的关键索引（设计文档第 14 项风险 2 的应对）
            "idx_fact_assertions_lookup",
            "idx_fact_assertions_active",
            "idx_jobs_unfinished",
            "idx_checkpoints_thread",
            "idx_findings_job_severity",
        ],
    )
    def test_index_exists(self, db: Database, index: str) -> None:
        row = db.query_one(
            "SELECT name FROM sqlite_master WHERE type='index' AND name = ?", (index,)
        )
        assert row is not None, f"索引 {index} 不存在"

    def test_findings_has_no_score_column(self, db: Database) -> None:
        """规格 17.2：不使用无法校准的百分制总分作为唯一门禁。

        门禁只看 blocker 数量与用户确认，因此 findings 表不该有 score 字段。
        """
        columns = {row["name"] for row in db.query_all("PRAGMA table_info(findings)")}
        assert "score" not in columns
        assert "severity" in columns

    @pytest.mark.parametrize(
        "trigger",
        [
            "chat_action_requests_insert_guard",
            "chat_action_requests_status_guard",
            "chat_sessions_mode_guard",
        ],
    )
    def test_chat_guard_triggers_exist(self, db: Database, trigger: str) -> None:
        """确认闸门与模式隔离的触发器必须在库里（迁移 006）。"""
        row = db.query_one(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND name = ?", (trigger,)
        )
        assert row is not None, f"闸门触发器 {trigger} 不存在"

    @pytest.mark.parametrize(
        "index",
        [
            "idx_chat_sessions_project_mode",
            "idx_chat_action_requests_pending",
            "idx_chat_action_requests_session",
        ],
    )
    def test_chat_index_exists(self, db: Database, index: str) -> None:
        row = db.query_one(
            "SELECT name FROM sqlite_master WHERE type='index' AND name = ?", (index,)
        )
        assert row is not None, f"索引 {index} 不存在"

    def test_chat_action_status_seed(self, db: Database) -> None:
        """状态集合的种子值齐全，且终态标记正确。"""
        rows = {
            row["status"]: row["is_terminal"]
            for row in db.query_all("SELECT status, is_terminal FROM chat_action_status")
        }
        assert set(rows) == {"pending", "confirmed", "rejected", "executed"}
        assert rows["pending"] == 0 and rows["confirmed"] == 0
        assert rows["rejected"] == 1 and rows["executed"] == 1

    def test_chat_action_operation_seed_matches_spec(self, db: Database) -> None:
        """规格 4.3 的 10 类可触发操作全部登记。

        数量是规格明文，写死 10 是刻意的：将来规格改了，这条测试会失败，
        提醒同步更新命名表与本表，而不是让闸门作用域悄悄变大。
        """
        rows = [
            row["action_type"]
            for row in db.query_all("SELECT action_type FROM chat_action_operation")
        ]
        assert len(rows) == 10, f"规格 4.3 是 10 类可触发操作，库里有 {len(rows)} 条"
        assert "create_plan_proposal" in rows
        assert "open_canon_confirm_ui" in rows


class TestChatActionGate:
    """确认闸门的行为（迁移 006 的三个触发器）。

    规格依据：4.3 节（10 类可触发操作全部需用户确认）、
    4.4 节（不得自动提交 Canon、不得绕过 State Manager）、
    第 4 章开头（两个模式历史独立）。

    这些断言针对**数据库层**：即使有人绕过 State Manager 直接写 SQL，
    闸门依然生效。应用层的同名规则另有测试。
    """

    @pytest.fixture
    def db(self, tmp_path: Path):
        database = make_test_db(tmp_path)
        database.execute(
            "INSERT INTO projects (project_id, title, created_at, updated_at) "
            "VALUES ('p1', '项目甲', '2026-01-01', '2026-01-01')"
        )
        database.execute(
            "INSERT INTO chat_sessions (session_id, project_id, mode, created_at, updated_at) "
            "VALUES ('s1', 'p1', 'chat', '2026-01-01', '2026-01-01')"
        )
        yield database
        database.close()

    @staticmethod
    def _insert(db: Database, request_id: str, *, status: str = "pending",
                payload: str = '{"target":"条目X"}') -> None:
        db.execute(
            """
            INSERT INTO chat_action_requests
                (request_id, project_id, session_id, action_type, status,
                 payload, summary, created_at)
            VALUES (?, 'p1', 's1', 'create_plan_proposal', ?, ?, '把条目X存为 Plan 提案', '2026-01-01')
            """,
            (request_id, status, payload),
        )

    def test_new_request_must_be_pending(self, db: Database) -> None:
        """直接建一条 executed 就是「没经确认就执行了」，必须被拒。"""
        with pytest.raises(Exception, match="pending"):
            self._insert(db, "r1", status="executed")

    def test_confirmed_is_also_rejected_on_insert(self, db: Database) -> None:
        with pytest.raises(Exception):
            self._insert(db, "r1", status="confirmed")

    def test_pending_to_executed_is_rejected(self, db: Database) -> None:
        """跳过确认直接执行，必须被拒（规格 4.3）。"""
        self._insert(db, "r1")
        with pytest.raises(Exception, match="非法的操作请求状态流转"):
            db.execute("UPDATE chat_action_requests SET status='executed' WHERE request_id='r1'")

    def test_confirmed_to_executed_is_allowed(self, db: Database) -> None:
        self._insert(db, "r1")
        db.execute("UPDATE chat_action_requests SET status='confirmed' WHERE request_id='r1'")
        db.execute(
            "UPDATE chat_action_requests SET status='executed', result_ref='asset-1' "
            "WHERE request_id='r1'"
        )
        assert db.query_scalar(
            "SELECT status FROM chat_action_requests WHERE request_id='r1'"
        ) == "executed"

    def test_confirmed_cannot_return_to_pending(self, db: Database) -> None:
        """白名单里没有这条边。黑名单实现会漏掉它，让确认被静默撤回。"""
        self._insert(db, "r1")
        db.execute("UPDATE chat_action_requests SET status='confirmed' WHERE request_id='r1'")
        with pytest.raises(Exception, match="非法的操作请求状态流转"):
            db.execute("UPDATE chat_action_requests SET status='pending' WHERE request_id='r1'")

    @pytest.mark.parametrize("column", ["payload", "summary"])
    def test_confirmed_request_content_is_frozen(self, db: Database, column: str) -> None:
        """已确认单据的内容不可改写。

        这是比非法流转更隐蔽的绕过：全程不碰 status，只把 payload 换掉，
        用户批准的是甲、执行器拿到的是乙。
        """
        self._insert(db, "r1")
        db.execute("UPDATE chat_action_requests SET status='confirmed' WHERE request_id='r1'")
        with pytest.raises(Exception, match="内容不可修改"):
            db.execute(
                f"UPDATE chat_action_requests SET {column}='换成了另一件事' WHERE request_id='r1'"
            )

    def test_pending_request_content_may_be_edited(self, db: Database) -> None:
        """pending 阶段允许改：用户还没批，措辞与参数都可以再调整。"""
        self._insert(db, "r1")
        db.execute(
            "UPDATE chat_action_requests SET payload='{\"target\":\"条目Y\"}' WHERE request_id='r1'"
        )
        assert "条目Y" in db.query_scalar(
            "SELECT payload FROM chat_action_requests WHERE request_id='r1'"
        )

    def test_execution_result_can_be_written_back(self, db: Database) -> None:
        """内容冻结不能把整行冻死——执行完必须能回填结果。"""
        self._insert(db, "r1")
        db.execute("UPDATE chat_action_requests SET status='confirmed' WHERE request_id='r1'")
        db.execute(
            "UPDATE chat_action_requests SET status='executed', result_ref='asset-1', "
            "result_note='已创建条目X的 Plan 提案', executed_at='2026-01-02' WHERE request_id='r1'"
        )
        row = db.query_one("SELECT * FROM chat_action_requests WHERE request_id='r1'")
        assert row["result_ref"] == "asset-1" and row["executed_at"] == "2026-01-02"

    def test_action_type_is_immutable(self, db: Database) -> None:
        self._insert(db, "r1")
        with pytest.raises(Exception, match="不允许修改操作请求的类型"):
            db.execute(
                "UPDATE chat_action_requests SET action_type='start_review_workflow' "
                "WHERE request_id='r1'"
            )

    @pytest.mark.parametrize(
        ("column", "value"),
        [("project_id", "'p2'"), ("created_at", "'2030-01-01'")],
    )
    def test_confirmed_request_ownership_is_frozen(
        self, db: Database, column: str, value: str
    ) -> None:
        """归属列同样属于批准对象。

        project_id 可改意味着「在项目甲批准的事被搬到项目乙执行」，
        而执行器只看 project_id。
        """
        db.execute(
            "INSERT INTO projects (project_id, title, created_at, updated_at) "
            "VALUES ('p2', '项目乙', '2026-01-01', '2026-01-01')"
        )
        self._insert(db, "r1")
        db.execute("UPDATE chat_action_requests SET status='confirmed' WHERE request_id='r1'")
        with pytest.raises(Exception, match="内容不可修改"):
            db.execute(
                f"UPDATE chat_action_requests SET {column}={value} WHERE request_id='r1'"
            )

    def test_confirmed_request_cannot_be_moved_to_another_session(
        self, db: Database
    ) -> None:
        db.execute(
            "INSERT INTO chat_sessions (session_id, project_id, mode, created_at, updated_at) "
            "VALUES ('s2', 'p1', 'chat', '2026-01-01', '2026-01-01')"
        )
        self._insert(db, "r1")
        db.execute("UPDATE chat_action_requests SET status='confirmed' WHERE request_id='r1'")
        with pytest.raises(Exception, match="不可改挂到另一个会话"):
            db.execute("UPDATE chat_action_requests SET session_id='s2' WHERE request_id='r1'")

    def test_cascade_null_on_session_delete_is_allowed(self, db: Database) -> None:
        """级联置空是清理，不是偷换批准对象，必须放行。

        堵住它会让「删一个挂有已确认单据的会话」整体失败。
        """
        self._insert(db, "r1")
        db.execute("UPDATE chat_action_requests SET status='confirmed' WHERE request_id='r1'")
        db.execute("DELETE FROM chat_sessions WHERE session_id='s1'")

        row = db.query_one("SELECT * FROM chat_action_requests WHERE request_id='r1'")
        assert row is not None and row["session_id"] is None
        assert row["status"] == "confirmed"

    def test_status_timestamps_stay_writable(self, db: Database) -> None:
        """confirmed_at 等时间列不在冻结范围：拒绝一条已确认请求要写 rejected_at。"""
        self._insert(db, "r1")
        db.execute(
            "UPDATE chat_action_requests SET status='confirmed', confirmed_at='2026-01-02' "
            "WHERE request_id='r1'"
        )
        db.execute(
            "UPDATE chat_action_requests SET status='rejected', rejected_at='2026-01-03', "
            "reject_reason='与势力甲的设定冲突' WHERE request_id='r1'"
        )
        row = db.query_one("SELECT * FROM chat_action_requests WHERE request_id='r1'")
        assert row["status"] == "rejected" and row["rejected_at"] == "2026-01-03"

    def test_terminal_states_have_no_outgoing_edges(self, db: Database) -> None:
        self._insert(db, "r1")
        db.execute("UPDATE chat_action_requests SET status='rejected' WHERE request_id='r1'")
        with pytest.raises(Exception, match="非法的操作请求状态流转"):
            db.execute("UPDATE chat_action_requests SET status='confirmed' WHERE request_id='r1'")

    def test_executed_request_can_still_be_deleted(self, db: Database) -> None:
        """删除必须放行：projects 的 ON DELETE CASCADE 依赖它。

        堵住删除会让「删项目」整个失败。审计记录的保护靠仓库层不提供
        删除接口，不靠数据库拦 DELETE。
        """
        self._insert(db, "r1")
        db.execute("UPDATE chat_action_requests SET status='confirmed' WHERE request_id='r1'")
        db.execute("UPDATE chat_action_requests SET status='executed' WHERE request_id='r1'")
        db.execute("DELETE FROM chat_action_requests WHERE request_id='r1'")
        assert db.query_scalar("SELECT COUNT(*) FROM chat_action_requests") == 0

    def test_session_mode_is_immutable(self, db: Database) -> None:
        """一句 UPDATE ... SET mode 就能把整段历史搬到另一个模式。

        规格第 4 章的「历史独立」靠 (project_id, mode) 过滤实现，
        mode 可改等于这条隔离形同不存在。
        """
        with pytest.raises(Exception, match="会话模式不可变更"):
            db.execute("UPDATE chat_sessions SET mode='create' WHERE session_id='s1'")

    def test_session_same_mode_update_is_allowed(self, db: Database) -> None:
        """整行 UPDATE 会带上未变化的 mode，不该被误伤。"""
        db.execute("UPDATE chat_sessions SET mode='chat', title='标题甲' WHERE session_id='s1'")
        assert db.query_scalar(
            "SELECT title FROM chat_sessions WHERE session_id='s1'"
        ) == "标题甲"

    def test_guards_hold_with_foreign_keys_off(self, db: Database) -> None:
        """PRAGMA foreign_keys 是连接级设置，触发器无条件生效。

        绕过 Database 类的连接（命令行、图形化浏览器、一次性排查脚本）
        默认 foreign_keys=OFF，那时外键静默失效。这条测试证明取值校验
        不只依赖外键。
        """
        db.execute("PRAGMA foreign_keys=OFF")
        try:
            assert db.query_scalar("PRAGMA foreign_keys") == 0

            with pytest.raises(Exception, match="pending"):
                self._insert(db, "r1", status="bogus_status")

            with pytest.raises(Exception, match="操作类型非法"):
                db.execute(
                    """
                    INSERT INTO chat_action_requests
                        (request_id, project_id, session_id, action_type, status,
                         payload, summary, created_at)
                    VALUES ('r2', 'p1', 's1', 'bogus_op', 'pending', '{}', '说明', '2026-01-01')
                    """
                )

            self._insert(db, "r3")
            with pytest.raises(Exception, match="状态取值非法"):
                db.execute(
                    "UPDATE chat_action_requests SET status='bogus_status' WHERE request_id='r3'"
                )
        finally:
            # 恢复，避免污染同一连接上的后续断言。
            db.execute("PRAGMA foreign_keys=ON")
            assert db.query_scalar("PRAGMA foreign_keys") == 1


class TestJobTypeRebuild:
    """迁移 017：放宽 `jobs.job_type` 的 CHECK，加续写与总结两个值。

    ## 为什么这几条断言值得单独写

    这是本仓库第三次用「整表重建」改 CHECK 约束（前两次是 009、010）。
    重建有一处静默数据损坏的风险：`DROP TABLE 父表` 在 `foreign_keys=ON` 时
    会触发所有引用表的 ON DELETE CASCADE，而 `jobs` 有 8 张 CASCADE 引用表。
    更麻烦的是事后 `PRAGMA foreign_key_check` 会报干净——子表的行没了，
    也就没有违规可报。

    所以这里既验「新值能用」，也验「旧数据与子表行都还在」。
    """

    @pytest.fixture
    def db(self, tmp_path: Path):
        database = make_test_db(tmp_path)
        database.execute(
            "INSERT INTO projects (project_id, title, created_at, updated_at) "
            "VALUES ('p1', '项目甲', '2026-01-01', '2026-01-01')"
        )
        yield database
        database.close()

    @staticmethod
    def _insert_job(db: Database, job_id: str, job_type: str) -> None:
        db.execute(
            """
            INSERT INTO jobs (job_id, project_id, job_type, status, thread_id,
                              created_at, updated_at)
            VALUES (?, 'p1', ?, 'pending', ?, '2026-01-01', '2026-01-01')
            """,
            (job_id, job_type, f"thread-{job_id}"),
        )

    @pytest.mark.parametrize("job_type", ["chapter_continue", "chapter_summarize"])
    def test_new_job_types_are_accepted(self, db: Database, job_type: str) -> None:
        self._insert_job(db, f"j-{job_type}", job_type)
        assert db.query_scalar(
            "SELECT job_type FROM jobs WHERE job_id = ?", (f"j-{job_type}",)
        ) == job_type

    @pytest.mark.parametrize(
        "job_type",
        [
            "chapter_generate", "chapter_review", "chapter_revise",
            "selection_polish", "selection_rewrite", "selection_expand",
            "chat_message", "memory_extract", "import",
        ],
    )
    def test_original_nine_still_accepted(self, db: Database, job_type: str) -> None:
        """放宽约束不能顺手改掉原有九个值。"""
        self._insert_job(db, f"j-{job_type}", job_type)
        assert db.query_scalar(
            "SELECT COUNT(*) FROM jobs WHERE job_id = ?", (f"j-{job_type}",)
        ) == 1

    def test_illegal_job_type_still_rejected(self, db: Database) -> None:
        """约束是放宽，不是取消——写死枚举的意义在于拼错时立刻失败。"""
        with pytest.raises(Exception):
            self._insert_job(db, "j-bogus", "chapter_bogus")

    def test_enum_matches_check_constraint(self) -> None:
        """`JobType` 与迁移里的 CHECK 必须逐项对得上。

        两侧不一致的后果不对称：枚举多一个值 → 运行时 IntegrityError；
        CHECK 多一个值 → 那个值永远没人写，是死约束。所以双向都查。
        """
        from schemas.jobs import JobType

        import re

        sql = (
            Path(__file__).resolve().parent.parent
            / "database" / "migrations" / "017_job_type_continue_summarize.sql"
        ).read_text(encoding="utf-8")
        # 只看 job_type 那一段 CHECK。用正则而不是按固定空格切：SQL 里的对齐
        # 空格数改一下就会让断言静默失效（切不到就是空串，而空串里找不到任何
        # 值 → 假绿灯）。
        match = re.search(
            r"job_type\s+TEXT NOT NULL CHECK \(job_type IN \((.*?)\)\)", sql, re.S
        )
        assert match is not None, "迁移 017 里找不到 job_type 的 CHECK 约束"
        check_body = match.group(1)

        for member in JobType:
            assert f"'{member.value}'" in check_body, (
                f"迁移 017 的 CHECK 缺少 JobType.{member.name}（{member.value}）"
            )

    def test_indexes_survive_the_rebuild(self, db: Database) -> None:
        """DROP TABLE 会连带删掉表上的索引，迁移必须重建它们。

        少了 idx_jobs_unfinished，崩溃恢复那条查询（列出可续跑任务）会退化成
        全表扫描——功能仍对，只是越用越慢，不会有任何报错。
        """
        for index in ("idx_jobs_unfinished", "idx_jobs_project"):
            assert db.query_one(
                "SELECT name FROM sqlite_master WHERE type='index' AND name = ?", (index,)
            ) is not None, f"索引 {index} 没有在重建后恢复"

    def test_cascade_children_survive_the_rebuild(self, tmp_path: Path) -> None:
        """重跑迁移 017 不会清空 jobs 的引用表。

        这一条守的是本迁移唯一的真实危险。构造方式是把脚本在**已有数据**的库上
        再执行一次——`runner.py` 的重跑窗口（脚本成功但版本记录失败）就是这个
        形状。没有 `PRAGMA foreign_keys=OFF` 的话，检查点与运行记录会在这一步
        静默消失，而 `PRAGMA foreign_key_check` 事后报干净。
        """
        db = make_test_db(tmp_path, fresh=True)
        try:
            db.execute(
                "INSERT INTO projects (project_id, title, created_at, updated_at) "
                "VALUES ('p1', '项目甲', '2026-01-01', '2026-01-01')"
            )
            self._insert_job(db, "j1", "chapter_continue")
            # agent_runs 是 8 张 CASCADE 引用表里最能说明问题的一张：
            # 它是运行记录，丢了就再也说不出「那一章是怎么生成的」。
            db.execute(
                """
                INSERT INTO agent_runs
                    (run_id, job_id, agent_id, contract_version, schema_version,
                     prompt_version, provider, model_name, capability_slot,
                     status, created_at)
                VALUES ('r1', 'j1', 'prose_writer', '1.0', '1.0', '1.0',
                        'openai_compatible', 'wire-model-a', 'creative_longform',
                        'ok', '2026-01-01')
                """
            )
            assert db.query_scalar("SELECT COUNT(*) FROM agent_runs") == 1

            script = (
                Path(__file__).resolve().parent.parent
                / "database" / "migrations" / "017_job_type_continue_summarize.sql"
            ).read_text(encoding="utf-8")
            db.execute_script(script)

            assert db.query_scalar("SELECT COUNT(*) FROM jobs") == 1, "任务行本身丢了"
            assert db.query_scalar("SELECT COUNT(*) FROM agent_runs") == 1, (
                "引用表的行被 DROP TABLE 级联清空了——"
                "迁移开头的 PRAGMA foreign_keys=OFF 没起作用"
            )
            # 重建完必须把连接级开关恢复，否则后续所有写入都不再校验外键。
            assert db.query_scalar("PRAGMA foreign_keys") == 1
            assert db.query_all("PRAGMA foreign_key_check") == []
        finally:
            db.close()
