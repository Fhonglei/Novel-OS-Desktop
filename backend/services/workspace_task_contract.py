"""将模型整理的任务目标转为可回读的检查，基准由服务器取实际值。"""

import json

from database.workspace_assistant_store import digest, encoded
from schemas.workspace_operations import CHAPTER_CONTRACT_FIELDS


FIELDS = set(CHAPTER_CONTRACT_FIELDS)


def update_contract(gateway, *, goals, prohibitions, acceptance, completion_mode=None):
    db = gateway.store.db
    if not gateway.durable:
        return
    row = db.query_one("SELECT contract_json,revision FROM workspace_assistant_tasks WHERE job_id=?", (gateway.turn_id,))
    contract = json.loads(row["contract_json"])
    previous = {item["item_id"]: item for item in contract.get("checks", [])}
    revised = contract.get("checks_revision", row["revision"]) != row["revision"]
    if completion_mode is not None:
        if completion_mode not in {"business", "read_only"}:
            raise ValueError("完成方式必须为业务产物或只读调查。")
        if contract.get("completion_mode") == "business" and completion_mode == "read_only" and not revised:
            raise ValueError("同版业务目标不能改为只读调查来绕过未完成产物。")
        contract["completion_mode"] = completion_mode
    checks = []
    seen = set()
    for item in acceptance:
        if set(item) - {"item_id", "chapter_id", "field", "kind", "expected"} or not {"item_id", "chapter_id", "field", "kind"} <= set(item):
            raise ValueError("验收项需包含 item_id、chapter_id、field 和 kind。")
        if item["item_id"] in seen or item["field"] not in FIELDS or item["kind"] not in {"equals", "unchanged"}:
            raise ValueError("验收项标识重复、字段或判断方式不支持。")
        seen.add(item["item_id"])
        chapter = db.query_one("SELECT * FROM chapters WHERE chapter_id=? AND project_id=?", (item["chapter_id"], gateway.project_id))
        if not chapter:
            raise ValueError("验收章节不属于当前作品，请先读取真实章节 ID。")
        check = dict(item)
        old = previous.get(item["item_id"])
        if old and any(old[k] != item[k] for k in ("chapter_id", "field", "kind")):
            raise ValueError("验收项不能改换对象或判据，请保留原检查并新增检查项。")
        if item["kind"] == "unchanged":
            baseline = contract.get("initial_chapters", {}).get(item["chapter_id"], {}).get(item["field"])
            if baseline is None:
                raise ValueError("该章节缺少任务开始时的基准，不能证明未改动；请核对历史或使用明确的预期值。")
            check["baseline_hash"] = baseline
        elif "expected" not in item:
            raise ValueError("equals 验收项必须填写 expected。")
        elif old and not revised and old.get("expected") != item["expected"]:
            raise ValueError("同一版要求不能改写原验收值，请保留原目标；作者追加要求后才能修订。")
        checks.append(check)
    # 不允许模型通过删掉尚未完成的目标绕过终验。
    combined = {**({} if revised else previous), **{item["item_id"]: item for item in checks}}
    contract.update(goals=list(dict.fromkeys([*contract.get("goals", []), *goals])),
                    prohibitions=list(dict.fromkeys([*contract.get("prohibitions", []), *prohibitions])),
                    checks=list(combined.values()), revision=row["revision"], checks_revision=row["revision"])
    db.execute("UPDATE workspace_assistant_tasks SET contract_json=? WHERE job_id=?", (encoded(contract), gateway.turn_id))


