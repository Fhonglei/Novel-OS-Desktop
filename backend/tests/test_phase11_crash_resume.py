"""规格 24.3 第 10 项：应用崩溃重启后能续跑未完成任务。

## 「崩溃」在这里是真的崩溃

两种中断方式，都不靠改状态字段伪造：

1. **BaseException 逃逸节点**（`TestInProcessCrash`）。执行器 `_invoke` 的
   except 链最宽只到 `Exception`，所以 `BaseException` 会穿透整个执行器，
   **终态永远不会被写入** —— 这正是进程被杀死时数据库里留下的状态：
   jobs 行仍是 `running`，检查点只到崩溃前那一步。
2. **真实进程级强杀**（`TestProcessKill`）。子进程跑到指定节点后阻塞，
   父进程用 `taskkill /F` 杀掉它，再重开数据库续跑。
   这一条额外证明 WAL 在进程猝死后可恢复（`integrity_check` 为 ok）。

## 不调用真实模型

依赖全部是确定性 Fake（复用 `test_w23_executor.make_deps`）。
本文件只能证明**续跑机制**正确，不证明任何模型输出质量。

## 两侧都要断言

- 「按预期续跑」：未完成任务被发现、从最后一个成功节点继续、
  已完成节点不重复调用、最终到达 completed；
- 「按预期不误续跑」：`completed` 与 `cancelled` 属终态，必须在**跑图之前**
  被拒绝，且一个节点都不许执行（这里曾有一个真实缺陷，见
  `TestTerminalJobsAreNotResumable` 的类文档）。
"""

from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from database.connection import Database
from database.job_store import JobStore, JobTerminalError
from database.repositories import JobRepository
from main import create_app, generate_launch_token
from schemas.jobs import JobStatus
from services.job_event_bus import JobEventBus
from services.job_execution import CancellationRegistry
from tests.conftest_db import make_project, make_test_db
from tests.test_w23_executor import make_deps
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths
from workflows.executor import ChapterWorkflowExecutor, WorkflowNotResumableError

BACKEND_ROOT = Path(__file__).resolve().parent.parent

#: 崩溃点选在第 5 个节点 plan_pacing，因此崩溃前应有 4 个节点完成。
CRASH_NODE = "plan_pacing"
NODES_BEFORE_CRASH = ["confirm_intent", "build_context", "update_outline", "plan_chapter"]

class SimulatedProcessDeath(BaseException):
    """模拟进程猝死。

    刻意继承 `BaseException` 而不是 `Exception`：执行器的 except 链会把
    `Exception` 归类成 failed 并写入终态，那是「受控失败」而不是崩溃。
    崩溃的定义就是**没有机会写终态**。
    """


class CrashingPacing:
    """跑到 plan_pacing 就「崩」。"""

    def __init__(self) -> None:
        self.calls = 0

    def plan_pacing(self, **kwargs: object) -> dict[str, object]:
        self.calls += 1
        raise SimulatedProcessDeath("模拟进程在 plan_pacing 处猝死")


class CountingPacing:
    def __init__(self) -> None:
        self.calls = 0

    def plan_pacing(self, **kwargs: object) -> dict[str, object]:
        self.calls += 1
        return {
            "tension_curve": [0.1],
            "hook_assessment": {"strength": "moderate", "same_type_streak": 1},
        }


class CountingContext:
    """build_context 是崩溃前就完成的节点，它的计数用于证明不重跑。"""

    def __init__(self) -> None:
        self.calls = 0

    def build(self, *, project_id: str, chapter_id: str | None, job_id: str) -> dict[str, object]:
        self.calls += 1
        return {"packet_id": "pkt_resume", "total_tokens": 100, "truncated_sources": []}


class CountingWriter:
    """写手是崩溃点之后的节点。终态任务被误续跑时它会被调用——
    生产环境里那意味着真实 token 被烧掉、Findings 与 Canon 提案被写出。"""

    def __init__(self) -> None:
        self.calls = 0

    def write(self, **kwargs: object) -> str:
        self.calls += 1
        return "续跑后写出的正文"


