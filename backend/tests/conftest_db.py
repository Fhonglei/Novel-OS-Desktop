"""数据库测试的共享 fixture 与建数据辅助。

放在独立模块而不是 conftest.py：这些辅助函数需要被多个测试文件显式导入，
写成 fixture 反而绕。conftest.py 只放真正的 pytest fixture。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from database.connection import Database
from database.migrations.runner import migrate
from database.state_manager import new_id, utcnow_iso


def make_test_db(tmp_path: Path, name: str = "test.db") -> Database:
    """建一个跑完全部迁移的临时数据库。

    测试绝不能碰真实的 D:\\Novel-OS-Desktop-Data\\novel_os.db。
    """
    db = Database(tmp_path / name)
    migrate(db)
    return db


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
