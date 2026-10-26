from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from database.connection import Database
from database.state_manager import CanonWriteError, StateManager
from services.backup_service import BackupService
from services.project_archive_service import ProjectArchiveService
from schemas.project_archive import ArchiveSecurityError, ArchiveValidationError
from tests.conftest_db import make_asset, make_chapter, make_job, make_project, make_test_db, make_volume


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


@pytest.mark.parametrize("source_status", ["pending", "confirmed", "rejected", "executed"])
@pytest.mark.parametrize("entrypoint", ["service", "state_manager"])
def test_imported_action_history_is_terminal_and_references_only_the_copy(db, source_status, entrypoint):
    from database.repositories.chat import ChatRepository
    from services.chat_action_service import ChatActionService

    project_id, chapter_id = _project(db)
    sm = StateManager(db)
    session_id = sm.create_chat_session(project_id=project_id, mode="chat")
    cards = [{"card_type": "save_as_plan", "title": "保留历史审批", "requires_confirmation": True,
              "payload": {"chapter_id": chapter_id, "content": "当时的计划内容。"}},
             {"card_type": "open_related_chapter", "title": "查看原有章节", "payload": {"target_id": chapter_id}}]
    sm.append_chat_message(session_id=session_id, role="assistant", content="旧对话记录", cards=cards)
    request_id = cards[0]["request_id"]
    if source_status in {"confirmed", "executed"}:
        sm.confirm_action_request(request_id)
    if source_status == "executed":
        sm.mark_action_request_executed(request_id, result_ref=chapter_id, result_note="历史操作已完成。")
    elif source_status == "rejected":
        sm.reject_action_request(request_id, reason="作者原先拒绝。")
    before = dict(db.query_one("SELECT * FROM chat_action_requests WHERE request_id=?", (request_id,)))
    service = ProjectArchiveService(db)
    exported = Path(service.export_project(project_id, db.path.parent / "exports").path)
    bundle = service.inspect_archive(exported)
    if entrypoint == "service":
        copy_id = service.import_archive(exported).project_id
    else:
        copy_id = sm.import_project_archive(bundle.tables)["project_id"]
    copied = db.query_one("SELECT * FROM chat_action_requests WHERE project_id=?", (copy_id,))
    assert copied["status"] == ("executed" if source_status == "executed" else "rejected")
    copy_chapter = db.query_scalar("SELECT chapter_id FROM chapters WHERE project_id=?", (copy_id,))
    assert copied["request_id"] != request_id and json.loads(copied["payload"])["chapter_id"] == copy_chapter
    message_id = db.query_scalar("SELECT message_id FROM chat_action_cards WHERE card_id=?", (copied["card_id"],))
    history = ChatRepository(db).list_cards(message_id)
    assert history[0]["request_id"] == copied["request_id"] and history[0]["request_status"] == copied["status"]
    assert history[1]["target_id"] == copy_chapter
    if source_status in {"pending", "confirmed"}:
        assert "导入" in copied["reject_reason"] and copied["rejected_at"]
    elif source_status == "executed":
        assert copied["result_ref"] == copy_chapter and copied["executed_at"] == before["executed_at"]
    else:
        assert copied["reject_reason"] == before["reject_reason"]
    with pytest.raises(CanonWriteError):
        sm.confirm_action_request(copied["request_id"])
    with pytest.raises(CanonWriteError):
        ChatActionService(db, sm).execute_action(copied["request_id"])
    assert dict(db.query_one("SELECT * FROM chat_action_requests WHERE request_id=?", (request_id,))) == before
    assert bundle.tables["chat_action_requests"][0]["status"] == source_status
    assert not db.query_all("PRAGMA foreign_key_check")


