"""把已有 LangGraph 创作任务暴露为可按需调用的专业 Agent，不另建执行器。"""

from __future__ import annotations

import json


ROLES = {
    "plot_planner": ("剧情规划", "blueprint", "需要章节蓝图时调用；已有合格蓝图则复用。"),
    "prose_writer": ("正文写手", "generate", "需要完整正文时调用。传入已确认的蓝图来源与哈希可复用规划；沿用原有审稿与人审网关。"),
    "reviewer_editor": ("综合审稿", "review", "仅需检查已有正文时调用，不重新生成整章。"),
    "reviser": ("定向修订", "revise", "仅针对当前稿件的明确问题修订，必须提供真实 finding_ids，修订后沿用复核。"),
    "memory_extractor": ("设定与记忆整理", "extract-memory", "只对已定稿章节提取待确认记忆提案，不直接应用到正式设定。"),
}


def delegated_job_id(result):
    data = (result or {}).get("data") or {}
    return (data.get("job") or {}).get("job_id") or data.get("job_id")


class WorkspaceDelegation:
    def __init__(self, gateway):
        self.gateway = gateway

    def catalog(self):
        return {"agents": [{"agent_id": role, "name": item[0], "when": item[2],
                            "operation": f"POST /api/chapters/{{chapter_id}}/{item[1]}"}
                           for role, item in ROLES.items()],
                "guidance": "按需要选角色，不必每次全调用。启动返回任务 ID 后可继续处理独立任务，再用 inspect_delegation 等待并读取成果。"}

    def delegate(self, *, agent_id, chapter_id, instruction, parameters, task_key):
        g = self.gateway
        if not g.allow_execute or g.cancelled():
            raise ValueError("请在执行任务模式下委派；已停止的回合不能启动子任务。")
        chapter = g.store.db.query_one("SELECT project_id FROM chapters WHERE chapter_id=?", (chapter_id,))
        if not chapter or chapter["project_id"] != g.project_id:
            raise ValueError("只能委派当前作品的章节，请先查询真实章节 ID。")
        role = ROLES[agent_id]
        # 同一会话重试同一个逻辑任务时复用原记录，避免刷新或下一轮再次启动。
        previous = g.store.db.query_all(
            "SELECT * FROM workspace_agent_steps WHERE session_id=? AND json_extract(arguments_json,'$.delegation.task_key')=? ORDER BY rowid DESC LIMIT 1", (g.session_id, task_key))
        for row in previous:
            args = json.loads(row["arguments_json"])
            delegation = args.get("delegation", {})
            if delegation.get("task_key") == task_key:
                if delegation != {"agent_id": agent_id, "chapter_id": chapter_id, "instruction": instruction, "task_key": task_key} or args.get("delegation_parameters") != parameters:
                    raise ValueError("task_key 已用于另一项委派。新任务请使用新标识，重试原任务须保留原参数。")
                if g.durable and row["turn_id"] == g.turn_id and row["status"] in {"pending", "approved"}:
                    # 同一图节点从确认等待恢复，要继续原网关步骤，而不是返回一个空的复用结果。
                    break
                return {"reused": True, "step_id": row["step_id"], "launch_status": row["status"],
                        "result": json.loads(row["result_json"] or "null"),
                        "message": "此任务已登记，请核实执行记录和任务状态，不要重复启动。"}
        active = g.store.db.query_one(
            "SELECT job_id FROM jobs WHERE chapter_id=? AND project_id=? AND status IN ('pending','running','paused') LIMIT 1",
            (chapter_id, g.project_id))
        if active:
            raise ValueError(f"本章已有未结束任务 {active['job_id']}，请先查询、等待或停止它；独立章节可以分别委派。")
        operation = f"POST /api/chapters/{{chapter_id}}/{role[1]}"
        g.discover(operation=operation)
        body = dict(parameters)
        if "project_id" in body and body["project_id"] != g.project_id:
            raise ValueError("子任务不能覆盖当前作品范围。")
        if agent_id == "memory_extractor":
            if body:
                raise ValueError("记忆整理读取已提交正文，不接受覆盖参数。")
            body = None
        else:
            body["project_id"] = g.project_id
            if "instruction" in body:
                raise ValueError("请用 instruction 字段传递要求，不要在 parameters 中重复填写。")
            body["instruction"] = instruction
        return g.call(operation=operation, path={"chapter_id": chapter_id}, query={}, body=body,
                      reason=f"委派{role[0]}：{instruction[:220]}",
                      delegation={"agent_id": agent_id, "chapter_id": chapter_id,
                                  "instruction": instruction, "task_key": task_key},
                      delegation_parameters=parameters)

    def inspect(self, *, task_key, wait_seconds=0):
        g = self.gateway
        for step in g.store.delegations(g.session_id):
            if step["arguments"]["delegation"]["task_key"] != task_key:
                continue
            result = step.get("result") or {}
            job_id = delegated_job_id(result)
            if not job_id:
                return {"step": step, "message": "此委派没有后台任务 ID，请按实际响应判断是否执行成功。"}
            def read(suffix, wait=0):
                operation = "GET /api/jobs/{job_id}" + suffix
                g.discover(operation=operation)
                return g.call(operation=operation, path={"job_id": job_id}, query={}, body=None,
                              reason="核对子任务状态与成果", read_only=True, wait_seconds=wait)
            job = read("", wait_seconds)
            data = job.get("data", {})
            if g.durable and data.get("status") in {"pending", "running"}:
                return {"waiting": {"kind": "dependency", "job_id": job_id}, "message": "等待已登记的子任务，完成后继续原助手任务。"}
            response = {"task_key": task_key, "job": job,
                        "message": "只有 completed 表示任务执行结束；awaiting_user 需要作者处理，不能自行批准。正文与记忆仍按原有确认规则生效。"}
            if data.get("status") in {"completed", "awaiting_user", "paused", "failed"}:
                response["artifacts"] = read("/workflow-state")
                response["findings"] = read("/findings")
            return response
        raise ValueError("当前会话没有这个子任务，请先列出委派记录。")

    def plan(self, *, steps, explanation, goals=None, prohibitions=None, acceptance=None, completion_mode=None):
        g = self.gateway
        if not g.allow_execute or g.cancelled():
            raise ValueError("当前不能修改执行计划。")
        from services.workspace_task_contract import update_contract
        update_contract(g, goals=goals or [], prohibitions=prohibitions or [], acceptance=acceptance or [], completion_mode=completion_mode)
        data = {"steps": steps, "explanation": explanation}
        step_id = g.store.add(g.session_id, g.turn_id, "PLAN workspace", "更新任务计划", data, "running")
        g.store.update(step_id, "succeeded", {"data": data})
        return data
