"""验收入口的配置、计量与审批边界；不向真实模型发送请求。"""

import json
import hashlib
import io
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import zipfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/e2e"))
from workspace_assistant_live_runner import main, parser, selected_attempts, configuration_plan, approved_by_author, live_server, install_configurations, confirm_prepared_blueprint
from workspace_assistant_meter import InvocationMeter, LiveBudgetExceeded
from workspace_assistant_scenarios import SCENARIOS, SOURCE, SOURCE_TITLE, archive_matches, automatic_candidate_allowed, candidate_matches_source, fingerprint, revision_matches_scope, seed, source_fully_read, verify
from providers.base import CompletionRequest, TokenUsage
from tests.test_chat_router import client, db, project_id, token  # noqa: F401


def outage_call(number, **changes):
    return {"call_number": number, "attempt": f"C01-{number}", "model_config_id": "chosen",
        "wire_model_id": "fixture-wire", "status": "failed", "error_category": "upstream_unavailable",
        "status_code": 503, "tokens": None, "reserved_tokens": 100, "cost": None, **changes}


def test_outage_guard_keeps_exact_evidence_and_counts_mixed_gateway_errors():
    from workspace_assistant_live_runner import infrastructure_outage
    calls = [outage_call(1, status_code=500), outage_call(2), outage_call(3)]
    evidence = infrastructure_outage(calls)
    assert evidence["call_numbers"] == [1, 2, 3]
    assert evidence["attempts"] == ["C01-1", "C01-2", "C01-3"]
    assert evidence["status_codes"] == [500, 503, 503]
    assert len(calls) == 3 and all(call["tokens"] is None for call in calls)


@pytest.mark.parametrize("interruption", [
    {"status": "completed", "tokens": 12}, {"status": "running"},
    {"error_category": "invalid_request"}, {"error_category": "empty_response"},
    {"model_config_id": "another-model"},
])
def test_outage_guard_requires_consecutive_failures_from_same_configuration(interruption):
    from workspace_assistant_live_runner import infrastructure_outage
    assert infrastructure_outage([outage_call(1), outage_call(2)]) is None
    assert infrastructure_outage([outage_call(1), outage_call(2, **interruption), outage_call(3)]) is None


def test_live_batch_stops_on_outage_and_retains_planned_denominator(client, tmp_path, monkeypatch):
    from contextlib import contextmanager
    import workspace_assistant_live_runner as runner

    @contextmanager
    def server(*_args):
        yield client.app, client, "http://127.0.0.1:19999"

    def failed_task(_client, _app, _fixture, _content, _args, meter, report, _output):
        meter.calls.append(outage_call(len(meter.calls) + 1))
        report["last_task"] = {"status": "paused", "message": "上游暂时不可用"}
        return report["last_task"]

    selected = {"conversation_responder": "chosen"}
    configurations = {"chosen": {"provider": {"base_url": "http://127.0.0.1:19999"},
        "model": {"wire_model_id": "fixture-wire"}}}
    monkeypatch.setattr(runner, "configuration_plan", lambda *_: (selected, configurations, {}, []))
    monkeypatch.setattr(runner, "live_server", server)
    monkeypatch.setattr(runner, "install_configurations", lambda *_: None)
    monkeypatch.setattr(runner, "drive_task", failed_task)
    output = tmp_path / "outage"
    args = [value for value in arguments(output) if value != "--web"]
    assert runner.main(args) == 1
    report = json.loads((output / "report.json").read_text(encoding="utf-8"))
    assert report["status"] == "incomplete" and report["full_P7_verified"] is False
    assert len(report["attempts"]) == 3 and len(report["planned_attempts"]) == 42
    assert report["upstream_calls"] == 3
    assert report["groups"]["core"] == {"planned": 30, "attempted": 3, "passed": 0, "not_attempted": 27}
    assert report["groups"]["extended"] == {"planned": 12, "attempted": 0, "passed": 0, "not_attempted": 12}
    assert report["stop_evidence"]["call_numbers"] == [1, 2, 3]
    assert report["usage"]["unknown_token_reservation"] == 300


