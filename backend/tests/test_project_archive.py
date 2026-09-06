from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from database.connection import Database
from database.state_manager import StateManager
from services.backup_service import BackupService
from services.project_archive_service import ProjectArchiveService
from schemas.project_archive import ArchiveSecurityError, ArchiveValidationError
from tests.conftest_db import make_asset, make_chapter, make_project, make_test_db, make_volume


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    try:
        yield database
    finally:
        database.close()


def _project(db):
    project_id = make_project(db, title="导出测试")
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, content="正文一：月光下的旧城。", status="planned")
    StateManager(db).save_chapter_content(chapter_id, "正文一：月光下的旧城。", source="user")
    make_asset(db, project_id, name="林烬", payload={}, status="candidate")
    return project_id, chapter_id


def test_project_archive_round_trip_preserves_content_and_creates_new_project(db):
    project_id, chapter_id = _project(db)
    service = ProjectArchiveService(db)
    result = service.export_project(project_id, db.path.parent / "exports")

    bundle = service.inspect_archive(Path(result.path))
    imported = service.import_archive(Path(result.path))

    assert imported.project_id != project_id
    assert bundle.manifest.table_counts["chapters"] == 1
    row = db.query_one("SELECT content FROM chapters WHERE chapter_id != ?", (chapter_id,))
    assert row["content"] == "正文一：月光下的旧城。"
    assert db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE project_id = ?", (imported.project_id,)) == 1


def test_dismissed_jobs_stay_dismissed_after_round_trip(db):
    """划掉过的任务在导入端仍然是划掉状态，不重新爬回待办。

    只靠表清单那条守卫不够：清单一致只保证「导出端与导入端说的是同一批表」，
    不保证这张表的行真的走过去了、且 job_id 被重映射到了新 job 上。
    映射错的表现很隐蔽——导入成功，但那条划掉标记指向旧 job，于是新项目的
    待办里失败任务原样复活，用户得把同一批再划一遍。
    """
    from database.job_store import JobStore
    from schemas.jobs import JobStatus

    project_id, _chapter_id = _project(db)
    store = JobStore(db)
    job = store.create(project_id=project_id, job_type="chapter_generate")
    store.transition(job["job_id"], JobStatus.RUNNING)
    store.transition(job["job_id"], JobStatus.FAILED, error_detail="工作流异常：测试用")
    store.dismiss(job["job_id"])

    service = ProjectArchiveService(db)
    result = service.export_project(project_id, db.path.parent / "exports")
    bundle = service.inspect_archive(Path(result.path))
    assert bundle.manifest.table_counts["job_dismissals"] == 1

    imported = service.import_archive(Path(result.path))

    # 新项目里那条 job 必须存在，且它自己有一条划掉标记（不是指向旧 job 的）。
    new_job_id = db.query_scalar(
        "SELECT job_id FROM jobs WHERE project_id = ?", (imported.project_id,)
    )
    assert new_job_id is not None and new_job_id != job["job_id"]
    assert db.query_scalar(
        "SELECT COUNT(*) FROM job_dismissals WHERE job_id = ?", (new_job_id,)
    ) == 1


def test_export_and_import_table_sets_are_identical(db):
    """导出的表集合必须与导入端要求的集合完全一致。

    ## 这条守卫存在的理由

    `StateManager.import_project_archive` 用 `set(tables) != required` **严格
    相等**校验。所以加一张表时：

    - 只改导出端 → 导入直接失败，而错误只说「导入数据不完整」，
      看不出是哪张表多了；
    - 只改导入端 → 导出少那张表，用户的数据在导出时静默丢掉，
      而这要等到他真的去导入才可能发现。

    两种都是数据层面的事故，且都不会在别处报错。加 `chapter_goal_items`
    （迁移 014）时就踩到了第一种。
    """
    from database.state_manager import StateManager as _SM
    import inspect

    source = inspect.getsource(_SM.import_project_archive)
    # `required` 是方法体里的字面量集合，从源码里取出来比复制一份更可靠：
    # 复制一份的话，两边同时改错就一起绿了。
    start = source.index("required = {")
    end = source.index("}", start)
    body = source[start + len("required = {"):end]
    #
    # 必须**先按行剥注释、再拼成一行**，顺序不能颠倒。
    #
    # 原实现是先 `replace("\n", " ")` 再按逗号切，然后丢掉以 `#` 开头的片段。
    # 那样做的话，注释里的中文逗号不切分（它不是 ASCII 逗号），于是
    # 「注释行 + 紧跟其后的表名」会被并成同一个片段，而那个片段以 `#` 开头，
    # 整块被丢掉——**表名跟着注释一起消失**。
    #
    # 后果比漏掉一张表更糟：守卫会报「只在导出端多了 X」，把矛头指向导出端。
    # 照着那句提示去 TABLE_ORDER 里删掉 X，测试就绿了，而导出从此真的少一张表。
    # 迁移幂等那条守卫早就写明了同一件事（「必须先剥掉 `--` 注释再判断」），
    # 这里补上。
    statements = "\n".join(line.split("#", 1)[0] for line in body.splitlines())
    required = {
        piece.strip().strip('"').strip("'")
        for piece in statements.replace("\n", " ").split(",")
        if piece.strip()
    }

    from services.project_archive_service import EXCLUDED_ENTITIES, TABLE_ORDER

    assert set(TABLE_ORDER) == required, (
        "导出端 TABLE_ORDER 与导入端 required 不一致。\n"
        f"只在导出端：{sorted(set(TABLE_ORDER) - required)}\n"
        f"只在导入端：{sorted(required - set(TABLE_ORDER))}"
    )

    # 顺带确认每张库表都被明确表态过：要么导出，要么在 EXCLUDED_ENTITIES 里
    # 写明为什么不导出。少表态一张，就会有数据在导出时无声消失。
    tables = {
        str(row["name"])
        for row in db.query_all(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%'"
        )
    }
    # FTS5 影子表与迁移版本表不是项目数据。
    infrastructure = {
        name for name in tables
        if name.startswith("chapters_fts") or name == "schema_migrations"
    }
    undeclared = tables - infrastructure - set(TABLE_ORDER) - set(EXCLUDED_ENTITIES)
    assert not undeclared, (
        f"这些表既不在导出清单里，也没写明为什么不导出：{sorted(undeclared)}。"
        "在 TABLE_ORDER 里加上它，或者在 EXCLUDED_ENTITIES 里写明理由。"
    )


