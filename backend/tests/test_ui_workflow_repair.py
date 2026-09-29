"""审查报告第一批：用真实生产图与本地替身验证蓝图、候选、人审，不调用模型。"""

from __future__ import annotations

import hashlib
from dataclasses import replace

import pytest

from database.job_store import JobStore
from database.repositories import ChapterRepository, ContextPacketRepository, JobRepository, ProjectRepository, StoryHealthRepository
from schemas.chapter_operations import GenerateBlueprintRequest, GenerateChapterRequest, GenerationOptions
from services.chapter_operations_service import ChapterOperationConflictError, ChapterOperationsService
from services.job_event_bus import JobEventBus
from services.job_execution import CancellationRegistry
from services.jobs_service import JobsService
from services.dashboard_service import DashboardService
from services.revision_patch_service import RevisionPatchConflictError, RevisionPatchService
from services.stats_service import StatsService
from schemas.writing import RevisionPatchStatus
from tests.conftest_db import make_chapter, make_job, make_project, make_test_db, make_volume
from tests.test_w26_interrupt_resume import _Revisor, _deps
from workflows.executor import ChapterWorkflowExecutor
from workflows.ports import WorkflowDomainError


class CountingWriter:
    def __init__(self):
        self.calls = []

    def write(self, **kwargs):
        self.calls.append(kwargs["context"])
        return f"第 {len(self.calls)} 份候选正文，人物开始行动。"


class CountingReviewer:
    def __init__(self):
        self.texts = []

    def review(self, **kwargs):
        self.texts.append(kwargs["context"]["prose_draft"])
        return []


class RecordingRevisor(_Revisor):
    def __init__(self):
        super().__init__()
        self.contexts = []

    def revise(self, **kwargs):
        self.contexts.append(kwargs["context"])
        return super().revise(**kwargs)


@pytest.fixture
def workflow(tmp_path):
    db = make_test_db(tmp_path, "ui-workflow.db")
    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, content="作者原有正文。")
    bus = JobEventBus()
    store = JobStore(db, event_publisher=bus)
    cancellation = CancellationRegistry()
    writer = CountingWriter()
    revisor = RecordingRevisor()
    reviewers = [CountingReviewer() for _ in range(3)]
    deps = replace(_deps(writer, revisor), cancellation=cancellation,
                   reviewer_reader=reviewers[0], reviewer_professional=reviewers[1], reviewer_editor=reviewers[2])
    executor = ChapterWorkflowExecutor(db=db, job_store=store, job_event_bus=bus,
                                       cancellation=cancellation, deps=deps)
    operations = ChapterOperationsService(
        chapter_repo=ChapterRepository(db), project_repo=ProjectRepository(db), job_repo=JobRepository(db),
        job_store=store, executor=executor,
    )
    jobs = JobsService(job_store=store, job_repo=JobRepository(db), context_repo=ContextPacketRepository(db),
                       cancellation=cancellation, executor=executor)
    yield db, project_id, chapter_id, store, executor, operations, jobs, writer, revisor, reviewers
    executor.shutdown()
    db.close()


def wait(executor, accepted):
    executor._futures[accepted.job.job_id].result(timeout=10)
    return accepted.job.job_id


def options(**overrides):
    return GenerationOptions(**{
        "candidate_count": 2, "revision_max_rounds": 0, "chapter_target_words": 4200,
        "chapter_word_tolerance": 0.3, "chapter_token_budget": None, **overrides,
    })


def test_blueprint_button_stops_before_writing_and_uses_real_planning_artifacts(workflow):
    db, project_id, chapter_id, store, executor, operations, jobs, writer, _, reviewers = workflow
    accepted = operations.generate_blueprint(chapter_id, GenerateBlueprintRequest(project_id=project_id, instruction="推进城门冲突"))
    job_id = wait(executor, accepted)
    state = jobs.workflow_snapshot(job_id)
    assert store.get_required(job_id)["status"] == "completed"
    assert state["operation"] == "blueprint_generate"
    assert state["blueprint"] and state["pacing_plan"] and state["foreshadow_plan"]
    assert len(state["blueprint_hash"]) == 64
    assert state["prose_draft"] is None
    assert writer.calls == []
    assert all(reviewer.texts == [] for reviewer in reviewers)
    assert ChapterRepository(db).get(chapter_id)["content"] == "作者原有正文。"


