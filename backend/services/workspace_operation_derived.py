"""派生业务的结果验证，分别核对实际记录、检查点和未完成项。"""

import hashlib
import json

from database.workspace_assistant_store import digest


DERIVED_OPERATIONS = {
    "providers.test_provider", "providers.discover_models", "projects.extract_assets",
    "projects.save_craft_reference", "chapters.diagnosis", "projects.distill", "projects.preview",
    "projects.rebuild_line_projections", "chapters.update_blueprint", "chapters.prepare_commit",
    "chapters.rebuild_summary", "conflicts.mark_intentional", "postcommit_tasks.run_postcommit_tasks",
    "postcommit_tasks.retry_postcommit_task", "memory.bind_embedding", "memory.test_embedding",
    "memory.rebuild_index", "knowledge.reindex", "setting_imports.run_chunk",
}


def verify_derived(db, name, data, *, path, body, project_id):
    if not isinstance(data, dict):
        return False, [], "缺少可核对的业务数据。"
    try:
        if name.startswith("providers."):
            return _provider(db, name, data, path, body)
        if name in {"projects.extract_assets", "setting_imports.run_chunk"}:
            passed, evidence, message = _candidates(db, data, project_id)
            if name == "projects.extract_assets":
                row = db.query_one("SELECT project_id,status FROM chapters WHERE chapter_id=?", (path["chapter_id"],))
                passed = passed and bool(row and row["project_id"] == project_id and row["status"] == "committed"
                    and data.get("chapter_id") == path["chapter_id"])
            else:
                chunk = data.get("chunk") or {}
                row = db.query_one("""SELECT c.*,s.project_id FROM setting_import_chunks c
                    JOIN setting_import_sessions s ON s.session_id=c.session_id WHERE c.chunk_id=? AND c.session_id=?""",
                    (chunk.get("chunk_id"), path["session_id"]))
                passed = passed and bool(row and row["project_id"] == project_id and row["status"] == "done"
                    and data.get("session_id") == path["session_id"] and row["created_count"] == len(data.get("created", []))
                    and set(json.loads(row["created_asset_ids"])) == {item["asset_id"] for item in data.get("created", [])})
                evidence.append({"session_id": path["session_id"], "chunk_id": chunk.get("chunk_id"), "status": row["status"] if row else None})
            return passed, evidence, message
        if name in {"projects.save_craft_reference", "projects.distill", "projects.preview", "chapters.diagnosis"}:
            return _style(db, name, data, path, body, project_id)
        if name == "projects.rebuild_line_projections":
            from database.repositories import BibleRepository, ChapterRepository
            from services.narrative_line_service import NarrativeLineService
            report = NarrativeLineService(BibleRepository(db), ChapterRepository(db)).validate_projection_consistency(project_id)
            lines = {row["line_id"] for row in db.query_all("SELECT line_id FROM narrative_lines WHERE project_id=?", (project_id,))}
            return report.consistent and data.get("project_id") == project_id and set(data.get("rebuilt", [])) == lines, [
                {"project_id": project_id, "line_ids": sorted(lines), "consistent": report.consistent}], "已逐字段核对叙事线投影与权威资产。"
        if name == "chapters.update_blueprint":
            from schemas.chapter_operations import UpdateBlueprintRequest
            from services.workflow_artifacts import blueprint_fingerprint
            from workflows.checkpointer import NovelOSCheckpointer
            expected = UpdateBlueprintRequest.model_validate(body).blueprint.model_dump(mode="json")
            row = db.query_one("SELECT * FROM jobs WHERE job_id=?", (body["job_id"],))
            snapshot = NovelOSCheckpointer(db).get_tuple({"configurable": {"thread_id": row["thread_id"]}}) if row else None
            actual = snapshot.checkpoint.get("channel_values", {}).get("chapter_blueprint") if snapshot else None
            passed = bool(row and row["project_id"] == project_id and row["chapter_id"] == path["chapter_id"]
                and actual == expected and data.get("blueprint") == actual and data.get("job_id") == body["job_id"])
            return passed, [{"job_id": body["job_id"], "chapter_id": path["chapter_id"],
                "blueprint_hash": blueprint_fingerprint(actual) if actual else None}], "已从原任务检查点查回本次更新的完整蓝图。"
        if name == "chapters.prepare_commit":
            return _commit_preview(db, data, path, project_id)
        if name == "chapters.rebuild_summary":
            from database.repositories.summary_evidence import SummaryEvidenceRepository
            memory = SummaryEvidenceRepository(db).get(path["chapter_id"], project_id=project_id)
            task_id = data.get("task_id")
            task = db.query_one("SELECT chapter_id,status FROM postcommit_tasks WHERE task_id=?", (task_id,)) if task_id else None
            passed = data.get("status") == "completed" and data.get("chapter_id") == path["chapter_id"] and memory.reason is None
            passed = passed and (bool(task and task["chapter_id"] == path["chapter_id"] and task["status"] == "completed") if task_id else data.get("idempotent") is True)
            return passed, [{"chapter_id": path["chapter_id"], "task_id": task_id, "summary_hash": digest(memory.text),
                "reason": memory.reason}], "已重新核对摘要与正式正文的版本及逐字引文。"
        if name == "conflicts.mark_intentional":
            row = db.query_one("SELECT * FROM fact_conflicts WHERE conflict_id=? AND project_id=?", (path["conflict_id"], project_id))
            passed = bool(row and row["resolution"] == "intentional" and row["resolution_reason"] == body["reason"].strip()
                and row["resolved_at"] and data.get("resolution") == "intentional")
            return passed, [{"conflict_id": path["conflict_id"], "resolution": row["resolution"] if row else None}], "已查回作者标记的冲突处理方式与理由。"
        if name.startswith("postcommit_tasks."):
            return _postcommit(db, name, data, path, body, project_id)
        if name in {"memory.bind_embedding", "memory.test_embedding", "memory.rebuild_index", "knowledge.reindex"}:
            return _index(db, name, data, path, body, project_id)
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
        return False, [], "业务证据回读失败：" + str(exc)[:300]
    return False, [], "此操作尚未登记业务验证器。"


