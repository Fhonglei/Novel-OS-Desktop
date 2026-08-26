from __future__ import annotations

from pathlib import Path

from database.connection import Database
from database.connection import Database
from database.migrations.runner import migrate
from database.state_manager import new_id, utcnow_iso
from database.state_manager import new_id, utcnow_iso
from schemas.craft_reference import CraftReference
from services.craft_reference_service import CraftReferenceService
from tests.conftest_db import make_project, make_test_db


def test_hook_threshold_uses_reference_then_explicit_default(tmp_path: Path) -> None:
    db = make_test_db(tmp_path)
    try:
        project_id = make_project(db)
        service = CraftReferenceService(db)
        default = service.hook_threshold(project_id)
        assert default.value == 3
        assert default.source == "explicit_default"
        assert "默认值" in default.reason
        service.save(project_id, CraftReference.model_validate({"hook": {"max_same_type_streak": 2}}))
        configured = service.hook_threshold(project_id)
        assert configured.value == 2
        assert configured.source == "craft_reference"
    finally:
        db.close()


def test_craft_reference_migration_preserves_existing_rows_and_fk(tmp_path: Path) -> None:
    db = Database(tmp_path / "migration.db")
    try:
        applied_before = migrate(db, target_version=9)
        assert applied_before and applied_before[-1].version == 9
        project_id = make_project(db)
        asset_id = new_id()
        now = utcnow_iso()
        old_payload = '{"identity":"旧角色"}'
        db.execute(
            "INSERT INTO bible_assets (asset_id, project_id, asset_type, name, payload, status, created_at, updated_at) VALUES (?, ?, 'character', '角色', ?, 'canon', ?, ?)",
            (asset_id, project_id, old_payload, now, now),
        )
        assert db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE asset_id = ?", (asset_id,)) == 1

        applied_after = migrate(db, target_version=10)
        assert applied_after and applied_after[-1].version == 10
        row = db.query_one("SELECT payload FROM bible_assets WHERE asset_id = ?", (asset_id,))
        assert row["payload"] == old_payload
        db.execute(
            "INSERT INTO bible_assets (asset_id, project_id, asset_type, name, payload, status, created_at, updated_at) VALUES (?, ?, 'craft_reference', '基线', '{}', 'canon', ?, ?)",
            (new_id(), project_id, now, now),
        )
        assert db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE asset_type = 'craft_reference'") == 1
        indexes = {row["name"] for row in db.query_all("PRAGMA index_list('bible_assets')")}
        assert "idx_bible_project_type_status" in indexes
        assert db.query_scalar("SELECT COUNT(*) FROM active_bible_assets") == 2
        assert db.query_scalar("PRAGMA foreign_keys") == 1
        assert db.query_scalar("PRAGMA foreign_key_check") is None
        assert db.integrity_check() == []
    finally:
        db.close()
