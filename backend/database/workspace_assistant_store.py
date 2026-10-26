"""助手任务及执行凭据。业务写入和成功凭据可在同一线程的事务中提交。"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Callable
from uuid import uuid4

from database.connection import Database
from database.job_store import JobStore
from database.state_manager import StateManager
from schemas.workspace_operations import WorkspaceTaskContract


def encoded(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value: Any) -> str:
    return hashlib.sha256(encoded(value).encode("utf-8")).hexdigest()


class WorkspaceAssistantStore:
    def __init__(self, db: Database, jobs: JobStore | None = None):
        self.db = db
        self.jobs = jobs or JobStore(db)

    def get(self, task_id: str) -> dict[str, Any]:
        row = self.db.query_one("SELECT * FROM workspace_assistant_tasks WHERE job_id=?", (task_id,))
        if row is None:
            raise ValueError("助手任务不存在或是不可恢复的历史对话。")
        result = dict(row)
        for key in ("contract", "request", "budget", "usage", "configuration"):
            result[key] = json.loads(result.pop(f"{key}_json"))
        result["job"] = self.jobs.get_required(task_id)
        return result

    def list(self, session_id: str, *, limit: int = 30, before: int | None = None,
             status: str | None = None) -> list[dict]:
        conditions, params = ["t.session_id=?"], [session_id]
        if before is not None:
            conditions.append("t.rowid<?")
            params.append(before)
        if status is not None:
            conditions.append("j.status=?")
            params.append(status)
        rows = self.db.query_all("SELECT t.job_id,t.rowid AS cursor FROM workspace_assistant_tasks t "
            "JOIN jobs j ON j.job_id=t.job_id WHERE " + " AND ".join(conditions)
            + " ORDER BY t.rowid DESC LIMIT ?", (*params, limit))
        return [{**self.get(row["job_id"]), "cursor": row["cursor"]} for row in rows]

    def action(self, task_id: str, action_id: str) -> dict | None:
        row = self.db.query_one("SELECT * FROM workspace_assistant_actions WHERE task_id=? AND logical_action_id=?", (task_id, action_id))
        return dict(row) if row else None

    def save_action(self, task_id: str, token: str, action_id: str, result: dict, *, state: str = "succeeded") -> dict:
        with self.db.transaction():
            self.require_lease(task_id, token)
            self.db.execute("UPDATE workspace_assistant_actions SET state=?,result_json=? WHERE task_id=? AND logical_action_id=?",
                            (state, encoded(result), task_id, action_id))
        return result

    def save_usage(self, task_id: str, token: str, usage: dict) -> None:
        with self.db.transaction():
            self.require_lease(task_id, token)
            self.db.execute("UPDATE workspace_assistant_tasks SET usage_json=? WHERE job_id=?", (encoded(usage), task_id))

    def save_configuration(self, task_id: str, token: str, configuration: dict) -> None:
        with self.db.transaction():
            self.require_lease(task_id, token)
            self.db.execute("UPDATE workspace_assistant_tasks SET configuration_json=? WHERE job_id=?", (encoded(configuration), task_id))

    def create(self, *, session_id: str, request_id: str, request: dict[str, Any],
               budget: dict[str, Any], configuration: dict[str, Any] | None = None) -> dict[str, Any]:
        content = request["content"]
        signature = digest({"request": request, "budget": budget})
        with self.db.transaction():
            prior = self.db.query_one("SELECT job_id,request_hash FROM workspace_assistant_tasks WHERE session_id=? AND request_id=?", (session_id, request_id))
            if prior:
                if prior["request_hash"] != signature:
                    raise ValueError("请求标识已用于不同内容或预算，请保留原请求重试或创建新任务。")
                return self.get(prior["job_id"])
            session = self.db.query_one("SELECT project_id FROM chat_sessions WHERE session_id=?", (session_id,))
            if session is None:
                raise ValueError("会话不存在，请重新打开助手。")
            project_id = session["project_id"]
            state = StateManager(self.db)
            message_id = state.append_chat_message(session_id=session_id, role="user", content=content)
            state.name_session_from_first_message(session_id, content)
            job = self.jobs.create(project_id=project_id, job_type="chat_message", progress_note="助手任务已保存，等待执行")
            contract = WorkspaceTaskContract(original_request=content, project_id=project_id).model_dump()
            from schemas.workspace_operations import CHAPTER_CONTRACT_FIELDS
            # 作者说“保留正文”时，基准必须早于任何模型动作，不能在终验前才取值。
            contract["initial_chapters"] = {row["chapter_id"]: {
                field: digest(row[field]) for field in CHAPTER_CONTRACT_FIELDS
            } for row in self.db.query_all("SELECT chapter_id,title,content,draft_content,volume_id FROM chapters WHERE project_id=?", (project_id,))}
            self.db.execute("""INSERT INTO workspace_assistant_tasks
                (job_id,session_id,message_id,request_id,request_hash,contract_json,request_json,budget_json,configuration_json)
                VALUES(?,?,?,?,?,?,?,?,?)""", (job["job_id"], session_id, message_id, request_id, signature,
                encoded(contract), encoded(request), encoded(budget), encoded(configuration or {})))
            return self.get(job["job_id"])

    def claim(self, task_id: str, *, epoch: str) -> str:
        with self.db.transaction():
            task = self.get(task_id)
            if task["lease_token"] or task["job"]["status"] not in {"pending", "paused", "awaiting_user"}:
                raise ValueError("任务仍在执行或已经结束，不能重复启动。")
            token = uuid4().hex
            self.db.execute("UPDATE workspace_assistant_tasks SET lease_token=?,runtime_epoch=?,waiting_reason=NULL WHERE job_id=?",
                            (token, epoch, task_id))
            self.jobs.transition(task_id, "running")
            return token

    def require_lease(self, task_id: str, token: str) -> dict[str, Any]:
        task = self.get(task_id)
        if task["lease_token"] != token or task["job"]["status"] != "running":
            raise ValueError("任务执行占用已失效，请核对当前任务状态。")
        return task

    def release(self, task_id: str, token: str, *, status: str, reason: str) -> None:
        with self.db.transaction():
            self.require_lease(task_id, token)
            self.jobs.transition(task_id, status, progress_note=reason)
            self.db.execute("UPDATE workspace_assistant_tasks SET lease_token=NULL,waiting_reason=? WHERE job_id=?", (reason, task_id))

    def recover(self, *, epoch: str) -> list[str]:
        recovered = []
        with self.db.transaction():
            rows = self.db.query_all("""SELECT t.job_id,t.waiting_reason,j.status FROM workspace_assistant_tasks t JOIN jobs j ON j.job_id=t.job_id
                WHERE (t.runtime_epoch IS NULL OR t.runtime_epoch!=?) AND j.status IN ('running','pending')""", (epoch,))
            for row in rows:
                if row["waiting_reason"] == "cancel_requested":
                    self.jobs.cancel(row["job_id"], reason="已执行重启前保存的停止请求")
                    self.db.execute("UPDATE workspace_assistant_tasks SET lease_token=NULL WHERE job_id=?", (row["job_id"],))
                    continue
                # pending 也必须经过现有状态机，不直接写 jobs。
                if row["status"] == "pending":
                    self.jobs.transition(row["job_id"], "running")
                self.jobs.transition(row["job_id"], "paused", progress_note="进程重启，请核对后继续原任务")
                self.db.execute("UPDATE workspace_assistant_tasks SET lease_token=NULL,waiting_reason='restart_recovery' WHERE job_id=?", (row["job_id"],))
                recovered.append(row["job_id"])
            # 等待作者的任务保留审批，只清除旧执行者占用。
            self.db.execute("""UPDATE workspace_assistant_tasks SET lease_token=NULL WHERE
                (runtime_epoch IS NULL OR runtime_epoch!=?) AND job_id IN (SELECT job_id FROM jobs WHERE status='awaiting_user')""", (epoch,))
        return recovered

    def prepare_action(self, task_id: str, token: str, *, action_id: str, operation_key: str,
                       arguments: dict[str, Any], revision: int) -> dict[str, Any]:
        with self.db.transaction():
            task = self.require_lease(task_id, token)
            if task["revision"] != revision:
                raise ValueError("任务要求已变化，请按最新要求重新核对待执行动作。")
            row = self.db.query_one("SELECT * FROM workspace_assistant_actions WHERE task_id=? AND logical_action_id=?", (task_id, action_id))
            if row:
                if row["operation_key"] != operation_key or row["arguments_hash"] != digest(arguments):
                    raise ValueError("同一逻辑动作不能更换操作或参数，请先核对原动作。")
                if row["task_revision"] != revision and row["state"] != "succeeded":
                    raise ValueError("旧版本动作需要按最新要求重新核对，不能沿用旧审批执行。")
                return dict(row)
            self.db.execute("""INSERT INTO workspace_assistant_actions
                (task_id,logical_action_id,operation_key,arguments_hash,arguments_json,task_revision,state)
                VALUES(?,?,?,?,?,?,'prepared')""", (task_id, action_id, operation_key, digest(arguments), encoded(arguments), revision))
            return dict(self.db.query_one("SELECT * FROM workspace_assistant_actions WHERE task_id=? AND logical_action_id=?", (task_id, action_id)))

    def execute_local(self, task_id: str, token: str, *, action_id: str, operation_key: str,
                      arguments: dict[str, Any], revision: int, execute: Callable[[], dict]) -> dict:
        """只接受同步本地事务操作；不得在 execute 中等待 HTTP、文件或模型调用。"""
        with self.db.transaction():
            action = self.prepare_action(task_id, token, action_id=action_id, operation_key=operation_key,
                                         arguments=arguments, revision=revision)
            if action["state"] == "succeeded":
                return json.loads(action["result_json"])
            if action["state"] not in {"prepared", "approved"}:
                raise ValueError("动作尚未获批、已被拒绝或结果未知，请先核对，不能直接重放。")
            result = execute()
            self.db.execute("UPDATE workspace_assistant_actions SET state='succeeded',result_json=? WHERE task_id=? AND logical_action_id=?",
                            (encoded(result), task_id, action_id))
            return result

    def revise(self, task_id: str, *, request_id: str, content: str) -> dict:
        with self.db.transaction():
            task = self.get(task_id)
            prior = self.db.query_one("SELECT content FROM workspace_assistant_revisions WHERE task_id=? AND request_id=?", (task_id, request_id))
            if prior:
                if prior["content"] != content:
                    raise ValueError("追加要求的请求标识已用于其他内容。")
                return task
            if task["job"]["status"] in {"completed", "cancelled", "failed"}:
                raise ValueError("任务已经结束，请新建任务处理新要求。")
            revision = task["revision"] + 1
            self.db.execute("INSERT INTO workspace_assistant_revisions(task_id,revision,request_id,content) VALUES(?,?,?,?)", (task_id, revision, request_id, content))
            contract = {**task["contract"], "revision": revision}
            from database.workspace_revision_scope import protected_chapters_for_revision, released_chapters_for_revision, chapter_references
            protected = protected_chapters_for_revision(self.db, task["job"]["project_id"], content)
            released = released_chapters_for_revision(self.db, task["job"]["project_id"], content)
            suspended = set(contract.get("suspended_dependencies", []))
            if released:
                contract["protected_chapters"] = {key: value for key, value in contract.get("protected_chapters", {}).items() if key not in released}
            preserved = []
            if protected:
                from schemas.workspace_operations import CHAPTER_CONTRACT_FIELDS
                contract["protected_chapters"] = {**{
                    chapter_id: {field: digest(row[field]) for field in CHAPTER_CONTRACT_FIELDS}
                    for chapter_id in protected
                    if (row := self.db.query_one("SELECT * FROM chapters WHERE chapter_id=?", (chapter_id,)))}, **contract.get("protected_chapters", {})}
            if protected or released:
                for step in self.db.query_all("SELECT * FROM workspace_agent_steps WHERE turn_id=? AND status IN ('pending','approved')", (task_id,)):
                    targets = chapter_references(json.loads(step["arguments_json"]))
                    if targets and not targets.intersection(contract.get("protected_chapters", {})):
                        preserved.append(step["step_id"])
                for child in self.db.query_all("""SELECT d.child_job_id,d.task_revision,j.chapter_id FROM workspace_assistant_dependencies d
                    JOIN jobs j ON j.job_id=d.child_job_id WHERE d.task_id=?""", (task_id,)):
                    if child["chapter_id"] in contract.get("protected_chapters", {}):
                        if child["task_revision"] == task["revision"]:
                            suspended.add(child["child_job_id"])
                    elif child["chapter_id"] and (child["task_revision"] == task["revision"] or
                            (child["child_job_id"] in suspended and child["chapter_id"] in (released or set()))):
                        self.db.execute("UPDATE workspace_assistant_dependencies SET task_revision=? WHERE task_id=? AND child_job_id=?",
                                        (revision, task_id, child["child_job_id"]))
                        suspended.discard(child["child_job_id"])
            else:
                # 复杂修订不能借后来的单章解禁自动恢复旧子任务授权。
                suspended.clear()
            contract["suspended_dependencies"] = sorted(suspended)
            contract["preserved_approvals"] = preserved
            self.db.execute("UPDATE workspace_assistant_tasks SET revision=?,contract_json=?,final_message_id=NULL WHERE job_id=?", (revision, encoded(contract), task_id))
            # 明确章节保护只使范围内动作失效；其余复杂要求保守地重新核对。
            self.db.execute("""UPDATE workspace_agent_steps SET status='cancelled' WHERE turn_id=?
                AND status IN ('pending','approved','waiting_interface','waiting_proposal')
                AND step_id NOT IN (SELECT step_id FROM workspace_assistant_command_claims)
                AND step_id NOT IN (SELECT value FROM json_each(?))""", (task_id, encoded(preserved)))
            for row in self.db.query_all("SELECT result_json FROM workspace_assistant_actions WHERE task_id=? AND state='awaiting_approval'", (task_id,)):
                waiting = json.loads(row["result_json"] or "{}").get("waiting", {})
                for action_request in waiting.get("request_ids", []):
                    status = self.db.query_scalar("SELECT status FROM chat_action_requests WHERE request_id=?", (action_request,))
                    if status in {"pending", "confirmed"}:
                        StateManager(self.db).reject_action_request(action_request, reason="任务要求已更新，请按新要求重新提出操作。")
            StateManager(self.db).append_chat_message(session_id=task["session_id"], role="user", content=content, job_id=task_id)
            return self.get(task_id)
