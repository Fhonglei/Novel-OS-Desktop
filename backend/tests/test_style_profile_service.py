from __future__ import annotations

from pathlib import Path

from services.style_profile_service import StyleProfileService
from tests.conftest_db import make_project, make_test_db

SAMPLE = "林烬推开门，雨水沿着剑鞘滑落。他看见院中没人，便放慢脚步。\n\n“你来了？”她问。林烬没有回答，只握紧了剑。"


def test_style_profile_service_saves_canon_versions(tmp_path: Path) -> None:
    db = make_test_db(tmp_path)
    try:
        project_id = make_project(db)
        service = StyleProfileService(db)
        first = service.distill_and_save(project_id, SAMPLE)
        second = service.distill_and_save(project_id, SAMPLE, tolerance={"syntax.dialogue_ratio": 0.3})
        assert first.source_type.value == "self_written"
        assert second.version == 2
        assert service.current(project_id).version == 2
        assert db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE asset_type='style_profile' AND status='canon'") == 2
    finally:
        db.close()


def test_preview_does_not_write_and_versions_keep_source_notes(tmp_path: Path) -> None:
    db = make_test_db(tmp_path)
    try:
        project_id = make_project(db)
        service = StyleProfileService(db)
        preview = service.preview(project_id, SAMPLE, source_note="第三章本人手稿")
        assert preview.source_note == "第三章本人手稿"
        assert service.current(project_id) is None
        assert db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE asset_type='style_profile'") == 0

        service.distill_and_save(project_id, SAMPLE, source_note="第三章本人手稿")
        service.distill_and_save(project_id, SAMPLE, source_note="第五章本人手稿")
        records = service.versions(project_id)
        assert [profile.version for _, profile in records] == [2, 1]
        assert [profile.source_note for _, profile in records] == ["第五章本人手稿", "第三章本人手稿"]
        assert len({asset_id for asset_id, _ in records}) == 2
    finally:
        db.close()
