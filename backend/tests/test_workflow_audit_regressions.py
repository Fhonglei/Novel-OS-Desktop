"""W1–W7：真实存储、提交与执行器之间的版本和用量回归。"""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from agents.envelope import AgentEnvelope, AgentRunStatus
from agents.intent_dispatcher import IntentDispatcherAgent
from database.agent_run_audit import AgentRunAuditStore
from database.repositories import FactRepository, StoryHealthRepository
from providers.fake import FakeBehavior, FakeProvider, FakeProviderConfig
from schemas.chapter_operations import GenerateBlueprintRequest, GenerateChapterRequest
from schemas.facts import SourceSpan, TruthEvent, TruthEventType
from schemas.workflow import ChapterWorkflowState, _merge_usage
from schemas.writing import RevisionPatch
from services.commit_service import CommitBlockedError, CommitNotFoundError, CommitService, GateState
from services.fact_validation_service import FactValidationService
from services.revision_patch_service import RevisionPatchService
from tests.conftest_db import make_asset, make_chapter, make_job, make_project, make_test_db, make_volume
from tests.test_compact_workflow import activate, generate
from tests.test_ui_workflow_repair import options, wait, workflow  # noqa: F401
from workflows.adapters import DraftRevisorAdapter, SelectionRevisorAdapter
from workflows.agent_factory import _BudgetProvider
from workflows.nodes import apply_revision, make_check_continuity
from workflows.ports import WorkflowDomainError


@pytest.fixture
def case(tmp_path):
    db = make_test_db(tmp_path, "workflow-audit.db")
    project = make_project(db)
    chapter = make_chapter(db, project, make_volume(db, project), content="原稿。")
    subject = make_asset(db, project, name="主角", status="canon")
    make_job(db, project, chapter_id=chapter)
    try:
        yield db, project, chapter, subject
    finally:
        db.close()


def _event(chapter, subject, prose="原稿。", **kwargs):
    return TruthEvent(chapter_id=chapter, event_type=kwargs.pop("event_type", TruthEventType.STATE_CHANGE),
                      subject_id=subject, predicate="知识状态", value_after="得知秘密", confidence=0.9,
                      source_span=SourceSpan(start=0, end=len(prose)), **kwargs)


def _facts(case, prose, events, *, repo=None):
    db, project, chapter, _ = case
    return FactValidationService(repo or FactRepository(db)).persist_and_check(
        project_id=project, chapter_id=chapter, chapter_number=2, prose_draft=prose, events=events,
    )


def _gate(text):
    return SimpleNamespace(read=lambda **kwargs: GateState(True, "approved", None, CommitService.draft_hash(text)))


def _unknown_assertion(case):
    db, project, _, subject = case
    db.execute("INSERT INTO fact_assertions (assertion_id, project_id, entity_id, attribute, value, "
               "valid_from_chapter, status, created_at) VALUES ('a', ?, ?, '知识状态', '未知', 1, 'canon', '2026-10-06')",
               (project, subject))


