"""规格 24.3 第 11 项：删除 Chroma 目录后，从 SQLite 事实源重建派生索引。

规格第 1342 行：**SQLite 是唯一事实来源，Chroma 只是可删除、可重建的派生索引。**
这组测试用真实的 `chromadb.PersistentClient` 落盘目录来证明这一点：

1. 整个索引目录被删除后，重开索引确实是空的（不是 reset，是目录真的没了）；
2. 从 `vector_outbox` + Canon 重建后条目数与内容完整恢复；
3. 重建后章节与 Canon 设定都能被检回；
4. 整个过程不改动 SQLite 事实源的任何一行，也不写入任何 Canon。

不联网、不下载模型、不用真实 Provider：embedding 注入确定性本地桩
（`DeterministicHashEmbedding`），Chroma 遥测显式关闭。
临时库与临时索引目录都在 pytest 的 `tmp_path` 下，绝不碰真实运行数据目录。

注意范围：确定性桩 embedding **不具备语义相似性**，因此这里验证的是
「派生索引可删可重建、条目可检回」这一架构性质，不是语义检索质量——
后者按规格 21.2 仍属 MVP 暂缓项。
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from database.postcommit_store import PostcommitStore
from services.commit_service import CommitService
from services.postcommit_service import PostcommitService
from services.vector_index import (
    ChromaVectorIndex,
    DeterministicHashEmbedding,
    delete_index_directory,
    resolve_chroma_dir,
)
from tests.conftest_db import (
    make_asset,
    make_chapter,
    make_job,
    make_project,
    make_test_db,
    make_volume,
)
from tests.test_phase9_commit_service import StubGate

DRAFT = "第一段正文。\n\n第二段正文，交代黑风谷的来历。\n\n第三段推进冲突。"

#: 事实源与用户裁决数据。重建派生索引绝不能改动其中任何一行。
CANON_TABLES = (
    "projects",
    "volumes",
    "chapters",
    "bible_assets",
    "truth_events",
    "fact_assertions",
    "memory_patches",
)


def canon_snapshot(db) -> dict[str, str]:
    """逐行序列化事实源表，用于重建前后的严格比对。"""
    return {
        table: json.dumps(
            [dict(row) for row in db.query_all(f"SELECT * FROM {table}")],
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
        for table in CANON_TABLES
    }


def open_index(chroma_dir: Path) -> ChromaVectorIndex:
    return ChromaVectorIndex(chroma_dir, embedding=DeterministicHashEmbedding())


def consume_pending(service: PostcommitService, db, project_id: str) -> int:
    """消费该项目全部 pending 队列项，返回消费条数。"""
    ops = PostcommitStore(db).list_vector_ops(project_id=project_id, status="pending")
    for op in ops:
        service.consume_vector_op(op["outbox_id"])
    return len(ops)


def rebuild(service: PostcommitService, db, project_id: str) -> int:
    """从 Canon 重新排队并消费完，返回消费条数。"""
    service.rebuild_project_index(project_id)
    return consume_pending(service, db, project_id)


def asset_index_text(db, asset_id: str) -> str:
    """复现 PostcommitService 为 bible_asset 组装的索引文本。"""
    row = db.query_one(
        "SELECT name, summary, payload FROM active_bible_assets WHERE asset_id = ?",
        (asset_id,),
    )
    return "\n".join(str(row[key] or "") for key in ("name", "summary", "payload"))


@pytest.fixture
def project(tmp_path: Path):
    """一个已提交章节 + 一个 Canon 设定；提交时已入队 vector_outbox。"""
    db = make_test_db(tmp_path, "phase11_vector.db")
    project_id = make_project(db)
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=1, status="awaiting_confirm")
    make_job(db, project_id, chapter_id=chapter_id)
    db.execute("UPDATE chapters SET draft_content = ? WHERE chapter_id = ?", (DRAFT, chapter_id))
    CommitService(db, gate_reader=StubGate()).commit_chapter(
        chapter_id,
        base_draft_hash=CommitService.draft_hash(DRAFT),
        selected_proposal_ids=[],
    )
    asset_id = make_asset(db, project_id, name="黑风谷", status="canon")
    try:
        yield db, project_id, chapter_id, asset_id
    finally:
        db.close()


@pytest.fixture
def chroma_dir(tmp_path: Path) -> Path:
    """索引落在 `<data_dir>/indexes/chroma`（规格 25.2 的目录布局）。"""
    return resolve_chroma_dir(tmp_path / "indexes")


class TestDeleteChromaDirectoryThenRebuild:
    """规格 24.3 第 11 项的核心验收。"""

    def test_directory_deletion_really_empties_the_index(self, project, chroma_dir) -> None:
        """先证明「删掉目录」这件事真的发生了，且索引真的空了。

        不这么先证一遍，后面的「重建成功」就可能是索引其实没被清空的假象。
        """
        db, project_id, _chapter_id, _asset_id = project
        index = open_index(chroma_dir)
        try:
            service = PostcommitService(db, vector_index=index)
            assert rebuild(service, db, project_id) == 2
            assert index.count(project_id=project_id) == 2
            assert (chroma_dir / "chroma.sqlite3").is_file()
        finally:
            index.close()

        assert delete_index_directory(chroma_dir) is True
        assert not chroma_dir.exists()

        reopened = open_index(chroma_dir)
        try:
            assert reopened.count(project_id=project_id) == 0
            assert reopened.count() == 0
        finally:
            reopened.close()

    def test_rebuild_after_directory_deletion_restores_every_entry(
        self, project, chroma_dir
    ) -> None:
        db, project_id, chapter_id, asset_id = project
        index = open_index(chroma_dir)
        try:
            service = PostcommitService(db, vector_index=index)
            rebuild(service, db, project_id)
            before = {
                (hit.source_type, hit.source_id): hit.text
                for hit in index.search(project_id=project_id, query=DRAFT, limit=50)
            }
            assert len(before) == 2
        finally:
            index.close()

        delete_index_directory(chroma_dir)

        rebuilt = open_index(chroma_dir)
        try:
            service = PostcommitService(db, vector_index=rebuilt)
            assert rebuild(service, db, project_id) == 2
            after = {
                (hit.source_type, hit.source_id): hit.text
                for hit in rebuilt.search(project_id=project_id, query=DRAFT, limit=50)
            }
        finally:
            rebuilt.close()

        assert after == before, "重建后的派生条目必须与删除前完全一致"
        assert ("chapter", chapter_id) in after
        assert ("bible_asset", asset_id) in after

    def test_rebuilt_chapter_and_canon_asset_are_retrievable(self, project, chroma_dir) -> None:
        """重建后必须能按来源文本检回章节与 Canon 设定各自的条目。"""
        db, project_id, chapter_id, asset_id = project
        delete_index_directory(chroma_dir)
        index = open_index(chroma_dir)
        try:
            service = PostcommitService(db, vector_index=index)
            rebuild(service, db, project_id)

            chapter_hits = index.search(project_id=project_id, query=DRAFT, limit=1)
            assert [hit.source_id for hit in chapter_hits] == [chapter_id]
            assert chapter_hits[0].source_type == "chapter"
            assert chapter_hits[0].text == DRAFT

            asset_hits = index.search(
                project_id=project_id,
                query=asset_index_text(db, asset_id),
                limit=1,
                source_type="bible_asset",
            )
            assert [hit.source_id for hit in asset_hits] == [asset_id]

            # 按来源类型过滤必须真的生效，不能把章节混进设定检索结果。
            only_chapters = index.search(
                project_id=project_id, query=DRAFT, limit=50, source_type="chapter"
            )
            assert {hit.source_type for hit in only_chapters} == {"chapter"}
        finally:
            index.close()

    def test_rebuild_does_not_modify_the_sqlite_source_of_truth(
        self, project, chroma_dir
    ) -> None:
        """删除索引目录 + 重建全过程，事实源表逐行不变。"""
        db, project_id, _chapter_id, _asset_id = project
        index = open_index(chroma_dir)
        try:
            service = PostcommitService(db, vector_index=index)
            rebuild(service, db, project_id)
        finally:
            index.close()

        delete_index_directory(chroma_dir)
        before = canon_snapshot(db)

        rebuilt = open_index(chroma_dir)
        try:
            service = PostcommitService(db, vector_index=rebuilt)
            rebuild(service, db, project_id)
        finally:
            rebuilt.close()

        assert canon_snapshot(db) == before, "重建派生索引改动了 SQLite 事实源"

    def test_rebuild_issues_no_write_against_canon_tables(
        self, project, chroma_dir, monkeypatch
    ) -> None:
        """比快照更强的守卫：重建期间根本没发出过针对 Canon 表的写语句。

        只比对前后快照会漏掉「写进去又改回来」的情况。这里录下重建过程中
        每一条写语句，断言写入目标只有派生队列，不含任何 Canon 表。
        """
        db, project_id, _chapter_id, _asset_id = project
        delete_index_directory(chroma_dir)
        index = open_index(chroma_dir)
        try:
            service = PostcommitService(db, vector_index=index)
            statements: list[str] = []
            original_execute = db.execute
            original_execute_many = db.execute_many

            def record_execute(sql, params=()):
                statements.append(sql)
                return original_execute(sql, params)

            def record_execute_many(sql, seq_params):
                statements.append(sql)
                return original_execute_many(sql, seq_params)

            monkeypatch.setattr(db, "execute", record_execute)
            monkeypatch.setattr(db, "execute_many", record_execute_many)

            rebuild(service, db, project_id)
        finally:
            index.close()

        writes = [
            " ".join(sql.lower().split())
            for sql in statements
            if any(verb in sql.lower() for verb in ("insert", "update", "delete"))
        ]
        assert writes, "没有录到任何写语句，说明这个守卫没有真正生效"
        for sql in writes:
            assert "vector_outbox" in sql, f"重建过程发出了非派生队列的写语句：{sql[:120]}"
            for table in ("chapters", "bible_assets", "truth_events", "fact_assertions"):
                assert table not in sql, f"重建过程写了 Canon 表 {table}：{sql[:120]}"


class TestVectorOutboxQueueSemantics:
    """队列语义：不重复消费、失败可重试且原因可查。"""

    def test_completed_op_is_never_consumed_twice(self, project, chroma_dir) -> None:
        db, project_id, _chapter_id, _asset_id = project
        index = open_index(chroma_dir)
        calls: list[str] = []
        original_upsert = index.upsert

        def counting_upsert(**kwargs):
            calls.append(kwargs["source_id"])
            return original_upsert(**kwargs)

        index.upsert = counting_upsert  # type: ignore[method-assign]
        try:
            service = PostcommitService(db, vector_index=index)
            store = PostcommitStore(db)
            rebuild(service, db, project_id)
            first_round = len(calls)
            assert first_round == 2

            done = store.list_vector_ops(project_id=project_id, status="done")
            assert len(done) == 2
            attempts_before = {op["outbox_id"]: op["attempt_count"] for op in done}

            # 再消费一遍已 done 的队列项：必须是空操作。
            for op in done:
                service.consume_vector_op(op["outbox_id"])

            assert len(calls) == first_round, "已完成的队列项被重复消费了"
            after = store.list_vector_ops(project_id=project_id, status="done")
            assert {op["outbox_id"]: op["attempt_count"] for op in after} == attempts_before
            assert index.count(project_id=project_id) == 2
        finally:
            index.close()

    def test_failed_op_records_reason_and_is_retryable(self, project, chroma_dir) -> None:
        db, project_id, chapter_id, _asset_id = project
        index = open_index(chroma_dir)
        try:
            store = PostcommitStore(db)
            pending = store.list_vector_ops(project_id=project_id, status="pending")
            assert len(pending) == 1, "提交章节时应恰好入队一条待索引意图"
            outbox_id = pending[0]["outbox_id"]

            class Failing:
                def upsert(self, **_kwargs):
                    raise RuntimeError("索引后端不可用")

                def delete(self, **_kwargs):
                    raise AssertionError("不该走到 delete")

                def drop_project(self, **_kwargs):
                    raise AssertionError("不该走到 drop_project")

            with pytest.raises(RuntimeError):
                PostcommitService(db, vector_index=Failing()).consume_vector_op(outbox_id)

            failed = store.list_vector_ops(project_id=project_id)[0]
            assert failed["status"] == "failed"
            assert "索引后端不可用" in failed["last_error"]
            assert failed["attempt_count"] == 1

            store.retry_vector_op(outbox_id)
            assert store.list_vector_ops(project_id=project_id)[0]["status"] == "pending"

            PostcommitService(db, vector_index=index).consume_vector_op(outbox_id)
            settled = store.list_vector_ops(project_id=project_id)[0]
            assert settled["status"] == "done"
            assert settled["attempt_count"] == 2
            assert index.count(project_id=project_id) == 1
            assert [
                hit.source_id
                for hit in index.search(project_id=project_id, query=DRAFT, limit=1)
            ] == [chapter_id]
        finally:
            index.close()

    def test_delete_project_index_clears_queue_and_keeps_canon(
        self, project, chroma_dir
    ) -> None:
        """`delete_project_index()` 只清派生数据与未消费队列，Canon 不动。"""
        db, project_id, chapter_id, _asset_id = project
        index = open_index(chroma_dir)
        try:
            service = PostcommitService(db, vector_index=index)
            rebuild(service, db, project_id)
            assert index.count(project_id=project_id) == 2
            before = canon_snapshot(db)

            service.rebuild_project_index(project_id)  # 制造未消费的 pending
            store = PostcommitStore(db)
            assert store.list_vector_ops(project_id=project_id, status="pending")

            service.delete_project_index(project_id)

            assert index.count(project_id=project_id) == 0
            assert store.list_vector_ops(project_id=project_id, status="pending") == []
            assert canon_snapshot(db) == before
            chapter = db.query_one(
                "SELECT content, status FROM chapters WHERE chapter_id = ?", (chapter_id,)
            )
            assert chapter["content"] == DRAFT
            assert chapter["status"] == "committed"
        finally:
            index.close()

    def test_delete_operation_removes_entry_from_persistent_index(
        self, project, chroma_dir
    ) -> None:
        db, project_id, chapter_id, _asset_id = project
        index = open_index(chroma_dir)
        try:
            service = PostcommitService(db, vector_index=index)
            rebuild(service, db, project_id)
            assert index.count(project_id=project_id) == 2

            store = PostcommitStore(db)
            outbox_id = store.enqueue_vector_op(
                project_id=project_id,
                source_type="chapter",
                source_id=chapter_id,
                operation="delete",
            )
            service.consume_vector_op(outbox_id)

            assert index.count(project_id=project_id) == 1
            assert [
                hit.source_type
                for hit in index.search(project_id=project_id, query=DRAFT, limit=50)
            ] == ["bible_asset"]
        finally:
            index.close()


class TestPersistentIndexProperties:
    """落盘 adapter 自身的性质：目录位置、端口契合、隔离、离线。"""

    def test_index_lives_under_indexes_dir(self, tmp_path: Path) -> None:
        indexes_dir = tmp_path / "indexes"
        resolved = resolve_chroma_dir(indexes_dir)
        assert resolved == indexes_dir / "chroma"

        index = ChromaVectorIndex(resolved, embedding=DeterministicHashEmbedding())
        try:
            assert index.directory == resolved
            assert resolved.is_dir()
        finally:
            index.close()

    def test_adapter_satisfies_the_postcommit_vector_port(self, chroma_dir) -> None:
        """必须能直接当 `VectorIndexAdapter` 注入，签名逐个对得上。

        用签名比对而不是 `isinstance`：该 Protocol 不是 `runtime_checkable`，
        而且 `runtime_checkable` 也只查方法名存在、不查签名。这里逐个参数比，
        端口改了名或改了关键字参数都会被抓到。
        """
        import inspect

        from services.postcommit_service import VectorIndexAdapter

        for method_name in ("upsert", "delete", "drop_project"):
            expected = inspect.signature(getattr(VectorIndexAdapter, method_name))
            actual = inspect.signature(getattr(ChromaVectorIndex, method_name))
            assert list(actual.parameters) == list(expected.parameters), (
                f"{method_name} 的参数与 VectorIndexAdapter 端口不一致"
            )

        index = open_index(chroma_dir)
        try:
            index.upsert(project_id="p", source_type="chapter", source_id="c", text="正文")
            assert index.count(project_id="p") == 1
            index.delete(project_id="p", source_type="chapter", source_id="c")
            assert index.count(project_id="p") == 0
            index.upsert(project_id="p", source_type="chapter", source_id="c", text="正文")
            index.drop_project(project_id="p")
            assert index.count(project_id="p") == 0
        finally:
            index.close()

    def test_drop_project_leaves_other_projects_untouched(self, chroma_dir) -> None:
        index = open_index(chroma_dir)
        try:
            index.upsert(project_id="p1", source_type="chapter", source_id="c1", text="甲的正文")
            index.upsert(project_id="p2", source_type="chapter", source_id="c2", text="乙的正文")

            index.drop_project(project_id="p1")

            assert index.count(project_id="p1") == 0
            assert index.count(project_id="p2") == 1
            assert [
                hit.source_id
                for hit in index.search(project_id="p2", query="乙的正文", limit=1)
            ] == ["c2"]
        finally:
            index.close()

    def test_empty_text_is_not_indexed_as_a_hollow_entry(self, chroma_dir) -> None:
        """空正文/空摘要不写占位条目，否则检索会返回查不到内容的命中。"""
        index = open_index(chroma_dir)
        try:
            index.upsert(project_id="p", source_type="summary", source_id="s1", text="   ")
            assert index.count(project_id="p") == 0

            index.upsert(project_id="p", source_type="summary", source_id="s1", text="有内容")
            assert index.count(project_id="p") == 1
            # 内容后来被清空时，条目必须被移除而不是留下旧文本。
            index.upsert(project_id="p", source_type="summary", source_id="s1", text="")
            assert index.count(project_id="p") == 0
        finally:
            index.close()

    def test_repeated_delete_and_close_are_idempotent(self, chroma_dir) -> None:
        index = open_index(chroma_dir)
        try:
            index.delete(project_id="p", source_type="chapter", source_id="missing")
            index.delete(project_id="p", source_type="chapter", source_id="missing")
        finally:
            index.close()
            index.close()

        assert delete_index_directory(chroma_dir) is True
        # 目录已不存在时再删一次必须安全返回 True。
        assert delete_index_directory(chroma_dir) is True

    def test_close_forces_a_cyclic_gc_to_release_the_handle(self) -> None:
        """`close()` 必须在停掉 chroma system 之后强制一次循环 GC。

        ## 为什么是结构守卫，而不是行为断言

        这一条是从上面那个 idempotent 测试的偶发失败挖出来的：单跑会
        `PermissionError: [WinError 32]`，整文件跑又能过。

        根因：`_system.stop()` 只丢引用，底层 `sqlite3.Connection` 被引用环持着，
        要等**循环 GC** 才终结，句柄在那之前一直占着。修复是在 `close()` 末尾
        强制 `gc.collect()`。实测 30 次冷循环：不加 GC 时「只 delete 不存在 id」
        路径 20/30 成功、有 upsert 的 29/30；加了都是 30/30。

        行为断言在进程内**原理上钉不住**，试过三种都不行：

        1. 循环 N 轮开-关-删——循环自身的分配 churn 会触发分代 GC，把引用环收掉。
           换句话说，让断言变灵敏的手段同时消除了缺陷。移除修复后 10 轮全绿。
        2. `gc.disable()` 后再循环——同样全绿。pytest 已经跑过的 GC 足够。
        3. 数 `gc.get_objects()` 里活着的 `sqlite3.Connection`——恒为 0：
           它是不支持 GC 协议的 C 类型，根本不出现在那个列表里。

        冷子进程能复现（8 次里 2 次 HELD），但那样的守卫漏检率 10%、且每轮都要
        重新 import chromadb。一个偶尔假绿的守卫正是本项目要避免的东西——
        「绿灯来自运气」和缺陷本身一样危险。

        所以钉实现：这类抓不住的约定本项目一贯用静态守卫
        （见 `test_architecture_guards.py` 的同类做法）。

        ## 为什么这不是「测试抖动」

        `delete_index_directory` 服务的是「重建索引」与「还原点恢复」
        （规格 24.3 第 11 项）。漏在生产里的表现是用户点重建偶发
        「另一个程序正在使用此文件」，重试往往又好了——这类最难查。
        """
        import ast
        import inspect

        source = inspect.getsource(ChromaVectorIndex.close)
        tree = ast.parse(textwrap.dedent(source))

        stop_line: int | None = None
        collect_line: int | None = None
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "stop":
                stop_line = node.lineno
            if (
                isinstance(func, ast.Attribute)
                and func.attr == "collect"
                and isinstance(func.value, ast.Name)
                and func.value.id == "gc"
            ):
                collect_line = node.lineno

        assert stop_line is not None, "close() 不再停掉 chroma system 了？先确认改动意图。"
        assert collect_line is not None, (
            "ChromaVectorIndex.close() 里没有 gc.collect()。\n"
            "没有它，chroma.sqlite3 的句柄要等环境凑巧触发循环 GC 才释放，"
            "「重建索引」与「还原点恢复」会偶发「另一个程序正在使用此文件」。"
            "实测不加时 20/30 成功，加了 30/30。理由见本测试的 docstring。"
        )
        assert collect_line > stop_line, (
            f"gc.collect() 在第 {collect_line} 行，早于第 {stop_line} 行的 stop()。"
            "必须在停掉 system 之后收，否则收的时候引用还在，等于没收。"
        )

    def test_chroma_telemetry_is_disabled(self, chroma_dir) -> None:
        """规格 9.8：不得向外发送遥测。Chroma 默认开启 posthog 上报。"""
        index = open_index(chroma_dir)
        try:
            settings = index._client.get_settings()
            assert settings.anonymized_telemetry is False
        finally:
            index.close()

    def test_stub_embedding_is_deterministic_and_offline(self) -> None:
        """确定性桩：同文本同向量、维度固定，且不联网、不加载模型。"""
        embedding = DeterministicHashEmbedding()
        first = embedding(["黑风谷的夜风很冷", "另一段"])
        second = embedding(["黑风谷的夜风很冷", "另一段"])

        assert first == second
        assert len(first) == 2
        assert all(len(vector) == embedding.dim for vector in first)
        assert first[0] != first[1]
        assert all(0.0 <= value <= 1.0 for value in first[0])

    def test_stub_embedding_is_not_advertised_as_semantic(self) -> None:
        """桩必须自我标注为 stub，避免被误当成语义检索能力（规格 21.2）。"""
        assert "stub" in DeterministicHashEmbedding.name()

    def test_embedding_must_be_injected(self, chroma_dir) -> None:
        """不提供 embedding 默认值：默认值要么联网下载模型，要么伪装语义能力。"""
        with pytest.raises(TypeError):
            ChromaVectorIndex(chroma_dir)  # type: ignore[call-arg]
