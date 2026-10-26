"""操作对应的持久化证据；只允许此处登记的表和主键参与核验。"""

import json

from database.workspace_assistant_store import digest


RECORDS = {
    "models.create_model": ("model_configs", "model_config_id"),
    "models.update_model": ("model_configs", "model_config_id"),
    "models.delete_model": ("model_configs", "model_config_id"),
    "providers.delete_provider": ("model_providers", "provider_id"),
    "capability_bindings.bind_capability": ("capability_bindings", "capability_slot"),
    "capability_bindings.add_slot_fallback": ("capability_fallbacks", "fallback_id"),
    "fallbacks.move_slot_fallback": ("capability_fallbacks", "fallback_id"),
    "fallbacks.remove_slot_fallback": ("capability_fallbacks", "fallback_id"),
    "agents.bind_agent": ("agent_model_bindings", "agent_id"),
    "agents.update_agent_limits": ("agents", "agent_id"),
    "projects.create_lorebook": ("lorebook_entries", "entry_id"),
    "lorebook.update_lorebook": ("lorebook_entries", "entry_id"),
    "lorebook.delete_lorebook": ("lorebook_entries", "entry_id"),
    "projects.set_project_visibility": ("projects", "project_id"),
    "chapters.delete_chapter": ("chapters", "chapter_id"),
    "chapters.recycle_chapter": ("chapters", "chapter_id"),
    "chapters.restore_chapter": ("chapters", "chapter_id"),
    "chapters.create_patch": ("revision_patches", "patch_id"),
    "revision_patches.reject_patch": ("revision_patches", "patch_id"),
    "knowledge.update_library": ("knowledge_libraries", "library_id"),
    "knowledge.delete_library": ("knowledge_libraries", "library_id"),
    "knowledge.set_library_embedding": ("knowledge_libraries", "library_id"),
    "knowledge.delete_document": ("knowledge_documents", "document_id"),
    "projects.add_reference": ("chapter_references", "reference_id"),
    "projects.remove_reference": ("chapter_references", "reference_id"),
    "projects.create_session": ("setting_import_sessions", "session_id"),
    "setting_imports.delete_session": ("setting_import_sessions", "session_id"),
    "setting_imports.cancel": ("setting_import_sessions", "session_id"),
    "setting_imports.retry_failed": ("setting_import_sessions", "session_id"),
}

JOB_CONTROLS = {
    "jobs.pause": {"paused"}, "jobs.resume": {"running", "awaiting_user", "completed"},
    "jobs.cancel": {"cancelled"}, "jobs.dismiss": {"completed", "cancelled", "failed"},
    "jobs.rerun_node": {"running", "awaiting_user", "completed"},
    "jobs.retry_with_fallback": {"running", "awaiting_user", "completed"},
    "jobs.resume_from_checkpoint": {"running", "awaiting_user", "completed"},
}


def _object_id(data, key):
    if not isinstance(data, dict):
        return None
    if data.get(key):
        return data[key]
    for name in ("model", "provider", "library", "document", "patch", "session", "reference", "binding", "fallback"):
        nested = data.get(name)
        if isinstance(nested, dict) and nested.get(key):
            return nested[key]
    return None


def verify_outline(db, request_id, asset_ids, project_id):
    proposal = db.query_one("SELECT patch_json,applied_at FROM outline_patch_proposals WHERE request_id=? AND project_id=?", (request_id, project_id))
    evidence = [dict(row) for row in db.query_all("""SELECT a.asset_id,a.asset_type,a.project_id,a.status,p.revision,p.outline_id
        FROM bible_assets a JOIN outline_asset_projections p ON p.asset_id=a.asset_id
        WHERE p.confirmed_request_id=? AND a.project_id=?""", (request_id, project_id))]
    expected_count = len(json.loads(proposal["patch_json"]).get("items", [])) if proposal else 0
    passed = bool(proposal and proposal["applied_at"] and expected_count and len(evidence) == expected_count
                  and {row["asset_id"] for row in evidence} == set(asset_ids) and all(row["status"] in {"candidate", "plan"} for row in evidence))
    return passed, evidence, "已查回这次批准的大纲资产、投影和版本。" if passed else "已应用大纲与提案条目不一致，请核对后继续。"


