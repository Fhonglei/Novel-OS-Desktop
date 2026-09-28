"""滚动近纲更新（规格第 13 章、7.1、12.3）。

服务层决定范围：最大已提交章节 + 1 起，固定覆盖未来 5 章；Agent 仅产出
Patch 内容。更新始终先成为 pending 提案，确认后才经 StateManager 原子写入。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from database.repositories import BibleRepository
from database.state_manager import CanonWriteError, StateManager
from schemas.outline import OutlinePatch
from services.outline_director_service import OutlineDirectorError
from tests.conftest_db import make_chapter, make_project, make_test_db, make_volume
from tests.conftest_outline import (
    ContextStub,
    FakeDirectorAgent,
    apply_now,
    create_outline_patch,
    make_director_service,
    make_outline_service,
    update_outline_patch,
)


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


def committed_chapters(db, project_id: str, numbers: list[int]) -> None:
    volume_id = make_volume(db, project_id)
    for number in numbers:
        make_chapter(db, project_id, volume_id, number=number, content=f"第 {number} 章正文", status="committed")


def existing_near_term(db, project_id: str, *, covers=(1, 5), content="旧近纲") -> tuple[str, StateManager]:
    service, state = make_outline_service(db)
    asset_id = apply_now(service, state, create_outline_patch(
        project_id, patch_id=f"seed-{covers[0]}-{covers[1]}", covers=covers, content=content
    ))[0]
    return asset_id, state


class TestRollingNearTermRange:
    def test_service_calculates_future_window_from_committed_chapter(self, db) -> None:
        project_id = make_project(db)
        committed_chapters(db, project_id, [1, 2, 3])
        asset_id, _ = existing_near_term(db, project_id, covers=(4, 8))
        patch = update_outline_patch(
            project_id, asset_id, expected_revision=1, covers=(4, 8),
            content="基于前三章正文的滚动近纲"
        )
        agent = FakeDirectorAgent(patch)
        context = ContextStub()
        service = make_director_service(db, agent, context=context)

        proposal = service.propose_rolling_near_term_update(project_id)

        task = agent.tasks[0]
        assert task.required_level.value == "near_term"
        assert (task.covers_from, task.covers_to) == (4, 8)
        assert task.completed_chapters == [1, 2, 3]
        assert proposal.patch.request_id
        assert db.query_scalar(
            "SELECT status FROM chat_action_requests WHERE request_id=?", (proposal.patch.request_id,)
        ) == "pending"
        # 提案未确认时，原大纲与 revision 都不动。
        assert db.query_scalar(
            "SELECT revision FROM outline_asset_projections WHERE asset_id=?", (asset_id,)
        ) == 1
        assert "旧近纲" in db.query_scalar("SELECT content FROM outlines WHERE project_id=?", (project_id,))

    def test_empty_project_starts_at_one_to_five(self, db) -> None:
        project_id = make_project(db)
        asset_id, _ = existing_near_term(db, project_id, covers=(1, 5))
        agent = FakeDirectorAgent(update_outline_patch(
            project_id, asset_id, expected_revision=1, covers=(1, 5)
        ))
        service = make_director_service(db, agent)

        service.propose_rolling_near_term_update(project_id)

        assert (agent.tasks[0].covers_from, agent.tasks[0].covers_to) == (1, 5)
        assert agent.tasks[0].completed_chapters == []

    def test_sparse_committed_chapters_advance_from_highest(self, db) -> None:
        """范围取最大已提交章节，不依赖章节表是否连续。"""
        project_id = make_project(db)
        committed_chapters(db, project_id, [1, 3, 7])
        asset_id, _ = existing_near_term(db, project_id, covers=(8, 12))
        agent = FakeDirectorAgent(update_outline_patch(
            project_id, asset_id, expected_revision=1, covers=(8, 12)
        ))
        service = make_director_service(db, agent)

        service.propose_rolling_near_term_update(project_id)

        assert (agent.tasks[0].covers_from, agent.tasks[0].covers_to) == (8, 12)
        assert agent.tasks[0].completed_chapters == [1, 3, 7]


class TestRollingNearTermGuards:
    def test_create_operation_is_rejected(self, db) -> None:
        project_id = make_project(db)
        asset_id, _ = existing_near_term(db, project_id)
        # 故意给 create：范围对了也不行，必须带 expected_revision 的 update。
        patch = create_outline_patch(project_id, patch_id="bad-create", covers=(1, 5))
        agent = FakeDirectorAgent(patch)
        service = make_director_service(db, agent)

        with pytest.raises(OutlineDirectorError, match="只允许 update"):
            service.propose_rolling_near_term_update(project_id)
        assert db.query_scalar("SELECT COUNT(*) FROM outline_patch_proposals WHERE patch_id='bad-create'") == 0
        assert asset_id

    def test_create_is_allowed_when_no_near_term_exists_in_window(self, db) -> None:
        """范围内一条近纲都没有：只能 create。

        2026-09-29 真实整章实测：前端从未调用「生成前 5 章近纲」，正常使用时近纲
        不存在，于是提交后闭环第 9 项每次都以「只允许 update」失败。
        """
        project_id = make_project(db)
        committed_chapters(db, project_id, [1])
        patch = create_outline_patch(project_id, patch_id="fresh-create", covers=(2, 6))
        service = make_director_service(db, FakeDirectorAgent(patch))

        service.propose_rolling_near_term_update(project_id)

        assert db.query_scalar(
            "SELECT COUNT(*) FROM outline_patch_proposals WHERE patch_id='fresh-create'"
        ) == 1

    def test_non_overlapping_old_near_term_does_not_block_create(self, db) -> None:
        project_id = make_project(db)
        existing_near_term(db, project_id, covers=(1, 5))
        committed_chapters(db, project_id, [1, 2, 3, 4, 5])
        patch = create_outline_patch(project_id, patch_id="next-window", covers=(6, 10))
        service = make_director_service(db, FakeDirectorAgent(patch))

        service.propose_rolling_near_term_update(project_id)

        assert db.query_scalar(
            "SELECT COUNT(*) FROM outline_patch_proposals WHERE patch_id='next-window'"
        ) == 1

    def test_out_of_window_range_is_rejected(self, db) -> None:
        project_id = make_project(db)
        committed_chapters(db, project_id, [1, 2])
        asset_id, _ = existing_near_term(db, project_id, covers=(3, 7))
        agent = FakeDirectorAgent(update_outline_patch(
            project_id, asset_id, expected_revision=1, covers=(3, 8)
        ))
        service = make_director_service(db, agent)

        with pytest.raises(OutlineDirectorError, match="只允许第 3 到 7 章"):
            service.propose_rolling_near_term_update(project_id)

    def test_committed_chapter_protection_in_service(self, db) -> None:
        project_id = make_project(db)
        committed_chapters(db, project_id, [1, 2])
        asset_id, _ = existing_near_term(db, project_id, covers=(1, 5))
        agent = FakeDirectorAgent(update_outline_patch(
            project_id, asset_id, expected_revision=1, covers=(1, 5)
        ))
        service = make_director_service(db, agent)

        with pytest.raises(OutlineDirectorError, match="已提交章节"):
            service.propose_rolling_near_term_update(project_id)

    def test_committed_chapter_protection_in_state_manager(self, db) -> None:
        """即使绕过服务层直接造 confirmed 提案，StateManager 仍会拒绝。"""
        project_id = make_project(db)
        committed_chapters(db, project_id, [1])
        asset_id, state = existing_near_term(db, project_id, covers=(1, 5))
        service, _ = make_outline_service(db)
        request_id = service.create_proposal(update_outline_patch(
            project_id, asset_id, expected_revision=1, covers=(1, 5)
        )).patch.request_id
        state.confirm_action_request(request_id)

        with pytest.raises(CanonWriteError, match="已提交章节"):
            service.apply_confirmed_proposal(request_id)
        assert db.query_scalar(
            "SELECT revision FROM outline_asset_projections WHERE asset_id=?", (asset_id,)
        ) == 1
        assert db.query_scalar(
            "SELECT applied_at FROM outline_patch_proposals WHERE request_id=?", (request_id,)
        ) is None

    def test_stale_revision_is_rejected_and_requires_refresh(self, db) -> None:
        project_id = make_project(db)
        asset_id, state = existing_near_term(db, project_id, covers=(1, 5))
        service, _ = make_outline_service(db)
        # 先正常更新到 revision=2。
        apply_now(service, state, update_outline_patch(
            project_id, asset_id, expected_revision=1, covers=(1, 5), patch_id="advance"
        ))
        # 之后还以 revision=1 生成提案。
        request_id = service.create_proposal(update_outline_patch(
            project_id, asset_id, expected_revision=1, covers=(1, 5), patch_id="stale"
        )).patch.request_id
        state.confirm_action_request(request_id)

        with pytest.raises(CanonWriteError, match="刷新"):
            service.apply_confirmed_proposal(request_id)
        assert db.query_scalar(
            "SELECT revision FROM outline_asset_projections WHERE asset_id=?", (asset_id,)
        ) == 2


class TestRollingNearTermConfirmationAndProjection:
    def test_unconfirmed_roll_has_no_effect(self, db) -> None:
        project_id = make_project(db)
        asset_id, state = existing_near_term(db, project_id, covers=(1, 5), content="旧内容")
        patch = update_outline_patch(
            project_id, asset_id, expected_revision=1, covers=(1, 5), content="新内容"
        )
        agent = FakeDirectorAgent(patch)
        service = make_director_service(db, agent)

        proposal = service.propose_rolling_near_term_update(project_id)

        with pytest.raises(CanonWriteError, match="confirmed"):
            make_outline_service(db)[0].apply_confirmed_proposal(proposal.patch.request_id)
        assert db.query_scalar("SELECT content FROM outlines WHERE project_id=?", (project_id,)) == "旧内容"
        assert db.query_scalar(
            "SELECT revision FROM outline_asset_projections WHERE asset_id=?", (asset_id,)
        ) == 1
        assert state

    def test_confirmed_roll_updates_revision_and_projection_atomically(self, db) -> None:
        project_id = make_project(db)
        asset_id, state = existing_near_term(db, project_id, covers=(1, 5), content="旧内容")
        line_id = None
        patch = update_outline_patch(
            project_id, asset_id, expected_revision=1, covers=(1, 5), content="基于正文的新内容",
            line_ids=[]
        )
        agent = FakeDirectorAgent(patch)
        director = make_director_service(db, agent)

        proposal = director.propose_rolling_near_term_update(project_id)
        state.confirm_action_request(proposal.patch.request_id)
        result = make_outline_service(db)[0].apply_confirmed_proposal(proposal.patch.request_id)

        assert result == [asset_id]
        payload = json.loads(db.query_scalar("SELECT payload FROM bible_assets WHERE asset_id=?", (asset_id,)))
        assert payload["content"] == "基于正文的新内容"
        assert payload["revision"] == 2
        row = db.query_one(
            """SELECT p.revision AS projection_revision, o.revision AS outline_revision, o.content
               FROM outline_asset_projections p JOIN outlines o ON o.outline_id=p.outline_id
               WHERE p.asset_id=?""", (asset_id,)
        )
        assert (row["projection_revision"], row["outline_revision"]) == (2, 2)
        assert row["content"] == "基于正文的新内容"
        assert make_outline_service(db)[0].validate_projection_consistency(project_id).consistent
        assert db.query_scalar(
            "SELECT applied_at FROM outline_patch_proposals WHERE request_id=?", (proposal.patch.request_id,)
        ) is not None
        assert line_id is None

    def test_task_contains_stall_alerts_for_agent_to_advance(self, db) -> None:
        """停滞线是结构化输入，滚动近纲的目标文案也明确要求推进。"""
        project_id = make_project(db)
        asset_id, _ = existing_near_term(db, project_id, covers=(1, 5))
        # 创建 active 线并重建投影，确保编排前一致。
        from tests.conftest_db import make_asset
        line_id = make_asset(db, project_id, asset_type="narrative_line", name="停滞支线",
                              payload={"line_type": "sub", "state": "active",
                                       "last_active_chapter": 1, "stall_threshold": 1}, status="plan")
        StateManager(db).rebuild_narrative_line_projections(project_id)
        committed_chapters(db, project_id, [3])
        # 最高提交章为 3，滚动窗口应是 4-8；更新的目标资产也覆盖这个窗口。
        # 重新建一个可更新近纲，避免碰到已提交的 1-5。
        service, state = make_outline_service(db)
        future_asset = apply_now(service, state, create_outline_patch(
            project_id, patch_id="future", covers=(4, 8))) [0]
        patch = update_outline_patch(
            project_id, future_asset, expected_revision=1, covers=(4, 8), line_ids=[line_id]
        )
        agent = FakeDirectorAgent(patch)
        director = make_director_service(db, agent)

        director.propose_rolling_near_term_update(project_id)

        assert agent.alerts[0][0].line_asset_id == line_id
        assert "停滞" in agent.alerts[0][0].message
        assert "必须推进所有停滞叙事线" in agent.tasks[0].objective
        assert asset_id


class TestRollingPathStaysLayered:
    def test_agent_does_not_import_database(self) -> None:
        """滚动范围计算留在 service，Agent 仍没有数据库依赖。"""
        source = Path(__file__).resolve().parent.parent / "agents" / "outline_director.py"
        text = source.read_text(encoding="utf-8")
        assert "from database" not in text
        assert "import database" not in text

    def test_service_not_agent_contains_range_calculation(self) -> None:
        service_text = (Path(__file__).resolve().parent.parent / "services" / "outline_director_service.py").read_text(
            encoding="utf-8"
        )
        assert "propose_rolling_near_term_update" in service_text
        assert "max(completed)" in service_text
