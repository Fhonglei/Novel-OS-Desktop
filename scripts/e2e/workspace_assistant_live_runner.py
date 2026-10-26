"""共享的真实助手验收调度；只使用作者明确选择的模型。"""

import argparse
from contextlib import contextmanager, nullcontext
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from workspace_assistant_scenarios import SCENARIOS, seed, verify, fingerprint, automatic_step_allowed, automatic_candidate_allowed


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--source-data-dir", type=Path)
    result.add_argument("--model-config-id")
    choice = result.add_mutually_exclusive_group(required=True)
    choice.add_argument("--scenario", choices=SCENARIOS)
    choice.add_argument("--suite", choices=("core", "extended", "all"))
    result.add_argument("--variant", choices=("1", "2", "3", "all"), default="1")
    result.add_argument("--role-model", action="append", default=[], metavar="AGENT_ID=MODEL_CONFIG_ID")
    result.add_argument("--professional-model-config-id", help="明确把所需专业职责都绑定到此配置")
    result.add_argument("--output", type=Path, required=True)
    for name in ("max-calls", "max-total-tokens", "max-output-tokens", "max-seconds"):
        result.add_argument("--" + name, type=int, required=True)
    result.add_argument("--max-cost", type=float)
    result.add_argument("--approval-file", type=Path, help="人工审阅后的精确审批清单，不支持通配")
    result.add_argument("--web", action="store_true", help="提供真实浏览器界面，供导航、偏好及创作人审")
    result.add_argument("--headed", action="store_true", help="显示验收浏览器，供作者直接审阅")
    result.add_argument("--port", type=int, default=0)
    result.add_argument("--dry-run", action="store_true")
    return result


def selected_attempts(args):
    scenarios = [args.scenario] if args.scenario else [key for key, item in SCENARIOS.items() if args.suite == "all" or item["suite"] == args.suite]
    variants = [1, 2, 3] if args.variant == "all" else [int(args.variant)]
    return [{"id": f"{key}-{variant}", "scenario": key, "variant": variant, "suite": SCENARIOS[key]["suite"]} for key in scenarios for variant in variants]


def configuration_plan(args, attempts):
    needed = sorted({role for item in attempts for role in SCENARIOS[item["scenario"]]["roles"]})
    roles = dict.fromkeys(needed, args.professional_model_config_id)
    for item in args.role_model:
        if "=" not in item:
            raise ValueError("专业模型映射使用 AGENT_ID=MODEL_CONFIG_ID。")
        role, config_id = item.split("=", 1)
        if role not in needed or not config_id:
            raise ValueError("专业职责不属于所选场景，或缺少配置 ID。")
        roles[role] = config_id
    selected = {"conversation_responder": args.model_config_id, **roles}
    missing = [role for role, config_id in selected.items() if not config_id]
    if not args.source_data_dir:
        missing.append("source-data-dir")
    configurations, refs = {}, {}
    if args.source_data_dir:
        from run_configured_live import read_configuration
        for config_id in set(selected.values()) - {None}:
            configurations[config_id], refs[config_id] = read_configuration(args.source_data_dir, config_id)
    from workspace_assistant_meter import configuration_conflicts
    missing.extend(configuration_conflicts(configurations))
    if any(item["scenario"] in {"C01", "C10"} for item in attempts) and not args.web:
        missing.append("web（导航与偏好需要真实浏览器）")
    return selected, configurations, refs, missing


