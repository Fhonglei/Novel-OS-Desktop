"""摘要只能经原文证据进入记忆：防推断污染、版本漂移及历史数据绕路。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from database.postcommit_store import PostcommitStore
from database.repositories.summary_evidence import SummaryEvidenceRepository
from database.state_manager import CanonWriteError, StateManager, utcnow_iso
from schemas.context import ContextSourceType
from schemas.writing import ChapterSummary
from services.context_builder import ContextBuilder, _Gathered
from services.postcommit_service import InMemoryVectorIndex, PostcommitService
from services.project_archive_service import ProjectArchiveService
from tests.conftest_db import make_chapter, make_project, make_test_db, make_volume
from utils.summary_evidence import SummaryEvidenceError, render_memory, text_hash, verify_evidence

SOURCE = "林烬猜测铜印属于师兄，但没有证据。\n\n铜印仍放在盒里，他并未将它交给任何人。"
FICTION = "铜印属于师兄，并且已经交给了师兄。"


@pytest.fixture
def novel(tmp_path):
    db = make_test_db(tmp_path)
    project = make_project(db)
    volume = make_volume(db, project)
    early = make_chapter(db, project, volume, number=1, content=SOURCE, status="committed")
    target = make_chapter(db, project, volume, number=2, status="planned")
    try:
        yield db, project, volume, early, target
    finally:
        db.close()


def _save(db, chapter_id, summary=FICTION):
    StateManager(db).save_chapter_summary(
        chapter_id, summary, evidence=[{"quote": SOURCE}], source_content_hash=text_hash(SOURCE),
    )


def _packet(db, target, **kwargs):
    return ContextBuilder(db).build(
        chapter_id=target, budget_limit=20000, recent_chapter_count=0,
        persist=False, use_cache=False, **kwargs,
    )


@pytest.mark.parametrize("evidence", [
    None, [], [{"quote": "铜印属于师兄"}], [{"quote": "林烬已死。"}],
    [{"quote": SOURCE, "span_start": 1, "span_end": len(SOURCE) + 1}],
    [{"quote": SOURCE, "span_start": False, "span_end": len(SOURCE)}],
    [{"quote": SOURCE}, {"quote": SOURCE}],
])
def test_invalid_or_decontextualized_evidence_is_rejected(evidence):
    with pytest.raises(SummaryEvidenceError):
        verify_evidence(SOURCE, evidence)


def test_evidence_order_unicode_offsets_and_replay_are_exact():
    source = "  他摸了摸铜印。\r\n\r\n🙂他并未交出铜印。  "
    chosen = [{"quote": "🙂他并未交出铜印。"}, {"quote": "他摸了摸铜印。"}]
    verified = verify_evidence(source, chosen)
    assert [item["quote"] for item in verified] == [item["quote"] for item in reversed(chosen)]
    assert all(source[item["span_start"]:item["span_end"]] == item["quote"] for item in verified)
    assert verify_evidence(source, verified) == verified


def test_repeated_paragraph_requires_explicit_position():
    source = "他没动。\n他没动。"
    with pytest.raises(SummaryEvidenceError, match="唯一定位"):
        verify_evidence(source, [{"quote": "他没动。"}])
    verified = verify_evidence(source, [{"quote": "他没动。", "span_start": 5, "span_end": 9}])
    assert verified[0]["span_start"] == 5


def test_long_single_paragraph_supports_whole_sentences_with_adjacent_context():
    source = "风声一直没有停。" * 350 + "那只是林烬的猜测。铜印属于谁仍无证据。他并未交出铜印。" + "河水还在涨。" * 50
    verified = verify_evidence(source, [{"quote": "铜印属于谁仍无证据。"}])
    assert verified[0]["quote"] == "那只是林烬的猜测。铜印属于谁仍无证据。他并未交出铜印。"
    assert verify_evidence(source, verified) == verified
    with pytest.raises(SummaryEvidenceError, match="完整句子"):
        verify_evidence(source, [{"quote": "林烬的猜测。"}])


def test_free_model_inference_is_display_only_even_with_valid_quote(novel):
    db, project, _, early, target = novel
    calls = []
    StateManager(db)._schedule_postcommit_tasks(early, utcnow_iso())
    task = db.query_scalar("SELECT task_id FROM postcommit_tasks WHERE chapter_id=? AND task_type='summary'", (early,))
    def summarizer(chapter):
        calls.append(chapter["content"])
        return {"summary": FICTION, "evidence": [{"quote": SOURCE}]}
    result = PostcommitService(db, summarizer=summarizer).run_task(task)
    assert result.status == "completed", result.error
    assert calls == [SOURCE]
    assert db.query_scalar("SELECT summary FROM chapters WHERE chapter_id=?", (early,)) == FICTION
    proof = dict(db.query_one("SELECT * FROM chapter_summary_evidence WHERE chapter_id=?", (early,)))
    assert proof["source_content_hash"] == text_hash(SOURCE)
    assert proof["summary_hash"] == text_hash(FICTION)
    assert json.loads(proof["evidence_json"])[0]["quote"] == SOURCE
    body = "\n".join(section.content for section in _packet(db, target).sections)
    assert SOURCE in body and FICTION not in body
    assert "猜测" in body and "并未" in body
    index = InMemoryVectorIndex()
    service = PostcommitService(db, vector_index=index)
    for op in PostcommitStore(db).list_vector_ops(project_id=project, status="pending"):
        service.consume_vector_op(op["outbox_id"])
    assert FICTION not in index.records[(project, "summary", early)]


def test_nonempty_summary_without_evidence_fails_without_changing_legacy_text(novel):
    db, _, _, early, _ = novel
    StateManager(db).save_chapter_summary(early, "原来的展示摘要。")
    StateManager(db)._schedule_postcommit_tasks(early, utcnow_iso())
    task = db.query_scalar("SELECT task_id FROM postcommit_tasks WHERE chapter_id=? AND task_type='summary'", (early,))
    result = PostcommitService(db, summarizer=lambda chapter: {"summary": FICTION}).run_task(task)
    assert result.status == "failed"
    assert "证据" in result.error
    assert db.query_scalar("SELECT summary FROM chapters WHERE chapter_id=?", (early,)) == "原来的展示摘要。"


@pytest.mark.parametrize("column,value", [("content", SOURCE + "\n后来铜印碎了。"), ("summary", "手动改写后的摘要。")])
def test_source_or_summary_change_invalidates_evidence(novel, column, value):
    db, project, _, early, target = novel
    _save(db, early)
    db.execute(f"UPDATE chapters SET {column}=? WHERE chapter_id=?", (value, early))
    memory = SummaryEvidenceRepository(db).get(early)
    assert memory.reason == "stale_summary" and not memory.text
    packet = _packet(db, target)
    assert any(item.source_id == "chapter:1" and item.excluded_reason == "stale_summary" for item in packet.source_manifest)
    gathered = _Gathered()
    ContextBuilder(db)._add_semantic_hits(gathered, raw_hits=[SimpleNamespace(source_type="summary", source_id=early, distance=0.1)], project_id=project)
    assert not gathered.candidates
    assert any(item.reason == "stale_summary" for item in gathered.missing)


def test_model_finishing_after_body_change_cannot_write_old_evidence(novel):
    db, _, _, early, _ = novel
    _save(db, early, summary="原摘要")
    before = dict(db.query_one("SELECT * FROM chapter_summary_evidence WHERE chapter_id=?", (early,)))
    db.execute("UPDATE chapters SET content=? WHERE chapter_id=?", (SOURCE + "变化。", early))
    with pytest.raises(CanonWriteError, match="正文已经变化"):
        _save(db, early)
    assert db.query_scalar("SELECT summary FROM chapters WHERE chapter_id=?", (early,)) == "原摘要"
    assert dict(db.query_one("SELECT * FROM chapter_summary_evidence WHERE chapter_id=?", (early,))) == before


def test_legacy_chapter_volume_and_semantic_summaries_cannot_bypass_gate(novel):
    db, project, volume, early, target = novel
    StateManager(db).save_chapter_summary(early, FICTION, volume_summary="旧卷的虚构情节。")
    next_volume = make_volume(db, project, number=2)
    db.execute("UPDATE chapters SET volume_id=? WHERE chapter_id=?", (next_volume, target))
    packet = _packet(db, target)
    assert not packet.sections_of(ContextSourceType.ROLLING_SUMMARY)
    assert any(item.source_id == "chapter:1" and item.excluded_reason == "unverified_summary" for item in packet.source_manifest)
    assert any(item.source_id == f"volume:{volume}" and not item.injected for item in packet.source_manifest)
    gathered = _Gathered()
    ContextBuilder(db)._add_semantic_hits(gathered, raw_hits=[SimpleNamespace(source_type="summary", source_id=early, distance=0.1)], project_id=project)
    assert not gathered.candidates and gathered.missing[0].reason == "unverified_summary"
    # 最近正文入口也不能夹带历史自由摘要。
    recent = ContextBuilder(db).build(chapter_id=target, budget_limit=20000, recent_chapter_count=1, persist=False, use_cache=False)
    assert FICTION not in "\n".join(section.content for section in recent.sections)
    assert SOURCE in "\n".join(section.content for section in recent.sections)


def test_cached_packet_invalidates_even_when_timestamp_is_unchanged(novel):
    db, _, _, early, target = novel
    _save(db, early)
    builder = ContextBuilder(db)
    first = builder.build(chapter_id=target, budget_limit=20000, recent_chapter_count=0)
    db.execute("UPDATE chapters SET summary=? WHERE chapter_id=?", ("后来手改摘要。", early))
    second = builder.build(chapter_id=target, budget_limit=20000, recent_chapter_count=0)
    assert first.packet_id != second.packet_id
    assert not second.sections_of(ContextSourceType.ROLLING_SUMMARY)


def test_workflow_resume_rejects_old_contract_but_report_can_show_history(novel):
    from services.context_builder import ContextBuildError
    db, project, _, early, target = novel
    _save(db, early)
    builder = ContextBuilder(db)
    packet = builder.build(chapter_id=target, budget_limit=20000, recent_chapter_count=0)
    db.execute("UPDATE context_packets SET builder_version='ctx-2/old' WHERE packet_id=?", (packet.packet_id,))
    assert builder.load(packet.packet_id).packet_id == packet.packet_id
    with pytest.raises(ContextBuildError, match="旧版摘要"):
        builder.get_packet(packet_id=packet.packet_id, project_id=project)


def test_workflow_resume_revalidates_summary_proof(novel):
    from services.context_builder import ContextBuildError
    db, project, _, early, target = novel
    _save(db, early)
    builder = ContextBuilder(db)
    packet = builder.build(chapter_id=target, budget_limit=20000, recent_chapter_count=0)
    assert builder.get_packet(packet_id=packet.packet_id, project_id=project)
    db.execute("UPDATE chapters SET content=? WHERE chapter_id=?", (SOURCE + "\n正文变了。", early))
    with pytest.raises(ContextBuildError, match="原文证据已变化"):
        builder.get_packet(packet_id=packet.packet_id, project_id=project)


def test_proof_corruption_and_budget_trimming_cannot_strip_qualifiers(novel):
    db, _, _, early, target = novel
    _save(db, early)
    packet = _packet(db, target)
    section = packet.sections_of(ContextSourceType.ROLLING_SUMMARY)[0]
    assert ContextBuilder(db)._truncate_keeping_header(section, section.token_count // 2) == ("", 0)
    db.execute("UPDATE chapter_summary_evidence SET memory_text=? WHERE chapter_id=?", (FICTION, early))
    assert SummaryEvidenceRepository(db).get(early).reason == "stale_summary"


def test_archive_preserves_valid_evidence_and_legacy_archive_stays_unverified(novel, tmp_path):
    db, project, _, early, _ = novel
    _save(db, early)
    service = ProjectArchiveService(db)
    archive = service.export_project(project, tmp_path / "exports")
    imported = service.import_archive(Path(archive.path))
    new_chapter = db.query_scalar("SELECT chapter_id FROM chapters WHERE project_id=? AND chapter_number=1", (imported.project_id,))
    assert SummaryEvidenceRepository(db).get(new_chapter).text == SummaryEvidenceRepository(db).get(early).text
    bundle = service.inspect_archive(Path(archive.path))
    legacy = dict(bundle.tables)
    legacy.pop("chapter_summary_evidence")
    imported_legacy = StateManager(db).import_project_archive(legacy)
    legacy_chapter = db.query_scalar("SELECT chapter_id FROM chapters WHERE project_id=? AND chapter_number=1", (imported_legacy["project_id"],))
    assert SummaryEvidenceRepository(db).get(legacy_chapter).reason == "unverified_summary"


def test_toolbar_schema_still_accepts_display_summary_without_evidence():
    assert ChapterSummary(summary="作者选区的展示摘要。", key_points=[]).evidence == []


@pytest.mark.parametrize("batched", [False, True])
def test_index_rebuild_removes_legacy_summary_without_embedding(novel, batched):
    db, project, _, early, _ = novel
    StateManager(db).save_chapter_summary(early, FICTION)
    index = InMemoryVectorIndex()
    index.upsert(project_id=project, source_type="summary", source_id=early, text=FICTION)
    service = PostcommitService(db, vector_index=index)
    ops = PostcommitStore(db).list_vector_ops(project_id=project, status="pending")
    if batched:
        service._consume_batched(ops)
    else:
        service.consume_vector_op(ops[0]["outbox_id"])
    assert (project, "summary", early) not in index.records
    assert index.batch_sizes == []


@pytest.mark.parametrize("verified", [False, True])
def test_chat_query_cannot_promote_free_chapter_or_volume_summary(novel, verified):
    from database.repositories import BibleRepository, ChapterRepository, FactRepository, ProjectRepository
    from services.chat_query_service import ChatQueryService
    db, project, _, early, _ = novel
    if verified:
        _save(db, early)
    else:
        StateManager(db).save_chapter_summary(early, FICTION, volume_summary=FICTION)
    query = ChatQueryService(ProjectRepository(db), BibleRepository(db), ChapterRepository(db), FactRepository(db))
    outline = query.query_outline(project)
    chapter = query.query_chapter_content(project, 1)
    assert FICTION not in json.dumps(outline, ensure_ascii=False)
    assert chapter["content"] == SOURCE
    assert FICTION not in json.dumps(chapter, ensure_ascii=False)
    if verified:
        assert SOURCE in chapter["summary"]
        assert chapter["summary_status"] == "source_excerpt"
    else:
        assert chapter["summary"] is None
        assert chapter["summary_status"] == "unverified_summary"


def test_summarizer_inside_event_loop_reuses_bridge_and_calls_provider_once(monkeypatch):
    import asyncio
    from agents import summarizer as module
    from agents.envelope import AgentRunStatus
    from providers.fake import FakeProvider, FakeProviderConfig
    monkeypatch.setattr(module, "_BRIDGE_EXECUTOR", None)
    provider = FakeProvider(FakeProviderConfig(structured_response={
        "summary": "林烬对铜印归属有所猜测。", "evidence": [{"quote": SOURCE}],
    }))
    agent = module.SummarizerAgent(provider=provider, model_id="fake/test", max_attempts=1)
    async def call():
        first = agent.summarize(source_text=SOURCE, scope_note="已提交正文")
        executor = module._BRIDGE_EXECUTOR
        second = agent.summarize(source_text=SOURCE, scope_note="作者选区")
        assert module._BRIDGE_EXECUTOR is executor
        return first, second
    try:
        results = asyncio.run(call())
        assert all(result.status is AgentRunStatus.OK for result in results)
        assert len(provider.calls) == 2
    finally:
        if module._BRIDGE_EXECUTOR is not None:
            module._BRIDGE_EXECUTOR.shutdown(wait=True)
