"""审校已有正文：手写或导入的章节终于能走到提交（规格 16 章、原则 13）。

此前两个缺陷叠在一起：
- `chapter_review` 走整章生成链，对手写稿点「审校」得到的是一章新写的正文；
- 提交闸门要求「最近一次任务已通过人审」，手写章节从没跑过任务，永远提交不了。

这里用真实生产图与本地替身跑完整条路：审校 → 人审批准 → 提交，断言写手一次
都没被调用、提交进 Canon 的就是作者写的那一份。
"""

from __future__ import annotations

import pytest

from database.repositories import ChapterRepository
from schemas.chapter_operations import ReviewChapterRequest
from services.chapter_operations_service import ChapterOperationConflictError
from services.commit_service import CommitService
from tests.conftest_db import make_chapter
from tests.test_ui_workflow_repair import wait, workflow  # noqa: F401  （夹具）

AUTHOR_TEXT = "沈砚把船桨横在膝上，听着水声一寸一寸地退。对岸有人在等。"


def _handwritten(db, project_id, chapter_id):
    db.execute(
        "UPDATE chapters SET draft_content = ?, content = '', status = 'drafting' WHERE chapter_id = ?",
        (AUTHOR_TEXT, chapter_id),
    )


def test_review_does_not_rewrite_the_authors_text(workflow):  # noqa: F811
    db, project_id, chapter_id, store, executor, operations, jobs, writer, _, reviewers = workflow
    _handwritten(db, project_id, chapter_id)

    job_id = wait(executor, operations.review_chapter(chapter_id, ReviewChapterRequest(project_id=project_id)))

    assert writer.calls == [], "审校不该调用写手：作者要的是意见，不是一章新写的正文"
    # 三个审稿视角看到的就是作者的字。
    assert all(reviewer.texts == [AUTHOR_TEXT] for reviewer in reviewers)
    state = jobs.workflow_snapshot(job_id)
    assert state["prose_draft"] == AUTHOR_TEXT
    # 修订轮数为 0：不自动改作者的字，直接进人审。
    assert store.get_required(job_id)["status"] == "awaiting_user"


def test_reviewed_handwritten_chapter_can_be_committed(workflow):  # noqa: F811
    db, project_id, chapter_id, _, executor, operations, jobs, _, _, _ = workflow
    _handwritten(db, project_id, chapter_id)
    commits = CommitService(db)

    before = commits.prepare_commit(chapter_id)
    assert before.awaiting_explicit_commit is False, "前提：没审校之前闸门是关的"

    job_id = wait(executor, operations.review_chapter(chapter_id, ReviewChapterRequest(project_id=project_id)))
    state = jobs.workflow_snapshot(job_id)
    executor.resolve_interrupt(job_id, "approved", {
        "draft_hash": state["draft_hash"], "candidate_id": state["selected_candidate_id"],
    })

    prepared = commits.prepare_commit(chapter_id)
    assert prepared.awaiting_explicit_commit is True
    commits.commit_chapter(chapter_id, base_draft_hash=prepared.draft_hash, selected_proposal_ids=[])

    chapter = ChapterRepository(db).get(chapter_id)
    assert chapter["status"] == "committed"
    assert chapter["content"] == AUTHOR_TEXT


def test_review_uses_committed_content_only_when_there_is_no_draft(workflow):  # noqa: F811
    db, project_id, chapter_id, _, executor, operations, jobs, _, _, _ = workflow
    # 夹具的章节只有 content、没有草稿、状态非 committed：审校那份 content。
    job_id = wait(executor, operations.review_chapter(chapter_id, ReviewChapterRequest(project_id=project_id)))
    assert jobs.workflow_snapshot(job_id)["prose_draft"] == "作者原有正文。"


def test_empty_chapter_is_refused_before_any_call(workflow):  # noqa: F811
    db, project_id, _, _, _, operations, _, writer, _, reviewers = workflow
    volume_id = db.query_scalar("SELECT volume_id FROM volumes WHERE project_id = ?", (project_id,))
    empty = make_chapter(db, project_id, volume_id, number=2, content="")

    with pytest.raises(ChapterOperationConflictError, match="没有正文"):
        operations.review_chapter(empty, ReviewChapterRequest(project_id=project_id))
    assert writer.calls == [] and all(reviewer.texts == [] for reviewer in reviewers)


def test_committed_chapter_without_new_draft_is_refused(workflow):  # noqa: F811
    db, project_id, chapter_id, _, _, operations, _, _, _, _ = workflow
    db.execute("UPDATE chapters SET status = 'committed', draft_content = NULL WHERE chapter_id = ?", (chapter_id,))

    with pytest.raises(ChapterOperationConflictError, match="已经提交"):
        operations.review_chapter(chapter_id, ReviewChapterRequest(project_id=project_id))


def test_generate_path_is_untouched(workflow):  # noqa: F811
    """对照：生成本章仍然调用写手。只有 chapter_review 走审校已有正文。"""
    from schemas.chapter_operations import GenerateChapterRequest
    from tests.test_ui_workflow_repair import options

    _, project_id, chapter_id, _, executor, operations, _, writer, _, _ = workflow
    wait(executor, operations.generate_chapter(chapter_id, GenerateChapterRequest(
        project_id=project_id, generation_params=options(candidate_count=1),
    )))
    assert len(writer.calls) == 1