def completion_evidence_missing(db, task_id, contract, catalog):
    """空检查集不是完成证据；查询不能充当候选、稿件或写入产物。"""
    if contract.get("checks"):
        return False
    rows = db.query_all("SELECT operation,status,result_json FROM workspace_agent_steps WHERE turn_id=?", (task_id,))
    for row in rows:
        if row["status"] == "rejected":
            # 作者已否决操作；原写入目标不再要求执行，仍由其他终验检查余项。
            return False
        if row["status"] != "succeeded" or row["operation"] == "PLAN workspace":
            continue
        if row["operation"] in {"OPEN workspace", "SET preferences"}:
            return False
        try:
            operation = catalog.resolve(row["operation"])
        except ValueError:
            continue
        if operation.effect != "read":
            result = json.loads(row["result_json"] or "{}")
            if result.get("verification", {}).get("state") == "verified":
                return False
    # 候选提案只有执行凭据和已落库产物均存在时才提供完成证据。
    proposals = db.query_all("SELECT result_json,task_revision FROM workspace_assistant_actions WHERE task_id=? AND operation_key='propose_settings'", (task_id,))
    for row in proposals:
        saved = json.loads(row["result_json"] or "{}")
        rejected = saved.get("waiting", {}).get("request_ids", [])
        if rejected and contract.get("revision", 1) > row["task_revision"] and all(
            db.query_scalar("SELECT status FROM chat_action_requests WHERE request_id=?", (key,)) == "rejected" for key in rejected
        ):
            return False
        for result in saved.get("results", []):
            refs = result.get("result_refs") or [result.get("result_ref")]
            if refs and all(ref and db.query_one("SELECT 1 FROM bible_assets WHERE asset_id=? AND project_id=?", (ref, contract["project_id"])) for ref in refs):
                return False
    if contract.get("completion_mode") == "read_only" and contract.get("goals"):
        reads = db.query_all("SELECT operation_key,arguments_json,result_json FROM workspace_assistant_actions WHERE task_id=? AND state='succeeded'", (task_id,))
        for row in reads:
            if row["operation_key"] in {"read_project_info", "read_settings", "read_outline", "read_chapter", "search_knowledge"}:
                return False
            if row["operation_key"] == "read_workspace":
                result = json.loads(row["result_json"] or "{}")
                if result.get("data", {}).get("verification", {}).get("state") == "verified":
                    return False
    return True


def verify_contract(db, contract, project_id):
    evidence = []
    for chapter_id, baseline in contract.get("protected_chapters", {}).items():
        row = db.query_one("SELECT * FROM chapters WHERE chapter_id=? AND project_id=?", (chapter_id, project_id))
        evidence.append({"item_id": "作者保护章节:" + chapter_id, "chapter_id": chapter_id,
                         "passed": row is not None and all(digest(row[field]) == expected for field, expected in baseline.items())})
    for item in contract.get("checks", []):
        row = db.query_one("SELECT * FROM chapters WHERE chapter_id=? AND project_id=?", (item["chapter_id"], project_id))
        actual = row[item["field"]] if row else None
        passed = row is not None and (digest(actual) == item["baseline_hash"] if item["kind"] == "unchanged" else actual == item["expected"])
        evidence.append({"item_id": item["item_id"], "chapter_id": item["chapter_id"], "field": item["field"],
                         "passed": passed, "actual_hash": digest(actual), "updated_at": row["updated_at"] if row else None})
    return evidence


def describe_contract(db, task, *, before_revision=None):
    """按需回读当前验收和修订，不向任务列表发送整本作品的基准内容。"""
    contract = task["contract"]
    checks = verify_contract(db, contract, task["job"]["project_id"])
    labels = {}
    for item in checks:
        chapter_id = item["chapter_id"]
        if chapter_id not in labels:
            row = db.query_one("SELECT chapter_number,title FROM chapters WHERE chapter_id=? AND project_id=?", (chapter_id, task["job"]["project_id"]))
            labels[chapter_id] = f"第 {row['chapter_number']} 章 {row['title']}" if row else "章节已不存在"
        item["chapter_label"] = labels[chapter_id]
    rows = db.query_all("SELECT revision,content,created_at FROM workspace_assistant_revisions WHERE task_id=?"
        + (" AND revision<?" if before_revision is not None else "") + " ORDER BY revision DESC LIMIT 21",
        (task["job_id"], before_revision) if before_revision is not None else (task["job_id"],))
    return {"goals": contract.get("goals", []), "prohibitions": contract.get("prohibitions", []),
            "acceptance": checks, "revisions": [dict(row) for row in rows[:20]],
            "next_revision_cursor": rows[19]["revision"] if len(rows) > 20 else None}


