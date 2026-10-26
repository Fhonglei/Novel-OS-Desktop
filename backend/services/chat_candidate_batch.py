"""候选批次的精确批准、逐项凭据和失败项重试。"""

import json

from database.state_manager import CanonWriteError
from database.workspace_assistant_store import digest


def _items(row):
    payload = json.loads(row["payload"])
    items = payload.get("items")
    if row["action_type"] != "create_candidate_proposal" or not isinstance(items, list) or not items:
        raise CanonWriteError("只有包含条目的候选提案支持按项批准。")
    return payload, items


def _register(db, request_id, items, selected):
    for index, item in enumerate(items):
        db.execute("""INSERT INTO chat_candidate_batch_items(request_id,item_index,payload_hash,state)
            VALUES(?,?,?,?)""", (request_id, index, digest(item), "approved" if index in selected else "rejected"))


def confirm_selection(db, sm, request_id, *, selected, expected_hash):
    with db.transaction():
        row = db.query_one("SELECT * FROM chat_action_requests WHERE request_id=?", (request_id,))
        if not row:
            raise CanonWriteError("提案不存在，请刷新会话。")
        payload, items = _items(row)
        if expected_hash != digest(payload):
            raise CanonWriteError("提案内容已经变化，请查看最新内容后重新批准。")
        if not selected or len(selected) != len(set(selected)) or any(type(i) is not int or not 0 <= i < len(items) for i in selected):
            raise CanonWriteError("请至少选择一项有效提案，不能重复选择或指定其他条目。")
        prior = db.query_all("SELECT * FROM chat_candidate_batch_items WHERE request_id=? ORDER BY item_index", (request_id,))
        if prior:
            if (row["status"] in {"confirmed", "executed"}
                    and {item["item_index"] for item in prior if item["state"] != "rejected"} == set(selected)
                    and all(item["payload_hash"] == digest(items[item["item_index"]]) for item in prior)):
                return row["status"]
            raise CanonWriteError("这批提案已按另一组选择处理，请刷新结果。")
        if row["status"] != "pending":
            raise CanonWriteError("提案已经批准或拒绝，不能更换本次选择。")
        _register(db, request_id, items, set(selected))
        sm.confirm_action_request(request_id)
        return "confirmed"


def _create_item(sm, project_id, raw):
    if not isinstance(raw, dict):
        raise CanonWriteError("提案条目格式不正确。")
    name = str(raw.get("name") or "").strip()
    asset_type = str(raw.get("asset_type") or "").strip()
    body = str(raw.get("content") or "").strip()
    if not name or not asset_type:
        raise CanonWriteError("提案缺少名称或设定类型。")
    fields = {"proposal": body or "待补充的候选设定"}
    if raw.get("rationale"):
        fields["rationale"] = str(raw["rationale"])
    return sm.create_asset(project_id=project_id, asset_type=asset_type, name=name, summary=body[:200] or None,
        payload={"custom_fields": fields}, status="candidate", tags=[], reason="用户逐项确认后的对话 Candidate 提案")


def execute_batch(db, sm, request_id):
    with db.transaction():
        row = db.query_one("SELECT * FROM chat_action_requests WHERE request_id=?", (request_id,))
        _, items = _items(row)
        if row["status"] not in {"confirmed", "executed"}:
            raise CanonWriteError("这批候选尚未批准或已被拒绝，不可执行。")
        records = db.query_all("SELECT * FROM chat_candidate_batch_items WHERE request_id=? ORDER BY item_index", (request_id,))
        if not records:
            if row["status"] == "executed":
                raise CanonWriteError("旧批次已执行，请核对原结果，不能重新创建。")
            _register(db, request_id, items, set(range(len(items))))
            records = db.query_all("SELECT * FROM chat_candidate_batch_items WHERE request_id=? ORDER BY item_index", (request_id,))
        if len(records) != len(items) or any(item["payload_hash"] != digest(items[item["item_index"]]) for item in records):
            raise CanonWriteError("已批准的批次内容与执行凭据不一致，请核对后重新提出提案。")
        results = []
        for record in records:
            index, state, asset_id, error = record["item_index"], record["state"], record["asset_id"], record["error"]
            if state == "succeeded":
                if not db.query_one("SELECT 1 FROM bible_assets WHERE asset_id=? AND project_id=?", (asset_id, row["project_id"])):
                    raise CanonWriteError("已保存的候选已被删除，不能用重试恢复已删除内容；请先核对设定库。")
            elif state in {"approved", "failed"}:
                # Database 的嵌套事务不做局部回滚；逐项保存点避免失败项残留半条资产。
                db.execute("SAVEPOINT candidate_batch_item")
                try:
                    asset_id = _create_item(sm, row["project_id"], items[index])
                except Exception as exc:
                    db.execute("ROLLBACK TO candidate_batch_item")
                    state, error = "failed", str(exc)[:300]
                else:
                    state, error = "succeeded", None
                finally:
                    db.execute("RELEASE candidate_batch_item")
                db.execute("UPDATE chat_candidate_batch_items SET state=?,asset_id=?,error=? WHERE request_id=? AND item_index=?",
                           (state, asset_id, error, request_id, index))
            name = items[index].get("name") if isinstance(items[index], dict) else None
            results.append({"item_index": index, "name": name or f"第 {index + 1} 项", "state": state, "result_ref": asset_id, "error": error})
        created = [item["result_ref"] for item in results if item["state"] == "succeeded"]
        failures = [f"{item['name']}：{item['error']}" for item in results if item["state"] == "failed"]
        rejected = sum(item["state"] == "rejected" for item in results)
        note = f"已创建 {len(created)} 条 Candidate 提案，状态为 candidate。" if created else "这一批设定一条都没能创建。"
        if rejected:
            note += f"未批准的 {rejected} 项保持不执行。"
        if failures:
            note += f"另有 {len(failures)} 条失败：" + "；".join(failures) + "。重试只处理这些失败项。"
            sm.record_action_request_failure(request_id, result_note=note)
        elif row["status"] != "executed":
            sm.mark_action_request_executed(request_id, result_ref=created[0] if created else None, result_note=note)
        result = {"success": bool(created), "business_complete": not failures, "retryable": bool(failures),
            "result_ref": created[0] if created else None, "result_refs": created, "failures": failures,
            "item_results": results, "result_note": note}
        db.execute("""INSERT INTO chat_action_receipts(request_id,result_json) VALUES(?,?)
            ON CONFLICT(request_id) DO UPDATE SET result_json=excluded.result_json""", (request_id, json.dumps(result, ensure_ascii=False)))
        return result
