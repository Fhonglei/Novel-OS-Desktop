"""知识库各自的 embedding 模型：解析、collection 路由、句柄缓存（迁移 022）。

## 这个模块解决的问题

全局 embedding 槽位只有一个，而知识库的内容价值差别很大：几十万字的「别人的
小说，只作文风参考」和几千字的核心设定，没有理由用同一个模型付同一份成本。
迁移 022 让每个库可以单独绑一个模型配置，不绑就用全局槽位。

## 为什么必须分 collection

Chroma 的一个 collection 绑定一个 embedding function，也就绑定一种维度。
往里写另一种维度的向量会直接报错。所以「按库选模型」在实现上等价于
「按模型分 collection」——这不是设计选择，是 Chroma 的约束。

collection 名由 `model_config_id` 派生而不是 `library_id`：绑同一个模型的
多个库应当共用一个 collection，否则十个库就是十份模型加载与十个目录。

## 跨模型的检索结果不能混着排序

不同模型的距离不可比：模型 A 的 0.3 和模型 B 的 0.3 不代表同样的相似程度，
连度量口径都可能不同。所以本模块只负责「按模型分组把每组各自查一遍」，
把分组结果原样交给调用方；**不做跨组的全局排序**。

调用方（`KnowledgeService.search`）据此如实报告「这次用了几个模型」。
假装能合并排序，表现是「相关度 80% 的排在 95% 后面」，看起来像排序有 bug，
而实际是把两把不同的尺子上的读数放在了一起。

## 句柄缓存与释放

`ChromaVectorIndex.__init__` 会 import chromadb（拉起 numpy/onnxruntime），
一次几百毫秒；每个 collection 还各占一个 sqlite 句柄。所以按 collection 名
缓存，`close()` 时全部释放。

关闭必须显式 `gc.collect()`——这条在 `ChromaVectorIndex.close()` 里已经处理，
本模块只要保证每个建出来的索引都被 close 到，不漏。
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any

from database.connection import Database
from database.model_config_store import ModelConfigStore
from services.embedding_provider import EmbeddingNotBoundError, ResolvedEmbedding
from services.vector_index import DEFAULT_COLLECTION, ChromaVectorIndex, embedding_index_identity

logger = logging.getLogger(__name__)

#: 派生 collection 名的前缀。与 `DEFAULT_COLLECTION`（全局槽位那一个）区分开，
#: 这样在 Chroma 目录里一眼能看出哪些是按库绑定产生的。
_COLLECTION_PREFIX = "novel_os_kb_"

#: 取 model_config_id 的哈希前 16 位。
#:
#: 为什么不直接把 model_config_id 拼进名字：Chroma 的 collection 名有字符集与
#: 长度限制（3–63，字母数字与下划线/连字符，且要以字母数字开头结尾）。
#: id 是 uuid4 的 32 位十六进制串，拼上前缀正好 43 位、字符集也合法——
#: 本来能直接用。用哈希是为了**名字与 id 不可逆关联**：collection 名会出现在
#: 磁盘目录与日志里，而 model_config_id 是配置的主键，少一处外泄的关联更干净。
_HASH_LENGTH = 16


def collection_name_for(model_config_id: str | None) -> str:
    """这个模型配置的向量该放在哪个 collection。

    `None` = 用全局 embedding 槽位，落在 `DEFAULT_COLLECTION`——也就是迁移 022
    之前的唯一一个 collection。这一点很重要：没绑定的库的向量位置不变，
    升级上来不需要重建索引。
    """
    if model_config_id is None:
        return DEFAULT_COLLECTION
    digest = hashlib.sha256(model_config_id.encode("utf-8")).hexdigest()
    return f"{_COLLECTION_PREFIX}{digest[:_HASH_LENGTH]}"


class ConfiguredEmbedding(ResolvedEmbedding):
    """按指定的 `model_config_id` 生成向量，而不是按 embedding 槽位。

    与父类的差别只有 `resolution()` 一处：父类查 `capability_bindings` 里的
    `embedding` 槽位，本类直接按 id 取模型配置。事件循环、密钥解密、
    provider 构造全部复用——那些逻辑与「用哪个模型」无关，复制一遍只会让
    两条路径慢慢长歪。
    """

    def __init__(
        self,
        db: Database,
        *,
        model_config_id: str,
        secret_store: Any = None,
    ) -> None:
        super().__init__(db, secret_store=secret_store)
        self._model_config_id = model_config_id

    def resolution(self):
        """按 id 取模型配置。取不到返回 None（与父类同一约定：未绑定不抛异常）。

        取不到的情形：配置被删了、被禁用了、或者它的 Provider 被禁用了
        （`load_resolved_model` 只返回两者都 enabled 的组合）。三者对用户来说
        是同一件事——「这个库绑的模型现在用不了」，下一步都是回模型设置页看一眼。
        """
        resolved = ModelConfigStore(self._db).load_resolved_model(self._model_config_id)
        if resolved is None:
            return None
        return _Resolution(resolved)

    def name(self) -> str:
        """给 Chroma 的 EF 名字。带上 wire ID，便于在索引目录里认出用的是谁。"""
        resolution = self.resolution()
        if resolution is None:
            return "novel-os-embedding-unbound"
        return f"novel-os-embedding:{resolution.resolved_model.wire_model_id}"


class _Resolution:
    """把 `ResolvedModel` 包成 `ResolvedEmbedding` 期望的形状。

    父类只用 `resolution().resolved_model.wire_model_id`，所以这里不去构造一个
    完整的 `ModelResolution`：那需要编一个 `agent_id` 与 `resolved_by`，
    而按库绑定既不是 Agent 绑定也不是槽位绑定，填任何一个值都是假信息。
    """

    __slots__ = ("resolved_model",)

    def __init__(self, resolved_model: Any) -> None:
        self.resolved_model = resolved_model


class LibraryEmbeddingRouter:
    """按库把「用哪个模型、写哪个 collection」路由到对应的索引句柄。

    刻意**不**实现 `VectorIndexAdapter` 端口：那个端口的方法签名里没有库这一维
    （`upsert(project_id, source_type, source_id, text)`），硬套上去就得靠
    全局状态传当前库，那是最容易出错的一种接法——一次漏设就把向量写进
    另一个模型的 collection，且不报错。

    所以本类的方法都显式收 `library_id`，由 `KnowledgeService` 显式调用。
    """

    def __init__(
        self,
        db: Database,
        *,
        chroma_dir,
        global_embedding: Any,
        secret_store: Any = None,
    ) -> None:
        self._db = db
        self._chroma_dir = chroma_dir
        self._global_embedding = global_embedding
        self._secret_store = secret_store
        self._indexes: dict[str, ChromaVectorIndex] = {}
        self._embeddings: dict[str, ConfiguredEmbedding] = {}

    # ------------------------------------------------------------------
    # 绑定查询
    # ------------------------------------------------------------------

    def binding_of(self, project_id: str, library_id: str) -> dict[str, Any] | None:
        """这个库绑的模型配置。没绑返回 None（= 用全局槽位）。"""
        row = self._db.query_one(
            "SELECT model_config_id, wire_model_id, dimensions FROM "
            "knowledge_library_embeddings WHERE project_id = ? AND library_id = ?",
            (project_id, library_id),
        )
        if row is None:
            return None
        return {
            "model_config_id": str(row["model_config_id"]),
            "wire_model_id": str(row["wire_model_id"]),
            "dimensions": int(row["dimensions"]) if row["dimensions"] is not None else None,
        }

    def bindings_of_project(self, project_id: str) -> dict[str, dict[str, Any]]:
        """library_id → 绑定信息。一次查完，不在循环里逐库查。"""
        rows = self._db.query_all(
            "SELECT library_id, model_config_id, wire_model_id, dimensions FROM "
            "knowledge_library_embeddings WHERE project_id = ?",
            (project_id,),
        )
        return {
            str(row["library_id"]): {
                "model_config_id": str(row["model_config_id"]),
                "wire_model_id": str(row["wire_model_id"]),
                "dimensions": int(row["dimensions"]) if row["dimensions"] is not None else None,
            }
            for row in rows
        }

    def libraries_sharing(self, project_id: str, model_config_id: str) -> list[str]:
        """还有哪些库绑着同一个模型配置。

        清理旧向量时要用：一个 collection 可能装着多个库的向量，
        整个删掉会把别的库的索引一起删了——而那个库不会有任何提示，
        只会在下次检索时命中 0 条。
        """
        rows = self._db.query_all(
            "SELECT library_id FROM knowledge_library_embeddings "
            "WHERE project_id = ? AND model_config_id = ?",
            (project_id, model_config_id),
        )
        return [str(row["library_id"]) for row in rows]

    # ------------------------------------------------------------------
    # 句柄
    # ------------------------------------------------------------------

    def embedding_for(self, project_id: str, library_id: str) -> Any:
        """这个库该用哪个 embedding 对象。没绑就是全局那个。

        与 `index_for` 不同，这里没绑时**返回全局的 embedding 而不是 None**：
        embedding 对象是无状态的调用器，多持一个引用没有句柄冲突的问题，
        而调用方要问的是「这个库能不能算向量」，全局那个正是答案。
        """
        binding = self.binding_of(project_id, library_id)
        if binding is None:
            return self._global_embedding
        return self._configured(binding["model_config_id"])

    def _configured(self, model_config_id: str) -> ConfiguredEmbedding:
        embedding = self._embeddings.get(model_config_id)
        if embedding is None:
            embedding = ConfiguredEmbedding(
                self._db, model_config_id=model_config_id, secret_store=self._secret_store
            )
            self._embeddings[model_config_id] = embedding
        return embedding

    def index_for(self, project_id: str, library_id: str) -> ChromaVectorIndex | None:
        """这个库该写/查哪个索引句柄。**没绑模型的库返回 None。**

        返回 None 而不是「全局那个 collection 的句柄」，这一点是刻意的，
        而且是本模块最容易搞错的地方：

        全局 collection 已经有一个所有者了 —— `main.py` 装配的
        `LazyVectorIndex`（`app.state.vector_index`）。这里再开一个句柄，
        同一个 `chroma.sqlite3` 上就有两个连接，于是「重建索引」删目录时
        吃 WinError 32，而报错位置与真正没关掉的那个句柄毫无关系。

        所以「没绑定的库用哪个句柄」这个决定归 `KnowledgeService`：
        它手上就有 `self._vector_index`。router 只回答「绑了模型的库用哪个」。

        Raises:
            EmbeddingNotBoundError: 绑了模型，但那个模型配置现在用不了
                （被删除或停用）。这与「没绑」是两件事，不能都用 None 表示。
        """
        binding = self.binding_of(project_id, library_id)
        if binding is None:
            return None

        embedding = self._configured(binding["model_config_id"])
        if not embedding.bound:
            raise EmbeddingNotBoundError(
                "这个知识库绑的 embedding 模型现在用不了（可能被删除或停用了）。"
                "到「模型与设置」看一眼，或者把这个库改回用全局 embedding 模型。"
            )

        # 配置 ID 不变时仍可能原地更换模型；不能复用旧向量空间。
        identity = embedding_index_identity(embedding)
        name = collection_name_for(identity)
        index = self._indexes.get(name)
        if index is None:
            index = ChromaVectorIndex(
                self._chroma_dir, embedding=embedding, collection_name=name, expected_identity=identity,
            )
            self._indexes[name] = index
        return index

    def group_by_model(
        self, project_id: str, library_ids: list[str]
    ) -> list[tuple[str | None, list[str]]]:
        """把这批库按「用哪个模型配置」分组。

        返回 [(model_config_id 或 None, 该组的库)]，`None` 那一组是跟随全局的库。
        排序确定：None 组在最前，其余按 model_config_id 排 —— 否则「取前 N 条」
        会随字典序抖动，同一次检索两次跑出不同结果。

        只做分组，不发检索：检索要用到全局索引句柄，而那个句柄归
        `KnowledgeService`（见 `index_for` 的文档）。
        """
        bindings = self.bindings_of_project(project_id)
        groups: dict[str | None, list[str]] = {}
        for library_id in library_ids:
            binding = bindings.get(library_id)
            key = binding["model_config_id"] if binding else None
            groups.setdefault(key, []).append(library_id)
        return sorted(groups.items(), key=lambda item: (item[0] is not None, item[0] or ""))

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    def close(self) -> None:
        """释放所有 collection 句柄与 embedding 的后台循环。

        逐个 close 且不让一个失败挡住其余的：Windows 上 Chroma 的 sqlite 句柄
        没释放会让「重建索引」删目录时吃 WinError 32，而那个报错会出现在
        一个和真正没关掉的句柄毫无关系的地方。
        """
        for name, index in list(self._indexes.items()):
            try:
                index.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("关闭 collection %s 失败：%s", name, exc)
        self._indexes.clear()
        for model_config_id, embedding in list(self._embeddings.items()):
            try:
                embedding.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("关闭 embedding %s 失败：%s", model_config_id, exc)
        self._embeddings.clear()


__all__ = [
    "ConfiguredEmbedding",
    "LibraryEmbeddingRouter",
    "collection_name_for",
]
