"""校验嵌套业务引用的作品归属，不能只检查 URL 上的 project_id。"""

from typing import Any

from database.connection import Database


REFERENCES = {
    "chapter_id": ("chapters", "chapter_id"),
    "volume_id": ("volumes", "volume_id"),
    "asset_id": ("bible_assets", "asset_id"),
    "document_id": ("knowledge_documents", "document_id"),
    "job_id": ("jobs", "job_id"),
    "blueprint_job_id": ("jobs", "job_id"),
    "blueprint_source_job_id": ("jobs", "job_id"),
    "entry_id": ("lorebook_entries", "entry_id"),
    "reference_id": ("chapter_references", "reference_id"),
    "conflict_id": ("fact_conflicts", "conflict_id"),
    "request_id": ("chat_action_requests", "request_id"),
}

# 这些对象的归属通过父对象取得，不能把自身 ID 当作全局操作授权。
RELATED_REFERENCES = {
    "item_id": "SELECT c.project_id FROM chapter_goal_items i JOIN chapters c ON c.chapter_id=i.chapter_id WHERE i.item_id=?",
    "version_id": "SELECT c.project_id FROM chapter_versions v JOIN chapters c ON c.chapter_id=v.chapter_id WHERE v.version_id=?",
    "patch_id": "SELECT c.project_id FROM revision_patches p JOIN chapters c ON c.chapter_id=p.chapter_id WHERE p.patch_id=?",
    "finding_id": "SELECT j.project_id FROM findings f JOIN jobs j ON j.job_id=f.job_id WHERE f.finding_id=?",
    "task_id": "SELECT c.project_id FROM postcommit_tasks t JOIN chapters c ON c.chapter_id=t.chapter_id WHERE t.task_id=?",
}


def postcommit_invocation_scope(db: Database, values: dict) -> dict:
    """业务入口再次限定助手来源，防止省略范围执行另一作品的维护队列。"""
    from services.workspace_invocation import require_invocation
    invocation = require_invocation(db)
    if invocation is None:
        return values
    project_id = db.query_scalar("SELECT project_id FROM jobs WHERE job_id=?", (invocation["task_id"],))
    if not project_id:
        raise ValueError("原助手作品范围已失效，维护任务尚未执行。")
    bounded = {**values, "project_id": values.get("project_id") or project_id}
    validate_scope(db, bounded, project_id=project_id)
    return bounded


def validate_scope(db: Database, value: Any, *, project_id: str) -> None:
    if isinstance(value, list):
        for child in value:
            validate_scope(db, child, project_id=project_id)
    elif isinstance(value, dict):
        for key, child in value.items():
            if key.endswith("_ids") and isinstance(child, list):
                for object_id in child:
                    validate_scope(db, {key[:-1]: object_id}, project_id=project_id)
            if key == "project_id" and child is not None and child != project_id:
                raise ValueError("引用不属于当前作品；请先切换到目标作品再执行。")
            if key in REFERENCES and isinstance(child, str) and child:
                table, column = REFERENCES[key]
                row = db.query_one(f"SELECT project_id FROM {table} WHERE {column}=?", (child,))
                if row and row["project_id"] != project_id:
                    raise ValueError(f"{key} 引用不属于当前作品，请重新查询正确对象。")
            if key in RELATED_REFERENCES and isinstance(child, str) and child:
                row = db.query_one(RELATED_REFERENCES[key], (child,))
                if row and row["project_id"] != project_id:
                    raise ValueError(f"{key} 引用不属于当前作品，请重新查询正确对象。")
            if key == "library_id" and isinstance(child, str) and child:
                # 内置库的短标识在每本书重复；先查当前作品，不能取另一作品的首行误判。
                own = db.query_one("SELECT 1 FROM knowledge_libraries WHERE project_id=? AND library_id=?", (project_id, child))
                if not own and db.query_one("SELECT 1 FROM knowledge_libraries WHERE library_id=?", (child,)):
                    raise ValueError("资料库不属于当前作品，请先切换作品。")
            if key == "session_id" and isinstance(child, str) and child:
                for table in ("chat_sessions", "setting_import_sessions"):
                    row = db.query_one(f"SELECT project_id FROM {table} WHERE session_id=?", (child,))
                    if row and row["project_id"] != project_id:
                        raise ValueError("会话或资料导入批次不属于当前作品。")
            validate_scope(db, child, project_id=project_id)