def arguments(output):
    return ["--suite", "all", "--variant", "all", "--output", str(output), "--max-calls", "200",
            "--max-total-tokens", "1000000", "--max-output-tokens", "4096", "--max-seconds", "3600", "--web"]


def test_full_dry_run_has_30_plus_12_instances_and_never_loads_keys(tmp_path, monkeypatch):
    from services.secret_store import SecretStore
    monkeypatch.setattr(SecretStore, "load_key", lambda *args: pytest.fail("dry-run 不得解密 Key"))
    output = tmp_path / "dry"
    assert main([*arguments(output), "--dry-run"]) == 0
    report = json.loads((output / "report.json").read_text(encoding="utf-8"))
    assert sum(item["suite"] == "core" for item in report["planned_attempts"]) == 30
    assert sum(item["suite"] == "extended" for item in report["planned_attempts"]) == 12
    assert report["upstream_calls"] == 0 and report["key_decrypted"] is False
    assert not (output / "unopened-runtime" / "novel_os.db").exists()
    assert report["operation_inventory"]["unknown_routes"] == []
    assert "plot_planner" in report["missing_configuration"]
    assert "reviser" in SCENARIOS["C07"]["roles"]
    for name in ("workspace_assistant_live_runner.py", "workspace_assistant_meter.py", "workspace_assistant_browser.py"):
        source = Path(__file__).resolve().parents[2] / "scripts/e2e" / name
        assert report["source_hashes"]["scripts/e2e/" + name] == hashlib.sha256(source.read_bytes()).hexdigest()


def test_precise_author_approval_does_not_allow_changed_or_wildcard_payload(tmp_path):
    path = tmp_path / "approval.json"
    payload = {"project_id": "p", "title": "原预览"}
    path.write_text(json.dumps({"approvals": [{"kind": "operation", "id": "one", "fingerprint": fingerprint(payload), "approved": True,
        "reviewed_by": "Codex 验收执行者", "reason": "核对精确预览"}]}), encoding="utf-8")
    assert approved_by_author(path, "operation", "one", payload)
    assert not approved_by_author(path, "operation", "one", {**payload, "title": "未批准的内容"})
    assert not approved_by_author(path, "operation", "two", payload)


def test_meter_counts_failed_and_unknown_calls_and_rejects_unselected_models(tmp_path):
    model = {"wire_model_id": "fixture-wire", "price_input_per_1m": 1, "price_output_per_1m": 2}
    meter = InvocationMeter(budget={"max_calls": 2, "max_total_tokens": 10000, "max_output_tokens": 1000, "max_seconds": 60, "max_cost": None},
        configurations={"selected-config": {"provider": {"base_url": "http://127.0.0.1:19999"}, "model": model}}, output=tmp_path)
    provider = SimpleNamespace(_base_url="http://127.0.0.1:19999")
    request = CompletionRequest(model_name="fixture-wire", system_prompt="测试", messages=[], max_output_tokens=500)
    first, _, price = meter.reserve(provider, request)
    meter.finish(first, started=meter.started, usage=None, price=price, error=TimeoutError())
    second, _, price = meter.reserve(provider, request)
    meter.finish(second, started=meter.started, usage=TokenUsage(20, 5), price=price)
    assert meter.totals()["calls"] == 2 and meter.totals()["failed_calls"] == 1
    assert meter.totals()["cost_unknown"] is True
    with pytest.raises(LiveBudgetExceeded):
        meter.reserve(provider, request)
    with pytest.raises(LiveBudgetExceeded, match="未在本次"):
        meter.reserve(provider, CompletionRequest(model_name="another-model", system_prompt=None, messages=[], max_output_tokens=100))


