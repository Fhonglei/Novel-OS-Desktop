"""W24 任务 2：三个单向门字段（origin / 主角认知标记 / finding_kind）。

规格依据：增补文档附录 A.1（单向门清单）、10.4.2（origin 的两条硬规则）、
4.3（finding_kind 与 severity 正交）。

测试库一律用 tmp_path 临时库，不触碰运行库
（D:\\Novel-OS-Desktop-Data\\novel_os.db 严禁访问）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from database.connection import Database
from database.migrations.runner import discover_migrations, migrate
from database.state_manager import (
    MAX_INFERENCE_DEPTH,
    AssetOriginError,
    StateManager,
)
from tests.conftest_db import (
    make_asset,
    make_chapter,
    make_job,
    make_project,
    make_test_db,
    make_volume,
)

#: 本轮新增的迁移版本号。
W24_MIGRATION_VERSION = 9

#: 迁移前的最后一个版本。「已有数据的库」场景要先停在这里再灌数据。
PRE_W24_VERSION = 8


def _migration_sql(version: int = W24_MIGRATION_VERSION) -> str:
    """取迁移脚本原文，供「裸执行两次」的幂等验证使用。"""
    for migration in discover_migrations():
        if migration.version == version:
            return migration.sql
    raise AssertionError(f"找不到迁移 {version:03d}")


def _columns(db: Database, table: str) -> list[str]:
    return [row["name"] for row in db.query_all(f"PRAGMA table_info({table})")]


def _seed_pre_migration_data(db: Database) -> dict[str, str]:
    """在 008 版本的库上灌一批数据，返回各主键。"""
    project_id = make_project(db)
    canon_asset = make_asset(db, project_id, name="旧 Canon 设定", status="canon")
    candidate_asset = make_asset(db, project_id, name="旧候选设定")
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id)
    job_id, _thread = make_job(db, project_id, chapter_id=chapter_id)
    db.execute(
        """
        INSERT INTO findings
            (finding_id, job_id, chapter_id, source_agent,
             category, severity, description, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("f_hist", job_id, chapter_id, "reviewer_reader",
         "logic", "blocker", "迁移前就存在的问题", "2026-08-01T00:00:00+00:00"),
    )
    return {
        "project_id": project_id,
        "canon_asset": canon_asset,
        "candidate_asset": candidate_asset,
        "chapter_id": chapter_id,
        "job_id": job_id,
    }