def _provider(db, name, data, path, body):
    provider_id = path["provider_id"]
    if name == "providers.test_provider":
        row = db.query_one("SELECT test_id,provider_id,model_config_id,success FROM model_test_results WHERE test_id=?", (data.get("test_id"),))
        passed = bool(row and row["provider_id"] == provider_id and row["success"] and data.get("success") is True
            and row["model_config_id"] == data.get("model_config_id")
            and (not body.get("model_config_id") or row["model_config_id"] == body["model_config_id"]))
        return passed, [dict(row)] if row else [], "已查回这次连接测试的实际记录；失败响应不能记为连接成功。"
    actual = [dict(row) for row in db.query_all("SELECT wire_model_id,owned_by,raw_index FROM provider_model_listings WHERE provider_id=? ORDER BY raw_index", (provider_id,))]
    expected = [{key: row.get(key) for key in ("wire_model_id", "owned_by", "raw_index")} for row in data.get("models", [])]
    passed = data.get("success") is True and data.get("provider_id") == provider_id and expected == actual
    return passed, [{"provider_id": provider_id, "models": actual}], "已查回上游模型列表缓存；拉取失败不会记成成功。"


def _candidates(db, data, project_id):
    created, skipped = data.get("created"), data.get("skipped")
    if not isinstance(created, list) or not isinstance(skipped, list):
        return False, [], "提取结果缺少逐项明细。"
    evidence, passed = [], not skipped
    ids = [item["asset_id"] for item in created]
    passed = passed and len(ids) == len(set(ids))
    for item in created:
        row = db.query_one("SELECT * FROM bible_assets WHERE asset_id=? AND project_id=?", (item["asset_id"], project_id))
        passed = passed and bool(row and row["status"] == "candidate" and row["name"] == item["name"]
            and row["asset_type"] == item["asset_type"] and json.loads(row["payload"]) == item["payload"])
        evidence.append({"asset_id": item["asset_id"], "status": row["status"] if row else None,
            "payload_hash": digest(json.loads(row["payload"])) if row else None})
    return passed, evidence, f"已核对 {len(created)} 条候选，另有 {len(skipped)} 条跳过或失败；候选尚未转为正式设定。"