@pytest.mark.parametrize("applied", [False, True])
def test_import_preserves_outline_proposal_and_projection_history_without_replay(db, applied):
    from tests.conftest_outline import create_outline_patch, make_outline_service

    project_id, _ = _project(db)
    sm = StateManager(db)
    line_id = make_asset(db, project_id, asset_type="narrative_line", name="归档主线",
                         payload={"line_type": "main", "state": "active"}, status="plan")
    request_id = sm.create_outline_patch_proposal(create_outline_patch(project_id, line_ids=[line_id]))
    if applied:
        sm.confirm_action_request(request_id)
        asset_ids = sm.apply_confirmed_outline_patch(request_id)
        sm.mark_action_request_executed(request_id, result_ref=asset_ids[0])
    service = ProjectArchiveService(db)
    exported = service.export_project(project_id, db.path.parent / "exports")
    copy_id = service.import_archive(Path(exported.path)).project_id
    proposal = db.query_one("SELECT * FROM outline_patch_proposals WHERE project_id=?", (copy_id,))
    request = db.query_one("SELECT * FROM chat_action_requests WHERE request_id=?", (proposal["request_id"],))
    payload = json.loads(proposal["patch_json"])
    assert payload["project_id"] == copy_id and payload["patch_id"] == proposal["patch_id"]
    copy_line_id = db.query_scalar("SELECT asset_id FROM bible_assets WHERE project_id=? AND asset_type='narrative_line'", (copy_id,))
    assert payload["items"][0]["draft"]["narrative_lines"][0]["line_asset_id"] == copy_line_id
    assert request["status"] == ("executed" if applied else "rejected")
    assert db.query_scalar("SELECT COUNT(*) FROM outlines WHERE project_id=?", (copy_id,)) == int(applied)
    if applied:
        projection = db.query_one("SELECT * FROM outline_asset_projections WHERE project_id=?", (copy_id,))
        assert projection["confirmed_request_id"] == request["request_id"]
        assert projection["asset_id"] == request["result_ref"]
        outline_payload = json.loads(db.query_scalar("SELECT payload FROM bible_assets WHERE asset_id=?", (projection["asset_id"],)))
        assert outline_payload["target_line_asset_ids"] == [copy_line_id]
        assert outline_payload["narrative_lines"][0]["line_asset_id"] == copy_line_id
        assert not make_outline_service(db)[0].validate_projection_consistency(copy_id).mismatches
    with pytest.raises(CanonWriteError):
        sm.apply_confirmed_outline_patch(request["request_id"])
    assert db.query_scalar("SELECT status FROM chat_action_requests WHERE request_id=?", (request_id,)) == ("executed" if applied else "pending")
    assert not db.query_all("PRAGMA foreign_key_check")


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


def test_superseded_findings_survive_migration_replay_and_archive_round_trip(db):
    from database.finding_store import FindingStore
    from database.migrations.runner import discover_migrations
    from database.repositories import JobRepository

    project_id, chapter_id = _project(db)
    job_id, _ = make_job(db, project_id, chapter_id=chapter_id, status="completed")
    db.execute(
        "INSERT INTO findings (finding_id, job_id, chapter_id, source_agent, category, severity, "
        "description, resolved, created_at) VALUES ('finding-history', ?, ?, 'reviewer_editor', 'logic', "
        "'blocker', '旧稿的逻辑意见', 0, '2026-09-10T00:00:00+00:00')",
        (job_id, chapter_id),
    )
    FindingStore(db).supersede_for_job(job_id, reason="切换候选后保留为历史")
    before = dict(db.query_one("SELECT * FROM finding_supersessions WHERE finding_id = 'finding-history'"))
    migration = next(item for item in discover_migrations() if item.version == 24)
    db.execute_script(migration.sql)
    db.execute_script(migration.sql)
    assert dict(db.query_one("SELECT * FROM finding_supersessions WHERE finding_id = 'finding-history'")) == before
    assert db.query_scalar("SELECT resolved FROM findings WHERE finding_id = 'finding-history'") == 0

    service = ProjectArchiveService(db)
    exported = service.export_project(project_id, db.path.parent / "exports")
    imported = service.import_archive(Path(exported.path))
    new_chapter = db.query_scalar("SELECT chapter_id FROM chapters WHERE project_id = ?", (imported.project_id,))
    history = JobRepository(db).list_findings_by_chapter(new_chapter, include_resolved=True)
    assert len(history) == 1 and history[0]["finding_id"] != "finding-history"
    assert history[0]["superseded_at"] == before["superseded_at"]
    assert history[0]["superseded_reason"] == before["superseded_reason"]
    assert history[0]["resolved"] == 0
    assert JobRepository(db).list_findings_by_chapter(new_chapter) == []