def _executor(db: Database, store: JobStore, deps: object) -> ChapterWorkflowExecutor:
    return ChapterWorkflowExecutor(
        db=db, job_store=store, job_event_bus=JobEventBus(),
        cancellation=CancellationRegistry(), deps=deps,
    )


def _start_running(store: JobStore, project_id: str) -> tuple[str, str]:
    """建 job 并置为 running。

    复刻 `start_operation` 的真实次序：它先 `transition(RUNNING)` 再把
    `start_chapter_workflow` 交给线程池。测试直接调内层方法，所以要自己
    补上这一步，否则 job 会停在 pending，而 pending 不在
    `list_unfinished()` 的范围里（那是正确的：还没开始跑的任务没什么可续）。
    """
    job = store.create(project_id=project_id, job_type="chapter_generate")
    job_id, thread_id = job["job_id"], job["thread_id"]
    store.transition(job_id, JobStatus.RUNNING, current_node="confirm_intent",
                     progress_note="任务已开始执行")
    return job_id, thread_id


def _crash_midway(db: Database, store: JobStore, project_id: str) -> tuple[str, str, CountingContext]:
    """跑到 plan_pacing 崩溃，返回 (job_id, thread_id, 已用过的 context builder)。"""
    ctx = CountingContext()
    crashing = CrashingPacing()
    job_id, thread_id = _start_running(store, project_id)
    executor = _executor(db, store, make_deps(context_builder=ctx, pacing_controller=crashing))

    with pytest.raises(SimulatedProcessDeath):
        executor.start_chapter_workflow(
            job_id=job_id, project_id=project_id, chapter_id=None, thread_id=thread_id,
            intent_request={"mode": "generate", "candidate_count": 1},
        )
    assert ctx.calls == 1, "崩溃前 build_context 应已跑过一次"
    assert crashing.calls == 1, "崩溃点应恰好被触达一次"
    return job_id, thread_id, ctx


@pytest.fixture
def crashed(tmp_path: Path) -> Iterator[tuple[Path, str, str]]:
    """一个「崩」在 plan_pacing 的任务，返回 (db 路径, job_id, thread_id)。

    fixture 结束时数据库已关闭，模拟进程已经没了。
    """
    db = make_test_db(tmp_path, "crash_resume.db")
    project_id = make_project(db)
    store = JobStore(db)
    job_id, thread_id, _ctx = _crash_midway(db, store, project_id)
    path = db.path
    db.close()
    yield path, job_id, thread_id


class TestInProcessCrash:
    """崩溃当时数据库里留下的状态。"""

    def test_terminal_status_is_never_written(self, tmp_path: Path) -> None:
        """崩溃的判据：jobs 行仍是 running，没有 failed、没有 finished_at。

        如果这里是 failed，那就只是一次受控失败，不是崩溃，
        后面的「重启后发现未完成任务」也就失去意义。
        """
        db = make_test_db(tmp_path, "status.db")
        try:
            store = JobStore(db)
            job_id, _thread, _ctx = _crash_midway(db, store, make_project(db))
            row = store.get_required(job_id)
            assert row["status"] == JobStatus.RUNNING.value
            assert row["finished_at"] is None
            assert row["error_type"] is None
        finally:
            db.close()

    def test_checkpoint_granularity_is_per_node(self, tmp_path: Path) -> None:
        """检查点粒度：崩溃前每个成功节点都留下了记录。"""
        db = make_test_db(tmp_path, "granularity.db")
        try:
            store = JobStore(db)
            job_id, thread_id, _ctx = _crash_midway(db, store, make_project(db))
            executor = _executor(db, store, make_deps())

            state = executor._load_state(job_id)
            assert state["completed_nodes"] == NODES_BEFORE_CRASH
            assert executor.latest_checkpoint_node(job_id) == "plan_chapter"

            rows = db.query_all(
                "SELECT checkpoint_id FROM workflow_checkpoints WHERE thread_id = ?",
                (thread_id,),
            )
            assert len(rows) >= len(NODES_BEFORE_CRASH), (
                "每个成功 super-step 都应留下检查点，否则续跑只能回到更早的位置"
            )
        finally:
            db.close()


