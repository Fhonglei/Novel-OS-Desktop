"""资料交接与局部提示必须在真实数据库、上下文和调用入口中生效。"""
import pytest
from database.state_manager import StateManager, new_id, utcnow_iso
from services.chapter_references import ChapterReferenceService, content_hash
from services.context_builder import ContextBuilder
from tests.conftest_db import make_test_db, make_project, make_volume, make_chapter
from tests.test_context_semantic_slot import FakeIndex, FakeHit


@pytest.fixture
def novel(tmp_path):
    db = make_test_db(tmp_path)
    project = make_project(db)
    volume = make_volume(db, project)
    chapter = make_chapter(db, project, volume)
    other = make_chapter(db, project, volume, number=2)
    doc = new_id()
    text = "救援设备参考：必须先确认空气质量，再进入现场。"
    now = utcnow_iso()
    db.execute("""INSERT INTO knowledge_documents
        (document_id,project_id,title,stored_path,source_format,extracted_text,content_hash,created_at,updated_at)
        VALUES (?,?,?,?,?,?,?,?,?)""", (doc, project, "救援资料", "reference.txt", "txt", text, content_hash(text), now, now))
    yield db, project, volume, chapter, other, doc, text
    db.close()


def test_reference_persists_deduplicates_and_only_enters_selected_chapter(novel):
    db, project, _, chapter, other, doc, text = novel
    service = ChapterReferenceService(db)
    first = service.add(project, chapter, doc, text)
    assert service.add(project, chapter, doc, text)["reference_id"] == first["reference_id"]
    assert len(service.list(project, chapter)) == 1
    packet = ContextBuilder(db).build(chapter_id=chapter, budget_limit=10000)
    assert text in packet.render()
    assert any(s.status == "reference" for s in packet.sections)
    assert text not in ContextBuilder(db).build(chapter_id=other, budget_limit=10000).render()
    assert db.query_one("SELECT COUNT(*) AS n FROM bible_assets")["n"] == 0


@pytest.mark.parametrize("mutation,state", [("update", "stale"), ("delete", "missing")])
def test_changed_source_invalidates_cache_but_preserves_old_packet(novel, mutation, state):
    db, project, _, chapter, _, doc, text = novel
    service = ChapterReferenceService(db)
    service.add(project, chapter, doc, text)
    builder = ContextBuilder(db)
    old = builder.build(chapter_id=chapter, budget_limit=10000)
    if mutation == "update":
        db.execute("UPDATE knowledge_documents SET extracted_text=? WHERE document_id=?", ("更新后的资料", doc))
    else:
        db.execute("DELETE FROM knowledge_documents WHERE document_id=?", (doc,))
    assert service.list(project, chapter)[0]["state"] == state
    new = builder.build(chapter_id=chapter, budget_limit=10000)
    assert text not in new.render()
    assert text in old.render()
    assert any(e.source_type.value == "external_reference" and not e.injected for e in new.source_manifest)


def test_reference_rejects_cross_project_and_forged_excerpt(novel):
    db, project, _, chapter, _, doc, text = novel
    service = ChapterReferenceService(db)
    with pytest.raises(ValueError):
        service.add(project, chapter, doc, "不是原文")
    with pytest.raises(ValueError):
        service.add(make_project(db), chapter, doc, text)
    foreign = make_project(db)
    foreign_chapter = make_chapter(db, foreign, make_volume(db, foreign))
    with pytest.raises(ValueError):
        service.add(foreign, foreign_chapter, doc, text)


def test_reference_removal_invalidates_next_task(novel):
    db, project, _, chapter, _, doc, text = novel
    service = ChapterReferenceService(db)
    ref = service.add(project, chapter, doc, text)
    assert text in ContextBuilder(db).build(chapter_id=chapter, budget_limit=10000).render()
    service.remove(project, chapter, ref["reference_id"])
    assert text not in ContextBuilder(db).build(chapter_id=chapter, budget_limit=10000).render()


@pytest.mark.parametrize("deleted", [False, True])
def test_reference_archive_round_trip_remaps_sources(novel, tmp_path, deleted):
    from pathlib import Path
    from services.project_archive_service import ProjectArchiveService
    db, project, _, chapter, _, doc, text = novel
    ChapterReferenceService(db).add(project, chapter, doc, text)
    if deleted:
        db.execute("DELETE FROM knowledge_documents WHERE document_id=?", (doc,))
    archive = ProjectArchiveService(db)
    exported = archive.export_project(project, tmp_path / "export")
    imported = archive.import_archive(Path(exported.path))
    row = db.query_one("SELECT * FROM chapter_references WHERE project_id=?", (imported.project_id,))
    assert row["chapter_id"] != chapter
    assert row["document_id"] != doc
    restored = ChapterReferenceService(db).list(imported.project_id, row["chapter_id"])
    assert restored[0]["state"] == ("missing" if deleted else "ready")
    assert restored[0]["excerpt"] == text


@pytest.mark.parametrize("path", ["tags", "always", "semantic"])
@pytest.mark.parametrize("scope", ["chapter", "volume"])
def test_local_lorebook_scope_applies_to_every_injection_path(novel, path, scope):
    db, project, volume, chapter, other, _, _ = novel
    if scope == "volume":
        other = make_chapter(db, project, make_volume(db, project, number=2), number=3)
    entry = StateManager(db).create_lorebook_entry(
        project_id=project, title="局部提醒", content="此处应突出救援动作。",
        scope=scope, scope_ref_id=chapter if scope == "chapter" else volume,
        always_on=path == "always", tags=["救援"] if path == "tags" else [],
    )
    for cid in (chapter, other):
        db.execute("UPDATE chapters SET chapter_goal='救援' WHERE chapter_id=?", (cid,))
    index = FakeIndex([FakeHit("lorebook", entry)]) if path == "semantic" else None
    builder = ContextBuilder(db, vector_index=index)
    included = builder.build(chapter_id=chapter, tags=["救援"], budget_limit=10000, use_cache=False)
    assert any(s.source_id == entry and s.status == "instruction" for s in included.sections)
    excluded = builder.build(chapter_id=other, tags=["救援"], budget_limit=10000, use_cache=False)
    assert all(s.source_id != entry for s in excluded.sections)
    chat = builder.build_for_chat(project_id=project, tags=["救援"], budget_limit=10000, use_cache=False)
    assert all(s.source_id != entry for s in chat.sections)