@pytest.mark.parametrize("start, original, replacement", [(3, "很快", "飞快"), (0, "", "此刻，")])
def test_selection_patch_preserves_unselected_and_unchanged_text(case, start, original, replacement):
    db, _, chapter, _ = case
    selected = "他跑得很快，后面的人追不上。"
    full = "上一段。" + selected + "下一段。"
    db.execute("UPDATE chapters SET draft_content = ? WHERE chapter_id = ?", (full, chapter))
    patch = RevisionPatch(patch_id="local", target_finding_id="f", original_text=original,
                          replacement_text=replacement, start_offset=start, end_offset=start + len(original),
                          reason="打磨选区", base_draft_hash=CommitService.draft_hash(selected),
                          created_at="2026-10-06T00:00:00+00:00")
    calls = []
    def revise(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(status=AgentRunStatus.OK, output=patch)
    factory = lambda _: SimpleNamespace(revise_draft=revise)
    result = SelectionRevisorAdapter(factory).revise(context={"selected_text": selected, "full_text": full}, job_id="j", node_name="rewrite_selection")
    assert calls[0]["prose_draft"] == selected
    assert calls[0]["chapter_blueprint"]["full_chapter_reference"] == full
    assert "只修改选区" in calls[0]["chapter_blueprint"]["revision_boundary"]
    expected = selected[:start] + replacement + selected[start + len(original):]
    assert result["revised_text"] == expected
    edits = DraftRevisorAdapter(factory).revise(context={"prose_draft": selected}, job_id="j", node_name="revise_draft")
    updated = apply_revision(ChapterWorkflowState(job_id="j", project_id="p", thread_id="t",
                             prose_draft=selected, revision_patch=edits))
    assert updated["prose_draft"] == expected
    service = RevisionPatchService(db)
    saved = service.create(chapter_id=chapter, target_finding_id="f", original_text=selected,
                           replacement_text=result["revised_text"], start_offset=4,
                           end_offset=4 + len(selected), reason="接受选区打磨", base_draft_hash=service.draft_hash(full))
    service.confirm(saved.patch_id)
    assert db.query_scalar("SELECT draft_content FROM chapters WHERE chapter_id = ?", (chapter,)) == "上一段。" + expected + "下一段。"


def test_new_empty_fact_round_replaces_old_conflicts_without_deleting_history(case):
    db, project, chapter, subject = case
    _unknown_assertion(case)
    old, _ = _facts(case, "原稿。", [_event(chapter, subject, event_type=TruthEventType.INFO_LEARNED)])
    first = CommitService(db, gate_reader=_gate("原稿。")).prepare_commit(chapter)
    assert len(first.proposals) == first.blocker_count == 1
    _facts(case, "新稿。", [])
    db.execute("UPDATE chapters SET draft_content = ? WHERE chapter_id = ?", ("新稿。", chapter))
    service = CommitService(db, gate_reader=_gate("新稿。"))
    prepared = service.prepare_commit(chapter)
    assert prepared.proposals == [] and prepared.blocker_count == 0
    assert StoryHealthRepository(db).summarize(project)["open_blocker_conflicts"] == 0
    with pytest.raises(CommitNotFoundError):
        service.commit_chapter(chapter, base_draft_hash=prepared.draft_hash,
                               selected_proposal_ids=[first.proposals[0].proposal_id])
    service.commit_chapter(chapter, base_draft_hash=prepared.draft_hash, selected_proposal_ids=[])
    assert db.query_scalar("SELECT status FROM truth_events WHERE event_id = ?", (old[0]["event_id"],)) == "candidate"
    assert db.query_scalar("SELECT COUNT(*) FROM fact_conflicts") == 1
    assert db.query_scalar("SELECT COUNT(*) FROM fact_review_rounds") == 2
    assert db.query_scalar("SELECT content FROM chapters WHERE chapter_id = ?", (chapter,)) == "新稿。"


def test_failed_fact_round_rolls_back_the_active_set_and_all_new_rows(case, monkeypatch):
    db, _, chapter, subject = case
    _facts(case, "原稿。", [_event(chapter, subject)])
    repo = FactRepository(db)
    original = repo.current_review(chapter)
    activate_review = repo.activate_review

    def fail_after_activate(**kwargs):
        activate_review(**kwargs)
        raise OSError("模拟数据库写入失败")

    monkeypatch.setattr(repo, "activate_review", fail_after_activate)
    with pytest.raises(OSError):
        _facts(case, "新稿。", [_event(chapter, subject, "新稿。")], repo=repo)
    assert repo.current_review(chapter) == original
    assert db.query_scalar("SELECT COUNT(*) FROM truth_events") == 1
    assert db.query_scalar("SELECT COUNT(*) FROM fact_review_rounds") == 1


def test_manual_edit_excludes_old_facts_but_allows_author_explicit_commit(case):
    db, _, chapter, subject = case
    _facts(case, "原稿。", [_event(chapter, subject)])
    db.execute("UPDATE chapters SET draft_content = '作者改稿。' WHERE chapter_id = ?", (chapter,))
    service = CommitService(db, gate_reader=_gate("原稿。"))
    prepared = service.prepare_commit(chapter)
    assert prepared.awaiting_explicit_commit and prepared.proposals == []
    assert "审稿后有修改" in prepared.message
    service.commit_chapter(chapter, base_draft_hash=prepared.draft_hash, selected_proposal_ids=[])
    assert db.query_scalar("SELECT COUNT(*) FROM truth_events WHERE status = 'canon'") == 0


def test_empty_saved_draft_never_falls_back_to_formal_text(case):
    db, _, chapter, _ = case
    db.execute("UPDATE chapters SET draft_content = '' WHERE chapter_id = ?", (chapter,))
    service = CommitService(db, gate_reader=_gate("原稿。"))
    prepared = service.prepare_commit(chapter)
    assert prepared.draft_hash == service.draft_hash("")
    with pytest.raises(CommitBlockedError, match="没有正文"):
        service.commit_chapter(chapter, base_draft_hash=prepared.draft_hash, selected_proposal_ids=[])


def test_unresolved_cause_is_not_accepted_as_an_explanation(case):
    db, project, chapter, subject = case
    _unknown_assertion(case)
    service = FactValidationService(FactRepository(db))
    rows, findings = service.persist_and_check(project_id=project, chapter_id=chapter, chapter_number=2,
        prose_draft="原稿。", events=[_event(chapter, subject, event_type=TruthEventType.INFO_LEARNED, caused_by=["missing"])])
    assert findings[0]["severity"] == "blocker"
    assert service.get_last_skips()[0]["conflict_type"] == "unresolved_cause"
    assert db.query_scalar("SELECT COUNT(*) FROM truth_event_causes WHERE event_id = ?", (rows[0]["event_id"],)) == 0


def test_legacy_selection_review_does_not_replace_whole_chapter_fact_round(case):
    db, project, chapter, subject = case
    _facts(case, "原稿。", [_event(chapter, subject)])
    repo = FactRepository(db)
    original = repo.current_review(chapter)
    checker = SimpleNamespace(check=lambda **kwargs: [], check_structured=lambda **kwargs: {"findings": [], "truth_events": []})
    node = make_check_continuity(checker, SimpleNamespace(check=lambda job_id: None), FactValidationService(repo))
    node(ChapterWorkflowState(job_id="j", project_id=project, chapter_id=chapter, thread_id="t",
         prose_draft="局部改写。", selection_operation="selection_polish"))
    assert repo.current_review(chapter) == original


def test_auxiliary_summary_and_blueprint_do_not_replace_approved_review(workflow):
    activate(workflow)
    db, project, chapter, _, executor, operations, *_ = workflow
    generated = generate(workflow)
    executor.resolve_interrupt(generated, "approved", {})
    service = CommitService(db)
    assert service.prepare_commit(chapter).awaiting_explicit_commit
    make_job(db, project, chapter_id=chapter, job_type="chapter_summarize", status="completed")
    wait(executor, operations.generate_blueprint(chapter, GenerateBlueprintRequest(project_id=project)))
    prepared = service.prepare_commit(chapter)
    assert prepared.awaiting_explicit_commit and prepared.job_id == generated


def test_completed_writer_retry_never_calls_writer_or_changes_review(workflow):
    _, reviewer = activate(workflow)
    _, _, _, store, executor, _, _, writer, *_ = workflow
    job = generate(workflow)
    before = executor._load_state(job)
    with pytest.raises(WorkflowDomainError, match="已经完成"):
        executor.request_rerun_node(job, "write_prose")
    assert len(writer.calls) == len(reviewer.calls) == 1
    assert executor._load_state(job)["prose_draft"] == before["prose_draft"]
    assert store.get_required(job)["status"] == "awaiting_user"


def test_real_audit_usage_stops_next_model_and_preserves_first_candidate(workflow):
    _, reviewer = activate(workflow)
    db, project, chapter, store, executor, operations, _, writer, *_ = workflow
    audit = AgentRunAuditStore(db)

    def write(**kwargs):
        text = writer.write(**kwargs)
        audit.record(AgentEnvelope(job_id=kwargs["job_id"], node_name="write_prose", capability_slot="creative_writing",
                     agent_id="prose_writer", prompt_version="v1", model_id="fake/test", input_packet_hash="hash",
                     output=None, status=AgentRunStatus.MODEL_ERROR, error_detail="用量账本替身", tokens_in=4000, tokens_out=1000))
        return text

    executor._deps = replace(executor._deps, prose_writer=SimpleNamespace(write=write))
    job = wait(executor, operations.generate_chapter(chapter, GenerateChapterRequest(project_id=project,
               generation_params=options(candidate_count=2, chapter_token_budget=1000))))
    assert store.get_required(job)["status"] == "failed"
    assert "预算" in store.get_required(job)["error_detail"]
    assert len(writer.calls) == 1 and reviewer.calls == []
    state = executor._load_state(job)
    assert state["prose_draft"] and len(state["draft_candidates"]) == 1
    assert state["usage"]["tokens_in"] + state["usage"]["tokens_out"] == 5000
    assert store.get_required(job)["tokens_used"] == 5000
    store.sync_audit_usage(job)
    assert store.get_required(job)["tokens_used"] == 5000


def test_budget_stops_schema_retry_and_audits_failed_attempt_usage(case):
    db, project, chapter, _ = case
    job, _ = make_job(db, project, chapter_id=chapter)
    upstream = FakeProvider(FakeProviderConfig(behavior=FakeBehavior.INVALID_JSON, input_tokens=900, output_tokens=200))
    provider = _BudgetProvider(upstream, budget=1000, used=lambda: 0)
    result = IntentDispatcherAgent(provider, model_id="fake/test").run("测试", job_id=job)
    assert len(upstream.calls) == 1 and result.status is AgentRunStatus.MODEL_ERROR
    assert result.tokens_in == 900 and result.tokens_out == 200
    AgentRunAuditStore(db).record(result)
    assert db.query_scalar("SELECT tokens_used FROM jobs WHERE job_id = ?", (job,)) == 1100


def test_audit_snapshots_are_not_double_counted_when_branches_merge_or_resume():
    snapshot = {"__absolute__": 1, "tokens_in": 80, "tokens_out": 20, "cached_tokens": 5, "cost": 0.2}
    once = _merge_usage({}, snapshot)
    assert _merge_usage(once, snapshot) == once
    assert _merge_usage(once, {**snapshot, "tokens_in": 100})["tokens_in"] == 100