def test_empty_review_round_survives_migration_replay_and_archive_round_trip(db):
    from database.migrations.runner import discover_migrations
    from services.workflow_finding_writer import WorkflowFindingWriter

    project_id, chapter_id = _project(db)
    job_id, _ = make_job(db, project_id, chapter_id=chapter_id, status="completed")
    WorkflowFindingWriter(StateManager(db)).record_review(
        project_id=project_id, chapter_id=chapter_id, job_id=job_id,
        review_batch_id="空轮", selected_candidate_id="候选 A", prose_draft="没有审校意见的正文。",
        revision_round=0, review_round=0, findings=[], checked_sources=["reviewer_reader", "redline_checker"],
    )
    before = dict(db.query_one("SELECT * FROM finding_review_rounds WHERE job_id = ?", (job_id,)))
    provenance = dict(db.query_one("SELECT * FROM finding_review_provenance WHERE review_id = ?", (before["review_id"],)))
    for version in (24, 25):
        migration = next(item for item in discover_migrations() if item.version == version)
        db.execute_script(migration.sql)
        db.execute_script(migration.sql)
    assert dict(db.query_one("SELECT * FROM finding_review_rounds WHERE job_id = ?", (job_id,))) == before
    assert dict(db.query_one("SELECT * FROM finding_review_provenance WHERE review_id = ?", (before["review_id"],))) == provenance

    service = ProjectArchiveService(db)
    exported = service.export_project(project_id, db.path.parent / "exports")
    bundle = service.inspect_archive(Path(exported.path))
    assert bundle.manifest.table_counts["finding_review_rounds"] == 1
    assert bundle.manifest.table_counts["finding_review_provenance"] == 1
    imported = service.import_archive(Path(exported.path))
    row = db.query_one(
        "SELECT r.* FROM finding_review_rounds r JOIN jobs j ON j.job_id = r.job_id WHERE j.project_id = ?",
        (imported.project_id,),
    )
    assert row["review_id"] != before["review_id"]
    assert row["job_id"] != job_id and row["chapter_id"] != chapter_id
    assert row["completed_at"] == before["completed_at"]
    assert db.query_scalar("SELECT project_id FROM chapters WHERE chapter_id = ?", (row["chapter_id"],)) == imported.project_id
    copied = dict(db.query_one("SELECT * FROM finding_review_provenance WHERE review_id = ?", (row["review_id"],)))
    assert copied == {**provenance, "review_id": row["review_id"]}


def test_review_provenance_and_membership_remap_together_without_reviving_history(db):
    from database.repositories import JobRepository
    from services.workflow_finding_writer import WorkflowFindingWriter

    project_id, chapter_id = _project(db)
    job_id, _ = make_job(db, project_id, chapter_id=chapter_id, status="completed")
    writer = WorkflowFindingWriter(StateManager(db))
    args = dict(
        project_id=project_id, chapter_id=chapter_id, job_id=job_id,
        review_batch_id="首轮", selected_candidate_id="候选 A", prose_draft="第一稿正文",
        revision_round=0, review_round=0, checked_sources=["reviewer_professional"],
    )
    old = writer.record_review(**args, findings=[{
        "source_agent": "reviewer_professional", "category": "logic", "severity": "blocker",
        "finding_kind": "defect", "description": "检查因果", "auto_fixable": False,
    }])[0]
    db.execute("UPDATE findings SET resolved = 1 WHERE finding_id = ?", (old["finding_id"],))
    writer.record_review(**{**args, "review_batch_id": "换稿", "selected_candidate_id": "候选 B", "prose_draft": "第二稿正文"}, findings=[])
    service = ProjectArchiveService(db)
    exported = service.export_project(project_id, db.path.parent / "exports")
    bundle = service.inspect_archive(Path(exported.path))
    assert bundle.manifest.table_counts["finding_review_members"] == 1
    imported = service.import_archive(Path(exported.path))
    chapter = db.query_scalar("SELECT chapter_id FROM chapters WHERE project_id = ?", (imported.project_id,))
    history = JobRepository(db).list_findings_by_chapter(chapter, include_resolved=True)
    assert len(history) == 1
    copied = history[0]
    assert copied["finding_id"] != old["finding_id"] and copied["review_id"] != old["review_id"]
    assert copied["source_candidate_id"] == old["source_candidate_id"]
    assert copied["source_draft_hash"] == old["source_draft_hash"]
    assert copied["resolved"] == 1 and copied["superseded_at"]
    assert JobRepository(db).list_findings_by_chapter(chapter) == []
    original_member = db.query_one("SELECT review_id FROM finding_review_members WHERE finding_id = ?", (old["finding_id"],))
    assert original_member["review_id"] == old["review_id"]


