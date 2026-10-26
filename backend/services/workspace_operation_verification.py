"""核对业务证据。传输成功只能证明接口返回，不能证明任务已完成。"""

from typing import Any

from database.connection import Database
from schemas.workspace_operations import OperationVerification, WorkspaceOperation


def verify_operation(db: Database, operation: WorkspaceOperation, result: dict[str, Any],
                     *, project_id: str, path: dict | None = None, body: dict | None = None,
                     runtime_paths=None, attachment=None) -> dict[str, Any]:
    code = result["status_code"]
    data = result.get("data")
    path, body = path or {}, body or {}
    evidence: list[dict[str, Any]] = []
    state, outcome, message = "not_verified", "executed", "接口已返回，实际结果仍待核对。"
    if code >= 400:
        state, outcome, message = "failed", "failed", "业务接口拒绝或执行失败，请根据错误核对输入。"
    elif operation.verification == "record":
        from services.workspace_operation_records import verify_record
        passed, evidence, message = verify_record(db, operation, data, path=path, body=body,
            project_id=project_id, runtime_paths=runtime_paths, attachment=attachment)
        state, outcome = ("verified", "executed") if passed else ("failed", "verification_failed")
        if not passed:
            message = "实际保存结果与请求不一致，不能宣称完成。" + message
    elif code == 202 or operation.verification == "job":
        job = data.get("job") if isinstance(data, dict) else None
        job_id = (job.get("job_id") if isinstance(job, dict) else None) or (data.get("job_id") if isinstance(data, dict) else None)
        row = db.query_one("SELECT job_id,status,project_id FROM jobs WHERE job_id=?", (job_id,)) if job_id else None
        state, outcome, message = "pending", "started", "任务已接收，仍需核对任务状态和真实产物。"
        if row:
            evidence.append(dict(row))
            if row["project_id"] != project_id:
                state, outcome, message = "failed", "verification_failed", "返回的任务不属于当前作品。"
        else:
            state, outcome, message = "failed", "verification_failed", "未找到已启动任务的记录，不能确认启动成功。"
    elif operation.verification == "response":
        state, outcome, message = "verified", "read", "已读取接口结果；查询结果不代表其他任务完成。"
    elif operation.verification == "document":
        document = data.get("document", data) if isinstance(data, dict) else {}
        row = db.query_one("SELECT document_id,project_id,category,content_hash,parse_status,char_count FROM knowledge_documents WHERE document_id=? AND project_id=?",
            (document.get("document_id"), project_id))
        if row and row["parse_status"] == "parsed" and row["char_count"] > 0:
            evidence = [dict(row)]
            state, outcome, message = "verified", "executed", "已查回资料正文。索引是否完成仍以文档的切块状态为准。"
        else:
            state, outcome, message = "failed", "verification_failed", "未查回已解析的资料正文，不能宣称导入完成。"
    elif operation.verification == "proposal":
        request_id = data.get("request_id") if isinstance(data, dict) else None
        row = db.query_one("SELECT request_id,status,project_id,payload FROM chat_action_requests WHERE request_id=? AND project_id=?", (request_id, project_id))
        if row and row["payload"] not in ("", "{}", "null"):
            evidence = [{"request_id": request_id, "status": row["status"], "project_id": project_id}]
            state, outcome, message = "verified", "executed", "已查回真实提案；准备提案已完成，是否应用仍由作者确认。"
        else:
            state, outcome, message = "failed", "verification_failed", "提案内容未保存，不能宣称提案完成。"
    elif operation.verification == "export":
        if result.get("artifact_verified"):
            evidence = [{"archive_id": data["archive_id"], "download_url": data["download_url"], "bytes": data["bytes"]}]
            state, outcome, message = "verified", "executed", "已通过下载接口回读导出件，压缩包及作品标识已核对。"
        else:
            state, outcome, message = "failed", "verification_failed", "尚未通过下载接口验证导出文件，请核对实际文件。"
    elif operation.verification in {"chapter", "volume", "project", "library"}:
        kind = operation.verification
        table = {"chapter": "chapters", "volume": "volumes", "project": "projects", "library": "knowledge_libraries"}[kind]
        key = f"{kind}_id"
        object_id = (data.get(key) if isinstance(data, dict) else None) or path.get(key)
        if kind == "library":
            row = db.query_one(f"SELECT * FROM {table} WHERE {key}=? AND project_id=?", (object_id, project_id))
        else:
            row = db.query_one(f"SELECT * FROM {table} WHERE {key}=?", (object_id,))
        if row is None or (kind != "project" and row["project_id"] != project_id):
            state, outcome, message = "failed", "verification_failed", "接口返回的对象无法在目标作品中查回，请核对结果。"
        else:
            evidence = [{"type": kind, "id": object_id, "project_id": row["project_id"],
                         "version": row["updated_at"] if "updated_at" in row.keys() else None}]
            mismatches = [field for field, value in body.items() if field in row.keys() and row[field] != value]
            state, outcome, message = ("failed", "verification_failed", "对象虽然存在，但保存字段与请求不一致：" + "、".join(mismatches)) if mismatches else ("verified", "executed", "已查回实际对象、字段及版本。")
    verification = OperationVerification(state=state, message=message, evidence=evidence)
    error = None
    if outcome in {"failed", "verification_failed"}:
        category = "version_conflict" if code == 409 else "invalid_arguments" if code in {400, 404, 422} else "upstream" if code >= 500 else "verification"
        error = {"category": category, "retryable": code in {400, 404, 409, 422},
                 "side_effects": "unknown" if code >= 500 else "none" if code >= 400 else "applied",
                 "details": data if code < 500 else None}
    return {**result, "operation_key": operation.operation_key, "outcome": outcome, "error": error,
            "verification": verification.model_dump(), "affected_entities": evidence,
            "business_complete": state == "verified" and outcome != "read"}