def verify_record(db, operation, data, *, path, body, project_id, runtime_paths=None, attachment=None):
    name = operation.operation_key
    if name == "outline.apply_proposal":
        return verify_outline(db, path.get("request_id"), (data or {}).get("asset_ids", []), project_id)
    if name in {"knowledge.list_libraries", "knowledge.overview"}:
        libraries = data if isinstance(data, list) else (data or {}).get("libraries", [])
        actual = {row["library_id"]: dict(row) for row in db.query_all("SELECT * FROM knowledge_libraries WHERE project_id=?", (project_id,))}
        passed = bool(libraries) and {item["library_id"] for item in libraries} == set(actual)
        passed = passed and all(item.get("name") == actual[item["library_id"]]["name"] for item in libraries)
        return passed, [{"library_id": key, "project_id": project_id} for key in actual], "已查回当前作品的资料库，包括首次访问创建的内置库。"
    if name == "chapters.set_chapter_target_words":
        chapter_id = path["chapter_id"]
        actual = db.query_scalar("SELECT target_words FROM chapter_word_targets WHERE chapter_id=?", (chapter_id,))
        return actual == body["target_words"], [{"chapter_id": chapter_id, "target_words": actual}], "已查回本章目标字数；空值表示跟随作品默认。"
    if name in {"chapters.add_goal_item", "goal_items.update_goal_item", "goal_items.delete_goal_item", "chapters.split_goal_text"}:
        chapter_id = (data or {}).get("chapter_id") or path.get("chapter_id")
        chapter = db.query_one("SELECT project_id FROM chapters WHERE chapter_id=?", (chapter_id,))
        items = [dict(row) for row in db.query_all("SELECT * FROM chapter_goal_items WHERE chapter_id=? ORDER BY position", (chapter_id,))]
        passed = bool(chapter and chapter["project_id"] == project_id)
        if name == "goal_items.delete_goal_item":
            passed = passed and not db.query_one("SELECT 1 FROM chapter_goal_items WHERE item_id=?", (path["item_id"],))
        elif name == "goal_items.update_goal_item":
            actual = next((item for item in items if item["item_id"] == path["item_id"]), None)
            passed = passed and actual is not None and all(actual.get(key) == value for key, value in body.items() if value is not None)
        elif name == "chapters.add_goal_item":
            passed = passed and bool(items) and items[-1]["text"] == body["text"]
        else:
            passed = passed and bool(items)
        return passed, [{"chapter_id": chapter_id, "items": [{"item_id": item["item_id"], "text_hash": digest(item["text"]), "done": bool(item["done"])} for item in items]}], "已查回章节目标清单与实际勾选状态。"
    if name == "bible.set_tags":
        asset_id = path["asset_id"]
        tags = sorted(row["tag"] for row in db.query_all("SELECT tag FROM asset_tags WHERE asset_id=?", (asset_id,)))
        return tags == sorted(set(body["tags"])), [{"asset_id": asset_id, "tags": tags}], "已查回这条设定的实际标签。"
    if name in JOB_CONTROLS:
        job_id = path.get("job_id") or _object_id(data, "job_id")
        row = db.query_one("SELECT job_id,project_id,status FROM jobs WHERE job_id=?", (job_id,))
        passed = row is not None and row["project_id"] == project_id and row["status"] in JOB_CONTROLS[name]
        return passed, [dict(row)] if row else [], "已查回受控任务的实际状态。"
    if name not in RECORDS:
        from services.workspace_operation_artifacts import ARTIFACT_OPERATIONS, verify_artifact
        from services.workspace_operation_derived import verify_derived
        if name in ARTIFACT_OPERATIONS:
            return verify_artifact(db, name, data, path=path, body=body, project_id=project_id,
                runtime_paths=runtime_paths, attachment=attachment)
        return verify_derived(db, name, data, path=path, body=body, project_id=project_id)
    table, key = RECORDS[name]
    object_id = _object_id(data, key) or path.get(key) or (path.get("slot") if key == "capability_slot" else None)
    if object_id is None:
        return False, [], "接口没有返回可核对的对象标识。"
    conditions, params = [f"{key}=?"], [object_id]
    if table == "knowledge_libraries":
        conditions.append("project_id=?")
        params.append(project_id)
    row = db.query_one(f"SELECT * FROM {table} WHERE " + " AND ".join(conditions), params)
    deleted = operation.route.startswith("DELETE ") or (name == "agents.bind_agent" and body.get("model_config_id", "") is None)
    if deleted:
        return row is None, [{"type": table, "id": object_id, "absent": row is None}], "已核对目标记录是否删除。"
    if row is None or ("project_id" in row.keys() and row["project_id"] != project_id):
        return False, [], "未在目标范围查回对应记录。"
    stored = dict(row)
    if table == "revision_patches":
        from services.revision_patch_service import RevisionPatchService
        stored.update(RevisionPatchService(db).get(object_id).model_dump(mode="json"))
    expected = {field: value for field, value in body.items() if field in stored and not field.startswith("expected_")}
    if table == "model_configs":
        if "wire_model_id" in body:
            stored["wire_model_id"] = db.query_scalar("SELECT wire_model_id FROM model_config_identity WHERE model_config_id=?", (object_id,)) or stored["model_name"]
            expected["wire_model_id"] = body["wire_model_id"]
        if "extra_body" in body:
            extra = db.query_scalar("SELECT extra_body FROM model_request_options WHERE model_config_id=?", (object_id,))
            stored["extra_body"] = json.loads(extra) if extra else None
            expected["extra_body"] = body["extra_body"]
        if "discovered_from" in body:
            stored["discovered_from"] = db.query_scalar("SELECT discovered_from FROM model_config_identity WHERE model_config_id=?", (object_id,))
            expected["discovered_from"] = body["discovered_from"]
    if name == "agents.update_agent_limits" and body.get("clear_max_cost"):
        expected["max_cost"] = None
    if table == "lorebook_entries":
        if body.get("tags") is not None:
            stored["tags"] = sorted(row["tag"] for row in db.query_all("SELECT tag FROM lorebook_tags WHERE entry_id=?", (object_id,)))
            expected["tags"] = sorted(set(body["tags"]))
        for flag, field in (("clear_max_tokens", "max_tokens"), ("clear_scope_ref", "scope_ref_id")):
            if body.get(flag):
                expected[field] = None
    if name == "projects.set_project_visibility":
        stored["is_hidden"] = bool(db.query_scalar("SELECT is_hidden FROM project_visibility WHERE project_id=?", (object_id,)))
        expected["is_hidden"] = body["is_hidden"]
    if name == "knowledge.set_library_embedding":
        stored["model_config_id"] = db.query_scalar("SELECT model_config_id FROM knowledge_library_embeddings WHERE project_id=? AND library_id=?", (project_id, object_id))
        expected["model_config_id"] = body["model_config_id"]
    if name in {"chapters.recycle_chapter", "chapters.restore_chapter"}:
        stored["recycled"] = bool(db.query_one("SELECT 1 FROM chapter_lifecycle WHERE chapter_id=?", (object_id,)))
        expected["recycled"] = name == "chapters.recycle_chapter"
    if name == "revision_patches.reject_patch":
        expected["status"] = "rejected"
        expected.pop("reason", None)
        expected["reject_reason"] = body.get("reason", "").strip()
    if name == "setting_imports.cancel":
        expected["status"] = "cancelled"
    if name == "setting_imports.retry_failed":
        stored["failed_chunks"] = db.query_scalar("SELECT COUNT(*) FROM setting_import_chunks WHERE session_id=? AND status='failed'", (object_id,))
        expected["failed_chunks"] = 0
    mismatches = [field for field, value in expected.items() if stored.get(field) != value]
    evidence = [{"type": table, "id": object_id, "project_id": stored.get("project_id"),
                 "version": stored.get("updated_at"), "content_hash": digest(stored), "mismatched_fields": mismatches}]
    return not mismatches, evidence, "已查回持久化记录，并逐项比较本次写入的字段。"
