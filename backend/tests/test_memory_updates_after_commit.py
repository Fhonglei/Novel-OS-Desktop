"""已提交章节的记忆更新能真正写进 Canon。

针对的结构性断点：MemoryPatch 由提交后闭环产出，挂在**刚提交的那一章**上；
而它进 Canon 的唯一入口曾是「提交那一章」——已提交章节再提交只返回幂等结果。
于是角色状态、关系、知识状态的更新永远停在候选表里。

旧测试没照出来，是因为它们把补丁直接塞进**未提交**的章节；这里的前置状态
按真实顺序搭：先走 `StateManager.commit_chapter` 真提交，再像闭环那样补写补丁。

顺带锁定三处连带缺陷：
- `memory_patches.applied` 此前全库没有任何地方置 1；
- 已拒绝的单笔仍会留在积压里催用户；
- 迟到的断言若只关「开着的那条」，会与更晚章节的值重叠。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from database.repositories import FactRepository
from database.state_manager import FactAssertionInput, StateManager, new_id, utcnow_iso
from services.commit_service import (
    CommitBlockedError,
    CommitNotFoundError,
    CommitService,
    proposal_id_for,
)
from services.dashboard_service import DashboardService
from tests.conftest_db import (
    make_asset,
    make_chapter,
    make_project,
    make_test_db,
    make_volume,
)


@pytest.fixture
def env(tmp_path: Path):
    db = make_test_db(tmp_path, "memory_after_commit.db")
    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    hero = make_asset(db, project_id, name="林烬", status="canon")
    try:
        yield db, project_id, volume_id, hero
    finally:
        db.close()


def _committed_chapter(db, project_id: str, volume_id: str, number: int) -> str:
    """真走一遍 State Manager 的章提交，而不是直接写 status。"""
    chapter_id = make_chapter(db, project_id, volume_id, number=number, status="awaiting_confirm")
    StateManager(db).commit_chapter(
        chapter_id, content=f"第{number}章正文。", schedule_postcommit=False
    )
    return chapter_id


def _postcommit_patch(db, chapter_id: str, updates: list[dict], conflicts: list | None = None) -> str:
    """与 `postcommit_service` 写补丁的形状一致：挂在已提交的章上、applied=0。"""
    patch_id = new_id()
    db.execute(
        """
        INSERT INTO memory_patches
            (patch_id, job_id, chapter_id, adds, updates, removes, conflicts,
             requires_user_confirm, applied, created_at)
        VALUES (?, NULL, ?, '[]', ?, '[]', ?, 1, 0, ?)
        """,
        (
            patch_id,
            chapter_id,
            json.dumps(updates, ensure_ascii=False),
            json.dumps(conflicts or [], ensure_ascii=False),
            utcnow_iso(),
        ),
    )
    return patch_id


def _update(entity_id: str, field: str, new_value: str) -> dict:
    return {
        "entity_id": entity_id,
        "field": field,
        "old_value": None,
        "new_value": new_value,
        "source": "提交后闭环提取",
        "confidence": 0.9,
    }


def _pid(patch_id: str, entity_id: str, field: str) -> str:
    return proposal_id_for("memory_patch", f"{patch_id}|{entity_id}|{field}", field)


def _patch_applied(db, patch_id: str) -> bool:
    return bool(db.query_scalar("SELECT applied FROM memory_patches WHERE patch_id = ?", (patch_id,)))


class TestApplyAfterCommit:
    def test_patch_on_committed_chapter_reaches_canon(self, env) -> None:
        """主断言：闭环产出的补丁在已提交章节上能写进 Canon，下一章读得到。"""
        db, project_id, volume_id, hero = env
        chapter_id = _committed_chapter(db, project_id, volume_id, 3)
        patch_id = _postcommit_patch(db, chapter_id, [_update(hero, "修为", "筑基初期")])
        service = CommitService(db)

        prepared = service.prepare_commit(chapter_id)
        assert prepared.chapter_status == "committed"
        assert "记忆更新" in (prepared.message or "")
        pid = _pid(patch_id, hero, "修为")
        assert pid in {item.proposal_id for item in prepared.proposals}

        written, _ = service.apply_memory_updates(chapter_id, selected_proposal_ids=[pid])

        assert written == 1
        facts = FactRepository(db)
        assert facts.get_fact_value(project_id, hero, "修为", as_of_chapter=4) == "筑基初期"
        assert facts.get_fact_value(project_id, hero, "修为", as_of_chapter=2) is None
        assert _patch_applied(db, patch_id)
        assert service.list_unapplied_memory_updates(project_id) == []
        card = next(
            item for item in DashboardService(db).build().projects
            if item.project_id == project_id
        )
        assert card.unapplied_memory_patch_count == 0
        # 已处理的补丁不再出现在确认清单里：清单只列还要你决定的事。
        assert pid not in {item.proposal_id for item in service.prepare_commit(chapter_id).proposals}

    def test_cannot_apply_twice(self, env) -> None:
        db, project_id, volume_id, hero = env
        chapter_id = _committed_chapter(db, project_id, volume_id, 3)
        patch_id = _postcommit_patch(db, chapter_id, [_update(hero, "修为", "筑基初期")])
        pid = _pid(patch_id, hero, "修为")
        service = CommitService(db)
        service.apply_memory_updates(chapter_id, selected_proposal_ids=[pid])

        # 第二次（例如另一个标签页拿着旧清单）必须什么都不写。
        with pytest.raises(CommitNotFoundError):
            service.apply_memory_updates(chapter_id, selected_proposal_ids=[pid])
        count = db.query_scalar(
            "SELECT COUNT(*) FROM fact_assertions WHERE entity_id = ? AND attribute = '修为'",
            (hero,),
        )
        assert count == 1

    def test_uncommitted_chapter_must_use_commit(self, env) -> None:
        """未提交的章不走这个入口：它的补丁要随章提交一起过人审闸门。"""
        db, project_id, volume_id, hero = env
        chapter_id = make_chapter(db, project_id, volume_id, number=3, status="awaiting_confirm")
        patch_id = _postcommit_patch(db, chapter_id, [_update(hero, "修为", "筑基初期")])

        with pytest.raises(CommitBlockedError, match="还没提交"):
            CommitService(db).apply_memory_updates(
                chapter_id, selected_proposal_ids=[_pid(patch_id, hero, "修为")]
            )
        assert db.query_scalar("SELECT COUNT(*) FROM fact_assertions") == 0

    def test_conflicted_update_is_blocked(self, env) -> None:
        db, project_id, volume_id, hero = env
        chapter_id = _committed_chapter(db, project_id, volume_id, 3)
        patch_id = _postcommit_patch(
            db, chapter_id, [_update(hero, "修为", "金丹")],
            conflicts=[{"entity_id": hero, "field": "修为", "description": "与第 2 章矛盾"}],
        )

        with pytest.raises(CommitBlockedError, match="冲突"):
            CommitService(db).apply_memory_updates(
                chapter_id, selected_proposal_ids=[_pid(patch_id, hero, "修为")]
            )
        assert db.query_scalar("SELECT COUNT(*) FROM fact_assertions") == 0
        assert not _patch_applied(db, patch_id)

    def test_unknown_entity_writes_nothing(self, env) -> None:
        """实体不在设定库：整批回滚，已勾选的另一笔也不写。"""
        db, project_id, volume_id, hero = env
        chapter_id = _committed_chapter(db, project_id, volume_id, 3)
        patch_id = _postcommit_patch(
            db, chapter_id,
            [_update(hero, "修为", "筑基初期"), _update("ghost-entity", "修为", "金丹")],
        )
        with pytest.raises(CommitBlockedError, match="不是已登记的设定"):
            CommitService(db).apply_memory_updates(
                chapter_id,
                selected_proposal_ids=[
                    _pid(patch_id, hero, "修为"), _pid(patch_id, "ghost-entity", "修为"),
                ],
            )
        assert db.query_scalar("SELECT COUNT(*) FROM fact_assertions") == 0


class TestSettlement:
    def test_rejecting_the_only_update_clears_backlog(self, env) -> None:
        db, project_id, volume_id, hero = env
        chapter_id = _committed_chapter(db, project_id, volume_id, 3)
        patch_id = _postcommit_patch(db, chapter_id, [_update(hero, "修为", "筑基初期")])
        service = CommitService(db)

        service.decide_proposal(chapter_id, _pid(patch_id, hero, "修为"), decision="rejected")

        assert _patch_applied(db, patch_id)
        assert service.list_unapplied_memory_updates(project_id) == []
        assert db.query_scalar("SELECT COUNT(*) FROM fact_assertions") == 0

    def test_partial_rejection_keeps_only_the_undecided(self, env) -> None:
        db, project_id, volume_id, hero = env
        chapter_id = _committed_chapter(db, project_id, volume_id, 3)
        patch_id = _postcommit_patch(
            db, chapter_id, [_update(hero, "修为", "筑基初期"), _update(hero, "处境", "被追杀")]
        )
        service = CommitService(db)

        service.decide_proposal(chapter_id, _pid(patch_id, hero, "修为"), decision="rejected")

        assert not _patch_applied(db, patch_id)
        items = service.list_unapplied_memory_updates(project_id)
        assert [update.field for update in items[0].updates] == ["处境"]

    def test_commit_marks_patches_settled(self, env) -> None:
        """补丁先于提交存在时，随章提交应用后同样要离开积压。"""
        db, project_id, volume_id, hero = env
        chapter_id = make_chapter(db, project_id, volume_id, number=3, status="awaiting_confirm")
        patch_id = _postcommit_patch(db, chapter_id, [_update(hero, "修为", "筑基初期")])
        decision_id = new_id()
        db.execute(
            """
            INSERT INTO canon_change_decisions
                (decision_id, project_id, chapter_id, proposal_id, kind, source_id,
                 decision, reason, decided_at, committed_chapter_id)
            VALUES (?, ?, ?, ?, 'memory_patch', ?, 'confirmed', NULL, ?, NULL)
            """,
            (decision_id, project_id, chapter_id, _pid(patch_id, hero, "修为"),
             f"{patch_id}|{hero}|修为", utcnow_iso()),
        )
        StateManager(db).commit_chapter(
            chapter_id, content="正文。", schedule_postcommit=False,
            fact_assertions=[FactAssertionInput(hero, "修为", "筑基初期", 3)],
            proposal_decision_ids=[decision_id],
        )
        assert _patch_applied(db, patch_id)


class TestLateIntervalInsertion:
    """迟到写入的区间正确性：任一章每个 (实体, 属性) 恰好一条有效断言。"""

    def _values(self, db, project_id: str, hero: str, chapter: int) -> list[str]:
        return [
            row["value"]
            for row in FactRepository(db).get_active_facts(project_id, hero, as_of_chapter=chapter)
            if row["attribute"] == "修为"
        ]

    def test_late_value_is_bounded_by_later_one(self, env) -> None:
        db, project_id, volume_id, hero = env
        state = StateManager(db)
        for number, value in ((5, "炼气"), (40, "金丹")):
            chapter_id = make_chapter(db, project_id, volume_id, number=number, status="awaiting_confirm")
            state.commit_chapter(
                chapter_id, content="正文。", schedule_postcommit=False,
                fact_assertions=[FactAssertionInput(hero, "修为", value, number)],
            )
        chapter_12 = _committed_chapter(db, project_id, volume_id, 12)
        patch_id = _postcommit_patch(db, chapter_12, [_update(hero, "修为", "筑基")])

        CommitService(db).apply_memory_updates(
            chapter_12, selected_proposal_ids=[_pid(patch_id, hero, "修为")]
        )

        assert self._values(db, project_id, hero, 8) == ["炼气"]
        assert self._values(db, project_id, hero, 12) == ["筑基"]
        assert self._values(db, project_id, hero, 39) == ["筑基"]
        assert self._values(db, project_id, hero, 40) == ["金丹"]
        assert self._values(db, project_id, hero, 99) == ["金丹"]

    def test_out_of_order_commit_does_not_overlap(self, env) -> None:
        """章提交本身也可能乱序：先交第 10 章再交第 4 章。"""
        db, project_id, volume_id, hero = env
        state = StateManager(db)
        for number, value in ((10, "金丹"), (4, "炼气")):
            chapter_id = make_chapter(db, project_id, volume_id, number=number, status="awaiting_confirm")
            state.commit_chapter(
                chapter_id, content="正文。", schedule_postcommit=False,
                fact_assertions=[FactAssertionInput(hero, "修为", value, number)],
            )
        assert self._values(db, project_id, hero, 6) == ["炼气"]
        assert self._values(db, project_id, hero, 10) == ["金丹"]
        current = FactRepository(db).get_active_facts(project_id, hero)
        assert [row["value"] for row in current if row["attribute"] == "修为"] == ["金丹"]


class TestApplyEndpoint:
    def test_requires_explicit_confirmation(self) -> None:
        from schemas.commit import ApplyMemoryUpdatesRequest

        with pytest.raises(ValueError, match="明确确认"):
            ApplyMemoryUpdatesRequest(selected_proposal_ids=["x"], explicit_confirmation=False)
        with pytest.raises(ValueError, match="重复"):
            ApplyMemoryUpdatesRequest(selected_proposal_ids=["x", "x"], explicit_confirmation=True)

    def test_route_is_registered(self) -> None:
        from api.commit_router import build_commit_router

        paths = {getattr(route, "path", "") for route in build_commit_router().routes}
        assert "/api/chapters/{chapter_id}/memory-updates/apply" in paths
