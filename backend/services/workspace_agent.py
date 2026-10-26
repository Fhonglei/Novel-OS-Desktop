"""工作台工具入口：从真实路由发现能力，经原接口执行，保留审批和执行记录。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import quote
from uuid import uuid4

import httpx

from database.connection import Database
from services.workspace_delegation import delegated_job_id
from services.workspace_operation_catalog import WorkspaceOperationCatalog
from services.workspace_operation_verification import verify_operation
from services.workspace_operation_scope import validate_scope


_SECRET_FIELDS = frozenset({"api_key", "authorization", "token", "password", "secret", "api_key_ref"})


@dataclass(frozen=True)
class OperationInfo:
    path: str
    name: str
    summary: str
    description: str
    tags: list[str]


def redact(value: Any) -> Any:
    """业务响应也经过递归过滤，避免新增字段把凭据带进对话。"""
    if isinstance(value, dict):
        return {k: ("[已隐藏]" if k.lower() in _SECRET_FIELDS else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


class WorkspaceAgentStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    def add(self, session_id: str, turn_id: str, operation: str, title: str, arguments: dict, status: str) -> str:
        step_id = str(uuid4())
        self.db.execute(
            "INSERT INTO workspace_agent_steps(step_id,session_id,turn_id,operation,title,arguments_json,status) VALUES(?,?,?,?,?,?,?)",
            (step_id, session_id, turn_id, operation, title, json.dumps(redact(arguments), ensure_ascii=False), status),
        )
        return step_id

    def update(self, step_id: str, status: str, result: Any = None) -> None:
        self.db.execute("UPDATE workspace_agent_steps SET status=?,result_json=? WHERE step_id=?",
                        (status, json.dumps(redact(result), ensure_ascii=False, default=str), step_id))

    def decide(self, session_id: str, step_id: str, approved: bool) -> None:
        target = "approved" if approved else "rejected"
        with self.db.transaction():
            row = self.db.query_one("SELECT status,turn_id FROM workspace_agent_steps WHERE step_id=? AND session_id=?", (step_id, session_id))
            durable = (row and self.db.query_one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspace_assistant_tasks'")
                       and self.db.query_one("SELECT 1 FROM workspace_assistant_tasks WHERE job_id=?", (row["turn_id"],)))
            if durable and (row["status"] == target or (approved and row["status"] in {"running", "succeeded", "started", "unverified"})):
                return
            count = self.db.execute(
                "UPDATE workspace_agent_steps SET status=? WHERE step_id=? AND session_id=? AND status='pending'",
                (target, step_id, session_id),
            )
            if count != 1:
                raise ValueError("该操作已经处理或不属于当前会话，请刷新执行记录。")

    def page(self, session_id: str, *, task_id: str, before: int | None = None, limit: int = 50) -> dict:
        conditions, params = ["session_id=?", "turn_id=?"], [session_id, task_id]
        if before is not None:
            conditions.append("rowid<?")
            params.append(before)
        rows = self.db.query_all("SELECT *,rowid AS cursor FROM workspace_agent_steps WHERE "
            + " AND ".join(conditions) + " ORDER BY rowid DESC LIMIT ?", (*params, limit + 1))
        items = self._views(list(reversed(rows[:limit])))
        return {"items": items, "next_cursor": rows[limit - 1]["cursor"] if len(rows) > limit else None}

    def status(self, step_id: str) -> str:
        row = self.db.query_one("SELECT status FROM workspace_agent_steps WHERE step_id=?", (step_id,))
        return row["status"] if row else "cancelled"

    def list(self, session_id: str) -> list[dict]:
        rows = self.db.query_all(
            """SELECT * FROM workspace_agent_steps WHERE session_id=? AND (
               rowid IN (SELECT rowid FROM workspace_agent_steps WHERE session_id=? ORDER BY rowid DESC LIMIT 100)
               OR rowid = (SELECT rowid FROM workspace_agent_steps WHERE session_id=? AND operation='PLAN workspace' ORDER BY rowid DESC LIMIT 1)
               OR rowid IN (SELECT rowid FROM workspace_agent_steps WHERE session_id=? AND json_extract(arguments_json,'$.delegation.task_key') IS NOT NULL ORDER BY rowid DESC LIMIT 50)
               ) ORDER BY rowid""",
            (session_id, session_id, session_id, session_id),
        )
        return self._views(rows)

    def _views(self, rows) -> list[dict]:
        items = [{**dict(row), "arguments": json.loads(row["arguments_json"]),
                 "result": json.loads(row["result_json"]) if row["result_json"] else None}
                for row in rows]
        for item in items:
            if item["arguments"].get("delegation"):
                job_id = delegated_job_id(item["result"])
                if job_id:
                    job = self.db.query_one("SELECT job_id,status,current_node,progress_note,tokens_used,cost_used,error_detail FROM jobs WHERE job_id=?", (job_id,))
                    item["job"] = dict(job) if job else None
        return items

    def delegations(self, session_id: str) -> list[dict]:
        rows = self.db.query_all(
            "SELECT * FROM workspace_agent_steps WHERE session_id=? AND json_extract(arguments_json,'$.delegation.task_key') IS NOT NULL ORDER BY rowid DESC LIMIT 50", (session_id,))
        return [{"step_id": row["step_id"], "status": row["status"], "title": row["title"],
                 "arguments": json.loads(row["arguments_json"]),
                 "result": json.loads(row["result_json"] or "null")} for row in rows]


class WorkspaceAgentGateway:
    def __init__(self, *, app: Any, token: str, loop: asyncio.AbstractEventLoop,
                 store: WorkspaceAgentStore, session_id: str, turn_id: str,
                 project_id: str, cancelled: Callable[[], bool], allow_execute: bool,
                 approval_timeout: float = 600, durable: bool = False,
                 boundary: Callable[[], None] | None = None) -> None:
        self.app, self.token, self.loop, self.store = app, token, loop, store
        self.session_id, self.turn_id, self.project_id = session_id, turn_id, project_id
        self.cancelled, self.allow_execute = cancelled, allow_execute
        self.approval_timeout = approval_timeout
        self.durable = durable
        self.action_id: str | None = None
        self.boundary = boundary or (lambda: None)
        self.routes: dict[str, tuple[OperationInfo, str]] = {}
        # OpenAPI 已展开 FastAPI 的延迟 include_router；直接枚举 app.routes 会漏掉子路由。
        self.spec = app.openapi()
        self.catalog = WorkspaceOperationCatalog(self.spec)
        for path, operations in self.spec["paths"].items():
            if not path.startswith("/api/"):
                continue
            # 禁止递归调用助手、批准自己的操作或订阅无限事件流。
            attachment_read = path == "/api/chat/sessions/{session_id}/attachments/{attachment_id}/text"
            if (path.startswith("/api/chat/") and not attachment_read) or any(x in path for x in ("/events", "/stream")):
                continue
            for verb, detail in operations.items():
                method = verb.upper()
                if method in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
                    name = detail.get("operationId", "").split("_api_", 1)[0]
                    route = OperationInfo(path, name, detail.get("summary", ""), detail.get("description", ""), detail.get("tags", []))
                    registered = self.catalog.available.get(f"{method} {path}")
                    if registered and registered.confirmation != "excluded":
                        self.routes[f"{method} {route.path}"] = (route, method)
        self.inspected: set[str] = set()
        from services.workspace_delegation import WorkspaceDelegation
        self.delegation = WorkspaceDelegation(self)

    def navigate(self, *, view: str, chapter_id: str | None, reason: str,
                 asset_id: str | None = None, document_id: str | None = None, job_id: str | None = None) -> dict:
        if not self.allow_execute or self.cancelled():
            raise ValueError("当前不允许打开界面，请在执行任务模式下重试。")
        if view == "chapter" or chapter_id is not None:
            chapter = self.store.db.query_one("SELECT project_id FROM chapters WHERE chapter_id=?", (chapter_id,))
            if chapter is None or chapter["project_id"] != self.project_id:
                raise ValueError("章节不存在或不属于当前作品，请重新查询章节目录。")
        target = {"view": view, "chapter_id": chapter_id}
        for field, value, expected_view, table in (
            ("asset_id", asset_id, "bible", "bible_assets"),
            ("document_id", document_id, "knowledge", "knowledge_documents"),
            ("job_id", job_id, "wizard", "jobs"),
        ):
            if value is None:
                continue
            if view != expected_view:
                raise ValueError("成果类型与目标页面不匹配，请重新选择对应页面。")
            row = self.store.db.query_one(f"SELECT * FROM {table} WHERE {field}=? AND project_id=?", (value, self.project_id))
            if row is None:
                raise ValueError("成果不存在或不属于当前作品，请重新查询实际对象。")
            if field == "asset_id":
                target["asset_type"] = row["asset_type"]
            if field == "job_id":
                if not row["chapter_id"] or (chapter_id is not None and chapter_id != row["chapter_id"]):
                    raise ValueError("该任务没有对应章节或章节不匹配，不能打开章节人审。")
                target["chapter_id"] = row["chapter_id"]
            target[field] = value
        if view == "wizard" and job_id is None:
            raise ValueError("打开任务成果需要已查询到的 job_id，不会从此入口新建任务。")
        data = {"navigation": target}
        if self.durable:
            return self._interface_command("OPEN workspace", data, reason)
        step = self.store.add(self.session_id, self.turn_id, "OPEN workspace", reason, data, "running")
        self.store.update(step, "succeeded", {"data": data})
        return {"status": "requested", "message": "已向界面发送打开请求；未保存的编辑可能阻止导航。"}

    def request_preferences(self, *, theme, font_size, font_size_delta, reason, **preferences):
        if not self.durable or not self.allow_execute or self.cancelled():
            raise ValueError("界面设置需要从执行任务模式发起。")
        preferences.update(theme=theme, font_size=font_size, font_size_delta=font_size_delta)
        return self._interface_command("SET preferences", {"preferences": preferences}, reason)

    def _interface_command(self, operation, data, reason):
        from database.workspace_assistant_store import digest
        self.boundary()
        revision = self.store.db.query_scalar("SELECT revision FROM workspace_assistant_tasks WHERE job_id=?", (self.turn_id,))
        command_hash = digest({"task_id": self.turn_id, "action_id": self.action_id, "revision": revision, **data})
        step_id = self.store.add(self.session_id, self.turn_id, operation, reason,
            {**data, "command_hash": command_hash, "revision": revision}, "waiting_interface")
        self.store.db.execute("INSERT INTO workspace_assistant_steps(step_id,task_id,logical_action_id) VALUES(?,?,?)", (step_id, self.turn_id, self.action_id))
        return {"waiting": {"kind": "interface", "step_id": step_id}, "message": "等待当前界面保存设置并回读。"}

    def context(self) -> str:
        attachments = self.store.db.query_all(
            "SELECT attachment_id,filename,bytes FROM workspace_agent_attachments WHERE session_id=?", (self.session_id,))
        steps = self.store.list(self.session_id)[-15:]
        history = [{"operation": s["operation"], "status": s["status"], "title": s["title"],
                    "result": str(s["result"])[:2500]} for s in steps]
        plan = self.store.db.query_one("SELECT result_json FROM workspace_agent_steps WHERE session_id=? AND operation='PLAN workspace' ORDER BY rowid DESC LIMIT 1", (self.session_id,))
        tasks = [{"task_key": s["arguments"]["delegation"]["task_key"],
                  "agent_id": s["arguments"]["delegation"]["agent_id"], "launch_status": s["status"],
                  "job_id": delegated_job_id(s["result"]),
                  "step_id": s["step_id"]} for s in self.store.delegations(self.session_id)]
        return json.dumps({"session_id": self.session_id, "attachments": [dict(a) for a in attachments], "executed_steps": history,
                           "plan": json.loads(plan["result_json"]) if plan else None,
                           "delegations": tasks}, ensure_ascii=False)

    def read_task_record(self, *, action_id=None, offset=0, limit=6000):
        if not self.durable:
            raise ValueError("只有后台执行任务具有可回读的完整记录。")
        if action_id is None:
            rows = self.store.db.query_all("""SELECT logical_action_id,operation_key,state,task_revision FROM workspace_assistant_actions
                WHERE task_id=? ORDER BY rowid LIMIT 41 OFFSET ?""", (self.turn_id, offset))
            return {"records": [dict(row) for row in rows[:40]], "next_offset": offset + 40 if len(rows) > 40 else None}
        row = self.store.db.query_one("SELECT result_json,operation_key,state FROM workspace_assistant_actions WHERE task_id=? AND logical_action_id=?", (self.turn_id, action_id))
        if not row:
            raise ValueError("本任务没有此执行记录，请先列举真实动作 ID。")
        content = row["result_json"] or "null"
        end = min(len(content), offset + limit)
        return {"action_id": action_id, "operation_key": row["operation_key"], "state": row["state"],
            "text": content[offset:end], "offset": offset, "end": end, "total_chars": len(content),
            "next_offset": end if end < len(content) else None,
            "content_hash": hashlib.sha256(content.encode()).hexdigest()}

    def assert_proposal_allowed(self, items):
        revision = self.store.db.query_scalar("SELECT revision FROM workspace_assistant_tasks WHERE job_id=?", (self.turn_id,))
        rows = self.store.db.query_all("""SELECT a.payload FROM chat_action_requests a
            JOIN chat_action_cards c ON c.card_id=a.card_id JOIN chat_messages m ON m.message_id=c.message_id
            WHERE m.job_id=? AND a.status='rejected' AND a.action_type='create_candidate_proposal'
            AND COALESCE(json_extract(a.payload,'$.task_revision'),1)=?""", (self.turn_id, revision))
        # 新的人类修订可以重设目标；恢复或换工具名本身不会获得新授权。
        def clean(text):
            import unicodedata
            return ''.join(unicodedata.normalize('NFKC', str(text)).split()).casefold()
        for row in rows:
            prior = json.loads(row["payload"])
            for old in prior.get("items", [prior]):
                if any((clean(item.get("name")) == clean(old.get("name")) and item.get("asset_type") == old.get("asset_type"))
                       or (old.get("content") and clean(item.get("content")) == clean(old["content"])) for item in items):
                    raise ValueError("作者已拒绝等价设定提案，不能改名或换接口重新提交；请等待作者明确追加要求。")

    def discover(self, query: str = "", operation: str | None = None, offset: int = 0, category: str | None = None) -> dict:
        if operation:
            operation = self.catalog.resolve(operation).route
            if operation not in self.routes:
                raise ValueError("功能不存在，请先搜索功能清单。")
            route, method = self.routes[operation]
            spec = self.spec
            detail = spec["paths"][route.path][method.lower()]
            definitions: dict[str, Any] = {}
            def collect(value: Any) -> None:
                if isinstance(value, dict):
                    ref = value.get("$ref", "")
                    if ref.startswith("#/components/schemas/"):
                        name = ref.rsplit("/", 1)[-1]
                        if name not in definitions:
                            definitions[name] = spec["components"]["schemas"][name]
                            collect(definitions[name])
                    for item in value.values():
                        collect(item)
                elif isinstance(value, list):
                    for item in value:
                        collect(item)
            # 不注入所有响应模型，工具只需要正确构造输入。
            inputs = {k: detail[k] for k in ("summary", "description", "parameters", "requestBody") if k in detail}
            collect(inputs)
            self.inspected.add(operation)
            return {"operation": operation, "requires_confirmation": self.needs_confirmation(route, method),
                    "contract": self.catalog.resolve(operation).model_dump(),
                    "input": inputs, "components": {"schemas": definitions}}
        matches = []
        for name, (route, method) in self.routes.items():
            item = self.catalog.resolve(name)
            if (category is None or category.lower() in (item.category + " " + " ".join(route.tags)).lower()) and self.catalog.matches(item, query, self.catalog.actual[name]):
                matches.append({"operation": name, "title": item.name,
                                "operation_key": item.operation_key, "effect": item.effect,
                                "support": "interface" if item.confirmation == "interface" else "verification_pending" if item.verification == "not_verified" else "connected",
                                "verification": item.verification, "reason": item.reason,
                                "category": route.tags, "confirmation": self.needs_confirmation(route, method)})
        return {"current_project_id": self.project_id, "total": len(matches),
                "operations": matches[offset:offset + 30], "next_offset": offset + 30 if offset + 30 < len(matches) else None}

    def needs_confirmation(self, route: OperationInfo, method: str) -> bool:
        return self.catalog.resolve(f"{method} {route.path}").confirmation != "automatic"

    def call(self, *, operation: str, path: dict, query: dict, body: dict | None,
             reason: str, read_only: bool = False, wait_seconds: int = 0, attachment_id: str | None = None,
             delegation: dict | None = None, delegation_parameters: dict | None = None) -> dict:
        contract = self.catalog.resolve(operation)
        operation = contract.route
        if contract.operation_key == "postcommit_tasks.run_postcommit_tasks":
            # 批量入口允许省略作品；助手必须先把本轮范围写进预览与审批凭据。
            body = {**(body or {}), "project_id": (body or {}).get("project_id") or self.project_id}
        task_contract = {}
        if self.durable and contract.effect != "read":
            from database.workspace_revision_scope import chapter_references
            task_contract = json.loads(self.store.db.query_scalar("SELECT contract_json FROM workspace_assistant_tasks WHERE job_id=?", (self.turn_id,)))
            chapters = chapter_references({"path": path, "query": query, "body": body})
            if contract.operation_key == "postcommit_tasks.retry_postcommit_task":
                chapter = self.store.db.query_scalar("SELECT chapter_id FROM postcommit_tasks WHERE task_id=?", (path.get("task_id"),))
                if chapter:
                    chapters.add(chapter)
            if contract.operation_key == "postcommit_tasks.run_postcommit_tasks" and not (body or {}).get("chapter_id"):
                chapters.update(row["chapter_id"] for row in self.store.db.query_all(
                    "SELECT chapter_id FROM chapters WHERE project_id=?", (self.project_id,)))
            if chapters.intersection(task_contract.get("protected_chapters", {})):
                raise ValueError("作者已明确要求这章先别动，原任务不会派发对它的新写入。")
        # inspect_delegation 一次工具会读取多个端点，每个子请求必须有独立凭据。
        action_id = (self.action_id + ":" + hashlib.sha256(json.dumps([operation, path, query], sort_keys=True).encode()).hexdigest()[:16]) if self.action_id else None
        if operation not in self.routes:
            raise ValueError("未知功能，请调用 discover_operations 查找真实功能。")
        route, method = self.routes[operation]
        if route.path.startswith("/api/chat/") and path.get("session_id") != self.session_id:
            raise ValueError("只允许读取当前会话的附件。")
        if operation not in self.inspected:
            raise ValueError("请先用 discover_operations 的 operation 参数读取该功能的参数要求。")
        if contract.effect != "read" and not self.allow_execute:
            raise ValueError("当前为讨论模式，不允许执行写入。请切换为执行任务后发送。")
        if contract.effect != "read" and read_only:
            raise ValueError("此操作包含写入或初始化，不能使用只读调用。"
                             "请用 execute_operation 执行，并遵循该操作的审批要求。")
        if contract.confirmation in {"interface", "excluded"}:
            raise ValueError(contract.reason or "此操作需要作者在对应界面处理。")
        if self.cancelled():
            raise ValueError("用户已经停止任务，不再执行操作。")
        if wait_seconds and method != "GET":
            raise ValueError("只有读取状态允许等待，写操作请将 wait_seconds 设为 0。")
        attachment = None
        if attachment_id:
            if method != "POST":
                raise ValueError("顶层 attachment_id 只用于上传操作。读取附件正文时，请删除顶层 attachment_id，"
                                 "在 path 中填写 session_id 和 attachment_id，并重新执行读取；本次没有读取附件。")
            attachment = self.store.db.query_one(
                "SELECT * FROM workspace_agent_attachments WHERE attachment_id=? AND session_id=?", (attachment_id, self.session_id))
            if not attachment:
                raise ValueError("附件不存在或不属于当前会话，请让作者重新上传。")
        saved = None
        if self.durable and action_id:
            saved = self.store.db.query_one("""SELECT s.* FROM workspace_agent_steps s
                JOIN workspace_assistant_steps a ON a.step_id=s.step_id
                WHERE a.task_id=? AND a.logical_action_id=?""", (self.turn_id, action_id))
            if not saved:
                # 新模型轮次可沿用范围外的原授权，参数与对象必须完全一致。
                for step_id in task_contract.get("preserved_approvals", []):
                    candidate = self.store.db.query_one("SELECT * FROM workspace_agent_steps WHERE step_id=? AND turn_id=? AND operation=?", (step_id, self.turn_id, operation))
                    if not candidate:
                        continue
                    previous = json.loads(candidate["arguments_json"])
                    old_body, new_body = dict(previous.get("body") or {}), dict(body or {})
                    old_body.pop("expected_updated_at", None)
                    new_body.pop("expected_updated_at", None)
                    if previous.get("path") == path and previous.get("query") == query and old_body == new_body and previous.get("attachment_id") == attachment_id:
                        saved = candidate
                        break
            if saved:
                raw_saved = json.loads(saved["arguments_json"])
                # 恢复必须沿用作者当时看到的版本，不能重新注入最新版本覆盖手工修改。
                body = raw_saved.get("body")
                origin = self.store.db.query_one("SELECT result_json FROM workspace_assistant_operation_receipts WHERE step_id=?", (saved["step_id"],))
                if origin:
                    result = verify_operation(self.store.db, contract, json.loads(origin["result_json"]), project_id=self.project_id, path=path, body=body,
                        runtime_paths=getattr(self.app.state, "runtime_paths", None), attachment=attachment)
                    self.store.update(saved["step_id"], "succeeded" if result["verification"]["state"] == "verified" else "unverified", result)
                    if contract.verification == "proposal" and result["verification"]["state"] == "verified":
                        from services.workspace_proposal_approval import expose_outline_proposal
                        return expose_outline_proposal(self, saved["step_id"], result)
                    return result
                child = self.store.db.query_one("SELECT child_job_id FROM workspace_assistant_dependencies WHERE source_step_id=?", (saved["step_id"],))
                if child:
                    job = self.app.state.job_store.get_required(child["child_job_id"])
                    return {"status_code": 202, "data": {"job": job}, "outcome": "started", "message": "已查回原子任务，不能再次创建。"}
                if saved["status"] in {"succeeded", "started", "unverified", "failed", "waiting_proposal"}:
                    return json.loads(saved["result_json"])
                if saved["status"] in {"running", "interrupted"} and contract.effect != "read":
                    return {"status": "unknown", "message": "原操作结果尚未核对，不能重复提交。"}
                if saved["status"] in {"rejected", "cancelled"}:
                    return {"status": "rejected", "executed": False, "message": "作者已拒绝或取消此操作，不得换接口重试。"}
        before = None
        if not saved and operation == "PUT /api/chapters/{chapter_id}" and body:
            row = self.store.db.query_one("SELECT * FROM chapters WHERE chapter_id=?", (path.get("chapter_id"),))
            if row is not None:
                body = dict(body)
                body.setdefault("expected_updated_at", row["updated_at"])
                before = {key: row[key] for key in body if key in row.keys()}
        raw = {"path": path, "query": query, "body": body, "attachment_id": attachment_id, "before": before}
        if self.durable and method == "PUT":
            from database.workspace_assistant_store import digest
            for key, table in (("project_id", "projects"), ("volume_id", "volumes"), ("chapter_id", "chapters")):
                if key in path:
                    row = self.store.db.query_one(f"SELECT * FROM {table} WHERE {key}=?", (path[key],))
                    if row:
                        raw["version_guard"] = {"table": table, "key": key, "id": path[key], "hash": digest(dict(row))}
            if saved:
                raw["version_guard"] = json.loads(saved["arguments_json"]).get("version_guard")
        if delegation:
            raw.update(delegation=delegation, delegation_parameters=delegation_parameters)
        def contains_secret(value: Any) -> bool:
            if isinstance(value, dict):
                return any(k.lower() in _SECRET_FIELDS or contains_secret(v) for k, v in value.items())
            return isinstance(value, list) and any(contains_secret(v) for v in value)
        if contains_secret(raw):
            raise ValueError("密钥请在模型配置界面填写，助手不能读取或传递明文密钥。")
        if contract.effect != "read":
            validate_scope(self.store.db, {"path": path, "query": query, "body": body}, project_id=self.project_id)
            if self.durable:
                denied = self.store.db.query_all("SELECT arguments_json FROM workspace_agent_steps WHERE turn_id=? AND status='rejected'", (self.turn_id,))
                for item in denied:
                    rejected_path = json.loads(item["arguments_json"]).get("path", {})
                    if rejected_path and any(k in path and path[k] == v for k, v in rejected_path.items() if k != "project_id"):
                        raise ValueError("作者已拒绝对该对象的操作，不能换接口重试；如需更改，请由作者追加新要求。")
        serialized_args = json.dumps(redact(raw), ensure_ascii=False)
        if contract.effect != "read":
            prior = self.store.db.query_one(
                "SELECT status,result_json FROM workspace_agent_steps WHERE session_id=? AND turn_id=? AND operation=? AND arguments_json=? AND status IN ('succeeded','started','unverified','interrupted','rejected') ORDER BY rowid DESC LIMIT 1",
                (self.session_id, self.turn_id, operation, serialized_args),
            )
            if prior:
                return {"already_processed": True, "status": prior["status"], "previous_result": json.loads(prior["result_json"] or "null")}
        url = route.path
        required = set(re.findall(r"\{([^}:]+)(?::[^}]+)?\}", url))
        if set(path) != required:
            from schemas.workspace_operations import WorkspacePathValidationError
            raise WorkspacePathValidationError(f"路径参数必须为 {sorted(required)}，请使用查询结果中的真实 ID。")
        for key, value in path.items():
            if str(value) in {".", ".."} or any(c in str(value) for c in ("/", "\\", "%", "?", "#")):
                raise ValueError("路径参数包含非法字符，请重新查询对象 ID。")
            url = re.sub(r"\{" + re.escape(key) + r"(?::[^}]+)?\}", quote(str(value), safe=""), url)
        needs_approval = self.needs_confirmation(route, method)
        # 其他作品的操作必须把范围摆到用户眼前，不能静默越过当前作品。
        if method != "GET" and any(str(v) != self.project_id for k, v in {**path, **query, **(body or {})}.items() if k == "project_id"):
            needs_approval = True
        for key, table in (("chapter_id", "chapters"), ("volume_id", "volumes")):
            target_id = path.get(key) or (body or {}).get(key)
            if method != "GET" and target_id:
                owner = self.store.db.query_one(f"SELECT project_id FROM {table} WHERE {key}=?", (target_id,))
                if owner and owner["project_id"] != self.project_id:
                    needs_approval = True
        if method == "POST" and re.fullmatch(r"/api/backups/[^/]+/restore", url):
            # 全库恢复要求其他请求全部结束；交给界面在本轮响应结束后调用同一接口。
            step_id = self.store.add(self.session_id, self.turn_id, operation, reason, raw, "deferred")
            self.store.update(step_id, "deferred", {"restore_path": url})
            return {"status": "deferred_restore", "message": "还原点已准备。恢复会替换当前工作台数据，请在执行记录中确认恢复。"}
        with self.store.db.transaction():
            self.boundary()
            step_id = saved["step_id"] if saved else self.store.add(self.session_id, self.turn_id, operation, reason, raw,
                                     "pending" if needs_approval else "approved" if self.durable else "running")
            if self.durable and action_id and not saved:
                self.store.db.execute("INSERT INTO workspace_assistant_steps(step_id,task_id,logical_action_id) VALUES(?,?,?)",
                                      (step_id, self.turn_id, action_id))
        if needs_approval:
            if self.durable and self.store.status(step_id) == "pending":
                return {"waiting": {"kind": "operation", "step_id": step_id}, "status": "awaiting_confirmation"}
            deadline = time.monotonic() + self.approval_timeout
            while self.store.status(step_id) == "pending":
                if self.cancelled() or time.monotonic() >= deadline:
                    self.store.update(step_id, "cancelled", {"message": "确认已取消或超时，尚未执行。"})
                    return {"status": "cancelled", "executed": False}
                time.sleep(0.2)
            if self.store.status(step_id) != "approved":
                return {"status": "rejected", "executed": False, "message": "用户拒绝了操作，不要通过其他接口重试同一操作。"}
        if self.cancelled():
            self.store.update(step_id, "cancelled")
            return {"status": "cancelled", "executed": False}
        from services.workspace_local_operations import LOCAL_OPERATIONS, execute_local_operation
        if self.durable and operation in LOCAL_OPERATIONS:
            from pydantic import ValidationError
            from services.project_service import ProjectServiceError
            try:
                with self.store.db.transaction():
                    self.boundary()
                    guard = raw.get("version_guard")
                    if guard:
                        from database.workspace_assistant_store import digest
                        current = self.store.db.query_one(f"SELECT * FROM {guard['table']} WHERE {guard['key']}=?", (guard["id"],))
                        if current is None or digest(dict(current)) != guard["hash"]:
                            raise ProjectServiceError("对象在预览后发生变化，请重新读取并提出新的预览，不能覆盖较新内容。")
                    result = execute_local_operation(self.store.db, operation, path, body)
                    result = verify_operation(self.store.db, contract, result, project_id=self.project_id, path=path, body=body)
                    self.store.update(step_id, {"verified": "succeeded", "failed": "failed"}.get(result["verification"]["state"], "unverified"), result)
                    return result
            except (ValidationError, ProjectServiceError) as exc:
                result = verify_operation(self.store.db, contract, {"status_code": 409, "data": {"message": str(exc)}}, project_id=self.project_id, path=path, body=body)
                self.store.update(step_id, "failed", result)
                return result
        with self.store.db.transaction():
            self.boundary()
            self.store.update(step_id, "running")
        try:
            deadline = time.monotonic() + wait_seconds
            while time.monotonic() < deadline:
                if self.cancelled():
                    self.store.update(step_id, "cancelled")
                    return {"status": "cancelled", "executed": False}
                time.sleep(min(0.2, max(0, deadline - time.monotonic())))
            # 在应用原事件循环调度；生成任务不会随临时事件循环退出而被取消。
            invocation = None
            if self.durable:
                row = self.store.db.query_one("SELECT lease_token,revision FROM workspace_assistant_tasks WHERE job_id=?", (self.turn_id,))
                invocation = {"task_id": self.turn_id, "step_id": step_id, "lease": row["lease_token"], "revision": row["revision"]}
            future = asyncio.run_coroutine_threadsafe(self._request_with_origin(method, url, query, body, attachment, invocation), self.loop)
            result = future.result(timeout=300)
        except Exception:
            self.store.update(step_id, "interrupted", {"message": "接口调用中断，执行结果未知，请先查询对象或任务状态，勿重复提交。"})
            return {"status": "unknown", "message": "接口调用中断，执行结果未知，请查询状态，勿重复提交。"}
        result = verify_operation(self.store.db, contract, result, project_id=self.project_id, path=path, body=body,
            runtime_paths=getattr(self.app.state, "runtime_paths", None), attachment=attachment)
        status = {"verified": "succeeded", "not_verified": "unverified", "pending": "started",
                  "failed": "failed"}[result["verification"]["state"]]
        if contract.effect != "read" and result["status_code"] >= 500:
            # 服务器报错可能发生在业务提交之后；保留原响应，但禁止按“未执行”重放。
            status = "interrupted"
            result["outcome"] = "unknown"
            result["verification"]["message"] = "接口返回服务端错误，写入结果待核对，请先查询对象，勿重复提交。"
        self.store.update(step_id, status, result)
        if self.durable and contract.verification == "proposal" and status == "succeeded":
            from services.workspace_proposal_approval import expose_outline_proposal
            return expose_outline_proposal(self, step_id, result)
        return result

    async def _request_with_origin(self, method, url, query, body, attachment, invocation):
        from services.workspace_invocation import workspace_invocation
        if invocation is not None:
            invocation = {**invocation, "db": self.store.db}
        token = workspace_invocation.set(invocation)
        try:
            return await self._request(method, url, query, body, attachment)
        finally:
            workspace_invocation.reset(token)

    async def _request(self, method: str, url: str, query: dict, body: dict | None, attachment: Any = None) -> dict:
        transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1",
                                   headers={"X-Novel-OS-Token": self.token}) as client:
            if attachment is not None:
                content = await asyncio.to_thread(Path(attachment["stored_path"]).read_bytes)
                if url == "/api/projects/import/upload":
                    response = await client.post(url, content=content, headers={"Content-Type": "application/zip"}, params=query)
                else:
                    response = await client.post(url, params=query, data=body or {},
                        files={"file": (attachment["filename"], content, attachment["content_type"])})
            else:
                response = await client.request(method, url, params=query, json=body)
            artifact_verified = False
            if method == "POST" and url == f"/api/projects/{self.project_id}/export" and response.status_code < 400:
                import io
                import zipfile
                export = response.json()
                download_url = f"/api/exports/{export['archive_id']}/download"
                downloaded = await client.get(download_url)
                if downloaded.status_code == 200:
                    with zipfile.ZipFile(io.BytesIO(downloaded.content)) as archive:
                        manifest = json.loads(archive.read("manifest.json"))
                        artifact_verified = (archive.testzip() is None and manifest.get("project_id") == self.project_id
                            and manifest.get("archive_id") == export["archive_id"] and len(downloaded.content) == export["bytes"])
        if "application/json" in response.headers.get("content-type", ""):
            data = redact(response.json())
        else:
            data = {"download_path": url, "content_type": response.headers.get("content-type"),
                    "bytes": len(response.content)}
        if artifact_verified:
            data["download_url"] = download_url
            data.pop("path", None)
        return {"status_code": response.status_code, "data": data, **({"artifact_verified": True} if artifact_verified else {})}
