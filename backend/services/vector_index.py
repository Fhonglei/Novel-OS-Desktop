"""可删除、可重建的持久化派生索引（规格第 2 章、24.3 第 11 项、25.2）。

## 这个模块解决什么

规格 24.3 第 11 项要求「删除 Chroma 目录后重建索引，功能不受影响」，
第 1342 行进一步说明：**SQLite 是唯一事实来源，Chroma 只是可删除、可重建的
派生索引**。在此之前 `PostcommitService` 只有一个内存 adapter
（`InMemoryVectorIndex`），没有任何落盘目录，所以「删除目录」这件事既无法执行
也无法验证。本模块补上落盘实现：

- `ChromaVectorIndex` 用 `chromadb.PersistentClient` 把派生条目写进
  `<data_dir>/indexes/chroma`（规格 25.2 的 `indexes\\` 位置）。
- 它实现 `PostcommitService` 的 `VectorIndexAdapter` 端口（upsert / delete /
  drop_project），因此能直接注入既有的 `vector_outbox` 消费与重建路径，
  不需要另造一条重建流程。
- 额外提供 `search()` 与 `count()`：没有检索能力就无法验证「重建后功能不受影响」。
- 提供 `close()` 与 `delete_index_directory()`：Windows 上 Chroma 会一直持有
  `chroma.sqlite3` 句柄，不显式关闭就删不掉目录。

## 边界：它不是事实源，也不写 Canon

本模块**完全不访问 SQLite 事实库**：待索引文本由 `PostcommitService` 从 Canon
读出后传进来。它没有 `Database`、没有 Repository、不碰 `chapters`、
`bible_assets`、`truth_events`、`fact_assertions`。删掉整个索引目录不影响任何
Canon，这正是第 11 项要证明的性质。

## 边界：语义检索仍是 MVP 暂缓项

规格 21.2 明文把「Chroma 语义检索」列为暂缓项，且要求暂缓项「必须预留接口与
数据字段」。因此本模块只提供**结构可用**的落盘索引与按 id/文本的检索，
`embedding` 必须由调用方注入，模块**不内置任何语义 embedding 默认值**。
`DeterministicHashEmbedding` 是离线确定性桩，只保证同文本同向量，
**不具备语义相似性**，仅用于结构验证与测试，绝不能当成语义检索能力。
真实 embedding 模型的接入与 ContextPacket 的语义检索注入仍属暂缓范围。

## 不联网

`PersistentClient` 配 `anonymized_telemetry=False`，关掉 Chroma 自带的 posthog
上报（规格 9.8 不得向外发送遥测）。注入的 embedding 为本地确定性实现时，
整条路径不下载模型、不发起任何网络请求。
"""

from __future__ import annotations

import gc
import hashlib
import json
import logging
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger("novel_os.vector_index")

#: 派生索引在 `<data_dir>/indexes/` 下的子目录名。
CHROMA_SUBDIR = "chroma"

#: 单一 collection 承载全部项目，项目隔离靠 metadata 的 project_id。
#: 不按项目建 collection：删除单个项目的派生数据用 `drop_project()` 的
#: metadata 过滤即可，按项目建 collection 会让「删除整个索引目录」之外
#: 多出一条容易漏掉的清理路径。
DEFAULT_COLLECTION = "novel_os_derived"


def model_index_identity(model: Any) -> str:
    """同维度也可能是不同向量空间；身份必须包含服务、配置与精确模型 ID。"""
    payload = {key: getattr(model, key, None) for key in (
        "model_config_id", "provider_id", "base_url", "wire_model_id", "embedding_dimensions",
    )}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:24]


def embedding_index_identity(embedding: Any) -> str | None:
    resolver = getattr(embedding, "resolution", None)
    resolution = resolver() if callable(resolver) else None
    return model_index_identity(resolution.resolved_model) if resolution is not None else None


