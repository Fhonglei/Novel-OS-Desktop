"""Phase 11 独立性能验收脚本。

用法（必须在 backend 目录运行）：
    .venv\\Scripts\\python.exe tests\\phase11_performance.py --output ..\\.tmp\\phase11-performance.json

脚本只创建临时 SQLite 项目，不读取 NOVEL_OS_DATA_DIR，也不调用网络、Provider 或模型。
"""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import statistics
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from database.connection import Database  # noqa: E402
from database.repositories import JobRepository  # noqa: E402
from database.search import search_chapters  # noqa: E402
from database.state_manager import StateManager, count_chinese_words, new_id  # noqa: E402
from database.migrations.runner import migrate  # noqa: E402
from services.context_builder import ContextBuilder  # noqa: E402
from services.project_archive_service import ProjectArchiveService  # noqa: E402

SEED = 1108
CHAPTERS = 100
BODY = "霜河城的钟声穿过长街，林烬在旧城门下记住了这段约定。"
REPEAT = 400


def timed(fn, repeats: int = 1):
    values = []
    result = None
    for _ in range(repeats):
        started = time.perf_counter()
        result = fn()
        values.append(time.perf_counter() - started)
    return result, values


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    output = Path(args.output).resolve()
    root = Path(tempfile.mkdtemp(prefix="phase11-", dir=ROOT.parent / ".tmp"))
    db = None
    try:
        db = Database(root / "novel_os.db")
        migrate(db)
        state = StateManager(db)
        project_id = state.create_project(title=f"Phase 11 合成小说 {SEED}")
        volume_id = state.create_volume(project_id=project_id, volume_number=1, title="合成卷")
        chapter_ids: list[str] = []
        total_words = 0
        for number in range(1, CHAPTERS + 1):
            chapter_id = state.create_chapter(volume_id=volume_id, chapter_number=number, title=f"第 {number} 章")
            content = (BODY + f"第{number}章。") * REPEAT
            state.save_chapter_content(chapter_id, content, source="import", source_detail="phase11 synthetic corpus")
            chapter_ids.append(chapter_id)
            total_words += count_chinese_words(content)

        # 至少一条可注入的 Canon，ContextBuilder 走真实 Repository + 组装路径。
        state.create_asset(
            project_id=project_id, asset_type="character", name="林烬",
            payload={}, status="canon", confirmed_by="import", origin="imported",
            reason="Phase 11 synthetic corpus",
        )
        builder = ContextBuilder(db)
        tracemalloc.start()
        _, context_times = timed(lambda: builder.build(chapter_id=chapter_ids[-1], persist=False, use_cache=False), repeats=5)
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        search_cases = {
            "long_keyword": "霜河城",
            "short_keyword": "林烬",
            "no_result": "不存在的三字词",
            "cross_chapter": "约定",
        }
        search_times: dict[str, list[float]] = {}
        search_counts: dict[str, int] = {}
        for name, query in search_cases.items():
            hits, values = timed(lambda q=query: search_chapters(db, q, project_id=project_id, limit=50), repeats=5)
            search_times[name] = values
            search_counts[name] = len(hits)

        archive_service = ProjectArchiveService(db)
        export_result, export_times = timed(lambda: archive_service.export_project(project_id, root / "exports"))
        imported, import_times = timed(lambda: archive_service.import_archive(Path(export_result.path)))
        unfinished_before = JobRepository(db).list_unfinished()

        _, canon_times = timed(
            lambda: db.query_all("SELECT * FROM active_bible_assets WHERE project_id = ?", (project_id,)),
            repeats=5,
        )
        _, canon_times = timed(
            lambda: db.query_all("SELECT * FROM active_bible_assets WHERE project_id = ?", (project_id,)),
            repeats=5,
        )
        result = {
            "seed": SEED,
            "chapters": CHAPTERS,
            "chinese_char_count": total_words,
            "database_bytes": (root / "novel_os.db").stat().st_size,
            "context_seconds": {"min": min(context_times), "median": statistics.median(context_times), "max": max(context_times)},
            "search_seconds": {name: {"min": min(values), "median": statistics.median(values), "max": max(values)} for name, values in search_times.items()},
            "search_hit_counts": search_counts,
            "canon_query_seconds": {"min": min(canon_times), "median": statistics.median(canon_times), "max": max(canon_times)},
            "tracemalloc_peak_bytes": peak,
            "tracemalloc_note": "仅 Python tracemalloc 追踪峰值，不等于完整进程 RSS。",
            "export_seconds": export_times,
            "export_bytes": export_result.bytes,
            "import_seconds": import_times,
            "imported_project_id": imported.project_id,
            "unfinished_job_count": len(unfinished_before),
            "python": sys.version,
            "platform": platform.platform(),
            "database_integrity": db.integrity_check(),
            "foreign_key_violations": db.foreign_key_check(),
            "temporary_root": str(root),
        }
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    finally:
        if db is not None:
            db.close()
        # 输出文件在临时根外；无论成功失败都清除语料和数据库。
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