class TestRestartAndResume:
    """重启后：发现未完成任务 → 从最后一个成功节点续跑 → 跑到终点。

    每条用例都新开 `Database`、新建 `JobStore` 与新建执行器，
    进程内不留任何旧对象——这就是「重启」在单进程测试里的等价物。
    """

    def test_unfinished_job_is_discovered_after_restart(
        self, crashed: tuple[Path, str, str]
    ) -> None:
        path, job_id, _thread = crashed
        reopened = Database(path)
        try:
            rows = JobRepository(reopened).list_unfinished()
            assert [row["job_id"] for row in rows] == [job_id]
            assert rows[0]["status"] == JobStatus.RUNNING.value
        finally:
            reopened.close()

    def test_resume_continues_from_last_node_without_rerunning(
        self, crashed: tuple[Path, str, str]
    ) -> None:
        """核心：崩溃前的节点一个都不许重跑，崩溃点补跑恰好一次。"""
        path, job_id, _thread = crashed
        reopened = Database(path)
        try:
            store = JobStore(reopened)
            ctx, pacing = CountingContext(), CountingPacing()
            executor = _executor(
                reopened, store, make_deps(context_builder=ctx, pacing_controller=pacing)
            )

            executor.resume_from_checkpoint(job_id, checkpoint_id=None)

            assert ctx.calls == 0, "build_context 在崩溃前已完成，续跑时不得重新调用"
            assert pacing.calls == 1, "崩溃的那个节点应被补跑恰好一次"

            row = store.get_required(job_id)
            assert row["status"] == JobStatus.AWAITING_USER.value
            assert row["current_node"] == "human_review_gate"
        finally:
            reopened.close()

    def test_resumed_run_reaches_completed_after_human_approval(
        self, crashed: tuple[Path, str, str]
    ) -> None:
        """端到端终点：续跑 → 人审批准 → completed。"""
        path, job_id, _thread = crashed
        reopened = Database(path)
        try:
            store = JobStore(reopened)
            executor = _executor(reopened, store, make_deps(pacing_controller=CountingPacing()))

            executor.resume_from_checkpoint(job_id, checkpoint_id=None)
            assert store.get_required(job_id)["status"] == JobStatus.AWAITING_USER.value

            executor.resolve_interrupt(job_id, "approved", {})
            final = store.get_required(job_id)
            assert final["status"] == JobStatus.COMPLETED.value
            assert final["finished_at"] is not None

            # 续跑完成后不再是未完成任务。
            assert JobRepository(reopened).list_unfinished() == []
        finally:
            reopened.close()

    def test_resume_produces_no_duplicate_state_or_rows(
        self, crashed: tuple[Path, str, str]
    ) -> None:
        """产出一致性：completed_nodes 无重复项，且没有多写业务行。

        本文件的依赖是确定性 Fake，节点几乎不直接落库；因此
        「不重复写入」的主证据是上一条的端口调用计数，这里补充
        状态层与业务表层的不变量。
        """
        path, job_id, _thread = crashed
        reopened = Database(path)
        try:
            store = JobStore(reopened)
            executor = _executor(reopened, store, make_deps(pacing_controller=CountingPacing()))
            executor.resume_from_checkpoint(job_id, checkpoint_id=None)
            executor.resolve_interrupt(job_id, "approved", {})

            done = executor._load_state(job_id)["completed_nodes"]
            assert len(done) == len(set(done)), f"completed_nodes 出现重复项：{done}"
            for node in NODES_BEFORE_CRASH:
                assert done.count(node) == 1

            # 未经用户显式提交，不得写出章节或 Canon 事实。
            assert reopened.query_scalar("SELECT COUNT(*) FROM chapters") == 0
            assert reopened.query_scalar("SELECT COUNT(*) FROM truth_events") == 0
            assert reopened.query_scalar("SELECT COUNT(*) FROM bible_assets") == 0
        finally:
            reopened.close()


