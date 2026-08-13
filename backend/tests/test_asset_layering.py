"""Canon / Plan / Candidate 分层与 Canon 写入边界测试。

规格依据：
- 第 10.1 节：三层分层的写入方式与对生成的影响。
- 最高原则 11：State Manager 是唯一 Canon 写入口。
- 最高原则 12：Agent 不能直接修改 Canon。
- 最高原则 13：草稿不是事实，Canon 不可自动降级。
- 最高原则 17：对话与头脑风暴不能自动污染小说记忆。
- phase-0-design 第 4.2 项：状态迁移图。

## 为什么穷举 3×3 迁移组合

合法迁移只有 4 条边，非法组合有 5 种。用 if 散写迁移判定必然漏掉某些
组合，而漏掉的那条一旦是「canon 能被降级」，整个 Canon 可信性就没了——
且这种错误不会立刻报错，会在几十章后表现为「设定莫名其妙变了」。
"""

from __future__ import annotations

import itertools
import json
from pathlib import Path

import pytest

from tests.conftest_db import (
    make_asset,
    make_chapter,
    make_project,
    make_test_db,
    make_volume,
)
from database.connection import Database
from database.repositories import BibleRepository
from database.state_manager import (
    AssetStatusTransitionError,
    CanonWriteError,
    StateManager,
)
from schemas.bible import ALLOWED_TRANSITIONS, AssetStatus

ALL_STATUSES = [s.value for s in AssetStatus]


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def sm(db: Database) -> StateManager:
    return StateManager(db)


@pytest.fixture
def repo(db: Database) -> BibleRepository:
    return BibleRepository(db)


@pytest.fixture
def project(db: Database) -> tuple[str, str, str]:
    """(project_id, volume_id, chapter_id)"""
    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id)
    return project_id, volume_id, chapter_id


# ============================================================================
# 迁移组合穷举
# ============================================================================


class TestTransitionMatrix:
    """3×3 全部组合。合法的必须成功，非法的必须抛异常。"""

    @pytest.mark.parametrize(
        ("origin", "target"), list(itertools.product(ALL_STATUSES, ALL_STATUSES))
    )
    def test_every_combination_behaves_per_spec(
        self,
        sm: StateManager,
        db: Database,
        project: tuple[str, str, str],
        origin: str,
        target: str,
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status=origin)

        origin_enum = AssetStatus(origin)
        target_enum = AssetStatus(target)
        is_same = origin_enum is target_enum
        is_legal = target_enum in ALLOWED_TRANSITIONS[origin_enum]

        if is_same:
            # 同层不是迁移。无内容变更时应为无操作，不抛异常。
            sm.change_asset_status(asset_id, target, confirmed_by="user")
            assert self._status(db, asset_id) == origin
        elif is_legal:
            sm.change_asset_status(asset_id, target, confirmed_by="user", reason="测试")
            assert self._status(db, asset_id) == target
        else:
            with pytest.raises(AssetStatusTransitionError):
                sm.change_asset_status(asset_id, target, confirmed_by="user", reason="测试")
            # 失败后状态必须没变——回滚要真的回滚。
            assert self._status(db, asset_id) == origin

    @staticmethod
    def _status(db: Database, asset_id: str) -> str:
        return db.query_scalar(
            "SELECT status FROM bible_assets WHERE asset_id = ?", (asset_id,)
        )


class TestCanonCannotBeDemoted:
    """规格最高原则 13：Canon 一旦确立不可自动降级。"""

    @pytest.mark.parametrize("target", ["plan", "candidate"])
    def test_demotion_is_rejected(
        self, sm: StateManager, db: Database, project: tuple[str, str, str], target: str
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="canon")

        with pytest.raises(AssetStatusTransitionError) as exc:
            sm.change_asset_status(asset_id, target, confirmed_by="user", reason="想改回去")

        message = str(exc.value)
        # 错误信息必须告诉用户能做什么，不只是「不允许」（规格 23.1）。
        assert "不可自动降级" in message
        assert "修改" in message and "删除" in message

    def test_demotion_leaves_no_history_entry(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """被拒绝的操作不该留下变更记录。

        写了历史却没改状态，会让审计日志与实际状态不一致。
        """
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="canon")
        before = db.query_scalar(
            "SELECT COUNT(*) FROM bible_asset_history WHERE asset_id = ?", (asset_id,)
        )

        with pytest.raises(AssetStatusTransitionError):
            sm.change_asset_status(asset_id, "candidate", confirmed_by="user")

        after = db.query_scalar(
            "SELECT COUNT(*) FROM bible_asset_history WHERE asset_id = ?", (asset_id,)
        )
        assert after == before

    def test_rejecting_canon_is_refused(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """Canon 不能作为「提案」被拒绝——它已经是确认过的事实。"""
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="canon")

        with pytest.raises(AssetStatusTransitionError, match="已是 Canon"):
            sm.reject_asset(asset_id, reason="想撤回")