class _IdentityBoundEmbedding:
    """每次调用核对 collection 的固定身份，再使用同一解析快照发出请求。"""
    def __init__(self, delegate: Any, identity: str) -> None:
        self._delegate, self._identity = delegate, identity

    def __call__(self, input: list[str]) -> list[list[float]]:
        resolution = self._delegate.resolution()
        if resolution is None or model_index_identity(resolution.resolved_model) != self._identity:
            raise RuntimeError("索引期间 embedding 模型配置发生变化，请按当前模型重试索引。")
        frozen = getattr(self._delegate, "embed_with_resolution", None)
        return frozen(input, resolution) if callable(frozen) else self._delegate(input)

    def name(self) -> str:
        return f"novel-os-embedding:{self._identity}"

    def get_config(self) -> dict[str, Any]:
        return {}

#: 确定性桩 embedding 的维度。取 64 维：够区分条目，又不让索引体积失控。
STUB_EMBEDDING_DIM = 64


class TextEmbedding(Protocol):
    """embedding 端口。实现方必须是可注入的，测试才能完全离线。"""

    def __call__(self, input: list[str]) -> list[list[float]]: ...


@dataclass(frozen=True)
class VectorUpsertItem:
    """批量写入的一条。字段与单条 `upsert()` 的四个参数一一对应。"""

    project_id: str
    source_type: str
    source_id: str
    text: str


@dataclass(frozen=True)
class VectorHit:
    """一条检索命中。`source_type` / `source_id` 指回 SQLite 事实源。"""

    source_type: str
    source_id: str
    text: str
    distance: float


def resolve_chroma_dir(indexes_dir: Path) -> Path:
    """派生索引目录：`<data_dir>/indexes/chroma`（规格 25.2）。

    刻意要求显式传入 `indexes_dir`，不在这里调用 `RuntimePaths.resolve()`：
    那会在没有 `NOVEL_OS_DATA_DIR` 时按规格兜底创建真实的 D 盘数据目录，
    测试里一旦误调就会碰到真实运行数据。
    """
    return Path(indexes_dir) / CHROMA_SUBDIR


def delete_index_directory(chroma_dir: Path) -> bool:
    """删除整个派生索引目录（规格 24.3 第 11 项的「删除 Chroma 目录」）。

    调用前必须先 `ChromaVectorIndex.close()`：Windows 上未释放的
    `chroma.sqlite3` 句柄会让删除失败。返回目录是否确实不存在了。

    只删派生索引目录，绝不碰 `novel_os.db`。
    """
    path = Path(chroma_dir)
    if path.exists():
        shutil.rmtree(path)
        logger.info("已删除派生索引目录：%s", path)
    return not path.exists()


