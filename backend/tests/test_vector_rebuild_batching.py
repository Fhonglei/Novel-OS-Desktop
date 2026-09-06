"""重建索引的批量 embedding 路径。

针对的缺陷：`consume_vector_op` 一次只写一条，而每条都是一次 embedding
HTTP 往返。百万字规模的书重建时待索引条目有几百条，逐条就是几分钟，
而用户面前只有一个转圈的按钮。

只验最终记录数是不够的——逐条写和批量写的结果一模一样。所以这里断言的是
**调用形状**：批了几次、每批几条、失败时怎么退回。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from database.postcommit_store import PostcommitStore
from database.state_manager import new_id, utcnow_iso
from services.postcommit_service import (
    VECTOR_BATCH_CHARS,
    VECTOR_BATCH_SIZE,
    InMemoryVectorIndex,
    PostcommitService,
)
from services.vector_index import (
    ChromaVectorIndex,
    DeterministicHashEmbedding,
    VectorUpsertItem,
    resolve_chroma_dir,
)
from tests.conftest_db import make_project, make_test_db, make_volume


class _NoBatchIndex:
    """没有 `upsert_many` 的 adapter：探测式降级要能兜住它。"""

    def __init__(self) -> None:
        self.records: dict[tuple[str, str, str], str] = {}
        self.upsert_calls = 0

    def upsert(self, *, project_id: str, source_type: str, source_id: str, text: str) -> None:
        self.upsert_calls += 1
        self.records[(project_id, source_type, source_id)] = text

    def delete(self, *, project_id: str, source_type: str, source_id: str) -> None:
        self.records.pop((project_id, source_type, source_id), None)

    def drop_project(self, *, project_id: str) -> None:
        for key in [key for key in self.records if key[0] == project_id]:
            del self.records[key]


class _FailingBatchIndex(InMemoryVectorIndex):
    """批量整体失败一次，之后逐条正常。用来验退回逐条。"""

    def __init__(self, *, fail_batches: int = 1, bad_source_id: str | None = None) -> None:
        super().__init__()
        self._remaining = fail_batches
        self._bad = bad_source_id
        self.batch_attempts = 0

    def upsert_many(self, items: Any) -> None:
        self.batch_attempts += 1
        if self._remaining > 0:
            self._remaining -= 1
            raise RuntimeError("上游 embedding 接口返回 429")
        super().upsert_many(items)

    def upsert(self, *, project_id: str, source_type: str, source_id: str, text: str) -> None:
        if source_id == self._bad:
            raise RuntimeError("这一条本身有问题")
        super().upsert(
            project_id=project_id, source_type=source_type, source_id=source_id, text=text
        )


@pytest.fixture
def env(tmp_path: Path):
    db = make_test_db(tmp_path, "vector_batch.db")
    project_id = make_project(db)
    make_volume(db, project_id)
    try:
        yield db, project_id
    finally:
        db.close()


def _lorebook(db, project_id: str, *, count: int, chars: int = 40) -> list[str]:
    """建 N 条 Lorebook。选它作载体是因为它的索引文本直接来自自己两列，
    不必先造已提交章节。"""
    ids: list[str] = []
    for index in range(count):
        entry_id = new_id()
        db.execute(
            """
            INSERT INTO lorebook_entries
                (entry_id, project_id, title, content, weight,
                 enabled, created_at, updated_at)
            VALUES (?, ?, ?, ?, 100, 1, ?, ?)
            """,
            (
                entry_id, project_id, f"条目{index}", "文" * chars,
                utcnow_iso(), utcnow_iso(),
            ),
        )
        ids.append(entry_id)
    return ids


class TestBatching:
    def test_one_batch_for_a_small_project(self, env) -> None:
        db, project_id = env
        _lorebook(db, project_id, count=5)
        index = InMemoryVectorIndex()

        result = PostcommitService(db, vector_index=index).rebuild_project_index_now(project_id)

        assert result == {"queued": 5, "indexed": 5, "failed": 0}
        # 关键断言：一次调用装下 5 条，而不是 5 次调用各装 1 条。
        assert index.batch_sizes == [5]

    def test_splits_at_the_count_limit(self, env) -> None:
        db, project_id = env
        _lorebook(db, project_id, count=VECTOR_BATCH_SIZE + 3)
        index = InMemoryVectorIndex()

        result = PostcommitService(db, vector_index=index).rebuild_project_index_now(project_id)

        assert result["indexed"] == VECTOR_BATCH_SIZE + 3
        assert index.batch_sizes == [VECTOR_BATCH_SIZE, 3]

    def test_splits_at_the_char_limit_before_the_count_limit(self, env) -> None:
        """条数没到但字符数到了也要切：embedding 接口按 token 限流。"""
        db, project_id = env
        chars = VECTOR_BATCH_CHARS // 3
        _lorebook(db, project_id, count=4, chars=chars)
        index = InMemoryVectorIndex()

        PostcommitService(db, vector_index=index).rebuild_project_index_now(project_id)

        assert len(index.batch_sizes) > 1, "字符上限没起作用"
        assert sum(index.batch_sizes) == 4

    def test_oversized_single_item_still_gets_written(self, env) -> None:
        """单条就超上限时它自己成一批，不能因为放不下而被丢掉。"""
        db, project_id = env
        _lorebook(db, project_id, count=1, chars=VECTOR_BATCH_CHARS * 2)
        index = InMemoryVectorIndex()

        result = PostcommitService(db, vector_index=index).rebuild_project_index_now(project_id)

        assert result["indexed"] == 1
        assert index.batch_sizes == [1]

    def test_every_entry_lands_in_the_index(self, env) -> None:
        """批量不能改变结果：条目内容与逐条写完全一致。"""
        db, project_id = env
        entry_ids = _lorebook(db, project_id, count=6)
        index = InMemoryVectorIndex()

        PostcommitService(db, vector_index=index).rebuild_project_index_now(project_id)

        for entry_id in entry_ids:
            key = (project_id, "lorebook", entry_id)
            assert key in index.records
            assert index.records[key].strip() != ""


class TestFallbacks:
    def test_index_without_upsert_many_still_rebuilds(self, env) -> None:
        db, project_id = env
        _lorebook(db, project_id, count=4)
        index = _NoBatchIndex()

        result = PostcommitService(db, vector_index=index).rebuild_project_index_now(project_id)

        assert result == {"queued": 4, "indexed": 4, "failed": 0}
        assert index.upsert_calls == 4

    def test_batch_failure_falls_back_to_one_by_one(self, env) -> None:
        """一次限流不该让整批的好数据全部作废。"""
        db, project_id = env
        _lorebook(db, project_id, count=4)
        index = _FailingBatchIndex(fail_batches=1)

        result = PostcommitService(db, vector_index=index).rebuild_project_index_now(project_id)

        assert index.batch_attempts == 1
        assert result == {"queued": 4, "indexed": 4, "failed": 0}
        assert len(index.records) == 4

    def test_fallback_pinpoints_the_bad_row(self, env) -> None:
        """退回逐条的意义：失败精确落到那一条，其余照常写入。"""
        db, project_id = env
        entry_ids = _lorebook(db, project_id, count=4)
        bad = entry_ids[1]
        index = _FailingBatchIndex(fail_batches=1, bad_source_id=bad)

        result = PostcommitService(db, vector_index=index).rebuild_project_index_now(project_id)

        assert result["indexed"] == 3
        assert result["failed"] == 1
        assert (project_id, "lorebook", bad) not in index.records
        rows = PostcommitStore(db).list_vector_ops(project_id=project_id)
        by_source = {row["source_id"]: row["status"] for row in rows}
        assert by_source[bad] == "failed"
        # 其余三条必须停在 done，不能被同批的失败带成 failed 或卡在 processing。
        for entry_id in entry_ids:
            if entry_id != bad:
                assert by_source[entry_id] == "done"

    def test_missing_source_row_fails_only_itself(self, env) -> None:
        """取文本失败是这一条的问题，不能牵连同批其余几十条。"""
        db, project_id = env
        entry_ids = _lorebook(db, project_id, count=4)
        service = PostcommitService(db, vector_index=InMemoryVectorIndex())
        service.rebuild_project_index(project_id)
        # 排完队再删掉来源行：模拟队列与来源不同步。
        db.execute("DELETE FROM lorebook_entries WHERE entry_id = ?", (entry_ids[0],))

        index = InMemoryVectorIndex()
        result = PostcommitService(db, vector_index=index).rebuild_project_index_now(project_id)

        assert result["failed"] >= 1
        assert result["indexed"] >= 3
        assert (project_id, "lorebook", entry_ids[0]) not in index.records


class TestChromaBatchSemantics:
    """真 Chroma 上验批量写入的两条语义。embedding 用确定性本地桩，不联网。"""

    def test_batch_writes_every_document(self, tmp_path: Path) -> None:
        index = ChromaVectorIndex(
            resolve_chroma_dir(tmp_path / "indexes"), embedding=DeterministicHashEmbedding()
        )
        try:
            index.upsert_many([
                VectorUpsertItem(project_id="p", source_type="lorebook", source_id=f"e{n}",
                                 text=f"条目 {n} 的内容")
                for n in range(5)
            ])
            assert index.count(project_id="p") == 5
        finally:
            index.close()

    def test_empty_text_in_a_batch_becomes_a_delete(self, tmp_path: Path) -> None:
        """与单条 upsert 同一口径：空文本删条目，不写查不到内容的占位命中。"""
        index = ChromaVectorIndex(
            resolve_chroma_dir(tmp_path / "indexes"), embedding=DeterministicHashEmbedding()
        )
        try:
            index.upsert(project_id="p", source_type="lorebook", source_id="a", text="旧内容")
            assert index.count(project_id="p") == 1

            index.upsert_many([
                VectorUpsertItem(project_id="p", source_type="lorebook", source_id="a", text="   "),
                VectorUpsertItem(project_id="p", source_type="lorebook", source_id="b", text="新条目"),
            ])
            assert index.count(project_id="p") == 1
            hits = index.search(project_id="p", query="新条目", limit=10)
            assert {hit.source_id for hit in hits} == {"b"}
        finally:
            index.close()