def unresolved_failures(db, task_id, revision, catalog):
    """保留失败目标；只有同一业务目标的后续成功才能解除，普通查询不能代替修复。"""
    pending = {}
    preflight_pending = {}
    scope = db.query_one("SELECT t.session_id,j.project_id FROM workspace_assistant_tasks t JOIN jobs j ON j.job_id=t.job_id WHERE t.job_id=?", (task_id,))
    rows = db.query_all("""SELECT * FROM workspace_assistant_actions WHERE task_id=?
        AND task_revision=? AND operation_key!='$model' ORDER BY rowid""", (task_id, revision))
    for row in rows:
        arguments = json.loads(row["arguments_json"])
        tool = row["operation_key"]
        result = json.loads(row["result_json"] or "{}")
        label = tool
        if tool in {"execute_operation", "read_workspace"}:
            try:
                operation = catalog.resolve(arguments.get("operation", ""))
                label = operation.name
                body = arguments.get("body") or {}
                identity = {key: value for key, value in body.items() if key.endswith(("_id", "_ids"))}
                if operation.effect == "create":
                    identity.update({key: body[key] for key in ("title", "name") if key in body})
                path = dict(arguments.get("path") or {})
                # 写操作只归并服务端明确证明未派发的路径错误；请求正文、查询、附件
                # 必须完全一致，只补任务已确定的作品/会话范围，不猜卷章或其他对象。
                preflight_path = dict(path)
                for field in ("project_id", "session_id"):
                    if "{" + field + "}" in operation.route and field not in preflight_path and scope and scope[field]:
                        preflight_path[field] = scope[field]
                preflight_key = (operation.operation_key, digest(preflight_path), digest(body),
                                 digest(arguments.get("query") or {}), arguments.get("attachment_id"))
                if (tool == "execute_operation" and operation.effect != "read" and row["state"] == "failed"
                        and (result.get("data") or {}).get("preflight_rejection") == "path_parameters"
                        and (result.get("data") or {}).get("executed") is False):
                    preflight_pending[preflight_key] = label + "（" + row["logical_action_id"] + "）"
                    continue
                if row["state"] == "succeeded" and (result.get("data") or {}).get("verification", {}).get("state") == "verified":
                    preflight_pending.pop(preflight_key, None)
                if tool == "read_workspace" and operation.effect == "read":
                    # 只读查询遗漏当前作品或会话时，目标可由持久化任务唯一确定；
                    # 显式指定的其他范围、未知卷章及写操作都不能借此解除失败。
                    for field in ("project_id", "session_id"):
                        if "{" + field + "}" in operation.route and field not in path and scope and scope[field]:
                            path[field] = scope[field]
                if tool == "read_workspace" and operation.operation_key == "chat.read_workspace_attachment":
                    # 附件 ID 放错参数位置后仍可查证并修正；只归并同一附件与本任务会话，
                    # 不能用另一份资料的成功读取掩盖原失败，更不放宽任何写操作的目标。
                    if "attachment_id" not in path and arguments.get("attachment_id"):
                        path["attachment_id"] = arguments["attachment_id"]
                key = (operation.operation_key, digest(path), digest(identity))
            except ValueError:
                key = (tool, digest(arguments))
            resolved = (result.get("data") or {}).get("verification", {}).get("state") in {"verified", "pending"}
        else:
            key = (tool,) if tool in {"discover_operations", "update_plan"} else (tool, digest(arguments))
            resolved = result.get("outcome") == "ok"
        if row["state"] == "failed":
            pending[key] = label + "（" + row["logical_action_id"] + "）"
        elif row["state"] == "succeeded" and resolved:
            pending.pop(key, None)
    return [*pending.values(), *preflight_pending.values()]
