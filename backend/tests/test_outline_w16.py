from __future__ import annotations

import json
from pathlib import Path

import pytest

from database.repositories import BibleRepository, ChapterRepository
from database.state_manager import CanonWriteError, StateManager
from schemas.bible import OutlineLevel
from schemas.outline import (
    NarrativeLineLinkInput,
    OutlineDraft,
    OutlinePatch,
    OutlinePatchItem,
    OutlinePatchOperation,
)
from services.narrative_line_service import NarrativeLineService
from services.outline_service import OutlineService
from tests.conftest_db import make_asset, make_project, make_test_db


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


def patch(project_id: str, *, level: str = "chapter", status: str = "plan", line_id: str | None = None) -> OutlinePatch:
    draft = OutlineDraft(
        level=level, name="第1章纲", content="完成初次冲突",
        covers_from=1, covers_to=1,
        narrative_lines=[NarrativeLineLinkInput(line_asset_id=line_id)] if line_id else [],
    )
    item = OutlinePatchItem(operation=OutlinePatchOperation.CREATE, draft=draft, target_status=status)
    return OutlinePatch(patch_id="patch-1", project_id=project_id, items=[item], reason="用户确认测试")


def test_levels_are_exact_and_main_line_is_not_outline_level():
    assert {level.value for level in OutlineLevel} == {"volume", "near_term", "chapter"}
    with pytest.raises(ValueError, match="单章纲"):
        OutlineDraft(level="chapter", name="x", content="x", covers_from=1, covers_to=2)
    with pytest.raises(ValueError, match="近纲"):
        OutlineDraft(level="near_term", name="x", content="x")


def test_pending_cannot_apply_and_confirmed_writes_projection(db):
    project_id = make_project(db)
    line_id = make_asset(db, project_id, asset_type="narrative_line", name="主线",
                         payload={"line_type": "main", "state": "active", "stall_threshold": 2})
    state = StateManager(db)
    service = OutlineService(BibleRepository(db), state)
    proposal = service.create_proposal(patch(project_id, line_id=line_id))
    request_id = proposal.patch.request_id
    assert request_id
    with pytest.raises(CanonWriteError, match="confirmed"):
        service.apply_confirmed_proposal(request_id)
    state.confirm_action_request(request_id)
    assets = service.apply_confirmed_proposal(request_id)
    assert len(assets) == 1
    row = db.query_one("SELECT status, asset_type FROM bible_assets WHERE asset_id=?", (assets[0],))
    assert row["status"] == "plan" and row["asset_type"] == "outline"
    projection = db.query_one("SELECT revision FROM outline_asset_projections WHERE asset_id=?", (assets[0],))
    assert projection["revision"] == 1
    link = db.query_one("SELECT line_asset_id FROM outline_narrative_line_links WHERE outline_id=(SELECT outline_id FROM outline_asset_projections WHERE asset_id=?)", (assets[0],))
    assert link["line_asset_id"] == line_id
    assert db.query_one("SELECT line_id FROM narrative_lines WHERE line_id=?", (line_id,)) is not None
    assert BibleRepository(db).list_generation_visible(project_id, "outline")
    assert not BibleRepository(db).list_canon(project_id, "outline")


@pytest.mark.parametrize("status", ["rejected", "executed"])
def test_terminal_request_cannot_apply(db, status):
    project_id = make_project(db)
    state = StateManager(db)
    service = OutlineService(BibleRepository(db), state)
    request_id = service.create_proposal(patch(project_id)).patch.request_id
    if status == "rejected":
        state.reject_action_request(request_id, reason="不采用")
    else:
        state.confirm_action_request(request_id)
        # 不伪造写入，先确认再标记执行会保持没有 Canon 资产。
        state.mark_action_request_executed(request_id, result_ref=None, result_note="测试终止")
    with pytest.raises(CanonWriteError):
        service.apply_confirmed_proposal(request_id)
    assert db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE project_id=? AND asset_type='outline'", (project_id,)) == 0


def test_canon_in_payload_is_rejected(db):
    project_id = make_project(db)
    draft = OutlineDraft(level="chapter", name="x", content="x", covers_from=1, covers_to=1)
    item = OutlinePatchItem.model_construct(operation="create", draft=draft, target_status="canon")
    raw = OutlinePatch.model_construct(patch_id="p", project_id=project_id, items=[item], reason="x")
    with pytest.raises(CanonWriteError, match="Canon"):
        StateManager(db).create_outline_patch_proposal(raw)


def test_stall_alert_threshold_is_strictly_exceeded(db):
    project_id = make_project(db)
    make_asset(db, project_id, asset_type="narrative_line", name="停滞线",
               payload={"line_type": "main", "state": "active", "last_active_chapter": 3, "stall_threshold": 2},
               status="plan")
    report = NarrativeLineService(BibleRepository(db), ChapterRepository(db)).stalled_lines(project_id, current_chapter=5)
    assert report.alerts == []
    report = NarrativeLineService(BibleRepository(db), ChapterRepository(db)).stalled_lines(project_id, current_chapter=6)
    assert len(report.alerts) == 1
    assert "停滞阈值" in report.alerts[0].message


def test_proposal_is_traceable(db):
    project_id = make_project(db)
    state = StateManager(db)
    request_id = state.create_outline_patch_proposal(patch(project_id))
    row = db.query_one("SELECT request_id, patch_json, applied_at FROM outline_patch_proposals WHERE patch_id='patch-1'")
    assert row["request_id"] == request_id and row["applied_at"] is None
    assert json.loads(row["patch_json"])["requires_user_confirm"] is True
