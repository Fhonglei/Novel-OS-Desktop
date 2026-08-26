"""大纲导演的同步/异步桥（W17 遗留风险核查）。

`BaseAgent.run()` 是同步的，而 `ModelProvider.complete()` 是异步的，因此
`agents.outline_director._run_sync` 这个桥不可避免。三个必须成立的性质：

1. **不能嵌套 `asyncio.run()`。** 已在事件循环里时必须走线程分支，
   否则 FastAPI 的 `async def` 路径一调就 RuntimeError。
2. **不泄漏线程。** 原实现每次调用新建一个 `ThreadPoolExecutor`；
   大纲导演三次重试意味着一次编排最多创建三个 OS 线程。现在复用一个
   模块级单线程执行器，线程数恒为 1。
3. **不泄漏事件循环，也不阻塞调用方的循环。** 协程跑在 `asyncio.run()`
   新建并随即关闭的循环里；外层循环在自己的线程上继续运转。
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest

from agents import outline_director as module
from agents.envelope import AgentRunStatus
from agents.outline_director import OutlineDirectorAgent
from schemas.bible import OutlineLevel
from schemas.outline import OutlineDirectorTask
from tests.conftest_outline import ScriptedOutlineProvider, patch_payload

BRIDGE_THREAD_PREFIX = "outline-director-bridge"


def task() -> OutlineDirectorTask:
    return OutlineDirectorTask(
        project_id="proj-bridge", patch_id="patch-bridge",
        objective="为第 1 到 5 章生成近纲。",
        required_level=OutlineLevel.NEAR_TERM, covers_from=1, covers_to=5,
    )


def bridge_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith(BRIDGE_THREAD_PREFIX)]


@pytest.fixture(autouse=True)
def reset_bridge():
    """每条测试都从干净状态开始，并在结束时收回执行器。

    不这样做会让「线程数恒为 1」这条断言依赖测试执行顺序。
    """
    module._BRIDGE_EXECUTOR = None
    yield
    executor = module._BRIDGE_EXECUTOR
    if executor is not None:
        executor.shutdown(wait=True)
    module._BRIDGE_EXECUTOR = None


class TestSyncContext:
    def test_no_bridge_thread_when_no_running_loop(self) -> None:
        """同步调用方直接 `asyncio.run()`，不该创建常驻线程。"""
        agent = OutlineDirectorAgent(
            ScriptedOutlineProvider(patch_payload("proj-bridge", patch_id="patch-bridge")),
            model_id="fake/test-model",
        )

        envelope = agent.run(task())

        assert envelope.status is AgentRunStatus.OK
        assert module._BRIDGE_EXECUTOR is None
        assert bridge_threads() == []

    def test_result_is_returned_not_a_coroutine(self) -> None:
        async def answer() -> str:
            return "ok"

        assert module._run_sync(answer()) == "ok"


class TestInsideEventLoop:
    def test_runs_without_nested_asyncio_run_error(self) -> None:
        """在事件循环里调用不得抛 `asyncio.run() cannot be called...`。"""
        provider = ScriptedOutlineProvider(patch_payload("proj-bridge", patch_id="patch-bridge"))
        agent = OutlineDirectorAgent(provider, model_id="fake/test-model")

        async def caller():
            # 模拟 FastAPI 的 async 处理函数：先确认自己在循环里。
            assert asyncio.get_running_loop() is not None
            return agent.run(task())

        envelope = asyncio.run(caller())

        assert envelope.status is AgentRunStatus.OK
        assert len(provider.calls) == 1

    def test_event_loop_keeps_running_during_the_bridge(self) -> None:
        """桥阻塞的是调用它的那个线程，事件循环仍在推进。

        判据：一个并发的心跳任务在桥执行期间照常前进。这条正是「不会阻塞
        事件循环」的可观测形式——`run_in_threadpool` 之后再调桥才是安全的。
        """
        provider = ScriptedOutlineProvider(patch_payload("proj-bridge", patch_id="patch-bridge"))
        agent = OutlineDirectorAgent(provider, model_id="fake/test-model")
        ticks = 0

        async def heartbeat() -> None:
            nonlocal ticks
            for _ in range(20):
                await asyncio.sleep(0.005)
                ticks += 1

        async def caller():
            beat = asyncio.create_task(heartbeat())
            # 与 FastAPI 的 `def` 处理函数等价：桥在工作线程里跑。
            envelope = await asyncio.to_thread(agent.run, task())
            await beat
            return envelope

        envelope = asyncio.run(caller())

        assert envelope.status is AgentRunStatus.OK
        assert ticks == 20

    def test_three_retries_reuse_a_single_bridge_thread(self) -> None:
        """三次重试只用一个桥线程，不是每次新建一个。"""
        from providers.fake import FakeBehavior, FakeProvider, FakeProviderConfig

        provider = FakeProvider(FakeProviderConfig(behavior=FakeBehavior.INVALID_JSON))
        agent = OutlineDirectorAgent(provider, model_id="fake/test-model")
        observed: list[int] = []

        async def caller():
            envelope = agent.run(task())
            observed.append(len(bridge_threads()))
            return envelope

        envelope = asyncio.run(caller())

        assert envelope.status is AgentRunStatus.SCHEMA_ERROR
        assert len(provider.calls) == 3
        assert observed == [1], f"桥线程数应恒为 1，实际 {observed}"

    def test_repeated_calls_do_not_accumulate_threads(self) -> None:
        """多次编排复用同一个线程，线程数不随调用次数增长。"""
        provider = ScriptedOutlineProvider(patch_payload("proj-bridge", patch_id="patch-bridge"))
        agent = OutlineDirectorAgent(provider, model_id="fake/test-model")
        counts: list[int] = []

        async def caller():
            for _ in range(5):
                agent.run(task())
                counts.append(len(bridge_threads()))

        asyncio.run(caller())

        assert counts == [1] * 5
        assert len(provider.calls) == 5

    def test_no_event_loop_leaks_after_bridge_calls(self) -> None:
        """桥内部的循环由 `asyncio.run` 自己关闭，不留活着的循环。"""
        provider = ScriptedOutlineProvider(patch_payload("proj-bridge", patch_id="patch-bridge"))
        agent = OutlineDirectorAgent(provider, model_id="fake/test-model")

        async def caller():
            agent.run(task())
            agent.run(task())

        asyncio.run(caller())

        # 在桥线程里查：那条线程上不应残留运行中的循环。
        def probe() -> bool:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return False
            return True

        assert module._bridge_executor().submit(probe).result() is False

    def test_bridge_thread_exits_on_shutdown(self) -> None:
        """桥线程能被关闭信号收走，不会挂住进程退出。

        Python 3.9 起 `ThreadPoolExecutor` 的工作线程是非 daemon 的，
        由解释器退出时的 atexit 钩子 join。这里直接验可关闭性：
        空闲线程收到 shutdown 后立即结束。
        """
        executor = module._bridge_executor()
        executor.submit(lambda: None).result()
        thread = bridge_threads()[0]

        executor.shutdown(wait=True)

        thread.join(timeout=5)
        assert not thread.is_alive()
        assert bridge_threads() == []


class TestBridgeImplementationDiscipline:
    def test_executor_is_module_level_not_per_call(self) -> None:
        """源码层面钉住：不得在 `_run_sync` 里用 `with ThreadPoolExecutor`。"""
        text = (Path(__file__).resolve().parent.parent / "agents" / "outline_director.py").read_text(
            encoding="utf-8"
        )
        assert "with ThreadPoolExecutor" not in text
        assert "_BRIDGE_EXECUTOR" in text

    def test_bridge_executor_is_created_once(self) -> None:
        first = module._bridge_executor()
        second = module._bridge_executor()

        assert first is second