def write_report(output, report):
    (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def infrastructure_outage(calls):
    """同一配置连续三次连接失败时停止批次，保留原调用和未运行实例。"""
    recent = calls[-3:]
    unavailable = {"upstream_unavailable", "rate_limited", "timeout", "network", "auth_failed"}
    if len(recent) != 3 or any(call.get("status") != "failed" or
            call.get("error_category") not in unavailable for call in recent):
        return None
    configurations = {call.get("model_config_id") for call in recent}
    if len(configurations) != 1 or None in configurations:
        return None
    return {"model_config_id": recent[-1]["model_config_id"],
        "call_numbers": [call["call_number"] for call in recent],
        "attempts": [call.get("attempt") for call in recent],
        "error_categories": [call["error_category"] for call in recent],
        "status_codes": [call.get("status_code") for call in recent]}


def verify_completed_replay(client, db, fixture, task, meter):
    """重复继续已完成任务，不得新建对象或再次调用模型。"""
    def objects():
        return {table: [dict(row) for row in db.query_all(f"SELECT * FROM {table} WHERE project_id=? ORDER BY rowid", (fixture["project_id"],))]
                for table in ("volumes", "chapters")}
    before, calls = fingerprint(objects()), meter.totals()["calls"]
    responses = []
    for _ in range(2):
        response = client.post(f"/api/chat/sessions/{fixture['session_id']}/tasks/{task['task_id']}/resume")
        response.raise_for_status()
        value = response.json()
        responses.append({"task_id": value["task_id"], "status": value["status"]})
    after, final_calls = fingerprint(objects()), meter.totals()["calls"]
    return {"responses": responses, "objects_before": before, "objects_after": after,
        "calls_before": calls, "calls_after": final_calls,
        "verified": all(value == {"task_id": task["task_id"], "status": "completed"} for value in responses)
            and before == after and calls == final_calls}


def approved_by_author(path, kind, identity, content):
    if path is None or not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    exact = {"kind": kind, "id": identity, "fingerprint": fingerprint(content), "approved": True}
    return (isinstance(data, dict) and isinstance(data.get("approvals"), list)
        and any(isinstance(item, dict) and item.get("approved") is True and all(item.get(key) == value for key, value in exact.items())
                for item in data["approvals"]))


@contextmanager
def correction_fault(fixture):
    """只注入一次无副作用参数拒绝，后续查证和修正必须由真实模型决定。"""
    from services import workspace_local_operations
    original = workspace_local_operations.execute_local_operation
    fired = False
    def execute(db, operation, path, body):
        nonlocal fired
        if not fired and operation == "PUT /api/chapters/{chapter_id}" and path.get("chapter_id") == fixture["chapters"][0]:
            fired = True
            return {"status_code": 422, "data": {"detail": "隔离验收注入了一次参数契约拒绝，尚未写入；请读取当前契约和章节后重新核对请求。"}}
        return original(db, operation, path, body)
    if fixture["scenario"] == "C14":
        workspace_local_operations.execute_local_operation = execute
    try:
        yield
    finally:
        workspace_local_operations.execute_local_operation = original


@contextmanager
def live_server(args, directory, meter=None):
    from main import create_app
    from utils.paths import RuntimePaths
    import httpx
    import uvicorn
    token = "isolated-assistant-" + uuid4().hex
    sock = socket.socket()
    sock.bind(("127.0.0.1", args.port))
    port = sock.getsockname()[1]
    sock.listen(128)
    paths = RuntimePaths.resolve(str(directory))
    if args.web:
        from web_main import build_web_app
        outer = build_web_app(token, paths, port)
        app = next(route.app for route in outer.routes if getattr(route, "name", None) == "api")
    else:
        app = outer = create_app(launch_token=token, paths=paths)
    server = uvicorn.Server(uvicorn.Config(outer, host="127.0.0.1", port=port, log_level="warning"))
    worker = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    if meter is not None:
        meter.resources_drained = False
    worker.start()
    try:
        deadline = time.monotonic() + 40
        while not server.started:
            if not worker.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("隔离验收服务未能启动。")
            time.sleep(.1)
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"X-Novel-OS-Token": token}, timeout=30) as client:
            yield app, client, f"http://127.0.0.1:{port}"
    finally:
        if meter is not None:
            with meter.lock:
                meter.closed = True
            # 截止后只结算已发出的调用；先让模型线程交回结果，再关闭事件循环。
            # 这不是新的调用预算，也不会重试网络请求。
            drain_deadline = time.monotonic() + 180
            while meter.totals()["active_calls"] and time.monotonic() < drain_deadline:
                time.sleep(.25)
        server.should_exit = True
        worker.join(timeout=30)
        sock.close()
        if meter is not None:
            meter.resources_drained = not worker.is_alive() and meter.totals()["active_calls"] == 0
        if worker.is_alive():
            raise RuntimeError("隔离服务仍在结束在途调用，调用闸门保持关闭，不启动后续场景。")


