"""把已有大纲提案接到助手的人审入口，仍由 StateManager 应用批准内容。"""

import json

from database.state_manager import StateManager
from database.workspace_assistant_store import digest
from services.workspace_agent import WorkspaceAgentStore


def expose_outline_proposal(gateway, step_id, result):
    request_id = (result.get("data") or {}).get("request_id")
    row = gateway.store.db.query_one("SELECT * FROM outline_patch_proposals WHERE request_id=? AND project_id=?",
                                   (request_id, gateway.project_id))
    if not row:
        return result
    if row["applied_at"]:
        from services.workspace_operation_records import verify_outline
        asset_ids = [item["asset_id"] for item in gateway.store.db.query_all("SELECT asset_id FROM outline_asset_projections WHERE confirmed_request_id=?", (request_id,))]
        passed, evidence, message = verify_outline(gateway.store.db, request_id, asset_ids, gateway.project_id)
        result.update(data={"request_id": request_id, "asset_ids": asset_ids}, business_complete=passed, affected_entities=evidence,
                      verification={"state": "verified" if passed else "failed", "evidence": evidence, "message": message})
        gateway.store.update(step_id, "succeeded" if passed else "unverified", result)
        return result
    revision = gateway.store.db.query_scalar("SELECT revision FROM workspace_assistant_tasks WHERE job_id=?", (gateway.turn_id,))
    proposal = json.loads(row["patch_json"])
    result.update(proposal={"request_id": request_id, "hash": digest(proposal), "patch": proposal, "revision": revision},
                  waiting={"kind": "business_proposal", "step_id": step_id, "request_ids": [request_id]},
                  business_complete=False)
    gateway.store.db.execute("UPDATE chat_action_requests SET session_id=? WHERE request_id=? AND session_id IS NULL",
                            (gateway.session_id, request_id))
    gateway.store.update(step_id, "waiting_proposal", result)
    return result


def decide_outline_proposal(service, task_id, step_id, *, approved, proposal_hash):
    db = service.db
    with db.transaction():
        task = service.store.get(task_id)
        step = db.query_one("SELECT * FROM workspace_agent_steps WHERE step_id=? AND turn_id=?", (step_id, task_id))
        result = json.loads(step["result_json"] or "{}") if step else {}
        proposal = result.get("proposal") or {}
        if not proposal or proposal.get("hash") != proposal_hash:
            raise ValueError("待确认提案不存在或已变化，请刷新执行记录。")
        if step["status"] in {"succeeded", "rejected"}:
            if (step["status"] == "succeeded") != approved:
                raise ValueError("这份提案已有相反决定，不能覆盖。")
            return result
        if (step["status"] != "waiting_proposal" or proposal["revision"] != task["revision"]
                or task["job"]["status"] not in {"awaiting_user", "running"}):
            raise ValueError("任务已暂停、停止或要求已更新，请先核对原任务。")
        request_id = proposal["request_id"]
        row = db.query_one("SELECT patch_json,project_id FROM outline_patch_proposals WHERE request_id=?", (request_id,))
        if not row or row["project_id"] != task["job"]["project_id"] or digest(json.loads(row["patch_json"])) != proposal_hash:
            raise ValueError("大纲提案的范围或内容已变化，请重新核对。")
        state = StateManager(db)
        if approved:
            state.confirm_action_request(request_id)
            asset_ids = state.apply_confirmed_outline_patch(request_id)
            from services.workspace_operation_records import verify_outline
            passed, evidence, message = verify_outline(db, request_id, asset_ids, row["project_id"])
            if not passed:
                raise ValueError(message)
            result.update(data={"request_id": request_id, "asset_ids": asset_ids}, business_complete=True, affected_entities=evidence,
                          verification={"state": "verified", "message": message, "evidence": evidence})
        else:
            state.reject_action_request(request_id, reason="作者在助手中拒绝了这份大纲提案")
            result.update(business_complete=False, message="作者拒绝了大纲提案，原大纲未改变。")
        result.pop("waiting", None)
        WorkspaceAgentStore(db).update(step_id, "succeeded" if approved else "rejected", result)
    service.on_idle(task_id)
    return result