def test_generation_freezes_confirmed_blueprint_and_per_run_options(workflow):
    db, project_id, chapter_id, store, executor, operations, jobs, writer, _, _ = workflow
    blueprint_job = wait(executor, operations.generate_blueprint(chapter_id, GenerateBlueprintRequest(project_id=project_id)))
    original = jobs.workflow_snapshot(blueprint_job)
    edited = {**original["blueprint"], "chapter_goal": "作者确认的特殊目标"}
    executor.update_blueprint(job_id=blueprint_job, project_id=project_id, chapter_id=chapter_id, blueprint=edited)
    state = jobs.workflow_snapshot(blueprint_job)
    assert state["pacing_plan"] is None
    assert state["foreshadow_plan"] is None
    assert state["blueprint_hash"] != original["blueprint_hash"]
    # 再规划只补配套计划，不会把作者的目标换回模型旧目标。
    planned = wait(executor, operations.generate_blueprint(chapter_id, GenerateBlueprintRequest(
        project_id=project_id, blueprint_job_id=blueprint_job, blueprint_hash=state["blueprint_hash"],
    )))
    state = jobs.workflow_snapshot(planned)
    assert state["blueprint"]["chapter_goal"] == "作者确认的特殊目标"
    generated = wait(executor, operations.generate_chapter(chapter_id, GenerateChapterRequest(
        project_id=project_id, blueprint_job_id=planned, blueprint_hash=state["blueprint_hash"], generation_params=options(),
    )))
    assert store.get_required(generated)["status"] == "awaiting_user"
    assert len(writer.calls) == 2
    assert all(call["chapter_blueprint"]["chapter_goal"] == "作者确认的特殊目标" for call in writer.calls)
    assert all(call["chapter_target_words"] == 4200 for call in writer.calls)
    assert all(call["pacing_plan"] == state["pacing_plan"] for call in writer.calls)
    assert jobs.workflow_snapshot(generated)["blueprint_source_job_id"] == planned
    assert ProjectRepository(db).get(project_id)["chapter_target_words"] == 3000
    assert ChapterRepository(db).get(chapter_id)["content"] == "作者原有正文。"


def test_stale_or_foreign_blueprint_is_rejected_before_creating_a_job(workflow):
    db, project_id, chapter_id, _, executor, operations, jobs, _, _, _ = workflow
    source = wait(executor, operations.generate_blueprint(chapter_id, GenerateBlueprintRequest(project_id=project_id)))
    count = db.query_scalar("SELECT COUNT(*) FROM jobs")
    with pytest.raises(ChapterOperationConflictError, match="蓝图已被修改"):
        operations.generate_chapter(chapter_id, GenerateChapterRequest(
            project_id=project_id, blueprint_job_id=source, blueprint_hash="0" * 64,
        ))
    assert db.query_scalar("SELECT COUNT(*) FROM jobs") == count
    other = make_chapter(db, project_id, make_volume(db, project_id, number=2), number=2)
    with pytest.raises(ChapterOperationConflictError, match="不属于"):
        operations.generate_chapter(other, GenerateChapterRequest(
            project_id=project_id, blueprint_job_id=source, blueprint_hash=jobs.workflow_snapshot(source)["blueprint_hash"],
        ))
    assert db.query_scalar("SELECT COUNT(*) FROM jobs") == count


