"""文件、预览和版本操作的独立回读；核验只读原产物，不再次执行写操作。"""

import hashlib
import json
import re
from pathlib import Path

from database.workspace_assistant_store import digest


ARTIFACT_OPERATIONS = {
    "chapters.build_context", "chapters.restore_version",
    "projects.upload_project_archive", "projects.inspect_project_archive", "projects.import_project_archive",
    "projects.create_restore_point", "backups.create_workspace_restore_point", "backups.verify_restore_point",
    "prompts.create_prompt_version", "prompts.update_current_version",
    "agent_customizations.put", "agent_customizations.import_skill", "agent_customizations.edit_skill",
    "projects.preview_manuscript_imports", "projects.commit",
}


def verify_artifact(db, name, data, *, path, body, project_id, runtime_paths=None, attachment=None):
    if not isinstance(data, dict):
        return False, [], "缺少可核对的产物数据。"
    try:
        if name == "chapters.build_context":
            return _context(db, data, path, body, project_id)
        if name == "chapters.restore_version":
            chapter = db.query_one("SELECT chapter_id,project_id,draft_content,content FROM chapters WHERE chapter_id=?", (path["chapter_id"],))
            version = db.query_one("SELECT content,version_number FROM chapter_versions WHERE version_id=? AND chapter_id=?", (path["version_id"], path["chapter_id"]))
            # 原接口在编辑器已经显示目标版本时保持不变；空草稿仍不能回退到正式正文。
            current = (chapter["draft_content"] if chapter["draft_content"] is not None else (chapter["content"] or "")) if chapter else None
            passed = bool(chapter and version and chapter["project_id"] == project_id and current == (version["content"] or "")
                and data.get("chapter_id") == path["chapter_id"] and data.get("content") == current
                and data.get("restored_from_version_number") == version["version_number"])
            return passed, [{"chapter_id": path["chapter_id"], "version_id": path["version_id"],
                "draft_hash": digest(current) if chapter else None}], "已比较历史版本和编辑器实际内容；正式正文仍需原提交流程。"
        if name in {"projects.create_restore_point", "backups.create_workspace_restore_point", "backups.verify_restore_point"}:
            from services.backup_service import BackupService
            directory = getattr(runtime_paths, "backups_dir", db.path.parent / "backups")
            backup_id = path.get("backup_id") or data.get("backup_id")
            actual = BackupService(db, directory).verify_restore_point(backup_id)
            passed = all(actual.get(key) == data.get(key) for key in ("backup_id", "bytes", "sha256", "filename"))
            passed = passed and ("label" not in body or actual["label"] == body["label"])
            return passed, [{key: actual[key] for key in ("backup_id", "bytes", "sha256", "integrity_check")}], "已回读还原点并核对文件摘要、数据库完整性和外键。"
        if "project_archive" in name:
            return _archive(db, name, data, body, runtime_paths)
        if name.startswith("prompts.") or name.startswith("agent_customizations."):
            return _configuration(name, data, path, body)
        if name in {"projects.preview_manuscript_imports", "projects.commit"}:
            return _manuscript(db, name, data, body, project_id, attachment)
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
        return False, [], "产物回读失败：" + str(exc)[:300]
    return False, [], "此操作尚未登记产物验证器。"