def test_pre_supersession_archive_remains_importable_with_original_digest_validation(db):
    project_id, _ = _project(db)
    service = ProjectArchiveService(db)
    exported = service.export_project(project_id, db.path.parent / "exports")
    with zipfile.ZipFile(exported.path) as source:
        members = {name: source.read(name) for name in source.namelist()}
    optional = ("finding_supersessions", "finding_review_rounds", "finding_review_provenance", "finding_review_members")
    for table in optional:
        members.pop(f"data/{table}.json")
    manifest = json.loads(members["manifest.json"])
    manifest["files"] = [entry for entry in manifest["files"] if entry["path"] not in {
        f"data/{table}.json" for table in optional
    }]
    for table in optional:
        manifest["table_counts"].pop(table)
    manifest["content_digest"] = hashlib.sha256("\n".join(
        f"{entry['path']}:{entry['sha256']}" for entry in manifest["files"]
    ).encode("utf-8")).hexdigest()
    members["manifest.json"] = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    legacy_path = db.path.parent / "legacy-project.novelos"
    with zipfile.ZipFile(legacy_path, "w") as target:
        for name, content in members.items():
            target.writestr(name, content)
    bundle = service.inspect_archive(legacy_path)
    assert bundle.tables["finding_supersessions"] == []
    assert "finding_supersessions" not in bundle.manifest.table_counts
    assert bundle.tables["finding_review_rounds"] == []
    assert "finding_review_rounds" not in bundle.manifest.table_counts
    assert bundle.tables["finding_review_provenance"] == []
    assert bundle.tables["finding_review_members"] == []
    imported = service.import_archive(legacy_path, expected_digest=manifest["content_digest"])
    assert imported.project_id != project_id


@pytest.mark.parametrize("entrypoint", ["inspect", "import", "state_manager"])
@pytest.mark.parametrize("foreign_column", ["finding_id", "job_id", "chapter_id"])
def test_review_history_rejects_existing_local_references_outside_archive(db, entrypoint, foreign_column):
    """摘要正确的异常包也不能通过本机外键，把历史标记写入原项目。"""
    existing_project, existing_chapter = _project(db)
    existing_job, _ = make_job(db, existing_project, chapter_id=existing_chapter, status="completed")
    db.execute(
        "INSERT INTO findings (finding_id, job_id, chapter_id, source_agent, category, severity, "
        "description, resolved, created_at) VALUES ('local-finding', ?, ?, 'reviewer_editor', "
        "'logic', 'blocker', '原项目仍待处理的意见', 0, '2026-09-10T00:00:00+00:00')",
        (existing_job, existing_chapter),
    )
    original_finding = dict(db.query_one("SELECT * FROM findings WHERE finding_id = 'local-finding'"))
    project_id, chapter_id = _project(db)
    job_id, _ = make_job(db, project_id, chapter_id=chapter_id, status="completed")
    service = ProjectArchiveService(db)
    exported = service.export_project(project_id, db.path.parent / "exports")
    bundle = service.inspect_archive(Path(exported.path))
    if foreign_column == "finding_id":
        table = "finding_supersessions"
        forged_row = {
            "finding_id": "local-finding", "superseded_at": "2026-09-11T00:00:00+00:00",
            "superseded_reason": "不属于本归档的失效标记",
        }
    else:
        table = "finding_review_rounds"
        forged_row = {
            "review_id": "foreign-review", "job_id": job_id, "chapter_id": chapter_id,
            "completed_at": "2026-09-11T00:00:00+00:00",
        }
        forged_row[foreign_column] = existing_job if foreign_column == "job_id" else existing_chapter
    bundle.tables[table] = [forged_row]

    # 重算成员和归档摘要，保证拒绝来自引用闭包，而不是文件损坏检查。
    with zipfile.ZipFile(exported.path) as source:
        members = {name: source.read(name) for name in source.namelist()}
    member_path = f"data/{table}.json"
    members[member_path] = json.dumps([forged_row], ensure_ascii=False).encode("utf-8")
    manifest = json.loads(members["manifest.json"])
    entry = next(item for item in manifest["files"] if item["path"] == member_path)
    entry.update(sha256=hashlib.sha256(members[member_path]).hexdigest(), bytes=len(members[member_path]), records=1)
    manifest["table_counts"][table] = 1
    manifest["content_digest"] = hashlib.sha256("\n".join(
        f"{item['path']}:{item['sha256']}" for item in manifest["files"]
    ).encode("utf-8")).hexdigest()
    members["manifest.json"] = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    invalid_path = db.path.parent / "invalid-review-reference.zip"
    with zipfile.ZipFile(invalid_path, "w") as target:
        for name, content in members.items():
            target.writestr(name, content)

    before_counts = {name: db.query_scalar(f"SELECT COUNT(*) FROM {name}") for name in bundle.tables}
    if entrypoint == "state_manager":
        # 写入层独立兜底，不能把安全性只托付给归档预览调用方。
        with pytest.raises(CanonWriteError, match="无法安全映射的外键"):
            StateManager(db).import_project_archive(bundle.tables)
    else:
        with pytest.raises(ArchiveValidationError, match="审校历史引用了未归档"):
            if entrypoint == "inspect":
                service.inspect_archive(invalid_path)
            else:
                service.import_archive(invalid_path)

    assert {name: db.query_scalar(f"SELECT COUNT(*) FROM {name}") for name in bundle.tables} == before_counts
    assert dict(db.query_one("SELECT * FROM findings WHERE finding_id = 'local-finding'")) == original_finding
    assert db.query_scalar("SELECT COUNT(*) FROM finding_supersessions WHERE finding_id = 'local-finding'") == 0
    assert db.query_scalar("SELECT COUNT(*) FROM finding_review_rounds") == 0


