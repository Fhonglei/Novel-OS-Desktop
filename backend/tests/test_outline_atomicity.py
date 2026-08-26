"""故障注入下的事务原子性（规格 23.1「数据库写入必须用事务，失败回滚」）。

三条写入路径分别注入失败：

- `apply_confirmed_outline_patch()`（新建与滚动更新两种形态）
- `rebuild_narrative_line_projections()`

注入只作用于测试数据库的 `Database` 实例方法，不改动生产代码、不放宽任何
守卫。验的性质与失败原因无关：**六类表加提案 applied_at 必须全部回到事务前
的状态**，不能有部分写入、孤儿投影或脏关联。

为什么必须逐步注入：真实约束冲突只能打到少数几步，而「回滚是否彻底」在每
一步都可能不同——某一步之前的写入若在另一个连接或另一个事务里，就会留下
残留，而那种残留要到几十章后才表现为「投影和设定库对不上」。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from database.repositories import BibleRepository
from database.state_manager import CanonWriteError, StateManager
from tests.conftest_db import make_asset, make_project, make_test_db
from tests.conftest_outline import (
    apply_now,
    create_outline_patch,
    make_outline_service,
    update_outline_patch,
)

#: apply 路径写到的六类表。顺序即写入顺序。
SIX_TABLES = (
    "bible_assets",
    "outlines",
    "outline_asset_projections",
    "narrative_lines",
    "outline_narrative_line_links",
    "bible_asset_history",
)


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


def make_line(db, project_id: str, *, name: str = "主线") -> str:
    return make_asset(
        db, project_id, asset_type="narrative_line", name=name,
        payload={"line_type": "main", "state": "active", "stall_threshold": 10},
        status="plan",
    )


def table_counts(db, project_id: str) -> dict[str, int]:
    """六类表的当前行数快照。"""
    return {
        "bible_assets": db.query_scalar(
            "SELECT COUNT(*) FROM bible_assets WHERE project_id=? AND asset_type='outline'",
            (project_id,)),
        "outlines": db.query_scalar("SELECT COUNT(*) FROM outlines WHERE project_id=?", (project_id,)),
        "outline_asset_projections": db.query_scalar(
            "SELECT COUNT(*) FROM outline_asset_projections WHERE project_id=?", (project_id,)),
        "narrative_lines": db.query_scalar(
            "SELECT COUNT(*) FROM narrative_lines WHERE project_id=?", (project_id,)),
        "outline_narrative_line_links": db.query_scalar(
            "SELECT COUNT(*) FROM outline_narrative_line_links"),
        "bible_asset_history": db.query_scalar("SELECT COUNT(*) FROM bible_asset_history"),
    }


def inject_failure(db, monkeypatch: pytest.MonkeyPatch, needle: str) -> None:
    """让第一条匹配 needle 的写语句抛错。

    同时包 `execute` 与 `execute_many`：叙事线关联走 `execute_many`，
    只包前者会让那一步的注入静默失效——测试照样通过，却什么都没验到。
    """
    original_execute = db.execute
    original_many = db.execute_many

    def matches(sql: str) -> bool:
        return needle in " ".join(sql.lower().split())

    def patched_execute(sql: str, params: Any = ()) -> Any:
        if matches(sql):
            raise sqlite3.OperationalError(f"注入故障：{needle}")
        return original_execute(sql, params)

    def patched_many(sql: str, seq_params: Any) -> Any:
        if matches(sql):
            raise sqlite3.OperationalError(f"注入故障：{needle}")
        return original_many(sql, seq_params)

    monkeypatch.setattr(db, "execute", patched_execute)
    monkeypatch.setattr(db, "execute_many", patched_many)


def assert_no_orphans(db) -> None:
    """没有孤儿投影、没有脏关联。

    这三条是「部分写入」最典型的残留形态，行数相等也可能踩到——
    例如投影指向一条不存在的 outlines 行。
    """
    assert db.query_scalar(
        """SELECT COUNT(*) FROM outline_asset_projections p
           LEFT JOIN outlines o ON o.outline_id = p.outline_id WHERE o.outline_id IS NULL"""
    ) == 0, "存在指向不存在 outlines 行的孤儿投影"
    assert db.query_scalar(
        """SELECT COUNT(*) FROM outline_asset_projections p
           LEFT JOIN bible_assets a ON a.asset_id = p.asset_id WHERE a.asset_id IS NULL"""
    ) == 0, "存在指向不存在权威资产的孤儿投影"
    assert db.query_scalar(
        """SELECT COUNT(*) FROM outline_narrative_line_links l
           LEFT JOIN outlines o ON o.outline_id = l.outline_id WHERE o.outline_id IS NULL"""
    ) == 0, "存在指向不存在 outlines 行的脏关联"


# ======================================================================
# apply 路径：新建
# ======================================================================


class TestApplyCreateAtomicity:
    FAILURE_POINTS = [
        ("insert into narrative_lines", "叙事线投影"),
        ("insert into bible_assets", "权威资产"),
        ("insert into bible_asset_history", "变更历史"),
        ("insert into outlines", "运行态大纲"),
        ("insert into outline_asset_projections", "投影关联"),
        ("insert into outline_narrative_line_links", "叙事线关联"),
        ("update outline_patch_proposals", "提案标记"),
    ]

    @pytest.mark.parametrize("needle,label", FAILURE_POINTS,
                             ids=[p[1] for p in FAILURE_POINTS])
    def test_failure_at_each_stage_rolls_back_all_six_tables(
        self, db, monkeypatch: pytest.MonkeyPatch, needle: str, label: str
    ) -> None:
        project_id = make_project(db)
        line_id = make_line(db, project_id)
        service, state = make_outline_service(db)
        request_id = service.create_proposal(
            create_outline_patch(project_id, line_ids=[line_id])
        ).patch.request_id
        state.confirm_action_request(request_id)
        before = table_counts(db, project_id)

        inject_failure(db, monkeypatch, needle)

        with pytest.raises(sqlite3.OperationalError, match="注入故障"):
            service.apply_confirmed_proposal(request_id)

        monkeypatch.undo()
        assert table_counts(db, project_id) == before, f"{label} 阶段失败后有部分写入"
        assert_no_orphans(db)
        # 单据没被标记已应用，用户修好问题后可以重试。
        assert db.query_scalar(
            "SELECT applied_at FROM outline_patch_proposals WHERE request_id=?", (request_id,)
        ) is None
        assert db.query_scalar(
            "SELECT status FROM chat_action_requests WHERE request_id=?", (request_id,)
        ) == "confirmed"

    def test_retry_after_failure_succeeds_cleanly(
        self, db, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """回滚彻底的证据：故障消失后重试一次就能干净写入。"""
        project_id = make_project(db)
        line_id = make_line(db, project_id)
        service, state = make_outline_service(db)
        request_id = service.create_proposal(
            create_outline_patch(project_id, line_ids=[line_id])
        ).patch.request_id
        state.confirm_action_request(request_id)

        inject_failure(db, monkeypatch, "insert into outline_asset_projections")
        with pytest.raises(sqlite3.OperationalError):
            service.apply_confirmed_proposal(request_id)
        monkeypatch.undo()

        asset_ids = service.apply_confirmed_proposal(request_id)

        assert len(asset_ids) == 1
        counts = table_counts(db, project_id)
        assert counts["bible_assets"] == 1 and counts["outlines"] == 1
        assert counts["outline_asset_projections"] == 1
        assert service.validate_projection_consistency(project_id).consistent
        assert_no_orphans(db)

    def test_business_error_mid_patch_reports_chinese_and_rolls_back(self, db) -> None:
        """真实业务失败（跨项目关联）也必须全回滚并给中文说明。"""
        project_id = make_project(db)
        other = make_project(db, title="另一本书")
        foreign_line = make_line(db, other, name="别人的主线")
        service, state = make_outline_service(db)
        good = create_outline_patch(project_id, patch_id="two-items").items[0]
        bad = create_outline_patch(
            project_id, patch_id="two-items-bad", covers=(6, 10), line_ids=[foreign_line]
        ).items[0]
        from schemas.outline import OutlinePatch

        patch = OutlinePatch(patch_id="two-items", project_id=project_id,
                             items=[good, bad], reason="跨项目关联")
        request_id = service.create_proposal(patch).patch.request_id
        state.confirm_action_request(request_id)
        before = table_counts(db, project_id)

        with pytest.raises(CanonWriteError) as error:
            service.apply_confirmed_proposal(request_id)

        assert "同一项目" in str(error.value)
        assert table_counts(db, project_id) == before
        assert_no_orphans(db)


# ======================================================================
# apply 路径：滚动更新
# ======================================================================


class TestApplyRollingUpdateAtomicity:
    FAILURE_POINTS = [
        ("insert into narrative_lines", "叙事线投影"),
        ("update bible_assets", "权威资产"),
        ("insert into bible_asset_history", "变更历史"),
        ("update outlines", "运行态大纲"),
        ("update outline_asset_projections", "投影 revision"),
        ("delete from outline_narrative_line_links", "旧关联清理"),
        ("insert into outline_narrative_line_links", "新关联写入"),
        ("update outline_patch_proposals", "提案标记"),
    ]

    @pytest.mark.parametrize("needle,label", FAILURE_POINTS,
                             ids=[p[1] for p in FAILURE_POINTS])
    def test_rolling_update_failure_keeps_revision_and_content(
        self, db, monkeypatch: pytest.MonkeyPatch, needle: str, label: str
    ) -> None:
        project_id = make_project(db)
        line_id = make_line(db, project_id)
        service, state = make_outline_service(db)
        asset_id = apply_now(service, state, create_outline_patch(
            project_id, patch_id="seed", content="旧内容", line_ids=[line_id]))[0]
        before = table_counts(db, project_id)
        before_row = dict(db.query_one(
            """SELECT a.name, a.payload, o.content, o.revision AS outline_revision,
                      p.revision AS projection_revision
               FROM bible_assets a
               JOIN outline_asset_projections p ON p.asset_id = a.asset_id
               JOIN outlines o ON o.outline_id = p.outline_id
               WHERE a.asset_id = ?""", (asset_id,)))
        before_links = {
            row["line_asset_id"] for row in BibleRepository(db).list_outline_line_links(asset_id)
        }
        request_id = service.create_proposal(update_outline_patch(
            project_id, asset_id, expected_revision=1, content="新内容", line_ids=[line_id]
        )).patch.request_id
        state.confirm_action_request(request_id)

        inject_failure(db, monkeypatch, needle)

        with pytest.raises(sqlite3.OperationalError, match="注入故障"):
            service.apply_confirmed_proposal(request_id)

        monkeypatch.undo()
        assert table_counts(db, project_id) == before, f"{label} 阶段失败后行数变了"
        after_row = dict(db.query_one(
            """SELECT a.name, a.payload, o.content, o.revision AS outline_revision,
                      p.revision AS projection_revision
               FROM bible_assets a
               JOIN outline_asset_projections p ON p.asset_id = a.asset_id
               JOIN outlines o ON o.outline_id = p.outline_id
               WHERE a.asset_id = ?""", (asset_id,)))
        assert after_row == before_row, f"{label} 阶段失败后内容或 revision 被部分修改"
        assert {
            row["line_asset_id"] for row in BibleRepository(db).list_outline_line_links(asset_id)
        } == before_links
        assert_no_orphans(db)
        assert db.query_scalar(
            "SELECT applied_at FROM outline_patch_proposals WHERE request_id=?", (request_id,)
        ) is None
        assert service.validate_projection_consistency(project_id).consistent

    def test_rolling_update_retry_after_failure_is_clean(
        self, db, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        project_id = make_project(db)
        service, state = make_outline_service(db)
        asset_id = apply_now(service, state, create_outline_patch(
            project_id, patch_id="seed", content="旧内容"))[0]
        request_id = service.create_proposal(update_outline_patch(
            project_id, asset_id, expected_revision=1, content="新内容"
        )).patch.request_id
        state.confirm_action_request(request_id)

        inject_failure(db, monkeypatch, "update outline_asset_projections")
        with pytest.raises(sqlite3.OperationalError):
            service.apply_confirmed_proposal(request_id)
        monkeypatch.undo()

        service.apply_confirmed_proposal(request_id)

        row = db.query_one(
            """SELECT o.content, o.revision AS outline_revision, p.revision AS projection_revision
               FROM outline_asset_projections p JOIN outlines o ON o.outline_id = p.outline_id
               WHERE p.asset_id = ?""", (asset_id,))
        assert row["content"] == "新内容"
        assert (row["outline_revision"], row["projection_revision"]) == (2, 2)
        assert service.validate_projection_consistency(project_id).consistent


# ======================================================================
# rebuild 路径
# ======================================================================


class TestRebuildProjectionAtomicity:
    def test_failure_midway_leaves_no_partial_projection(
        self, db, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """多条线重建时中途失败，一条投影都不能留下。"""
        project_id = make_project(db)
        for name in ("甲线", "乙线", "丙线"):
            make_line(db, project_id, name=name)
        state = StateManager(db)
        assert db.query_scalar("SELECT COUNT(*) FROM narrative_lines") == 0

        calls = {"n": 0}
        original = db.execute

        def fail_on_second(sql: str, params: Any = ()) -> Any:
            if "insert into narrative_lines" in " ".join(sql.lower().split()):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise sqlite3.OperationalError("注入故障：第二条投影")
            return original(sql, params)

        monkeypatch.setattr(db, "execute", fail_on_second)

        with pytest.raises(sqlite3.OperationalError, match="注入故障"):
            state.rebuild_narrative_line_projections(project_id)

        monkeypatch.undo()
        assert db.query_scalar("SELECT COUNT(*) FROM narrative_lines") == 0, "第一条投影没被回滚"
        # 权威资产层与历史表一个字节都不该动。
        assert db.query_scalar("SELECT COUNT(*) FROM bible_asset_history") == 0

    def test_rebuild_failure_does_not_touch_bible_assets(
        self, db, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        project_id = make_project(db)
        line_id = make_line(db, project_id)
        before = dict(db.query_one(
            "SELECT payload, status, updated_at FROM bible_assets WHERE asset_id=?", (line_id,)))

        inject_failure(db, monkeypatch, "insert into narrative_lines")
        with pytest.raises(sqlite3.OperationalError):
            StateManager(db).rebuild_narrative_line_projections(project_id)
        monkeypatch.undo()

        after = dict(db.query_one(
            "SELECT payload, status, updated_at FROM bible_assets WHERE asset_id=?", (line_id,)))
        assert after == before

    def test_existing_projection_survives_failed_rebuild(
        self, db, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """已有投影在失败的重建后保持原值，不被改成一半。"""
        project_id = make_project(db)
        line_id = make_line(db, project_id)
        state = StateManager(db)
        state.rebuild_narrative_line_projections(project_id)
        before = dict(db.query_one("SELECT * FROM narrative_lines WHERE line_id=?", (line_id,)))
        # 改权威 payload，让重建本来会把投影改掉。
        state.update_asset(
            line_id,
            payload={"line_type": "main", "state": "active", "stall_threshold": 3,
                     "last_active_chapter": 9},
            reason="调整叙事线",
        )

        inject_failure(db, monkeypatch, "insert into narrative_lines")
        with pytest.raises(sqlite3.OperationalError):
            state.rebuild_narrative_line_projections(project_id)
        monkeypatch.undo()

        after = dict(db.query_one("SELECT * FROM narrative_lines WHERE line_id=?", (line_id,)))
        assert after == before, "失败的重建改动了已有投影"

    def test_unknown_project_is_chinese_error_before_any_write(self, db) -> None:
        with pytest.raises(CanonWriteError, match="不存在"):
            StateManager(db).rebuild_narrative_line_projections("no-such-project")
        assert db.query_scalar("SELECT COUNT(*) FROM narrative_lines") == 0


# ======================================================================
# 守卫没有被放宽
# ======================================================================


class TestGuardsStillHold:
    def test_injection_only_affects_test_double(self, db, monkeypatch: pytest.MonkeyPatch) -> None:
        """注入是给测试库的实例打补丁，撤销后生产行为完全恢复。"""
        project_id = make_project(db)
        service, state = make_outline_service(db)
        inject_failure(db, monkeypatch, "insert into bible_assets")
        monkeypatch.undo()

        asset_id = apply_now(service, state, create_outline_patch(project_id))[0]

        assert db.query_scalar("SELECT status FROM bible_assets WHERE asset_id=?", (asset_id,)) == "plan"

    def test_state_manager_source_has_no_bypass_flag(self) -> None:
        """生产代码里不得出现「跳过事务」「忽略失败」这类开关。"""
        text = (Path(__file__).resolve().parent.parent / "database" / "state_manager.py").read_text(
            encoding="utf-8"
        )
        for forbidden in ("skip_transaction", "ignore_errors", "force_write", "allow_partial"):
            assert forbidden not in text, f"state_manager 出现了绕过开关 {forbidden!r}"

    def test_apply_still_requires_confirmation_after_failed_attempt(
        self, db, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """失败一次不会让确认闸门失效：未确认的单据仍然拒绝。"""
        project_id = make_project(db)
        service, _ = make_outline_service(db)
        request_id = service.create_proposal(create_outline_patch(project_id)).patch.request_id

        inject_failure(db, monkeypatch, "insert into bible_assets")
        with pytest.raises(CanonWriteError, match="confirmed"):
            service.apply_confirmed_proposal(request_id)
        monkeypatch.undo()

        with pytest.raises(CanonWriteError, match="confirmed"):
            service.apply_confirmed_proposal(request_id)
