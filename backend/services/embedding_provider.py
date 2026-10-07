"""把用户绑定的 embedding 模型接成 `TextEmbedding` 端口。

规格依据：3.1（embedding 是可选槽位）、11.2（语义检索是补充，未绑定时标签检索
仍然工作）、最高原则 14（向量库只是可删除可重建的索引）、15/16（不硬编码模型）。

## 这个模块解决什么

在它之前，`embedding` 槽位是**空转**的：
- `LiteLLMProvider.embed()` 写好了，但生产代码里没有任何一处调用；
- `ChromaVectorIndex` 写好了，但 `main.py` 没有注入，`PostcommitService`
  默认用 `InMemoryVectorIndex`（重启即失忆）；
- 于是用户在 UI 里把 Qwen3 Embedding 绑到 embedding 槽位，界面显示"已绑定"，
  实际一个向量都不会产生。

界面显示绑定成功而后端什么都没做，是 CLAUDE.md 交付纪律明令禁止的静默失败。
本模块把这条链接上。

## 为什么要同步包装

`consume_vector_op` 整条路径是同步的（`Database` 是同步单连接，见
`database/connection.py` 文件头的设计决定），而 `LiteLLMProvider.embed()`
是 async。所以这里必须把 async 调用桥回同步。

做法是在**独立线程里跑一个自己的事件循环**，而不是 `asyncio.run()`：
后者在已有运行循环的线程里会直接抛 RuntimeError。FastAPI 的同步端点跑在
线程池里（那里没有循环，asyncio.run 可行），但 `postcommit` 也可能被
async 路径调用到，两种情况都要能工作。一个专用线程对两者都成立。

## 未绑定时不报错，而是明确降级

`resolve()` 抛 `ModelNotBoundError` 时本模块返回 None，由调用方决定降级行为。
不在这里造一个假 embedding：`DeterministicHashEmbedding` 只保证同文本同向量，
**不具备语义相似性**，把它当语义检索用会让"检索到的相关章节"实际是随机的，
而用户完全看不出来。宁可语义检索不可用并在 UI 明示。
"""

from __future__ import annotations

import asyncio
import logging
import threading
from concurrent.futures import Future
from typing import Any

from database.connection import Database
from models.resolver import ModelNotBoundError, ModelResolver
from schemas.model_config import CapabilitySlot

logger = logging.getLogger("novel_os.embedding")

#: embedding 槽位由哪个 agent_id 承载。
#:
#: 规格第 27 章的 31 个 Agent 里没有"embedding Agent"——向量化是确定性任务，
#: 不是 Agent（规格 7.5 明令禁止把确定性任务做成 Agent）。所以这里直接按
#: **槽位**解析，不假借某个 Agent 的身份。`ModelResolver.resolve()` 要求
#: agent_id，因此走 `resolve_slot()`（见下）绕过 Agent 维度。
_SLOT = CapabilitySlot.EMBEDDING


class ResolvedEmbedding:
    """按 `embedding` 槽位绑定的模型生成向量。

    实现 `services.vector_index.TextEmbedding` 协议：`(list[str]) -> list[list[float]]`。

    ## 维度一致性

    向量库里已有的向量是用**当时那个模型**算的。换 embedding 模型后维度或
    语义空间都会变，旧向量与新查询不可比。本类只负责算，维度变更的检测与
    重建提示由 `MemoryService` 负责（它会把库里记录的维度与当前模型的维度
    比出来，在 UI 上要求用户重建索引）。
    """

    def __init__(
        self,
        db: Database,
        *,
        resolver: ModelResolver | None = None,
        secret_store: Any = None,
    ) -> None:
        self._db = db
        self._resolver = resolver or ModelResolver(db)
        self._secret_store = secret_store
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # ---------- TextEmbedding 协议 ----------

    def __call__(self, input: list[str]) -> list[list[float]]:  # noqa: A002
        """同步生成向量。空列表直接返回，不发请求。"""
        texts = [text for text in input]
        if not texts:
            return []
        return self._run(self._embed_async(texts))

    def name(self) -> str:
        """给 Chroma 的 EF 名字。带上 wire ID，便于在索引目录里认出用的是谁。"""
        resolution = self.resolution()
        if resolution is None:
            return "novel-os-embedding-unbound"
        return f"novel-os-embedding:{resolution.resolved_model.wire_model_id}"

    def get_config(self) -> dict[str, Any]:
        return {}

    # ---------- 绑定状态 ----------

    def resolution(self):
        """当前 embedding 槽位解析结果。未绑定时返回 None，不抛异常。

        未绑定是**预期状态**（可选槽位），不是错误：调用方据此降级。
        """
        try:
            return self._resolver.resolve_capability_slot(_SLOT)
        except ModelNotBoundError:
            return None

    @property
    def bound(self) -> bool:
        return self.resolution() is not None

    # ---------- 内部 ----------

    def embed_with_resolution(self, texts: list[str], resolution: Any) -> list[list[float]]:
        """索引传入本次核对过的身份，避免改绑发生在检查与实际请求之间。"""
        return self._run(self._embed_async(texts, resolution=resolution))

    async def _embed_async(self, texts: list[str], *, resolution: Any = None) -> list[list[float]]:
        resolution = resolution if resolution is not None else self.resolution()
        if resolution is None:
            # 走到这里说明调用方没先查 bound。给明确中文错误而不是返回空列表——
            # 空列表会让 Chroma 存进零向量，看起来成功实际全错。
            raise EmbeddingNotBoundError(
                "向量检索能力未绑定模型，无法生成向量。"
                "请在「模型与设置 → 记忆系统」里为向量检索选一个 embedding 模型。"
            )

        if self._secret_store is None:
            raise EmbeddingNotBoundError(
                "密钥存储未就绪，无法解密 embedding 模型的 API Key。请重启应用后重试。"
            )

        from providers.registry import build_provider

        provider = build_provider(resolution.resolved_model, self._secret_store)
        return await provider.embed(
            texts, model_name=resolution.resolved_model.wire_model_id
        )

    def _run(self, coro) -> Any:
        """在专用线程的事件循环里跑一个协程并等结果。

        线程与循环懒创建、之后复用：每次调用都新建循环会让 httpx 的连接池
        无法复用，逐条索引时每次都要重新握手 TLS。
        """
        loop = self._ensure_loop()
        future: Future = asyncio.run_coroutine_threadsafe(coro, loop)
        return future.result()

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and not self._loop.is_closed():
                return self._loop
            loop = asyncio.new_event_loop()
            thread = threading.Thread(
                target=loop.run_forever, name="novel-os-embedding", daemon=True
            )
            thread.start()
            self._loop = loop
            self._thread = thread
            return loop

    def close(self) -> None:
        """停掉后台循环。sidecar 退出时调用。"""
        with self._lock:
            loop, thread = self._loop, self._thread
            self._loop = self._thread = None
        if loop is None:
            return
        loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(timeout=5.0)
        loop.close()


class EmbeddingNotBoundError(RuntimeError):
    """embedding 槽位未绑定模型。面向用户的中文错误（规格 23.1）。"""