def test_switch_candidate_really_runs_all_reviewers_without_rewriting_or_auto_commit(workflow):
    db, project_id, chapter_id, store, executor, operations, jobs, writer, _, reviewers = workflow
    job_id = wait(executor, operations.generate_chapter(chapter_id, GenerateChapterRequest(project_id=project_id, generation_params=options())))
    candidates = jobs.candidates(job_id)
    assert len(candidates) == 2
    assert all(len(reviewer.texts) == 1 for reviewer in reviewers)
    assert store.get_required(job_id)["status"] == "awaiting_user"
    jobs.select_candidate(job_id, candidates[1]["candidate_id"])
    executor._futures[job_id].result(timeout=10)
    state = jobs.workflow_snapshot(job_id)
    assert all(reviewer.texts == [candidates[0]["content"], candidates[1]["content"]] for reviewer in reviewers)
    assert len(writer.calls) == 2
    assert state["prose_draft"] == candidates[1]["content"]
    assert state["awaiting_explicit_commit"] is False
    assert state["human_review_decision"] is None
    assert store.get_required(job_id)["status"] == "awaiting_user"
    assert ChapterRepository(db).get(chapter_id)["content"] == "作者原有正文。"
    executor.resolve_interrupt(job_id, "approved", {
        "draft_hash": state["draft_hash"], "candidate_id": state["selected_candidate_id"],
    })
    assert jobs.workflow_snapshot(job_id)["awaiting_explicit_commit"] is True
    assert ChapterRepository(db).get(chapter_id)["content"] == "作者原有正文。"


@pytest.mark.parametrize("count", [4, 5])
def test_existing_four_and_five_candidate_settings_are_not_silently_reduced(workflow, count):
    _, project_id, chapter_id, _, executor, operations, jobs, writer, _, _ = workflow
    job_id = wait(executor, operations.generate_chapter(chapter_id, GenerateChapterRequest(
        project_id=project_id, generation_params=options(candidate_count=count),
    )))
    assert len(writer.calls) == count
    assert len(jobs.candidates(job_id)) == count
    assert jobs.workflow_snapshot(job_id)["generation_params"]["candidate_count"] == count


def test_candidate_switch_keeps_old_findings_as_history_and_stops_stale_patch_application(workflow):
    db, project_id, chapter_id, _, executor, operations, jobs, _, _, _ = workflow
    # 容差 1.0 让假写手那十几个字判为篇幅合格：本条只验候选切换时意见转历史，
    # 审校循环自己产出的篇幅 Finding（规格 29.3）会混进下面每一处计数。
    job_id = wait(executor, operations.generate_chapter(chapter_id, GenerateChapterRequest(
        project_id=project_id, generation_params=options(chapter_word_tolerance=1.0),
    )))
    other_job, _ = make_job(db, project_id, chapter_id=chapter_id)
    for finding_id, source_job in [("old-candidate-finding", job_id), ("other-job-finding", other_job)]:
        db.execute(
            "INSERT INTO findings (finding_id, job_id, chapter_id, source_agent, category, severity, "
            "description, resolved, created_at) VALUES (?, ?, ?, 'reviewer_editor', 'logic', 'blocker', ?, 0, ?)",
            (finding_id, source_job, chapter_id, "当前稿需要说明行动动机。", "2026-09-10T00:00:00+00:00"),
        )
    patches = RevisionPatchService(db)
    patch = patches.create(
        chapter_id=chapter_id, target_finding_id="old-candidate-finding", job_id=job_id,
        original_text="原有", replacement_text="修订", start_offset=2, end_offset=4,
        reason="补充动机", base_draft_hash=patches.draft_hash("作者原有正文。"),
    )
    candidates = jobs.candidates(job_id)
    jobs.select_candidate(job_id, candidates[1]["candidate_id"])
    executor._futures[job_id].result(timeout=10)

    historical = JobRepository(db).list_findings(job_id)
    assert len(historical) == 1 and historical[0]["superseded_at"]
    assert historical[0]["resolved"] == 0
    assert "切换草稿候选" in historical[0]["superseded_reason"]
    assert {item["finding_id"] for item in JobRepository(db).list_findings_by_chapter(chapter_id)} == {"other-job-finding"}
    assert len(JobRepository(db).list_findings_by_chapter(chapter_id, include_resolved=True)) == 2
    assert JobRepository(db).count_blockers(job_id) == 0
    assert StoryHealthRepository(db).count_unresolved_findings(project_id) == {"blocker": 1}
    assert DashboardService(db)._unresolved_finding_counts()[project_id]["blocker"] == 1
    assert StatsService(db).build(project_id).review.unresolved_blocker_count == 1

    stale = patches.get(patch.patch_id)
    assert stale.status is RevisionPatchStatus.STALE
    assert stale.stale_reason and "候选" in stale.stale_reason
    assert stale.reject_reason is None
    assert patches.list_for_chapter(chapter_id)[0].status is RevisionPatchStatus.STALE
    with pytest.raises(RevisionPatchConflictError):
        patches.confirm(patch.patch_id)
    assert StatsService(db).build(project_id).revision.pending_count == 0
    assert db.query_scalar("SELECT user_decision FROM revision_patches WHERE patch_id = ?", (patch.patch_id,)) == "pending"
    assert ChapterRepository(db).get(chapter_id)["content"] == "作者原有正文。"
    assert ChapterRepository(db).get(chapter_id)["draft_content"] is None