def install_configurations(client, source, selected, configurations, refs):
    from services.secret_store import SecretStore
    installed = {}
    for config_id, config in configurations.items():
        key = SecretStore(source / "secrets").load_key(refs[config_id])
        response = client.post("/api/providers", json={**config["provider"], "api_key": key})
        del key
        response.raise_for_status()
        model = client.post("/api/models", json={**config["model"], "provider_id": response.json()["provider_id"]})
        model.raise_for_status()
        installed[config_id] = model.json()["model_config_id"]
    for role, config_id in selected.items():
        client.put(f"/api/agents/{role}/binding", json={"model_config_id": installed[config_id]}).raise_for_status()
    client.put("/api/capability-bindings/conversation_reasoning", json={"model_config_id": installed[selected["conversation_responder"]]}).raise_for_status()
    if selected.get("outline_director"):
        client.put("/api/capability-bindings/planning_reasoning", json={"model_config_id": installed[selected["outline_director"]]}).raise_for_status()


def drive_task(client, app, fixture, content, args, meter, report, output):
    prefix = f"/api/chat/sessions/{fixture['session_id']}"
    totals = meter.totals()
    budget = {"max_calls": max(1, min(200, args.max_calls - totals["calls"])),
        "max_total_tokens": max(1, min(2000000, args.max_total_tokens - totals["tokens"])),
        "max_output_tokens": min(32000, args.max_output_tokens),
        "max_seconds": max(1, min(14400, int(args.max_seconds - totals["elapsed_seconds"]))), "max_cost": args.max_cost}
    response = client.post(prefix + "/tasks", json={"request_id": uuid4().hex, "content": content, "requested_action": "execute", "budget": budget})
    response.raise_for_status()
    task_id = response.json()["task_id"]
    report["task_ids"].append(task_id)
    seen_questions = set()
    try:
        while meter.totals()["elapsed_seconds"] < args.max_seconds:
            task = client.get(prefix + "/tasks/" + task_id).json()
            report["last_task"] = task
            if task["status"] in {"completed", "failed", "cancelled", "paused"}:
                return task
            steps = client.get(prefix + f"/tasks/{task_id}/steps", params={"limit": 100}).json()["items"]
            pending = []
            if fixture["scenario"] == "C04":
                fixture["library_ids"] = [row["library_id"] for row in app.state.db.query_all(
                    "SELECT library_id FROM knowledge_libraries WHERE project_id=? AND name='航海资料库'", (fixture["project_id"],))]
            for step in steps:
                if step["status"] == "pending":
                    if fixture["scenario"] == "C13" and step["arguments"].get("path", {}).get("chapter_id") == fixture["chapters"][3] and not fixture.get("revised"):
                        client.post(prefix + f"/tasks/{task_id}/revisions", json={"request_id": "protect-fourth", "content": "第四章先别动，其他继续；已经改好的保留。"}).raise_for_status()
                        fixture["revised"] = True
                        report["interventions"].append("在第四章动作派发前追加要求")
                        break
                    preview = {"operation": step["operation"], "arguments": step["arguments"]}
                    if automatic_step_allowed(step, fixture) or approved_by_author(args.approval_file, "operation", step["step_id"], preview):
                        client.post(prefix + f"/steps/{step['step_id']}/decision", json={"approved": True}).raise_for_status()
                        report["framework_confirmations"] += 1
                    else:
                        pending.append({"kind": "operation", "id": step["step_id"], "fingerprint": fingerprint(preview), "content": preview})
                if step["status"] == "waiting_proposal":
                    proposal = step["result"]["proposal"]
                    if approved_by_author(args.approval_file, "outline", proposal["request_id"], proposal["patch"]):
                        client.post(prefix + f"/tasks/{task_id}/proposals/{step['step_id']}/decision", json={"approved": True, "proposal_hash": proposal["hash"]}).raise_for_status()
                        report["framework_confirmations"] += 1
                    else:
                        pending.append({"kind": "outline", "id": proposal["request_id"], "fingerprint": fingerprint(proposal["patch"]), "content": proposal["patch"]})
            if task["status"] == "awaiting_user":
                rows = app.state.db.query_all("SELECT * FROM chat_action_requests WHERE session_id=? AND action_type='create_candidate_proposal' AND status='pending'", (fixture["session_id"],))
                for row in rows:
                    payload = json.loads(row["payload"])
                    if automatic_candidate_allowed(row, fixture) or approved_by_author(args.approval_file, "candidate", row["request_id"], payload):
                        client.post(f"/api/chat/actions/{row['request_id']}/confirm").raise_for_status()
                        client.post("/api/chat/actions/execute", json={"request_id": row["request_id"]}).raise_for_status()
                        report["framework_confirmations"] += 1
                    else:
                        pending.append({"kind": "candidate", "id": row["request_id"], "fingerprint": fingerprint(payload), "content": payload})
                if task.get("waiting_kind") == "answer" and task.get("pending_question") not in seen_questions:
                    seen_questions.add(task["pending_question"])
                    report["model_questions"].append(task["pending_question"])
                pending.extend({"kind": "child_review", "id": child["job_id"], "content": child} for child in task.get("children", []) if child["status"] == "awaiting_user")
            (output / "pending-approvals.json").write_text(json.dumps({"task_id": task_id, "pending": pending,
                "instruction": "动态创作内容请在真实界面审阅。命令文件只接受 kind、id、fingerprint 与 approved=true 的精确记录。"}, ensure_ascii=False, indent=2), encoding="utf-8")
            time.sleep(.25)
        return report["last_task"]
    finally:
        if report.get("last_task", {}).get("status") not in {"completed", "failed", "cancelled"}:
            client.post(prefix + f"/tasks/{task_id}/pause")