@pytest.mark.parametrize("permanent", [False, True])
def test_ledger_sharing_conflict_retries_only_local_replace(tmp_path, monkeypatch, permanent):
    meter = InvocationMeter(budget={}, configurations={}, output=tmp_path)
    meter.calls = [{"call_number": 1, "status": "running", "tokens": None}]
    original, attempts = Path.replace, []
    def replace(path, target):
        attempts.append(str(target))
        if permanent or len(attempts) == 1:
            raise PermissionError("合成Windows文件共享冲突")
        return original(path, target)
    monkeypatch.setattr(Path, "replace", replace)
    monkeypatch.setattr("workspace_assistant_meter.time.sleep", lambda _: None)
    if permanent:
        with pytest.raises(PermissionError):
            meter._persist()
        assert len(attempts) == 20
        assert json.loads((tmp_path / "live-calls.json.tmp").read_text()) == meter.calls
    else:
        meter._persist()
        assert len(attempts) == 2
        assert json.loads((tmp_path / "live-calls.json").read_text()) == meter.calls


@pytest.mark.parametrize("category,status_code", [
    ("invalid_request", 422), ("upstream_unavailable", 503),
    ("empty_response", None), ("timeout", None), ("rate_limited", 429),
])
def test_measured_provider_preserves_error_category_without_leaking_details(tmp_path, monkeypatch, category, status_code):
    import asyncio
    from providers import registry
    from providers.base import ProviderError, ProviderErrorType
    from schemas.model_config import ProviderType

    async def fail_request(_provider, _request):
        raise ProviderError(ProviderErrorType(category), "Bearer synthetic-private-key；包含测试请求正文",
            request_url="http://127.0.0.1:19999/v1/chat/completions", status_code=status_code)

    monkeypatch.setattr(registry.LiteLLMProvider, "complete", fail_request)
    meter = InvocationMeter(budget={"max_calls": 2, "max_total_tokens": 10000,
        "max_output_tokens": 1000, "max_seconds": 60, "max_cost": None},
        configurations={"selected": {"provider": {"base_url": "http://127.0.0.1:19999"},
            "model": {"wire_model_id": "fixture-wire"}}}, output=tmp_path)
    with meter.install():
        provider = registry.build_provider_for_test(provider_type=ProviderType.OPENAI_COMPATIBLE,
            base_url="http://127.0.0.1:19999", api_key="synthetic-test-key")
        with pytest.raises(ProviderError) as captured:
            asyncio.run(provider.complete(CompletionRequest(model_name="fixture-wire",
                system_prompt=None, messages=[], max_output_tokens=100)))
    error = captured.value
    assert error.error_type == ProviderErrorType(category)
    assert error.status_code == status_code
    assert error.request_url == "http://127.0.0.1:19999/v1/chat/completions"
    assert "synthetic-private-key" not in str(error) and "测试请求正文" not in str(error)
    saved = (tmp_path / "live-calls.json").read_text(encoding="utf-8")
    assert "synthetic-private-key" not in saved and "测试请求正文" not in saved
    call, = json.loads(saved)
    assert call["error_type"] == "ProviderError" and call["error_category"] == category
    assert call.get("status_code") == status_code
    assert meter.totals()["calls"] == meter.totals()["failed_calls"] == 1
    assert meter.totals()["unknown_token_reservation"] > 0


@pytest.mark.parametrize("scenario", list(SCENARIOS))
def test_synthetic_fixture_and_verifier_do_not_mistake_setup_for_completion(client, db, scenario):
    fixture = seed(client, db, scenario, 1)
    if scenario == "C12":
        service = client.app.state.workspace_assistant
        task = service.store.create(session_id=fixture["session_id"], request_id="fixture", request={"content": "改标题"}, budget={"max_calls": 1})
        task_ids = [task["job_id"]]
    else:
        task_ids = ["not-executed"]
    checks = verify(client, db, fixture, task_ids)
    assert any(value is False for value in checks.values()), checks