def _style(db, name, data, path, body, project_id):
    if name == "projects.save_craft_reference":
        from schemas.craft_reference import CraftReference, CraftReferenceResponse
        from services.craft_reference_service import CraftReferenceService
        actual = CraftReferenceService(db).get_current(project_id)
        expected = CraftReference.model_validate(body["craft_reference"]).model_dump(mode="json", exclude={"version", "updated_at"})
        passed = bool(actual and actual == CraftReferenceResponse.model_validate(data)
            and actual.craft_reference.model_dump(mode="json", exclude={"version", "updated_at"}) == expected)
        return passed, [{"asset_id": actual.asset_id if actual else None, "configuration_hash": digest(expected)}], "已回读经批准保存的创作基线及其版本。"
    if name == "chapters.diagnosis":
        from services.style_diagnosis import StyleObservations
        row = db.query_one("SELECT project_id,draft_content,content FROM chapters WHERE chapter_id=?", (path["chapter_id"],))
        text = (row["draft_content"] or row["content"] or "") if row else ""
        content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
        observations = StyleObservations.model_validate({"observations": data.get("observations")}).observations
        audit = db.query_one("SELECT run_id FROM agent_runs WHERE node_name='manual_style_diagnosis' AND input_packet_hash=? AND status='ok' ORDER BY rowid DESC LIMIT 1", (content_hash,))
        passed = bool(row and row["project_id"] == project_id and data.get("chapter_id") == path["chapter_id"]
            and data.get("stale") is False and data.get("draft_hash") == content_hash and body.get("expected_text") == text
            and all(item.quote in text for item in observations) and audit)
        return passed, [{"chapter_id": path["chapter_id"], "draft_hash": content_hash,
            "run_id": audit["run_id"] if audit else None}], "已核对诊断的正文版本、逐字引用与调用审计；文学判断仍由作者评估。"
    from schemas.style_profile import StyleProfile
    from services.style_profile_service import StyleProfileService
    service = StyleProfileService(db)
    expected = service.preview(project_id, body["sample_text"], tolerance=body.get("tolerance"), source_note=body.get("source_note"))
    returned = StyleProfile.model_validate(data.get("profile"))
    ignored = {"version", "distilled_at"}
    passed = returned.model_dump(mode="json", exclude=ignored) == expected.model_dump(mode="json", exclude=ignored)
    if name == "projects.distill":
        passed = passed and service.current(project_id) == returned
    return passed, [{"project_id": project_id, "version": returned.version, "profile_hash": digest(returned.model_dump(mode="json")),
        "saved": name == "projects.distill"}], "已按原样章核对文风统计；保存操作另核对实际生效版本。"


def _commit_preview(db, data, path, project_id):
    from schemas.commit import PrepareCommitResponse
    preview = PrepareCommitResponse.model_validate(data)
    row = db.query_one("SELECT * FROM chapters WHERE chapter_id=? AND project_id=?", (path["chapter_id"], project_id))
    text = (row["draft_content"] or row["content"] or "") if row else ""
    passed = bool(row and preview.chapter_id == path["chapter_id"] and preview.project_id == project_id
        and preview.chapter_status == row["status"] and preview.draft_hash == hashlib.sha256(text.encode("utf-8")).hexdigest())
    for conflict in preview.conflicts:
        stored = db.query_one("SELECT resolution,chapter_id,project_id FROM fact_conflicts WHERE conflict_id=?", (conflict.conflict_id,))
        passed = passed and bool(stored and stored["project_id"] == project_id and stored["chapter_id"] == preview.chapter_id
            and stored["resolution"] == conflict.resolution)
    sources = {"asset": ("bible_assets", "asset_id"), "truth_event": ("truth_events", "event_id"),
        "fact_assertion": ("fact_assertions", "assertion_id"), "memory_patch": ("memory_patches", "patch_id")}
    for proposal in preview.proposals:
        table, key = sources[proposal.kind]
        stored = db.query_one(f"SELECT * FROM {table} WHERE {key}=?", (proposal.source_id,))
        passed = passed and bool(stored and proposal.project_id == project_id and proposal.chapter_id == preview.chapter_id)
    return passed, [{"chapter_id": preview.chapter_id, "draft_hash": preview.draft_hash,
        "proposal_ids": [item.proposal_id for item in preview.proposals], "awaiting_explicit_commit": preview.awaiting_explicit_commit,
        "committed": False}], "已核对提交准备清单与当前草稿；准备完成不表示正式正文或设定已经提交。"


