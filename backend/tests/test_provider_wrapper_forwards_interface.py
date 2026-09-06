"""Provider 包装器必须转发基类的全部公开接口。

## 这个缺陷是怎么发现的

真实上游跑整章时，日志里反复出现：

    语义检索取用失败：'RetryingProvider' object has no attribute 'embed'

`embed()` 当时只定义在 `LiteLLMProvider` 上，抽象基类没声明，于是
`RetryingProvider` 也没转发。而 `build_provider()` 返回的一律是包装后的
实例——生产路径上任何调用方都拿不到 `embed`，语义检索（槽位 10）整条失效。

## 为什么单测和桩模式都没抓到

- 调用侧被 `try/except` 兜住，降级成「取不到就算了」：生成照常完成、
  状态机走到终态、`agent_runs` 正常记账，只有日志里一行 WARNING。
- 桩模式那条路没走重试包装，拿到的是裸 provider，`embed` 存在。

也就是说：能力丢了，但所有可观测信号都正常。这类缺陷只有把两层拼起来
（真实 provider + 真实包装 + 真实调用路径）才暴露。
"""

from __future__ import annotations

import inspect

from providers.base import ModelProvider
from providers.retrying import RetryingProvider


def _public_async_methods(cls: type) -> set[str]:
    """类上的公开协程方法名（含异步生成器）。"""
    found: set[str] = set()
    for name, member in inspect.getmembers(cls):
        if name.startswith("_"):
            continue
        if inspect.iscoroutinefunction(member) or inspect.isasyncgenfunction(member):
            found.add(name)
    return found


class TestRetryingProviderForwardsEverything:
    """包装器不能漏掉基类接口。"""

    def test_forwards_all_public_async_methods_of_base(self) -> None:
        """基类每个公开协程方法，包装器都要自己定义一份。

        断言「自己定义」而不是「能访问到」：继承会让缺失的方法静默落到基类
        默认实现上。对 `embed` 来说那个默认实现是抛「不支持向量化」——
        于是一个明明支持向量化的模型会报不支持，比 AttributeError 更难查。
        """
        base_methods = _public_async_methods(ModelProvider)
        own = set(vars(RetryingProvider))
        missing = sorted(base_methods - own)
        assert not missing, (
            f"RetryingProvider 没有转发这些接口：{missing}。"
            "包装器漏转发会让对应能力在生产路径上静默失效"
            "（build_provider 返回的一律是包装后的实例）。"
        )

    def test_embed_is_part_of_the_interface(self) -> None:
        """`embed` 必须在基类上声明。

        单独钉一条：它曾经只存在于 `LiteLLMProvider`，而这正是包装器漏掉
        它的原因——写包装器的人看基类，看不到就不会转发。
        """
        assert "embed" in _public_async_methods(ModelProvider)

    def test_forwarded_embed_reaches_inner(self) -> None:
        """转发要真的落到内层，而不是被基类默认实现接住。

        只断言方法存在不够：一个 `async def embed(...): ...` 空实现也满足
        存在性，却会静默返回 None。
        """
        import asyncio

        seen: dict = {}

        class _Inner(ModelProvider):
            def __init__(self) -> None:
                # 不调 super()：基类构造要 base_url / api_key 等真实配置，
                # 而这里只验转发。`provider_type` 是 RetryingProvider 构造时
                # 会读的属性，必须给。
                self.provider_type = "probe"

            async def complete(self, request):  # pragma: no cover - 本测试不走
                raise AssertionError("不该被调用")

            async def stream_complete(self, request, usage_sink=None):  # pragma: no cover
                raise AssertionError("不该被调用")
                yield ""

            async def test_connection(self):  # pragma: no cover
                raise AssertionError("不该被调用")

            async def embed(self, texts, *, model_name):
                seen["texts"] = texts
                seen["model_name"] = model_name
                return [[0.5, 0.5]]

        wrapper = RetryingProvider(_Inner(), max_retries=0)
        result = asyncio.run(wrapper.embed(["雾河渡口"], model_name="probe-model"))

        assert seen == {"texts": ["雾河渡口"], "model_name": "probe-model"}
        assert result == [[0.5, 0.5]]