class TestTerminalJobsAreNotResumable:
    """终态任务不得被续跑。这里修的是一个真实缺陷。

    ## 缺陷原文（本轮发现并修复）

    `ChapterWorkflowExecutor.resume_from_checkpoint` 原先只在
    `status ∈ {failed, paused, awaiting_user}` 时才去调
    `JobStore.resume_from_checkpoint`——终态守卫在那个方法里。
    其余状态（包括 `completed` 与 `cancelled`）直接落到 `_invoke`，
    于是守卫被完全绕开。

    实测后果：一个被用户取消、`completed_nodes` 只有 4 个的任务，
    走这条路径会把**剩余 11 个节点真的跑完**——`prose_writer` 被调用
    （生产环境即真实烧 token）、Findings 与 Canon 提案被写出——
    `completed_nodes` 从 4 涨到 15，而 jobs 行始终停在 `cancelled`。
    最后 `_invoke` 收尾时那句 `transition(awaiting_user)` 才抛
    `InvalidJobTransitionError`，经 jobs 路由变成 409。
    **调用方看到 409 会以为这是一次被拒绝的空操作，而副作用已经发生了。**

    这条路径从 API 可达：`POST /api/jobs/{job_id}/resume-from-checkpoint`
    → `JobsService.resume_checkpoint` → 执行器，中途没有任何状态检查。
    （`JobsService.resume` 那条路径是安全的：它先走
    `job_store.transition(RUNNING)`，终态会被状态机挡下。）

    修复：把终态判断提到**加载 state 与跑图之前**，抛 `JobTerminalError`
    （路由已映射为 409，语义与 `JobStore` 对终态的处理一致）。
    """

    def _crashed_then(self, tmp_path: Path, terminal: JobStatus) -> tuple[Database, JobStore, str]:
        """造一个「崩在半路、随后被置为终态」的任务。

        关键是 `completed_nodes` 只有一半——终态任务恰好跑完全部节点时，
        误续跑会被 `already_done` 全部跳过，缺陷就看不出来。
        这正是它此前长期没被发现的原因。
        """
        db = make_test_db(tmp_path, f"terminal_{terminal.value}.db")
        store = JobStore(db)
        job_id, _thread, _ctx = _crash_midway(db, store, make_project(db))

        executor = _executor(db, store, make_deps())
        assert executor._load_state(job_id)["completed_nodes"] == NODES_BEFORE_CRASH

        if terminal is JobStatus.CANCELLED:
            store.cancel(job_id, reason="用户主动取消")
        else:
            store.finish(job_id, status=terminal)
        assert store.get_required(job_id)["status"] == terminal.value
        return db, store, job_id

    @pytest.mark.parametrize("terminal", [JobStatus.CANCELLED, JobStatus.COMPLETED])
    def test_terminal_job_is_rejected_before_any_node_runs(
        self, tmp_path: Path, terminal: JobStatus
    ) -> None:
        db, store, job_id = self._crashed_then(tmp_path, terminal)
        try:
            writer, pacing = CountingWriter(), CountingPacing()
            executor = _executor(
                db, store, make_deps(prose_writer=writer, pacing_controller=pacing)
            )

            with pytest.raises(JobTerminalError) as excinfo:
                executor.resume_from_checkpoint(job_id, checkpoint_id=None)
            assert terminal.value in str(excinfo.value)

            # 一个节点都不许跑。
            assert pacing.calls == 0, "终态任务被拒绝后不得执行任何节点"
            assert writer.calls == 0, "终态任务被拒绝后绝不能调用写手 Agent"

            # 状态与检查点都不许被动过。
            assert store.get_required(job_id)["status"] == terminal.value
            assert executor._load_state(job_id)["completed_nodes"] == NODES_BEFORE_CRASH
        finally:
            db.close()


    def test_failed_job_stays_resumable_by_design(self, tmp_path: Path) -> None:
        """`failed` **是**可续跑的，不要把它和 completed / cancelled 混为一谈。

        规格 9.2 的崩溃恢复就依赖这一点：`JobStore.resume_from_checkpoint`
        专门为已保留检查点的失败任务重开 running。禁止续跑 failed 会直接
        废掉「补上依赖后从失败节点继续」这个能力（见
        `test_w23_executor.py::test_从中途失败点续跑只补跑剩余节点`）。
        """
        db = make_test_db(tmp_path, "failed_resumable.db")
        try:
            store = JobStore(db)
            job_id, _thread, _ctx = _crash_midway(db, store, make_project(db))
            store.finish(job_id, status=JobStatus.FAILED, error_type="crash",
                         error_detail="进程被强制结束")

            pacing = CountingPacing()
            executor = _executor(db, store, make_deps(pacing_controller=pacing))
            executor.resume_from_checkpoint(job_id, checkpoint_id=None)

            assert pacing.calls == 1, "failed 任务续跑时崩溃点应补跑"
            row = store.get_required(job_id)
            assert row["status"] == JobStatus.AWAITING_USER.value
            assert row["error_type"] is None, "重开时应清掉上一次的错误信息"
        finally:
            db.close()

    def test_job_without_checkpoint_is_not_resumable(self, tmp_path: Path) -> None:
        """没跑过、没有检查点的任务续跑要给明确错误，而不是空转。"""
        db = make_test_db(tmp_path, "no_checkpoint.db")
        try:
            store = JobStore(db)
            job_id, _thread = _start_running(store, make_project(db))
            executor = _executor(db, store, make_deps())

            with pytest.raises(WorkflowNotResumableError) as excinfo:
                executor.resume_from_checkpoint(job_id, checkpoint_id=None)
            assert "没有可续跑的检查点" in str(excinfo.value)
        finally:
            db.close()

    def test_terminal_jobs_are_excluded_from_unfinished_list(self, tmp_path: Path) -> None:
        """终态任务不得出现在「重启后可续跑」清单里。"""
        db = make_test_db(tmp_path, "unfinished_filter.db")
        try:
            store = JobStore(db)
            project_id = make_project(db)

            running, _t1 = _start_running(store, project_id)
            done, _t2 = _start_running(store, project_id)
            store.finish(done, status=JobStatus.COMPLETED)
            killed, _t3 = _start_running(store, project_id)
            store.cancel(killed, reason="用户取消")
            broken, _t4 = _start_running(store, project_id)
            store.finish(broken, status=JobStatus.FAILED, error_type="x", error_detail="y")

            listed = {row["job_id"] for row in JobRepository(db).list_unfinished()}
            assert running in listed
            assert done not in listed
            assert killed not in listed
            # failed 虽然可经 resume_from_checkpoint 重开，但它已是终态，
            # 不属于「重启后仍在进行中」的任务，因此不在这份清单里。
            assert broken not in listed
        finally:
            db.close()


