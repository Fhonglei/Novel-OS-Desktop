"""W16 大纲数据层的边界与失败路径。

test_outline_w16.py 覆盖的是正常路径与几条契约约束；本文件专门打边界：
版本冲突、非法确认状态、事务中途失败的回滚、candidate 隔离、
投影不一致的报错口径。

为什么这些必须有测试：它们全都是「不会立刻报错」的错误类型。
一次成功的越权写入或一次半途而废的事务，表现是几十章之后
「大纲莫名其妙变了」或「投影和设定库对不上」，届时无从追查。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from database.repositories import BibleRepository, ChapterRepository
from database.state_manager import CanonWriteError, StateManager
from schemas.outline import (
    NarrativeLineLinkInput,
    OutlineDraft,
    OutlinePatch,
    OutlinePatchItem,
    OutlinePatchOperation,
    ProjectionMismatchKind,
)
from services.narrative_line_service import (
    NarrativeLineProjectionError,
    NarrativeLineService,
)
from services.outline_service import OutlineProjectionError, OutlineService
from tests.conftest_db import make_asset, make_project, make_test_db
from tests.conftest_outline import apply_now as _shared_apply_now


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


def make_line(db, project_id: str, *, name: str = "主线", **payload_overrides: Any) -> str:
    payload = {"line_type": "main", "state": "active", "stall_threshold": 10}
    payload.update(payload_overrides)
    return make_asset(db, project_id, asset_type="narrative_line", name=name,
                      payload=payload, status="plan")


def create_patch(
    project_id: str,
    *,
    patch_id: str = "patch-edge-1",
    level: str = "near_term",
    status: str = "plan",
    line_ids: list[str] | None = None,
    covers: tuple[int, int] = (1, 5),
) -> OutlinePatch:
    draft = OutlineDraft(
        level=level, name="前五章近纲", content="立住主角处境",
        covers_from=covers[0], covers_to=covers[1],
        narrative_lines=[NarrativeLineLinkInput(line_asset_id=i) for i in (line_ids or [])],
    )
    item = OutlinePatchItem(operation=OutlinePatchOperation.CREATE, draft=draft, target_status=status)
    return OutlinePatch(patch_id=patch_id, project_id=project_id, items=[item], reason="边界测试")


def update_patch(
    project_id: str, asset_id: str, *, expected_revision: int,
    patch_id: str = "patch-edge-update", status: str = "plan",
    line_ids: list[str] | None = None,
) -> OutlinePatch:
    draft = OutlineDraft(
        level="near_term", name="前五章近纲（修正）", content="修正后的内容",
        covers_from=1, covers_to=5,
        narrative_lines=[NarrativeLineLinkInput(line_asset_id=i) for i in (line_ids or [])],
    )
    item = OutlinePatchItem(
        operation=OutlinePatchOperation.UPDATE, draft=draft, asset_id=asset_id,
        expected_revision=expected_revision, target_status=status,
    )
    return OutlinePatch(patch_id=patch_id, project_id=project_id, items=[item], reason="修正近纲")


#: 「创建提案 → 用户确认 → 应用」已收敛到 `tests.conftest_outline`。
#: 这里保留同名引用，既不重复实现，也不改动本文件既有的断言语义。
apply_now = _shared_apply_now


class TestExpectedRevisionConflict:
    """更新大纲必须带对的 expected_revision（乐观锁）。"""

    def test_stale_expected_revision_is_rejected(self, db) -> None:
        """revision 已经变过时必须拒绝，不能覆盖较新的版本。"""
        project_id = make_project(db)
        state = StateManager(db)
        service = OutlineService(BibleRepository(db), state)
        asset_id = apply_now(service, state, create_patch(project_id))[0]

        # 投影 revision 是 1，这里故意声称自己基于 2。
        stale = update_patch(project_id, asset_id, expected_revision=2)
        request_id = service.create_proposal(stale).patch.request_id
        state.confirm_action_request(request_id)

        with pytest.raises(CanonWriteError, match="大纲版本已变化"):
            service.apply_confirmed_proposal(request_id)

        # 拒绝之后原内容一个字都不能变。
        row = db.query_one("SELECT name FROM bible_assets WHERE asset_id=?", (asset_id,))
        assert row["name"] == "前五章近纲"
        assert db.query_scalar(
            "SELECT revision FROM outline_asset_projections WHERE asset_id=?", (asset_id,)
        ) == 1

    def test_correct_revision_bumps_all_three_places(self, db) -> None:
        """revision 对得上时，权威 payload、outlines、投影表三处一起加一。

        三处必须同步：`OutlineService.validate_projection_consistency`
        正是靠它们相等来判断有没有旁路写入。
        """
        project_id = make_project(db)
        state = StateManager(db)
        service = OutlineService(BibleRepository(db), state)
        asset_id = apply_now(service, state, create_patch(project_id))[0]

        apply_now(service, state, update_patch(project_id, asset_id, expected_revision=1))

        payload = json.loads(db.query_scalar(
            "SELECT payload FROM bible_assets WHERE asset_id=?", (asset_id,)))
        assert payload["revision"] == 2
        projection = db.query_one(
            """SELECT p.revision AS proj_rev, o.revision AS outline_rev
               FROM outline_asset_projections AS p
               JOIN outlines AS o ON o.outline_id = p.outline_id
               WHERE p.asset_id = ?""", (asset_id,))
        assert projection["proj_rev"] == 2 and projection["outline_rev"] == 2
        assert service.validate_projection_consistency(project_id).consistent

    def test_create_item_cannot_carry_expected_revision(self) -> None:
        """新建项带 expected_revision 会让三处 revision 从一开始就不一致。"""
        draft = OutlineDraft(level="near_term", name="x", content="x", covers_from=1, covers_to=5)
        with pytest.raises(ValueError, match="新建大纲项不得携带 expected_revision"):
            OutlinePatchItem(
                operation=OutlinePatchOperation.CREATE, draft=draft, expected_revision=3
            )

    def test_update_without_expected_revision_is_rejected(self) -> None:
        draft = OutlineDraft(level="near_term", name="x", content="x", covers_from=1, covers_to=5)
        with pytest.raises(ValueError, match="expected_revision"):
            OutlinePatchItem(
                operation=OutlinePatchOperation.UPDATE, draft=draft, asset_id="a-1"
            )


class TestConfirmationStatusGate:
    """只有 confirmed 的单据能应用。"""

    def test_unknown_status_cannot_be_written_at_all(self, db) -> None:
        """未知确认状态在数据库层就写不进去（外键指向 chat_action_status）。

        这条钉的是「未知状态」的第一道防线：连写进去都不可能，
        因此 apply 永远不会遇到一个它不认识的状态。
        """
        project_id = make_project(db)
        state = StateManager(db)
        service = OutlineService(BibleRepository(db), state)
        request_id = service.create_proposal(create_patch(project_id)).patch.request_id

        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "UPDATE chat_action_requests SET status = ? WHERE request_id = ?",
                ("approved_by_agent", request_id),
            )

    @pytest.mark.parametrize("status", ["pending", "rejected", "executed"])
    def test_every_non_confirmed_status_is_rejected(self, db, status: str) -> None:
        """四种合法状态里，除 confirmed 之外一律拒绝应用。"""
        project_id = make_project(db)
        state = StateManager(db)
        service = OutlineService(BibleRepository(db), state)
        request_id = service.create_proposal(create_patch(project_id)).patch.request_id

        if status == "rejected":
            state.reject_action_request(request_id, reason="不采用")
        elif status == "executed":
            state.confirm_action_request(request_id)
            state.mark_action_request_executed(request_id, result_ref=None, result_note="测试")

        with pytest.raises(CanonWriteError) as error:
            service.apply_confirmed_proposal(request_id)
        assert "confirmed" in str(error.value) or "已应用" in str(error.value)
        assert db.query_scalar(
            "SELECT COUNT(*) FROM bible_assets WHERE project_id=? AND asset_type='outline'",
            (project_id,)) == 0

    def test_missing_request_is_rejected_in_chinese(self, db) -> None:
        state = StateManager(db)
        with pytest.raises(CanonWriteError, match="不存在"):
            state.apply_confirmed_outline_patch("no-such-request")

    def test_applied_patch_cannot_be_replayed(self, db) -> None:
        """同一条 Patch 不能应用两次，否则会写出重复大纲。"""
        project_id = make_project(db)
        state = StateManager(db)
        service = OutlineService(BibleRepository(db), state)
        request_id = service.create_proposal(create_patch(project_id)).patch.request_id
        state.confirm_action_request(request_id)
        service.apply_confirmed_proposal(request_id)

        with pytest.raises(CanonWriteError, match="已应用"):
            service.apply_confirmed_proposal(request_id)
        assert db.query_scalar(
            "SELECT COUNT(*) FROM bible_assets WHERE project_id=? AND asset_type='outline'",
            (project_id,)) == 1

    def test_confirmed_patch_never_writes_canon(self, db) -> None:
        """确认 Patch 只能停在 plan / candidate，Canon 只能走正式确认路径。

        这一条是 W16 最容易实现错的地方：把「用户确认了这个 Patch」误当成
        「用户确认这条设定进 Canon」，于是 status 直接写成 canon，
        绕过了 State Manager 的分层迁移校验与 canon_since_chapter 记账。
        """
        project_id = make_project(db)
        state = StateManager(db)
        service = OutlineService(BibleRepository(db), state)

        for patch_id, status in (("patch-plan", "plan"), ("patch-cand", "candidate")):
            asset_id = apply_now(
                service, state,
                create_patch(project_id, patch_id=patch_id, status=status),
            )[0]
            assert db.query_scalar(
                "SELECT status FROM bible_assets WHERE asset_id=?", (asset_id,)) == status

        assert not BibleRepository(db).list_canon(project_id, "outline")


class TestTransactionRollback:
    """事务中途失败必须完整回滚，六张表一个字节都不留。"""

    #: (注入失败的 SQL 片段, 说明)。覆盖 apply 路径写的全部六张表。
    FAILURE_POINTS = [
        ("insert into narrative_lines", "叙事线投影"),
        ("insert into bible_assets", "权威资产"),
        ("insert into bible_asset_history", "变更历史"),
        ("insert into outlines", "运行态大纲"),
        ("insert into outline_asset_projections", "投影关联"),
        ("insert into outline_narrative_line_links", "叙事线关联"),
    ]

    @pytest.mark.parametrize("needle,label", FAILURE_POINTS,
                             ids=[p[0].split()[-1] for p in FAILURE_POINTS])
    def test_failure_at_each_step_rolls_back_everything(
        self, db, monkeypatch: pytest.MonkeyPatch, needle: str, label: str
    ) -> None:
        """在任一步注入故障，六张表都必须回到事务前的状态。

        用注入而不是构造真实的约束冲突：真实冲突只能打到少数几步，
        而「回滚是否彻底」这个性质与失败原因无关，必须每一步都验。
        """
        project_id = make_project(db)
        line_id = make_line(db, project_id)
        state = StateManager(db)
        service = OutlineService(BibleRepository(db), state)
        patch = create_patch(project_id, line_ids=[line_id])
        request_id = service.create_proposal(patch).patch.request_id
        state.confirm_action_request(request_id)

        _inject_failure(db, monkeypatch, needle)

        with pytest.raises(sqlite3.OperationalError, match="注入故障"):
            service.apply_confirmed_proposal(request_id)

        # 六张表逐一确认没有残留。
        assert db.query_scalar(
            "SELECT COUNT(*) FROM bible_assets WHERE project_id=? AND asset_type='outline'",
            (project_id,)) == 0, f"{label} 失败后 bible_assets 有残留"
        assert db.query_scalar("SELECT COUNT(*) FROM outlines WHERE project_id=?",
                               (project_id,)) == 0
        assert db.query_scalar("SELECT COUNT(*) FROM outline_asset_projections WHERE project_id=?",
                               (project_id,)) == 0
        assert db.query_scalar("SELECT COUNT(*) FROM outline_narrative_line_links") == 0
        assert db.query_scalar("SELECT COUNT(*) FROM bible_asset_history") == 0
        # 叙事线投影是在写资产之前 upsert 的，回滚必须把它一起撤掉。
        assert db.query_scalar("SELECT COUNT(*) FROM narrative_lines WHERE line_id=?",
                               (line_id,)) == 0
        # 单据没被标记成已应用，用户可以修好问题后重试。
        assert db.query_scalar(
            "SELECT applied_at FROM outline_patch_proposals WHERE request_id=?",
            (request_id,)) is None

    def test_second_item_failure_rolls_back_the_first(self, db) -> None:
        """多项 Patch 里后一项失败，前一项也不能留下。

        用真实的约束冲突：第二项关联一条属于别的项目的叙事线。
        """
        project_id = make_project(db)
        other_project = make_project(db, title="另一本书")
        foreign_line = make_line(db, other_project, name="别人的主线")
        state = StateManager(db)
        service = OutlineService(BibleRepository(db), state)

        good = OutlinePatchItem(
            operation=OutlinePatchOperation.CREATE,
            draft=OutlineDraft(level="near_term", name="第一项", content="正常",
                               covers_from=1, covers_to=5),
            target_status="plan",
        )
        bad = OutlinePatchItem(
            operation=OutlinePatchOperation.CREATE,
            draft=OutlineDraft(level="near_term", name="第二项", content="越权",
                               covers_from=6, covers_to=10,
                               narrative_lines=[NarrativeLineLinkInput(line_asset_id=foreign_line)]),
            target_status="plan",
        )
        patch = OutlinePatch(patch_id="patch-two-items", project_id=project_id,
                             items=[good, bad], reason="跨项目关联测试")
        request_id = service.create_proposal(patch).patch.request_id
        state.confirm_action_request(request_id)

        with pytest.raises(CanonWriteError, match="同一项目"):
            service.apply_confirmed_proposal(request_id)

        assert db.query_scalar(
            "SELECT COUNT(*) FROM bible_assets WHERE project_id=? AND asset_type='outline'",
            (project_id,)) == 0
        assert db.query_scalar("SELECT COUNT(*) FROM outlines WHERE project_id=?",
                               (project_id,)) == 0


class TestCandidateIsolation:
    """candidate 永不进入 ContextPacket 与生成可见集合（规格最高原则 17）。"""

    def test_candidate_outline_is_invisible_to_generation(self, db) -> None:
        project_id = make_project(db)
        state = StateManager(db)
        service = OutlineService(BibleRepository(db), state)
        asset_id = apply_now(
            service, state, create_patch(project_id, status="candidate")
        )[0]

        repo = BibleRepository(db)
        assert db.query_scalar("SELECT status FROM bible_assets WHERE asset_id=?",
                              (asset_id,)) == "candidate"
        assert not repo.list_generation_visible(project_id, "outline")
        assert not repo.list_canon(project_id, "outline")
        # 覆盖第 1 章，但因为是 candidate，取本章大纲时也拿不到。
        assert not repo.list_chapter_outlines(project_id, chapter_number=1)

    def test_plan_outline_is_visible_but_candidate_sibling_is_not(self, db) -> None:
        """同一项目里 plan 可见、candidate 不可见，证明过滤按分层而非按类型。"""
        project_id = make_project(db)
        state = StateManager(db)
        service = OutlineService(BibleRepository(db), state)
        apply_now(service, state, create_patch(project_id, patch_id="p-plan", status="plan"))
        apply_now(service, state,
                  create_patch(project_id, patch_id="p-cand", status="candidate",
                               covers=(6, 10)))

        visible = BibleRepository(db).list_generation_visible(project_id, "outline")
        assert len(visible) == 1
        assert visible[0].payload["covers_from"] == 1

    def test_candidate_outline_stays_out_of_director_snapshot(self, db) -> None:
        """candidate 也不进大纲导演看到的现有大纲快照。

        Agent 看见待确认提案就等于让未确认内容影响后续生成。
        """
        from services.outline_director_service import OutlineDirectorService

        project_id = make_project(db)
        state = StateManager(db)
        service = OutlineService(BibleRepository(db), state)
        apply_now(service, state, create_patch(project_id, status="candidate"))

        snapshots = OutlineDirectorService._existing_outlines.__wrapped__(
            _StubDirector(BibleRepository(db)), project_id
        ) if hasattr(OutlineDirectorService._existing_outlines, "__wrapped__") else \
            OutlineDirectorService._existing_outlines(_StubDirector(BibleRepository(db)), project_id)
        assert snapshots == []


class TestProjectionConsistency:
    """权威资产与运行态投影不一致时必须报明确中文错误，不静默修复。"""

    def test_narrative_line_field_divergence_is_reported(self, db) -> None:
        project_id = make_project(db)
        line_id = make_line(db, project_id, name="主线", last_active_chapter=3)
        state = StateManager(db)
        service = OutlineService(BibleRepository(db), state)
        apply_now(service, state, create_patch(project_id, line_ids=[line_id]))

        lines = NarrativeLineService(BibleRepository(db), ChapterRepository(db), state)
        assert lines.validate_projection_consistency(project_id).consistent

        # 直接改运行态投影，模拟旁路写入。
        db.execute("UPDATE narrative_lines SET last_active_chapter=99 WHERE line_id=?", (line_id,))

        report = lines.validate_projection_consistency(project_id)
        assert not report.consistent
        assert report.mismatches[0].kind is ProjectionMismatchKind.FIELD_DIVERGED
        assert report.mismatches[0].field == "last_active_chapter"
        assert "不一致" in report.mismatches[0].message
        assert "以权威设定为准" in report.mismatches[0].message
        # 校验不得修复。
        assert db.query_scalar(
            "SELECT last_active_chapter FROM narrative_lines WHERE line_id=?", (line_id,)) == 99

    def test_missing_projection_is_reported(self, db) -> None:
        project_id = make_project(db)
        make_line(db, project_id, name="没有投影的线")
        lines = NarrativeLineService(BibleRepository(db), ChapterRepository(db), StateManager(db))

        report = lines.validate_projection_consistency(project_id)
        assert not report.consistent
        assert report.mismatches[0].kind is ProjectionMismatchKind.MISSING_PROJECTION
        assert "缺少运行态投影" in report.mismatches[0].message

    def test_orphan_projection_is_reported(self, db) -> None:
        project_id = make_project(db)
        line_id = make_line(db, project_id)
        state = StateManager(db)
        service = OutlineService(BibleRepository(db), state)
        apply_now(service, state, create_patch(project_id, line_ids=[line_id]))

        # 让权威资产失效（进回收站），投影留着。
        db.execute(
            "INSERT INTO bible_asset_lifecycle (asset_id, lifecycle, changed_by, changed_at)"
            " VALUES (?, 'deleted', 'user', ?)",
            (line_id, "2026-08-15T00:00:00Z"),
        )
        report = NarrativeLineService(
            BibleRepository(db), ChapterRepository(db), state
        ).validate_projection_consistency(project_id)
        assert not report.consistent
        assert any(m.kind is ProjectionMismatchKind.ORPHAN_PROJECTION for m in report.mismatches)

    def test_require_consistent_blocks_with_chinese_message(self, db) -> None:
        """不一致时 require_ 版本抛错，文案说明为什么被拦下。"""
        project_id = make_project(db)
        make_line(db, project_id, name="缺投影的线")
        lines = NarrativeLineService(BibleRepository(db), ChapterRepository(db), StateManager(db))

        with pytest.raises(NarrativeLineProjectionError) as error:
            lines.require_consistent_projection(project_id)
        assert "已阻止本次大纲编排" in str(error.value)
        assert error.value.report.consistent is False

    def test_outline_revision_divergence_is_reported(self, db) -> None:
        project_id = make_project(db)
        state = StateManager(db)
        service = OutlineService(BibleRepository(db), state)
        asset_id = apply_now(service, state, create_patch(project_id))[0]

        db.execute("UPDATE outline_asset_projections SET revision=7 WHERE asset_id=?", (asset_id,))

        report = service.validate_projection_consistency(project_id)
        assert not report.consistent
        kinds = {m.kind for m in report.mismatches}
        assert ProjectionMismatchKind.REVISION_DIVERGED in kinds
        with pytest.raises(OutlineProjectionError, match="不一致"):
            service.require_consistent_projection(project_id)

    def test_outline_line_link_divergence_is_reported(self, db) -> None:
        project_id = make_project(db)
        line_id = make_line(db, project_id)
        state = StateManager(db)
        service = OutlineService(BibleRepository(db), state)
        asset_id = apply_now(service, state, create_patch(project_id, line_ids=[line_id]))[0]

        db.execute(
            "DELETE FROM outline_narrative_line_links WHERE outline_id="
            "(SELECT outline_id FROM outline_asset_projections WHERE asset_id=?)",
            (asset_id,),
        )
        report = service.validate_projection_consistency(project_id)
        assert not report.consistent
        assert any(m.field == "narrative_lines" for m in report.mismatches)
        assert any("不要直接改运行态关联表" in m.message for m in report.mismatches)

    def test_update_without_projection_is_refused(self, db) -> None:
        """投影缺失时更新必须被拒绝，而不是顺手补一条投影。"""
        project_id = make_project(db)
        state = StateManager(db)
        service = OutlineService(BibleRepository(db), state)
        asset_id = apply_now(service, state, create_patch(project_id))[0]
        db.execute("DELETE FROM outline_asset_projections WHERE asset_id=?", (asset_id,))

        request_id = service.create_proposal(
            update_patch(project_id, asset_id, expected_revision=1)
        ).patch.request_id
        state.confirm_action_request(request_id)
        with pytest.raises(CanonWriteError, match="投影缺失"):
            service.apply_confirmed_proposal(request_id)


class TestExplicitRebuildOnly:
    """只有显式调用的重建入口才能重建叙事线投影。"""

    def test_readonly_service_cannot_rebuild(self, db) -> None:
        """不注入 State Manager 的服务连重建的能力都没有。"""
        project_id = make_project(db)
        make_line(db, project_id)
        readonly = NarrativeLineService(BibleRepository(db), ChapterRepository(db))

        with pytest.raises(RuntimeError, match="需要 State Manager"):
            readonly.rebuild_projection(project_id)
        assert db.query_scalar("SELECT COUNT(*) FROM narrative_lines") == 0

    def test_validate_does_not_rebuild(self, db) -> None:
        """校验跑完之后投影仍然缺失——校验只报告，不修。"""
        project_id = make_project(db)
        make_line(db, project_id)
        lines = NarrativeLineService(BibleRepository(db), ChapterRepository(db), StateManager(db))

        assert not lines.validate_projection_consistency(project_id).consistent
        assert db.query_scalar("SELECT COUNT(*) FROM narrative_lines") == 0

    def test_explicit_rebuild_makes_it_consistent(self, db) -> None:
        project_id = make_project(db)
        line_id = make_line(db, project_id, name="主线", last_active_chapter=4)
        lines = NarrativeLineService(BibleRepository(db), ChapterRepository(db), StateManager(db))

        rebuilt = lines.rebuild_projection(project_id)

        assert rebuilt == [line_id]
        assert lines.validate_projection_consistency(project_id).consistent
        assert db.query_scalar(
            "SELECT last_active_chapter FROM narrative_lines WHERE line_id=?", (line_id,)) == 4

    def test_rebuild_overwrites_diverged_projection(self, db) -> None:
        """重建以权威 payload 为准，把旁路改动覆盖回去。"""
        project_id = make_project(db)
        line_id = make_line(db, project_id, last_active_chapter=4)
        lines = NarrativeLineService(BibleRepository(db), ChapterRepository(db), StateManager(db))
        lines.rebuild_projection(project_id)
        db.execute("UPDATE narrative_lines SET last_active_chapter=99, title='被改过' WHERE line_id=?",
                   (line_id,))

        lines.rebuild_projection(project_id)

        row = db.query_one(
            "SELECT title, last_active_chapter FROM narrative_lines WHERE line_id=?", (line_id,))
        assert row["title"] == "主线" and row["last_active_chapter"] == 4

    def test_rebuild_never_touches_bible_assets(self, db) -> None:
        """重建只动运行态投影，权威资产层一个字节都不改。"""
        project_id = make_project(db)
        line_id = make_line(db, project_id)
        before = db.query_one(
            "SELECT payload, status, updated_at FROM bible_assets WHERE asset_id=?", (line_id,))

        NarrativeLineService(
            BibleRepository(db), ChapterRepository(db), StateManager(db)
        ).rebuild_projection(project_id)

        after = db.query_one(
            "SELECT payload, status, updated_at FROM bible_assets WHERE asset_id=?", (line_id,))
        assert dict(before) == dict(after)
        assert db.query_scalar("SELECT COUNT(*) FROM bible_asset_history") == 0

    def test_rebuild_rejects_unknown_project(self, db) -> None:
        with pytest.raises(CanonWriteError, match="不存在"):
            StateManager(db).rebuild_narrative_line_projections("no-such-project")


# ----------------------------------------------------------------------
# 辅助
# ----------------------------------------------------------------------


class _StubDirector:
    """只带 bible_repo 的壳，用来单独调 `_existing_outlines`。

    构造完整的 OutlineDirectorService 需要 Agent 与 Provider，
    而这条测试只关心「快照过滤掉了 candidate」这一件事。
    """

    def __init__(self, bible_repo: BibleRepository) -> None:
        self._bible = bible_repo


def _inject_failure(db, monkeypatch: pytest.MonkeyPatch, needle: str) -> None:
    """让匹配 needle 的第一条写语句抛错。

    同时包 `execute` 与 `execute_many`：叙事线关联走的是 `execute_many`，
    只包前者会让那一步的注入静默失效——测试照样通过，但什么都没验到。
    """
    original_execute = db.execute
    original_many = db.execute_many

    def _matches(sql: str) -> bool:
        return needle in " ".join(sql.lower().split())

    def patched_execute(sql: str, params: Any = ()) -> Any:
        if _matches(sql):
            raise sqlite3.OperationalError(f"注入故障：{needle}")
        return original_execute(sql, params)

    def patched_many(sql: str, seq_params: Any) -> Any:
        if _matches(sql):
            raise sqlite3.OperationalError(f"注入故障：{needle}")
        return original_many(sql, seq_params)

    monkeypatch.setattr(db, "execute", patched_execute)
    monkeypatch.setattr(db, "execute_many", patched_many)