def _postcommit(db, name, data, path, body, project_id):
    if name == "postcommit_tasks.retry_postcommit_task":
        row = db.query_one("""SELECT t.task_id,t.chapter_id,t.status,c.project_id FROM postcommit_tasks t
            JOIN chapters c ON c.chapter_id=t.chapter_id WHERE t.task_id=?""", (path["task_id"],))
        passed = bool(row and row["project_id"] == project_id and row["status"] == "pending"
            and (data.get("task") or {}).get("task_id") == path["task_id"])
        return passed, [dict(row)] if row else [], "已核对原维护任务重新入队；重新入队不等于执行完成。"
    evidence, passed = [], body.get("project_id") == project_id
    executed = data.get("executed")
    if not isinstance(executed, list):
        return False, [], "缺少提交后维护的逐项结果。"
    task_ids = set()
    for item in executed:
        row = db.query_one("""SELECT t.*,c.project_id FROM postcommit_tasks t
            JOIN chapters c ON c.chapter_id=t.chapter_id WHERE t.task_id=?""", (item["task_id"],))
        # 审计可独立清理，不能决定业务是否完成；队列保存本次实际状态和尝试次数。
        passed = passed and bool(row and row["project_id"] == project_id and row["status"] == "completed"
            and item["task_id"] not in task_ids and item.get("status") == "completed" and not row["last_error"]
            and item.get("task_type") == row["task_type"] and row["attempt_count"] > 0
            and item.get("attempt_no") == row["attempt_count"]
            and (not body.get("chapter_id") or row["chapter_id"] == body["chapter_id"]))
        task_ids.add(item["task_id"])
        evidence.append({"task_id": item["task_id"], "status": row["status"] if row else None,
            "attempt_count": row["attempt_count"] if row else None, "audit_id": item.get("audit_id")})
    remaining = db.query_scalar("""SELECT COUNT(*) FROM postcommit_tasks t JOIN chapters c ON c.chapter_id=t.chapter_id
        WHERE c.project_id=? AND (? IS NULL OR t.chapter_id=?) AND t.status IN ('pending','failed','running')""",
        (project_id, body.get("chapter_id"), body.get("chapter_id")))
    passed = passed and data.get("failed") == 0 and data.get("completed") == len(executed) and remaining == data.get("pending_remaining") == 0
    evidence.append({"project_id": project_id, "remaining": remaining})
    return passed, evidence, f"已核对本作品维护队列的状态与执行次数，仍有 {remaining} 项未完成。"


def _index(db, name, data, path, body, project_id):
    model_id = db.query_scalar("SELECT model_config_id FROM capability_bindings WHERE capability_slot='embedding'")
    if name == "memory.bind_embedding":
        returned_id = (data.get("embedding_model") or {}).get("model_config_id")
        passed = "model_config_id" in body and "slot_bound" in data and model_id == body.get("model_config_id") == returned_id
        return passed, [{"capability_slot": "embedding", "model_config_id": model_id}], "已查回实际向量模型绑定；绑定本身不代表索引已建立。"
    if name == "memory.test_embedding":
        wire = db.query_scalar("SELECT wire_model_id FROM model_config_identity WHERE model_config_id=?", (model_id,))
        passed = bool(model_id and data.get("model_config_id") == model_id and data.get("wire_model_id") == wire
            and data.get("success") is True and isinstance(data.get("actual_dimensions"), int) and data["actual_dimensions"] > 0)
        return passed, [{"model_config_id": model_id, "actual_dimensions": data.get("actual_dimensions"),
            "dimensions_match": data.get("dimensions_match")}], "已核对当前绑定模型的实际向量探测结果；维度一致性和索引状态分别显示。"
    if name == "knowledge.reindex":
        row = db.query_one("SELECT project_id FROM knowledge_documents WHERE document_id=?", (path["document_id"],))
        chunks = [dict(item) for item in db.query_all("SELECT chunk_id,index_status FROM knowledge_chunks WHERE document_id=?", (path["document_id"],))]
        passed = bool(row and row["project_id"] == project_id and chunks and all(item["index_status"] == "indexed" for item in chunks)
            and data.get("failed") == 0 and 0 <= data.get("indexed", -1) <= len(chunks))
        return passed, [{"document_id": path["document_id"], "chunks": chunks}], "已逐块核对资料索引状态；仅导入正文或没有绑定向量模型不能算索引完成。"
    rows = [dict(row) for row in db.query_all("SELECT outbox_id,status,source_type,source_id FROM vector_outbox WHERE project_id=?", (project_id,))]
    passed = bool(model_id and data.get("project_id") == project_id and data.get("failed") == 0
        and data.get("queued") == data.get("indexed") and all(row["status"] == "done" for row in rows)
        and len(rows) >= data.get("indexed", 0))
    return passed, [{"project_id": project_id, "model_config_id": model_id, "outbox": rows}], "已查回正式内容的索引队列及完成状态；存在失败或待处理项时不能称为重建完成。"
