"""冷启动第 5/6 步提案入口专项测试。

服务层负责确定性边界：第一卷只能是 volume；前五章只能是 1--5 的
near_term。Fake Agent 只返回结构化 OutlinePatch，不发网络。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from database.state_manager import StateManager
from schemas.outline import OutlinePatch
from services.coldstart_service import NEAR_TERM_CHAPTER_COUNT
from services.outline_director_service import (
    OutlineDirectorError,
    OutlineGenerationBlocked,
)
from tests.conftest_db import make_project, make_test_db
from tests.conftest_outline import ContextStub, FakeDirectorAgent, make_director_service


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


def make_service(db, patch: OutlinePatch):
    """组装编排服务。

    六个依赖的手工组装已收敛到 `tests.conftest_outline`，语义与原实现一致：
    同一套 Repository / StateManager / ContextStub / Fake Agent。
    """
    agent = FakeDirectorAgent(patch)
    context = ContextStub()
    service = make_director_service(db, agent, context=context)
    return service, agent, context, StateManager(db)


def patch_for(project_id: str, *, level: str, covers=None, volume_number=None,
              patch_id="patch-coldstart") -> OutlinePatch:
    draft = {
        "level": level,
        "name": "第一卷卷纲" if level == "volume" else "第 1 到 5 章近纲",
        "content": "从处境到转折。",
        "beats": ["确立处境", "形成转折"],
        "narrative_lines": [],
    }
    if covers:
        draft.update({"covers_from": covers[0], "covers_to": covers[1]})
    if volume_number is not None:
        draft["volume_number"] = volume_number
    return OutlinePatch(
        patch_id=patch_id,
        project_id=project_id,
        items=[{"operation": "create", "draft": draft, "target_status": "plan"}],
        reason="冷启动提案",
    )


class TestColdstartStep5:
    def test_only_volume_and_first_volume_are_allowed(self, db):
        project_id = make_project(db)
        patch = patch_for(project_id, level="volume", volume_number=1)
        service, agent, context, state = make_service(db, patch)

        proposal = service.propose_first_volume_outline(project_id)

        assert proposal.patch.request_id
        assert proposal.patch.items[0].draft.level.value == "volume"
        assert proposal.patch.items[0].draft.volume_number == 1
        assert proposal.patch.items[0].target_status.value == "plan"
        assert db.query_scalar(
            "SELECT status FROM chat_action_requests WHERE request_id=?",
            (proposal.patch.request_id,),
        ) == "pending"
        assert db.query_scalar(
            "SELECT COUNT(*) FROM bible_assets WHERE project_id=? AND asset_type='outline'",
            (project_id,),
        ) == 0
        assert agent.tasks[0].required_level.value == "volume"
        assert agent.tasks[0].volume_number == 1
        assert context.calls[0]["agent_id"] == "outline_director"

    def test_near_term_from_agent_is_rejected_by_step5(self, db):
        project_id = make_project(db)
        service, _, _, _ = make_service(
            db, patch_for(project_id, level="near_term", covers=(1, 5))
        )
        with pytest.raises(OutlineDirectorError, match="只允许「volume」"):
            service.propose_first_volume_outline(project_id)
        assert db.query_scalar(
            "SELECT COUNT(*) FROM outline_patch_proposals WHERE project_id=?", (project_id,)
        ) == 0


class TestColdstartStep6:
    def test_only_near_term_1_to_5_is_allowed(self, db):
        project_id = make_project(db)
        patch = patch_for(project_id, level="near_term", covers=(1, 5))
        service, agent, context, _ = make_service(db, patch)

        proposal = service.propose_first_near_term_outline(project_id)

        item = proposal.patch.items[0]
        assert item.draft.level.value == "near_term"
        assert (item.draft.covers_from, item.draft.covers_to) == (1, NEAR_TERM_CHAPTER_COUNT)
        assert item.target_status.value == "plan"
        assert agent.tasks[0].required_level.value == "near_term"
        assert (agent.tasks[0].covers_from, agent.tasks[0].covers_to) == (1, 5)
        assert "主角不能提前暴露身份" in agent.contexts[0]
        assert db.query_scalar(
            "SELECT status FROM chat_action_requests WHERE request_id=?",
            (proposal.patch.request_id,),
        ) == "pending"

    @pytest.mark.parametrize(
        "bad_patch",
        [
            {"level": "volume", "covers": None, "volume_number": 1},
            {"level": "near_term", "covers": (1, 8), "volume_number": None},
            {"level": "chapter", "covers": (1, 1), "volume_number": None},
        ],
    )
    def test_step6_rejects_wrong_level_or_range(self, db, bad_patch):
        project_id = make_project(db)
        service, _, _, _ = make_service(
            db,
            patch_for(
                project_id,
                level=bad_patch["level"],
                covers=bad_patch["covers"],
                volume_number=bad_patch["volume_number"],
            ),
        )
        with pytest.raises(OutlineDirectorError):
            service.propose_first_near_term_outline(project_id)
        assert db.query_scalar(
            "SELECT COUNT(*) FROM outline_patch_proposals WHERE project_id=?", (project_id,)
        ) == 0

    def test_pending_proposal_applies_only_after_confirmation_gate(self, db):
        project_id = make_project(db)
        patch = patch_for(project_id, level="near_term", covers=(1, 5))
        service, _, _, state = make_service(db, patch)
        proposal = service.propose_first_near_term_outline(project_id)
        request_id = proposal.patch.request_id

        with pytest.raises(Exception, match="confirmed"):
            service._outlines.apply_confirmed_proposal(request_id)
        assert db.query_scalar(
            "SELECT COUNT(*) FROM bible_assets WHERE project_id=? AND asset_type='outline'",
            (project_id,),
        ) == 0

        state.confirm_action_request(request_id)
        assets = service._outlines.apply_confirmed_proposal(request_id)
        assert len(assets) == 1
        assert db.query_scalar(
            "SELECT status FROM bible_assets WHERE asset_id=?", (assets[0],)
        ) == "plan"

    def test_inconsistent_narrative_projection_blocks_both_steps(self, db):
        project_id = make_project(db)
        # 权威叙事线没有 projection；前置一致性校验必须先挡住 Agent。
        from tests.conftest_db import make_asset
        make_asset(
            db, project_id, asset_type="narrative_line", name="缺投影主线",
            payload={"line_type": "main", "state": "active"}, status="plan",
        )
        patch = patch_for(project_id, level="volume", volume_number=1)
        service, agent, _, _ = make_service(db, patch)
        with pytest.raises(Exception, match="不一致"):
            service.propose_first_volume_outline(project_id)
        assert not agent.tasks

    def test_unknown_project_is_blocked_before_the_agent(self, db):
        patch = patch_for("no-such-project", level="volume", volume_number=1)
        service, agent, _, _ = make_service(db, patch)
        with pytest.raises(OutlineGenerationBlocked, match="不存在"):
            service.propose_first_volume_outline("no-such-project")
        assert not agent.tasks

    def test_stall_alerts_reach_the_agent(self, db):
        """结构化停滞告警必须传给大纲导演（规格 12.3）。"""
        from tests.conftest_db import make_asset
        project_id = make_project(db)
        line_id = make_asset(
            db, project_id, asset_type="narrative_line", name="停滞支线",
            payload={"line_type": "sub", "state": "active",
                     "last_active_chapter": 1, "stall_threshold": 2},
            status="plan",
        )
        patch = patch_for(project_id, level="near_term", covers=(1, 5))
        service, agent, _, state = make_service(db, patch)
        # 先把投影补齐，否则一致性校验会先挡下来。
        state.rebuild_narrative_line_projections(project_id)
        db.execute(
            "UPDATE projects SET current_progress_chapter=? WHERE project_id=?",
            (10, project_id),
        )
        from tests.conftest_db import make_chapter, make_volume
        volume_id = make_volume(db, project_id)
        make_chapter(db, project_id, volume_id, number=8, content="正文", status="committed")

        service.propose_first_near_term_outline(project_id)

        alerts = agent.alerts[0]
        assert len(alerts) == 1
        assert alerts[0].line_asset_id == line_id
        assert alerts[0].inactive_chapters == 7
        assert "停滞阈值" in alerts[0].message
        assert agent.tasks[0].completed_chapters == [8]
