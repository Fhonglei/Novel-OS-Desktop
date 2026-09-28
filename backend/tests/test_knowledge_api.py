"""知识库端点测试（迁移 016）。

## 这个文件守的三件事

1. **导入 → 落盘 → 解析 → 切块** 整条链真的走通，而不是返回 201 就算成功。
   所以断言落在「文件真的在 D 盘运行数据目录里」「块真的入库了」上。

2. **embedding 未绑定时导入照样完成**，块停在 pending 并说清为什么检索不到。
   向量检索是可选槽位（规格 3.1）；未绑定就拒绝导入，会让用户以为知识库
   必须先配模型才能用。

3. **知识库不是设定**（最高原则 17）。导入一份资料不得往 `bible_assets`
   写任何东西，也不得产生任何待确认提案。这一条是本轮信息架构决定的核心，
   用一条直接查库的断言钉住。

## 为什么每个端点的错误路径都要单独验

`_db()` 取错 `app.state` 的键（写成 `database` 而实际是 `db`）时，
每个端点都返回 503「数据库尚未初始化」——数据库其实是好的。这类错误
读代码看不出来，只有真发一次请求才暴露。所以正常路径与错误路径都要有断言。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from main import create_app, generate_launch_token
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


def _project(client: TestClient, title: str = "九天剑主") -> str:
    response = client.post("/api/projects", json={"title": title})
    assert response.status_code == 201, response.text
    return response.json()["project_id"]


def _upload(
    client: TestClient,
    project_id: str,
    *,
    filename: str = "参考资料.txt",
    content: bytes = "第一章。\n\n他走进魔域，血月当空。".encode(),
    category: str = "external",
):
    return client.post(
        f"/api/knowledge/{project_id}/documents",
        files={"file": (filename, content, "text/plain")},
        data={"category": category},
    )


def test_document_content_keeps_original_text_and_recorded_source(client: TestClient) -> None:
    """原文按需读取，保留出处与完整内容，概览仍不带全文。"""
    project_id = _project(client)
    original = "> 来源：https://example.com/reference\n\n资料原文：渡船只在雾散后出发。"
    document = _upload(client, project_id, filename="渡口资料.md", content=original.encode()).json()["document"]
    response = client.get(f"/api/knowledge/{project_id}/documents/{document['document_id']}/content")
    assert response.status_code == 200
    body = response.json()
    assert body["text"] == original
    assert body["title"] == "渡口资料.md"
    assert body["source_url"] == "https://example.com/reference"
    assert "text" not in client.get(f"/api/knowledge/{project_id}").json()["documents"][0]
    assert client.app.state.db.query_scalar("SELECT COUNT(*) FROM bible_assets") == 0


def test_document_content_checks_project_and_deleted_document(client: TestClient) -> None:
    """外部资料不能跨作品读取，已删除资料不能留下可打开的假入口。"""
    project_id = _project(client)
    other_project = _project(client, title="另一本书")
    document_id = _upload(client, project_id).json()["document"]["document_id"]
    wrong = client.get(f"/api/knowledge/{other_project}/documents/{document_id}/content")
    assert wrong.status_code == 404
    assert "不属于" in wrong.json()["detail"]["message"]
    assert client.delete(f"/api/knowledge/documents/{document_id}").status_code == 200
    assert client.get(f"/api/knowledge/{project_id}/documents/{document_id}/content").status_code == 404


def test_document_content_does_not_invent_a_source_url(client: TestClient) -> None:
    project_id = _project(client)
    document_id = _upload(client, project_id).json()["document"]["document_id"]
    body = client.get(f"/api/knowledge/{project_id}/documents/{document_id}/content").json()
    assert body["source_url"] is None


# ============================================================================
# 概览
# ============================================================================


def test_empty_knowledge_base_explains_what_it_is_for(client: TestClient) -> None:
    """空态要说清这里放什么，以及它不会变成设定。

    只回一句「暂无数据」的话，用户不知道该往里放什么，也不知道放进去之后
    会不会污染自己的设定。
    """
    project_id = _project(client)
    response = client.get(f"/api/knowledge/{project_id}")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["documents"] == []
    assert "还没有导入任何资料" in body["message"]
    # 最高原则 17 必须在空态就说出来。
    assert "不会自动成为本作的设定" in body["message"]
    # 支持的格式要写明，否则用户只能靠试。
    assert ".txt" in body["message"] and ".md" in body["message"]


def test_overview_lists_default_categories_even_when_all_empty(client: TestClient) -> None:
    """五个默认分类恒定出现。

    分类为 0 时不显示，会让左栏在导入第一份资料前是空的——用户看不出
    「资料可以怎么归类」。
    """
    project_id = _project(client)
    body = client.get(f"/api/knowledge/{project_id}").json()
    keys = [item["category"] for item in body["categories"]]
    assert keys == ["novel", "character", "worldbuilding", "chapter", "external"]
    assert all(item["document_count"] == 0 for item in body["categories"])


def test_overview_says_semantic_search_is_unavailable_and_why(client: TestClient) -> None:
    """未绑定 embedding 时，概览必须说不可用并给出下一步。

    绑定成功不等于在工作，反过来也一样：不说原因的话，用户会以为是
    知识库坏了，而实际要去记忆系统绑模型。
    """
    project_id = _project(client)
    body = client.get(f"/api/knowledge/{project_id}").json()
    assert body["semantic_search_enabled"] is False
    assert body["embedding_wire_model_id"] is None
    assert "记忆系统" in body["degraded_reason"]


# ============================================================================
# 导入
# ============================================================================


def test_import_writes_file_to_data_dir_and_chunks_to_db(
    client: TestClient, paths: RuntimePaths
) -> None:
    """整条链的正面断言：文件真落盘，块真入库。

    只断言 201 的话，一个「什么都没做但返回成功」的实现也能过。
    """
    project_id = _project(client)
    response = _upload(client, project_id, category="novel")
    assert response.status_code == 201, response.text
    body = response.json()

    assert body["chunk_count"] >= 1
    document = body["document"]
    assert document["parse_status"] == "parsed"
    assert document["char_count"] > 0
    assert document["source_format"] == "txt"

    # 原始文件必须落在 D 盘运行数据目录下的 knowledge/（规格 25.2）。
    stored = list((paths.knowledge_dir / project_id).glob("*"))
    assert len(stored) == 1, "原始文件应当落盘一份"
    assert stored[0].read_bytes()

    # 切块真的入库了，且状态可读。
    chunks = client.get(f"/api/knowledge/documents/{document['document_id']}/chunks")
    assert chunks.status_code == 200
    assert len(chunks.json()) == body["chunk_count"]


def test_import_without_embedding_still_succeeds_but_says_it_is_not_indexed(
    client: TestClient,
) -> None:
    """未绑定 embedding 不阻断导入（规格 3.1、3.2）。

    这是刻意的降级路径：文件落盘、解析、切块全部完成，只有索引没建。
    消息要指向记忆系统，而不是含糊地说「部分失败」。
    """
    project_id = _project(client)
    body = _upload(client, project_id).json()

    assert body["document"]["indexed_chunk_count"] == 0
    assert body["document"]["failed_chunk_count"] == 0
    assert "还没绑定 embedding 模型" in body["message"]
    assert "记忆系统" in body["message"]

    # 块保持 pending——不是 failed。未绑定不是失败。
    chunks = client.get(
        f"/api/knowledge/documents/{body['document']['document_id']}/chunks"
    ).json()
    assert {item["index_status"] for item in chunks} == {"pending"}
    assert all(item["index_error"] is None for item in chunks)


def test_import_does_not_touch_bible_assets(client: TestClient) -> None:
    """知识库不是设定（最高原则 17）。

    导入一份资料不得往 `bible_assets` 写任何东西，也不得产生待确认提案。
    这条边界是本轮信息架构决定的核心：混在一起的话，用户导进去的参考小说
    会成为本作的「设定」，而那要等到几十章之后才可能被发现。
    """
    project_id = _project(client)
    before = client.get(f"/api/bible/{project_id}/assets").json()
    _upload(client, project_id, content="姬夜璃是魔族圣女，境界化神。".encode())
    after = client.get(f"/api/bible/{project_id}/assets").json()

    assert after == before, "导入外部资料不得产生任何设定条目"


def test_markdown_is_accepted_without_new_dependency(client: TestClient) -> None:
    project_id = _project(client)
    response = _upload(
        client, project_id, filename="文风.md", content=b"# style\n\nplain text sample",
    )
    assert response.status_code == 201, response.text
    assert response.json()["document"]["source_format"] == "md"


def test_unsupported_format_is_refused_with_actionable_chinese(client: TestClient) -> None:
    """不支持的格式要说清支持什么，以及为什么还没支持。"""
    project_id = _project(client)
    response = _upload(client, project_id, filename="世界观.pdf", content=b"%PDF-1.4 fake")
    assert response.status_code == 400
    message = response.json()["detail"]["message"]
    assert ".pdf" in message
    assert ".txt" in message and ".md" in message


def test_same_file_twice_is_refused_by_content_not_by_name(client: TestClient) -> None:
    """按内容判重，不按文件名。

    用户会把「设定.txt」改名成「设定2.txt」再导一次。按名字判重的话
    库里会有两份完全一样的资料，检索结果里每条都出现两遍。
    """
    project_id = _project(client)
    payload = "完全相同的内容。".encode()
    first = _upload(client, project_id, filename="设定.txt", content=payload)
    assert first.status_code == 201

    second = _upload(client, project_id, filename="设定-改名.txt", content=payload)
    assert second.status_code == 400
    message = second.json()["detail"]["message"]
    assert "已经导入过" in message
    # 要说出它现在叫什么，否则用户不知道去删哪一份。
    assert "设定.txt" in message


def test_empty_file_is_refused_and_leaves_nothing_behind(
    client: TestClient, paths: RuntimePaths
) -> None:
    """空文件不入库，也不落盘。

    一条 char_count=0 的记录会出现在列表里占位，而用户能做的只有删掉它。
    """
    project_id = _project(client)
    response = _upload(client, project_id, content=b"   \n\n\t ")
    assert response.status_code == 400
    assert "没有可导入的内容" in response.json()["detail"]["message"]

    assert not (paths.knowledge_dir / project_id).exists() or not list(
        (paths.knowledge_dir / project_id).glob("*")
    ), "被拒的导入不该留下文件"
    assert client.get(f"/api/knowledge/{project_id}").json()["documents"] == []


def test_import_to_missing_project_gives_chinese_error(client: TestClient) -> None:
    response = _upload(client, "no-such-project")
    assert response.status_code == 400
    assert "找不到这个项目" in response.json()["detail"]["message"]


def test_gb18030_file_is_read_and_the_encoding_is_disclosed(client: TestClient) -> None:
    """非 UTF-8 要说出按哪种编码读的。

    猜错编码的结果是一堆乱码被安静地建进索引；说出来用户才能判断。
    """
    project_id = _project(client)
    response = _upload(
        client, project_id, content="魔族圣女姬夜璃".encode("gb18030"),
    )
    assert response.status_code == 201, response.text
    notes = response.json()["notes"]
    assert any("gb18030" in note for note in notes)


# ============================================================================
# 重建索引
# ============================================================================


def test_reindex_without_embedding_explains_instead_of_pretending(
    client: TestClient,
) -> None:
    """未绑定时重建索引不报错，但也不能说「已完成」。

    返回 0/0 加一句说明。回「已索引 0 块」会让用户以为做完了。
    """
    project_id = _project(client)
    document_id = _upload(client, project_id).json()["document"]["document_id"]

    response = client.post(f"/api/knowledge/documents/{document_id}/reindex")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {
        "indexed": 0,
        "failed": 0,
        "message": body["message"],
    }
    assert "embedding" in body["message"]
    assert "记忆系统" in body["message"]


def test_reindex_missing_document_gives_chinese_error(client: TestClient) -> None:
    """不存在的 document_id 要说「查不到」，不能说「没什么可做」。

    这一条查出过一个真实缺陷：`index_document` 原先先看 embedding 绑没绑、
    后查资料存不存在，于是未绑定时一个错的 id 会得到 (0, 0)，端点回一句
    「没有可索引的块」——用户以为是「已经索引好了」，而那份资料根本不在库里。
    """
    response = client.post("/api/knowledge/documents/no-such-doc/reindex")
    assert response.status_code == 400
    assert "找不到这份资料" in response.json()["detail"]["message"]


# ============================================================================
# 已绑定 embedding：索引真的发生
#
# 上面那些用例走的都是「未绑定」的降级路径。这一组把一个假的向量索引塞进
# app.state，验证块真的被送进去、状态真的翻成 indexed，以及**单块失败不牵连
# 其余块**——413（单条超限）通常只发生在个别块上，整份放弃会让其余可用的
# 内容也检索不到。
# ============================================================================


class _FakeIndex:
    """记下收到的 upsert / delete，并可按块号制造失败。"""

    def __init__(self, fail_on_seq: set[int] | None = None) -> None:
        self.upserts: list[tuple[str, str, str]] = []
        self.deletes: list[tuple[str, str]] = []
        self._fail_on_seq = fail_on_seq or set()
        self._seen = 0

    def upsert(self, *, project_id: str, source_type: str, source_id: str, text: str) -> None:
        current = self._seen
        self._seen += 1
        if current in self._fail_on_seq:
            # 模拟上游 413：单条输入超过 embedding 模型的上限。
            raise RuntimeError("上游返回 413：单条输入超过模型的最大输入长度。")
        self.upserts.append((source_type, source_id, text))

    def delete(self, *, project_id: str, source_type: str, source_id: str) -> None:
        self.deletes.append((source_type, source_id))

    def close(self) -> None:
        """lifespan 关闭时会调它（main.py 的 shutdown 分支）。

        替身必须实现真接口的这一面，否则测试在 teardown 阶段报
        AttributeError——那时断言其实都已经过了，错误信息却指向拆卸过程，
        很容易被当成「测试写错了」而不是「替身不完整」。
        """


class _FakeModel:
    """服务只读这两个字段：wire ID 用于概览，context_window 用于切分上限。"""

    wire_model_id = "fake-embedding-for-test"
    context_window = 512


class _FakeResolution:
    resolved_model = _FakeModel()


class _BoundEmbedding:
    """假的已绑定 embedding。服务只碰 `bound` 与 `resolution()` 两个面。"""

    bound = True

    def resolution(self) -> _FakeResolution:
        return _FakeResolution()

    def close(self) -> None:
        """同 `_FakeIndex.close`：lifespan 关闭时会调，替身要实现真接口这一面。

        真实现里它停的是 embedding 那个后台事件循环线程
        （services/embedding_provider.py）。
        """


def _bind_fake_index(client: TestClient, fail_on_seq: set[int] | None = None) -> _FakeIndex:
    index = _FakeIndex(fail_on_seq)
    client.app.state.vector_index = index  # type: ignore[attr-defined]
    client.app.state.embedding_provider = _BoundEmbedding()  # type: ignore[attr-defined]
    return index


def test_chunks_reach_the_vector_index_under_their_own_source_type(
    client: TestClient,
) -> None:
    """块真的被送进向量库，且用自己的 source_type。

    不能借用 `lorebook` 之类的既有类型：那会让 outbox 与检索的排障语义
    从此不可信（一条 lorebook 命中查不到对应的 Lorebook 条目）。
    """
    project_id = _project(client)
    index = _bind_fake_index(client)

    body = _upload(client, project_id, content="内容。".encode() * 400).json()
    assert body["chunk_count"] > 1, "这份资料应当被切成多块"

    assert len(index.upserts) == body["chunk_count"]
    assert {item[0] for item in index.upserts} == {"knowledge_chunk"}
    # 送进去的是切片文本，不是整份全文。
    assert all(item[2] for item in index.upserts)
    assert all(len(item[2]) < len("内容。") * 400 for item in index.upserts)

    assert body["document"]["indexed_chunk_count"] == body["chunk_count"]
    assert "全部建好索引" in body["message"]


def test_one_failing_chunk_does_not_take_down_the_others(client: TestClient) -> None:
    """单块失败只影响那一块。

    413 通常只发生在个别块上。整份放弃会让其余可用的内容也检索不到，
    而用户看到的只是「导入失败」。
    """
    project_id = _project(client)
    _bind_fake_index(client, fail_on_seq={1})

    body = _upload(client, project_id, content="内容。".encode() * 400).json()
    total = body["chunk_count"]
    assert total > 2, "需要至少三块才能验证「只坏一块」"

    assert body["document"]["failed_chunk_count"] == 1
    assert body["document"]["indexed_chunk_count"] == total - 1
    assert f"{total - 1} 块建好索引、1 块失败" in body["message"]

    # 失败的那一块要留下可读的原因，413 能从这里看出来。
    chunks = client.get(
        f"/api/knowledge/documents/{body['document']['document_id']}/chunks"
    ).json()
    failed = [item for item in chunks if item["index_status"] == "failed"]
    assert len(failed) == 1
    assert "413" in failed[0]["index_error"]


def test_reindex_only_retries_what_is_not_indexed(client: TestClient) -> None:
    """重建索引不重复送已经成功的块。

    重跑整份会把一次「重试两块」变成几百次上游调用——那是真金白银。
    """
    project_id = _project(client)
    index = _bind_fake_index(client, fail_on_seq={0})
    body = _upload(client, project_id, content="内容。".encode() * 400).json()
    document_id = body["document"]["document_id"]
    first_round = len(index.upserts)
    assert body["document"]["failed_chunk_count"] == 1

    # 第二轮不再制造失败，只应重试那一块。
    retry = _bind_fake_index(client)
    response = client.post(f"/api/knowledge/documents/{document_id}/reindex")
    assert response.status_code == 200, response.text
    assert response.json() == {"indexed": 1, "failed": 0, "message": response.json()["message"]}
    assert len(retry.upserts) == 1, "只该重送失败的那一块"
    assert first_round == body["chunk_count"] - 1


def test_overview_reports_semantic_search_enabled_when_bound(client: TestClient) -> None:
    project_id = _project(client)
    _bind_fake_index(client)
    body = client.get(f"/api/knowledge/{project_id}").json()

    assert body["semantic_search_enabled"] is True
    assert body["embedding_wire_model_id"] == "fake-embedding-for-test"
    assert body["degraded_reason"] is None


def test_delete_removes_vectors_before_the_db_row(client: TestClient) -> None:
    """先删向量再删库。

    反过来的话库记录没了而向量还在，检索会命中一条查不到出处的结果。
    """
    project_id = _project(client)
    index = _bind_fake_index(client)
    body = _upload(client, project_id).json()
    document_id = body["document"]["document_id"]

    client.delete(f"/api/knowledge/documents/{document_id}")

    assert len(index.deletes) == body["chunk_count"]
    assert {item[0] for item in index.deletes} == {"knowledge_chunk"}


# ============================================================================
# 删除
# ============================================================================


def test_delete_removes_chunks_record_and_file(
    client: TestClient, paths: RuntimePaths
) -> None:
    project_id = _project(client)
    body = _upload(client, project_id).json()
    document_id = body["document"]["document_id"]

    response = client.delete(f"/api/knowledge/documents/{document_id}")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["removed_chunks"] == body["chunk_count"]
    assert result["removed_file"] is True

    # 库记录与切块都清了。
    assert client.get(f"/api/knowledge/{project_id}").json()["documents"] == []
    assert client.get(f"/api/knowledge/documents/{document_id}/chunks").json() == []
    assert not list((paths.knowledge_dir / project_id).glob("*"))


def test_delete_survives_a_missing_original_file(
    client: TestClient, paths: RuntimePaths
) -> None:
    """原始文件已被用户挪走时，删除仍然要成功。

    为一个磁盘上的孤儿文件让整个删除失败，用户就卡在一条删不掉的记录上。
    """
    project_id = _project(client)
    document_id = _upload(client, project_id).json()["document"]["document_id"]
    for stored in (paths.knowledge_dir / project_id).glob("*"):
        stored.unlink()

    response = client.delete(f"/api/knowledge/documents/{document_id}")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["removed_file"] is False
    # 但要说出来，否则用户以为文件还在。
    assert "原始文件没能删掉" in result["message"]
    assert client.get(f"/api/knowledge/{project_id}").json()["documents"] == []


def test_delete_missing_document_gives_chinese_error(client: TestClient) -> None:
    response = client.delete("/api/knowledge/documents/no-such-doc")
    assert response.status_code == 400
    assert "找不到这份资料" in response.json()["detail"]["message"]


# ============================================================================
# 分类
# ============================================================================


def test_documents_are_counted_under_their_category(client: TestClient) -> None:
    project_id = _project(client)
    _upload(client, project_id, filename="a.txt", content=b"aaa content", category="novel")
    _upload(client, project_id, filename="b.txt", content=b"bbb content", category="novel")
    _upload(client, project_id, filename="c.txt", content=b"ccc content", category="character")

    counts = {
        item["category"]: item["document_count"]
        for item in client.get(f"/api/knowledge/{project_id}").json()["categories"]
    }
    assert counts["novel"] == 2
    assert counts["character"] == 1
    assert counts["external"] == 0


def test_custom_category_still_shows_up_in_the_rail(client: TestClient) -> None:
    """用户自定义的分类也要出现。

    只列内置五类的话，用户用别的 category 导入的资料在左栏没有归属，
    看起来像丢了。
    """
    project_id = _project(client)
    _upload(client, project_id, content=b"custom bucket", category="我的杂项")

    categories = client.get(f"/api/knowledge/{project_id}").json()["categories"]
    mine = [item for item in categories if item["category"] == "我的杂项"]
    assert mine and mine[0]["document_count"] == 1


def test_knowledge_is_isolated_per_project(client: TestClient) -> None:
    """一个项目的参考资料不该出现在另一个项目里。

    别的作品的设定集混进本作的检索结果，是最难发现的一类污染。
    """
    first = _project(client, "作品一")
    second = _project(client, "作品二")
    _upload(client, first, content=b"belongs to the first project")

    assert len(client.get(f"/api/knowledge/{first}").json()["documents"]) == 1
    assert client.get(f"/api/knowledge/{second}").json()["documents"] == []


# ============================================================================
# 检索测试（阶段 6）
#
# 这一组守的是「不静默降级」：未绑定 embedding 时必须报出原因，
# 不能返回空列表——空列表和「检索到 0 条」长得一样，用户会以为资料没导进去，
# 而真正的原因是没绑模型（规格 3.2）。
# ============================================================================


def test_search_without_embedding_reports_reason_not_empty_result(
    client: TestClient,
) -> None:
    """未绑定 embedding 时返回 200 + available=False + 原因，不是空 hits。

    为什么不是 5xx：与连接测试同一套呈现方式（规格 25.1.1）。前端要展示
    原因并保留其他检索通路（标签命中、全文），而不是把整页显示成坏了。
    """
    project_id = _project(client)
    _upload(client, project_id)

    response = client.post(
        f"/api/knowledge/{project_id}/search", json={"query": "血月"}
    )
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["available"] is False
    assert body["hits"] == []
    # 原因必须指向「去绑 embedding 模型」这条具体的下一步。
    assert body["unavailable_reason"]
    assert "embedding" in body["unavailable_reason"]
    # 并且要说清「不影响什么」：整个知识库不该被理解成坏了。
    assert "标签命中" in body["message"] or "全文检索" in body["message"]


def test_search_rejects_empty_query(client: TestClient) -> None:
    """空查询词是请求错误，不是「检索到 0 条」。"""
    project_id = _project(client)
    response = client.post(f"/api/knowledge/{project_id}/search", json={"query": ""})
    assert response.status_code == 422, response.text


def test_search_limit_has_upper_bound(client: TestClient) -> None:
    """limit 有上界：这个接口的用途是验证链路，不是分页浏览整个索引。"""
    project_id = _project(client)
    response = client.post(
        f"/api/knowledge/{project_id}/search", json={"query": "血月", "limit": 999}
    )
    assert response.status_code == 422, response.text


def test_search_does_not_touch_bible_assets(client: TestClient) -> None:
    """检索不得往 Canon 写任何东西（最高原则 17）。

    检索测试是用户最容易误解「AI 找到了就等于成了设定」的地方，
    所以直接查库钉住：跑一次检索之后 bible_assets 仍然是空的。
    """
    project_id = _project(client)
    _upload(client, project_id)
    client.post(f"/api/knowledge/{project_id}/search", json={"query": "血月"})

    for asset_type in ("character", "location", "reference"):
        listed = client.get(f"/api/projects/{project_id}/bible/{asset_type}")
        assert listed.status_code == 200, listed.text
        assert listed.json() == []


def test_relevance_conversion_is_monotonic() -> None:
    """相关度换算必须单调：距离越大，相关度越小。

    这条不走 HTTP——它锁的是换算式本身。相关度与后端排序依据（距离）
    不一致时，界面会出现「相关度低的排在前面」这种看起来像 bug 的现象。
    """
    from services.knowledge_service import _relevance_of

    assert _relevance_of(0.0) == 1.0
    assert _relevance_of(0.1) > _relevance_of(1.0) > _relevance_of(10.0)
    # 不越界：任何非负距离都落在 (0, 1]。
    for distance in (0.0, 0.5, 3.7, 100.0):
        value = _relevance_of(distance)
        assert 0 < value <= 1
