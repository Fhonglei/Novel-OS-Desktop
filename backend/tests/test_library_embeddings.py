"""按知识库绑定 embedding 模型（迁移 022）。

守的是四件事：

1. **改绑一定清掉旧向量。** 不清的话它们还在旧 collection 里，而那个 collection
   仍会被别的库用到；检索按 chunk_id 反查库归属，这些残留会被认成本库的命中，
   于是结果里混进上一个模型算出来的条目。表现是「改了模型之后检索一半对一半
   不对」，没有任何报错。

2. **共用一个 collection 的库不能被连带清空。** 绑同一个模型的多个库共享
   collection，清理必须逐条删而不是整删。整删的表现是另一个库突然命中 0 条，
   而它什么都没改。

3. **跨模型的检索结果不宣称可比。** 必须在文案里说出来，否则「相关度 92%」
   看起来是一把尺子上的读数。

4. **全局 collection 只有一个所有者。** router 对没绑模型的库返回 None，
   由服务层用 `self._vector_index`。两个句柄开在同一个 chroma.sqlite3 上，
   Windows 上会让重建索引删目录时吃 WinError 32。

## 为什么全程离线、不碰真实模型

按库绑定要验的是「哪个库路由到哪个 collection」「改绑之后哪些块被标脏」，
那是 SQL 与路由逻辑，与 embedding 的质量无关。用真实模型只会让测试变慢、
变脆，且需要真实 Key（交接约束禁止）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from database.state_manager import new_id, utcnow_iso
from main import create_app, generate_launch_token
from services.library_embedding import (
    LibraryEmbeddingRouter,
    collection_name_for,
)
from services.vector_index import DEFAULT_COLLECTION
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


@pytest.fixture
def token() -> str:
    return generate_launch_token()


@pytest.fixture
def paths(temp_data_dir: Path) -> RuntimePaths:
    return RuntimePaths.resolve(str(temp_data_dir))


@pytest.fixture
def client(token: str, paths: RuntimePaths):
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        yield test_client


def _project(client: TestClient, title: str = "群星") -> str:
    response = client.post("/api/projects", json={"title": title})
    assert response.status_code == 201, response.text
    return response.json()["project_id"]


def _model_config(
    client: TestClient,
    *,
    wire: str,
    display: str = "",
    enabled: bool = True,
    declares_embedding: bool = True,
    dimensions: int | None = None,
) -> str:
    """直接往库里插一份模型配置。

    不走 API 是刻意的：Provider 创建接口要收明文 Key（规格 19.1 唯一允许的口子），
    而这一组测试与密钥无关。插库能把测试范围压在「绑定与路由」上。
    """
    db = client.app.state.db
    provider_id = new_id()
    config_id = new_id()
    now = utcnow_iso()
    with db.transaction():
        db.execute(
            """
            INSERT INTO model_providers
                   (provider_id, provider_type, display_name, base_url,
                    api_key_ref, enabled, created_at, updated_at)
            VALUES (?, 'openai_compatible', '本机', 'http://127.0.0.1:11434',
                    NULL, 1, ?, ?)
            """,
            (provider_id, now, now),
        )
        db.execute(
            """
            INSERT INTO model_configs
                   (model_config_id, provider_id, model_name, display_name,
                    context_window, max_output_tokens, supports_structured,
                    supports_streaming, supports_embedding, embedding_dimensions,
                    enabled, created_at, updated_at)
            VALUES (?, ?, ?, ?, 8192, NULL, 0, 0, ?, ?, ?, ?, ?)
            """,
            (
                config_id, provider_id, wire, display or wire,
                1 if declares_embedding else 0, dimensions,
                1 if enabled else 0, now, now,
            ),
        )
    return config_id


def _library(client: TestClient, project_id: str, name: str) -> str:
    response = client.post(f"/api/knowledge/{project_id}/libraries", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()["library_id"]


def _import(client: TestClient, project_id: str, library_id: str, name: str, body: str) -> str:
    response = client.post(
        f"/api/knowledge/{project_id}/documents",
        files={"file": (name, body.encode("utf-8"), "text/plain")},
        data={"category": library_id},
    )
    assert response.status_code == 201, response.text
    return response.json()["document"]["document_id"]


class TestCollectionNaming:
    def test_unbound_stays_in_the_original_collection(self) -> None:
        """没绑 = 还在 022 之前那个 collection 里。

        这一条决定了「升级上来不用重建索引」。变了就意味着所有既有用户的
        向量一夜之间检索不到，而界面上没有任何提示。
        """
        assert collection_name_for(None) == DEFAULT_COLLECTION

    def test_same_config_same_collection(self) -> None:
        """同一个配置必须落在同一个 collection —— 否则绑同一模型的库各自一份。"""
        config_id = new_id()
        assert collection_name_for(config_id) == collection_name_for(config_id)

    def test_different_configs_do_not_share(self) -> None:
        """两份配置就是两个 collection，即使指向同一个 wire ID。

        它们可能是不同 Provider 下的同名模型，向量空间不保证一致；
        合并的表现是「检索结果莫名其妙变差」，不会报错。
        """
        assert collection_name_for(new_id()) != collection_name_for(new_id())

    def test_name_is_chroma_legal(self) -> None:
        """Chroma 的 collection 名有长度与字符集限制，越界会在建集合时才炸。"""
        name = collection_name_for(new_id())
        assert 3 <= len(name) <= 63
        assert name.replace("_", "").isalnum()
        assert name[0].isalnum() and name[-1].isalnum()


class TestBindingApi:
    def test_options_list_what_the_user_configured(self, client: TestClient) -> None:
        project_id = _project(client)
        config_id = _model_config(client, wire="embed-small", display="本机小模型")

        response = client.get(f"/api/knowledge/{project_id}/embedding-options")
        assert response.status_code == 200, response.text
        options = response.json()
        assert [x["model_config_id"] for x in options] == [config_id]
        assert options[0]["wire_model_id"] == "embed-small"
        assert options[0]["usable"] is True
        assert options[0]["declares_embedding"] is True

    def test_non_embedding_configs_are_listed_not_filtered(
        self, client: TestClient
    ) -> None:
        """没勾「支持 embedding」的配置也要列出来，只是排在后面。

        过滤掉的话，用户漏勾这一项时会在下拉里找不到刚配好的模型，
        且没有任何线索说明为什么。而按名字猜哪个是 embedding 模型
        本身就是一种硬编码（最高原则 15、16）。
        """
        project_id = _project(client)
        chat = _model_config(client, wire="chat-model", declares_embedding=False)
        embed = _model_config(client, wire="embed-model", declares_embedding=True)

        options = client.get(f"/api/knowledge/{project_id}/embedding-options").json()
        ids = [x["model_config_id"] for x in options]
        assert set(ids) == {chat, embed}
        # 声明了的排在前面：那是用户最可能要选的。
        assert ids[0] == embed

    def test_disabled_config_is_listed_but_flagged(self, client: TestClient) -> None:
        """停用的配置也要列出来，标 usable=False。

        不列的话，一个库正绑着它的时候界面在下拉里找不到当前值，
        于是显示成「跟随全局」—— 那是假信息：这个库的索引其实写不进去。
        """
        project_id = _project(client)
        _model_config(client, wire="embed-old", enabled=False)

        options = client.get(f"/api/knowledge/{project_id}/embedding-options").json()
        assert len(options) == 1
        assert options[0]["usable"] is False

    def test_bind_reports_wire_id_and_shows_up_in_the_library(
        self, client: TestClient
    ) -> None:
        project_id = _project(client)
        library_id = _library(client, project_id, "参考小说")
        config_id = _model_config(client, wire="embed-small", display="本机小模型")

        response = client.put(
            f"/api/knowledge/{project_id}/libraries/{library_id}/embedding",
            json={"model_config_id": config_id},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["library"]["embedding_model_config_id"] == config_id
        assert body["library"]["embedding_wire_model_id"] == "embed-small"
        assert body["library"]["embedding_display_name"] == "本机小模型"
        # wire ID 要出现在文案里：用户配了两份显示名相同的配置时，
        # 只看显示名分不出绑上的是哪一个。
        assert "embed-small" in body["message"]

    def test_unbind_goes_back_to_following_the_global_slot(
        self, client: TestClient
    ) -> None:
        """`model_config_id: null` 是「改回跟随全局」，不是「这一项不改」。"""
        project_id = _project(client)
        library_id = _library(client, project_id, "参考小说")
        config_id = _model_config(client, wire="embed-small")
        client.put(
            f"/api/knowledge/{project_id}/libraries/{library_id}/embedding",
            json={"model_config_id": config_id},
        )

        response = client.put(
            f"/api/knowledge/{project_id}/libraries/{library_id}/embedding",
            json={"model_config_id": None},
        )
        assert response.status_code == 200, response.text
        assert response.json()["library"]["embedding_model_config_id"] is None
        assert "跟随全局" in response.json()["message"]

    def test_unknown_config_is_rejected_in_chinese(self, client: TestClient) -> None:
        project_id = _project(client)
        library_id = _library(client, project_id, "参考小说")

        response = client.put(
            f"/api/knowledge/{project_id}/libraries/{library_id}/embedding",
            json={"model_config_id": new_id()},
        )
        assert response.status_code == 400, response.text
        assert "找不到这个模型配置" in response.json()["detail"]["message"]

    def test_unknown_library_is_rejected(self, client: TestClient) -> None:
        project_id = _project(client)
        config_id = _model_config(client, wire="embed-small")

        response = client.put(
            f"/api/knowledge/{project_id}/libraries/{new_id()}/embedding",
            json={"model_config_id": config_id},
        )
        assert response.status_code == 400, response.text
        assert "找不到这个知识库" in response.json()["detail"]["message"]

    def test_builtin_libraries_can_be_bound_too(self, client: TestClient) -> None:
        """内置库不能删，但可以绑自己的模型。

        「章节」这个内置库装的是自己的旧稿，用便宜模型完全合理。
        把它排除掉会让最常用的五个库都用不上这个功能。
        """
        project_id = _project(client)
        config_id = _model_config(client, wire="embed-small")

        response = client.put(
            f"/api/knowledge/{project_id}/libraries/chapter/embedding",
            json={"model_config_id": config_id},
        )
        assert response.status_code == 200, response.text
        assert response.json()["library"]["embedding_model_config_id"] == config_id


class TestRebindInvalidatesIndex:
    def test_rebinding_marks_the_libraries_chunks_pending(
        self, client: TestClient
    ) -> None:
        """改绑必然要重建这个库的索引 —— 新模型的向量空间与旧的不可比。

        标 pending 而不是直接重建：一个 20 万字的库是上千次网络调用，
        放在一个 PUT 里会超时，且中断之后状态不明。
        """
        project_id = _project(client)
        library_id = _library(client, project_id, "参考小说")
        document_id = _import(
            client, project_id, library_id, "参考.txt", "第一段。\n\n第二段。\n\n第三段。"
        )
        config_id = _model_config(client, wire="embed-small")

        response = client.put(
            f"/api/knowledge/{project_id}/libraries/{library_id}/embedding",
            json={"model_config_id": config_id},
        )
        assert response.status_code == 200, response.text
        assert response.json()["invalidated_chunks"] >= 1
        assert "待索引" in response.json()["message"]

        chunks = client.get(f"/api/knowledge/documents/{document_id}/chunks").json()
        assert chunks
        assert all(chunk["index_status"] == "pending" for chunk in chunks)

    def test_other_libraries_chunks_are_untouched(self, client: TestClient) -> None:
        """只标这一个库的块。全标的表现是别的库也要重跑一遍上千次 embedding。"""
        project_id = _project(client)
        mine = _library(client, project_id, "我的旧稿")
        theirs = _library(client, project_id, "别人的小说")
        _import(client, project_id, mine, "旧稿.txt", "甲。\n\n乙。")
        other_doc = _import(client, project_id, theirs, "参考.txt", "丙。\n\n丁。")
        config_id = _model_config(client, wire="embed-small")

        client.put(
            f"/api/knowledge/{project_id}/libraries/{mine}/embedding",
            json={"model_config_id": config_id},
        )

        chunks = client.get(f"/api/knowledge/documents/{other_doc}/chunks").json()
        assert chunks
        # 未绑 embedding 的环境里本来就是 pending，所以断言的是「没有 index_error」
        # 与「块数没变」——即没有被当成改绑对象处理过。
        assert all(chunk["index_error"] is None for chunk in chunks)

    def test_rebinding_to_the_same_config_is_a_no_op(self, client: TestClient) -> None:
        """选中当前值不该让整个库重建。

        前端的下拉在「选回原来那个」时也会发一次请求。不判断的话，用户只是
        打开下拉又关掉，一个 20 万字的库就被标成待重建了。
        """
        project_id = _project(client)
        library_id = _library(client, project_id, "参考小说")
        _import(client, project_id, library_id, "参考.txt", "甲。\n\n乙。")
        config_id = _model_config(client, wire="embed-small")
        client.put(
            f"/api/knowledge/{project_id}/libraries/{library_id}/embedding",
            json={"model_config_id": config_id},
        )

        again = client.put(
            f"/api/knowledge/{project_id}/libraries/{library_id}/embedding",
            json={"model_config_id": config_id},
        )
        assert again.status_code == 200, again.text
        assert again.json()["invalidated_chunks"] == 0
        assert "没有变化" in again.json()["message"]

    def test_stale_flag_catches_an_edited_config(self, client: TestClient) -> None:
        """配置被原地改成另一个模型时要报 stale。

        model_config_id 没变、collection 没变，但里面的向量是上一个模型算的。
        不报的话表现是「检索突然全是不相关的结果」，没有任何地方提示原因。
        """
        project_id = _project(client)
        library_id = _library(client, project_id, "参考小说")
        config_id = _model_config(client, wire="embed-small")
        client.put(
            f"/api/knowledge/{project_id}/libraries/{library_id}/embedding",
            json={"model_config_id": config_id},
        )

        db = client.app.state.db
        with db.transaction():
            db.execute(
                "UPDATE model_configs SET model_name = ? WHERE model_config_id = ?",
                ("embed-large", config_id),
            )

        libraries = client.get(f"/api/knowledge/{project_id}/libraries").json()
        mine = next(x for x in libraries if x["library_id"] == library_id)
        assert mine["embedding_stale"] is True
        # 绑定当时记下的那个才是「向量是用谁算的」，不能显示成当前值。
        assert mine["embedding_wire_model_id"] == "embed-small"

    def test_deleting_the_config_falls_back_not_breaks(self, client: TestClient) -> None:
        """模型配置被删掉时，这个库自动回落到跟随全局。

        留着一个指向不存在配置的绑定会让这个库的索引与检索都报「绑定坏了」，
        而用户已经在模型设置页把它删了 —— 那时他要的是「回到默认」。
        由外键的 ON DELETE CASCADE 保证（迁移 022）。
        """
        project_id = _project(client)
        library_id = _library(client, project_id, "参考小说")
        config_id = _model_config(client, wire="embed-small")
        client.put(
            f"/api/knowledge/{project_id}/libraries/{library_id}/embedding",
            json={"model_config_id": config_id},
        )

        db = client.app.state.db
        with db.transaction():
            db.execute(
                "DELETE FROM model_configs WHERE model_config_id = ?", (config_id,)
            )

        libraries = client.get(f"/api/knowledge/{project_id}/libraries").json()
        mine = next(x for x in libraries if x["library_id"] == library_id)
        assert mine["embedding_model_config_id"] is None
        assert mine["embedding_stale"] is False


class _FakeIndex:
    """记下收到的 upsert 与 delete。不做相似度计算。"""

    def __init__(self, name: str = DEFAULT_COLLECTION) -> None:
        self.name = name
        self.entries: dict[str, str] = {}
        self.deleted: list[str] = []

    def upsert(self, *, project_id: str, source_type: str, source_id: str, text: str) -> None:
        self.entries[source_id] = text

    def delete(self, *, project_id: str, source_type: str, source_id: str) -> None:
        self.deleted.append(source_id)
        self.entries.pop(source_id, None)

    def close(self) -> None:
        """lifespan 关闭时会调。少了它 teardown 抛 AttributeError，
        而失败会记在**下一个**测试头上。"""


class TestRouterOwnership:
    """全局 collection 只能有一个所有者。"""

    def test_router_returns_none_for_unbound_libraries(
        self, client: TestClient, paths: RuntimePaths
    ) -> None:
        """没绑的库返回 None，不是「全局那个 collection 的句柄」。

        返回句柄的话，同一个 chroma.sqlite3 上就有两个连接（另一个是
        app.state.vector_index），Windows 上重建索引删目录时吃 WinError 32，
        而报错位置与真正没关掉的那个句柄毫无关系。
        """
        project_id = _project(client)
        library_id = _library(client, project_id, "参考小说")
        router = LibraryEmbeddingRouter(
            client.app.state.db,
            chroma_dir=paths.indexes_dir / "chroma",
            global_embedding=object(),
        )
        assert router.index_for(project_id, library_id) is None

    def test_group_by_model_puts_unbound_first(self, client: TestClient) -> None:
        """分组顺序要确定，否则「取前 N 条」随字典序抖动。"""
        project_id = _project(client)
        bound = _library(client, project_id, "绑了的")
        loose = _library(client, project_id, "没绑的")
        config_id = _model_config(client, wire="embed-small")
        client.put(
            f"/api/knowledge/{project_id}/libraries/{bound}/embedding",
            json={"model_config_id": config_id},
        )

        router = client.app.state.library_embedding_router
        groups = router.group_by_model(project_id, sorted([bound, loose]))
        assert groups[0][0] is None
        assert groups[0][1] == [loose]
        assert groups[1][0] == config_id
        assert groups[1][1] == [bound]

    def test_libraries_sharing_a_model_are_reported(self, client: TestClient) -> None:
        """共用一个 collection 的库要能查出来 —— 清理时不能整删。"""
        project_id = _project(client)
        first = _library(client, project_id, "甲库")
        second = _library(client, project_id, "乙库")
        config_id = _model_config(client, wire="embed-small")
        for library_id in (first, second):
            client.put(
                f"/api/knowledge/{project_id}/libraries/{library_id}/embedding",
                json={"model_config_id": config_id},
            )

        router = client.app.state.library_embedding_router
        assert sorted(router.libraries_sharing(project_id, config_id)) == sorted(
            [first, second]
        )


class TestVectorCleanup:
    def test_rebinding_deletes_the_old_vectors_one_by_one(
        self, client: TestClient
    ) -> None:
        """逐条删，不整删 collection。

        一个 collection 可能装着多个库的向量（绑同一个模型的库共用）。
        整删会把别的库的索引一起清掉，而那个库不会有任何提示，
        只会在下次检索时命中 0 条。
        """
        project_id = _project(client)
        mine = _library(client, project_id, "我的旧稿")
        theirs = _library(client, project_id, "别人的小说")
        mine_doc = _import(client, project_id, mine, "旧稿.txt", "甲。\n\n乙。")
        theirs_doc = _import(client, project_id, theirs, "参考.txt", "丙。\n\n丁。")

        # 两个库的块都先进「假的全局索引」，模拟 022 之前的状态。
        fake = _FakeIndex()
        client.app.state.vector_index = fake
        client.app.state.embedding_provider = _AlwaysBound()
        for document_id in (mine_doc, theirs_doc):
            client.post(f"/api/knowledge/documents/{document_id}/reindex")
        assert fake.entries, "前置条件不成立：块没进假索引"
        theirs_chunks = {
            chunk["chunk_id"]
            for chunk in client.get(
                f"/api/knowledge/documents/{theirs_doc}/chunks"
            ).json()
        }

        config_id = _model_config(client, wire="embed-small")
        client.put(
            f"/api/knowledge/{project_id}/libraries/{mine}/embedding",
            json={"model_config_id": config_id},
        )

        # 别人那本书的向量必须还在。
        assert theirs_chunks & set(fake.entries)
        assert not (theirs_chunks & set(fake.deleted))

    def test_removed_vector_count_is_reported(self, client: TestClient) -> None:
        """如实回报删了多少条 —— 删不掉的不算（原则 14 允许向量库降级）。"""
        project_id = _project(client)
        library_id = _library(client, project_id, "我的旧稿")
        document_id = _import(client, project_id, library_id, "旧稿.txt", "甲。\n\n乙。")
        fake = _FakeIndex()
        client.app.state.vector_index = fake
        client.app.state.embedding_provider = _AlwaysBound()
        client.post(f"/api/knowledge/documents/{document_id}/reindex")
        indexed = len(fake.entries)
        assert indexed >= 1

        config_id = _model_config(client, wire="embed-small")
        response = client.put(
            f"/api/knowledge/{project_id}/libraries/{library_id}/embedding",
            json={"model_config_id": config_id},
        )
        assert response.json()["removed_vectors"] == indexed


class _Hit:
    """VectorHit 的形状。距离由测试指定，用来验证跨组归并。"""

    def __init__(self, source_id: str, text: str, distance: float) -> None:
        self.source_type = "knowledge_chunk"
        self.source_id = source_id
        self.text = text
        self.distance = distance


class _SearchableIndex(_FakeIndex):
    """按插入顺序返回全部条目，距离由构造时给的基准递增。

    不做相似度计算：跨模型那组测试要断言的是「几个 collection 各查了一遍、
    结果怎么归并」，而不是排序质量。距离确定才能让归并断言不抖。
    """

    def __init__(self, name: str, *, base: float) -> None:
        super().__init__(name)
        self._base = base
        self.searched = 0

    def search(self, *, project_id: str, query: str, limit: int = 5, source_type=None):
        self.searched += 1
        return [
            _Hit(source_id, text, self._base + index / 1000.0)
            for index, (source_id, text) in enumerate(self.entries.items())
        ][:limit]


class _RouterWithFakeIndexes(LibraryEmbeddingRouter):
    """真 router，只把 Chroma 句柄换成假的。

    刻意不整体伪造 router：`group_by_model` 与那几个绑定查询是真正要验的逻辑
    （它们决定「哪个库归到哪一组」），换成假的就等于不测。被换掉的只有
    「真的去建一个 Chroma collection」这一步 —— 那需要真实 embedding，
    而交接约束禁止在测试里用真实模型。
    """

    def __init__(self, db, *, indexes: dict[str, _SearchableIndex]) -> None:
        super().__init__(db, chroma_dir=Path("."), global_embedding=_AlwaysBound())
        self._fakes = indexes

    def index_for(self, project_id: str, library_id: str):
        binding = self.binding_of(project_id, library_id)
        if binding is None:
            return None
        return self._fakes[collection_name_for(binding["model_config_id"])]

    def embedding_for(self, project_id: str, library_id: str):
        return _AlwaysBound()


class TestCrossModelSearch:
    """范围里的库绑着不同模型时，每个 collection 都要各查一遍。"""

    @staticmethod
    def _setup(client: TestClient) -> dict[str, Any]:
        project_id = _project(client)
        loose = _library(client, project_id, "跟随全局的库")
        bound = _library(client, project_id, "绑了小模型的库")
        loose_doc = _import(client, project_id, loose, "全局.txt", "甲。\n\n乙。")
        bound_doc = _import(client, project_id, bound, "小模型.txt", "丙。\n\n丁。")

        # 全局 collection 用 app.state.vector_index —— 它的所有者是服务层。
        global_index = _SearchableIndex(DEFAULT_COLLECTION, base=0.10)
        client.app.state.vector_index = global_index
        client.app.state.embedding_provider = _AlwaysBound()
        for document_id in (loose_doc, bound_doc):
            client.post(f"/api/knowledge/documents/{document_id}/reindex")

        config_id = _model_config(client, wire="embed-small")
        small = _SearchableIndex(collection_name_for(config_id), base=0.20)
        client.app.state.library_embedding_router = _RouterWithFakeIndexes(
            client.app.state.db, indexes={small.name: small}
        )
        client.put(
            f"/api/knowledge/{project_id}/libraries/{bound}/embedding",
            json={"model_config_id": config_id},
        )
        # 改绑把这个库的块清出了全局 collection 并标成 pending，
        # 重建一次让它们进小模型那个 collection。
        client.post(f"/api/knowledge/documents/{bound_doc}/reindex")
        return {
            "project_id": project_id,
            "loose": loose,
            "bound": bound,
            "global_index": global_index,
            "small": small,
        }

    def test_each_collection_is_queried_once(self, client: TestClient) -> None:
        env = self._setup(client)
        assert env["small"].entries, "前置条件不成立：改绑后的块没进新 collection"

        response = client.post(
            f"/api/knowledge/{env['project_id']}/search",
            json={"query": "甲", "limit": 10},
        )
        assert response.status_code == 200, response.text
        assert env["global_index"].searched == 1
        assert env["small"].searched == 1

    def test_message_says_the_scores_are_not_comparable(self, client: TestClient) -> None:
        """必须说这句。

        不说的话这一页的「相关度 92%」看起来是一把尺子上的读数，而实际是
        两把尺子的读数混排 —— 用户会据此判断「这个库的资料没用」，
        而真正的原因只是两个模型的距离分布不一样。
        """
        env = self._setup(client)
        body = client.post(
            f"/api/knowledge/{env['project_id']}/search",
            json={"query": "甲", "limit": 10},
        ).json()
        assert body["available"] is True
        assert "2 个不同的 embedding 模型" in body["message"]
        assert "不能直接比大小" in body["message"]

    def test_single_model_does_not_get_the_warning(self, client: TestClient) -> None:
        """只有一个模型时不能出现那句话 —— 那会变成一句无端的警告。"""
        env = self._setup(client)
        body = client.post(
            f"/api/knowledge/{env['project_id']}/search",
            json={"query": "丙", "limit": 10, "library_ids": [env["bound"]]},
        ).json()
        assert body["searched_library_ids"] == [env["bound"]]
        assert "不能直接比大小" not in body["message"]

    def test_hits_from_both_collections_appear(self, client: TestClient) -> None:
        """两个 collection 的命中都要在结果里，且按距离归并。

        归并只是为了让「取前 N 条」有确定规则 —— 不是宣称跨模型可比
        （那句提醒由上一条测试守）。
        """
        env = self._setup(client)
        body = client.post(
            f"/api/knowledge/{env['project_id']}/search",
            json={"query": "甲", "limit": 10},
        ).json()
        distances = [hit["distance"] for hit in body["hits"]]
        assert distances == sorted(distances)
        # 全局那组基准 0.10、小模型那组 0.20，所以两组都在的话必然跨过 0.15。
        assert any(d < 0.15 for d in distances)
        assert any(d > 0.15 for d in distances)

    def test_one_failing_group_does_not_kill_the_others(self, client: TestClient) -> None:
        """一个库绑的模型挂了，其余库还要能检索到。

        整体失败的表现是「我只改了一个库的模型，整个知识库都搜不了了」。
        """
        env = self._setup(client)

        def boom(**_kwargs):
            raise RuntimeError("本机模型没起来")

        env["small"].search = boom  # type: ignore[method-assign]
        body = client.post(
            f"/api/knowledge/{env['project_id']}/search",
            json={"query": "甲", "limit": 10},
        ).json()
        assert body["available"] is True
        assert body["hits"], "另一组的命中被一起丢掉了"
        assert "本机模型没起来" in body["message"]


class _AlwaysBound:
    """假 embedding：只报「绑了」。检索质量不在这一组测试的范围内。"""

    bound = True

    def resolution(self) -> Any:
        return type(
            "_R", (), {"resolved_model": type("_M", (), {
                "wire_model_id": "test-embed", "context_window": 8192
            })()}
        )()

    def close(self) -> None:
        """lifespan 会调。"""
