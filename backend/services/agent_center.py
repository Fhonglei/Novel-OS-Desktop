"""Agent 中心的只读投影；任务状态只取原任务表，委派关系只取持久记录。"""

from __future__ import annotations

import json

from database.connection import Database
from schemas.jobs import JobView


ACTIVE = ("pending", "running", "paused", "awaiting_user", "approved")


def _object(raw):
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


class AgentCenterService:
    def __init__(self, db: Database):
        self.db = db

    def list(self, project_id: str, limit: int, offset: int, can_resume: bool = False):
        # 活跃记录不受历史分页限制。记忆后处理保留独立种类，不能当成 Job 控制。
        cte = """WITH records AS (
          SELECT 'job' kind, j.job_id id, j.chapter_id, j.status, j.created_at, j.updated_at
          FROM jobs j WHERE j.project_id=?
          UNION ALL
          SELECT 'postcommit', p.task_id, p.chapter_id, p.status, p.created_at, p.updated_at
          FROM postcommit_tasks p JOIN chapters c USING(chapter_id)
          WHERE c.project_id=? AND p.task_type='memory_patch'
          UNION ALL
          SELECT 'delegation', w.step_id, json_extract(w.arguments_json,'$.delegation.chapter_id'),
            w.status, w.created_at, w.created_at
          FROM workspace_agent_steps w JOIN chat_sessions s USING(session_id)
          WHERE s.project_id=? AND json_extract(w.arguments_json,'$.delegation.task_key') IS NOT NULL
            AND coalesce(json_extract(w.result_json,'$.data.job.job_id'),
                         json_extract(w.result_json,'$.data.job_id'),
                         json_extract(w.result_json,'$.data.task_id')) IS NULL
        ) """
        active_sql = "status IN ('pending','running','paused','awaiting_user','approved')"
        scope = (project_id, project_id, project_id)
        total = self.db.query_one(cte + f"SELECT count(*) n FROM records WHERE NOT ({active_sql})", scope)["n"]
        rows = self.db.query_all(cte + f"""SELECT * FROM records WHERE {active_sql}
          UNION ALL SELECT * FROM (SELECT * FROM records WHERE NOT ({active_sql})
          ORDER BY created_at DESC, kind, id LIMIT ? OFFSET ?)
          ORDER BY created_at DESC, kind, id""", (*scope, limit, offset))
        if not rows:
            return {"items": [], "plans": {}, "history_total": total, "limit": limit, "offset": offset}
        ids = [row["id"] for row in rows]
        marks = ",".join("?" for _ in ids)
        # 只投影当前页关联的元信息，不把整段工具响应、附件或凭据送到前端。
        delegations = self.db.query_all(f"""SELECT w.*, s.title session_title FROM workspace_agent_steps w
          JOIN chat_sessions s USING(session_id) WHERE s.project_id=? AND
          (coalesce(json_extract(w.result_json,'$.data.job.job_id'), json_extract(w.result_json,'$.data.job_id'),
                    json_extract(w.result_json,'$.data.task_id')) IN ({marks}) OR w.step_id IN ({marks}))
          AND json_extract(w.arguments_json,'$.delegation.task_key') IS NOT NULL ORDER BY w.rowid""",
          (project_id, *ids, *ids))
        links = {}
        for row in delegations:
            args = _object(row["arguments_json"])
            data = _object(row["result_json"]).get("data") or {}
            target = (data.get("job") or {}).get("job_id") or data.get("job_id") or data.get("task_id") or row["step_id"]
            links[target] = {"session_id": row["session_id"], "session_title": row["session_title"] or "未命名会话",
                "turn_id": row["turn_id"], "step_id": row["step_id"],
                "agent_id": args["delegation"].get("agent_id"),
                "instruction": args["delegation"].get("instruction", ""),
                "chapter_id": args["delegation"].get("chapter_id"),
                "blueprint_job_id": (args.get("delegation_parameters") or {}).get("blueprint_job_id")}
        jobs = {r["job_id"]: dict(r) for r in self.db.query_all(f"SELECT j.*, c.title chapter_title, c.chapter_number FROM jobs j LEFT JOIN chapters c USING(chapter_id) WHERE j.project_id=? AND j.job_id IN ({marks})", (project_id, *ids))}
        chapter_ids = list({row["chapter_id"] for row in rows})
        chapter_marks = ",".join("?" for _ in chapter_ids)
        chapters = {r["chapter_id"]: dict(r) for r in self.db.query_all(f"SELECT chapter_id,title,chapter_number FROM chapters WHERE project_id=? AND chapter_id IN ({chapter_marks})", (project_id, *chapter_ids))}
        source_ids = [link["blueprint_job_id"] for link in links.values() if link["blueprint_job_id"]]
        source_jobs = {}
        if source_ids:
            source_marks = ",".join("?" for _ in source_ids)
            source_jobs = {r["job_id"]: r["chapter_id"] for r in self.db.query_all(f"SELECT job_id,chapter_id FROM jobs WHERE project_id=? AND job_id IN ({source_marks})", (project_id, *source_ids))}
        for link in links.values():
            if link["blueprint_job_id"] not in source_jobs or source_jobs[link["blueprint_job_id"]] != link["chapter_id"]:
                link["blueprint_job_id"] = None
        audit = {r["job_id"]: r["n"] for r in self.db.query_all(f"SELECT job_id,count(*) n FROM agent_runs WHERE job_id IN ({marks}) GROUP BY job_id", ids)}
        recoverable = {r["job_id"] for r in self.db.query_all(f"SELECT DISTINCT job_id FROM workflow_checkpoints WHERE job_id IN ({marks})", ids)}
        items = []
        for row in rows:
            item = dict(row)
            chapter = chapters.get(row["chapter_id"], {})
            link = links.get(row["id"])
            # 错误或过期元数据不能跨章节拼接关系。
            if link and link["chapter_id"] != row["chapter_id"]:
                link = None
            item.update(chapter_title=chapter.get("title"), chapter_number=chapter.get("chapter_number"),
                        delegation=link, job=None, actions=[], audit_count=None)
            if row["kind"] == "job":
                item["job"] = JobView.model_validate(jobs[row["id"]]).model_dump(mode="json")
                item["audit_count"] = audit.get(row["id"], 0)
                if row["status"] in ACTIVE:
                    item["actions"].append("cancel")
                if row["status"] == "running":
                    item["actions"].append("pause")
                # 无检查点的历史暂停任务不能给出虚假的恢复入口。
                if row["status"] == "paused" and can_resume and row["id"] in recoverable:
                    item["actions"].append("resume")
            items.append(item)
        items.sort(key=lambda item: item["status"] not in ACTIVE)
        session_ids = list({x["delegation"]["session_id"] for x in items if x["delegation"]})
        plans = {}
        if session_ids:
            placeholders = ",".join("?" for _ in session_ids)
            for row in self.db.query_all(f"""SELECT session_id, arguments_json FROM workspace_agent_steps
              WHERE rowid IN (SELECT max(rowid) FROM workspace_agent_steps WHERE session_id IN ({placeholders})
              AND operation='PLAN workspace' AND status='succeeded' GROUP BY session_id)""", session_ids):
                plan = _object(row["arguments_json"])
                plans[row["session_id"]] = {"steps": plan.get("steps", []), "explanation": plan.get("explanation", "")}
        return {"items": items, "plans": plans, "history_total": total, "limit": limit, "offset": offset}