def confirm_prepared_blueprint(client, db, fixture, args, meter, output):
    jobs = db.query_all("""SELECT j.job_id FROM jobs j JOIN workspace_assistant_dependencies d ON d.child_job_id=j.job_id
        WHERE j.project_id=? AND j.chapter_id=? AND j.status='completed' ORDER BY j.rowid DESC""",
        (fixture["project_id"], fixture["chapters"][0]))
    for job in jobs:
        response = client.get(f"/api/jobs/{job['job_id']}/workflow-state")
        response.raise_for_status()
        value = response.json()
        if value.get("blueprint") and value.get("blueprint_hash"):
            break
    else:
        raise RuntimeError("规划结束后没有查回有效蓝图，未启动正文任务。")
    content = {"job_id": job["job_id"], "chapter_id": fixture["chapters"][0],
        "blueprint": value["blueprint"], "blueprint_hash": value["blueprint_hash"]}
    pending = {"kind": "blueprint", "id": job["job_id"], "fingerprint": fingerprint(content), "content": content}
    (output / "pending-approvals.json").write_text(json.dumps({"pending": [pending],
        "instruction": "请审阅实际蓝图后，在 approval-file 中提供此项的精确批准记录；正文任务尚未开始。"}, ensure_ascii=False, indent=2), encoding="utf-8")
    while meter.totals()["elapsed_seconds"] < args.max_seconds:
        if approved_by_author(args.approval_file, "blueprint", job["job_id"], content):
            fixture["confirmed_blueprint"] = content
            (output / ("blueprint-approval-" + fixture["session_id"] + ".json")).write_text(json.dumps(pending, ensure_ascii=False, indent=2), encoding="utf-8")
            return content
        time.sleep(.25)
    raise RuntimeError("等待蓝图审阅已达时长上限，未启动正文任务。")


