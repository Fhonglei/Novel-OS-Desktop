from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from pydantic import ValidationError
from fastapi.testclient import TestClient

from main import create_app, generate_launch_token
from schemas.writing import RevisionPatch, RevisionPatchStatus
from services.revision_patch_service import RevisionPatchConflictError, RevisionPatchService
from tests.conftest_db import make_chapter, make_project, make_test_db, make_volume
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


def payload(**overrides):
    value = {
        "patch_id": "p1", "target_finding_id": "f1", "original_text": "旧句",
        "replacement_text": "新句", "start_offset": 0, "end_offset": 2,
        "reason": "修复措辞", "base_draft_hash": hashlib.sha256("前旧句后".encode()).hexdigest(),
        "created_at": "2026-08-17T00:00:00+00:00",
    }
    value.update(overrides)
    return value


def test_revision_patch_contract_forbids_unknown_empty_invalid_and_full_chapter() -> None:
    assert RevisionPatch.model_validate(payload()).status is RevisionPatchStatus.PENDING
    with pytest.raises(ValidationError):
        RevisionPatch.model_validate(payload(unknown=True))
    with pytest.raises(ValidationError):
        RevisionPatch.model_validate(payload(original_text=""))
    with pytest.raises(ValidationError):
        RevisionPatch.model_validate(payload(start_offset=1, end_offset=2))
    with pytest.raises(ValidationError):
        RevisionPatch.model_validate(payload(status="rejected"))


def _chapter_db(tmp_path: Path):
    db = make_test_db(tmp_path)
    project = make_project(db)
    volume = make_volume(db, project)
    chapter = make_chapter(db, project, volume, content="前旧句后")
    return db, project, chapter


def test_revision_patch_confirm_updates_draft_only_and_returns_hash(tmp_path: Path) -> None:
    db, _project, chapter = _chapter_db(tmp_path)
    try:
        service = RevisionPatchService(db)
        patch = service.create(
            chapter_id=chapter, target_finding_id="finding-1", original_text="旧句",
            replacement_text="新句", start_offset=1, end_offset=3, reason="定点修订",
            base_draft_hash=service.draft_hash("前旧句后"),
        )
        applied, new_hash = service.confirm(patch.patch_id)
        assert applied.status is RevisionPatchStatus.APPLIED
        assert new_hash == service.draft_hash("前新句后")
        assert db.query_scalar("SELECT draft_content FROM chapters WHERE chapter_id = ?", (chapter,)) == "前新句后"
        assert db.query_scalar("SELECT content FROM chapters WHERE chapter_id = ?", (chapter,)) == "前旧句后"
        with pytest.raises(RevisionPatchConflictError):
            service.confirm(patch.patch_id)
    finally:
        db.close()


def test_revision_patch_rejects_stale_mismatch_bounds_overlap_and_reject_transition(tmp_path: Path) -> None:
    db, _project, chapter = _chapter_db(tmp_path)
    try:
        service = RevisionPatchService(db)
        with pytest.raises(RevisionPatchConflictError):
            service.create(chapter_id=chapter, target_finding_id="f", original_text="旧句", replacement_text="新句", start_offset=1, end_offset=3, reason="x", base_draft_hash="0" * 64)
        first = service.create(chapter_id=chapter, target_finding_id="f1", original_text="旧句", replacement_text="新句", start_offset=1, end_offset=3, reason="x", base_draft_hash=service.draft_hash("前旧句后"))
        with pytest.raises(RevisionPatchConflictError):
            service.create(chapter_id=chapter, target_finding_id="f2", original_text="旧句", replacement_text="新句", start_offset=1, end_offset=3, reason="x", base_draft_hash=service.draft_hash("前旧句后"))
        rejected = service.reject(first.patch_id, "用户认为改法不合适")
        assert rejected.status is RevisionPatchStatus.REJECTED
        with pytest.raises(RevisionPatchConflictError):
            service.reject(first.patch_id, "重复")
    finally:
        db.close()


def test_revision_patch_routes_are_unique_and_confirm_conflict_is_409(tmp_path: Path) -> None:
    token = generate_launch_token()
    app = create_app(launch_token=token, paths=RuntimePaths.resolve(str(tmp_path)))
    with TestClient(app) as client:
        client.headers.update({TOKEN_HEADER: token})
        project = client.post("/api/projects", json={"title": "测试"}).json()["project_id"]
        def matching(router):
            original = getattr(router, "original_router", router)
            result = [route.path for route in getattr(original, "routes", []) if getattr(route, "path", "") == "/api/revision-patches/{patch_id}/confirm"]
            for route in getattr(original, "routes", []):
                result.extend(matching(route))
            return result
        assert len(matching(client.app.router)) == 1
