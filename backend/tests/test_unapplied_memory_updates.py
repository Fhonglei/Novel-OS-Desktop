"""跨章未应用 MemoryPatch 的聚合视图。

针对的缺陷：补丁的确认入口只有「提交某一章」时的面板，且只列该章提案。
提交第 5 章时没勾的更新此后再没有任何界面提到它——补丁静静累积，
而角色状态停在旧值，正文继续往前写。

这里锁定两件事：跨章能看见，以及**只能看见**（不提供跨章批量写入，
Canon 写入路径仍然只有章提交那一条，最高原则 12、13）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from database.state_manager import new_id, utcnow_iso
from services.commit_service import CommitNotFoundError, CommitService
from services.dashboard_service import DashboardService
from tests.conftest_db import (
    make_asset,
    make_chapter,
    make_job,
    make_project,
    make_test_db,
    make_volume,
)


@pytest.fixture
def env(tmp_path: Path):
    db = make_test_db(tmp_path, "unapplied_patches.db")
    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    try:
        yield db, project_id, volume_id
    finally:
        db.close()


def _chapter(db, project_id: str, volume_id: str, number: int) -> str:
    chapter_id = make_chapter(
        db, project_id, volume_id, number=number, status="awaiting_confirm"
    )
    make_job(db, project_id, chapter_id=chapter_id)
    return chapter_id


def _patch(
    db,
    chapter_id: str,
    *,
    updates: list[dict],
    applied: bool = False,
    created_at: str | None = None,
) -> str:
    patch_id = new_id()
    db.execute(
        """
        INSERT INTO memory_patches
            (patch_id, job_id, chapter_id, adds, updates, removes, conflicts,
             requires_user_confirm, applied, created_at)
        VALUES (?, NULL, ?, '[]', ?, '[]', '[]', 1, ?, ?)
        """,
        (
            patch_id,
            chapter_id,
            json.dumps(updates, ensure_ascii=False),
            1 if applied else 0,
            created_at or utcnow_iso(),
        ),
    )
    return patch_id


def _update(entity_id: str, field: str, new_value: str, old_value: str | None = None) -> dict:
    return {
        "entity_id": entity_id,
        "field": field,
        "old_value": old_value,
        "new_value": new_value,
        "source": "本章事实提取",
        "confidence": 0.9,
    }


class TestCrossChapterVisibility:
    def test_updates_from_multiple_chapters_group_under_one_entity(self, env) -> None:
        """同一角色散在三章的更新聚成一条——这正是按章列做不到的事。"""
        db, project_id, volume_id = env
        hero = make_asset(db, project_id, name="林烬", status="canon")
        for number, value in ((12, "炼气五层"), (40, "筑基初期"), (97, "金丹")):
            chapter_id = _chapter(db, project_id, volume_id, number)
            _patch(db, chapter_id, updates=[_update(hero, "修为", value)])

        items = CommitService(db).list_unapplied_memory_updates(project_id)

        assert len(items) == 1
        assert items[0].entity_id == hero
        assert items[0].entity_label == "林烬"
        assert [item.chapter_number for item in items[0].updates] == [12, 40, 97]
        assert [item.new_value for item in items[0].updates] == [
            "炼气五层", "筑基初期", "金丹"
        ]

    def test_earliest_chapter_marks_the_oldest_unhandled(self, env) -> None:
        db, project_id, volume_id = env
        hero = make_asset(db, project_id, name="林烬", status="canon")
        for number in (40, 12):
            chapter_id = _chapter(db, project_id, volume_id, number)
            _patch(db, chapter_id, updates=[_update(hero, "修为", f"第{number}章值")])

        items = CommitService(db).list_unapplied_memory_updates(project_id)
        assert items[0].earliest_chapter == 12

    def test_entities_sorted_by_earliest_chapter(self, env) -> None:
        """排序按「最早未处理」：越早没处理的被后续章节引用得越多。"""
        db, project_id, volume_id = env
        late = make_asset(db, project_id, name="苏挽", status="canon")
        early = make_asset(db, project_id, name="林烬", status="canon")
        c_early = _chapter(db, project_id, volume_id, 3)
        c_late = _chapter(db, project_id, volume_id, 88)
        _patch(db, c_late, updates=[_update(late, "所在位置", "黑风谷")])
        _patch(db, c_early, updates=[_update(early, "修为", "炼气五层")])

        items = CommitService(db).list_unapplied_memory_updates(project_id)
        assert [item.entity_label for item in items] == ["林烬", "苏挽"]

    def test_one_patch_with_several_updates_splits_by_entity(self, env) -> None:
        db, project_id, volume_id = env
        hero = make_asset(db, project_id, name="林烬", status="canon")
        ally = make_asset(db, project_id, name="苏挽", status="canon")
        chapter_id = _chapter(db, project_id, volume_id, 5)
        _patch(
            db,
            chapter_id,
            updates=[_update(hero, "修为", "炼气五层"), _update(ally, "所在位置", "黑风谷")],
        )

        items = CommitService(db).list_unapplied_memory_updates(project_id)
        assert {item.entity_label for item in items} == {"林烬", "苏挽"}
        assert all(len(item.updates) == 1 for item in items)


class TestScoping:
    def test_applied_patches_excluded(self, env) -> None:
        db, project_id, volume_id = env
        hero = make_asset(db, project_id, name="林烬", status="canon")
        chapter_id = _chapter(db, project_id, volume_id, 1)
        _patch(db, chapter_id, updates=[_update(hero, "修为", "炼气五层")], applied=True)

        assert CommitService(db).list_unapplied_memory_updates(project_id) == []

    def test_other_projects_excluded(self, env) -> None:
        """memory_patches 没有 project_id 列，靠 JOIN chapters 定界——这条锁住它。"""
        db, project_id, volume_id = env
        other_project = make_project(db, title="另一本书")
        other_volume = make_volume(db, other_project)
        other_chapter = _chapter(db, other_project, other_volume, 1)
        stranger = make_asset(db, other_project, name="他书角色", status="canon")
        _patch(db, other_chapter, updates=[_update(stranger, "修为", "炼气五层")])

        mine = _chapter(db, project_id, volume_id, 1)
        hero = make_asset(db, project_id, name="林烬", status="canon")
        _patch(db, mine, updates=[_update(hero, "修为", "炼气五层")])

        items = CommitService(db).list_unapplied_memory_updates(project_id)
        assert [item.entity_label for item in items] == ["林烬"]

    def test_unknown_project_is_404_not_empty(self, env) -> None:
        """项目 id 写错必须报错：空列表会被读成「没有待处理」，那正是要消灭的误判。"""
        db, _project_id, _volume_id = env
        with pytest.raises(CommitNotFoundError, match="不存在"):
            CommitService(db).list_unapplied_memory_updates("no-such-project")

    def test_empty_when_nothing_pending(self, env) -> None:
        db, project_id, _volume_id = env
        assert CommitService(db).list_unapplied_memory_updates(project_id) == []


class TestDashboardCount:
    def test_card_counts_unapplied_patches(self, env) -> None:
        db, project_id, volume_id = env
        hero = make_asset(db, project_id, name="林烬", status="canon")
        for number in (12, 40):
            chapter_id = _chapter(db, project_id, volume_id, number)
            _patch(db, chapter_id, updates=[_update(hero, "修为", f"第{number}章值")])
        applied_chapter = _chapter(db, project_id, volume_id, 41)
        _patch(db, applied_chapter, updates=[_update(hero, "修为", "已应用")], applied=True)

        overview = DashboardService(db).build()
        card = next(item for item in overview.projects if item.project_id == project_id)
        # 计的是补丁条数（未应用的 memory_patches 行），不是字段更新笔数。
        assert card.unapplied_memory_patch_count == 2

    def test_count_is_zero_without_patches(self, env) -> None:
        db, project_id, _volume_id = env
        overview = DashboardService(db).build()
        card = next(item for item in overview.projects if item.project_id == project_id)
        assert card.unapplied_memory_patch_count == 0