def _context(db, data, path, body, project_id):
    from schemas.context import ContextPacket, compute_content_hash
    packet = ContextPacket.model_validate(data)
    chapter = db.query_one("SELECT project_id FROM chapters WHERE chapter_id=?", (path["chapter_id"],))
    passed = bool(chapter and chapter["project_id"] == project_id and packet.project_id == project_id
        and packet.chapter_id == path["chapter_id"] and packet.content_hash == compute_content_hash(packet.sections))
    if body.get("persist", True):
        row = db.query_one("SELECT * FROM context_packets WHERE packet_id=?", (packet.packet_id,))
        sections = [dict(item) for item in db.query_all("SELECT source_type,source_id,content,token_count FROM context_packet_sections WHERE packet_id=? ORDER BY section_idx", (packet.packet_id,))]
        expected = [{key: section.model_dump(mode="json")[key] for key in ("source_type", "source_id", "content", "token_count")} for section in packet.sections]
        passed = passed and bool(row and row["chapter_id"] == packet.chapter_id and row["content_hash"] == packet.content_hash
            and row["total_tokens"] == packet.total_tokens and row["budget_limit"] == packet.budget_limit and sections == expected)
    return passed, [{"packet_id": packet.packet_id, "chapter_id": packet.chapter_id, "content_hash": packet.content_hash,
        "total_tokens": packet.total_tokens, "persisted": body.get("persist", True)}], "已核对上下文片段、内容摘要与预算；纯预览不会声称已保存。"


def _archive(db, name, data, body, runtime_paths):
    from services.project_archive_service import ProjectArchiveService
    from services.project_archive_uploads import ProjectArchiveUploads
    service = ProjectArchiveService(db)
    if name == "projects.import_project_archive":
        imported_id = data.get("project_id")
        project = db.query_one("SELECT title FROM projects WHERE project_id=?", (imported_id,))
        tables = service._read_project_tables(imported_id) if project else {}
        counts = {table: len(rows) for table, rows in tables.items()}
        expected = data.get("imported_counts")
        passed = bool(project and isinstance(expected, dict) and expected.get("projects") == 1
            and all(counts.get(key) == count for key, count in expected.items()) and project["title"] == data.get("title"))
        if body.get("title"):
            passed = passed and project["title"] == body["title"].strip()
        return passed, [{"project_id": imported_id, "table_counts": counts}], "已查回导入后的新作品与各表数量；本机助手任务不会随项目归档启动。"
    directory = Path(getattr(runtime_paths, "exports_dir", db.path.parent / "exports")).resolve()
    upload_id = data.get("upload_id") if name == "projects.upload_project_archive" else body.get("upload_id")
    if upload_id:
        source = ProjectArchiveUploads(directory).resolve(upload_id)
    else:
        source = Path(body["archive_path"]).resolve()
        source.relative_to(directory)
    bundle = service.inspect_archive(source)
    actual = bundle.manifest.model_dump(mode="json")
    passed = data.get("manifest") == actual
    if name == "projects.upload_project_archive":
        passed = passed and data.get("bytes") == source.stat().st_size
    if body.get("content_digest"):
        passed = passed and body["content_digest"] == actual["content_digest"]
    return passed, [{"upload_id": upload_id, "archive_id": actual["archive_id"],
        "content_digest": actual["content_digest"], "table_counts": actual["table_counts"]}], "已重新读取并校验归档内容；上传和预览都不表示已经导入。"


def _configuration(name, data, path, body):
    if name.startswith("agent_customizations."):
        from agent_customizations import Instructions, Skill, get_configuration, read_config
        if name == "agent_customizations.put":
            expected = Instructions.model_validate(body).model_dump()
            actual = get_configuration(path["agent_id"])["configuration"]
            return actual == expected and data.get("configuration") == actual, [{"agent_id": path["agent_id"],
                "configuration_hash": digest(actual)}], "已回读职责指令和技能绑定。"
        skill_id = path.get("skill_id") or data.get("skill_id")
        actual = read_config().get("skills", {}).get(skill_id)
        expected = Skill.model_validate(body).model_dump()
        return actual == expected and all(data.get(key) == value for key, value in expected.items()), [
            {"skill_id": skill_id, "content_hash": digest(actual)}], "已回读技能正文、名称和触发词。"
    import yaml
    from prompt_versions import PROMPTS_ROOT, VERSION_PATTERN, current_versions, version_usage
    agent_id, version = path["agent_id"], body["version"]
    if not re.fullmatch(r"[a-z0-9_]+", agent_id) or not VERSION_PATTERN.fullmatch(version):
        raise ValueError("提示词标识格式无效。")
    directory = Path(PROMPTS_ROOT) / agent_id
    content = (directory / f"{version}.md").read_text(encoding="utf-8")
    meta = yaml.safe_load((directory / "meta.yaml").read_text(encoding="utf-8"))
    if name == "prompts.create_prompt_version":
        entry = next((row for row in meta.get("versions", []) if row.get("version") == version), None)
        passed = bool(entry and content == body["content"] and entry.get("note", "") == body.get("note", "")
            and (not body.get("based_on") or entry.get("based_on") == body["based_on"]))
    else:
        usage = version_usage(agent_id, version, meta)
        selected = current_versions(agent_id, meta)
        passed = selected.get(usage) == version and data.get("current_versions") == selected
    return passed, [{"agent_id": agent_id, "version": version, "content_hash": digest(content)}], "已从文件回读提示词版本与当前用途选择。"


