"""长篇工作台隔离基线；沿用 phase11_performance 的真实服务路径并扩展资料与循环读写。

在仓库根 source scripts/dev-env.ps1 后使用 backend/.venv/Scripts/python.exe 运行。
只在 .tmp 新建目录，保留结果便于复查；不读真实数据，不下载模型、不访问上游。
"""
from __future__ import annotations

import argparse
import ctypes
import gc
import hashlib
import json
import os
import platform
import statistics
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from database.connection import Database
from database.migrations.runner import migrate
from database.state_manager import StateManager
from database.search import search_chapters
from services.context_builder import ContextBuilder
from services.dashboard_service import DashboardService
from services.project_service import ProjectService
from services.project_archive_service import ProjectArchiveService
from services.backup_service import BackupService
from services.knowledge_service import KnowledgeService
from services.vector_index import ChromaVectorIndex, DeterministicHashEmbedding


def memory():
    """工作集包含本机扩展，tracemalloc 单独报告 Python 分配，两者不可混称。"""
    class Counters(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("faults", ctypes.c_ulong)] + [
            (name, ctypes.c_size_t) for name in (
                "peak_rss", "rss", "peak_paged", "paged", "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile")]
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    handle = ctypes.windll.kernel32.GetCurrentProcess
    handle.restype = ctypes.c_void_p
    get_info = ctypes.windll.psapi.GetProcessMemoryInfo
    get_info.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
    if not get_info(handle(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError()
    current, peak = tracemalloc.get_traced_memory() if tracemalloc.is_tracing() else (0, 0)
    return {"rss_bytes": counters.rss, "rss_peak_bytes": counters.peak_rss,
            "python_current_bytes": current, "python_peak_bytes": peak}


def digest(rows):
    return hashlib.sha256(json.dumps([list(row) for row in rows], ensure_ascii=False).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chapters", type=int, choices=(100, 500), required=True)
    parser.add_argument("--documents", type=int, default=100)
    parser.add_argument("--cycles", type=int, default=100)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    if args.documents < 1 or args.cycles < 1:
        parser.error("资料数和循环次数必须大于零。")
    scratch = (ROOT / ".tmp").resolve()
    output = Path(args.output).resolve()
    if not output.is_relative_to(scratch):
        raise ValueError("结果必须写到工作区 .tmp 内。")
    root = Path(tempfile.mkdtemp(prefix=f"long-{args.chapters}-", dir=scratch))
    os.environ["NOVEL_OS_DATA_DIR"] = str(root)
    os.environ["ANONYMIZED_TELEMETRY"] = "False"
    metrics = {}

    def measure(name, action, repeats=5):
        durations = []
        result = None
        for _ in range(repeats):
            start = time.perf_counter()
            result = action()
            durations.append(time.perf_counter() - start)
        ordered = sorted(durations)
        metrics[name] = {"samples": len(durations), "median_seconds": statistics.median(durations),
                         "p95_seconds": ordered[min(len(ordered) - 1, int(len(ordered) * .95))],
                         "max_seconds": max(durations)}
        print(name, metrics[name], flush=True)
        return result

    db = Database(root / "novel_os.db")
    migrate(db)
    state = StateManager(db)
    project = state.create_project(title=f"隔离基线{args.chapters}章")
    chapter_ids = []
    body = "霜河城的钟声穿过长街，林烬在旧城门下记住约定。" * 400

    def seed():
        volume = ""
        for number in range(1, args.chapters + 1):
            if number % 50 == 1:
                volume = state.create_volume(project_id=project, volume_number=(number - 1) // 50 + 1, title=f"合成卷{number}")
            cid = state.create_chapter(volume_id=volume, chapter_number=number, title=f"合成章{number}")
            text = f"第{number}章。" + body
            state.commit_chapter(cid, content=text, confirmed_by="user")
            chapter_ids.append(cid)
        state.create_asset(project_id=project, asset_type="character", name="林烬", payload={},
                           status="canon", confirmed_by="user", reason="隔离基线")
    measure("seed_chapters", seed, 1)
    # 摘要为合成数据，不运行摘要模型；通过现有 StateManager 的元数据写入入口。
    for cid in chapter_ids:
        state.save_chapter_summary(cid, "林烬抵达霜河城，记下旧城门的约定。")
    original = digest(db.query_all("SELECT chapter_number, content FROM chapters WHERE project_id = ? ORDER BY chapter_number", (project,)))
    embedding = DeterministicHashEmbedding(dim=64)
    index = ChromaVectorIndex(root / "indexes" / "chroma", embedding=embedding)
    port = SimpleNamespace(bound=True, resolution=lambda: None)
    knowledge = KnowledgeService(db, knowledge_dir=root / "knowledge", vector_index=index, embedding=port)
    docs = []

    def seed_docs():
        for number in range(args.documents):
            raw = (f"参考资料编号{number}。\n" + "霜河城的交通、粮食、水源与救援记录。" * 250).encode()
            imported = knowledge.import_document(project_id=project, filename=f"资料{number}.txt", raw=raw)
            docs.append(imported.document.document_id)
            if (number + 1) % 50 == 0:
                print("已索引资料", number + 1, flush=True)
    measure("import_documents", seed_docs, 1)
    chunks = db.query_scalar("SELECT COUNT(*) FROM knowledge_chunks WHERE project_id = ?", (project,))
    assert index.count(project_id=project) == chunks
    projects = ProjectService(db)
    builder = ContextBuilder(db, vector_index=index)
    dashboard = DashboardService(db)
    tree = lambda: [(v.volume_id, projects.list_chapters(v.volume_id)) for v in projects.list_volumes(project)]
    measure("directory_tree", tree)
    measure("dashboard", dashboard.build)
    measure("context_uncached", lambda: builder.build(chapter_id=chapter_ids[-1], persist=False, use_cache=False))
    measure("fts_search", lambda: search_chapters(db, "霜河城", project_id=project, limit=50))
    found = measure("knowledge_search", lambda: knowledge.search(project, "霜河城交通与水源", limit=5))
    assert found.available and found.hits
    tracemalloc.start()
    gc.collect()
    mem = [{"cycle": 0, **memory()}]
    cycle_times = []
    for number in range(args.cycles):
        start = time.perf_counter()
        cid = chapter_ids[number % len(chapter_ids)]
        draft = f"第{number}轮隔离草稿。" + body
        state.save_chapter_draft(cid, draft)
        assert projects.get_chapter(cid).draft_content == draft
        tree()
        dashboard.build()
        builder.build(chapter_id=cid, persist=False, use_cache=False)
        assert knowledge.search(project, f"霜河城参考{number % args.documents}", limit=5).hits
        cycle_times.append(time.perf_counter() - start)
        if (number + 1) % 10 == 0:
            gc.collect()
            mem.append({"cycle": number + 1, **memory()})
            print("cycle", number + 1, mem[-1], flush=True)
    tracemalloc.stop()
    assert original == digest(db.query_all("SELECT chapter_number, content FROM chapters WHERE project_id = ? ORDER BY chapter_number", (project,)))
    draft_hash = digest(db.query_all("SELECT chapter_number, draft_content FROM chapters WHERE project_id = ? ORDER BY chapter_number", (project,)))
    document_hash = digest(db.query_all("SELECT title, extracted_text FROM knowledge_documents WHERE project_id = ? ORDER BY title", (project,)))
    archive = ProjectArchiveService(db)
    exported = measure("project_export", lambda: archive.export_project(project, root / "exports"), 1)
    imported = measure("project_import", lambda: archive.import_archive(Path(exported.path)), 1)
    copied = digest(db.query_all("SELECT chapter_number, content FROM chapters WHERE project_id = ? ORDER BY chapter_number", (imported.project_id,)))
    assert copied == original
    assert draft_hash == digest(db.query_all("SELECT chapter_number, draft_content FROM chapters WHERE project_id = ? ORDER BY chapter_number", (imported.project_id,)))
    assert document_hash == digest(db.query_all("SELECT title, extracted_text FROM knowledge_documents WHERE project_id = ? ORDER BY title", (imported.project_id,)))
    assert db.query_scalar("SELECT COUNT(*) FROM knowledge_documents WHERE project_id = ?", (imported.project_id,)) == args.documents
    rebuilt_chunks = db.query_scalar("SELECT COUNT(*) FROM knowledge_chunks WHERE project_id = ?", (imported.project_id,))
    assert rebuilt_chunks == chunks
    def rebuild_imported():
        for row in db.query_all("SELECT document_id FROM knowledge_documents WHERE project_id = ?", (imported.project_id,)):
            ok, failed = knowledge.index_document(row["document_id"])
            assert failed == 0
    measure("imported_knowledge_index", rebuild_imported, 1)
    assert knowledge.search(imported.project_id, "霜河城交通", limit=5).hits
    state.set_project_visibility(project, True)
    backups = BackupService(db, root / "backups")
    point = measure("workspace_backup", backups.create_restore_point, 1)
    state.set_project_visibility(project, False)
    index.close()
    restored_holder = []
    def reopen(path):
        restored_holder.append(Database(path))
    measure("workspace_restore", lambda: backups.restore_active_database(str(point["backup_id"]), after_replace=reopen), 1)
    restored = restored_holder[0]
    assert ProjectService(restored).get_project(project).is_hidden
    assert original == digest(restored.query_all("SELECT chapter_number, content FROM chapters WHERE project_id = ? ORDER BY chapter_number", (project,)))
    assert draft_hash == digest(restored.query_all("SELECT chapter_number, draft_content FROM chapters WHERE project_id = ? ORDER BY chapter_number", (project,)))
    assert document_hash == digest(restored.query_all("SELECT title, extracted_text FROM knowledge_documents WHERE project_id = ? ORDER BY title", (project,)))
    assert not restored.integrity_check() and not restored.foreign_key_check()
    result = {"chapters": args.chapters, "documents": args.documents, "chunks": chunks,
              "body_characters_each": len(body), "cycles": args.cycles, "metrics": metrics,
              "cycle_seconds": {"median": statistics.median(cycle_times), "max": max(cycle_times),
                                "first_ten_median": statistics.median(cycle_times[:10]), "last_ten_median": statistics.median(cycle_times[-10:])},
              "memory_samples": mem, "database_bytes": restored.path.stat().st_size,
              "archive_bytes": exported.bytes, "corpus_sha256": original,
              "checks": {"formal_text_unchanged": True, "draft_readback": True, "archive_text_equal": True,
                         "imported_documents_reindexed": True, "restored_hidden_state": True,
                         "drafts_and_documents_hash_equal": True,
                         "sqlite_integrity": True, "foreign_keys": True},
              "python": sys.version, "platform": platform.platform(), "root": str(root),
              "limitations": "进程内真实服务调用，不含HTTP与浏览器渲染；确定性哈希向量仅验管线；短时循环不能证明无长期泄漏。"}
    restored.close()
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("结果：", output, flush=True)


if __name__ == "__main__":
    main()