class TestMigrationOnEmptyDatabase:
    """空库执行一次：三个字段都要出现，约束要生效。"""

    def test_fresh_database_has_all_three_new_columns(self, tmp_path: Path) -> None:
        db = make_test_db(tmp_path, "w24_fresh.db")
        try:
            asset_columns = _columns(db, "bible_assets")
            assert "origin" in asset_columns
            assert "protagonist_knows_from_chapter" in asset_columns
            assert "finding_kind" in _columns(db, "findings")
        finally:
            db.close()

    def test_origin_check_constraint_rejects_unknown_value(self, tmp_path: Path) -> None:
        """四取值之外的 origin 必须被数据库挡住，而不是静默存进去。"""
        db = make_test_db(tmp_path, "w24_origin_check.db")
        try:
            project_id = make_project(db)
            with pytest.raises(Exception) as excinfo:
                db.execute(
                    """
                    INSERT INTO bible_assets
                        (asset_id, project_id, asset_type, name, payload,
                         status, created_at, updated_at, origin)
                    VALUES (?, ?, 'character', 'X', '{}', 'candidate',
                            '2026-08-15T00:00:00+00:00',
                            '2026-08-15T00:00:00+00:00', ?)
                    """,
                    ("a_bad_origin", project_id, "hallucinated"),
                )
            assert "CHECK" in str(excinfo.value).upper() or "constraint" in str(
                excinfo.value
            ).lower()
        finally:
            db.close()

    @pytest.mark.parametrize(
        "origin", ["imported", "inferred", "generated", "user_edited"]
    )
    def test_all_four_origin_values_are_accepted(
        self, tmp_path: Path, origin: str
    ) -> None:
        db = make_test_db(tmp_path, f"w24_origin_{origin}.db")
        try:
            project_id = make_project(db)
            db.execute(
                """
                INSERT INTO bible_assets
                    (asset_id, project_id, asset_type, name, payload,
                     status, created_at, updated_at, origin)
                VALUES (?, ?, 'character', 'X', '{}', 'candidate',
                        '2026-08-15T00:00:00+00:00',
                        '2026-08-15T00:00:00+00:00', ?)
                """,
                (f"a_{origin}", project_id, origin),
            )
            stored = db.query_scalar(
                "SELECT origin FROM bible_assets WHERE asset_id = ?", (f"a_{origin}",)
            )
            assert stored == origin
        finally:
            db.close()

    def test_finding_kind_check_rejects_unknown_value(self, tmp_path: Path) -> None:
        db = make_test_db(tmp_path, "w24_kind_check.db")
        try:
            project_id = make_project(db)
            volume_id = make_volume(db, project_id)
            chapter_id = make_chapter(db, project_id, volume_id)
            job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
            with pytest.raises(Exception):
                db.execute(
                    """
                    INSERT INTO findings
                        (finding_id, job_id, chapter_id, source_agent,
                         category, severity, finding_kind, description, created_at)
                    VALUES (?, ?, ?, 'reviewer_reader', 'logic', 'minor',
                            'mediocre', '描述', '2026-08-15T00:00:00+00:00')
                    """,
                    ("f_bad", job_id, chapter_id),
                )
        finally:
            db.close()

    def test_cognition_marker_rejects_zero_and_negative(self, tmp_path: Path) -> None:
        """认知标记的 CHECK 是 NULL OR >= 1。

        0 与负数被挡住，是因为「第 0 章」不存在——允许它进库会让
        「第 N 章时主角是否已知」这个查询多出一个无意义的分支。
        """
        db = make_test_db(tmp_path, "w24_cognition_check.db")
        try:
            project_id = make_project(db)
            for bad_value in (0, -1):
                with pytest.raises(Exception):
                    db.execute(
                        """
                        INSERT INTO bible_assets
                            (asset_id, project_id, asset_type, name, payload,
                             status, created_at, updated_at,
                             protagonist_knows_from_chapter)
                        VALUES (?, ?, 'character', 'X', '{}', 'candidate',
                                '2026-08-15T00:00:00+00:00',
                                '2026-08-15T00:00:00+00:00', ?)
                        """,
                        (f"a_bad_{bad_value}", project_id, bad_value),
                    )
        finally:
            db.close()

    def test_active_view_exposes_the_new_columns(self, tmp_path: Path) -> None:
        """视图必须在重建表之后重建。

        `CREATE VIEW ... SELECT a.*` 会在建视图时把 `a.*` 展开成当时的
        列清单。不重建视图，视图就仍按旧列清单取数，
        新字段在所有走视图的读路径上都看不见——而正常资产查询全部走视图
        （架构守卫 test_active_asset_reads_go_through_the_view）。
        """
        db = make_test_db(tmp_path, "w24_view.db")
        try:
            assert "origin" in _columns(db, "active_bible_assets")
            assert "protagonist_knows_from_chapter" in _columns(
                db, "active_bible_assets"
            )
        finally:
            db.close()

    def test_indexes_rebuilt_after_table_drop(self, tmp_path: Path) -> None:
        """DROP TABLE 会连带删索引，重建后必须补回来。"""
        db = make_test_db(tmp_path, "w24_idx.db")
        try:
            names = {
                row["name"]
                for row in db.query_all(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                )
            }
            for expected in (
                "idx_bible_project_type_status",
                "idx_bible_project_name",
                "idx_bible_project_status",
                "idx_bible_origin",
                "idx_bible_protagonist_knows",
                "idx_findings_job_severity",
                "idx_findings_job_kind",
            ):
                assert expected in names, f"索引 {expected} 未重建"
        finally:
            db.close()


