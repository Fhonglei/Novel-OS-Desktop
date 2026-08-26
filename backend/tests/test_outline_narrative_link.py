"""大纲与叙事线联动、停滞告警验收（规格 12.2、12.3、13 章）。

四类容易漏的性质：

1. 停滞告警是**严格超过**阈值才报，且只报进行中的线；
2. 停滞告警作为结构化输入进入大纲导演，不是拼进自然语言里；
3. 确认写入后 `outline_narrative_line_links` 与权威 payload 保持一致，
   关联删除与重建也必须一致；
4. 已完结 / 已废弃 / 暂停 / 未启动的线不误报。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from database.repositories import BibleRepository, ChapterRepository
from database.state_manager import StateManager
from services.narrative_line_service import NarrativeLineService
from tests.conftest_db import make_asset, make_chapter, make_project, make_test_db, make_volume
from tests.conftest_outline import (
    ContextStub,
    FakeDirectorAgent,
    apply_now,
    create_outline_patch,
    make_director_service,
    make_line_service,
    make_outline_service,
    update_outline_patch,
)


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


def line(db, project_id: str, *, name: str, state: str = "active",
         last_active: int | None = None, threshold: int = 10, line_type: str = "sub") -> str:
    return make_asset(
        db, project_id, asset_type="narrative_line", name=name,
        payload={"line_type": line_type, "state": state,
                 "last_active_chapter": last_active, "stall_threshold": threshold},
        status="plan",
    )


def commit_chapter(db, project_id: str, number: int) -> None:
    volume_id = make_volume(db, project_id, number=number, title=f"卷 {number}")
    make_chapter(db, project_id, volume_id, number=number, content="正文", status="committed")


# ======================================================================
# 停滞阈值边界
# ======================================================================


class TestStallThresholdBoundary:
    @pytest.mark.parametrize(
        ("last_active", "threshold", "current", "expect_alert"),
        [
            (3, 2, 5, False),   # 恰好等于阈值：不报
            (3, 2, 6, True),    # 超过一章：报
            (3, 3, 6, False),   # 恰好等于阈值：不报
            (10, 1, 11, False),
            (10, 1, 12, True),
        ],
    )
    def test_alert_only_when_strictly_exceeded(
        self, db, last_active: int, threshold: int, current: int, expect_alert: bool
    ) -> None:
        project_id = make_project(db)
        line(db, project_id, name="边界线", last_active=last_active, threshold=threshold)

        report = make_line_service(db).stalled_lines(project_id, current_chapter=current)

        assert bool(report.alerts) is expect_alert
        if expect_alert:
            alert = report.alerts[0]
            assert alert.inactive_chapters == current - last_active
            assert alert.stall_threshold == threshold
            assert "停滞阈值" in alert.message
            assert "近纲" in alert.suggested_action

    def test_never_active_line_counts_from_zero(self, db) -> None:
        """从未推进过的线：未活跃章数按当前章号算。"""
        project_id = make_project(db)
        line(db, project_id, name="从未推进", last_active=None, threshold=3)

        assert make_line_service(db).stalled_lines(project_id, current_chapter=3).alerts == []
        report = make_line_service(db).stalled_lines(project_id, current_chapter=4)
        assert report.alerts[0].inactive_chapters == 4
        assert report.alerts[0].last_active_chapter is None

    def test_current_chapter_defaults_to_highest_chapter(self, db) -> None:
        project_id = make_project(db)
        line(db, project_id, name="停滞线", last_active=1, threshold=2)
        commit_chapter(db, project_id, 6)

        report = make_line_service(db).stalled_lines(project_id)

        assert report.current_chapter == 6
        assert len(report.alerts) == 1


class TestMultipleAndExemptLines:
    def test_multiple_stalled_lines_are_all_reported(self, db) -> None:
        project_id = make_project(db)
        first = line(db, project_id, name="停滞主线", last_active=1, threshold=2, line_type="main")
        second = line(db, project_id, name="停滞感情线", last_active=2, threshold=1)
        line(db, project_id, name="刚推进过", last_active=9, threshold=5)

        report = make_line_service(db).stalled_lines(project_id, current_chapter=10)

        assert {alert.line_asset_id for alert in report.alerts} == {first, second}
        assert "发现 2 条停滞叙事线" in report.message

    @pytest.mark.parametrize("state", ["not_started", "paused", "closed", "abandoned"])
    def test_non_active_states_never_alert(self, db, state: str) -> None:
        """已完结、已废弃、暂停、未启动都不该误报（规格 12.3 只管进行中的线）。"""
        project_id = make_project(db)
        line(db, project_id, name=f"{state} 线", state=state, last_active=1, threshold=1)

        report = make_line_service(db).stalled_lines(project_id, current_chapter=50)

        assert report.alerts == []
        assert "没有停滞" in report.message

    def test_state_transition_from_active_clears_the_alert(self, db) -> None:
        """线被收束后告警消失——状态推进能被查询正确反映。"""
        project_id = make_project(db)
        line_id = line(db, project_id, name="将被收束", last_active=1, threshold=1)
        assert make_line_service(db).stalled_lines(project_id, current_chapter=20).alerts

        StateManager(db).update_asset(
            line_id,
            payload={"line_type": "sub", "state": "closed",
                     "last_active_chapter": 1, "stall_threshold": 1},
            reason="收束这条线",
        )

        assert make_line_service(db).stalled_lines(project_id, current_chapter=20).alerts == []

    def test_threshold_change_is_reflected_immediately(self, db) -> None:
        project_id = make_project(db)
        line_id = line(db, project_id, name="调阈值", last_active=1, threshold=20)
        assert make_line_service(db).stalled_lines(project_id, current_chapter=10).alerts == []

        StateManager(db).update_asset(
            line_id,
            payload={"line_type": "sub", "state": "active",
                     "last_active_chapter": 1, "stall_threshold": 2},
            reason="调低阈值",
        )

        report = make_line_service(db).stalled_lines(project_id, current_chapter=10)
        assert len(report.alerts) == 1
        assert report.alerts[0].stall_threshold == 2


# ======================================================================
# 告警进入大纲导演
# ======================================================================


class TestStallAlertsReachTheDirector:
    def test_alerts_are_structured_input_for_rolling_update(self, db) -> None:
        project_id = make_project(db)
        line_id = line(db, project_id, name="被遗忘的支线", last_active=1, threshold=1)
        StateManager(db).rebuild_narrative_line_projections(project_id)
        commit_chapter(db, project_id, 3)
        service, state = make_outline_service(db)
        asset_id = apply_now(service, state, create_outline_patch(
            project_id, patch_id="seed-future", covers=(4, 8)))[0]
        agent = FakeDirectorAgent(update_outline_patch(
            project_id, asset_id, expected_revision=1, covers=(4, 8), line_ids=[line_id]))
        director = make_director_service(db, agent, context=ContextStub())

        director.propose_rolling_near_term_update(project_id)

        alerts = agent.alerts[0]
        assert len(alerts) == 1
        # 结构化对象，不是拼好的字符串。
        assert alerts[0].line_asset_id == line_id
        assert alerts[0].stall_threshold == 1
        assert alerts[0].inactive_chapters == 2
        assert "必须推进所有停滞叙事线" in agent.tasks[0].objective

    def test_agent_receives_available_lines_for_linking(self, db) -> None:
        project_id = make_project(db)
        main_line = line(db, project_id, name="主线", last_active=1, threshold=99, line_type="main")
        sub_line = line(db, project_id, name="支线", last_active=1, threshold=99)
        StateManager(db).rebuild_narrative_line_projections(project_id)
        service, state = make_outline_service(db)
        asset_id = apply_now(service, state, create_outline_patch(project_id, patch_id="seed"))[0]
        agent = FakeDirectorAgent(update_outline_patch(
            project_id, asset_id, expected_revision=1, covers=(1, 5)))
        director = make_director_service(db, agent)

        director.propose_rolling_near_term_update(project_id)

        available = [link.line_asset_id for link in agent.tasks[0].narrative_lines]
        assert available[0] == main_line  # 主线优先
        assert set(available) == {main_line, sub_line}


# ======================================================================
# 关联一致性
# ======================================================================


class TestLinkConsistency:
    def test_confirmed_write_keeps_links_and_payload_aligned(self, db) -> None:
        project_id = make_project(db)
        first = line(db, project_id, name="主线", line_type="main")
        second = line(db, project_id, name="感情线")
        service, state = make_outline_service(db)

        asset_id = apply_now(service, state, create_outline_patch(
            project_id, line_ids=[first, second]))[0]

        payload = json.loads(db.query_scalar("SELECT payload FROM bible_assets WHERE asset_id=?", (asset_id,)))
        assert sorted(payload["target_line_asset_ids"]) == sorted([first, second])
        links = {row["line_asset_id"] for row in BibleRepository(db).list_outline_line_links(asset_id)}
        assert links == {first, second}
        # 两条线的运行态投影都被同事务写出。
        assert db.query_scalar("SELECT COUNT(*) FROM narrative_lines WHERE project_id=?", (project_id,)) == 2
        assert service.validate_projection_consistency(project_id).consistent

    def test_link_set_is_replaced_not_accumulated_on_update(self, db) -> None:
        """更新时关联是整体替换：残留的旧关联会让停滞判断依赖不存在的安排。"""
        project_id = make_project(db)
        first = line(db, project_id, name="主线", line_type="main")
        second = line(db, project_id, name="感情线")
        service, state = make_outline_service(db)
        asset_id = apply_now(service, state, create_outline_patch(
            project_id, line_ids=[first, second]))[0]

        apply_now(service, state, update_outline_patch(
            project_id, asset_id, expected_revision=1, line_ids=[second]))

        links = {row["line_asset_id"] for row in BibleRepository(db).list_outline_line_links(asset_id)}
        assert links == {second}
        payload = json.loads(db.query_scalar("SELECT payload FROM bible_assets WHERE asset_id=?", (asset_id,)))
        assert payload["target_line_asset_ids"] == [second]
        assert service.validate_projection_consistency(project_id).consistent

    def test_clearing_all_links_stays_consistent(self, db) -> None:
        project_id = make_project(db)
        first = line(db, project_id, name="主线", line_type="main")
        service, state = make_outline_service(db)
        asset_id = apply_now(service, state, create_outline_patch(project_id, line_ids=[first]))[0]

        apply_now(service, state, update_outline_patch(
            project_id, asset_id, expected_revision=1, line_ids=[]))

        assert BibleRepository(db).list_outline_line_links(asset_id) == []
        assert service.validate_projection_consistency(project_id).consistent

    def test_bypass_deletion_of_links_is_reported_not_fixed(self, db) -> None:
        project_id = make_project(db)
        first = line(db, project_id, name="主线", line_type="main")
        service, state = make_outline_service(db)
        asset_id = apply_now(service, state, create_outline_patch(project_id, line_ids=[first]))[0]
        db.execute(
            "DELETE FROM outline_narrative_line_links WHERE outline_id="
            "(SELECT outline_id FROM outline_asset_projections WHERE asset_id=?)",
            (asset_id,),
        )

        report = service.validate_projection_consistency(project_id)

        assert not report.consistent
        assert any(m.field == "narrative_lines" for m in report.mismatches)
        # 校验没有顺手补回关联。
        assert BibleRepository(db).list_outline_line_links(asset_id) == []

    def test_rebuild_then_relink_is_consistent_again(self, db) -> None:
        """关联删除后重新提交 Patch 能恢复一致，不需要手改运行态表。"""
        project_id = make_project(db)
        first = line(db, project_id, name="主线", line_type="main")
        service, state = make_outline_service(db)
        asset_id = apply_now(service, state, create_outline_patch(project_id, line_ids=[first]))[0]
        db.execute(
            "DELETE FROM outline_narrative_line_links WHERE outline_id="
            "(SELECT outline_id FROM outline_asset_projections WHERE asset_id=?)",
            (asset_id,),
        )
        assert not service.validate_projection_consistency(project_id).consistent

        apply_now(service, state, update_outline_patch(
            project_id, asset_id, expected_revision=1, line_ids=[first]))

        assert service.validate_projection_consistency(project_id).consistent
        links = {row["line_asset_id"] for row in BibleRepository(db).list_outline_line_links(asset_id)}
        assert links == {first}

    def test_line_projection_rebuild_keeps_links_untouched(self, db) -> None:
        """显式重建叙事线投影不动大纲关联表。"""
        project_id = make_project(db)
        first = line(db, project_id, name="主线", line_type="main")
        service, state = make_outline_service(db)
        asset_id = apply_now(service, state, create_outline_patch(project_id, line_ids=[first]))[0]

        NarrativeLineService(
            BibleRepository(db), ChapterRepository(db), state
        ).rebuild_projection(project_id)

        links = {row["line_asset_id"] for row in BibleRepository(db).list_outline_line_links(asset_id)}
        assert links == {first}
        assert service.validate_projection_consistency(project_id).consistent
