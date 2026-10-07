"""批量嵌入失败不能自动逐块重发计费，且重试不得重复索引成功块。"""
from types import SimpleNamespace

from services.knowledge_service import KnowledgeService
from tests.conftest_db import make_project, make_test_db


class BatchIndex:
    def __init__(self):
        self.batches = []
        self.singles = []
        self.fail_first = True

    def upsert_many(self, items):
        self.batches.append(list(items))
        if self.fail_first:
            self.fail_first = False
            raise RuntimeError("模拟上游已响应、批量落盘失败")

    def upsert(self, **item):
        self.singles.append(item)


def test_batch_failure_stays_retryable_without_automatic_resend(tmp_path):
    db = make_test_db(tmp_path)
    try:
        project = make_project(db)
        service = KnowledgeService(db, knowledge_dir=tmp_path / "knowledge")
        imported = service.import_document(project_id=project, filename="资料.txt",
            raw=("交通与水源的详细记录。" * 1000).encode())
        index = BatchIndex()
        service = KnowledgeService(db, knowledge_dir=tmp_path / "knowledge", vector_index=index,
            embedding=SimpleNamespace(bound=True, resolution=lambda: None))
        ok, failed = service.index_document(imported.document.document_id)
        assert failed == len(index.batches[0]) > 1
        assert ok + failed == imported.chunk_count
        # 没有失败后立即逐条重发；单条仅可来自最后一批不足两条。
        failed_ids = {item.source_id for item in index.batches[0]}
        assert not failed_ids.intersection(item["source_id"] for item in index.singles)
        assert all(len(batch) <= 32 and sum(len(item.text) for item in batch) <= 4096 for batch in index.batches)
        assert db.query_scalar("SELECT COUNT(*) FROM knowledge_chunks WHERE index_status = 'failed'") == failed
        index.batches.clear()
        index.singles.clear()
        retry_ok, retry_failed = service.index_document(imported.document.document_id)
        retried = {item.source_id for batch in index.batches for item in batch} | {item["source_id"] for item in index.singles}
        assert retried == failed_ids
        assert not index.batches, "显式重试才拆开失败批，以隔离永久单块错误"
        assert (retry_ok, retry_failed) == (failed, 0)
        assert db.query_scalar("SELECT COUNT(*) FROM knowledge_chunks WHERE index_status = 'indexed'") == imported.chunk_count
    finally:
        db.close()


def test_single_item_port_remains_compatible(tmp_path):
    db = make_test_db(tmp_path)
    try:
        project = make_project(db)
        calls = []
        port = SimpleNamespace(upsert=lambda **item: calls.append(item))
        service = KnowledgeService(db, knowledge_dir=tmp_path / "knowledge", vector_index=port,
            embedding=SimpleNamespace(bound=True, resolution=lambda: None))
        imported = service.import_document(project_id=project, filename="资料.txt", raw=("资料记录。" * 300).encode())
        assert len(calls) == imported.chunk_count
        assert db.query_scalar("SELECT COUNT(*) FROM knowledge_chunks WHERE index_status = 'indexed'") == imported.chunk_count
    finally:
        db.close()