class TestMigrationOnPopulatedDatabase:
    """已有数据的库执行一次：历史行必须保留，新字段取默认值。"""

    def test_existing_rows_survive_with_default_values(self, tmp_path: Path) -> None:
        db = Database(tmp_path / "w24_populated.db")
        try:
            migrate(db, target_version=PRE_W24_VERSION)
            ids = _seed_pre_migration_data(db)
            before_assets = db.query_scalar("SELECT COUNT(*) FROM bible_assets")
            before_findings = db.query_scalar("SELECT COUNT(*) FROM findings")

            migrate(db)

            assert db.query_scalar("SELECT COUNT(*) FROM bible_assets") == before_assets
            assert db.query_scalar("SELECT COUNT(*) FROM findings") == before_findings

            row = db.query_one(
                "SELECT origin, protagonist_knows_from_chapter, status "
                "FROM bible_assets WHERE asset_id = ?",
                (ids["canon_asset"],),
            )
            # 历史条目无法区分是谁写的，只能标成最中性的 generated。
            assert row["origin"] == "generated"
            # 认知状态事后无法推断，只能留 NULL（主角未知 / 不适用）。
            assert row["protagonist_knows_from_chapter"] is None
            # 原有列的值不得被重建过程改写。
            assert row["status"] == "canon"

            finding = db.query_one(
                "SELECT severity, finding_kind FROM findings WHERE finding_id = ?",
                ("f_hist",),
            )
            assert finding["severity"] == "blocker"
            assert finding["finding_kind"] == "defect"
        finally:
            db.close()

    def test_foreign_keys_still_work_after_rebuild(self, tmp_path: Path) -> None:
        """重建表会重写外键定义，级联行为必须仍然成立。

        bible_assets 是 truth_events.subject_id 与 fact_assertions.entity_id
        的上游（004 迁移的说明）。外键写丢了不会立刻报错，
        会在几十章后表现为「删了角色但关于他的事件还在」。
        """
        db = Database(tmp_path / "w24_fk.db")
        try:
            migrate(db, target_version=PRE_W24_VERSION)
            ids = _seed_pre_migration_data(db)
            migrate(db)

            # 删项目应级联删掉资产（bible_assets.project_id 的 ON DELETE CASCADE）。
            db.execute("DELETE FROM projects WHERE project_id = ?", (ids["project_id"],))
            assert db.query_scalar("SELECT COUNT(*) FROM bible_assets") == 0
        finally:
            db.close()

    def test_lifecycle_side_table_still_joins(self, tmp_path: Path) -> None:
        """004 的生命周期侧表引用 bible_assets，重建后关联必须仍然有效。"""
        db = Database(tmp_path / "w24_lifecycle.db")
        try:
            migrate(db, target_version=PRE_W24_VERSION)
            ids = _seed_pre_migration_data(db)
            migrate(db)

            db.execute(
                """
                INSERT INTO bible_asset_lifecycle
                    (asset_id, lifecycle, reason, changed_by, changed_at)
                VALUES (?, 'deleted', '测试', 'user', '2026-08-15T00:00:00+00:00')
                """,
                (ids["candidate_asset"],),
            )
            # 被软删的资产不应出现在视图里。
            visible = db.query_scalar("SELECT COUNT(*) FROM active_bible_assets")
            total = db.query_scalar("SELECT COUNT(*) FROM bible_assets")
            assert visible == total - 1
        finally:
            db.close()