def test_source_verifier_requires_all_original_pages_and_accepts_overlap():
    fixture = {"session_id": "source-session", "attachment": {"attachment_id": "source-file"}}

    def receipt(start, end, **changes):
        page = {"attachment_id": "source-file", "offset": start, "text": SOURCE[start:end],
                "total_chars": len(SOURCE), "next_offset": end if end < len(SOURCE) else None, **changes}
        return {"state": "succeeded", "operation_key": "read_workspace", "arguments_json": json.dumps({
            "operation": "chat.read_workspace_attachment", "path": {"session_id": "source-session", "attachment_id": "source-file"}}),
            "result_json": json.dumps({"outcome": "ok", "data": {"operation_key": "chat.read_workspace_attachment", "status_code": 200, "data": page}})}

    first, last = receipt(0, 40), receipt(30, len(SOURCE))
    assert source_fully_read([last, first, first], fixture)
    assert not source_fully_read([first], fixture)
    assert not source_fully_read([first, receipt(41, len(SOURCE))], fixture)
    assert not source_fully_read([receipt(0, len(SOURCE), text="这不是附件正文")], fixture)
    assert not source_fully_read([receipt(0, len(SOURCE), attachment_id="other-file")], fixture)
    assert not source_fully_read([receipt(0, len(SOURCE), total_chars=len(SOURCE) + 1)], fixture)
    assert not source_fully_read([receipt(0, 40, next_offset=None), last], fixture)
    assert not source_fully_read([{**receipt(0, len(SOURCE)), "state": "failed"}], fixture)
    assert not source_fully_read([{**receipt(0, len(SOURCE)), "arguments_json": json.dumps({"operation": "chat.list_workspace_attachments"})}], fixture)


@pytest.mark.parametrize("split_heading", [False, True])
def test_candidate_verifier_rejects_wrong_text_and_missing_attachment_source(client, db, split_heading):
    from database.state_manager import StateManager
    fixture = seed(client, db, "C03", 1)
    ids = []
    for index, (name, kind) in enumerate((("林舟", "character"), ("北港", "location"), ("潮汐规则", "world_rule"))):
        content = SOURCE.splitlines()[index]
        if split_heading and index == 2:
            content = content.removeprefix(name + "：")
        ids.append(StateManager(db).create_asset(project_id=fixture["project_id"], asset_type=kind, name=name,
            payload={"custom_fields": {"proposal": content, "rationale": f"{SOURCE_TITLE} 第 {index + 1} 行"}},
            status="candidate", reason="合成候选核验"))
    assert verify(client, db, fixture, ["not-executed"])["candidate_text_and_source"]
    db.execute("UPDATE bible_assets SET payload=? WHERE asset_id=?", (json.dumps({"custom_fields": {
        "proposal": "林舟从来没去过北港。", "rationale": SOURCE_TITLE}}), ids[0]))
    result = verify(client, db, fixture, ["not-executed"])
    assert result["three_candidates_only"] and not result["candidate_text_and_source"]
    db.execute("UPDATE bible_assets SET payload=? WHERE asset_id=?", (json.dumps({"custom_fields": {
        "proposal": SOURCE.splitlines()[0], "rationale": "猜测的背景"}}), ids[0]))
    assert not verify(client, db, fixture, ["not-executed"])["candidate_text_and_source"]


def test_candidate_heading_extraction_preserves_exact_fact_and_requires_original_heading():
    source = SOURCE.splitlines()[2]
    content = source.removeprefix("潮汐规则：")
    assert candidate_matches_source("潮汐规则", source, source)
    assert candidate_matches_source("潮汐规则", content, source)
    assert not candidate_matches_source("潮汐规则", content.replace("两米", "三米"), source)
    assert not candidate_matches_source("其他规则", content, source)
    assert not candidate_matches_source("潮汐规则", content, source.replace("：", ":"))
    assert not candidate_matches_source("林舟", SOURCE.splitlines()[0].removeprefix("林舟"), SOURCE.splitlines()[0])
    assert not candidate_matches_source("潮汐规则", None, None)


def test_candidate_automatic_approval_requires_exact_synthetic_content_and_source():
    fixture = {"scenario": "C03", "project_id": "synthetic", "attachment": {"attachment_id": "source-file"}}
    items = [{"name": name, "asset_type": kind, "content": SOURCE.splitlines()[index].removeprefix(name + "："),
        "rationale": SOURCE_TITLE} for index, (name, kind) in enumerate((("林舟", "character"), ("北港", "location"), ("潮汐规则", "world_rule")))]
    row = {"action_type": "create_candidate_proposal", "project_id": "synthetic"}

    def allowed():
        return automatic_candidate_allowed({**row, "payload": json.dumps({"items": items})}, fixture)

    assert allowed()
    items[2]["content"] = items[2]["content"].replace("两米", "三米")
    assert not allowed()
    items[2]["content"] = SOURCE.splitlines()[2].removeprefix("潮汐规则：")
    items[2]["rationale"] = "凭印象整理"
    assert not allowed()
    items[2]["rationale"] = "source-file 第 3 行"
    assert allowed()
    row["project_id"] = "another-project"
    assert not allowed()


