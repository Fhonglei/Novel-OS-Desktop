"""同步上下文里跑协程的共享桥。

## 为什么需要它

项目里有两处同步接口必须调用异步 Provider：

- `BaseAgent.run()` 是同步的（三次重试是顺序语义），而 `ModelProvider.complete()`
  是异步的（`agents/outline_director.py`）。
- CrewAI 的 `BaseLLM.call()` 是同步抽象方法，同样要调异步 Provider
  （`providers/crew_llm.py`）。

两处需要的是同一个桥。W18 只修好了 Agent 那一份（模块级惰性单线程执行器），
Provider 那一份还留着「每次调用新建并销毁一个 ThreadPoolExecutor」的旧写法。
同一个问题修两遍、只修对一遍，是这类重复最典型的下场，所以收敛到这里。

## 为什么放在 utils 而不是 providers 或 agents

分层方向是 `providers`（底层）→ `agents`（上层）。桥被两边共用，因此不能放在
其中任何一边：放 `providers` 里让 `agents` 导入尚可，放 `agents` 里让
`providers` 导入就是反向依赖。`utils` 是本项目既有的跨层中立包
（`auth` / `logging_setup` / `paths` / `tokens` 都在这里），不依赖任何业务层。

**本模块只允许导入标准库。** 一旦它导入 `providers` / `agents` / `services` /
`database` / `schemas` 中任何一个，中立性就没了，而依赖环往往不是立刻报错，
是某天换个导入顺序才炸。`tests/test_async_bridge.py` 用 AST 扫描钉住这一点。

## 状态为什么留在调用方

执行器实例由调用方的模块持有（`agents.outline_director._BRIDGE_EXECUTOR`、
`providers.crew_llm._BRIDGE_EXECUTOR`），本模块只提供逻辑。两个理由：

1. 各子系统有各自的桥线程名，日志和线程转储里能直接看出是谁在等模型。
2. 测试可以把某一个子系统的执行器重置成 None 而不影响另一个——共享一个
   全局实例时，「线程数恒为 1」这条断言会依赖测试执行顺序。
"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable


def run_coroutine_sync(coro: Any, executor_provider: Callable[[], Any]) -> Any:
    """在同步上下文里跑协程并返回结果。

    两条路径：

    - 当前线程没有运行中的事件循环（同步调用方、测试、后台线程）→
      直接 `asyncio.run()`，跑完即关闭循环。**不占用桥线程。**
    - 当前线程已经在事件循环里（FastAPI 的 `async def` 处理函数）→
      不能嵌套 `asyncio.run()`，把协程丢到 `executor_provider()` 给出的
      单线程执行器里执行并阻塞等待。

    第二条路径的两个要点：

    1. **执行器必须是模块级单例，不是每次调用新建一个。** 每次
       `with ThreadPoolExecutor(...)` 都会创建并销毁一个 OS 线程；
       一次编排里的三次重试就意味着三个。单例复用同一个工作线程，
       线程数恒为 1。
    2. **不阻塞事件循环**：调用栈通常已经在 FastAPI 的线程池工作线程里
       （router 处理函数是 `def` 而非 `async def`，Starlette 用
       `run_in_threadpool` 执行它），因此 `result()` 阻塞的是那个工作线程，
       事件循环仍在自己的线程上继续跑。若将来有 `async def` 处理函数要调
       同步 Agent，必须先 `await run_in_threadpool(agent.run, ...)`，
       不能直接调——那才会真的卡住事件循环。

    异常原样透传：协程里抛出的异常经 `Future.result()` 重新抛出，
    调用方看到的类型与直接 await 完全一致（Provider 的 `ProviderError`
    必须能被上层按规格 17.5、23.1 归因，包一层会盖掉它）。

    事件循环不泄漏：每个协程跑在 `asyncio.run` 新建并随即关闭的循环里，
    桥线程在两次调用之间不持有任何循环。

    Args:
        coro: 待执行的协程对象。
        executor_provider: 返回单线程执行器的可调用对象。只有走线程分支时
            才会被调用——绝大多数调用走 `asyncio.run()`，没必要为它们付一个
            常驻线程。

    Returns:
        协程的返回值。
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    return executor_provider().submit(asyncio.run, coro).result()


def ensure_single_thread_executor(
    read: Callable[[], Any],
    write: Callable[[Any], None],
    lock: threading.Lock,
    *,
    thread_name_prefix: str,
) -> Any:
    """取（必要时惰性创建）调用方持有的单线程执行器。

    双重检查锁：先无锁读一次，避免每次调用都抢锁；未创建时再持锁复查一次，
    避免两个线程同时创建出两个执行器——那会让「线程数恒为 1」静默变成 2，
    而多出来的线程不会报错，只会在线程转储里多一条。

    Args:
        read: 读当前执行器（None 表示还没创建）。
        write: 写回新建的执行器。
        lock: 调用方持有的锁。
        thread_name_prefix: 桥线程名前缀，用于日志与线程转储归因。

    Returns:
        单线程 `ThreadPoolExecutor`。
    """
    executor = read()
    if executor is None:
        with lock:
            executor = read()
            if executor is None:
                executor = ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix=thread_name_prefix
                )
                write(executor)
    return executor