#: 子进程脚本：跑到 plan_pacing 就写标记文件并永久阻塞，等父进程强杀。
#: 写进 tmp_path 而不是留在仓库里——它唯一的用途就是被 kill。
_CHILD_SOURCE = '''\
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])

from database.connection import Database
from database.job_store import JobStore
from schemas.jobs import JobStatus
from services.job_event_bus import JobEventBus
from services.job_execution import CancellationRegistry
from tests.test_w23_executor import make_deps
from workflows.executor import ChapterWorkflowExecutor


class BlockingPacing:
    def __init__(self, flag):
        self._flag = flag

    def plan_pacing(self, **kwargs):
        # 走到这里说明前 4 个节点的检查点已经提交。
        self._flag.write_text("reached", encoding="utf-8")
        while True:
            time.sleep(0.05)


def main():
    backend_root, db_path, project_id, job_id, thread_id, flag_path = sys.argv[1:7]
    db = Database(Path(db_path))
    store = JobStore(db)
    store.transition(job_id, JobStatus.RUNNING, current_node="confirm_intent",
                     progress_note="任务已开始执行")
    executor = ChapterWorkflowExecutor(
        db=db, job_store=store, job_event_bus=JobEventBus(),
        cancellation=CancellationRegistry(),
        deps=make_deps(pacing_controller=BlockingPacing(Path(flag_path))),
    )
    executor.start_chapter_workflow(
        job_id=job_id, project_id=project_id, chapter_id=None,
        thread_id=thread_id, intent_request={"mode": "generate", "candidate_count": 1},
    )


main()
'''


