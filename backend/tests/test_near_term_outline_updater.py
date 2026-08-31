"""近纲滚动更新接线（规格第 16 章第 9 项、第 13 章）。

## 这套用例在防什么

接线之前 `PostcommitService` 的 `near_term_outline_updater` 一直是 `None`，
十项提交后闭环的第 9 项**从未成功过一次**——而 `OutlineDirectorService`
早就把滚动窗口、受保护章节、必须以 update 返回这些判定都写好了。
缺的只有装配。

所以重点不是重测编排（`test_outline_director_service.py` 覆盖那部分），
而是三件接线层的事：

1. 适配器真的把 `propose_rolling_near_term_update` 叫起来了，项目 id 正确；
2. 服务层的中文失败原因能落到闭环审计里，不是异常类名；
3. 近纲仍然止于提案，闭环这条路径一个字节都不写大纲 Canon（最高原则 11、12）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from database.connection import Database
from schemas.outline import OutlinePatch, OutlinePatchProposal
from services.outline_director_service import (
    OutlineDirectorError,
    OutlineGenerationBlocked,
)
from services.postcommit_service import PostcommitService
from tests.conftest_db import make_chapter, make_project, make_test_db, make_volume
from workflows.adapters import NearTermOutlineUpdaterAdapter, WorkflowDomainError


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = make_test_db(tmp_path)
    yield database
    database.close()


class TestNearTermOutlineUpdaterAdapter:
    def test_calls_rolling_update_with_project_id(self, db: Database) -> None:
        """适配器把项目 id 交给滚动更新，并把提案凭据放进返回值。"""
        project_id = make_project(db)
        calls: list[str] = []
        adapter = _adapter(db, calls=calls)

        audit = adapter({"project_id": project_id, "chapter_number": 7})

        assert calls == [project_id]
        #: request_id 必须落进审计：没有它，用户只知道「生成了一条提案」，
        #: 找不到是哪一条。
        assert audit["request_id"] == "req-1"
        assert audit["item_count"] == 1
        assert audit["requires_user_confirm"] is True

    def test_missing_project_id_fails_with_actionable_message(
        self, db: Database
    ) -> None:
        """章节没有项目归属时报错说明发生了什么（规格 23.1），不静默跳过。"""
        adapter = _adapter(db)
        with pytest.raises(WorkflowDomainError, match="没有关联项目"):
            adapter({"chapter_number": 1})

    @pytest.mark.parametrize(
        "error",
        [
            OutlineGenerationBlocked("叙事线投影不一致，请先修复再重试。"),
            OutlineDirectorError("大纲导演未产出合契约的 Patch。"),
        ],
    )
    def test_service_failure_keeps_the_chinese_reason(
        self, db: Database, error: Exception
    ) -> None:
        """服务层写好的中文原因要原样带出去。

        直接放异常过去也能被闭环捕获，但审计里留下的会是异常类名，
        而不是「下一步该做什么」那句话。
        """
        project_id = make_project(db)
        adapter = _adapter(db, raises=error)

        with pytest.raises(WorkflowDomainError) as caught:
            adapter({"project_id": project_id, "chapter_number": 1})

        assert str(error) in str(caught.value)
        assert "滚动近纲更新未完成" in str(caught.value)

    def test_service_is_built_lazily(self, db: Database) -> None:
        """构造适配器不解析模型。

        模型要在节点真正执行时才解析（W24）。若构造期就解析，
        `planning_reasoning` 未绑定会把「一个槽位没配」升级成 sidecar 起不来。
        """
        def factory(job_id: Any) -> Any:
            raise AssertionError("构造适配器时不应该解析模型")

        NearTermOutlineUpdaterAdapter(factory, db)  # 不抛即通过


class TestPostcommitIntegration:
    def test_task_nine_completes_and_records_the_proposal(self, db: Database) -> None:
        """第 9 项跑通，审计里带上提案凭据。"""
        project_id, chapter_id = _committed_chapter(db)
        service = PostcommitService(
            db, near_term_outline_updater=_adapter(db)
        )
        tasks = _schedule_all_tasks(db, chapter_id)

        result = service.run_task(tasks["near_term_outline"])

        assert result.status == "completed", result.error
        audit = db.query_one(
            """
            SELECT outcome, summary_json, written_json
            FROM postcommit_task_audits WHERE task_id = ?
            """,
            (tasks["near_term_outline"],),
        )
        assert audit is not None
        assert audit["outcome"] == "success"
        #: `written_json` 必须是空对象：近纲由用户确认后才由 State Manager 写，
        #: 这一项自己不声称写了任何业务表。
        assert json.loads(audit["written_json"]) == {}
        #: 提案凭据落在 summary 里，用户凭它找回那条待确认提案。
        assert "req-1" in audit["summary_json"]

    def test_task_nine_writes_no_outline_canon(self, db: Database) -> None:
        """跑完之后大纲资产表没有多出任何 canon 行（最高原则 11、12）。"""
        project_id, chapter_id = _committed_chapter(db)
        service = PostcommitService(db, near_term_outline_updater=_adapter(db))
        tasks = _schedule_all_tasks(db, chapter_id)

        service.run_task(tasks["near_term_outline"])

        canon_outlines = db.query_scalar(
            """
            SELECT COUNT(*) FROM bible_assets
            WHERE project_id = ? AND asset_type = 'outline' AND status = 'canon'
            """,
            (project_id,),
        )
        assert canon_outlines == 0

    def test_without_updater_task_nine_still_fails_readably(
        self, db: Database
    ) -> None:
        """未注入更新器时保持失败且原因可读——不能假装完成。

        这一项按规格明文需要大纲导演 Agent，用确定性代码假装完成会让用户
        以为近纲已经跟着推进了（规格 7.5）。
        """
        _, chapter_id = _committed_chapter(db)
        service = PostcommitService(db)
        tasks = _schedule_all_tasks(db, chapter_id)

        result = service.run_task(tasks["near_term_outline"])

        assert result.status == "failed"
        assert "大纲导演" in (result.error or "")

    def test_run_task_of_type_targets_task_nine(self, db: Database) -> None:
        """定点触发第 9 项时不连带跑掉别的九项。"""
        _, chapter_id = _committed_chapter(db)
        tasks = _schedule_all_tasks(db, chapter_id)
        service = PostcommitService(db, near_term_outline_updater=_adapter(db))

        result = service.run_task_of_type(
            chapter_id=chapter_id, task_type="near_term_outline"
        )

        assert result is not None and result.status == "completed", (
            result.error if result else None
        )
        assert (
            db.query_scalar(
                "SELECT status FROM postcommit_tasks WHERE task_id = ?",
                (tasks["summary"],),
            )
            == "pending"
        )


# ============================================================================
# 辅助
# ============================================================================


def _adapter(
    db: Database,
    *,
    calls: list[str] | None = None,
    raises: Exception | None = None,
) -> NearTermOutlineUpdaterAdapter:
    """造一个把服务层替换掉的适配器。

    替掉 `_build_service` 而不是替掉 Agent：这套用例验的是接线，
    编排本身在 `test_outline_director_service.py` 里已有覆盖，
    在这里再走一遍要备齐卷纲、叙事线投影等一整套前置状态。
    """
    adapter = NearTermOutlineUpdaterAdapter(_unused_factory, db)

    class _Service:
        def propose_rolling_near_term_update(
            self, project_id: str, *, job_id: str | None = None
        ) -> OutlinePatchProposal:
            if calls is not None:
                calls.append(project_id)
            if raises is not None:
                raise raises
            return _proposal(project_id)

    adapter._build_service = _Service  # type: ignore[method-assign]
    return adapter


def _unused_factory(job_id: Any) -> Any:
    raise AssertionError("本用例不应解析模型")


def _proposal(project_id: str) -> OutlinePatchProposal:
    """一条合契约的近纲更新提案。

    用真的 `OutlinePatch` 而不是替身：`target_status` 不得为 canon、更新项必须
    带 `expected_revision` 这两条是契约层强制的，用替身就绕过了。
    """
    patch = OutlinePatch(
        patch_id="patch-1",
        project_id=project_id,
        request_id="req-1",
        reason="第 8 章提交后，把第 9 到 13 章近纲往前推。",
        items=[
            {
                "operation": "update",
                "asset_id": "ast-outline-1",
                "expected_revision": 2,
                "target_status": "plan",
                "draft": {
                    "level": "near_term",
                    "name": "第 9 到 13 章近纲",
                    "content": "第 9 章交代北境驿站的来意……",
                    "covers_from": 9,
                    "covers_to": 13,
                },
            }
        ],
    )
    return OutlinePatchProposal(patch=patch, summary="近纲提案已创建，等待确认。")


def _committed_chapter(db: Database) -> tuple[str, str]:
    """一个已提交章节。返回 `(project_id, chapter_id)`。"""
    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(
        db, project_id, volume_id, number=1,
        content="她在驿站的火塘边坐下。", status="committed",
    )
    return project_id, chapter_id


def _schedule_all_tasks(db: Database, chapter_id: str) -> dict[str, str]:
    """入队这一章的十项后处理任务，返回 `task_type → task_id`。"""
    from database.state_manager import StateManager as _SM
    from database.state_manager import utcnow_iso

    _SM(db)._schedule_postcommit_tasks(chapter_id, utcnow_iso())
    return {
        str(row["task_type"]): str(row["task_id"])
        for row in db.query_all(
            "SELECT task_id, task_type FROM postcommit_tasks WHERE chapter_id = ?",
            (chapter_id,),
        )
    }