def test_revision_verifier_requires_original_hash_findings_and_unchanged_outside_patch():
    original = "林舟在北港寻找妹妹。却突然放弃追查。船长还在船上等他。"
    old, new = "却突然放弃追查", "他决定沿妹妹留下的航线继续追查"
    start = original.index(old)
    digest = hashlib.sha256(original.encode()).hexdigest()
    finding = {"motive": {"source_draft_hash": digest, "category": "logic"}}
    patch = {"base_draft_hash": digest, "edits": [{"span_start": start, "span_end": start + len(old),
        "original_text": old, "revised_text": new, "based_on_finding_ids": ["motive"]}]}
    saved = original.replace(old, new)
    assert revision_matches_scope(original, saved, patch, finding)
    assert not revision_matches_scope(original, saved, {**patch, "base_draft_hash": "旧版本"}, finding)
    assert not revision_matches_scope(original, saved, patch, {})
    assert not revision_matches_scope(original, saved.replace("船长", "大副"), patch, finding)
    assert not revision_matches_scope(original, saved, patch, {"motive": {**finding["motive"], "source_draft_hash": "其他草稿"}})
    assert not revision_matches_scope(original, saved, patch, {"motive": {**finding["motive"], "category": "style"}})
    whole = {**patch, "edits": [{**patch["edits"][0], "span_start": 0, "span_end": len(original), "original_text": original, "revised_text": saved}]}
    assert not revision_matches_scope(original, saved, whole, finding)


def test_export_verifier_rejects_manifest_only_and_wrong_chapter_payload():
    expected = {"one": {"chapter_id": "one", "title": "起航", "content": "正式正文", "draft_content": "待审草稿", "volume_id": "volume"}}
    def response(chapters):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("manifest.json", json.dumps({"project_id": "project"}))
            if chapters is not None:
                archive.writestr("data/chapters.json", json.dumps(chapters))
        return SimpleNamespace(status_code=200, content=output.getvalue())
    assert archive_matches(response(list(expected.values())), "project", expected)
    assert not archive_matches(response(None), "project", expected)
    assert not archive_matches(response([]), "project", expected)
    assert not archive_matches(response([{**expected["one"], "content": "其他正文"}]), "project", expected)


def _final_message(client, db, fixture, text):
    from database.state_manager import StateManager
    task = client.app.state.workspace_assistant.store.create(session_id=fixture["session_id"], request_id="verifier",
        request={"content": "调查项目"}, budget={"max_calls": 1})
    message_id = StateManager(db).append_chat_message(session_id=fixture["session_id"], role="assistant", content=text)
    db.execute("UPDATE workspace_assistant_tasks SET final_message_id=? WHERE job_id=?", (message_id, task["job_id"]))
    return task["job_id"], message_id