class TestProcessKill:
    """真实进程级强杀后续跑。

    比 `TestInProcessCrash` 多证明一件事：SQLite 的 WAL 在进程猝死后
    可被新连接恢复，已提交的检查点不丢、库不损坏。
    """

    def _kill_midway(self, tmp_path: Path) -> tuple[Path, str, str, int]:
        db = make_test_db(tmp_path, "kill.db")
        project_id = make_project(db)
        store = JobStore(db)
        job = store.create(project_id=project_id, job_type="chapter_generate")
        job_id, thread_id = job["job_id"], job["thread_id"]
        path = db.path
        db.close()  # 把写权交给子进程

        script = tmp_path / "child_runner.py"
        script.write_text(_CHILD_SOURCE, encoding="utf-8")
        flag = tmp_path / "reached.flag"

        child = subprocess.Popen(
            [sys.executable, str(script), str(BACKEND_ROOT), str(path),
             project_id, job_id, thread_id, str(flag)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            deadline = time.time() + 180
            while not flag.exists() and time.time() < deadline:
                if child.poll() is not None:
                    _out, err = child.communicate()
                    pytest.fail(
                        "子进程未到崩溃点就退出了：\n"
                        + err.decode("utf-8", "replace")[-2000:]
                    )
                time.sleep(0.05)
            assert flag.exists(), "子进程在 180 秒内没跑到 plan_pacing"

            # 真正的强杀：不给任何清理机会。
            killed = subprocess.run(
                ["taskkill", "/F", "/PID", str(child.pid)],
                capture_output=True, text=True,
            )
            assert killed.returncode == 0, f"taskkill 失败：{killed.stderr}"
            child.wait(timeout=60)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=30)
        return path, job_id, thread_id, child.pid


    def test_database_survives_hard_kill_and_job_stays_unfinished(
        self, tmp_path: Path
    ) -> None:
        path, job_id, _thread, _pid = self._kill_midway(tmp_path)
        reopened = Database(path)
        try:
            assert reopened.integrity_check() == [], "强杀后数据库应完好（WAL 可恢复）"
            assert reopened.foreign_key_check() == []

            rows = JobRepository(reopened).list_unfinished()
            assert [row["job_id"] for row in rows] == [job_id]
            assert rows[0]["status"] == JobStatus.RUNNING.value
            assert rows[0]["finished_at"] is None
        finally:
            reopened.close()

    def test_resume_after_hard_kill_completes_without_rerunning(
        self, tmp_path: Path
    ) -> None:
        path, job_id, _thread, _pid = self._kill_midway(tmp_path)
        reopened = Database(path)
        try:
            store = JobStore(reopened)
            executor = _executor(reopened, store, make_deps())
            assert executor._load_state(job_id)["completed_nodes"] == NODES_BEFORE_CRASH
            assert executor.latest_checkpoint_node(job_id) == "plan_chapter"

            ctx, pacing = CountingContext(), CountingPacing()
            resumer = _executor(
                reopened, store, make_deps(context_builder=ctx, pacing_controller=pacing)
            )
            resumer.resume_from_checkpoint(job_id, checkpoint_id=None)

            assert ctx.calls == 0, "强杀前已完成的节点不得重跑"
            assert pacing.calls == 1, "被强杀时正在跑的节点应补跑一次"
            assert store.get_required(job_id)["status"] == JobStatus.AWAITING_USER.value

            resumer.resolve_interrupt(job_id, "approved", {})
            assert store.get_required(job_id)["status"] == JobStatus.COMPLETED.value
        finally:
            reopened.close()


class TestResumeApiSurface:
    """API 层证据：缺陷此前正是从这个接口可达的。

    `POST /api/jobs/{job_id}/resume-from-checkpoint` →
    `JobsService.resume_checkpoint` → 执行器，全程没有状态检查。
    这里接的是**真实** `ChapterWorkflowExecutor`，不是接受一切的桩，
    否则测不出终态拒绝。
    """

    def _app(self, tmp_path: Path) -> Iterator[tuple[TestClient, str, str]]:
        token = generate_launch_token()
        app = create_app(
            launch_token=token, paths=RuntimePaths.resolve(str(tmp_path / "data"))
        )
        with TestClient(app) as client:
            client.headers.update({TOKEN_HEADER: token})
            db = client.app.state.db
            project_id = make_project(db)
            store = JobStore(db, event_publisher=client.app.state.job_event_bus)
            job_id, _thread, _ctx = _crash_midway(db, store, project_id)
            client.app.state.job_executor = _executor(
                db, store, make_deps(prose_writer=CountingWriter(),
                                     pacing_controller=CountingPacing())
            )
            yield client, job_id, project_id

    def test_resuming_a_cancelled_job_is_409_with_no_side_effects(
        self, tmp_path: Path
    ) -> None:
        for client, job_id, _project in self._app(tmp_path):
            store = JobStore(client.app.state.db)
            store.cancel(job_id, reason="用户主动取消")

            writer = CountingWriter()
            pacing = CountingPacing()
            client.app.state.job_executor = _executor(
                client.app.state.db, store,
                make_deps(prose_writer=writer, pacing_controller=pacing),
            )

            response = client.post(
                f"/api/jobs/{job_id}/resume-from-checkpoint", json={"checkpoint_id": None}
            )
            assert response.status_code == 409
            assert "终态" in response.json()["detail"]

            assert pacing.calls == 0, "被 409 拒绝后不得执行任何节点"
            assert writer.calls == 0, "被 409 拒绝后绝不能调用写手 Agent"
            assert store.get_required(job_id)["status"] == JobStatus.CANCELLED.value
            assert client.app.state.db.query_scalar("SELECT COUNT(*) FROM chapters") == 0

    def test_resuming_an_unfinished_job_is_accepted(self, tmp_path: Path) -> None:
        """对照：真正未完成的任务从同一接口续跑必须被受理。"""
        for client, job_id, _project in self._app(tmp_path):
            response = client.post(
                f"/api/jobs/{job_id}/resume-from-checkpoint", json={"checkpoint_id": None}
            )
            assert response.status_code == 200
            # API 受理与节点执行是两个阶段，等待真实后台任务再核对终点。
            client.app.state.job_executor._futures[job_id].result(timeout=5)
            assert JobStore(client.app.state.db).get_required(job_id)["status"] == JobStatus.AWAITING_USER.value

    def test_unfinished_endpoint_lists_the_crashed_job(self, tmp_path: Path) -> None:
        """规格 26.5 `GET /api/jobs/unfinished`：重启后前端靠它发现可续跑任务。"""
        for client, job_id, _project in self._app(tmp_path):
            response = client.get("/api/jobs/unfinished")
            assert response.status_code == 200
            assert [item["job_id"] for item in response.json()] == [job_id]
