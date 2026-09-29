"""前几章的章末钩子类型要能被读到，蓝图网关 B1.e 才有依据（真实模型长跑第 3 章撞到）。

此前 `state.recent_hook_types` 从没被赋值：B1.e 永远拿到空列表、从未生效；真正拦章的
是节奏 Agent 自己猜的连续章数。
"""

from __future__ import annotations

from schemas.chapter_operations import GenerateChapterRequest
from services.commit_service import CommitService
from services.hook_history import recent_hook_types
from tests.conftest_db import make_chapter
from tests.test_ui_workflow_repair import options, wait, workflow  # noqa: F401  （夹具）
from workflows.adapters import _render_hook_history


def _generate_and_commit(executor, operations, jobs, db, project_id, chapter_id):
    job_id = wait(executor, operations.generate_chapter(chapter_id, GenerateChapterRequest(
        project_id=project_id, generation_params=options(candidate_count=1),
    )))
    state = jobs.workflow_snapshot(job_id)
    executor.resolve_interrupt(job_id, "approved", {
        "draft_hash": state["draft_hash"], "candidate_id": state["selected_candidate_id"],
    })
    commits = CommitService(db)
    prepared = commits.prepare_commit(chapter_id)
    commits.commit_chapter(chapter_id, base_draft_hash=prepared.draft_hash, selected_proposal_ids=[])
    return state["blueprint"]["reader_pull"]["hook_type"]


def test_reads_hook_type_of_the_committed_previous_chapter(workflow):  # noqa: F811
    db, project_id, chapter_id, _, executor, operations, jobs, _, _, _ = workflow
    hook = _generate_and_commit(executor, operations, jobs, db, project_id, chapter_id)
    volume_id = db.query_scalar("SELECT volume_id FROM chapters WHERE chapter_id = ?", (chapter_id,))
    second = make_chapter(db, project_id, volume_id, number=2, content="")

    assert recent_hook_types(db, second, limit=2) == [hook]


def test_uncommitted_or_missing_previous_chapter_gives_no_history(workflow):  # noqa: F811
    """前一章没提交：不知道它的钩子，不能往更早的章接着数。"""
    db, project_id, chapter_id, _, _, _, _, _, _, _ = workflow
    volume_id = db.query_scalar("SELECT volume_id FROM chapters WHERE chapter_id = ?", (chapter_id,))
    second = make_chapter(db, project_id, volume_id, number=2, content="")

    assert recent_hook_types(db, second, limit=2) == []
    assert recent_hook_types(db, None, limit=2) == []


def test_planning_is_told_to_change_when_the_limit_is_near() -> None:
    text = _render_hook_history({"recent_hook_types": ["suspense", "suspense"], "max_same_hook_type_streak": 3})
    assert "悬念（suspense）、悬念（suspense）" in text
    assert "必须换一种 hook_type" in text


def test_planning_sees_history_without_a_warning_when_far_from_the_limit() -> None:
    text = _render_hook_history({"recent_hook_types": ["crisis"], "max_same_hook_type_streak": 3})
    assert "危机（crisis）" in text
    assert "必须换" not in text


def test_no_history_renders_nothing() -> None:
    assert _render_hook_history({"recent_hook_types": []}) == ""