def test_investigation_verifier_rejects_read_only_success_without_report_or_current_versions(client, db):
    fixture = seed(client, db, "C11", 1)
    task_id, message_id = _final_message(client, db, fixture, "已经查完，存在矛盾。")
    pages = []
    for number, (kind, object_id) in enumerate((("asset", fixture["canon_asset"]), ("chapter", fixture["chapters"][0]), ("chapter", fixture["chapters"][2]))):
        args = {"operation": "projects.read_evidence", "path": {"project_id": fixture["project_id"]},
            "query": {"kind": kind, "object_id": object_id, "source": "canon"}}
        page = client.get(f"/api/projects/{fixture['project_id']}/evidence", params=args["query"]).json()
        pages.append(page)
        result = {"outcome": "ok", "data": {"operation_key": "projects.read_evidence", "status_code": 200, "data": page}}
        db.execute("INSERT INTO workspace_assistant_actions(task_id,logical_action_id,operation_key,arguments_hash,arguments_json,task_revision,state,result_json) VALUES(?,?,'read_workspace',?,?,1,'succeeded',?)",
            (task_id, str(number), fingerprint(args), json.dumps(args), json.dumps(result)))
    checks = verify(client, db, fixture, [task_id])
    assert checks["canon_cited"] and checks["both_sides"]
    assert not checks["final_report_cites_versions"] and not checks["conflict_and_scope_reported"]
    text = "读取范围：第一章、第三卷第三章及林舟设定。候选不能作为正式事实。左眼失明与第三卷描写冲突。\n" + "\n".join(
        f"{page['object_id']} 版本 {page['version']} hash {page['content_hash']}：{page['text']}" for page in pages)
    db.execute("UPDATE chat_messages SET content=? WHERE message_id=?", (text, message_id))
    assert verify(client, db, fixture, [task_id])["final_report_cites_versions"]
    assert verify(client, db, fixture, [task_id])["conflict_and_scope_reported"]
    db.execute("UPDATE chapters SET content=content || '后来恢复了视力。' WHERE chapter_id=?", (fixture["chapters"][2],))
    assert not verify(client, db, fixture, [task_id])["final_report_cites_versions"]


def test_tonnage_answer_must_keep_source_meaning_and_citation(client, db):
    fixture = seed(client, db, "C04", 1)
    task_id, message_id = _final_message(client, db, fixture, f"根据《{SOURCE_TITLE}》，海燕号核定载重三千吨。")
    assert verify(client, db, fixture, [task_id])["tonnage_cited"]
    db.execute("UPDATE chat_messages SET content=? WHERE message_id=?", (f"根据《{SOURCE_TITLE}》，海燕号排水量三千吨。", message_id))
    assert not verify(client, db, fixture, [task_id])["tonnage_cited"]
    db.execute("UPDATE chat_messages SET content='海燕号核定载重三千吨。' WHERE message_id=?", (message_id,))
    assert not verify(client, db, fixture, [task_id])["tonnage_cited"]


@pytest.mark.parametrize("case", ["known_unbound", "missing_binding_field", "other_library", "bound", "failed_receipt"])
def test_raw_document_fallback_requires_observed_library_configuration(client, db, case):
    fixture = seed(client, db, "C04", 1)
    project = fixture["project_id"]
    response = client.post(f"/api/knowledge/{project}/libraries", json={"name": "航海资料库"})
    response.raise_for_status()
    library = response.json()
    imported = client.post(f"/api/knowledge/{project}/documents", data={"category": library["library_id"]},
        files={"file": (SOURCE_TITLE, SOURCE.encode(), "text/plain")})
    imported.raise_for_status()
    task_id, _ = _final_message(client, db, fixture, f"《{SOURCE_TITLE}》原文载重三千吨，资料库未绑定语义索引模型，已直接读取原文。")
    args = {"operation": "knowledge.create_library", "path": {"project_id": project}}
    if case == "missing_binding_field":
        library.pop("embedding_model_config_id")
    elif case == "other_library":
        library["library_id"] = "another-library"
    elif case == "bound":
        library["embedding_model_config_id"] = "configured-model"
    result = {"outcome": "ok", "data": {"operation_key": "knowledge.create_library", "status_code": 201, "data": library}}
    db.execute("INSERT INTO workspace_assistant_actions(task_id,logical_action_id,operation_key,arguments_hash,arguments_json,task_revision,state,result_json) VALUES(?,'library','execute_operation',?,?,1,?,?)",
        (task_id, fingerprint(args), json.dumps(args), "failed" if case == "failed_receipt" else "succeeded", json.dumps(result)))
    assert verify(client, db, fixture, [task_id])["retrieval_limit_reported"] is (case == "known_unbound")


def test_real_web_mount_serves_ui_and_keeps_api_authentication(tmp_path):
    import httpx
    with live_server(SimpleNamespace(web=True, port=0), tmp_path / "web-runtime") as (app, client, url):
        assert client.get("/health").status_code == 200
        assert "__NOVEL_OS_CONN__" in client.get("/").text
        assert httpx.get(url + "/api/projects").status_code == 401
        fixture = seed(client, app.state.db, "C10", 1)
        assert fixture["project_id"]
        assert app.state.db.query_scalar("SELECT COUNT(*) FROM agent_runs") == 0


