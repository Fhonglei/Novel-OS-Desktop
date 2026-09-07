"""数据库测试的共享 fixture 与建数据辅助。

放在独立模块而不是 conftest.py：这些辅助函数需要被多个测试文件显式导入，
写成 fixture 反而绕。conftest.py 只放真正的 pytest fixture。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from database.connection import Database
from database.migrations.runner import migrate
from database.state_manager import new_id, utcnow_iso

#: 本进程的模板库路径。第一次要建库时跑一遍真迁移，之后的库都从它复制。
#:
#: 全量测试建 1119 个库，每个重跑 23 个迁移脚本要约 39ms，复制只要约 10ms
#: ——省下的是 30 多秒。这是纯 I/O 与 DDL 开销，跟被测逻辑无关。
#:
#: 每个进程重建一次，不跨进程缓存到磁盘：迁移脚本改了下次跑自动生效，
#: 不存在「模板过期但没人知道」这种状态。代价是每个 pytest 进程多 40ms。
_template: Path | None = None


def _template_db(basetemp: Path) -> Path:
    """拿到（必要时先建）本进程的模板库。"""
    global _template
    if _template is not None and _template.is_file():
        return _template

    # 放 basetemp 根下：pytest.ini 把它钉在 D:/Novel-OS-Desktop/.tmp/pytest，
    # 而各测试的 tmp_path 是它的子目录。落在这里才不会跑到 C 盘去。
    path = basetemp / "_schema_template.db"
    db = Database(path)
    try:
        migrate(db)
    finally:
        # close() 会 checkpoint WAL 并清掉 -wal/-shm 旁文件。
        # 不 close 就复制会漏掉还在 WAL 里的内容，拿到一个缺表的库。
        db.close()
    _template = path
    return path


def make_test_db(tmp_path: Path, name: str = "test.db", *, fresh: bool = False) -> Database:
    """建一个跑完全部迁移的临时数据库。

    测试绝不能碰真实的 D:\\Novel-OS-Desktop-Data\\novel_os.db。

    默认从本进程的模板库复制（见 `_template`），得到的库与真跑一遍迁移的库
    在表、索引、种子数据、`schema_migrations` 行上完全一致。

    `fresh=True` 强制真跑一遍迁移。被测对象**就是**迁移机制本身时要用它
    ——那种测试断言的是「跑迁移会得到什么」，拿一个复制品来断言等于换了题目。
    """
    target = tmp_path / name
    target.parent.mkdir(parents=True, exist_ok=True)

    if fresh or target.exists():
        # 目标已存在时绝不复制：这个函数一直兼着「打开一个已有的库」用
        # （备份恢复的测试拿它重开刚替换出来的库），复制会把那个库整个覆盖掉。
        #
        # 旧实现是 Database(path) + migrate()，对已应用完的库是无操作，所以那种
        # 用法一直是对的。这条分支保住它——覆盖一个已存在的库对任何调用方都不是
        # 想要的结果，而且表现出来是「数据莫名其妙没了」，极难往建库函数上想。
        db = Database(target)
        migrate(db)
        return db

    try:
        shutil.copyfile(_template_db(tmp_path.parent), target)
    except OSError:
        # 复制不成就退回真跑迁移。这里宁可慢也不能让测试因为
        # 一个纯提速手段而失败——那种失败会把人引向完全错误的方向。
        db = Database(target)
        migrate(db)
        return db
    return Database(target)


def make_project(db: Database, *, title: str = "测试小说", **overrides: Any) -> str:
    """建一个项目，返回 project_id。"""
    project_id = new_id()
    now = utcnow_iso()
    fields: dict[str, Any] = {
        "project_id": project_id,
        "title": title,
        "genre": "default",
        "chapter_target_words": 3000,
        "chapter_word_tolerance": 0.20,
        "created_at": now,
        "updated_at": now,
    }
    fields.update(overrides)

    columns = ", ".join(fields)
    placeholders = ", ".join("?" for _ in fields)
    db.execute(f"INSERT INTO projects ({columns}) VALUES ({placeholders})", list(fields.values()))
    return project_id


def make_volume(db: Database, project_id: str, *, number: int = 1, title: str = "第一卷") -> str:
    volume_id = new_id()
    now = utcnow_iso()
    db.execute(
        """
        INSERT INTO volumes (volume_id, project_id, volume_number, title, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (volume_id, project_id, number, title, now, now),
    )
    return volume_id


def make_chapter(
    db: Database,
    project_id: str,
    volume_id: str,
    *,
    number: int = 1,
    title: str | None = None,
    content: str = "",
    status: str = "planned",
) -> str:
    chapter_id = new_id()
    now = utcnow_iso()
    db.execute(
        """
        INSERT INTO chapters
            (chapter_id, volume_id, project_id, chapter_number, title,
             content, word_count, status, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (chapter_id, volume_id, project_id, number, title or f"第 {number} 章",
         content, len(content), status, now, now),
    )
    return chapter_id


def make_asset(
    db: Database,
    project_id: str,
    *,
    asset_type: str = "character",
    name: str = "林烬",
    payload: dict[str, Any] | None = None,
    status: str = "candidate",
    tags: list[str] | None = None,
) -> str:
    """直接插资产，绕过 State Manager。

    仅用于搭建测试前置状态。测试 State Manager 本身时要走它的方法。
    """
    asset_id = new_id()
    now = utcnow_iso()
    db.execute(
        """
        INSERT INTO bible_assets
            (asset_id, project_id, asset_type, name, payload, status, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (asset_id, project_id, asset_type, name,
         json.dumps(payload or {}, ensure_ascii=False), status, now, now),
    )
    if tags:
        db.execute_many(
            "INSERT OR IGNORE INTO asset_tags (asset_id, tag) VALUES (?, ?)",
            [(asset_id, tag) for tag in tags],
        )
    return asset_id


def make_job(
    db: Database,
    project_id: str,
    *,
    chapter_id: str | None = None,
    job_type: str = "chapter_generate",
    status: str = "running",
    thread_id: str | None = None,
) -> tuple[str, str]:
    """建一个任务，返回 (job_id, thread_id)。"""
    job_id = new_id()
    thread = thread_id or new_id()
    now = utcnow_iso()
    db.execute(
        """
        INSERT INTO jobs
            (job_id, project_id, chapter_id, job_type, status, thread_id, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (job_id, project_id, chapter_id, job_type, status, thread, now, now),
    )
    return job_id, thread
