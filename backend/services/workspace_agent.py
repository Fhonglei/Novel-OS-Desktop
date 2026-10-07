"""工作台工具入口：从真实路由发现能力，经原接口执行，保留审批和执行记录。"""

from __future__ import annotations

import asyncio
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


# 新增接口默认需要确认，只有明确可重复检查或新建草稿的动作自动执行。
_AUTOMATIC = frozenset({
    "create_volume", "create_chapter", "generate_chapter", "generate_blueprint",
    "extract_chapter_memory",
    "review_chapter", "revise_chapter", "polish", "rewrite", "expand", "continue_prose",
    "summarize", "diagnosis", "search", "search_by_tags", "build_context",
    "explain_lorebook_match", "diff_versions", "prepare_commit", "export_project",
    "create_restore_point", "create_workspace_restore_point", "verify_restore_point",
    "create_patch", "add_goal_item", "split_goal_text", "propose_first_volume",
    "propose_first_near_term", "propose_rolling_near_term", "propose_volume_revision",
})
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
        count = self.db.execute(
            "UPDATE workspace_agent_steps SET status=? WHERE step_id=? AND session_id=? AND status='pending'",
            ("approved" if approved else "rejected", step_id, session_id),
        )
        if count != 1:
            raise ValueError("该操作已经处理或不属于当前会话，请刷新执行记录。")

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
                 approval_timeout: float = 600) -> None:
        self.app, self.token, self.loop, self.store = app, token, loop, store
        self.session_id, self.turn_id, self.project_id = session_id, turn_id, project_id
        self.cancelled, self.allow_execute = cancelled, allow_execute
        self.approval_timeout = approval_timeout
        self.routes: dict[str, tuple[OperationInfo, str]] = {}
        # OpenAPI 已展开 FastAPI 的延迟 include_router；直接枚举 app.routes 会漏掉子路由。
        self.spec = app.openapi()
        for path, operations in self.spec["paths"].items():
            if not path.startswith("/api/"):
                continue
            # 禁止递归调用助手、批准自己的操作或订阅无限事件流。
            if path.startswith("/api/chat/") or any(x in path for x in ("/events", "/stream")):
                continue
            for verb, detail in operations.items():
                method = verb.upper()
                if method in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
                    name = detail.get("operationId", "").split("_api_", 1)[0]
                    route = OperationInfo(path, name, detail.get("summary", ""), detail.get("description", ""), detail.get("tags", []))
                    self.routes[f"{method} {route.path}"] = (route, method)
        self.inspected: set[str] = set()
        from services.workspace_delegation import WorkspaceDelegation
        self.delegation = WorkspaceDelegation(self)

    def navigate(self, *, view: str, chapter_id: str | None, reason: str) -> dict:
        if not self.allow_execute or self.cancelled():
            raise ValueError("当前不允许打开界面，请在执行任务模式下重试。")
        if view == "chapter":
            chapter = self.store.db.query_one("SELECT project_id FROM chapters WHERE chapter_id=?", (chapter_id,))
            if chapter is None or chapter["project_id"] != self.project_id:
                raise ValueError("章节不存在或不属于当前作品，请重新查询章节目录。")
        data = {"navigation": {"view": view, "chapter_id": chapter_id}}
        step = self.store.add(self.session_id, self.turn_id, "OPEN workspace", reason, data, "running")
        self.store.update(step, "succeeded", {"data": data})
        return {"status": "requested", "message": "已向界面发送打开请求；未保存的编辑可能阻止导航。"}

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
        return json.dumps({"attachments": [dict(a) for a in attachments], "executed_steps": history,
                           "plan": json.loads(plan["result_json"]) if plan else None,
                           "delegations": tasks}, ensure_ascii=False)

    def discover(self, query: str = "", operation: str | None = None, offset: int = 0) -> dict:
        if operation:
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
                    "input": inputs, "components": {"schemas": definitions}}
        terms = query.lower().split()
        matches = []
        for name, (route, method) in self.routes.items():
            description = (route.description or "").split("\n")[0]
            text = f"{name} {route.name} {route.tags} {route.summary} {description}".lower()
            if all(term in text for term in terms):
                matches.append({"operation": name, "title": route.summary or description or route.name,
                                "category": route.tags, "confirmation": self.needs_confirmation(route, method)})
        return {"current_project_id": self.project_id, "total": len(matches),
                "operations": matches[offset:offset + 30], "next_offset": offset + 30 if offset + 30 < len(matches) else None}

    @staticmethod
    def needs_confirmation(route: OperationInfo, method: str) -> bool:
        return method != "GET" and route.name not in _AUTOMATIC

    def call(self, *, operation: str, path: dict, query: dict, body: dict | None,
             reason: str, read_only: bool = False, wait_seconds: int = 0, attachment_id: str | None = None,
             delegation: dict | None = None, delegation_parameters: dict | None = None) -> dict:
        if operation not in self.routes:
            raise ValueError("未知功能，请调用 discover_operations 查找真实功能。")
        route, method = self.routes[operation]
        if operation not in self.inspected:
            raise ValueError("请先用 discover_operations 的 operation 参数读取该功能的参数要求。")
        if method != "GET" and (read_only or not self.allow_execute):
            raise ValueError("当前为讨论模式，不允许执行写入。请切换为执行任务后发送。")
        if self.cancelled():
            raise ValueError("用户已经停止任务，不再执行操作。")
        if wait_seconds and method != "GET":
            raise ValueError("只有读取状态允许等待，写操作请将 wait_seconds 设为 0。")
        attachment = None
        if attachment_id:
            if method != "POST":
                raise ValueError("附件只允许用于上传操作。")
            attachment = self.store.db.query_one(
                "SELECT * FROM workspace_agent_attachments WHERE attachment_id=? AND session_id=?", (attachment_id, self.session_id))
            if not attachment:
                raise ValueError("附件不存在或不属于当前会话，请让作者重新上传。")
        before = None
        if operation == "PUT /api/chapters/{chapter_id}" and body:
            row = self.store.db.query_one("SELECT * FROM chapters WHERE chapter_id=?", (path.get("chapter_id"),))
            if row is not None:
                body = dict(body)
                body.setdefault("expected_updated_at", row["updated_at"])
                before = {key: row[key] for key in body if key in row.keys()}
        raw = {"path": path, "query": query, "body": body, "attachment_id": attachment_id, "before": before}
        if delegation:
            raw.update(delegation=delegation, delegation_parameters=delegation_parameters)
        def contains_secret(value: Any) -> bool:
            if isinstance(value, dict):
                return any(k.lower() in _SECRET_FIELDS or contains_secret(v) for k, v in value.items())
            return isinstance(value, list) and any(contains_secret(v) for v in value)
        if contains_secret(raw):
            raise ValueError("密钥请在模型配置界面填写，助手不能读取或传递明文密钥。")
        serialized_args = json.dumps(redact(raw), ensure_ascii=False)
        if method != "GET":
            prior = self.store.db.query_one(
                "SELECT status,result_json FROM workspace_agent_steps WHERE session_id=? AND turn_id=? AND operation=? AND arguments_json=? AND status IN ('succeeded','rejected') ORDER BY rowid DESC LIMIT 1",
                (self.session_id, self.turn_id, operation, serialized_args),
            )
            if prior:
                return {"already_processed": True, "status": prior["status"], "previous_result": json.loads(prior["result_json"] or "null")}
        url = route.path
        required = set(re.findall(r"\{([^}:]+)(?::[^}]+)?\}", url))
        if set(path) != required:
            raise ValueError(f"路径参数必须为 {sorted(required)}，请使用查询结果中的真实 ID。")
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
        step_id = self.store.add(self.session_id, self.turn_id, operation, reason, raw,
                                 "pending" if needs_approval else "running")
        if needs_approval:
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
        self.store.update(step_id, "running")
        try:
            deadline = time.monotonic() + wait_seconds
            while time.monotonic() < deadline:
                if self.cancelled():
                    self.store.update(step_id, "cancelled")
                    return {"status": "cancelled", "executed": False}
                time.sleep(min(0.2, max(0, deadline - time.monotonic())))
            # 在应用原事件循环调度；生成任务不会随临时事件循环退出而被取消。
            future = asyncio.run_coroutine_threadsafe(self._request(method, url, query, body, attachment), self.loop)
            result = future.result(timeout=300)
        except Exception:
            self.store.update(step_id, "failed", {"message": "接口调用中断，执行结果未知，请先查询对象或任务状态，勿重复提交。"})
            return {"status": "unknown", "message": "接口调用中断，执行结果未知，请查询状态，勿重复提交。"}
        status = "succeeded" if result["status_code"] < 400 else "failed"
        self.store.update(step_id, status, result)
        return result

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
        if "application/json" in response.headers.get("content-type", ""):
            data = redact(response.json())
            serialized = json.dumps(data, ensure_ascii=False, default=str)
            if len(serialized) > 50000:
                data = {"truncated": True, "preview": serialized[:50000], "message": "结果过长，请使用分页或过滤参数。"}
        else:
            data = {"download_path": url, "content_type": response.headers.get("content-type"),
                    "bytes": len(response.content)}
        return {"status_code": response.status_code, "data": data}