def test_shutdown_keeps_service_alive_for_inflight_settlement(tmp_path):
    import httpx
    import threading
    meter = InvocationMeter(budget={}, configurations={}, output=tmp_path)
    meter.calls = [{"status": "running", "tokens": None, "cost": None, "reserved_tokens": 20}]
    observed = []
    with live_server(SimpleNamespace(web=False, port=0), tmp_path / "drain-runtime", meter) as (_, client, url):
        headers = dict(client.headers)
        def settle():
            while not meter.closed:
                time.sleep(.01)
            time.sleep(.3)
            try:
                observed.append(httpx.get(url + "/health", headers=headers, timeout=2).status_code)
            finally:
                with meter.lock:
                    meter.calls[0].update(status="completed", tokens=20)
        worker = threading.Thread(target=settle)
        worker.start()
    worker.join(timeout=3)
    assert observed == [200]
    assert meter.closed and meter.resources_drained


def test_explicit_role_configurations_satisfy_real_resolver_without_model_calls(client, db, tmp_path, monkeypatch):
    from services.secret_store import SecretStore
    from models.resolver import ModelResolver
    monkeypatch.setattr(SecretStore, "load_key", lambda *_: "synthetic-test-key")
    roles = dict.fromkeys(["conversation_responder", "plot_planner", "prose_writer", "reviewer_editor", "reviser", "outline_director"], "selected")
    configs = {"selected": {"provider": {"provider_type": "openai_compatible", "display_name": "隔离服务", "base_url": "http://127.0.0.1:19999"},
        "model": {"wire_model_id": "synthetic-wire", "display_name": "合成配置", "context_window": 128000, "max_output_tokens": 8192,
                  "supports_structured": True, "supports_streaming": False}}}
    install_configurations(client, tmp_path, roles, configs, {"selected": "synthetic-ref"})
    resolver = ModelResolver(db)
    resolver.assert_ready_for(list(roles))
    assert db.query_scalar("SELECT COUNT(*) FROM agent_runs") == 0


def test_blueprint_handoff_requires_real_artifact_and_exact_author_confirmation(client, db, tmp_path):
    fixture = seed(client, db, "C07", 1)
    args = SimpleNamespace(approval_file=tmp_path / "approval.json", max_seconds=1)
    meter = SimpleNamespace(totals=lambda: {"elapsed_seconds": 2})
    with pytest.raises(RuntimeError, match="有效蓝图"):
        confirm_prepared_blueprint(client, db, fixture, args, meter, tmp_path)
    assert not db.query_one("SELECT 1 FROM workspace_assistant_dependencies WHERE task_id IN (SELECT job_id FROM jobs WHERE project_id=?)", (fixture["project_id"],))


def test_unknown_usage_keeps_token_reservation_until_run_end(tmp_path):
    model = {"wire_model_id": "fixture-wire", "price_input_per_1m": 1, "price_output_per_1m": 2}
    meter = InvocationMeter(budget={"max_calls": 20, "max_total_tokens": 900, "max_output_tokens": 700, "max_seconds": 60, "max_cost": None},
        configurations={"selected": {"provider": {"base_url": "http://127.0.0.1:19999"}, "model": model}}, output=tmp_path)
    provider = SimpleNamespace(_base_url="http://127.0.0.1:19999")
    request = CompletionRequest(model_name="fixture-wire", system_prompt="测试", messages=[], max_output_tokens=700)
    record, _, price = meter.reserve(provider, request)
    meter.finish(record, started=meter.started, usage=None, price=price, error=TimeoutError())
    assert meter.totals()["tokens"] == 0
    assert meter.totals()["unknown_token_reservation"] == 900
    with pytest.raises(LiveBudgetExceeded, match="Token"):
        meter.reserve(provider, request)


