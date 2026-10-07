"""用真实执行器验证精简调用、蓝图复用、旧断点与作者确认边界。"""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from schemas.chapter_operations import GenerateBlueprintRequest, GenerateChapterRequest, ReviewChapterRequest, ReviseChapterRequest
from schemas.context import ContextSourceType
from services.commit_service import CommitService
from tests.test_ui_workflow_repair import options, wait, workflow  # noqa: F401
from tests.test_w26_production_graph import _Planning, _Pacing, _Foreshadow


class Planner:
    def __init__(self):
        self.calls = []

    def plan_chapter(self, **kwargs):
        context = kwargs["context"]
        self.calls.append(context)
        return {
            "chapter_blueprint": context.get("confirmed_blueprint") or _Planning().plan_chapter(),
            "pacing_plan": _Pacing().plan_pacing(),
            "foreshadow_plan": _Foreshadow().plan_foreshadow(),
            "character_constraints": [{"kind": "character", "rule": "只知道已确认的事实"}],
            "worldbuilding_constraints": [],
        }


class Reviewer:
    def __init__(self):
        self.calls = []

    def review_structured(self, **kwargs):
        self.calls.append(kwargs["context"])
        return {"findings": [], "truth_events": []}


class Facts:
    def __init__(self):
        self.calls = []

    def persist_and_check(self, **kwargs):
        self.calls.append(kwargs)
        return [], []

    def get_last_conflicts(self):
        return []

    def get_last_skips(self):
        return []


class Forbidden:
    """默认流程触达任何旧角色都会失败，防止只有界面精简。"""
    def __getattr__(self, name):
        def fail(**kwargs):
            raise AssertionError(f"精简流程不应调用旧角色：{name}")
        return fail


class Specialist:
    def __init__(self):
        self.calls = []

    def check(self, **kwargs):
        self.calls.append(kwargs)
        return []


def activate(workflow):
    executor = workflow[4]
    planner, reviewer = Planner(), Reviewer()
    packet = SimpleNamespace(sections=[SimpleNamespace(
        source_type=ContextSourceType.CHARACTER_CANON, source_id="hero", status="canon", content="主角不知密道位置。",
    )])
    executor._deps = replace(
        executor._deps, compact_planner=planner, comprehensive_reviewer=reviewer,
        fact_validation=Facts(), context_packet_bridge=SimpleNamespace(get=lambda **kwargs: packet),
        outline_director=Forbidden(), planning_crew=Forbidden(), pacing_controller=Forbidden(),
        foreshadow_tracker=Forbidden(), character_keeper=Forbidden(), worldbuilding_keeper=Forbidden(),
        reviewer_reader=Forbidden(), reviewer_professional=Forbidden(), reviewer_editor=Forbidden(),
        continuity_checker=Forbidden(), redline_checker=Forbidden(),
    )
    return planner, reviewer


def generate(workflow, **kwargs):
    _, project_id, chapter_id, _, executor, operations, *_ = workflow
    return wait(executor, operations.generate_chapter(chapter_id, GenerateChapterRequest(
        project_id=project_id, generation_params=options(candidate_count=1), **kwargs,
    )))


def test_default_generation_calls_only_one_planner_writer_reviewer(workflow):
    planner, reviewer = activate(workflow)
    db, _, chapter_id, store, executor, _, jobs, writer, *_ = workflow
    job_id = generate(workflow)
    assert store.get_required(job_id)["status"] == "awaiting_user"
    assert len(planner.calls) == len(writer.calls) == len(reviewer.calls) == 1
    state = executor._load_state(job_id)
    assert state["workflow_profile"] == "compact"
    assert "comprehensive_review" in state["reviewed_sources"]
    assert not {"continuity_checker", "redline_checker"}.intersection(state["reviewed_sources"])
    assert db.query_scalar("SELECT content FROM chapters WHERE chapter_id = ?", (chapter_id,)) == "作者原有正文。"
    assert jobs.workflow_snapshot(job_id)["awaiting_explicit_commit"] is False


def test_confirmed_blueprint_is_reused_without_planning_again(workflow):
    planner, reviewer = activate(workflow)
    _, project_id, chapter_id, store, executor, operations, jobs, writer, *_ = workflow
    planned = wait(executor, operations.generate_blueprint(chapter_id, GenerateBlueprintRequest(project_id=project_id)))
    assert store.get_required(planned)["status"] == "completed"
    assert len(planner.calls) == 1 and not writer.calls and not reviewer.calls
    snapshot = jobs.workflow_snapshot(planned)
    generated = generate(workflow, blueprint_job_id=planned, blueprint_hash=snapshot["blueprint_hash"])
    assert store.get_required(generated)["status"] == "awaiting_user"
    assert len(planner.calls) == 1
    assert writer.calls[0]["chapter_blueprint"] == snapshot["blueprint"]
    assert executor._load_state(generated)["character_constraints"][0]["rule"] == "只知道已确认的事实"