def test_human_review_rejects_stale_text_and_passes_feedback_to_revisor(workflow):
    _, project_id, chapter_id, store, executor, operations, jobs, _, revisor, _ = workflow
    job_id = wait(executor, operations.generate_chapter(chapter_id, GenerateChapterRequest(project_id=project_id, generation_params=options(candidate_count=1))))
    state = jobs.workflow_snapshot(job_id)
    with pytest.raises(WorkflowDomainError, match="当前稿已变化"):
        executor.resolve_interrupt(job_id, "approved", {"draft_hash": "0" * 64})
    assert store.get_required(job_id)["status"] == "awaiting_user"
    assert jobs.workflow_snapshot(job_id)["awaiting_explicit_commit"] is False
    with pytest.raises(WorkflowDomainError, match="当前候选已切换"):
        executor.resolve_interrupt(job_id, "approved", {"candidate_id": "another-candidate"})
    executor.resolve_interrupt(job_id, "revise", {
        "draft_hash": state["draft_hash"], "candidate_id": state["selected_candidate_id"], "feedback": "请补足脱身的动机。",
    })
    assert revisor.contexts[-1]["user_instruction"] == "请补足脱身的动机。"
    assert store.get_required(job_id)["status"] == "awaiting_user"
    assert jobs.workflow_snapshot(job_id)["awaiting_explicit_commit"] is False


def test_snapshot_uses_current_revision_hash_not_original_candidate_hash(workflow):
    _, project_id, chapter_id, _, executor, operations, jobs, _, _, _ = workflow
    job_id = wait(executor, operations.generate_chapter(chapter_id, GenerateChapterRequest(project_id=project_id, generation_params=options(candidate_count=1))))
    state = jobs.workflow_snapshot(job_id)
    current = "这是一份修订后的当前正文。"
    row = jobs.get(job_id)
    executor._compile(job_id).update_state({"configurable": {"thread_id": row["thread_id"]}}, {"prose_draft": current})
    updated = jobs.workflow_snapshot(job_id)
    assert updated["draft_hash"] == hashlib.sha256(current.encode("utf-8")).hexdigest()
    assert updated["draft_hash"] != state["draft_hash"]


def test_rerun_failed_node_updates_status_and_preserves_earlier_planning(workflow):
    _, project_id, chapter_id, store, executor, operations, jobs, writer, _, _ = workflow
    original = writer.write
    def fail_once(**_kwargs):
        raise WorkflowDomainError("测试写手临时失败")
    writer.write = fail_once
    job_id = wait(executor, operations.generate_chapter(chapter_id, GenerateChapterRequest(project_id=project_id, generation_params=options(candidate_count=1))))
    assert store.get_required(job_id)["status"] == "failed"
    before = jobs.workflow_snapshot(job_id)["blueprint_hash"]
    writer.write = original
    executor.request_rerun_node(job_id, "write_prose")
    assert store.get_required(job_id)["status"] == "awaiting_user"
    assert len(writer.calls) == 1
    assert jobs.workflow_snapshot(job_id)["blueprint_hash"] == before
    assert jobs.workflow_snapshot(job_id)["awaiting_explicit_commit"] is False