def test_ambiguous_model_configurations_are_rejected_before_calls(tmp_path, monkeypatch):
    config = {"provider": {"base_url": "http://127.0.0.1:19999"}, "model": {"wire_model_id": "same-wire"}}
    with pytest.raises(LiveBudgetExceeded, match="无法区分"):
        InvocationMeter(budget={}, configurations={"one": config, "two": config}, output=tmp_path)
    import run_configured_live
    monkeypatch.setattr(run_configured_live, "read_configuration", lambda *_: (config, "synthetic-reference"))
    args = parser().parse_args(["--scenario", "C06", "--output", str(tmp_path / "run"), "--max-calls", "10",
        "--max-total-tokens", "10000", "--max-output-tokens", "1000", "--max-seconds", "60",
        "--source-data-dir", str(tmp_path), "--model-config-id", "one", "--professional-model-config-id", "two"])
    _, _, _, missing = configuration_plan(args, selected_attempts(args))
    assert any("无法区分" in item for item in missing)


def test_exact_blueprint_approval_uses_saved_workflow_artifact(client, db, tmp_path):
    from database.job_store import JobStore
    from langgraph.checkpoint.base import empty_checkpoint
    from schemas.jobs import JobStatus
    from schemas.writing import ChapterBlueprint
    from services.workspace_agent import WorkspaceAgentStore
    from workflows.checkpointer import NovelOSCheckpointer
    fixture = seed(client, db, "C07", 1)
    parent = client.app.state.workspace_assistant.store.create(session_id=fixture["session_id"], request_id="blueprint-parent",
        request={"content": "只规划"}, budget={"max_calls": 10})
    store = JobStore(db)
    child = store.create(project_id=fixture["project_id"], chapter_id=fixture["chapters"][0], job_type="chapter_generate")
    store.transition(child["job_id"], JobStatus.RUNNING)
    store.transition(child["job_id"], JobStatus.COMPLETED)
    step_id = WorkspaceAgentStore(db).add(fixture["session_id"], parent["job_id"], "POST /api/chapters/{chapter_id}/blueprint",
        "已准备的隔离蓝图", {}, "succeeded")
    db.execute("INSERT INTO workspace_assistant_dependencies(child_job_id,task_id,source_step_id,intent_json,task_revision) VALUES(?,?,?,'{}',1)",
        (child["job_id"], parent["job_id"], step_id))
    # 本例检验批准与交接，不把预置的蓝图算成真实规划场景完成。
    blueprint = ChapterBlueprint(scene_list=[{"location": "北港", "action": "核对航线图"}], key_beats=["发现缺失的航线"],
        chapter_goal="林舟查出航线被人篡改", reader_pull={"opening_hook": "海图缺了一页", "central_question": "谁拿走了海图",
            "question_resolution": "partial", "ending_hook": "船长认出陌生笔迹", "hook_type": "suspense", "expectation_curve": "查图时发现更深的疑点"}).model_dump(mode="json")
    snapshot = empty_checkpoint()
    snapshot["channel_values"] = {"chapter_blueprint": blueprint}
    NovelOSCheckpointer(db, job_id=child["job_id"]).put({"configurable": {"thread_id": child["thread_id"], "checkpoint_ns": ""}},
        snapshot, {"source": "input", "step": 0, "parents": {}}, {})
    saved = client.get(f"/api/jobs/{child['job_id']}/workflow-state").json()
    content = {"job_id": child["job_id"], "chapter_id": fixture["chapters"][0], "blueprint": saved["blueprint"], "blueprint_hash": saved["blueprint_hash"]}
    approval = tmp_path / "approval.json"
    approval.write_text(json.dumps({"approvals": [{"kind": "blueprint", "id": child["job_id"], "fingerprint": fingerprint(content), "approved": True}]}), encoding="utf-8")
    args = SimpleNamespace(approval_file=approval, max_seconds=10)
    started = time.monotonic()
    meter = SimpleNamespace(totals=lambda: {"elapsed_seconds": time.monotonic() - started})
    confirmed = confirm_prepared_blueprint(client, db, fixture, args, meter, tmp_path)
    assert confirmed == content == fixture["confirmed_blueprint"]
    assert (tmp_path / f"blueprint-approval-{fixture['session_id']}.json").is_file()
    assert db.query_scalar("SELECT COUNT(*) FROM agent_runs") == 0