def test_only_explicit_specialist_runs_and_is_recorded(workflow):
    activate(workflow)
    executor = workflow[4]
    specialist = Specialist()
    executor._deps = replace(executor._deps, redline_checker=specialist)
    job_id = generate(workflow, specialist_checks=["redline"])
    assert workflow[3].get_required(job_id)["status"] == "awaiting_user"
    assert len(specialist.calls) == 1
    sources = executor._load_state(job_id)["reviewed_sources"]
    assert "redline_checker" in sources and "continuity_checker" not in sources


def test_review_author_draft_preserves_text_until_explicit_commit(workflow):
    planner, reviewer = activate(workflow)
    db, project_id, chapter_id, store, executor, operations, jobs, writer, *_ = workflow
    author_text = "作者写好的正文，主角在城门口等人。"
    db.execute("UPDATE chapters SET content = '', draft_content = ? WHERE chapter_id = ?", (author_text, chapter_id))
    job_id = wait(executor, operations.review_chapter(chapter_id, ReviewChapterRequest(project_id=project_id, instruction="重点检查主角动机")))
    assert store.get_required(job_id)["status"] == "awaiting_user"
    assert not planner.calls and not writer.calls
    assert reviewer.calls[0]["prose_draft"] == author_text
    assert "重点检查主角动机" in reviewer.calls[0]["scope_note"]
    executor.resolve_interrupt(job_id, "approved", {})
    commits = CommitService(db)
    prepared = commits.prepare_commit(chapter_id)
    assert prepared.awaiting_explicit_commit
    commits.commit_chapter(chapter_id, base_draft_hash=prepared.draft_hash, selected_proposal_ids=[])
    assert db.query_scalar("SELECT content FROM chapters WHERE chapter_id = ?", (chapter_id,)) == author_text


def test_old_checkpoint_keeps_original_graph_after_upgrade(workflow):
    _, _, _, store, executor, _, jobs, *_ = workflow
    job_id = generate(workflow)
    assert store.get_required(job_id)["status"] == "awaiting_user"
    planner, reviewer = activate(workflow)
    assert "update_outline" in executor._compile(job_id).get_graph().nodes
    executor.resolve_interrupt(job_id, "approved", {})
    assert jobs.workflow_snapshot(job_id)["awaiting_explicit_commit"]
    assert not planner.calls and not reviewer.calls


def test_candidate_change_runs_one_fresh_review_without_replanning(workflow):
    planner, reviewer = activate(workflow)
    _, project_id, chapter_id, store, executor, operations, jobs, writer, *_ = workflow
    specialist = Specialist()
    executor._deps = replace(executor._deps, redline_checker=specialist)
    job_id = wait(executor, operations.generate_chapter(chapter_id, GenerateChapterRequest(
        project_id=project_id, generation_params=options(candidate_count=2), specialist_checks=["redline"],
    )))
    candidates = jobs.candidates(job_id)
    jobs.select_candidate(job_id, candidates[1]["candidate_id"])
    executor._futures[job_id].result(timeout=10)
    assert store.get_required(job_id)["status"] == "awaiting_user"
    assert len(planner.calls) == 1 and len(writer.calls) == 2 and len(reviewer.calls) == 2
    assert len(executor._deps.fact_validation.calls) == len(specialist.calls) == 2
    assert reviewer.calls[-1]["prose_draft"] == candidates[1]["content"]
    assert executor._load_state(job_id)["human_review_decision"] is None


def test_fact_validation_failure_does_not_publish_complete_review(workflow):
    activate(workflow)
    executor = workflow[4]
    executor._deps = replace(executor._deps, fact_validation=Forbidden())
    job_id = generate(workflow)
    assert workflow[3].get_required(job_id)["status"] == "failed"
    assert workflow[0].query_scalar("SELECT COUNT(*) FROM finding_review_rounds WHERE job_id = ?", (job_id,)) == 0
    assert not executor._load_state(job_id)["awaiting_explicit_commit"]


def test_explicit_revision_uses_current_draft_and_author_instruction(workflow):
    planner, reviewer = activate(workflow)
    db, project_id, chapter_id, store, executor, operations, _, writer, revisor, _ = workflow
    reviewed = wait(executor, operations.review_chapter(chapter_id, ReviewChapterRequest(project_id=project_id)))
    executor.resolve_interrupt(reviewed, "approved", {})
    finding_id = db.query_scalar("SELECT finding_id FROM findings WHERE job_id = ? LIMIT 1", (reviewed,))
    assert finding_id, "短稿应保留字数检查意见供定向修订使用"
    revised = wait(executor, operations.revise_chapter(chapter_id, ReviseChapterRequest(
        project_id=project_id, finding_ids=[finding_id], instruction="只改指出的问题，保留作者语气。",
    )))
    assert store.get_required(revised)["status"] == "awaiting_user"
    assert not planner.calls and not writer.calls
    assert len(revisor.contexts) == 1 and len(reviewer.calls) == 2
    assert executor._load_state(revised)["revision_round"] == 1
    assert executor._load_state(revised)["termination_reason"] == "max_rounds"
    assert revisor.contexts[0]["prose_draft"] == "作者原有正文。"
    assert revisor.contexts[0]["user_instruction"] == "只改指出的问题，保留作者语气。"
    assert revisor.contexts[0]["findings"][0]["finding_id"] == finding_id