@pytest.mark.parametrize("entrypoint", ["inspect", "import", "state_manager"])
@pytest.mark.parametrize("table,column", [
    ("finding_review_provenance", "review_id"),
    ("finding_review_members", "review_id"),
    ("finding_review_members", "finding_id"),
])
def test_review_provenance_rejects_existing_local_references(db, entrypoint, table, column):
    from services.workflow_finding_writer import WorkflowFindingWriter

    writer = WorkflowFindingWriter(StateManager(db))

    def make_review():
        project_id, chapter_id = _project(db)
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id, status="completed")
        item = writer.record_review(
            project_id=project_id, chapter_id=chapter_id, job_id=job_id, review_batch_id="审校",
            selected_candidate_id="候选", prose_draft="审校用正文", revision_round=0, review_round=0,
            checked_sources=["reviewer_professional"], findings=[{
                "source_agent": "reviewer_professional", "category": "logic", "severity": "major",
                "finding_kind": "defect", "description": "因果意见", "auto_fixable": False,
            }],
        )[0]
        return project_id, item

    _, local = make_review()
    project_id, _ = make_review()
    service = ProjectArchiveService(db)
    exported = service.export_project(project_id, db.path.parent / "exports")
    bundle = service.inspect_archive(Path(exported.path))
    bundle.tables[table][0][column] = local[column]
    with zipfile.ZipFile(exported.path) as source:
        members = {name: source.read(name) for name in source.namelist()}
    member_path = f"data/{table}.json"
    members[member_path] = json.dumps(bundle.tables[table], ensure_ascii=False).encode("utf-8")
    manifest = json.loads(members["manifest.json"])
    entry = next(item for item in manifest["files"] if item["path"] == member_path)
    entry.update(sha256=hashlib.sha256(members[member_path]).hexdigest(), bytes=len(members[member_path]))
    manifest["content_digest"] = hashlib.sha256("\n".join(
        f"{item['path']}:{item['sha256']}" for item in manifest["files"]
    ).encode("utf-8")).hexdigest()
    members["manifest.json"] = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    forged = db.path.parent / "foreign-provenance.zip"
    with zipfile.ZipFile(forged, "w") as target:
        for name, content in members.items():
            target.writestr(name, content)
    before = {name: db.query_scalar(f"SELECT COUNT(*) FROM {name}") for name in bundle.tables}
    if entrypoint == "state_manager":
        with pytest.raises(CanonWriteError, match="无法安全映射的外键"):
            StateManager(db).import_project_archive(bundle.tables)
    else:
        with pytest.raises(ArchiveValidationError, match="审校历史引用了未归档"):
            if entrypoint == "inspect":
                service.inspect_archive(forged)
            else:
                service.import_archive(forged)
    assert {name: db.query_scalar(f"SELECT COUNT(*) FROM {name}") for name in bundle.tables} == before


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