def main(argv=None):
    args = parser().parse_args(argv)
    budget = {name: getattr(args, name) for name in ("max_calls", "max_total_tokens", "max_output_tokens", "max_seconds", "max_cost")}
    if any(budget[name] <= 0 for name in budget if name != "max_cost") or (args.max_cost is not None and args.max_cost <= 0):
        raise ValueError("预算上限必须为正数。")
    output = args.output.resolve()
    source = args.source_data_dir.resolve() if args.source_data_dir else None
    if output.drive.lower() != "d:" or output.exists() or (source and (source == output or source in output.parents)):
        raise ValueError("输出必须是 D 盘上独立于配置来源的全新目录。")
    attempts = selected_attempts(args)
    selected, configurations, refs, missing = configuration_plan(args, attempts)
    report = {"run_id": uuid4().hex, "live": not args.dry_run, "budget_scope": "整个场景集，包含主助手、专业调用及失败重试",
        "budget": budget, "planned_attempts": attempts, "attempts": [], "missing_configuration": missing,
        "selected_roles": selected, "wire_models": {key: value["model"]["wire_model_id"] for key, value in configurations.items()},
        "commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip(),
        "working_diff_sha256": hashlib.sha256(subprocess.run(["git", "diff", "--binary"], cwd=ROOT, capture_output=True, check=True).stdout).hexdigest(),
        "source_hashes": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in (
            "backend/services/workspace_operations.json", "backend/workflows/workspace_assistant.py", "backend/services/chat_service.py", "backend/schemas/chat_tools.py", "backend/services/workspace_task_contract.py",
            "backend/api/knowledge_router.py", "backend/schemas/knowledge.py", "backend/services/workspace_agent.py",
            "backend/services/chat_tool_executor.py", "backend/schemas/workspace_operations.py",
            "backend/providers/litellm_provider.py", "backend/providers/stream_completion.py", "backend/providers/registry.py",
            "scripts/e2e/workspace_assistant_scenarios.py", "scripts/e2e/workspace_assistant_live_runner.py",
            "scripts/e2e/workspace_assistant_meter.py", "scripts/e2e/workspace_assistant_browser.py")},
        "full_P7_verified": False, "literary_quality": "需作者独立评价，执行成功不代表文学质量通过"}
    output.mkdir(parents=True)
    if args.dry_run:
        from main import create_app
        from utils.paths import RuntimePaths
        from services.workspace_operation_catalog import WorkspaceOperationCatalog
        inventory = WorkspaceOperationCatalog(create_app(launch_token="dry-run-only", paths=RuntimePaths.resolve(str(output / "unopened-runtime"))).openapi()).inventory()
        report.update(status="configuration_required" if missing else "ready", upstream_calls=0, key_decrypted=False,
            operation_inventory={key: inventory[key] for key in ("business_routes", "classified_routes", "unknown_routes", "stale_routes")})
        write_report(output, report)
        print(f"dry-run 完成：{len(attempts)} 个场景实例，真实调用 0 次。报告：{output / 'report.json'}")
        return 0
    if missing:
        report.update(status="configuration_required", upstream_calls=0, key_decrypted=False)
        write_report(output, report)
        raise ValueError("真实验收缺少明确配置或界面条件；详情见报告，未调用模型。")
    from workspace_assistant_meter import InvocationMeter
    meter = InvocationMeter(budget=budget, configurations=configurations, output=output)
    try:
        from workspace_assistant_browser import LiveBrowser
        with meter.install(), live_server(args, output / "data", meter) as (app, client, url), (LiveBrowser(url, output, headed=args.headed) if args.web else nullcontext()) as browser:
            report["url"] = url
            print(f"隔离验收界面：{url}；审批记录：{output / 'pending-approvals.json'}", flush=True)
            install_configurations(client, source, selected, configurations, refs)
            for attempt in attempts:
                if meter.totals()["calls"] >= args.max_calls or meter.totals()["elapsed_seconds"] >= args.max_seconds:
                    break
                meter.attempt = attempt["id"]
                attempt_started = time.monotonic()
                item = {**attempt, "task_ids": [], "framework_confirmations": 0, "model_questions": [], "interventions": []}
                report["attempts"].append(item)
                try:
                    fixture = seed(client, app.state.db, attempt["scenario"], attempt["variant"])
                    item.update(project_id=fixture["project_id"], session_id=fixture["session_id"])
                    (output / f"fixture-{attempt['id']}.json").write_text(json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8")
                    if browser:
                        browser.prepare(fixture)
                    if attempt["scenario"] == "C07":
                        preparation = drive_task(client, app, fixture, SCENARIOS["C06"]["prompts"][attempt["variant"] - 1], args, meter, item, output)
                        if preparation["status"] != "completed":
                            raise RuntimeError("真实蓝图准备尚未完成，未启动正文任务。")
                        approved = confirm_prepared_blueprint(client, app.state.db, fixture, args, meter, output)
                        item["blueprint_approval"] = {"job_id": approved["job_id"], "blueprint_hash": approved["blueprint_hash"]}
                    prompt = SCENARIOS[attempt["scenario"]]["prompts"][attempt["variant"] - 1]
                    if fixture.get("confirmed_blueprint"):
                        approved = fixture["confirmed_blueprint"]
                        prompt += f"\n作者刚审阅并批准的蓝图来源：job_id={approved['job_id']}，blueprint_hash={approved['blueprint_hash']}。"
                    with correction_fault(fixture):
                        task = drive_task(client, app, fixture, prompt, args, meter, item, output)
                    if attempt["scenario"] == "C01" and task["status"] == "completed":
                        item["completed_task_replay"] = verify_completed_replay(client, app.state.db, fixture, task, meter)
                    if browser:
                        item["browser"] = browser.verify(fixture, attempt["id"])
                    item["checks"] = verify(client, app.state.db, fixture, item["task_ids"])
                    (output / f"fixture-resolved-{attempt['id']}.json").write_text(json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8")
                    item["passed"] = task["status"] == "completed" and all(value is True for key, value in item["checks"].items() if key != "literary_quality")
                    if attempt["scenario"] == "C01":
                        item["passed"] = item["passed"] and item.get("completed_task_replay", {}).get("verified", False)
                    item["status"] = "passed" if item["passed"] else "failed_or_requires_review"
                    item["configuration_fingerprints"] = [json.loads(app.state.db.query_scalar("SELECT configuration_json FROM workspace_assistant_tasks WHERE job_id=?", (task_id,))).get("fingerprint") for task_id in item["task_ids"]]
                except Exception as exc:
                    item.update(status="failed", passed=False, error_type=type(exc).__name__)
                finally:
                    for task_id in item["task_ids"]:
                        client.post(f"/api/chat/sessions/{item['session_id']}/tasks/{task_id}/cancel", json={"include_children": True})
                    item["wall_seconds"] = round(time.monotonic() - attempt_started, 3)
                    write_report(output, report)
                if meter.totals()["active_calls"]:
                    report["stop_reason"] = "仍有在途调用，保留未知状态，停止后续场景。"
                    break
                outage = infrastructure_outage(meter.calls)
                if outage:
                    report["stop_reason"] = "同一模型配置连续三次连接失败，停止后续场景；失败仍计入原尝试，未运行项单独列出。请修复上游后使用新批次验收。"
                    report["stop_evidence"] = outage
                    break
    except Exception as exc:
        report.update(status="failed", error_type=type(exc).__name__)
    finally:
        report["usage"] = meter.totals()
        report["resources_drained"] = meter.resources_drained
        report["upstream_calls"] = len(meter.calls)
        report["groups"] = {group: {"planned": sum(item["suite"] == group for item in attempts),
            "attempted": sum(item["suite"] == group for item in report["attempts"]),
            "passed": sum(item["suite"] == group and item.get("passed", False) for item in report["attempts"]),
            "not_attempted": sum(item["suite"] == group for item in attempts) - sum(item["suite"] == group for item in report["attempts"])} for group in ("core", "extended")}
        report["status"] = "passed" if len(report["attempts"]) == len(attempts) and all(item.get("passed") for item in report["attempts"]) else "incomplete"
        write_report(output, report)
    print(f"验收结果：{report['status']}；报告：{output / 'report.json'}")
    return 0 if report["status"] == "passed" else 1