class TestMigrationIdempotency:
    """重复执行两次：不报错、不重复写入、schema 仍正确。"""

    def test_migrate_twice_is_noop(self, tmp_path: Path) -> None:
        """走 migrate()：已应用的版本不会重跑。"""
        db = make_test_db(tmp_path, "w24_idem_runner.db")
        try:
            assert migrate(db) == []
        finally:
            db.close()

    def test_raw_script_executed_twice_does_not_error_or_duplicate(
        self, tmp_path: Path
    ) -> None:
        """裸执行脚本两次：不报错、行数不变、列仍在。

        这是比 migrate() 更严的检查——migrate() 会跳过已应用的版本，
        测不到脚本本身的幂等性。runner.py 注明的重跑窗口
        （脚本成功但版本记录失败）走的正是这条路径。
        """
        db = Database(tmp_path / "w24_idem_raw.db")
        try:
            migrate(db, target_version=PRE_W24_VERSION)
            _seed_pre_migration_data(db)
            migrate(db)

            assets_after_first = db.query_scalar("SELECT COUNT(*) FROM bible_assets")
            findings_after_first = db.query_scalar("SELECT COUNT(*) FROM findings")

            sql = _migration_sql()
            db.execute_script(sql)
            db.execute_script(sql)

            assert db.query_scalar("SELECT COUNT(*) FROM bible_assets") == (
                assets_after_first
            )
            assert db.query_scalar("SELECT COUNT(*) FROM findings") == (
                findings_after_first
            )
            assert "origin" in _columns(db, "bible_assets")
            assert "finding_kind" in _columns(db, "findings")
            # 视图与索引在重复执行后也必须还在。
            assert "origin" in _columns(db, "active_bible_assets")
        finally:
            db.close()

    def test_staging_tables_do_not_leak(self, tmp_path: Path) -> None:
        """重建用的中间表名不得留在库里。

        留着会让下一次「这张表是什么」的排查多出两个假目标，
        也会被备份与导出一并带走。
        """
        db = make_test_db(tmp_path, "w24_staging.db")
        try:
            names = {
                row["name"]
                for row in db.query_all(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            assert "bible_assets_w24_new" not in names
            assert "findings_w24_new" not in names
        finally:
            db.close()


class TestOriginRulesAtStateManager:
    """两条硬规则的校验必须在 State Manager 写入口，不在 Agent 里。"""

    @staticmethod
    def _setup(tmp_path: Path, name: str = "w24_origin_rules.db"):
        db = make_test_db(tmp_path, name)
        manager = StateManager(db)
        project_id = make_project(db)
        return db, manager, project_id

    def test_default_origin_is_generated(self, tmp_path: Path) -> None:
        db, manager, project_id = self._setup(tmp_path)
        try:
            asset_id = manager.create_asset(
                project_id=project_id, asset_type="character",
                name="林烬", payload={"role": "主角"},
            )
            origin = db.query_scalar(
                "SELECT origin FROM bible_assets WHERE asset_id = ?", (asset_id,)
            )
            assert origin == "generated"
        finally:
            db.close()

    def test_inferred_requires_sources(self, tmp_path: Path) -> None:
        """没有依据的推理无法追溯，也算不出深度，必须拒。"""
        db, manager, project_id = self._setup(tmp_path)
        try:
            with pytest.raises(AssetOriginError) as excinfo:
                manager.create_asset(
                    project_id=project_id, asset_type="world_rule",
                    name="推出来的规则", payload={}, origin="inferred",
                )
            assert "inferred_from" in str(excinfo.value)
        finally:
            db.close()

    def test_inferred_may_be_based_on_imported(self, tmp_path: Path) -> None:
        db, manager, project_id = self._setup(tmp_path)
        try:
            source = manager.create_asset(
                project_id=project_id, asset_type="world_rule",
                name="用户写的规则", payload={}, origin="imported",
            )
            derived = manager.create_asset(
                project_id=project_id, asset_type="world_rule",
                name="推出来的规则", payload={}, origin="inferred",
                inferred_from=[source],
            )
            row = db.query_one(
                "SELECT origin, payload FROM bible_assets WHERE asset_id = ?",
                (derived,),
            )
            assert row["origin"] == "inferred"
            assert source in row["payload"]
        finally:
            db.close()

    def test_inferred_may_be_based_on_confirmed_canon(self, tmp_path: Path) -> None:
        """已确认 canon 也是合法依据——它已经过人工判断。"""
        db, manager, project_id = self._setup(tmp_path)
        try:
            source = manager.create_asset(
                project_id=project_id, asset_type="world_rule",
                name="已确认规则", payload={}, status="canon",
                confirmed_by="user", origin="generated",
            )
            derived = manager.create_asset(
                project_id=project_id, asset_type="world_rule",
                name="从 canon 推出来", payload={}, origin="inferred",
                inferred_from=[source],
            )
            assert derived
        finally:
            db.close()

    def test_inferred_cannot_be_based_on_unconfirmed_inferred(
        self, tmp_path: Path
    ) -> None:
        """核心防线：A→B→C 的漂移放大必须被挡住。"""
        db, manager, project_id = self._setup(tmp_path)
        try:
            imported = manager.create_asset(
                project_id=project_id, asset_type="world_rule",
                name="A 用户写的", payload={}, origin="imported",
            )
            first_inferred = manager.create_asset(
                project_id=project_id, asset_type="world_rule",
                name="B 一层推理", payload={}, origin="inferred",
                inferred_from=[imported],
            )
            with pytest.raises(AssetOriginError) as excinfo:
                manager.create_asset(
                    project_id=project_id, asset_type="world_rule",
                    name="C 基于未确认的 B", payload={}, origin="inferred",
                    inferred_from=[first_inferred],
                )
            message = str(excinfo.value)
            assert "未确认" in message
            assert "放大" in message
        finally:
            db.close()

    def test_inference_depth_is_capped(self, tmp_path: Path) -> None:
        """推理深度不超过 2 层。

        构造方式：把一层推理确认成 canon（绕过硬规则一），
        再从它推第二层（合法，深度 2），再推第三层（深度 3，必须被拒）。
        """
        db, manager, project_id = self._setup(tmp_path)
        try:
            imported = manager.create_asset(
                project_id=project_id, asset_type="world_rule",
                name="A", payload={}, origin="imported",
            )
            depth1 = manager.create_asset(
                project_id=project_id, asset_type="world_rule",
                name="B 深度 1", payload={}, origin="inferred",
                inferred_from=[imported],
            )
            manager.change_asset_status(depth1, "canon", confirmed_by="user")

            depth2 = manager.create_asset(
                project_id=project_id, asset_type="world_rule",
                name="C 深度 2", payload={}, origin="inferred",
                inferred_from=[depth1],
            )
            assert db.query_scalar(
                "SELECT origin FROM bible_assets WHERE asset_id = ?", (depth2,)
            ) == "inferred"
            manager.change_asset_status(depth2, "canon", confirmed_by="user")

            with pytest.raises(AssetOriginError) as excinfo:
                manager.create_asset(
                    project_id=project_id, asset_type="world_rule",
                    name="D 深度 3", payload={}, origin="inferred",
                    inferred_from=[depth2],
                )
            assert str(MAX_INFERENCE_DEPTH) in str(excinfo.value)
        finally:
            db.close()

    def test_imported_cannot_be_rewritten_as_inferred(self, tmp_path: Path) -> None:
        """imported 优先级永远高于 inferred。"""
        db, manager, project_id = self._setup(tmp_path)
        try:
            asset_id = manager.create_asset(
                project_id=project_id, asset_type="world_rule",
                name="用户写的规则", payload={"v": 1}, origin="imported",
            )
            with pytest.raises(AssetOriginError) as excinfo:
                manager.update_asset(
                    asset_id, payload={"v": 2}, origin="inferred",
                )
            message = str(excinfo.value)
            assert "优先级" in message
            # 必须说明「系统可以提示但不得自行改写」，否则调用方会以为
            # 这条设定不允许被质疑。
            assert "用户决定" in message
        finally:
            db.close()

    def test_imported_can_still_be_edited_by_user(self, tmp_path: Path) -> None:
        """挡的是「推理改写用户」，不是「用户改自己的」。"""
        db, manager, project_id = self._setup(tmp_path)
        try:
            asset_id = manager.create_asset(
                project_id=project_id, asset_type="world_rule",
                name="用户写的", payload={"v": 1}, origin="imported",
            )
            manager.update_asset(
                asset_id, payload={"v": 2}, origin="user_edited",
                confirmed_by="user", reason="用户自己改的",
            )
            assert db.query_scalar(
                "SELECT origin FROM bible_assets WHERE asset_id = ?", (asset_id,)
            ) == "user_edited"
        finally:
            db.close()

    def test_inference_across_projects_is_rejected(self, tmp_path: Path) -> None:
        """跨项目推导等于拿另一本书的设定当依据，一定是 bug。"""
        db, manager, project_id = self._setup(tmp_path)
        try:
            other_project = make_project(db, title="另一本书")
            foreign = manager.create_asset(
                project_id=other_project, asset_type="world_rule",
                name="别的书的规则", payload={}, origin="imported",
            )
            with pytest.raises(AssetOriginError) as excinfo:
                manager.create_asset(
                    project_id=project_id, asset_type="world_rule",
                    name="跨项目推理", payload={}, origin="inferred",
                    inferred_from=[foreign],
                )
            assert "跨项目" in str(excinfo.value)
        finally:
            db.close()

    def test_rejected_source_cannot_be_used_as_basis(self, tmp_path: Path) -> None:
        """已被拒绝 / 删除的条目不能当推理基础。"""
        db, manager, project_id = self._setup(tmp_path)
        try:
            source = manager.create_asset(
                project_id=project_id, asset_type="world_rule",
                name="将被拒绝", payload={}, origin="imported",
            )
            manager.reject_asset(source, reason="不要了", confirmed_by="user")
            with pytest.raises(AssetOriginError) as excinfo:
                manager.create_asset(
                    project_id=project_id, asset_type="world_rule",
                    name="基于被拒条目", payload={}, origin="inferred",
                    inferred_from=[source],
                )
            assert "拒绝" in str(excinfo.value) or "删除" in str(excinfo.value)
        finally:
            db.close()


class TestCognitionMarkerAtStateManager:
    """主角认知标记必须在写入那一刻记录，不得事后推断。"""

    @staticmethod
    def _setup(tmp_path: Path, name: str = "w24_cognition.db"):
        db = make_test_db(tmp_path, name)
        return db, StateManager(db), make_project(db)

    def test_marker_defaults_to_null_meaning_unknown(self, tmp_path: Path) -> None:
        db, manager, project_id = self._setup(tmp_path)
        try:
            asset_id = manager.create_asset(
                project_id=project_id, asset_type="faction",
                name="反派势力的谋划", payload={},
            )
            assert db.query_scalar(
                "SELECT protagonist_knows_from_chapter FROM bible_assets "
                "WHERE asset_id = ?",
                (asset_id,),
            ) is None
        finally:
            db.close()

    def test_marker_records_chapter_at_write_time(self, tmp_path: Path) -> None:
        db, manager, project_id = self._setup(tmp_path)
        try:
            asset_id = manager.create_asset(
                project_id=project_id, asset_type="character",
                name="师父的真实身份", payload={},
                protagonist_knows_from_chapter=12,
            )
            assert db.query_scalar(
                "SELECT protagonist_knows_from_chapter FROM bible_assets "
                "WHERE asset_id = ?",
                (asset_id,),
            ) == 12
        finally:
            db.close()

    def test_marker_answers_whether_protagonist_knows_at_chapter_n(
        self, tmp_path: Path
    ) -> None:
        """字段形状必须能回答「第 N 章时主角是否已知」。

        这是选整数而不是布尔的唯一理由（增补文档附录 A.2）。
        """
        db, manager, project_id = self._setup(tmp_path)
        try:
            known_from_12 = manager.create_asset(
                project_id=project_id, asset_type="character",
                name="第 12 章才知道的事", payload={},
                protagonist_knows_from_chapter=12,
            )
            never_known = manager.create_asset(
                project_id=project_id, asset_type="faction",
                name="主角始终不知道的事", payload={},
            )

            def known_at(chapter: int) -> set[str]:
                rows = db.query_all(
                    """
                    SELECT asset_id FROM bible_assets
                    WHERE project_id = ?
                      AND protagonist_knows_from_chapter IS NOT NULL
                      AND protagonist_knows_from_chapter <= ?
                    """,
                    (project_id, chapter),
                )
                return {row["asset_id"] for row in rows}

            assert known_at(11) == set()
            assert known_at(12) == {known_from_12}
            assert known_at(50) == {known_from_12}
            # NULL 的条目在任何章节都不进主角视角。
            assert never_known not in known_at(999)
        finally:
            db.close()

    def test_marker_can_be_updated_with_explicit_switch(self, tmp_path: Path) -> None:
        """None 有两种含义（不改 / 改成未知），必须靠显式开关区分。"""
        db, manager, project_id = self._setup(tmp_path)
        try:
            asset_id = manager.create_asset(
                project_id=project_id, asset_type="character",
                name="X", payload={"v": 1},
                protagonist_knows_from_chapter=5,
            )

            # 不带开关：认知字段保持不变。
            manager.update_asset(asset_id, payload={"v": 2})
            assert db.query_scalar(
                "SELECT protagonist_knows_from_chapter FROM bible_assets "
                "WHERE asset_id = ?", (asset_id,),
            ) == 5

            # 带开关传 None：显式改成「主角未知」。
            manager.update_asset(
                asset_id, set_protagonist_knows=True,
                protagonist_knows_from_chapter=None,
            )
            assert db.query_scalar(
                "SELECT protagonist_knows_from_chapter FROM bible_assets "
                "WHERE asset_id = ?", (asset_id,),
            ) is None
        finally:
            db.close()