# ============================================================================
# Canon 写入必须有用户确认
# ============================================================================


class TestCanonRequiresConfirmation:
    """规格最高原则 12：Agent 在类型层面无法表达「请直接写入 Canon」。"""

    def test_create_canon_without_confirmation_is_rejected(
        self, sm: StateManager, project: tuple[str, str, str]
    ) -> None:
        project_id, _, _ = project
        with pytest.raises(CanonWriteError, match="必须提供 confirmed_by"):
            sm.create_asset(
                project_id=project_id,
                asset_type="character",
                name="林烬",
                payload={},
                status="canon",
            )

    def test_update_canon_without_confirmation_is_rejected(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="canon")
        with pytest.raises(CanonWriteError, match="必须提供 confirmed_by"):
            sm.update_asset(asset_id, payload={"identity": "改了"})

    def test_update_canon_without_reason_is_rejected(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """没有原因的 Canon 变更在几十章后无法回溯，等于没有留痕。"""
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="canon")
        with pytest.raises(CanonWriteError, match="变更原因"):
            sm.update_asset(asset_id, payload={"identity": "改了"}, confirmed_by="user")

    def test_blank_reason_is_not_enough(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="canon")
        with pytest.raises(CanonWriteError, match="变更原因"):
            sm.update_asset(
                asset_id, payload={"x": 1}, confirmed_by="user", reason="   "
            )

    def test_update_candidate_needs_no_reason(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """待确认提案还不是事实，改它不必写原因。"""
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="candidate")
        sm.update_asset(asset_id, payload={"identity": "改了"})

        stored = json.loads(
            db.query_scalar("SELECT payload FROM bible_assets WHERE asset_id = ?", (asset_id,))
        )
        assert stored == {"identity": "改了"}

    def test_history_attribution_reflects_actual_source(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """归因必须写实际来源。

        Phase 1 的实现把用户手工建 Canon 也记成 'state_manager'，
        这让「谁建的这条设定」在审计里读不出来。
        """
        project_id, _, _ = project

        user_asset = sm.create_asset(
            project_id=project_id, asset_type="character", name="苏挽",
            payload={}, status="canon", confirmed_by="user",
        )
        agent_asset = sm.create_asset(
            project_id=project_id, asset_type="character", name="林烬",
            payload={}, proposed_by_agent="setting_structurer",
        )
        imported = sm.create_asset(
            project_id=project_id, asset_type="character", name="旧稿角色",
            payload={}, status="canon", confirmed_by="import",
        )

        def attribution(asset_id: str) -> str:
            return db.query_scalar(
                "SELECT changed_by FROM bible_asset_history WHERE asset_id = ?",
                (asset_id,),
            )

        assert attribution(user_asset) == "user"
        assert attribution(agent_asset) == "state_manager"
        assert attribution(imported) == "import"


# ============================================================================
# reference 不能成为 Canon
# ============================================================================


class TestReferenceCannotBeCanon:
    """参考素材是外部灵感，不是小说内的事实。

    让它进 Canon 会让「Canon 是已确认的小说事实」这条定义变模糊，
    也会把参考素材注入到正文生成的上下文——规格 11.2 的固定注入清单
    里没有这一类。
    """

    def test_create_reference_as_canon_is_rejected(
        self, sm: StateManager, project: tuple[str, str, str]
    ) -> None:
        project_id, _, _ = project
        with pytest.raises(AssetStatusTransitionError, match="不能成为 Canon"):
            sm.create_asset(
                project_id=project_id,
                asset_type="reference",
                name="灵感片段",
                payload={"content": "某段描写"},
                status="canon",
                confirmed_by="user",
            )

    def test_promoting_reference_is_rejected(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(
            db, project_id, asset_type="reference", name="灵感", status="candidate"
        )
        with pytest.raises(AssetStatusTransitionError, match="不能成为 Canon"):
            sm.promote_asset_to_canon(asset_id, confirmed_by="user")

    def test_reference_can_become_plan(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """只有 canon 被禁。plan 表示「打算用这个素材」，是合理的。"""
        project_id, _, _ = project
        asset_id = make_asset(
            db, project_id, asset_type="reference", name="灵感", status="candidate"
        )
        sm.change_asset_status(asset_id, "plan", confirmed_by="user")
        assert db.query_scalar(
            "SELECT status FROM bible_assets WHERE asset_id = ?", (asset_id,)
        ) == "plan"


# ============================================================================
# candidate 不进上下文
# ============================================================================


class TestCandidateNeverEntersContext:
    """规格最高原则 17：一次随口的头脑风暴不该影响后续所有生成。

    phase-2-report 第 7 节点名要求 Phase 3 把这条测好，
    因为 Phase 4 的 Context Builder 会依赖 `list_canon()`。
    """

    def test_list_canon_excludes_candidate_and_plan(
        self, db: Database, repo: BibleRepository, project: tuple[str, str, str]
    ) -> None:
        project_id, _, _ = project
        make_asset(db, project_id, name="已确认", status="canon")
        make_asset(db, project_id, name="计划中", status="plan")
        make_asset(db, project_id, name="待确认", status="candidate")

        names = [r.name for r in repo.list_canon(project_id, "character")]
        assert names == ["已确认"]

    def test_generation_visible_includes_plan_but_not_candidate(
        self, db: Database, repo: BibleRepository, project: tuple[str, str, str]
    ) -> None:
        """规格 10.1 表格第 4 列：plan 也影响生成，但 prompt 里要标注可被推翻。"""
        project_id, _, _ = project
        make_asset(db, project_id, name="已确认", status="canon")
        make_asset(db, project_id, name="计划中", status="plan")
        make_asset(db, project_id, name="待确认", status="candidate")

        records = repo.list_generation_visible(project_id, "character")
        assert [r.name for r in records] == ["已确认", "计划中"]
        # Canon 必须排在前面，让 Context Builder 能直接按序注入。
        assert records[0].status == "canon"

    def test_find_by_tags_defaults_to_canon_only(
        self, db: Database, repo: BibleRepository, project: tuple[str, str, str]
    ) -> None:
        """标签检索的默认值必须是安全的。

        Context Builder 走标签命中（规格 11.2）。默认返回 candidate
        就等于让提案自动进上下文。
        """
        project_id, _, _ = project
        make_asset(db, project_id, name="已确认", status="canon", tags=["青岚宗"])
        make_asset(db, project_id, name="待确认", status="candidate", tags=["青岚宗"])

        assert [r.name for r in repo.find_by_tags(project_id, ["青岚宗"])] == ["已确认"]

    def test_candidate_visible_only_when_explicitly_requested(
        self, db: Database, repo: BibleRepository, project: tuple[str, str, str]
    ) -> None:
        project_id, _, _ = project
        make_asset(db, project_id, name="待确认", status="candidate", tags=["青岚宗"])
        found = repo.find_by_tags(project_id, ["青岚宗"], status="candidate")
        assert [r.name for r in found] == ["待确认"]


# ============================================================================
# 生命周期：拒绝、删除、恢复
# ============================================================================


class TestRejectionRemovesFromPendingList:
    """Phase 1 的 reject_asset 只写 history、status 仍是 candidate，

    于是被拒提案会一直挂在待确认列表里。迁移 004 的侧表修正了这点。
    """

    def test_rejected_proposal_leaves_pending_list(
        self, sm: StateManager, db: Database, repo: BibleRepository,
        project: tuple[str, str, str],
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, name="被否的设定", status="candidate")
        assert len(repo.list_pending_proposals(project_id)) == 1

        sm.reject_asset(asset_id, reason="与现有世界规则冲突")

        assert repo.list_pending_proposals(project_id) == []

    def test_rejected_asset_is_not_physically_deleted(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """保留记录便于回溯「当时否掉了什么」。"""
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="candidate")
        sm.reject_asset(asset_id, reason="不合设定")

        assert db.query_one(
            "SELECT 1 FROM bible_assets WHERE asset_id = ?", (asset_id,)
        ) is not None

    def test_rejection_reason_is_recorded(
        self, sm: StateManager, db: Database, repo: BibleRepository,
        project: tuple[str, str, str],
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="candidate")
        sm.reject_asset(asset_id, reason="与青岚宗的等级设定矛盾")

        lifecycle = repo.get_lifecycle(asset_id)
        assert lifecycle["lifecycle"] == "rejected"
        assert lifecycle["reason"] == "与青岚宗的等级设定矛盾"
        assert lifecycle["changed_by"] == "user"

    def test_rejected_asset_appears_in_archive(
        self, sm: StateManager, db: Database, repo: BibleRepository,
        project: tuple[str, str, str],
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, name="被否的设定", status="candidate")
        sm.reject_asset(asset_id, reason="x")

        archived = repo.list_archived(project_id)
        assert [(r.name, r.lifecycle) for r in archived] == [("被否的设定", "rejected")]

    def test_double_rejection_is_idempotent(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="candidate")
        sm.reject_asset(asset_id, reason="第一次")
        sm.reject_asset(asset_id, reason="第二次")

        # 第二次是无操作，不该再写一条历史。
        count = db.query_scalar(
            """
            SELECT COUNT(*) FROM bible_asset_history
            WHERE asset_id = ? AND reason = '第二次'
            """,
            (asset_id,),
        )
        assert count == 0


class TestSoftDeleteProtectsFacts:
    """硬删除会连带删掉事实与审计历史。

    `bible_assets` 是 `truth_events.subject_id` 与
    `fact_assertions.entity_id` 的上游，两者都是 ON DELETE CASCADE。
    """

    def test_delete_is_soft(
        self, sm: StateManager, db: Database, repo: BibleRepository,
        project: tuple[str, str, str],
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="canon")

        sm.delete_asset(asset_id, reason="重复录入")

        assert db.query_one(
            "SELECT 1 FROM bible_assets WHERE asset_id = ?", (asset_id,)
        ) is not None
        assert repo.get(asset_id) is None
        assert repo.get_including_archived(asset_id).lifecycle == "deleted"

    def test_delete_preserves_history(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="candidate")
        sm.promote_asset_to_canon(asset_id, confirmed_by="user", reason="确认")
        sm.delete_asset(asset_id, reason="不需要了")

        rows = db.query_all(
            "SELECT change_type FROM bible_asset_history WHERE asset_id = ?", (asset_id,)
        )
        types = {r["change_type"] for r in rows}
        assert "status_change" in types
        assert "delete" in types

    def test_deleted_asset_leaves_canon_queries(
        self, sm: StateManager, db: Database, repo: BibleRepository,
        project: tuple[str, str, str],
    ) -> None:
        """删掉的设定绝不能重新进入生成上下文。"""
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, name="删掉的角色", status="canon",
                              tags=["青岚宗"])
        make_asset(db, project_id, name="保留的角色", status="canon", tags=["青岚宗"])

        sm.delete_asset(asset_id)

        assert [r.name for r in repo.list_canon(project_id, "character")] == ["保留的角色"]
        assert [r.name for r in repo.find_by_tags(project_id, ["青岚宗"])] == ["保留的角色"]
        assert [r.name for r in repo.list_generation_visible(project_id, "character")] == [
            "保留的角色"
        ]

    def test_deleted_asset_tags_drop_out_of_tag_list(
        self, sm: StateManager, db: Database, repo: BibleRepository,
        project: tuple[str, str, str],
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="canon", tags=["只有这一个用"])
        assert any(t["tag"] == "只有这一个用" for t in repo.list_tags(project_id))

        sm.delete_asset(asset_id)

        assert not any(t["tag"] == "只有这一个用" for t in repo.list_tags(project_id))

    def test_related_truth_event_survives_soft_delete(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """这是软删除存在的核心理由。

        硬删角色资产会 CASCADE 掉关于他的全部 TruthEvent。
        """
        project_id, _, chapter_id = project
        asset_id = make_asset(db, project_id, status="canon")
        db.execute(
            """
            INSERT INTO truth_events
                (event_id, project_id, chapter_id, event_type, subject_id,
                 predicate, status, created_at)
            VALUES ('ev1', ?, ?, 'state_change', ?, '所在位置', 'canon', '2026-01-01T00:00:00+00:00')
            """,
            (project_id, chapter_id, asset_id),
        )

        sm.delete_asset(asset_id, reason="误建")

        assert db.query_scalar("SELECT COUNT(*) FROM truth_events") == 1

    def test_double_delete_is_idempotent(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="canon")
        sm.delete_asset(asset_id, reason="第一次")
        sm.delete_asset(asset_id, reason="第二次")
        count = db.query_scalar(
            "SELECT COUNT(*) FROM bible_asset_history WHERE asset_id = ? AND change_type = 'delete'",
            (asset_id,),
        )
        assert count == 1


class TestRestore:
    """软删除只有在能恢复时才算「可逆」。"""

    def test_restore_brings_asset_back(
        self, sm: StateManager, db: Database, repo: BibleRepository,
        project: tuple[str, str, str],
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, name="误删的角色", status="canon")
        sm.delete_asset(asset_id)
        assert repo.get(asset_id) is None

        sm.restore_asset(asset_id, reason="删错了")

        restored = repo.get(asset_id)
        assert restored is not None
        assert restored.name == "误删的角色"
        # 恢复不改分层：删除前是 canon，恢复后仍是 canon。
        assert restored.status == "canon"

    def test_restore_rejected_proposal_returns_to_pending(
        self, sm: StateManager, db: Database, repo: BibleRepository,
        project: tuple[str, str, str],
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="candidate")
        sm.reject_asset(asset_id, reason="先否掉")
        assert repo.list_pending_proposals(project_id) == []

        sm.restore_asset(asset_id, reason="再想想")

        assert len(repo.list_pending_proposals(project_id)) == 1

    def test_restore_is_recorded_in_history(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="candidate")
        sm.reject_asset(asset_id, reason="否掉")
        sm.restore_asset(asset_id)

        latest = db.query_scalar(
            """
            SELECT reason FROM bible_asset_history
            WHERE asset_id = ? ORDER BY changed_at DESC, history_id DESC LIMIT 1
            """,
            (asset_id,),
        )
        assert "恢复" in latest

    def test_restoring_active_asset_is_noop(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="canon")
        before = db.query_scalar(
            "SELECT COUNT(*) FROM bible_asset_history WHERE asset_id = ?", (asset_id,)
        )
        sm.restore_asset(asset_id)
        after = db.query_scalar(
            "SELECT COUNT(*) FROM bible_asset_history WHERE asset_id = ?", (asset_id,)
        )
        assert after == before


# ============================================================================
# 标签写入也要留痕
# ============================================================================


class TestTagChangesAreAudited:
    """标签决定这条设定是否被注入上下文，因此改标签也要留痕。

    「为什么第 40 章之后这个角色的设定不再出现在上下文里」
    这类问题只能靠历史回答。
    """

    def test_tag_change_writes_history(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="canon", tags=["旧标签"])

        sm.set_asset_tags(asset_id, ["新标签", "另一个"])

        latest = db.query_scalar(
            """
            SELECT reason FROM bible_asset_history
            WHERE asset_id = ? ORDER BY changed_at DESC, history_id DESC LIMIT 1
            """,
            (asset_id,),
        )
        assert "标签变更" in latest
        assert "旧标签" in latest and "新标签" in latest

    def test_identical_tags_write_no_history(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """顺序不同但内容相同不该产生一条毫无信息量的记录。"""
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="canon", tags=["甲", "乙"])
        before = db.query_scalar(
            "SELECT COUNT(*) FROM bible_asset_history WHERE asset_id = ?", (asset_id,)
        )

        sm.set_asset_tags(asset_id, ["乙", "甲"])

        after = db.query_scalar(
            "SELECT COUNT(*) FROM bible_asset_history WHERE asset_id = ?", (asset_id,)
        )
        assert after == before

    def test_tags_are_normalized(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """去空白、去空串、去重。"""
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="candidate")

        sm.set_asset_tags(asset_id, ["  甲  ", "甲", "", "   ", "乙"])

        rows = db.query_all(
            "SELECT tag FROM asset_tags WHERE asset_id = ? ORDER BY tag", (asset_id,)
        )
        assert [r["tag"] for r in rows] == ["乙", "甲"]

    def test_update_asset_can_clear_tags(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="candidate", tags=["甲"])

        sm.update_asset(asset_id, tags=[])

        assert db.query_scalar(
            "SELECT COUNT(*) FROM asset_tags WHERE asset_id = ?", (asset_id,)
        ) == 0

    def test_update_asset_without_tags_arg_keeps_them(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """`tags=None` 是「不动标签」，与 `tags=[]`「清空」必须能区分。"""
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="candidate", tags=["甲"])

        sm.update_asset(asset_id, name="改个名")

        assert db.query_scalar(
            "SELECT COUNT(*) FROM asset_tags WHERE asset_id = ?", (asset_id,)
        ) == 1


# ============================================================================
# 事务原子性
# ============================================================================


class TestTransactionAtomicity:
    """规格 23.1：数据库写入必须用事务，失败回滚。"""

    def test_failed_status_change_writes_nothing(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """reference → canon 在事务内被拦下，状态与历史都不该变。"""
        project_id, _, _ = project
        asset_id = make_asset(
            db, project_id, asset_type="reference", name="灵感", status="candidate"
        )
        history_before = db.query_scalar(
            "SELECT COUNT(*) FROM bible_asset_history WHERE asset_id = ?", (asset_id,)
        )

        with pytest.raises(AssetStatusTransitionError):
            sm.change_asset_status(asset_id, "canon", confirmed_by="user")

        assert db.query_scalar(
            "SELECT status FROM bible_assets WHERE asset_id = ?", (asset_id,)
        ) == "candidate"
        assert db.query_scalar(
            "SELECT COUNT(*) FROM bible_asset_history WHERE asset_id = ?", (asset_id,)
        ) == history_before

    def test_update_and_history_are_one_transaction(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """每次成功的内容变更必须恰好对应一条历史。"""
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="canon")

        sm.update_asset(
            asset_id, payload={"identity": "第一次"}, confirmed_by="user", reason="改一"
        )
        sm.update_asset(
            asset_id, payload={"identity": "第二次"}, confirmed_by="user", reason="改二"
        )

        count = db.query_scalar(
            """
            SELECT COUNT(*) FROM bible_asset_history
            WHERE asset_id = ? AND change_type = 'update'
            """,
            (asset_id,),
        )
        assert count == 2

    def test_missing_asset_raises_before_any_write(
        self, sm: StateManager, db: Database
    ) -> None:
        with pytest.raises(CanonWriteError, match="不存在"):
            sm.update_asset("no-such-asset", payload={})
        assert db.query_scalar("SELECT COUNT(*) FROM bible_asset_history") == 0

    def test_empty_update_writes_no_history(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """空更新不该留痕。

        一条没有实际变化的历史记录只会让审计日志变长而不增加信息。
        """
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="candidate")
        before = db.query_scalar(
            "SELECT COUNT(*) FROM bible_asset_history WHERE asset_id = ?", (asset_id,)
        )

        sm.update_asset(asset_id)

        after = db.query_scalar(
            "SELECT COUNT(*) FROM bible_asset_history WHERE asset_id = ?", (asset_id,)
        )
        assert after == before

    def test_empty_update_on_canon_does_not_demand_confirmation(
        self, sm: StateManager, db: Database, project: tuple[str, str, str]
    ) -> None:
        """无变更时没理由要求用户确认——空 PUT 不该报「必须填原因」。"""
        project_id, _, _ = project
        asset_id = make_asset(db, project_id, status="canon")
        sm.update_asset(asset_id)  # 不抛异常即通过