def _manuscript(db, name, data, body, project_id, attachment):
    from services.manuscript_import_service import ManuscriptImportService
    from services.manuscript_splitter import fingerprint
    if attachment is None:
        return False, [], "缺少原上传文件，不能独立核验分章内容。"
    source = Path(attachment["stored_path"]).read_bytes()
    service = ManuscriptImportService(db)
    if name == "projects.preview_manuscript_imports":
        actual = service.preview(project_id, filename=attachment["filename"], raw=source).model_dump(mode="json")
        passed = all(actual[key] == data.get(key) for key in ("project_id", "filename", "fingerprint", "chapters", "volumes", "total_words"))
        return passed, [{"source_hash": hashlib.sha256(source).hexdigest(), "fingerprint": actual["fingerprint"],
            "chapter_count": len(actual["chapters"]), "saved": False}], "已根据原上传文件重新核对切章预览；尚未创建章节。"
    split, _, _ = service._split(attachment["filename"], source)
    excluded = {int(value.strip()) for value in str(body.get("excluded", "")).split(",") if value.strip()}
    picked = [segment for segment in split.chapters if segment.index not in excluded]
    groups = service._group(split, picked, volume_id=body.get("volume_id") or None, new_volume_title=body.get("new_volume_title") or None)
    expected = [chapter for group in groups for chapter in group.chapters]
    ids = data.get("chapter_ids", [])
    rows = [db.query_one("SELECT * FROM chapters WHERE chapter_id=? AND project_id=?", (chapter_id, project_id)) for chapter_id in ids]
    passed = bool(expected and len(ids) == len(set(ids)) == len(expected) == data.get("chapter_count")
        and data.get("project_id") == project_id and body.get("fingerprint") == fingerprint(split)
        and all(row and row["title"] == segment.title.strip() and (row["draft_content"] or "") == segment.body
            and not row["content"] and row["status"] == "drafting" for row, segment in zip(rows, expected)))
    volumes = data.get("created_volume_ids", [])
    passed = passed and all(db.query_one("SELECT 1 FROM volumes WHERE volume_id=? AND project_id=?", (volume_id, project_id)) for volume_id in volumes)
    if body.get("volume_id"):
        passed = passed and all(row and row["volume_id"] == body["volume_id"] for row in rows) and not volumes
    else:
        passed = passed and len(volumes) == len(groups) and {row["volume_id"] for row in rows if row} == set(volumes)
    drafted = sum(bool(row and row["draft_content"]) for row in rows)
    passed = passed and drafted == data.get("drafted_count") and len(rows) - drafted == data.get("empty_count")
    return passed, [{"chapter_id": row["chapter_id"], "volume_id": row["volume_id"],
        "draft_hash": digest(row["draft_content"]), "status": row["status"]} for row in rows if row], "已逐章对照原文件核验标题、草稿、卷归属与数量；没有把导入草稿当作正式正文。"
