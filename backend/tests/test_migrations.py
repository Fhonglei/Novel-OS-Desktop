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
        db = make_test_db(tmp_path)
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
        db = make_test_db(tmp_path)
        try:
            applied_again = migrate(db)
            assert applied_again == []
            assert db.query_scalar("SELECT COUNT(*) FROM agents") == 30
        finally:
            db.close()

    def test_records_checksum_and_name(self, tmp_path: Path) -> None:
        db = make_test_db(tmp_path)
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
        db = make_test_db(tmp_path)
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