def test_parallel_chapters_do_not_share_fact_validation_state(workflow):
    import threading
    from tests.conftest_db import make_chapter

    activate(workflow)
    db, project_id, chapter_id, store, executor, operations, *_ = workflow
    volume_id = db.query_scalar("SELECT volume_id FROM chapters WHERE chapter_id = ?", (chapter_id,))
    other_chapter = make_chapter(db, project_id, volume_id, number=2, content="另一个章节。")
    barrier = threading.Barrier(2)

    class IndependentFacts(Facts):
        def persist_and_check(self, **kwargs):
            self.chapter_id = kwargs["chapter_id"]
            barrier.wait(timeout=10)
            return [], []

        def get_last_skips(self):
            return [{"chapter_id": self.chapter_id, "reason": "本章校验说明"}]

    executor._deps = replace(executor._deps, fact_validation_factory=IndependentFacts)
    requests = [operations.review_chapter(chapter, ReviewChapterRequest(project_id=project_id))
                for chapter in (chapter_id, other_chapter)]
    for chapter, request in zip((chapter_id, other_chapter), requests):
        job_id = wait(executor, request)
        assert store.get_required(job_id)["status"] == "awaiting_user"
        assert executor._load_state(job_id)["fact_validation_skips"] == [{"chapter_id": chapter, "reason": "本章校验说明"}]


@pytest.mark.parametrize("background", [False, True], ids=["同步续跑", "后台续跑"])
@pytest.mark.parametrize("interruption", ["failed", "paused"], ids=["审稿失败", "审稿暂停"])
@pytest.mark.parametrize("historical", [False, True], ids=["最新检查点", "指定检查点"])
def test_revision_resume_continues_pending_review_without_reapplying_patch(
    workflow, background, interruption, historical,
):
    from workflows.ports import WorkflowDomainError

    activate(workflow)
    db, project_id, chapter_id, store, executor, operations, _, _, revisor, _ = workflow
    reviewed = wait(executor, operations.review_chapter(chapter_id, ReviewChapterRequest(project_id=project_id)))
    executor.resolve_interrupt(reviewed, "approved", {})
    finding_id = db.query_scalar("SELECT finding_id FROM findings WHERE job_id = ? LIMIT 1", (reviewed,))
    assert finding_id

    def revise_once(**kwargs):
        context = kwargs["context"]
        revisor.contexts.append(context)
        offset = context["prose_draft"].index("原有")
        return {"edits": [{
            "edit_id": "明确修改", "span_start": offset, "span_end": offset + 2,
            "original_text": "原有", "revised_text": "修订后",
        }]}

    revisor.revise = revise_once

    class InterruptedReviewer(Reviewer):
        ready = False

        def review_structured(self, **kwargs):
            self.calls.append(kwargs["context"])
            if not self.ready:
                if interruption == "paused":
                    executor._cancellation.request_pause(kwargs["job_id"])
                    executor._cancellation.check(kwargs["job_id"])
                raise WorkflowDomainError("审稿服务暂时不可用")
            return {"findings": [], "truth_events": []}

    reviewer = InterruptedReviewer()
    executor._deps = replace(executor._deps, comprehensive_reviewer=reviewer)
    revised = wait(executor, operations.revise_chapter(chapter_id, ReviseChapterRequest(
        project_id=project_id, finding_ids=[finding_id], instruction="只修改指出的措辞。",
    )))
    assert store.get_required(revised)["status"] == interruption
    stopped = executor._load_state(revised)
    assert stopped["prose_draft"] == "作者修订后正文。"
    assert stopped["revision_round"] == 1
    assert len(revisor.contexts) == 1

    checkpoint_id = None
    if historical:
        # 制造更新的分支；指定旧检查点续跑时必须取旧状态及其待审节点。
        graph = executor._compile(revised)
        config = {"configurable": {"thread_id": stopped["thread_id"]}}
        checkpoint_id = graph.get_state(config).config["configurable"]["checkpoint_id"]
        graph.update_state(config, {"prose_draft": "更新的另一份分支正文。"}, as_node="reset_review_cycle")
        assert executor._load_state(revised)["prose_draft"] != stopped["prose_draft"]

    def ready_after_override():
        # 对应任务备用模型覆盖：必须先完成回调，再允许待执行模型节点运行。
        reviewer.ready = True

    if background:
        executor.submit_resume_from_checkpoint(revised, checkpoint_id, before_resume=ready_after_override)
        executor._futures[revised].result(timeout=10)
    else:
        ready_after_override()
        executor.resume_from_checkpoint(revised, checkpoint_id)

    assert store.get_required(revised)["status"] == "awaiting_user"
    state = executor._load_state(revised)
    assert state["prose_draft"] == "作者修订后正文。"
    assert state["revision_round"] == 1
    assert len(revisor.contexts) == 1
    assert [call["prose_draft"] for call in reviewer.calls] == ["作者修订后正文。"] * 2
    assert db.query_scalar("SELECT content FROM chapters WHERE chapter_id = ?", (chapter_id,)) == "作者原有正文。"
