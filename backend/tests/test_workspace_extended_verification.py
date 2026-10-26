"""扩展操作经真实业务执行后回读；损坏产物或失败响应必须拒绝完成。"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from database.state_manager import StateManager, utcnow_iso
from providers.base import CompletionRequest, CompletionResponse
from providers.fake import FakeProvider
from services.workspace_operation_artifacts import ARTIFACT_OPERATIONS
from services.workspace_operation_catalog import WorkspaceOperationCatalog
from services.workspace_operation_derived import DERIVED_OPERATIONS
from services.workspace_operation_scope import validate_scope
from services.workspace_operation_verification import verify_operation
from tests.test_chat_router import client, db, project_id, token  # noqa: F401
from tests.test_workspace_assistant_runtime import create, install_agent, settled
from tests.test_workspace_evidence_and_records import book


def proof(client, project_id, name, response, *, path=None, body=None, attachment=None):
    assert response.status_code < 300, response.text
    return verify_operation(client.app.state.db, WorkspaceOperationCatalog(client.app.openapi()).resolve(name),
        {"status_code": response.status_code, "data": response.json()}, project_id=project_id,
        path=path, body=body, runtime_paths=client.app.state.runtime_paths, attachment=attachment)


def model(client, *, embedding=False):
    provider = client.post("/api/providers", json={"display_name": "隔离上游", "provider_type": "openai_compatible",
        "base_url": "http://127.0.0.1:19991"}).json()
    created = client.post("/api/models", json={"provider_id": provider["provider_id"], "wire_model_id": "test-verifier-wire",
        "display_name": "回读测试", "context_window": 128000, "supports_structured": True,
        "supports_embedding": embedding, "embedding_dimensions": 3 if embedding else None,
        "price_input_per_1m": 1, "price_output_per_1m": 2, "extra_body": {"enable_thinking": False}})
    assert created.status_code == 201, created.text
    return provider, created.json()


@pytest.mark.parametrize("name", sorted(ARTIFACT_OPERATIONS | DERIVED_OPERATIONS))
def test_successful_http_without_required_evidence_is_never_complete(client, db, project_id, name):
    result = verify_operation(db, WorkspaceOperationCatalog(client.app.openapi()).resolve(name),
        {"status_code": 200, "data": {}}, project_id=project_id)
    assert not result["business_complete"], result


def test_context_packet_rechecks_persisted_sections_and_version_restore(client, db, project_id):
    _, chapter = book(client, project_id)
    chapter_id = chapter["chapter_id"]
    client.put(f"/api/chapters/{chapter_id}", json={"chapter_goal": "林舟在北港找到航线图"})
    body = {"chapter_id": chapter_id, "budget_limit": 3000}
    response = client.post(f"/api/chapters/{chapter_id}/context", json=body)
    args = dict(path={"chapter_id": chapter_id}, body=body)
    assert proof(client, project_id, "chapters.build_context", response, **args)["business_complete"]
    db.execute("UPDATE context_packet_sections SET content='被改坏的上下文' WHERE packet_id=?", (response.json()["packet_id"],))
    assert not proof(client, project_id, "chapters.build_context", response, **args)["business_complete"]


@pytest.mark.parametrize("version_index", [0, -1])
def test_restore_version_reads_real_draft_and_rejects_later_change(client, db, project_id, version_index):
    _, chapter = book(client, project_id)
    chapter_id = chapter["chapter_id"]
    for text in ("林舟第一次走入北港。", "林舟后来决定先去修船。"):
        saved = client.put(f"/api/chapters/{chapter_id}", json={"content": text})
        assert saved.status_code == 200, saved.text
    versions = client.get(f"/api/chapters/{chapter_id}/versions").json()
    target = versions[version_index]
    path = {"chapter_id": chapter_id, "version_id": target["version_id"]}
    response = client.post(f"/api/chapters/{chapter_id}/versions/{target['version_id']}/restore")
    assert proof(client, project_id, "chapters.restore_version", response, path=path)["business_complete"]
    db.execute("UPDATE chapters SET draft_content='作者后来修改的草稿' WHERE chapter_id=?", (chapter_id,))
    assert not proof(client, project_id, "chapters.restore_version", response, path=path)["business_complete"]


def test_backup_file_hash_and_archive_import_counts_are_independently_checked(client, db, project_id):
    book(client, project_id)
    for name, url in (("projects.create_restore_point", f"/api/projects/{project_id}/backup"),
                      ("backups.create_workspace_restore_point", "/api/backups")):
        body = {"label": "隔离还原点"}
        response = client.post(url, json=body)
        assert proof(client, project_id, name, response, body=body)["business_complete"]
    backup = response.json()
    checked = client.post(f"/api/backups/{backup['backup_id']}/verify")
    assert proof(client, project_id, "backups.verify_restore_point", checked, path={"backup_id": backup["backup_id"]})["business_complete"]
    (client.app.state.runtime_paths.backups_dir / backup["filename"]).write_bytes(b"broken")
    assert not proof(client, project_id, "backups.create_workspace_restore_point", response, body=body)["business_complete"]
    exported = client.post(f"/api/projects/{project_id}/export").json()
    uploaded = client.post("/api/projects/import/upload", content=Path(exported["path"]).read_bytes(), headers={"Content-Type": "application/zip"})
    assert proof(client, project_id, "projects.upload_project_archive", uploaded)["business_complete"]
    body = {"upload_id": uploaded.json()["upload_id"], "content_digest": uploaded.json()["manifest"]["content_digest"], "title": "核验后的副本"}
    inspected = client.post("/api/projects/import/inspect", json=body)
    assert proof(client, project_id, "projects.inspect_project_archive", inspected, body=body)["business_complete"]
    imported = client.post("/api/projects/import", json=body)
    result = proof(client, project_id, "projects.import_project_archive", imported, body=body)
    assert result["business_complete"], result
    db.execute("DELETE FROM chapters WHERE project_id=?", (imported.json()["project_id"],))
    assert not proof(client, project_id, "projects.import_project_archive", imported, body=body)["business_complete"]


def test_manuscript_preview_and_commit_are_compared_with_original_file(client, db, project_id, tmp_path):
    source = "第一卷 航海\n第一章 北港\n林舟在港口检查了船帆。\n第二章 出航\n他们赶在潮水涨起前离开港口。"
    source_path = tmp_path / "source.txt"
    source_path.write_text(source, encoding="utf-8")
    attachment = {"stored_path": str(source_path), "filename": "source.txt"}
    files = {"file": ("source.txt", source.encode(), "text/plain")}
    url = f"/api/projects/{project_id}/manuscript-imports"
    preview = client.post(url + "/preview", files=files)
    assert proof(client, project_id, "projects.preview_manuscript_imports", preview, attachment=attachment)["business_complete"]
    assert db.query_scalar("SELECT COUNT(*) FROM chapters WHERE project_id=?", (project_id,)) == 0
    body = {"fingerprint": preview.json()["fingerprint"], "excluded": ""}
    result = client.post(url, files=files, data=body)
    checked = proof(client, project_id, "projects.commit", result, body=body, attachment=attachment)
    assert checked["business_complete"], checked
    db.execute("UPDATE chapters SET draft_content='不是原文件的内容' WHERE chapter_id=?", (result.json()["chapter_ids"][0],))
    assert not proof(client, project_id, "projects.commit", result, body=body, attachment=attachment)["business_complete"]


def test_prompt_and_skill_changes_read_from_isolated_files(client, project_id, tmp_path, monkeypatch):
    import agent_customizations
    import prompt_versions
    import api.prompts_router as prompts
    import api.agent_customizations_router as custom_api
    root = tmp_path / "prompts"
    folder = root / "conversation_responder"
    folder.mkdir(parents=True)
    original = "## ROLE\n助手\n## INPUT\n请求\n## RULES\n核对原文\n## OUTPUT\n结果\n## EXAMPLES\n示例"
    (folder / "v1.md").write_text(original, encoding="utf-8")
    (folder / "meta.yaml").write_text("current_version: v1\nversions: []\n", encoding="utf-8")
    for module, field in ((agent_customizations, "PROMPTS_ROOT"), (prompt_versions, "PROMPTS_ROOT"),
                          (prompts, "_PROMPTS_DIR"), (custom_api, "PROMPTS_ROOT")):
        monkeypatch.setattr(module, field, root)
    path = {"agent_id": "conversation_responder"}
    body = {"version": "v2", "content": original + "\n先检查出处。", "note": "验证版", "based_on": "v1"}
    response = client.post("/api/prompts/conversation_responder/versions", json=body)
    assert proof(client, project_id, "prompts.create_prompt_version", response, path=path, body=body)["business_complete"]
    selected = client.put("/api/prompts/conversation_responder/current-version", json={"version": "v2"})
    assert proof(client, project_id, "prompts.update_current_version", selected, path=path, body={"version": "v2"})["business_complete"]
    (folder / "v2.md").write_text(original, encoding="utf-8")
    assert not proof(client, project_id, "prompts.create_prompt_version", response, path=path, body=body)["business_complete"]
    skill_body = {"name": "原文核对", "content": "引用需要能查回原文。", "keywords": ["出处"]}
    skill = client.post("/api/agent-customizations/skills/import", json=skill_body)
    assert proof(client, project_id, "agent_customizations.import_skill", skill, body=skill_body)["business_complete"]
    skill_id = skill.json()["skill_id"]
    changed = {**skill_body, "content": "逐条核对引文。"}
    edited = client.put(f"/api/agent-customizations/skills/{skill_id}", json=changed)
    assert proof(client, project_id, "agent_customizations.edit_skill", edited, path={"skill_id": skill_id}, body=changed)["business_complete"]
    config = {"instructions": "先检查作品范围。", "skills": [{"skill_id": skill_id, "mode": "always"}]}
    saved = client.put("/api/agent-customizations/conversation_responder", json=config)
    assert proof(client, project_id, "agent_customizations.put", saved, path=path, body=config)["business_complete"]


def test_connection_probe_and_discovery_reject_success_without_matching_audit(client, db, project_id):
    provider, config = model(client)
    observed = []
    def respond(request):
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "test-verifier-wire", "owned_by": "fixture"}]})
        observed.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "test", "model": "test-verifier-wire", "object": "chat.completion",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "pong"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6}})
    client.app.state.http_transport = httpx.MockTransport(respond)
    path = {"provider_id": provider["provider_id"]}
    body = {"model_config_id": config["model_config_id"]}
    response = client.post(f"/api/providers/{provider['provider_id']}/test", json=body)
    checked = proof(client, project_id, "providers.test_provider", response, path=path, body=body)
    assert checked["business_complete"], checked
    assert observed[0]["enable_thinking"] is False
    db.execute("UPDATE model_test_results SET success=0 WHERE test_id=?", (response.json()["test_id"],))
    assert not proof(client, project_id, "providers.test_provider", response, path=path, body=body)["business_complete"]
    discovered = client.post(f"/api/providers/{provider['provider_id']}/models/discover")
    assert proof(client, project_id, "providers.discover_models", discovered, path=path)["business_complete"]
    db.execute("DELETE FROM provider_model_listings WHERE provider_id=?", (provider["provider_id"],))
    assert not proof(client, project_id, "providers.discover_models", discovered, path=path)["business_complete"]


def test_style_preview_and_saved_baselines_match_source_and_current_record(client, db, project_id):
    sample = "林舟推开院门，雪光落在青石台阶上。他看见门边的旧铜印，伸手拾起，听见院外有人唤他的名字。"
    body = {"source_type": "self_written", "sample_text": sample, "source_note": "隔离样章"}
    for name, suffix in (("projects.preview", "preview"), ("projects.distill", "distill")):
        response = client.post(f"/api/projects/{project_id}/style-profile/{suffix}", json=body)
        checked = proof(client, project_id, name, response, body=body)
        assert checked["business_complete"], checked
        assert not proof(client, project_id, name, response, body={**body, "source_note": "另一本样章"})["business_complete"]
    craft = {"craft_reference": {"pacing": {"payoff_interval_words": 1500}}, "reason": "作者确认创作基线"}
    response = client.put(f"/api/projects/{project_id}/craft-reference", json=craft)
    assert proof(client, project_id, "projects.save_craft_reference", response, body=craft)["business_complete"]


def test_narrative_projection_and_commit_preview_require_real_versions(client, db, project_id):
    _, chapter = book(client, project_id)
    line_id = StateManager(db).create_asset(project_id=project_id, asset_type="narrative_line", name="出航线",
        payload={"line_type": "main", "state": "active", "stall_threshold": 4}, status="plan")
    response = client.post(f"/api/projects/{project_id}/narrative-lines/rebuild")
    checked = proof(client, project_id, "projects.rebuild_line_projections", response)
    assert checked["business_complete"], checked
    db.execute("UPDATE narrative_lines SET stall_threshold=20 WHERE line_id=?", (line_id,))
    assert not proof(client, project_id, "projects.rebuild_line_projections", response)["business_complete"]
    chapter_id = chapter["chapter_id"]
    db.execute("UPDATE chapters SET draft_content='林舟准备了出航的物资。' WHERE chapter_id=?", (chapter_id,))
    prepared = client.post(f"/api/chapters/{chapter_id}/prepare-commit")
    assert proof(client, project_id, "chapters.prepare_commit", prepared, path={"chapter_id": chapter_id})["business_complete"]
    db.execute("UPDATE chapters SET draft_content='作者后来补写的物资清单。' WHERE chapter_id=?", (chapter_id,))
    assert not proof(client, project_id, "chapters.prepare_commit", prepared, path={"chapter_id": chapter_id})["business_complete"]


def test_summary_repair_uses_real_evidence_and_rejects_changed_canon(client, db, project_id):
    from services.postcommit_service import PostcommitService
    _, chapter = book(client, project_id)
    chapter_id, source = chapter["chapter_id"], "林舟猜测钥匙在船长手里，但没有证据。"
    db.execute("UPDATE chapters SET content=?,status='committed' WHERE chapter_id=?", (source, chapter_id))
    client.app.state.postcommit_service = PostcommitService(db, summarizer=lambda _: {"summary": "只是林舟的猜测。", "evidence": [{"quote": source}]})
    response = client.post(f"/api/chapters/{chapter_id}/summary/rebuild")
    checked = proof(client, project_id, "chapters.rebuild_summary", response, path={"chapter_id": chapter_id})
    assert checked["business_complete"], checked
    again = client.post(f"/api/chapters/{chapter_id}/summary/rebuild")
    assert again.json()["idempotent"]
    assert proof(client, project_id, "chapters.rebuild_summary", again, path={"chapter_id": chapter_id})["business_complete"]
    db.execute("UPDATE chapters SET content='后来重写的正式正文。' WHERE chapter_id=?", (chapter_id,))
    assert not proof(client, project_id, "chapters.rebuild_summary", response, path={"chapter_id": chapter_id})["business_complete"]


def test_postcommit_gateway_injects_current_project_and_never_runs_foreign_queue(client, db, project_id):
    other = StateManager(db).create_project(title="另一部作品")
    chapters = [book(client, owner)[1]["chapter_id"] for owner in (project_id, other)]
    for chapter_id in chapters:
        db.execute("UPDATE chapters SET content='已经提交的合成正文。',status='committed' WHERE chapter_id=?", (chapter_id,))
        StateManager(db)._schedule_postcommit_tasks(chapter_id, utcnow_iso())
        db.execute("UPDATE postcommit_tasks SET status='completed' WHERE chapter_id=? AND task_type!='pacing_data'", (chapter_id,))
    foreign_task = db.query_scalar("SELECT task_id FROM postcommit_tasks WHERE chapter_id=? AND task_type='pacing_data'", (chapters[1],))
    with pytest.raises(ValueError, match="当前作品"):
        validate_scope(db, {"nested": {"task_id": foreign_task}}, project_id=project_id)
    operation = "postcommit_tasks.run_postcommit_tasks"
    install_agent(client, [[("discover_operations", {"operation": operation}), ("execute_operation", {
        "operation": operation, "body": {"limit": 10}, "reason": "执行本作品维护"})], "已核对本作品维护结果。"])
    session, task_id, _ = create(client, project_id, "执行这本书的提交后维护")
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    step = client.get(f"/api/chat/sessions/{session}/steps").json()[-1]
    assert step["arguments"]["body"]["project_id"] == project_id
    approved = client.post(f"/api/chat/sessions/{session}/steps/{step['step_id']}/decision", json={"approved": True})
    assert approved.status_code == 200, approved.text
    result = settled(client, session, task_id)
    assert result["status"] == "completed", result
    assert db.query_scalar("SELECT status FROM postcommit_tasks WHERE task_id=?", (foreign_task,)) == "pending"
    assert db.query_scalar("SELECT COUNT(*) FROM chapter_metrics WHERE chapter_id=?", (chapters[1],)) == 0
    saved = client.get(f"/api/chat/sessions/{session}/steps").json()[-1]
    catalog = WorkspaceOperationCatalog(client.app.openapi()).resolve(operation)
    def checked():
        return verify_operation(db, catalog, saved["result"], project_id=project_id, body=saved["arguments"]["body"])
    assert checked()["business_complete"]
    # 删除诊断审计不会改变已完成的业务；后来的执行次数变化则应使旧结果失效。
    db.execute("DELETE FROM postcommit_task_audits")
    assert checked()["business_complete"]
    db.execute("UPDATE postcommit_tasks SET attempt_count=attempt_count+1 WHERE chapter_id=? AND task_type='pacing_data'", (chapters[0],))
    assert not checked()["business_complete"]


def test_connection_probe_is_charged_and_missing_usage_keeps_reservation(client, db, project_id, monkeypatch):
    from providers.registry import build_provider_for_test, run_connection_test
    from schemas.model_config import ProviderType
    from services.job_execution import JobPauseRequested
    from services.workspace_invocation import workspace_invocation
    from services.workspace_budget import WorkspaceBudgetProvider, task_usage
    import providers.registry as registry
    install_agent(client, [[("ask_user", {"question": "确定下一步范围"})]])
    session, task_id, _ = create(client, project_id, budget={"max_calls": 2})
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    probes = []
    class Probe(FakeProvider):
        async def test_connection_with_model(self, name, **kwargs):
            probes.append(name)
            return {"ok": True, "input_tokens": 4, "output_tokens": 2}
    monkeypatch.setattr(registry, "_instantiate", lambda **_: Probe())
    invocation = workspace_invocation.set({"task_id": task_id, "revision": 1, "lease": None, "db": db})
    try:
        provider = build_provider_for_test(provider_type=ProviderType.OPENAI_COMPATIBLE, base_url="http://127.0.0.1:19991", api_key="synthetic-key")
        asyncio.run(run_connection_test(provider, "test-probe"))
        with pytest.raises(JobPauseRequested, match="预算"):
            asyncio.run(run_connection_test(provider, "test-probe"))
    finally:
        workspace_invocation.reset(invocation)
    assert probes == ["test-probe"]
    assert db.query_scalar("SELECT tokens FROM workspace_assistant_child_calls WHERE task_id=?", (task_id,)) == 6
    task_id = client.app.state.workspace_assistant.store.create(session_id=session, request_id="unknown-probe",
        request={"content": "隔离验证未知用量预留"}, budget={"max_calls": 10, "max_total_tokens": 1000,
            "max_output_tokens": 1000, "max_seconds": 300})["job_id"]
    class Unknown(FakeProvider):
        async def complete(self, _):
            return CompletionResponse(text="缺少用量的真实返回形状", model_name="test")
    wrapped = WorkspaceBudgetProvider(Unknown(), db=db, dependency={"task_id": task_id, "child_job_id": task_id, "task_revision": 1},
        model=SimpleNamespace(price_input_per_1m=1, price_output_per_1m=2))
    request = CompletionRequest(model_name="test", system_prompt=None, messages=[], max_output_tokens=1000)
    asyncio.run(wrapped.complete(request))
    assert db.query_scalar("SELECT tokens FROM workspace_assistant_child_calls WHERE task_id=?", (task_id,)) == 1000
    usage = task_usage(db, task_id, {})
    assert usage["tokens"] == 0 and usage["unknown_token_reservation"] == 1000
    with pytest.raises(JobPauseRequested, match="预算"):
        asyncio.run(wrapped.complete(request))


def test_diagnosis_rechecks_real_audit_quotes_and_current_draft(client, db, project_id, monkeypatch):
    from models.resolver import ModelResolver
    from providers.base import TokenUsage
    from schemas.model_config import OperationReadiness, ProviderType
    _, chapter = book(client, project_id)
    chapter_id, text = chapter["chapter_id"], "林舟走到船边。他看了看船，又看了看海。"
    assert client.put(f"/api/chapters/{chapter_id}", json={"content": text}).status_code == 200
    monkeypatch.setattr(ModelResolver, "operation_readiness", lambda *_, **__: OperationReadiness(
        ready=True, consumers=[], issues=[], requires_cloud_consent=False))
    config = SimpleNamespace(wire_model_id="synthetic-diagnosis", max_output_tokens=3000, is_local=True,
        provider_type=ProviderType.OPENAI_COMPATIBLE, model_config_id=None, price_input_per_1m=0, price_output_per_1m=0)
    monkeypatch.setattr(ModelResolver, "resolve", lambda *_, **__: SimpleNamespace(resolved_model=config))
    async def complete(_):
        return CompletionResponse(text=json.dumps({"observations": [{"quote": "他看了看船，又看了看海。",
            "problem": "重复的观察动作没有传达新的信息", "suggestion": "明确他正在寻找的具体迹象"}]}, ensure_ascii=False),
            model_name=config.wire_model_id, usage=TokenUsage(input_tokens=30, output_tokens=20))
    monkeypatch.setattr("providers.registry.build_provider", lambda *_: SimpleNamespace(complete=complete))
    body = {"project_id": project_id, "expected_text": text}
    response = client.post(f"/api/chapters/{chapter_id}/style-diagnosis", json=body)
    checked = proof(client, project_id, "chapters.diagnosis", response, path={"chapter_id": chapter_id}, body=body)
    assert checked["business_complete"], checked
    assert db.query_scalar("SELECT COUNT(*) FROM findings") == 0
    db.execute("UPDATE chapters SET draft_content='作者在诊断后写下的新稿' WHERE chapter_id=?", (chapter_id,))
    assert not proof(client, project_id, "chapters.diagnosis", response, path={"chapter_id": chapter_id}, body=body)["business_complete"]
    db.execute("UPDATE chapters SET draft_content=? WHERE chapter_id=?", (text, chapter_id))
    db.execute("DELETE FROM agent_runs WHERE node_name='manual_style_diagnosis'")
    assert not proof(client, project_id, "chapters.diagnosis", response, path={"chapter_id": chapter_id}, body=body)["business_complete"]


def test_extraction_and_import_chunk_verify_each_saved_candidate(client, db, project_id):
    _, chapter = book(client, project_id)
    chapter_id = chapter["chapter_id"]
    text = "林舟是北港的领航员，熟悉潮汐变化。"
    db.execute("UPDATE chapters SET content=?,status='committed' WHERE chapter_id=?", (text, chapter_id))
    extracted = client.post(f"/api/projects/{project_id}/chapters/{chapter_id}/extract-assets", json={})
    checked = proof(client, project_id, "projects.extract_assets", extracted, path={"chapter_id": chapter_id})
    assert checked["business_complete"], checked
    planned = client.post(f"/api/projects/{project_id}/setting-imports", json={"source_text": text, "title": "隔离材料", "source_format": "text"})
    assert planned.status_code < 300, planned.text
    session_id = planned.json()["session_id"]
    imported = client.post(f"/api/setting-imports/{session_id}/run")
    checked = proof(client, project_id, "setting_imports.run_chunk", imported, path={"session_id": session_id})
    assert checked["business_complete"], checked
    assert imported.json()["created"]
    db.execute("DELETE FROM bible_assets WHERE asset_id=?", (imported.json()["created"][0]["asset_id"],))
    assert not proof(client, project_id, "setting_imports.run_chunk", imported, path={"session_id": session_id})["business_complete"]


def test_conflict_resolution_and_retry_do_not_claim_other_work_completed(client, db, project_id):
    _, chapter = book(client, project_id)
    chapter_id = chapter["chapter_id"]
    db.execute("""INSERT INTO fact_conflicts(conflict_id,project_id,chapter_id,conflict_type,severity,description,created_at)
        VALUES('verification-conflict',?,?,'timeline_contradiction','major','隔离时间线冲突',?)""", (project_id, chapter_id, utcnow_iso()))
    path, body = {"conflict_id": "verification-conflict"}, {"reason": "作者确认此处为倒叙"}
    response = client.post("/api/conflicts/verification-conflict/mark-intentional", json=body)
    assert proof(client, project_id, "conflicts.mark_intentional", response, path=path, body=body)["business_complete"]
    assert not proof(client, project_id, "conflicts.mark_intentional", response, path=path, body={"reason": "未经批准的理由"})["business_complete"]
    StateManager(db)._schedule_postcommit_tasks(chapter_id, utcnow_iso())
    task_id = db.query_scalar("SELECT task_id FROM postcommit_tasks WHERE chapter_id=? AND task_type='summary'", (chapter_id,))
    db.execute("UPDATE postcommit_tasks SET status='failed' WHERE task_id=?", (task_id,))
    response = client.post(f"/api/postcommit-tasks/{task_id}/retry")
    assert proof(client, project_id, "postcommit_tasks.retry_postcommit_task", response, path={"task_id": task_id})["business_complete"]
    assert db.query_scalar("SELECT status FROM postcommit_tasks WHERE task_id=?", (task_id,)) == "pending"


def test_memory_binding_probe_and_index_rebuild_compare_actual_states(client, db, project_id, monkeypatch):
    from services.postcommit_service import PostcommitService, InMemoryVectorIndex
    import providers.registry as registry
    provider, config = model(client, embedding=True)
    body = {"model_config_id": config["model_config_id"]}
    bound = client.put("/api/memory/embedding", json=body)
    assert proof(client, project_id, "memory.bind_embedding", bound, body=body)["business_complete"]
    class Embedding(FakeProvider):
        async def embed(self, texts, *, model_name):
            return [[1.0, 0.0, 0.0] for _ in texts]
    monkeypatch.setattr(registry, "_instantiate", lambda **_: Embedding())
    tested = client.post("/api/memory/embedding/test")
    assert proof(client, project_id, "memory.test_embedding", tested)["business_complete"]
    _, chapter = book(client, project_id)
    db.execute("UPDATE chapters SET content='已提交的合成正文，作为索引原文。',status='committed' WHERE chapter_id=?", (chapter["chapter_id"],))
    index = InMemoryVectorIndex()
    client.app.state.postcommit_service = PostcommitService(db, vector_index=index)
    rebuilt = client.post(f"/api/memory/projects/{project_id}/rebuild")
    checked = proof(client, project_id, "memory.rebuild_index", rebuilt)
    assert checked["business_complete"], checked
    assert (project_id, "chapter", chapter["chapter_id"]) in index.records
    db.execute("UPDATE vector_outbox SET status='failed' WHERE project_id=?", (project_id,))
    assert not proof(client, project_id, "memory.rebuild_index", rebuilt)["business_complete"]


def test_knowledge_reindex_rejects_unbound_noop_and_checks_real_chunk_index(client, db, project_id):
    from tests.test_knowledge_api import _bind_fake_index
    imported = client.post(f"/api/knowledge/{project_id}/documents", data={"category": "novel"},
        files={"file": ("海图.txt", "海图说明，北港航线经过三处浅滩。".encode(), "text/plain")})
    assert imported.status_code < 300, imported.text
    document_id = imported.json()["document"]["document_id"]
    response = client.post(f"/api/knowledge/documents/{document_id}/reindex")
    assert not proof(client, project_id, "knowledge.reindex", response, path={"document_id": document_id})["business_complete"]
    index = _bind_fake_index(client)
    response = client.post(f"/api/knowledge/documents/{document_id}/reindex")
    checked = proof(client, project_id, "knowledge.reindex", response, path={"document_id": document_id})
    assert checked["business_complete"], checked
    assert index.upserts
    db.execute("UPDATE knowledge_chunks SET index_status='pending' WHERE document_id=?", (document_id,))
    assert not proof(client, project_id, "knowledge.reindex", response, path={"document_id": document_id})["business_complete"]
