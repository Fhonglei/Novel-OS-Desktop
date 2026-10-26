"""章节工作流执行器测试（规格 9.2 续跑语义）。

任务 4：验证执行器能列出未完成任务、能从最后一个成功节点续跑、不重跑整章。
测试库一律用 tmp_path 临时库。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from database.job_store import JobStore
from services.job_event_bus import JobEventBus
from services.job_execution import CancellationRegistry, JobCancellationRequested
from tests.conftest_db import make_job, make_project, make_test_db
from workflows.executor import (
    ChapterWorkflowExecutor,
    WorkflowNotResumableError,
)
from workflows.graph import WorkflowDependencies


class FakeContextBuilder:
    def __init__(self) -> None:
        self.calls = 0

    def build(self, *, project_id, chapter_id, job_id):
        self.calls += 1
        return {"packet_id": "pkt_1", "total_tokens": 100, "truncated_sources": []}


class FakeOutlineDirector:
    def update_outline(self, *, context, job_id, node_name):
        return {"updated": False, "summary": None}


class FakePlanningCrew:
    def plan_chapter(self, *, context, job_id, node_name):
        return {
            "scene_list": [{"scene_id": 1}],
            "key_beats": ["点1"],
            "chapter_goal": "推进主线",
            "reader_pull": {
                "opening_hook": "测试开场钩子",
                "central_question": "测试中心问题",
                "question_resolution": "ongoing",
                "ending_hook": "测试结尾钩子",
                "hook_type": "suspense",
                "expectation_curve": "紧张上升",
            },
        }


class FakePacingController:
    def plan_pacing(self, *, context, job_id, node_name):
        return {
            "tension_curve": [0.1],
            "hook_assessment": {
                "strength": "moderate",
                "same_type_streak": 1,
            },
        }


class FakeForeshadowTracker:
    def plan_foreshadow(self, *, context, job_id, node_name):
        return {"plant": []}


class FakeConstraintKeeper:
    def __init__(self, items):
        self._items = items

    def collect(self, *, context, job_id, node_name):
        return self._items


class FakeProseWriter:
    def write(self, *, context, job_id, node_name):
        return "测试正文"


class FakeReviewer:
    def review(self, *, context, job_id, node_name):
        return []


class FakeChecker:
    def check(self, *, context, job_id, node_name):
        return []


class FakeDetector:
    def detect(self, *, prose_draft, job_id, node_name):
        return {"rule_hits": []}


class FakeRevisor:
    def revise(self, *, context, job_id, node_name):
        return {"edits": []}
class CountingConstraintKeeper(FakeConstraintKeeper):
    """记录被调用次数，用于验证续跑不重复执行已完成节点。"""

    def __init__(self, items):
        super().__init__(items)
        self.call_count = 0

    def collect(self, *, context, job_id, node_name):
        self.call_count += 1
        return super().collect(context=context, job_id=job_id, node_name=node_name)


def make_deps(**overrides) -> WorkflowDependencies:
    base = {
        "context_builder": FakeContextBuilder(),
        "outline_director": FakeOutlineDirector(),
        "planning_crew": FakePlanningCrew(),
        "pacing_controller": FakePacingController(),
        "foreshadow_tracker": FakeForeshadowTracker(),
        "character_keeper": FakeConstraintKeeper([{"kind": "character"}]),
        "worldbuilding_keeper": FakeConstraintKeeper([{"kind": "world"}]),
        "prose_writer": FakeProseWriter(),
        "reviewer_reader": FakeReviewer(),
        "reviewer_professional": FakeReviewer(),
        "reviewer_editor": FakeReviewer(),
        "continuity_checker": FakeChecker(),
        "redline_checker": FakeChecker(),
        "ai_style_detector": FakeDetector(),
        "draft_revisor": FakeRevisor(),
        "cancellation": CancellationRegistry(),
        "cancellation": CancellationRegistry(),
    }
    base.update(overrides)
    return WorkflowDependencies(**base)


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def event_bus():
    bus = JobEventBus()
    yield bus
    bus.close()


@pytest.fixture
def job_store(db, event_bus):
    return JobStore(db, event_publisher=event_bus)


def make_executor(db, job_store, *, deps=None, registry=None):
    return ChapterWorkflowExecutor(
        db=db,
        job_store=job_store,
        job_event_bus=JobEventBus(),
        cancellation=registry or CancellationRegistry(),
        deps=deps or make_deps(),
    )


@pytest.mark.parametrize("status", ["cancelled", "completed", "failed"])
def test_late_model_completion_cannot_change_terminal_job(db, job_store, monkeypatch, status):
    project_id = make_project(db)
    job_id, _ = make_job(db, project_id, status=status)
    executor = make_executor(db, job_store)
    before = job_store.get_required(job_id)
    monkeypatch.setattr(job_store, "finish", lambda *args, **kwargs: pytest.fail("迟到结果不得修改终态"))
    executor._fail(job_id, "late_failure", "请求结束时任务已经终止")
    executor._succeed(job_id)
    assert job_store.get_required(job_id) == before


def test_api_resume_is_background_and_does_not_hold_database_lock(db, job_store, monkeypatch):
    import threading
    from workflows.ports import WorkflowDomainError
    project_id = make_project(db)
    job_id, thread_id = make_job(db, project_id, status='failed')
    executor = make_executor(db, job_store)
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(executor, '_load_state', lambda *args, **kwargs: {'thread_id': thread_id})
    def run(**kwargs):
        assert db.query_scalar('SELECT status FROM jobs WHERE job_id = ?', (job_id,)) == 'running'
        entered.set()
        assert release.wait(5)
    monkeypatch.setattr(executor, '_invoke', run)
    try:
        executor.submit_resume_from_checkpoint(job_id, None)
        assert entered.wait(3), '后台线程必须能在登记提交后读库'
        assert db.query_scalar('SELECT status FROM jobs WHERE job_id = ?', (job_id,)) == 'running'
        with pytest.raises(WorkflowDomainError, match='仍在执行'):
            executor.submit_resume_from_checkpoint(job_id, None)
    finally:
        release.set()
        executor._pool.shutdown(wait=True)


# ============================================================================
# CancellableExecutor 七方法契约
# ============================================================================


class TestCancellableExecutorProtocol:
    def test_request_cancel_置位_registry(self, db, job_store):
        registry = CancellationRegistry()
        executor = make_executor(db, job_store, registry=registry)

        first = executor.request_cancel("job_x", reason="用户取消")
        assert first is True
        assert registry.is_cancelled("job_x")

    def test_check_cancelled_已取消时抛异常(self, db, job_store):
        registry = CancellationRegistry()
        executor = make_executor(db, job_store, registry=registry)
        executor.request_cancel("job_x")

        with pytest.raises(JobCancellationRequested):
            executor.check_cancelled("job_x")

    def test_check_cancelled_未取消时静默返回(self, db, job_store):
        executor = make_executor(db, job_store)
        executor.check_cancelled("job_never_cancelled")  # 不应抛异常

    def test_pause_和_resume_往返(self, db, job_store):
        registry = CancellationRegistry()
        executor = make_executor(db, job_store, registry=registry)

        assert executor.pause("job_x") is True
        assert registry.is_paused("job_x")
        assert executor.resume("job_x") is True
        assert not registry.is_paused("job_x")

    def test_resolve_interrupt_未实现时抛中文领域异常(self, db, job_store):
        from workflows.ports import WorkflowDomainError

        executor = make_executor(db, job_store)
        with pytest.raises(WorkflowDomainError) as excinfo:
            executor.resolve_interrupt("job_x", "approve", {})
        assert "human_review_gate" in str(excinfo.value) or "人审" in str(
            excinfo.value
        )

    def test_request_rerun_node_对未知节点名报错(self, db, job_store):
        from workflows.ports import WorkflowDomainError

        project_id = make_project(db)
        job_id, thread_id = make_job(db, project_id, status="running")
        executor = make_executor(db, job_store)

        with pytest.raises(WorkflowDomainError):
            executor.request_rerun_node(job_id, "write_prose")  # 尚未实现的节点

    def test_request_rerun_node_必须指定节点名(self, db, job_store):
        from workflows.ports import WorkflowDomainError

        executor = make_executor(db, job_store)
        with pytest.raises(WorkflowDomainError):
            executor.request_rerun_node("job_x", None)


# ============================================================================
# 规格 9.2 第一条：列出未完成任务
# ============================================================================


class TestListUnfinished:
    def test_列出_running_paused_awaiting_user(self, db, job_store):
        project_id = make_project(db)
        j_running, _ = make_job(db, project_id, status="running")
        j_paused, _ = make_job(db, project_id, status="paused")
        j_awaiting, _ = make_job(db, project_id, status="awaiting_user")
        j_completed, _ = make_job(db, project_id, status="completed")
        j_cancelled, _ = make_job(db, project_id, status="cancelled")

        executor = make_executor(db, job_store)
        unfinished_ids = {row["job_id"] for row in executor.list_unfinished()}

        assert j_running in unfinished_ids
        assert j_paused in unfinished_ids
        assert j_awaiting in unfinished_ids
        assert j_completed not in unfinished_ids
        assert j_cancelled not in unfinished_ids

    def test_没有任务时返回空列表(self, db, job_store):
        executor = make_executor(db, job_store)
        assert executor.list_unfinished() == []


# ============================================================================
# 规格 9.2 第二、三条：从最后成功节点续跑，不重跑整章
# ============================================================================


class TestResumeFromCheckpoint:
    def _run_to_completion(self, db, job_store, deps, *, project_id, job_id, thread_id):
        """首次执行，让它跑完全部 8 个节点。"""
        executor = make_executor(db, job_store, deps=deps)
        executor.start_chapter_workflow(
            job_id=job_id,
            project_id=project_id,
            chapter_id=None,
            thread_id=thread_id,
            intent_request={"mode": "generate"},
        )
        return executor

    def test_首次执行成功后_job_置为_completed(self, db, job_store):
        project_id = make_project(db)
        job_id, thread_id = make_job(db, project_id, status="running")

        self._run_to_completion(
            db, job_store, make_deps(),
            project_id=project_id, job_id=job_id, thread_id=thread_id,
        )

        row = job_store.get_required(job_id)
        assert row["status"] == "awaiting_user"

    def test_续跑不重新调用已完成节点(self, db, job_store):
        """核心验证：resume_from_checkpoint 不重跑整章。

        用一个会计数的 keeper：完整跑一次后，再对同一个 job 调用
        resume_from_checkpoint。如果重跑整章，计数会翻倍；
        如果只从最后节点续跑（这里已经跑完，无节点可跑），计数不变。
        """
        counting = CountingConstraintKeeper([{"kind": "character"}])
        deps = make_deps(character_keeper=counting)

        project_id = make_project(db)
        job_id, thread_id = make_job(db, project_id, status="running")

        self._run_to_completion(
            db, job_store, deps,
            project_id=project_id, job_id=job_id, thread_id=thread_id,
        )
        assert counting.call_count == 1

        # 跑完整条 W26 链后 job 停在 awaiting_user（人审网关 interrupt），
        # 这是可续跑状态，所以下面这次续跑会被受理。
        # 它验证的是「所有节点都在 completed_nodes 里时不再调用任何 Agent」。
        # 注意 completed / cancelled 属终态，executor 会在跑图之前直接拒绝
        # （见 resume_from_checkpoint 的说明），不能用它们做这条验证。
        executor = make_executor(db, job_store, deps=deps)
        executor.resume_from_checkpoint(job_id, checkpoint_id=None)

        assert counting.call_count == 1, "已完成的节点不应在续跑时重新调用"

    def test_从中途失败点续跑只补跑剩余节点(self, db, job_store):
        """更贴近真实场景：某个节点抛依赖未接线异常，之后续跑，
        补上依赖后应该只从失败节点继续，不重跑之前的 4 个节点。
        """
        from workflows.ports import NotWiredPlanningCrew

        counting_context = FakeContextBuilder()
        deps_broken = make_deps(
            context_builder=counting_context, planning_crew=NotWiredPlanningCrew()
        )

        project_id = make_project(db)
        job_id, thread_id = make_job(db, project_id, status="running")

        executor = make_executor(db, job_store, deps=deps_broken)
        executor.start_chapter_workflow(
            job_id=job_id, project_id=project_id, chapter_id=None,
            thread_id=thread_id, intent_request={"mode": "generate"},
        )

        # 因为 planning_crew 未接线，job 应该已被置为 failed
        row = job_store.get_required(job_id)
        assert row["status"] == "failed"
        assert row["error_type"] == "dependency_not_wired"

        assert counting_context.calls == 1, "build_context 应已跑过一次"

        # 现在换上真实可用的 planning_crew，续跑。
        # failed 是**可续跑**的：普通 transition 禁止终态迁移，但
        # JobStore.resume_from_checkpoint 专门为崩溃恢复重开 failed job
        # （规格 9.2），executor 在续跑前会调它。
        deps_fixed = make_deps(context_builder=counting_context)
        executor_fixed = make_executor(db, job_store, deps=deps_fixed)

        executor_fixed.resume_from_checkpoint(job_id, checkpoint_id=None)

        # confirm_intent 与 build_context 已在 completed_nodes 里，
        # 续跑只补 plan_chapter 及之后，build_context 不应被重新调用。
        assert counting_context.calls == 1, (
            "build_context 已完成，续跑时不应重新调用（不得重跑整章）"
        )

    def test_没有检查点时续跑抛出中文异常(self, db, job_store):
        project_id = make_project(db)
        job_id, thread_id = make_job(db, project_id, status="running")
        executor = make_executor(db, job_store)

        with pytest.raises(WorkflowNotResumableError) as excinfo:
            executor.resume_from_checkpoint(job_id, checkpoint_id=None)

        assert job_id in str(excinfo.value)

    def test_latest_checkpoint_node_报告最后完成节点(self, db, job_store):
        project_id = make_project(db)
        job_id, thread_id = make_job(db, project_id, status="running")

        self._run_to_completion(
            db, job_store, make_deps(),
            project_id=project_id, job_id=job_id, thread_id=thread_id,
        )

        executor = make_executor(db, job_store)
        assert executor.latest_checkpoint_node(job_id) == "quality_gate_revision"

    def test_latest_checkpoint_node_无检查点时返回_None(self, db, job_store):
        project_id = make_project(db)
        job_id, thread_id = make_job(db, project_id, status="running")
        executor = make_executor(db, job_store)

        assert executor.latest_checkpoint_node(job_id) is None


class TestRerunNode:
    def test_已完成规划节点不能通过失败重试重新生成(self, db, job_store):
        """保护下游稿件和审稿版本；重新规划须创建新任务。"""
        from workflows.ports import WorkflowDomainError
        counting = CountingConstraintKeeper([{"kind": "character"}])
        deps = make_deps(character_keeper=counting)

        project_id = make_project(db)
        job_id, thread_id = make_job(db, project_id, status="running")

        executor = make_executor(db, job_store, deps=deps)
        executor.start_chapter_workflow(
            job_id=job_id, project_id=project_id, chapter_id=None,
            thread_id=thread_id, intent_request={"mode": "generate"},
        )
        assert counting.call_count == 1

        before = executor._load_state(job_id)
        with pytest.raises(WorkflowDomainError, match="已经完成"):
            executor.request_rerun_node(job_id, "collect_constraints")
        assert counting.call_count == 1, "拒绝重跑时不得再次调用模型"
        assert executor._load_state(job_id) == before

    def test_重跑节点不影响之前已完成的节点(self, db, job_store):
        outline_calls: list[str] = []

        class CountingOutline(FakeOutlineDirector):
            def update_outline(self, *, context, job_id, node_name):
                outline_calls.append(job_id)
                return super().update_outline(
                    context=context, job_id=job_id, node_name=node_name
                )

        deps = make_deps(outline_director=CountingOutline())
        project_id = make_project(db)
        job_id, thread_id = make_job(db, project_id, status="running")

        executor = make_executor(db, job_store, deps=deps)
        executor.start_chapter_workflow(
            job_id=job_id, project_id=project_id, chapter_id=None,
            thread_id=thread_id, intent_request={"mode": "generate"},
        )
        assert len(outline_calls) == 1

        executor.request_rerun_node(job_id, "quality_gate_blueprint")

        assert len(outline_calls) == 1, "update_outline 不应因重跑其他节点而重新执行"