class DeterministicHashEmbedding:
    """离线确定性 embedding 桩。**不具备语义相似性。**

    只保证「同文本 → 同向量」，因此可以验证条目确实被写入、删除、重建，
    以及能按原文精确检回。它不是语义检索：不同措辞的近义句不会靠近。
    规格 21.2 把语义检索列为暂缓项，真实 embedding 模型接入时替换本类即可，
    `ChromaVectorIndex` 无需改动。

    用它而不是 Chroma 默认 embedding 的原因：默认的 ONNXMiniLM_L6_V2 会在首次
    调用时联网下载模型，违反「不发起真实外部请求」。
    """

    def __init__(self, *, dim: int = STUB_EMBEDDING_DIM) -> None:
        if dim <= 0:
            raise ValueError("embedding 维度必须为正数。")
        self._dim = dim

    @property
    def dim(self) -> int:
        return self._dim

    def __call__(self, input: list[str]) -> list[list[float]]:  # noqa: A002
        # 参数名必须叫 input：Chroma 的 EmbeddingFunction 协议按关键字调用它。
        return [self._embed(str(item)) for item in input]

    def _embed(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        repeated = (digest * ((self._dim // len(digest)) + 1))[: self._dim]
        return [byte / 255.0 for byte in repeated]

    @staticmethod
    def name() -> str:
        """Chroma 1.x 把 EF 名写进 collection 配置，必须稳定。"""
        return "novel-os-deterministic-hash-stub"

    def get_config(self) -> dict[str, Any]:
        return {"dim": self._dim}

    @staticmethod
    def build_from_config(config: dict[str, Any]) -> "DeterministicHashEmbedding":
        return DeterministicHashEmbedding(dim=int(config.get("dim", STUB_EMBEDDING_DIM)))


class ChromaVectorIndex:
    """落盘的 `VectorIndexAdapter` 实现，可整目录删除后从 Canon 重建。

    实现 `PostcommitService` 的 `VectorIndexAdapter` 端口（upsert / delete /
    drop_project），因此可直接注入既有 `vector_outbox` 消费路径：

        index = ChromaVectorIndex(chroma_dir, embedding=DeterministicHashEmbedding())
        service = PostcommitService(db, vector_index=index)

    刻意不在这里查 SQLite：文本由 `PostcommitService._vector_source_text()`
    从 Canon 读出后传进来，本类因此不可能反过来成为事实源。

    `embedding` 是必填参数，没有默认值：默认值一旦指向 Chroma 自带 EF 就会联网
    下载模型，指向确定性桩又会把「非语义」伪装成语义检索能力。
    """

    def __init__(
        self,
        chroma_dir: Path,
        *,
        embedding: TextEmbedding,
        collection_name: str = DEFAULT_COLLECTION,
        expected_identity: str | None = None,
    ) -> None:
        # 局部导入：chromadb 导入代价高（拉起 numpy/onnxruntime 传递依赖），
        # 而 backend 的大部分请求路径根本不需要派生索引。
        import chromadb
        from chromadb.api.types import EmbeddingFunction
        from chromadb.config import Settings

        self._dir = Path(chroma_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._collection_name = collection_name
        if expected_identity is not None:
            embedding = _IdentityBoundEmbedding(embedding, expected_identity)
        self._embedding = embedding

        # 注入对象若自报名字就用它，否则给个中性名。先算好再进类体：
        # Chroma 在部分路径上按类调用 name()，闭包捕获比走实例属性稳。
        name_getter = getattr(embedding, "name", None)
        embedding_name = name_getter() if callable(name_getter) else "novel-os-injected"
        config_getter = getattr(embedding, "get_config", None)
        embedding_config = config_getter() if callable(config_getter) else {}

        # Chroma 要求 EF 继承它的基类才能提供 embed_query；用薄适配器包住注入的
        # 可调用对象，保持本模块对 chromadb 类型的依赖只在运行时存在。
        class _InjectedEmbeddingFunction(EmbeddingFunction):  # type: ignore[misc]
            def __init__(self, delegate: TextEmbedding) -> None:
                self._delegate = delegate

            def __call__(self, input):  # noqa: A002, ANN001
                return self._delegate(list(input))

            @staticmethod
            def name() -> str:
                return embedding_name

            def get_config(self) -> dict[str, Any]:
                return dict(embedding_config)

            @staticmethod
            def build_from_config(config: dict[str, Any]):  # noqa: ANN205
                # 返回 NotImplemented 让 Chroma 的 is_legacy() 判定为 legacy，
                # 从而**不把 EF 配置写进 collection**。这是刻意的：EF 必须由调用方
                # 每次注入，绝不能从磁盘配置里自动重建出一个 embedding——
                # 否则删目录重建后可能悄悄换成另一个 embedding 而无人察觉。
                return NotImplemented

        self._client = chromadb.PersistentClient(
            path=str(self._dir),
            # 规格 9.8：不得向外发送遥测。Chroma 默认开启 posthog 上报。
            settings=Settings(anonymized_telemetry=False),
        )
        self._collection = self._client.get_or_create_collection(
            self._collection_name,
            embedding_function=_InjectedEmbeddingFunction(embedding),
        )
        self._closed = False

    # ---------- VectorIndexAdapter 端口 ----------

    def upsert(self, *, project_id: str, source_type: str, source_id: str, text: str) -> None:
        """写入或更新一条派生条目。

        空文本按「删除该条目」处理：Chroma 不接受空文档，而空正文或空摘要没有
        任何检索价值。把它写成占位条目会让检索结果里出现查不到内容的命中。
        """
        normalized = (text or "").strip()
        if not normalized:
            self.delete(project_id=project_id, source_type=source_type, source_id=source_id)
            return
        self._collection.upsert(
            ids=[self._doc_id(project_id, source_type, source_id)],
            documents=[normalized],
            metadatas=[
                {
                    "project_id": project_id,
                    "source_type": source_type,
                    "source_id": source_id,
                }
            ],
        )

    def upsert_many(self, items: "Sequence[VectorUpsertItem]") -> None:
        """一次写入多条，**一次 embedding 调用**。

        这是重建索引唯一能接受的写法：Chroma 每次 `upsert()` 调一次 EF，
        而 EF 背后是一次网络请求。一本百万字的书重建时有几百条待索引条目，
        逐条写就是几百次串行 HTTP 往返——按每次 300ms 算要几分钟，
        而用户面前只有一个转圈的按钮。

        空文本的条目转成 delete（与单条版本同一口径），因此这里可能既发
        一次批量 upsert 又发若干次 delete。delete 不经 embedding，不算代价。

        批次大小由调用方控制：embedding 接口通常同时限制条数与总 token，
        本类不知道上游的限额是多少，因此不在这里再切一层。
        """
        payload: list[VectorUpsertItem] = []
        for item in items:
            normalized = (item.text or "").strip()
            if not normalized:
                self.delete(
                    project_id=item.project_id,
                    source_type=item.source_type,
                    source_id=item.source_id,
                )
                continue
            payload.append(
                VectorUpsertItem(
                    project_id=item.project_id,
                    source_type=item.source_type,
                    source_id=item.source_id,
                    text=normalized,
                )
            )
        if not payload:
            return
        self._collection.upsert(
            ids=[
                self._doc_id(item.project_id, item.source_type, item.source_id)
                for item in payload
            ],
            documents=[item.text for item in payload],
            metadatas=[
                {
                    "project_id": item.project_id,
                    "source_type": item.source_type,
                    "source_id": item.source_id,
                }
                for item in payload
            ],
        )

    def delete(self, *, project_id: str, source_type: str, source_id: str) -> None:
        """删除一条派生条目。条目不存在时是空操作，重复消费 delete 不报错。"""
        self._collection.delete(ids=[self._doc_id(project_id, source_type, source_id)])

    def drop_project(self, *, project_id: str) -> None:
        """删除一个项目的全部派生条目，其他项目不受影响。"""
        self._collection.delete(where={"project_id": project_id})

    # ---------- 检索与统计 ----------

    def search(
        self,
        *,
        project_id: str,
        query: str,
        limit: int = 5,
        source_type: str | None = None,
    ) -> list[VectorHit]:
        """按项目检索派生条目。

        注入确定性桩 embedding 时这是**精确文本检索**，不是语义检索
        （规格 21.2 暂缓）。它的作用是验证「重建后条目确实可被检回」。
        """
        conditions: list[dict[str, Any]] = [{"project_id": {"$eq": project_id}}]
        if source_type is not None:
            conditions.append({"source_type": {"$eq": source_type}})
        where = conditions[0] if len(conditions) == 1 else {"$and": conditions}

        result = self._collection.query(
            query_texts=[query],
            n_results=max(int(limit), 1),
            where=where,
            include=["documents", "metadatas", "distances"],
        )
        hits: list[VectorHit] = []
        metadatas = (result.get("metadatas") or [[]])[0] or []
        documents = (result.get("documents") or [[]])[0] or []
        distances = (result.get("distances") or [[]])[0] or []
        for index, metadata in enumerate(metadatas):
            meta = dict(metadata or {})
            hits.append(
                VectorHit(
                    source_type=str(meta.get("source_type", "")),
                    source_id=str(meta.get("source_id", "")),
                    text=str(documents[index]) if index < len(documents) else "",
                    distance=float(distances[index]) if index < len(distances) else 0.0,
                )
            )
        return hits

    def count(self, *, project_id: str | None = None) -> int:
        """派生条目数。不传 project_id 时统计整个 collection。"""
        if project_id is None:
            return int(self._collection.count())
        result = self._collection.get(where={"project_id": project_id}, include=[])
        return len(result.get("ids") or [])

    # ---------- 生命周期 ----------

    @property
    def directory(self) -> Path:
        return self._dir

    @property
    def collection_name(self) -> str:
        return self._collection_name

    def delete_from_collection(self, collection_name: str, *, project_id: str, source_type: str, source_id: str) -> None:
        # 删除不需要生成向量，也不能因原模型已被删除而失去清理能力。
        names = {item.name if hasattr(item, "name") else str(item) for item in self._client.list_collections()}
        if collection_name in names:
            self._client.get_collection(collection_name, embedding_function=None).delete(
                ids=[self._doc_id(project_id, source_type, source_id)]
            )

    def close(self) -> None:
        """释放 Chroma 句柄，使索引目录可被删除。可重复调用。

        Windows 上 `chroma.sqlite3` 被持有时 `shutil.rmtree` 会抛
        PermissionError，因此「删除 Chroma 目录」这条验收路径必须先关闭。
        """
        if self._closed:
            return
        self._closed = True
        try:
            from chromadb.api.client import SharedSystemClient

            self._client._system.stop()
            SharedSystemClient.clear_system_cache()
        except Exception as exc:  # noqa: BLE001 - 关闭失败不该让调用方崩
            logger.warning("关闭派生索引时出现异常：%s", exc)

        # 必须强制一次循环 GC，否则上面两步**不足以**释放 chroma.sqlite3 的句柄。
        #
        # `stop()` 只是丢掉引用。底层那个 `sqlite3.Connection` 被引用环持着，
        # 引用计数归零不了，要等循环 GC 才终结——句柄在那之前一直占着。
        #
        # 实测数据（30 次开-关-删循环，见修复时的探针）：
        #   只 delete 不存在的 id：不加 GC 20/30 成功，加了 30/30
        #   有 upsert 的路径：      不加 GC 28/30 成功，加了 30/30
        # 表现就是 `test_repeated_delete_and_close_are_idempotent` 三次单跑里
        # 失败一次，而整文件跑又能过——因为后续测试恰好触发了 GC。
        #
        # 别把它当测试抖动放过：这条路径服务的是「重建索引」与「还原点恢复」
        # （规格 24.3 第 11 项），漏在生产里就是用户点重建偶发
        # 「另一个程序正在使用此文件」。
        #
        # 全量 GC 有开销，但 close() 只在退出、删除索引、重建前调用，不在热路径上。
        gc.collect()

    def __enter__(self) -> "ChromaVectorIndex":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @staticmethod
    def _doc_id(project_id: str, source_type: str, source_id: str) -> str:
        return f"{project_id}:{source_type}:{source_id}"


class LazyVectorIndex:
    """按需构造 `ChromaVectorIndex` 的包装。实现同一个 VectorIndexAdapter 端口。

    ## 为什么要懒建

    `ChromaVectorIndex.__init__` 会 import chromadb，进而拉起 numpy 与
    onnxruntime——一次几百毫秒。sidecar 启动时构造它，等于给每次启动都加上
    这个代价，而未绑定 embedding 的用户根本用不到向量索引。

    ## 未绑定时的行为：报错，不静默跳过

    `embedding` 未绑定时 upsert 会抛 `EmbeddingNotBoundError`。这个异常由
    `PostcommitService.consume_vector_op` 捕获并记进 `vector_outbox` 的失败
    原因，用户能在后台任务面板里看到「向量检索未绑定模型」。

    绝不在这里静默跳过：跳过意味着 outbox 被标成已完成而向量并不存在，
    之后绑定了模型也不会补回来——那才是真正难查的失忆。
    """

    def __init__(self, *, indexes_dir: Path, embedding: TextEmbedding) -> None:
        self._indexes_dir = Path(indexes_dir)
        self._embedding = embedding
        self._index: ChromaVectorIndex | None = None
        self._indexes: dict[str, ChromaVectorIndex] = {}

    @property
    def chroma_dir(self) -> Path:
        return self._indexes_dir / CHROMA_SUBDIR

    def _ensure(self) -> ChromaVectorIndex:
        """真要用了才建。未绑定 embedding 时先报错，不建空索引目录。

        顺序很重要：先查绑定再建目录。反过来会在未绑定时留下一个空的 Chroma
        目录，而记忆系统状态页会据此报「索引已就绪」——一个空索引比没有索引
        更容易误导。
        """
        bound = getattr(self._embedding, "bound", True)
        if not bound:
            from services.embedding_provider import EmbeddingNotBoundError

            raise EmbeddingNotBoundError(
                "向量检索能力未绑定 embedding 模型，无法写入向量索引。"
                "请在「模型与设置 → 记忆系统」里选一个 embedding 模型。"
                "标签命中与全文检索不受影响。"
            )
        identity = embedding_index_identity(self._embedding)
        name = f"novel_os_global_{identity}" if identity else DEFAULT_COLLECTION
        if name not in self._indexes:
            self._indexes[name] = ChromaVectorIndex(
                self.chroma_dir, embedding=self._embedding, collection_name=name, expected_identity=identity,
            )
        self._index = self._indexes[name]
        return self._index

    @property
    def collection_name(self) -> str:
        identity = embedding_index_identity(self._embedding)
        return f"novel_os_global_{identity}" if identity else DEFAULT_COLLECTION

    def delete_from_collection(self, collection_name: str, **kwargs: Any) -> None:
        self._ensure().delete_from_collection(collection_name, **kwargs)

    # ---------- VectorIndexAdapter 端口 ----------

    def upsert(self, *, project_id: str, source_type: str, source_id: str, text: str) -> None:
        self._ensure().upsert(
            project_id=project_id, source_type=source_type, source_id=source_id, text=text
        )

    def upsert_many(self, items: Sequence[VectorUpsertItem]) -> None:
        # 空批次不触发 `_ensure()`：那会在未绑定 embedding 时把「没有要写的东西」
        # 报成「未绑定模型」，而这两件事的下一步完全不同。
        if not items:
            return
        self._ensure().upsert_many(items)

    def delete(self, *, project_id: str, source_type: str, source_id: str) -> None:
        self._ensure().delete(
            project_id=project_id, source_type=source_type, source_id=source_id
        )

    def drop_project(self, *, project_id: str) -> None:
        self._ensure().drop_project(project_id=project_id)

    # ---------- 只读检索 ----------

    def search(
        self,
        *,
        project_id: str,
        query: str,
        limit: int = 5,
        source_type: str | None = None,
    ) -> list[VectorHit]:
        """检索代理。未绑定 embedding 时抛 `EmbeddingNotBoundError`。

        和写入口用同一个 `_ensure()`：不能在这里放宽成「未绑定就返回空列表」。
        空列表和「检索到 0 条」长得一样，用户会以为资料没导进去，
        而真正的原因是没绑 embedding 模型——那是两条完全不同的下一步。
        """
        return self._ensure().search(
            project_id=project_id, query=query, limit=limit, source_type=source_type
        )

    def count(self, *, project_id: str | None = None) -> int:
        """派生条目数。未绑定时同样抛错，理由同 `search`。"""
        return self._ensure().count(project_id=project_id)

    # ---------- 生命周期 ----------

    def close(self) -> None:
        """释放句柄。没建过就是空操作。"""
        for index in self._indexes.values():
            index.close()
        self._indexes.clear()
        self._index = None


__all__ = [
    "CHROMA_SUBDIR",
    "DEFAULT_COLLECTION",
    "STUB_EMBEDDING_DIM",
    "ChromaVectorIndex",
    "DeterministicHashEmbedding",
    "LazyVectorIndex",
    "TextEmbedding",
    "VectorHit",
    "VectorUpsertItem",
    "delete_index_directory",
    "resolve_chroma_dir",
]
