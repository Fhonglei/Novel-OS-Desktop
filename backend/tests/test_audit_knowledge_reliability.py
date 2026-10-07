"""审查 K1–K7 与待验证并发问题的跨服务回归；仅使用 D 盘隔离数据。"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace
import sys

import pytest

from database.state_manager import StateManager, new_id, utcnow_iso
from database.connection import Database
from services.backup_service import BackupError, BackupService
from services.knowledge_service import KnowledgeService
from services.memory_service import MemoryService
from services.project_archive_service import ProjectArchiveService
from services.project_service import ProjectService
from services.setting_import_service import SettingImportError, SettingImportService
from services.vector_index import ChromaVectorIndex, DeterministicHashEmbedding, LazyVectorIndex
from tests.conftest_db import make_asset, make_chapter, make_project, make_test_db, make_volume


@pytest.fixture
def db(tmp_path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


class Index:
    def __init__(self, name="novel_os_derived"):
        self.collection_name = name
        self.rows = {}
        self.fail_delete = False

    def upsert(self, *, project_id, source_type, source_id, text):
        self.rows[(project_id, source_id)] = text

    def delete(self, *, project_id, source_type, source_id):
        if self.fail_delete:
            raise OSError("模拟索引暂时占用")
        self.rows.pop((project_id, source_id), None)

    def delete_from_collection(self, collection_name, **kwargs):
        # 与真实 Chroma 一致：不存在的旧集合删除成功，不留下永久清理任务。
        if collection_name == self.collection_name:
            self.delete(**kwargs)


def knowledge(db, tmp_path, *, index=None, router=None):
    return KnowledgeService(db, knowledge_dir=tmp_path / "knowledge", vector_index=index,
                            embedding=SimpleNamespace(bound=True), embedding_router=router)


def add_model(db, wire, dimensions=8):
    provider_id, config_id, now = new_id(), new_id(), utcnow_iso()
    db.execute("INSERT INTO model_providers (provider_id, provider_type, display_name, base_url, enabled, created_at, updated_at) "
               "VALUES (?, 'openai_compatible', '隔离服务', 'http://127.0.0.1:19199', 1, ?, ?)", (provider_id, now, now))
    db.execute("INSERT INTO model_configs (model_config_id, provider_id, model_name, display_name, context_window, supports_structured, "
               "supports_streaming, supports_embedding, embedding_dimensions, enabled, created_at, updated_at) "
               "VALUES (?, ?, ?, ?, 8192, 0, 0, 1, ?, 1, ?, ?)", (config_id, provider_id, wire, wire, dimensions, now, now))
    return config_id


def test_restore_guard_survives_failed_replacement_and_rollback(db, monkeypatch):
    import services.backup_service as module
    project = make_project(db, title="旧状态")
    service = BackupService(db, db.path.parent / "backups")
    point = service.create_restore_point()
    db.execute("UPDATE projects SET title = '尚未备份的新稿' WHERE project_id = ?", (project,))
    original = module.os.replace
    attempts = []

    def failing_replace(source, target):
        if str(target) == str(db.path.resolve()):
            attempts.append(str(source))
            if len(attempts) == 2:
                raise PermissionError("模拟 Windows 文件占用")
        return original(source, target)

    monkeypatch.setattr(module.os, "replace", failing_replace)
    with pytest.raises(BackupError, match="恢复前数据库已保留"):
        service.restore_active_database(str(point["backup_id"]), after_replace=lambda _: (_ for _ in ()).throw(RuntimeError("接线失败")))
    guards = list((db.path.parent / "backups").glob("restore-guard-*.db"))
    assert len(guards) == 1
    restored = make_test_db(guards[0].parent, name=guards[0].name)
    try:
        assert restored.query_scalar("SELECT title FROM projects WHERE project_id = ?", (project,)) == "尚未备份的新稿"
    finally:
        restored.close()


def test_first_replace_failure_reopens_unchanged_database(db, monkeypatch):
    import services.backup_service as module
    project = make_project(db, title="恢复前")
    service = BackupService(db, db.path.parent / "backups")
    point = service.create_restore_point()
    db.execute("UPDATE projects SET title = '当前稿' WHERE project_id = ?", (project,))
    original = module.os.replace
    reopened = []

    def deny_active(source, target):
        if str(target) == str(db.path.resolve()):
            raise PermissionError("模拟原子替换失败")
        return original(source, target)

    monkeypatch.setattr(module.os, "replace", deny_active)
    with pytest.raises(BackupError, match="恢复失败"):
        service.restore_active_database(str(point["backup_id"]), after_rollback=lambda path: reopened.append(make_test_db(path.parent, path.name)))
    assert len(reopened) == 1
    try:
        assert reopened[0].query_scalar("SELECT title FROM projects WHERE project_id = ?", (project,)) == "当前稿"
    finally:
        reopened[0].close()


@pytest.mark.skipif(sys.platform != "win32", reason="验证 Windows 文件共享删除锁")
def test_restore_real_windows_file_lock_reopens_original_sqlite(db):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    project = make_project(db, title="还原点正文")
    service = BackupService(db, db.path.parent / "backups")
    point = service.create_restore_point()
    db.execute("UPDATE projects SET title = '恢复前最新正文' WHERE project_id = ?", (project,))
    handle = None
    reopened = []

    def close_and_lock():
        nonlocal handle
        db.close()
        # 允许读写但不共享删除权限，让真正的 os.replace 遇到 Windows 占用。
        handle = kernel.CreateFileW(str(db.path), 0x80000000, 3, None, 3, 0, None)
        assert handle != wintypes.HANDLE(-1).value, ctypes.get_last_error()

    def release_lock():
        nonlocal handle
        if handle is not None:
            kernel.CloseHandle(handle)
            handle = None

    try:
        with pytest.raises(BackupError, match="恢复失败"):
            service.restore_active_database(str(point["backup_id"]), before_close=close_and_lock,
                before_rollback=release_lock, after_rollback=lambda path: reopened.append(Database(path)))
        assert len(reopened) == 1
        assert reopened[0].query_scalar("SELECT title FROM projects WHERE project_id = ?", (project,)) == "恢复前最新正文"
        assert reopened[0].integrity_check() == []
    finally:
        release_lock()
        for connection in reopened:
            connection.close()


def test_archive_rebuilds_chunks_keeps_evidence_and_owns_no_source_file(db, tmp_path):
    project = make_project(db)
    index = Index()
    service = knowledge(db, tmp_path, index=index)
    document = service.import_document(project_id=project, filename="资料.md", raw="渡口有三座石塔。".encode(), category="external").document
    source = db.query_scalar("SELECT stored_path FROM knowledge_documents WHERE document_id = ?", (document.document_id,))
    asset = make_asset(db, project, name="石塔")
    now = utcnow_iso()
    db.execute("INSERT INTO bible_asset_history (history_id, asset_id, change_type, new_payload, new_status, changed_by, reason, changed_at) "
               "VALUES (?, ?, 'create', '{}', 'candidate', 'user', ?, ?)",
               (new_id(), asset, "原文依据：渡口有三座石塔；来源：资料.md", now))
    archives = ProjectArchiveService(db)
    exported = archives.export_project(project, tmp_path / "exports")
    imported = archives.import_archive(Path(exported.path))
    copied = db.query_one("SELECT * FROM knowledge_documents WHERE project_id = ?", (imported.project_id,))
    assert copied["stored_path"] == ""
    assert db.query_scalar("SELECT COUNT(*) FROM knowledge_chunks WHERE document_id = ? AND index_status = 'pending'", (copied["document_id"],)) > 0
    assert service.index_document(copied["document_id"])[0] > 0
    history = db.query_one("SELECT h.* FROM bible_asset_history h JOIN bible_assets a ON a.asset_id = h.asset_id WHERE a.project_id = ?", (imported.project_id,))
    assert history["changed_by"] == "user"
    assert "原文依据：渡口有三座石塔" in history["reason"]
    service.delete_document(copied["document_id"])
    assert (tmp_path / "knowledge" / source).is_file()


def test_old_shared_archive_path_is_never_deleted(db, tmp_path):
    first, second = make_project(db), make_project(db)
    service = knowledge(db, tmp_path)
    original = service.import_document(project_id=first, filename="原件.txt", raw="资料原件".encode()).document
    copied = service.import_document(project_id=second, filename="副本.txt", raw="资料副本".encode()).document
    path = db.query_scalar("SELECT stored_path FROM knowledge_documents WHERE document_id = ?", (original.document_id,))
    db.execute("UPDATE knowledge_documents SET stored_path = ? WHERE document_id = ?", (path, copied.document_id))
    assert not service.delete_document(copied.document_id).removed_file
    assert (tmp_path / "knowledge" / path).is_file()


def test_library_move_clears_old_vectors_and_reindexes_target(db, tmp_path):
    project, custom_index, global_index = make_project(db), Index("custom_old"), Index()
    config = add_model(db, "embedding-a")
    router = SimpleNamespace(index_for=lambda p, lib: custom_index if lib == library.library_id else None,
                             embedding_for=lambda *_: SimpleNamespace(bound=True))
    service = knowledge(db, tmp_path, index=global_index, router=router)
    library = service.create_library(project_id=project, name="历史参考")
    service.set_library_embedding(project_id=project, library_id=library.library_id, model_config_id=config)
    doc = service.import_document(project_id=project, filename="资料.txt", raw="只用于参考的旧城街巷。".encode(), category=library.library_id).document
    assert custom_index.rows
    service.delete_library(project_id=project, library_id=library.library_id)
    assert not custom_index.rows
    assert not db.query_scalar("SELECT COUNT(*) FROM knowledge_library_embeddings WHERE project_id = ?", (project,))
    assert db.query_scalar("SELECT category FROM knowledge_documents WHERE document_id = ?", (doc.document_id,)) == "external"
    assert service.list_chunks(doc.document_id)[0].index_status == "pending"
    assert service.index_document(doc.document_id)[0] > 0
    assert global_index.rows


def test_deleted_document_cleanup_is_durable_and_retryable(db, tmp_path):
    project, index = make_project(db), Index("bound_collection")
    service = knowledge(db, tmp_path, index=index)
    doc = service.import_document(project_id=project, filename="资料.txt", raw="需要清理的资料。".encode()).document
    index.fail_delete = True
    service.delete_document(doc.document_id)
    assert db.query_scalar("SELECT COUNT(*) FROM knowledge_documents") == 0
    assert db.query_scalar("SELECT COUNT(*) FROM knowledge_vector_cleanup WHERE last_error IS NOT NULL") == 1
    index.fail_delete = False
    service._index_for_library(project, "external")
    assert not index.rows
    assert db.query_scalar("SELECT COUNT(*) FROM knowledge_vector_cleanup") == 0


def test_real_collections_library_move_and_document_delete(db, tmp_path):
    project = make_project(db)
    old = ChromaVectorIndex(tmp_path / "chroma", embedding=DeterministicHashEmbedding(dim=8),
                            collection_name="test_library_old")
    target = ChromaVectorIndex(tmp_path / "chroma", embedding=DeterministicHashEmbedding(dim=13),
                               collection_name="test_library_target")
    try:
        config = add_model(db, "library-embedding")
        router = SimpleNamespace(index_for=lambda p, lib: old if lib == library.library_id else None,
                                 embedding_for=lambda *_: SimpleNamespace(bound=True))
        service = knowledge(db, tmp_path, index=target, router=router)
        library = service.create_library(project_id=project, name="迁移资料")
        service.set_library_embedding(project_id=project, library_id=library.library_id, model_config_id=config)
        document = service.import_document(project_id=project, filename="迁移.txt", raw="旧城有一处码头。".encode(),
                                           category=library.library_id).document
        assert old.count(project_id=project) > 0
        service.delete_library(project_id=project, library_id=library.library_id)
        assert old.count(project_id=project) == 0
        assert service.index_document(document.document_id)[0] > 0
        assert target.search(project_id=project, query="码头")
        service.delete_document(document.document_id)
        assert target.count(project_id=project) == 0
        assert db.query_scalar("SELECT COUNT(*) FROM knowledge_vector_cleanup") == 0
    finally:
        old.close()
        target.close()


def test_first_route_cleans_real_legacy_vectors_even_when_chunk_is_pending(db, tmp_path):
    project = make_project(db)
    legacy = ChromaVectorIndex(tmp_path / "chroma", embedding=DeterministicHashEmbedding(dim=8))
    current = ChromaVectorIndex(tmp_path / "chroma", embedding=DeterministicHashEmbedding(dim=13),
                                collection_name="test_new_identity")
    try:
        service = knowledge(db, tmp_path, index=legacy)
        document = service.import_document(project_id=project, filename="旧资料.txt", raw="升级前的资料。".encode()).document
        assert legacy.count(project_id=project) > 0
        # 模拟升级后先失效、但旧库尚未登记路由；pending 不能证明旧向量不存在。
        db.execute("DELETE FROM knowledge_index_routes WHERE project_id = ?", (project,))
        db.execute("UPDATE knowledge_chunks SET index_status = 'pending' WHERE document_id = ?", (document.document_id,))
        upgraded = knowledge(db, tmp_path, index=current)
        assert upgraded.index_document(document.document_id)[0] > 0
        assert legacy.count(project_id=project) == 0
        assert current.count(project_id=project) > 0
        assert db.query_scalar("SELECT COUNT(*) FROM knowledge_vector_cleanup") == 0
    finally:
        legacy.close()
        current.close()


@pytest.mark.parametrize("dimensions", [8, 13])
def test_same_and_different_dimension_model_switch_use_new_collection(tmp_path, dimensions):
    class LocalEmbedding:
        bound = True
        wire, dim = "first", 8

        def resolution(self):
            return SimpleNamespace(resolved_model=SimpleNamespace(model_config_id="same-config", provider_id="local",
                base_url="http://127.0.0.1:19199", wire_model_id=self.wire, embedding_dimensions=self.dim))

        def __call__(self, input):
            return DeterministicHashEmbedding(dim=self.dim)(input)

    embedding = LocalEmbedding()
    index = LazyVectorIndex(indexes_dir=tmp_path / "indexes", embedding=embedding)
    try:
        index.upsert(project_id="project", source_type="chapter", source_id="old", text="旧向量")
        old_name = index.collection_name
        embedding.wire, embedding.dim = "second", dimensions
        assert index.collection_name != old_name
        assert index.count(project_id="project") == 0
        index.upsert(project_id="project", source_type="chapter", source_id="new", text="新向量")
        assert [item.source_id for item in index.search(project_id="project", query="新向量")] == ["new"]
        assert index._indexes[old_name].count(project_id="project") == 1
    finally:
        index.close()


def test_model_switch_invalidates_all_projects_and_waits_for_all_rebuilds(db, tmp_path):
    memory = MemoryService(db, indexes_dir=tmp_path / "indexes")
    first, second = add_model(db, "first"), add_model(db, "second")
    projects = [make_project(db), make_project(db)]
    for project in projects:
        make_chapter(db, project, make_volume(db, project), content="正式正文", status="committed")
    memory.bind(first)
    db.execute("UPDATE vector_outbox SET status = 'done'")
    memory.write_fingerprint(wire_model_id="first", dimensions=8)
    previous = memory._read_fingerprint()
    memory.bind(second)
    assert {row["project_id"] for row in db.query_all("SELECT DISTINCT project_id FROM vector_outbox WHERE status = 'pending'")} == set(projects)
    db.execute("UPDATE vector_outbox SET status = 'done' WHERE project_id = ?", (projects[0],))
    memory.write_fingerprint(wire_model_id="second", dimensions=8)
    assert memory._read_fingerprint() == previous
    db.execute("UPDATE vector_outbox SET status = 'done'")
    memory.write_fingerprint(wire_model_id="second", dimensions=8)
    assert memory._read_fingerprint()["identity"] != previous["identity"]


def test_setting_import_concurrent_service_instances_call_extractor_once(db):
    entered, release = Event(), Event()
    calls = []

    def extract(**kwargs):
        calls.append(kwargs)
        entered.set()
        assert release.wait(5)
        return SimpleNamespace(created=[], skipped=[], open_questions=[])

    project = make_project(db)
    first = SettingImportService(db, extraction=SimpleNamespace(extract_from_text=extract))
    other_connection = Database(db.path)
    second = SettingImportService(other_connection, extraction=SimpleNamespace(extract_from_text=extract))
    session = first.create_session(project_id=project, source_text="城外有一条河流。")
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            work = pool.submit(first.run_chunk, session.session_id)
            assert entered.wait(5)
            try:
                with pytest.raises(SettingImportError, match="正在处理"):
                    second.run_chunk(session.session_id)
                with pytest.raises(SettingImportError, match="正在处理"):
                    second.delete_session(session.session_id)
            finally:
                release.set()
            assert work.result(timeout=5).pending_count == 0
    finally:
        other_connection.close()
    assert len(calls) == 1
    assert first.get_session(session.session_id).chunks[0].status.value == "skipped"


def test_version_restore_serializes_autosave_and_keeps_original_draft(db, monkeypatch):
    project = make_project(db)
    chapter = make_chapter(db, project, make_volume(db, project))
    state = StateManager(db)
    state.save_chapter_content(chapter, "历史正文", source="user")
    version = db.query_scalar("SELECT version_id FROM chapter_versions WHERE chapter_id = ?", (chapter,))
    state.save_chapter_draft(chapter, "恢复前未保存成版本的草稿")
    service = ProjectService(db)
    entered, release, save_started = Event(), Event(), Event()
    original = service._state.snapshot_chapter_text_as_version

    def snapshot(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    def autosave():
        save_started.set()
        state.save_chapter_draft(chapter, "并发自动保存的最新稿")

    monkeypatch.setattr(service._state, "snapshot_chapter_text_as_version", snapshot)
    with ThreadPoolExecutor(max_workers=2) as pool:
        restoring = pool.submit(service.restore_chapter_version, chapter, version)
        assert entered.wait(5)
        saving = pool.submit(autosave)
        assert save_started.wait(5)
        try:
            assert not saving.done(), "恢复保护区内的自动保存应等待事务，而非被稍后的恢复覆盖"
        finally:
            release.set()
        restoring.result(timeout=5)
        saving.result(timeout=5)
    assert db.query_scalar("SELECT draft_content FROM chapters WHERE chapter_id = ?", (chapter,)) == "并发自动保存的最新稿"
    assert db.query_scalar("SELECT COUNT(*) FROM chapter_versions WHERE content = '恢复前未保存成版本的草稿'") == 1
    assert db.query_scalar("SELECT content FROM chapters WHERE chapter_id = ?", (chapter,)) == "历史正文"