def test_goal_items_survive_export_and_import(db):
    """章节目标清单要能跟着项目走。

    它是用户写下的计划，不是可重建的派生数据——导出时丢掉就真的没了。
    """
    project_id, chapter_id = _project(db)
    state = StateManager(db)
    first = state.add_goal_item(chapter_id, "主角进入魔域")
    state.add_goal_item(chapter_id, "埋下大战线索")
    state.update_goal_item(first, done=True)

    service = ProjectArchiveService(db)
    result = service.export_project(project_id, db.path.parent / "exports")
    imported = service.import_archive(Path(result.path))

    rows = db.query_all(
        """
        SELECT text, done FROM chapter_goal_items
        WHERE chapter_id IN (SELECT chapter_id FROM chapters WHERE project_id = ?)
        ORDER BY position
        """,
        (imported.project_id,),
    )
    assert [(row["text"], row["done"]) for row in rows] == [
        ("主角进入魔域", 1), ("埋下大战线索", 0),
    ]


def test_archive_rejects_zip_slip_without_writing(tmp_path: Path, db):
    path = tmp_path / "evil.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("../outside.json", "{}")
    with pytest.raises(ArchiveSecurityError, match="不安全"):
        ProjectArchiveService(db).inspect_archive(path)
    assert not (tmp_path.parent / "outside.json").exists()


def test_archive_rejects_unknown_format(tmp_path: Path, db):
    path = tmp_path / "bad.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"format": "other"}))
    with pytest.raises(ArchiveValidationError, match="manifest"):
        ProjectArchiveService(db).inspect_archive(path)


def test_import_failure_rolls_back_target_project(db):
    project_id, _ = _project(db)
    service = ProjectArchiveService(db)
    result = service.export_project(project_id, db.path.parent / "exports")
    bundle = service.inspect_archive(Path(result.path))
    bundle.tables["chapters"][0]["volume_id"] = "missing-volume"
    with pytest.raises(Exception):
        StateManager(db).import_project_archive(bundle.tables)
    assert db.query_scalar("SELECT COUNT(*) FROM projects") == 1




def test_restore_active_database_replaces_atomically_and_reopens_from_callback(db):
    project_id, _ = _project(db)
    service = BackupService(db, db.path.parent / "backups")
    metadata = service.create_restore_point(label="可恢复")
    db.execute("DELETE FROM projects WHERE project_id = ?", (project_id,))
    reopened = []

    def after_replace(path):
        reopened.append(make_test_db(path.parent, name=path.name))

    result = service.restore_active_database(str(metadata["backup_id"]), after_replace=after_replace)
    assert result["status"] == "completed"
    assert len(reopened) == 1
    assert reopened[0].query_scalar("SELECT COUNT(*) FROM projects WHERE project_id = ?", (project_id,)) == 1
    reopened[0].close()
    assert db.path.exists()
    assert not list((db.path.parent / "backups").glob("restore-guard-*.db"))


def test_restore_failure_before_replace_leaves_active_database_and_cleans_temp(db):
    project_id, _ = _project(db)
    service = BackupService(db, db.path.parent / "backups")
    metadata = service.create_restore_point(label="失败测试")
    with pytest.raises(Exception, match="恢复失败"):
        service.restore_active_database(str(metadata["backup_id"]), before_close=lambda: (_ for _ in ()).throw(RuntimeError("模拟关闭失败")))
    assert db.query_scalar("SELECT COUNT(*) FROM projects WHERE project_id = ?", (project_id,)) == 1
    assert not list(db.path.parent.glob("*.restore"))


def test_restore_after_replace_failure_rolls_back_guard_and_cleans_files(db):
    project_id, _ = _project(db)
    service = BackupService(db, db.path.parent / "backups")
    metadata = service.create_restore_point(label="回退测试")
    db.execute("UPDATE projects SET title = ? WHERE project_id = ?", ("替换前状态", project_id))
    callbacks: list[str] = []

    def after_replace(_: Path) -> None:
        callbacks.append("replace")
        raise RuntimeError("模拟重连失败")

    def after_rollback(path: Path) -> None:
        callbacks.append("rollback")
        reopened = make_test_db(path.parent, name=path.name)
        try:
            assert reopened.query_scalar("SELECT title FROM projects WHERE project_id = ?", (project_id,)) == "替换前状态"
        finally:
            reopened.close()

    with pytest.raises(Exception, match="恢复失败"):
        service.restore_active_database(
            str(metadata["backup_id"]), after_replace=after_replace, after_rollback=after_rollback
        )
    assert callbacks == ["replace", "rollback"]
    assert not list((db.path.parent / "backups").glob("restore-guard-*.db"))
    assert not list(db.path.parent.glob("*.restore"))
