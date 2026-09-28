"""命名知识库与分域检索（迁移 021）。

规格依据：最高原则 14（向量库是可重建索引）、17（外部资料不自动进小说记忆）、
23.1（中文错误说明发生了什么与怎么做）、3.2（不静默降级）。

## 这个文件锁住的四件事

每一件都对应一个「不写测试就一定会退化」的行为：

1. **删库不删资料。** 一份 20 万字的参考小说，重新找文件、重新导入、重新等
   索引，代价远大于「左栏少一个分组」。所以删库把资料迁到「外部资料」。
2. **检索开关关掉时，要说出来是哪个库被排除了。** 否则「命中 0 条」看起来像
   资料没导进去，而真正的原因是一个用户自己关掉、但已经忘了的开关。
3. **显式指定库时不看开关。** 「只在这个库里搜」在库的开关关着时必须照搜，
   否则那个动作会静默返回空。
4. **懒补种要幂等，而且要把孤儿 category 补出来。** 016 允许用户传任意
   category 值，那些值在 021 之前没有对应的库行；不补的话那些资料在左栏里
   没有归属——看起来像丢了。

## 为什么用真实的 KnowledgeService 而不是桩

分域是**后过滤**：向量库返回一批命中，服务层按 chunk_id 反查它属于哪个库再
过滤（理由见 `KnowledgeService.search` 的文档）。桩掉服务层就等于桩掉被测逻辑。
这里桩的是**向量库与 embedding**——那两个才是外部依赖。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient

# `client` 依赖 `token` 与 `paths`，两者都是 test_knowledge_api 里的 fixture。
# 只导入 client 的话 pytest 找不到它的依赖（报 fixture 'token' not found）——
# fixture 的依赖不会随被依赖者一起导入。
from tests.test_knowledge_api import (  # noqa: F401  (fixtures)
    _project,
    _upload,
    client,
    paths,
    token,
)


# ============================================================================
# 桩：向量库与 embedding
# ============================================================================


@dataclass
class _Hit:
    source_type: str
    source_id: str
    text: str
    distance: float


class _FakeVectorIndex:
    """按插入顺序返回全部条目的假向量库。

    不做相似度计算：分域测试要断言的是「哪些条目被过滤掉了」，而不是排序。
    距离按插入顺序递增，让「取回来的顺序」是确定的——否则「过滤后不足 limit」
    这一组断言会随字典序抖动。
    """

    def __init__(self) -> None:
        self.entries: list[tuple[str, str, str, str]] = []
        self.last_limit: int | None = None

    def upsert(self, *, project_id: str, source_type: str, source_id: str, text: str) -> None:
        self.entries = [
            item for item in self.entries
            if not (item[0] == project_id and item[1] == source_type and item[2] == source_id)
        ]
        self.entries.append((project_id, source_type, source_id, text))

    def delete(self, *, project_id: str, source_type: str, source_id: str) -> None:
        self.entries = [
            item for item in self.entries
            if not (item[0] == project_id and item[1] == source_type and item[2] == source_id)
        ]

    def close(self) -> None:
        """app 关闭时会调它（`main.py` 的 lifespan）。少了这个方法，
        teardown 阶段抛 AttributeError，而失败会记在**下一个**测试头上。"""

    def search(
        self, *, project_id: str, query: str, limit: int = 5, source_type: str | None = None
    ) -> list[_Hit]:
        self.last_limit = limit
        hits: list[_Hit] = []
        for index, (owner, kind, source_id, text) in enumerate(self.entries):
            if owner != project_id:
                continue
            if source_type is not None and kind != source_type:
                continue
            hits.append(_Hit(kind, source_id, text, float(index) / 100.0))
        return hits[:limit]


class _FakeResolution:
    def __init__(self, wire: str) -> None:
        self.resolved_model = type(
            "_M", (), {"wire_model_id": wire, "context_window": 8192}
        )()


class _FakeEmbedding:
    bound = True

    def __init__(self, wire: str = "test-embed-small") -> None:
        self._wire = wire

    def resolution(self) -> _FakeResolution:
        return _FakeResolution(self._wire)

    def close(self) -> None:
        """同 `_FakeVectorIndex.close`：lifespan 关闭时会调。"""


@pytest.fixture
def bound_client(client: TestClient) -> TestClient:
    """把假向量库与假 embedding 装到 app.state 上。

    走 app.state 而不是直接 new 一个 KnowledgeService：端点自己从 app.state 取
    （`knowledge_router._service`），绕过它就测不到「端点是不是把参数传下去了」。
    """
    client.app.state.vector_index = _FakeVectorIndex()
    client.app.state.embedding_provider = _FakeEmbedding()
    return client


def _libraries(client: TestClient, project_id: str) -> list[dict[str, Any]]:
    response = client.get(f"/api/knowledge/{project_id}/libraries")
    assert response.status_code == 200, response.text
    return response.json()


def _create_library(client: TestClient, project_id: str, name: str, **kwargs: Any):
    body = {"name": name}
    body.update(kwargs)
    return client.post(f"/api/knowledge/{project_id}/libraries", json=body)


def _search(client: TestClient, project_id: str, query: str = "血月", **kwargs: Any):
    body = {"query": query}
    body.update(kwargs)
    response = client.post(f"/api/knowledge/{project_id}/search", json=body)
    assert response.status_code == 200, response.text
    return response.json()


# ============================================================================
# 懒补种
# ============================================================================


class TestSeeding:
    def test_builtin_libraries_appear_without_any_import(self, client: TestClient) -> None:
        """新项目就有五个内置库，顺序固定。

        为 0 时不显示会让左栏在导入第一份资料前是空的——用户看不出资料
        可以怎么归类。
        """
        project_id = _project(client)
        libraries = _libraries(client, project_id)
        assert [item["library_id"] for item in libraries] == [
            "novel", "character", "worldbuilding", "chapter", "external",
        ]
        assert all(item["is_builtin"] for item in libraries)
        assert all(item["retrieval_enabled"] for item in libraries)

    def test_seeding_twice_does_not_duplicate(self, client: TestClient) -> None:
        """补种幂等。用 INSERT OR IGNORE，重复调用不撞主键。"""
        project_id = _project(client)
        first = _libraries(client, project_id)
        second = _libraries(client, project_id)
        assert len(first) == len(second) == 5

    def test_orphan_category_becomes_a_library(self, client: TestClient) -> None:
        """016 允许任意 category 值。那些值要补成真实的库行。

        不补的话那份资料在左栏里没有归属，看起来像丢了。
        """
        project_id = _project(client)
        assert _upload(client, project_id, category="我自己的旧稿").status_code == 201

        libraries = _libraries(client, project_id)
        ids = [item["library_id"] for item in libraries]
        assert "我自己的旧稿" in ids
        orphan = next(item for item in libraries if item["library_id"] == "我自己的旧稿")
        # 名字用 key 本身：那是用户当初填进 category 的字符串。
        assert orphan["name"] == "我自己的旧稿"
        assert orphan["is_builtin"] is False
        assert orphan["document_count"] == 1

    def test_overview_and_libraries_agree_on_counts(self, client: TestClient) -> None:
        """两个接口报的资料数必须一致。

        不一致时用户会看到「左栏说 3 份、列表里只有 2 份」，
        而两边读的其实是同一张表。
        """
        project_id = _project(client)
        _upload(client, project_id, filename="a.txt", category="novel")
        _upload(client, project_id, filename="b.txt", content=b"another", category="novel")

        body = client.get(f"/api/knowledge/{project_id}").json()
        novel_category = next(
            item for item in body["categories"] if item["category"] == "novel"
        )
        novel_library = next(
            item for item in body["libraries"] if item["library_id"] == "novel"
        )
        assert novel_category["document_count"] == novel_library["document_count"] == 2

    def test_missing_project_gives_empty_list_not_500(self, client: TestClient) -> None:
        """项目不存在时返回空列表，不是 500。

        前端刚删掉项目、页面还没刷新时走的就是这条路。
        """
        response = client.get("/api/knowledge/does-not-exist/libraries")
        assert response.status_code == 200, response.text
        assert response.json() == []


# ============================================================================
# 增删改
# ============================================================================


class TestCrud:
    def test_create_returns_the_new_library(self, client: TestClient) -> None:
        project_id = _project(client)
        response = _create_library(
            client, project_id, "别人的小说", description="只作文风参考"
        )
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["name"] == "别人的小说"
        assert body["description"] == "只作文风参考"
        assert body["is_builtin"] is False
        # library_id 不是名字：用名字当 id 的话改名就会断开文档关联。
        assert body["library_id"] != "别人的小说"

    def test_duplicate_name_is_rejected_in_chinese(self, client: TestClient) -> None:
        """重名的库在左栏里分不出来，所以不许重名，且要说清怎么办。"""
        project_id = _project(client)
        assert _create_library(client, project_id, "参考集").status_code == 201
        response = _create_library(client, project_id, "参考集")
        assert response.status_code == 400
        message = response.json()["detail"]["message"]
        assert "参考集" in message and "换一个名字" in message

    def test_name_colliding_with_a_builtin_label_is_rejected(self, client: TestClient) -> None:
        """内置库的显示名也算已占用。它们同样出现在左栏里。"""
        project_id = _project(client)
        response = _create_library(client, project_id, "外部资料")
        assert response.status_code == 400

    def test_create_on_missing_project_is_rejected(self, client: TestClient) -> None:
        """建库要拒绝不存在的项目——那与「读取时返回空态」是两件事。"""
        response = _create_library(client, "does-not-exist", "任意")
        assert response.status_code == 400
        assert "找不到这个项目" in response.json()["detail"]["message"]

    def test_rename_keeps_documents_attached(self, client: TestClient) -> None:
        """改名不影响文档关联——关联走 library_id，不走名字。"""
        project_id = _project(client)
        created = _create_library(client, project_id, "旧名").json()
        library_id = created["library_id"]
        assert _upload(client, project_id, category=library_id).status_code == 201

        response = client.patch(
            f"/api/knowledge/{project_id}/libraries/{library_id}",
            json={"name": "新名"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["name"] == "新名"
        assert response.json()["document_count"] == 1

    def test_renaming_a_builtin_shows_up_in_categories_too(self, client: TestClient) -> None:
        """内置库能改名，而且两处显示要一致。

        `categories` 与 `libraries` 各读一份死值的话，左栏显示旧名、
        库列表显示新名。
        """
        project_id = _project(client)
        response = client.patch(
            f"/api/knowledge/{project_id}/libraries/external",
            json={"name": "网上找的"},
        )
        assert response.status_code == 200, response.text

        body = client.get(f"/api/knowledge/{project_id}").json()
        external = next(item for item in body["categories"] if item["category"] == "external")
        assert external["label"] == "网上找的"

    def test_patch_with_one_field_does_not_wipe_the_others(self, client: TestClient) -> None:
        """只传 retrieval_enabled 时，name 与 description 必须保持不变。

        用 None 当「清空」的话，左栏点一下开关就会把说明抹掉。
        """
        project_id = _project(client)
        created = _create_library(
            client, project_id, "文风样本", description="别混进检索"
        ).json()
        library_id = created["library_id"]

        response = client.patch(
            f"/api/knowledge/{project_id}/libraries/{library_id}",
            json={"retrieval_enabled": False},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["retrieval_enabled"] is False
        assert body["name"] == "文风样本"
        assert body["description"] == "别混进检索"

    def test_builtin_library_cannot_be_deleted(self, client: TestClient) -> None:
        """内置库不能删：没有归属的资料需要一个落脚处。要给出替代动作。"""
        project_id = _project(client)
        response = client.delete(f"/api/knowledge/{project_id}/libraries/external")
        assert response.status_code == 400
        message = response.json()["detail"]["message"]
        assert "不能删除" in message
        # 只说不行是不够的，要说能做什么（规格 23.1）。
        assert "改名" in message and "检索开关" in message

    def test_deleting_a_library_moves_its_documents_instead_of_deleting_them(
        self, client: TestClient
    ) -> None:
        """删库不删资料。这是本文件最重要的一条。

        一份 20 万字的参考小说，用户重新找文件、重新导入、重新等索引建完，
        代价远大于「左栏少一个分组」。
        """
        project_id = _project(client)
        created = _create_library(client, project_id, "临时分组").json()
        library_id = created["library_id"]
        imported = _upload(client, project_id, category=library_id).json()
        document_id = imported["document"]["document_id"]

        response = client.delete(f"/api/knowledge/{project_id}/libraries/{library_id}")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["moved_documents"] == 1
        assert "没有被删掉" in body["message"]

        # 资料还在，且落到了「外部资料」。
        overview = client.get(f"/api/knowledge/{project_id}").json()
        surviving = [item for item in overview["documents"] if item["document_id"] == document_id]
        assert len(surviving) == 1
        assert surviving[0]["category"] == "external"
        # 库自己没了。
        assert all(item["library_id"] != library_id for item in overview["libraries"])

    def test_deleting_an_empty_library_says_it_was_empty(self, client: TestClient) -> None:
        """空库删掉时不要说「已移动 0 份资料」——那句话让人以为丢了东西。"""
        project_id = _project(client)
        created = _create_library(client, project_id, "空的").json()
        response = client.delete(
            f"/api/knowledge/{project_id}/libraries/{created['library_id']}"
        )
        assert response.status_code == 200, response.text
        assert response.json()["moved_documents"] == 0
        assert "没有资料" in response.json()["message"]

    def test_deleting_a_missing_library_is_a_chinese_400(self, client: TestClient) -> None:
        project_id = _project(client)
        response = client.delete(f"/api/knowledge/{project_id}/libraries/nope")
        assert response.status_code == 400
        assert "找不到这个知识库" in response.json()["detail"]["message"]


# ============================================================================
# 分域检索
# ============================================================================


class TestScopedSearch:
    def test_search_hit_opens_the_correct_original(self, bound_client: TestClient) -> None:
        """命中可追溯到真实标题、库名和原文，不用内部编号代替资料名称。"""
        project_id = _project(bound_client)
        original = "> 来源：https://example.com/moon\n\n血月下的渡口只接渡一人。"
        document = _upload(bound_client, project_id, filename="渡口.md", category="novel", content=original.encode()).json()["document"]
        hit = _search(bound_client, project_id)["hits"][0]
        assert hit["document_id"] == document["document_id"]
        assert hit["title"] == "渡口.md"
        assert hit["library_name"] == "小说资料"
        assert isinstance(hit["chunk_seq"], int)
        assert hit["source_url"] == "https://example.com/moon"
        opened = bound_client.get(f"/api/knowledge/{project_id}/documents/{hit['document_id']}/content")
        assert opened.status_code == 200
        assert hit["snippet"] in opened.json()["text"]

    def test_search_reports_which_libraries_it_covered(self, bound_client: TestClient) -> None:
        """检索要如实回报范围。

        用户看到「命中 0 条」时，第一件要排除的事是「是不是我把库的开关关了」。
        不给范围的话这件事看不出来。
        """
        project_id = _project(bound_client)
        _upload(bound_client, project_id, category="novel")

        body = _search(bound_client, project_id)
        assert body["available"] is True
        assert set(body["searched_library_ids"]) == {
            "novel", "character", "worldbuilding", "chapter", "external",
        }

    def test_disabled_library_is_excluded_and_named(self, bound_client: TestClient) -> None:
        """关掉检索开关的库不出现在结果里，而且要说出它的名字。"""
        project_id = _project(bound_client)
        created = _create_library(bound_client, project_id, "别人的小说").json()
        library_id = created["library_id"]
        _upload(bound_client, project_id, filename="别人的.txt", category=library_id)
        _upload(
            bound_client, project_id, filename="我的.txt",
            content="我的旧稿，血月当空。".encode(), category="novel",
        )
        bound_client.patch(
            f"/api/knowledge/{project_id}/libraries/{library_id}",
            json={"retrieval_enabled": False},
        )

        body = _search(bound_client, project_id)
        assert library_id not in body["searched_library_ids"]
        assert "别人的小说" in body["excluded_library_names"]
        assert "别人的小说" in body["message"]
        # 那个库的块一条都不该回来。
        hit_ids = {hit["source_id"] for hit in body["hits"]}
        chunks = bound_client.get(
            f"/api/knowledge/documents/"
            f"{_document_id(bound_client, project_id, '别人的.txt')}/chunks"
        ).json()
        assert hit_ids.isdisjoint({item["chunk_id"] for item in chunks})

    def test_empty_library_with_switch_off_is_not_named(self, bound_client: TestClient) -> None:
        """关着开关但里面没资料的库不用报出来。

        报了只是噪音：那个库本来也检索不到任何东西，用户看到一串名字反而
        以为自己漏了什么。
        """
        project_id = _project(bound_client)
        bound_client.patch(
            f"/api/knowledge/{project_id}/libraries/novel",
            json={"retrieval_enabled": False},
        )
        _upload(bound_client, project_id, category="external")

        body = _search(bound_client, project_id)
        assert body["excluded_library_names"] == []

    def test_explicit_library_ids_ignore_the_switch(self, bound_client: TestClient) -> None:
        """显式指定库时不看开关。

        「只在这个库里搜」在库的开关关着时必须照搜，否则那个动作会静默返回空。
        """
        project_id = _project(bound_client)
        created = _create_library(bound_client, project_id, "关着的库").json()
        library_id = created["library_id"]
        _upload(bound_client, project_id, category=library_id)
        bound_client.patch(
            f"/api/knowledge/{project_id}/libraries/{library_id}",
            json={"retrieval_enabled": False},
        )

        body = _search(bound_client, project_id, library_ids=[library_id])
        assert body["searched_library_ids"] == [library_id]
        assert body["hits"], "显式指定的库必须照搜，不能被开关挡住"

    def test_explicit_scope_narrows_to_one_library(self, bound_client: TestClient) -> None:
        """指定一个库时，别的库的块不能漏进来。"""
        project_id = _project(bound_client)
        _upload(bound_client, project_id, filename="甲.txt", category="novel")
        _upload(
            bound_client, project_id, filename="乙.txt",
            content="乙文明的档案。".encode(), category="worldbuilding",
        )

        body = _search(bound_client, project_id, library_ids=["novel"])
        novel_chunks = {
            item["chunk_id"]
            for item in bound_client.get(
                f"/api/knowledge/documents/"
                f"{_document_id(bound_client, project_id, '甲.txt')}/chunks"
            ).json()
        }
        assert body["hits"]
        assert {hit["source_id"] for hit in body["hits"]} <= novel_chunks

    def test_unknown_library_id_is_ignored_not_an_error(self, bound_client: TestClient) -> None:
        """前端拿着一个刚被删掉的库在查时，照常检索剩下的。

        报错不如照搜：那个库已经不在了，而用户要的是结果。
        """
        project_id = _project(bound_client)
        _upload(bound_client, project_id, category="novel")
        body = _search(bound_client, project_id, library_ids=["novel", "已经删了的库"])
        assert body["searched_library_ids"] == ["novel"]
        assert body["hits"]

    def test_all_switches_off_says_so_instead_of_returning_empty(
        self, bound_client: TestClient
    ) -> None:
        """全关时要说「没有任何库参与检索」，不是回一个空列表。

        空列表与「检索到 0 条」长得一样，用户会以为资料没导进去
        （规格 3.2：不静默降级）。
        """
        project_id = _project(bound_client)
        _upload(bound_client, project_id, category="external")
        for library_id in ("novel", "character", "worldbuilding", "chapter", "external"):
            bound_client.patch(
                f"/api/knowledge/{project_id}/libraries/{library_id}",
                json={"retrieval_enabled": False},
            )

        body = _search(bound_client, project_id)
        assert body["available"] is True
        assert body["hits"] == []
        assert body["searched_library_ids"] == []
        assert "没有任何知识库参与检索" in body["message"]
        assert "外部资料" in body["message"]

    def test_project_content_is_excluded_by_default(self, bound_client: TestClient) -> None:
        """章节与设定的命中默认不返回。

        这个端点是知识库那一页的检索测试。混进章节命中会让「我的资料到底有没有
        进索引」这个问题答不出来。
        """
        project_id = _project(bound_client)
        _upload(bound_client, project_id, category="novel")
        # 直接往向量库塞一条章节条目，模拟提交后闭环写进去的那种。
        bound_client.app.state.vector_index.upsert(
            project_id=project_id, source_type="chapter",
            source_id="ch-1", text="第一章正文，血月当空。",
        )

        body = _search(bound_client, project_id)
        assert all(hit["source_type"] == "knowledge_chunk" for hit in body["hits"])

        opened = _search(bound_client, project_id, include_project_content=True)
        assert any(hit["source_type"] == "chapter" for hit in opened["hits"])

    def test_orphan_vector_without_a_chunk_row_is_dropped(
        self, bound_client: TestClient
    ) -> None:
        """向量还在但块记录没了时，那一条不返回。

        删除资料时向量删失败是允许的降级（原则 14），但命中一条查不到出处的
        结果比少一条差——用户点进去什么都没有。
        """
        project_id = _project(bound_client)
        _upload(bound_client, project_id, category="novel")
        bound_client.app.state.vector_index.upsert(
            project_id=project_id, source_type="knowledge_chunk",
            source_id="早就删了的块", text="血月当空的孤儿向量。",
        )

        body = _search(bound_client, project_id)
        assert all(hit["source_id"] != "早就删了的块" for hit in body["hits"])

    def test_overfetches_so_filtering_does_not_starve_the_limit(
        self, bound_client: TestClient
    ) -> None:
        """后过滤会丢掉一部分命中，所以要向向量库多取几条。

        取正好 limit 条的话，只要前几条都不在范围内，结果就会比实际可用的少——
        而用户无从知道。
        """
        project_id = _project(bound_client)
        _upload(bound_client, project_id, category="novel")
        _search(bound_client, project_id, limit=5)
        assert bound_client.app.state.vector_index.last_limit is not None
        assert bound_client.app.state.vector_index.last_limit > 5

    def test_unbound_embedding_still_reports_why(self, client: TestClient) -> None:
        """未绑定 embedding 时不返回空列表，而是说原因。

        分域功能不能改掉这条既有行为：空列表会让用户以为资料没导进去。
        """
        project_id = _project(client)
        body = _search(client, project_id)
        assert body["available"] is False
        assert "记忆系统" in (body["unavailable_reason"] or "")


def _document_id(client: TestClient, project_id: str, title: str) -> str:
    """按标题找 document_id。测试里比记住返回值更好读。"""
    overview = client.get(f"/api/knowledge/{project_id}").json()
    for item in overview["documents"]:
        if item["title"] == title:
            return str(item["document_id"])
    raise AssertionError(f"找不到标题为「{title}」的资料")
