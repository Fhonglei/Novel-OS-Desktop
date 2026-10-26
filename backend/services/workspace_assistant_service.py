"""生产助手任务：逐轮检查点、原审批等待及共用执行器的后台运行。"""

from __future__ import annotations

import json
import logging
import time
from uuid import uuid4

from langgraph.types import Command

from agents.envelope import AgentRunStatus
from models.resolver import ModelResolutionError
from providers.base import ProviderError, TokenUsage, redact_error_detail
from workflows.checkpointer import NovelOSCheckpointer
from database.state_manager import StateManager
from database.workspace_assistant_store import WorkspaceAssistantStore, digest
from services.chat_agent_factory import ChatAgentFactory
from services.chat_service import ChatService
from services.job_execution import JobCancellationRequested, JobPauseRequested
from services.workspace_agent import WorkspaceAgentGateway, WorkspaceAgentStore
from services.workspace_budget import task_usage, check_budget, bound_request
from workflows.workspace_assistant import build_workspace_assistant_graph

logger = logging.getLogger(__name__)
SEGMENT_MODEL_CALL_LIMIT = 30


class AssistantPaused(RuntimeError):
    """保留检查点等待作者处理，不把中断误报成任务完成。"""


class WorkspaceAssistantService:
    def __init__(self, app, *, loop, token: str):
        self.app, self.loop, self.token = app, loop, token
        self.db = app.state.db
        self.executor = app.state.job_executor
        self.store = WorkspaceAssistantStore(self.db, app.state.job_store)
        self.epoch = uuid4().hex
        self.store.recover(epoch=self.epoch)
        self.db.execute("UPDATE workspace_assistant_child_calls SET state='unknown',cost_unknown=1 WHERE state='running'")
        self.executor.workspace_assistant = self
        self.app.state.job_event_bus.add_observer(self.on_job_event)

    def on_job_event(self, event):
        if event.event_type.value not in {"completed", "failed", "cancelled", "status_changed"}:
            return
        def wake():
            if self.executor._closing or self.db is not self.app.state.db or self.db.maintenance:
                return
            rows = self.db.query_all("""SELECT d.task_id AS job_id FROM workspace_assistant_dependencies d
                JOIN jobs j ON j.job_id=d.task_id WHERE j.status='awaiting_user' AND d.child_job_id=?""", (event.job_id,))
            for row in rows:
                self.on_idle(row["job_id"])
        if not self.loop.is_closed():
            self.loop.call_soon_threadsafe(wake)

    def owns(self, task_id: str) -> bool:
        return self.db.query_one("SELECT 1 FROM workspace_assistant_tasks WHERE job_id=?", (task_id,)) is not None

    def view(self, task: dict) -> dict:
        # 不把完整提示词、检查点资料和配置送到状态轮询接口。
        reason = {"cancel_requested": "已请求停止，正在等待当前调用结束；不会派发后续动作。",
                  "pause_requested": "已请求暂停，当前调用结束后保存进度。",
                  "restart_recovery": "应用已重启，请核对后继续原任务。",
                  "child_review": "等待专业子任务完成或作者处理草稿，随后继续原任务。"}.get(task["waiting_reason"], task["waiting_reason"])
        children = [dict(row) for row in self.db.query_all("""SELECT j.job_id,j.status,j.chapter_id,j.progress_note
            FROM workspace_assistant_dependencies d JOIN jobs j ON j.job_id=d.child_job_id
            WHERE d.task_id=? ORDER BY d.rowid""", (task["job_id"],))]
        waiting = {}
        if task["job"]["status"] == "awaiting_user":
            receipt = self.db.query_one("""SELECT result_json FROM workspace_assistant_actions
                WHERE task_id=? AND state='awaiting_approval' ORDER BY rowid DESC LIMIT 1""", (task["job_id"],))
            waiting = json.loads(receipt["result_json"] or "{}").get("waiting", {}) if receipt else {}
        configuration = task["configuration"]
        proposed = configuration.get("pending")
        change = None
        if proposed:
            labels = {"model_config_id": "模型绑定", "model_id": "模型", "model": "模型参数",
                      "prompt_version": "提示词版本", "customization": "助手指令", "catalog": "操作目录", "input_schemas": "参数契约"}
            change = {"hash": digest(proposed["fingerprint"]),
                      "previous_model": configuration["fingerprint"].get("model_id"),
                      "current_model": proposed["fingerprint"].get("model_id"),
                      "changes": [labels.get(key, key) for key, value in proposed["fingerprint"].items()
                                  if value != configuration["fingerprint"].get(key)]}
        return {"task_id": task["job_id"], "session_id": task["session_id"], "revision": task["revision"],
                "status": task["job"]["status"], "message": reason or task["job"]["progress_note"],
                "usage": task_usage(self.db, task["job_id"], task["usage"]), "budget": task["budget"], "final_message_id": task["final_message_id"],
                "original_request": task["request"]["content"], "children": children,
                "waiting_kind": waiting.get("kind"), "pending_question": waiting.get("question"),
                "pending_options": waiting.get("options", []),
                "configuration_change": change,
                "control_pending": task["waiting_reason"] in {"pause_requested", "cancel_requested"}}

    def submit(self, task_id: str, *, adopt_configuration_hash: str | None = None) -> dict:
        # 与全库恢复共用锁；恢复先检查活跃 Future，不能让旧执行者接着写新库。
        with self.app.state.restore_lock:
            if self.db is not self.app.state.db or self.db.maintenance:
                raise ValueError("数据库正在恢复，请稍后重新打开任务。")
            task = self.store.get(task_id)
            if adopt_configuration_hash:
                configuration = task["configuration"]
                if digest(configuration.get("fingerprint")) != adopt_configuration_hash:
                    proposed = configuration.get("pending")
                    if not proposed or digest(proposed["fingerprint"]) != adopt_configuration_hash:
                        raise ValueError("待采用的配置已变化，请刷新任务后核对。")
                    if task["job"]["status"] != "paused":
                        raise ValueError("请等待当前调用结束并暂停后，再采用新配置。")
                    with self.db.transaction():
                        # 仅作者点选的精确配置可替换；预算、动作凭据和子任务均保留。
                        adopted = {**proposed, "history": [*configuration.get("history", []),
                            {"fingerprint": configuration["fingerprint"], "adopted_at": self.db.query_scalar("SELECT datetime('now')")}],
                            "reinspect": proposed["fingerprint"].get("input_schemas") != configuration["fingerprint"].get("input_schemas")}
                        self.db.execute("UPDATE workspace_assistant_tasks SET configuration_json=? WHERE job_id=?", (json.dumps(adopted, ensure_ascii=False), task_id))
            if task["job"]["status"] in {"running", "completed", "cancelled", "failed"}:
                return self.view(task)
            self.executor.submit_assistant(task_id, claim=lambda: self.store.claim(task_id, epoch=self.epoch),
                                           run=lambda lease: self.run(task_id, lease))
        return self.view(self.store.get(task_id))

    def pause(self, task_id: str) -> dict:
        with self.db.transaction():
            task = self.store.get(task_id)
            if task["job"]["status"] == "running" and task["waiting_reason"] != "cancel_requested":
                self.db.execute("UPDATE workspace_assistant_tasks SET waiting_reason='pause_requested' WHERE job_id=?", (task_id,))
                self.executor.pause(task_id)
            elif task["job"]["status"] == "awaiting_user":
                self.app.state.job_store.transition(task_id, "paused", progress_note="作者暂停了后续调度，已启动子任务保留。")
                self.db.execute("UPDATE workspace_assistant_tasks SET waiting_reason='作者已暂停任务' WHERE job_id=?", (task_id,))
        return self.view(self.store.get(task_id))

    def cancel(self, task_id: str, *, include_children: bool) -> dict:
        # 与派发保持相同锁顺序；停止请求先持久化，重启也不能复活它。
        with self.app.state.restore_lock, self.executor._future_lock, self.db.transaction():
            task = self.store.get(task_id)
            if task["job"]["status"] not in {"completed", "cancelled", "failed"}:
                self.db.execute("UPDATE workspace_assistant_tasks SET waiting_reason='cancel_requested' WHERE job_id=?", (task_id,))
                self.executor.request_cancel(task_id, reason="作者停止助手任务")
                current = self.executor._futures.get(task_id)
                if current is None or current.done():
                    self.app.state.job_store.cancel(task_id, reason="助手任务已停止，已提交结果保留。")
                    self.db.execute("UPDATE workspace_assistant_tasks SET lease_token=NULL,waiting_reason='任务已停止' WHERE job_id=?", (task_id,))
                self.db.execute("""UPDATE workspace_agent_steps SET status='cancelled' WHERE turn_id=?
                    AND status IN ('pending','approved','waiting_interface','waiting_proposal')
                    AND step_id NOT IN (SELECT step_id FROM workspace_assistant_command_claims)""", (task_id,))
                for row in self.db.query_all("""SELECT a.request_id FROM chat_action_requests a
                    JOIN chat_action_cards c ON c.card_id=a.card_id JOIN chat_messages m ON m.message_id=c.message_id
                    WHERE m.job_id=? AND a.status IN ('pending','confirmed')""", (task_id,)):
                    StateManager(self.db).reject_action_request(row["request_id"], reason="作者停止了原助手任务")
                for row in self.db.query_all("SELECT result_json FROM workspace_assistant_actions WHERE task_id=? AND state='awaiting_approval'", (task_id,)):
                    for request_id in json.loads(row["result_json"] or "{}").get("waiting", {}).get("request_ids", []):
                        if self.db.query_scalar("SELECT status FROM chat_action_requests WHERE request_id=?", (request_id,)) in {"pending", "confirmed"}:
                            StateManager(self.db).reject_action_request(request_id, reason="作者停止了原助手任务")
            if include_children:
                for row in self.db.query_all("""SELECT j.job_id,j.status FROM workspace_assistant_dependencies d
                    JOIN jobs j ON j.job_id=d.child_job_id WHERE d.task_id=?""", (task_id,)):
                    if row["status"] not in {"completed", "cancelled", "failed"}:
                        self.executor.request_cancel(row["job_id"], reason="作者停止了该助手任务及其子任务")
                        self.app.state.job_store.cancel(row["job_id"], reason="已请求停止；在途调用结束后不再执行后续节点。")
        return self.view(self.store.get(task_id))

    def wake_session(self, session_id: str) -> None:
        before = None
        while True:
            tasks = self.store.list(session_id, status="awaiting_user", before=before)
            for task in tasks:
                self.submit(task["job_id"])
            if len(tasks) < 30:
                break
            before = tasks[-1]["cursor"]

    def on_idle(self, task_id: str) -> None:
        """关闭确认与 interrupt 落盘之间的竞争窗口；仅事实已变化时唤醒。"""
        if self.executor._closing or self.db is not self.app.state.db or self.db.maintenance:
            return
        task = self.store.get(task_id)
        checkpoint = NovelOSCheckpointer(self.db, job_id=task_id).get_tuple({"configurable": {"thread_id": task["job"]["thread_id"]}})
        values = checkpoint.checkpoint.get("channel_values", {}) if checkpoint else {}
        waiting = values.get("waiting") or {}
        ready = task["job"]["status"] == "paused" and values.get("revision", task["revision"]) < task["revision"]
        if task["job"]["status"] == "awaiting_user":
            if task["waiting_reason"] == "child_review":
                ready = not self.db.query_one("""SELECT 1 FROM workspace_assistant_dependencies d JOIN jobs j ON j.job_id=d.child_job_id
                    WHERE d.task_id=? AND j.status IN ('pending','running','awaiting_user')""", (task_id,))
            if waiting.get("kind") == "dependency":
                ready = self.db.query_scalar("SELECT status FROM jobs WHERE job_id=?", (waiting["job_id"],)) in {"completed", "failed", "cancelled", "paused", "awaiting_user"}
            elif waiting.get("kind") == "interface":
                ready = self.db.query_scalar("SELECT status FROM workspace_agent_steps WHERE step_id=?", (waiting["step_id"],)) == "succeeded"
            elif waiting.get("kind") == "operation":
                ready = self.db.query_scalar("SELECT status FROM workspace_agent_steps WHERE step_id=?", (waiting["step_id"],)) in {"approved", "rejected", "cancelled"}
            elif waiting.get("kind") == "proposal":
                ready = all(self.db.query_scalar("SELECT status FROM chat_action_requests WHERE request_id=?", (key,)) in {"executed", "rejected"} for key in waiting["request_ids"])
            elif waiting.get("kind") == "business_proposal":
                ready = self.db.query_scalar("SELECT status FROM workspace_agent_steps WHERE step_id=?", (waiting["step_id"],)) in {"succeeded", "rejected", "cancelled"}
            if values.get("revision", task["revision"]) < task["revision"]:
                ready = True
        if ready:
            self.submit(task_id)

    def run(self, task_id: str, lease: str) -> None:
        try:
            self._run(task_id, lease)
        except Exception:
            # 装配也可能失败；Future 中的异常不能让任务永久显示 running。
            logger.exception("助手任务 %s 装配或收尾失败", task_id)
            self._release_if_owned(task_id, lease, "paused", "后台助手初始化失败，请检查运行日志后继续。")

    def _run(self, task_id: str, lease: str) -> None:
        started = time.monotonic()
        segment_model_calls = 0
        task = self.store.get(task_id)
        revision = task["revision"]
        cancellation = self.app.state.cancellation_registry

        def boundary(state=None):
            cancellation.check(task_id)
            current = self.store.require_lease(task_id, lease)
            if current["waiting_reason"] == "cancel_requested":
                raise JobCancellationRequested("作者已停止原助手任务。")
            if current["waiting_reason"] == "pause_requested":
                raise JobPauseRequested("作者已暂停任务，已启动的子任务保留。")
            if current["revision"] != revision:
                raise AssistantPaused("已收到追加要求；当前步骤已保存，请继续以按新要求重新安排。")
            if current["schema_version"] != 1:
                raise AssistantPaused("任务检查点版本不兼容，请保留记录并新建任务。")

        gateway = WorkspaceAgentGateway(app=self.app, token=self.token, loop=self.loop,
            store=WorkspaceAgentStore(self.db), session_id=task["session_id"], turn_id=task_id,
            project_id=task["job"]["project_id"], cancelled=lambda: cancellation.is_cancelled(task_id),
            allow_execute=True, durable=True, boundary=boundary)
        factory = getattr(self.app.state, "chat_agent_factory", None) or ChatAgentFactory(self.db, self.app.state.secret_store)
        chat = ChatService(self.db, StateManager(self.db), agent_factory=factory)
        try:
            boundary()
            request = task["request"]
            agent, packet, prompt = chat.prepare_tool_turn(session_id=task["session_id"],
                project_id=task["job"]["project_id"], user_input=request["content"], tags=request.get("tags"),
                chapter_id=request.get("chapter_id"), selection_text=request.get("selection_text"),
                span=(request["span_start"], request["span_end"]) if request.get("span_start") is not None else None,
                workspace_gateway=gateway)
            fingerprint = {"model_config_id": agent.model_config_id, "model_id": agent.model_id,
                           "prompt_version": agent.prompt_version, "catalog": digest(gateway.catalog.inventory()),
                           "input_schemas": digest({"paths": gateway.spec["paths"], "schemas": gateway.spec.get("components", {}).get("schemas", {})})}
            if isinstance(factory, ChatAgentFactory):
                # 解析元数据不会解密密钥；同时检测同一个配置 ID 的参数被修改。
                resolved = factory._resolver.resolve("conversation_responder")
                fingerprint["model"] = digest(resolved.model_dump(mode="json"))
                from agent_customizations import render_customization
                fingerprint["customization"] = digest(render_customization("conversation_responder", {}))
            configuration = task["configuration"]
            if configuration and configuration.get("fingerprint") != fingerprint:
                self.store.save_configuration(task_id, lease, {**configuration,
                    "pending": {"fingerprint": fingerprint, "prompt": prompt, "packet_id": packet.packet_id}})
                raise AssistantPaused("模型、提示词或操作目录已变化，已暂停；核对变更后可采用新配置继续原任务。")
            if not configuration:
                configuration = {"fingerprint": fingerprint, "prompt": prompt, "packet_id": packet.packet_id}
                self.store.save_configuration(task_id, lease, configuration)
            prompt = configuration["prompt"]
            for dependency in self.db.query_all("SELECT * FROM workspace_assistant_dependencies WHERE task_id=? AND task_revision=?", (task_id, revision)):
                boundary()
                self.executor.ensure_assistant_child(dict(dependency))
            from providers.retrying import RetryingProvider
            if isinstance(agent._provider, RetryingProvider):
                agent._provider.limit_attempts(1)
            tool_executor = chat._tool_executor(gateway)
            # 工具契约读取也是持久化事实；恢复时不能把已读契约当作从未读过。
            for row in self.db.query_all("SELECT arguments_json FROM workspace_assistant_actions WHERE task_id=? AND operation_key='discover_operations' AND state='succeeded'", (task_id,)):
                args = json.loads(row["arguments_json"])
                if args.get("operation") and not configuration.get("reinspect"):
                    gateway.inspected.add(gateway.catalog.resolve(args["operation"]).route)

            def decide(state):
                nonlocal segment_model_calls
                boundary()
                action_id = f"decision-{state.get('rounds', 0)}-revision-{revision}"
                args = {"messages_hash": digest(state["messages"])}
                receipt = self.store.prepare_action(task_id, lease, action_id=action_id, operation_key="$model", arguments=args, revision=revision)
                if receipt["state"] == "succeeded":
                    return json.loads(receipt["result_json"])
                if receipt["state"] == "unknown":
                    raise AssistantPaused("上次模型调用的结果仍未知，原用量预留与进度已保留，不能重复发送。请先核对上游记录；如仍需调用，请新建任务并说明已完成部分。")
                if segment_model_calls >= SEGMENT_MODEL_CALL_LIMIT:
                    raise AssistantPaused(f"本次执行片段已完成 {SEGMENT_MODEL_CALL_LIMIT} 轮模型决策，检查点已保存。可以继续原任务处理余下步骤，累计预算不会重置。")
                current = self.store.get(task_id)
                usage, budget = current["usage"], current["budget"]
                from services.workspace_context import compact_messages
                from schemas.chat_tools import all_tool_schemas
                records = [dict(row) for row in self.db.query_all("SELECT logical_action_id,operation_key,state FROM workspace_assistant_actions WHERE task_id=? ORDER BY rowid", (task_id,))]
                try:
                    context_chars = 80000
                    if isinstance(factory, ChatAgentFactory) and resolved.resolved_model.context_window:
                        context_chars = min(context_chars, int(resolved.resolved_model.context_window) - len(prompt)
                            - len(json.dumps(all_tool_schemas(), ensure_ascii=False)) - budget["max_output_tokens"])
                    if context_chars < 1000:
                        raise ValueError("模型上下文上限不足以容纳任务提示词和工具契约，请核对模型配置。")
                    model_messages = compact_messages(state["messages"], records=records, contract=current["contract"], max_chars=context_chars)
                except ValueError as exc:
                    raise AssistantPaused(str(exc)) from exc
                from providers.base import CompletionRequest
                model_request = CompletionRequest(model_name=agent.model_id.split("/", 1)[-1], system_prompt=prompt,
                    messages=model_messages, tools=all_tool_schemas(), max_output_tokens=agent._output_tokens())
                previous_cost_unknown = usage.get("cost_unknown", False)
                # 输入、工具 Schema 与输出都先预留；进程退出或 usage 缺失不会释放额度。
                with self.db.transaction():
                    combined = task_usage(self.db, task_id, usage)
                    check_budget(combined, budget, elapsed=time.monotonic() - started, cost_limit=agent.max_cost)
                    reserved, bounded = bound_request(model_request, combined, budget,
                        price_in=agent._price_in, price_out=agent._price_out, cost_limit=agent.max_cost)
                    usage = {**usage, "calls": usage.get("calls", 0) + 1,
                        "unknown_token_reservation": usage.get("unknown_token_reservation", 0) + reserved,
                        "unknown_calls": usage.get("unknown_calls", 0) + 1, "cost_unknown": True}
                    self.store.save_usage(task_id, lease, usage)
                    self.store.save_action(task_id, lease, action_id, {"message": "模型调用在途，用量待核对", "reserved_tokens": reserved}, state="unknown")
                segment_model_calls += 1
                agent._model_max_output = bounded.max_output_tokens
                call_started = time.monotonic()
                try:
                    result = agent.call_round(system_prompt=prompt, messages=model_messages)
                except Exception as exc:
                    category = exc.error_type.value if isinstance(exc, ProviderError) else "unknown"
                    detail = redact_error_detail(str(exc)) if isinstance(exc, ProviderError) else "模型调用异常，未取得有效响应。"
                    labels = {"timeout": "请求超时", "rate_limited": "触发限流", "auth_failed": "鉴权失败",
                              "not_found": "请求地址或模型不可用", "invalid_request": "请求参数不符合要求",
                              "network": "网络连接失败", "upstream_unavailable": "上游暂时不可用"}
                    measured = exc.usage if isinstance(exc, ProviderError) else None
                    known = measured is not None and measured.input_tokens + measured.output_tokens > 0
                    accounting = "本次实际 Token 用量已记录，费用按已配置单价结算；缺少单价时费用未知。" if known else "本次用量与费用未知。"
                    message = f"模型调用失败：{labels.get(category, '未取得有效响应')}。{accounting}进度已保存；请先核对上游调用记录。"
                    with self.db.transaction():
                        if known:
                            usage = {**usage, "tokens": usage.get("tokens", 0) + measured.input_tokens + measured.output_tokens,
                                "unknown_token_reservation": usage["unknown_token_reservation"] - reserved,
                                "unknown_calls": usage["unknown_calls"] - 1,
                                "cost": usage.get("cost", 0) + agent.cost_of(measured),
                                "cost_unknown": previous_cost_unknown or agent._price_in is None or agent._price_out is None}
                            self.store.save_usage(task_id, lease, usage)
                        self.store.save_action(task_id, lease, action_id, {"message": message, "reserved_tokens": reserved,
                            "error": {"category": category, "details": detail,
                                      "status_code": exc.status_code if isinstance(exc, ProviderError) else None}}, state="unknown")
                        factory.record(agent.envelope_for(usage=measured if known else TokenUsage(), latency_ms=int((time.monotonic() - call_started) * 1000),
                            status=AgentRunStatus.MODEL_ERROR, error_type="provider_" + category,
                            error_detail=detail + ("；实际用量已记录，失败结果未交付。" if known else "；本次用量与费用未知，审计数值 0 仅为占位，已保留任务预算预留。"), job_id=task_id))
                    boundary()
                    raise AssistantPaused(message) from exc
                known = result.usage.input_tokens + result.usage.output_tokens > 0
                usage = {**usage, "tokens": usage.get("tokens", 0) + result.usage.input_tokens + result.usage.output_tokens,
                         "unknown_token_reservation": usage["unknown_token_reservation"] - (reserved if known else 0),
                         "unknown_calls": usage["unknown_calls"] - int(known),
                         "cost": usage.get("cost", 0) + agent.cost_of(result.usage),
                         "cost_unknown": previous_cost_unknown or agent._price_in is None or agent._price_out is None or not known}
                value = {"text": result.text, "tool_calls": [{"call_id": c.call_id, "tool_name": c.tool_name, "arguments": c.arguments} for c in result.tool_calls]}
                if result.reasoning_content is not None:
                    value['reasoning_content'] = result.reasoning_content
                with self.db.transaction():
                    self.store.save_usage(task_id, lease, usage)
                    factory.record(agent.envelope_for(usage=result.usage, latency_ms=result.latency_ms, round_result=result, job_id=task_id))
                    self.store.save_action(task_id, lease, action_id, value)
                return value

            def execute(call, action_id):
                boundary()
                try:
                    arguments = json.loads(call["arguments"])
                except (ValueError, TypeError):
                    arguments = {"invalid_arguments": call["arguments"]}
                failures = self.db.query_scalar("""SELECT COUNT(*) FROM workspace_assistant_actions
                    WHERE task_id=? AND operation_key=? AND arguments_hash=? AND state='failed' AND logical_action_id!=?""",
                    (task_id, call["tool_name"], digest(arguments), action_id))
                if failures >= 3:
                    raise AssistantPaused("同一操作和参数已连续失败，暂无新证据；已保存进度，请补充要求或核对错误。")
                receipt = self.store.prepare_action(task_id, lease, action_id=action_id, operation_key=call["tool_name"], arguments=arguments, revision=revision)
                if receipt["state"] in {"succeeded", "failed", "rejected", "awaiting_approval"}:
                    return json.loads(receipt["result_json"])
                gateway.action_id = action_id
                local = call["tool_name"] in {"propose_settings", "ask_user", "update_plan", "open_workspace_view", "set_workspace_preferences"}

                def perform():
                    result = tool_executor.execute(project_id=task["job"]["project_id"], **call).model_dump(mode="json")
                    waiting = (result.get("data") or {}).get("waiting")
                    if result.get("cards"):
                        for card in result["cards"]:
                            card.setdefault("payload", {}).update(source_message_id=task["message_id"], source_text=request["content"], task_revision=revision)
                        message_id = StateManager(self.db).append_chat_message(session_id=task["session_id"], role="assistant",
                            content=result["message"], cards=result["cards"], job_id=task_id)
                        waiting = {"kind": "proposal", "request_ids": [c["request_id"] for c in result["cards"]], "message_id": message_id}
                    elif result["outcome"] == "awaiting_answer":
                        StateManager(self.db).append_chat_message(session_id=task["session_id"], role="assistant", content=result["message"], job_id=task_id)
                        waiting = {"kind": "answer", "question": result["pending_question"], "options": result.get("pending_options", [])}
                    if waiting:
                        result["waiting"] = {**waiting, "action_id": action_id}
                    return self.store.save_action(task_id, lease, action_id, result,
                        state="awaiting_approval" if waiting else "failed" if result["outcome"] == "failed" else "succeeded")

                if local:
                    with self.db.transaction():
                        boundary()
                        return perform()
                # HTTP/文件请求不得持有 SQLite 锁，网关的持久化步骤负责未知结果核对。
                return perform()

            def resolve_wait(waiting):
                boundary()
                if waiting["kind"] == "dependency":
                    job = self.app.state.job_store.get_required(waiting["job_id"])
                    if job["status"] in {"pending", "running"}:
                        return None
                    value = {"job": job, "message": "子任务状态已变化；请再次 inspect_delegation 读取实际产物，人审仍由作者完成。"}
                elif waiting["kind"] == "interface":
                    row = self.db.query_one("SELECT status,result_json FROM workspace_agent_steps WHERE step_id=?", (waiting["step_id"],))
                    if row and row["status"] == "waiting_interface":
                        return None
                    value = json.loads(row["result_json"] or "{}") if row else {"outcome": "failed", "message": "界面命令已失效"}
                elif waiting["kind"] == "business_proposal":
                    row = self.db.query_one("SELECT status,result_json FROM workspace_agent_steps WHERE step_id=?", (waiting["step_id"],))
                    if row and row["status"] == "waiting_proposal":
                        return None
                    value = json.loads(row["result_json"] or "{}") if row else {"outcome": "failed", "message": "提案记录已缺失"}
                    value.pop("waiting", None)
                elif waiting["kind"] == "operation":
                    status = gateway.store.status(waiting["step_id"])
                    if status == "pending":
                        return None
                    if status == "approved":
                        self.store.save_action(task_id, lease, waiting["action_id"], {}, state="approved")
                        return {"retry_original": True}
                    value = {"outcome": "rejected", "message": "作者拒绝了操作，请保留已有成果，不得换接口绕过。"}
                elif waiting["kind"] == "proposal":
                    results = []
                    for request_id in waiting["request_ids"]:
                        row = self.db.query_one("SELECT status,result_ref FROM chat_action_requests WHERE request_id=?", (request_id,))
                        if row and row["status"] in {"pending", "confirmed"}:
                            return None
                        if row and row["status"] == "executed":
                            receipt = self.db.query_one("SELECT result_json FROM chat_action_receipts WHERE request_id=?", (request_id,))
                            if not receipt:
                                raise AssistantPaused("审批已执行，但缺少整批凭据，请在设定库核对后追加要求。")
                            result = json.loads(receipt["result_json"])
                            refs = result.get("result_refs") or [result.get("result_ref")]
                            if any(not self.db.query_one("SELECT 1 FROM bible_assets WHERE asset_id=? AND project_id=?", (ref, task["job"]["project_id"])) for ref in refs):
                                raise AssistantPaused("已执行提案的产物缺失，请核对设定库。")
                            results.append(result)
                        else:
                            results.append({"success": False, "message": "原提案已被作者拒绝，不得重新提交等价提案。"})
                    value = {"outcome": "ok", "results": results, "message": "原审批处理结果已核对；候选尚不是正式设定。"}
                else:
                    return None
                self.store.save_action(task_id, lease, waiting["action_id"], value)
                return value

            def verify(state):
                boundary()
                from services.workspace_task_contract import verify_contract, unresolved_failures, completion_evidence_missing
                current = self.store.get(task_id)
                checks = verify_contract(self.db, current["contract"], task["job"]["project_id"])
                for step in self.db.query_all("SELECT step_id,result_json FROM workspace_agent_steps WHERE turn_id=? AND status='started'", (task_id,)):
                    saved = json.loads(step["result_json"] or "{}")
                    job_id = (saved.get("data", {}).get("job") or {}).get("job_id") or saved.get("data", {}).get("job_id")
                    if job_id:
                        job = self.app.state.job_store.get_required(job_id)
                        if job["status"] == "completed":
                            checkpoint = NovelOSCheckpointer(self.db, job_id=job_id).get_tuple({"configurable": {"thread_id": job["thread_id"]}})
                            values = checkpoint.checkpoint.get("channel_values", {}) if checkpoint else {}
                            if any(values.get(key) for key in ("chapter_blueprint", "draft_candidates", "draft_content", "findings", "chapter_summary", "review_reports")):
                                saved["verification"] = {"state": "verified", "message": "子任务已完成，检查点中存在实际产物。", "evidence": [{"job_id": job_id, "checkpoint_id": checkpoint.checkpoint["id"]}]}
                                gateway.store.update(step["step_id"], "succeeded", saved)
                steps = self.db.query_all("SELECT status,title FROM workspace_agent_steps WHERE turn_id=? AND status IN ('started','unverified','interrupted','pending','approved','running','deferred','waiting_interface','waiting_proposal')", (task_id,))
                incomplete = [row["title"] for row in steps]
                incomplete.extend(unresolved_failures(self.db, task_id, revision, gateway.catalog))
                incomplete.extend(item["item_id"] for item in checks if not item["passed"])
                if completion_evidence_missing(self.db, task_id, current["contract"], gateway.catalog):
                    incomplete.append("尚无目标产物或明确只读调查的完成证据；查询结果和模型文字不能代替业务执行")
                for row in self.db.query_all("SELECT result_json FROM workspace_assistant_actions WHERE task_id=? AND operation_key='propose_settings'", (task_id,)):
                    value = json.loads(row["result_json"] or "{}")
                    if any(item.get("failures") or item.get("success") is False for item in value.get("results", [])):
                        incomplete.append("部分候选提案失败或被拒绝")
                return {"state": "partial" if incomplete else "verified", "incomplete": incomplete, "checks": checks}

            graph = build_workspace_assistant_graph(checkpointer=NovelOSCheckpointer(self.db, job_id=task_id),
                decide=decide, execute=execute, resolve_wait=resolve_wait, verify=verify, boundary=boundary)
            config = {"configurable": {"thread_id": task["job"]["thread_id"]}, "recursion_limit": 1000}
            snapshot = graph.get_state(config)
            if snapshot.values and not snapshot.next and snapshot.values.get("verification", {}).get("state") == "partial":
                # 终验失败仍可继续调查和修正，不能永远重放 END 节点的旧结论。
                feedback = "上次独立验收未通过，请核对并修正未完成项：" + json.dumps(snapshot.values["verification"], ensure_ascii=False)
                graph.update_state(config, {"messages": [*snapshot.values["messages"], {"role": "user", "content": feedback}],
                    "next_step": "decide", "waiting": None}, as_node="tool")
                self.db.execute("UPDATE workspace_assistant_tasks SET final_message_id=NULL WHERE job_id=?", (task_id,))
                snapshot = graph.get_state(config)
            if snapshot.values and snapshot.values.get("revision", 1) != revision:
                messages = list(snapshot.values["messages"])
                for call in snapshot.values.get("calls", [])[snapshot.values.get("cursor", 0):]:
                    messages.append({"role": "tool", "tool_call_id": call["call_id"], "content": "任务要求已更新；该调用未继续执行。已提交结果请先查询核对。"})
                revisions = self.db.query_all("SELECT content FROM workspace_assistant_revisions WHERE task_id=? AND revision>? ORDER BY revision", (task_id, snapshot.values.get("revision", 1)))
                messages.append({"role": "user", "content": "追加要求：\n" + "\n".join(r["content"] for r in revisions)})
                graph.update_state(config, {"messages": messages, "revision": revision, "waiting": None, "calls": [], "cursor": 0, "next_step": "decide"}, as_node="tool")
                snapshot = graph.get_state(config)
            initial = {"schema_version": 1, "task_id": task_id, "revision": revision,
                       "messages": [{"role": "user", "content": request["content"]}], "rounds": 0}
            value = Command(resume=True) if snapshot.interrupts else None if snapshot.values else initial
            result = graph.invoke(value, config)
            snapshot = graph.get_state(config)
            if snapshot.interrupts:
                self.store.release(task_id, lease, status="awaiting_user", reason="等待原操作确认或补充要求，处理后继续本任务。")
            else:
                evidence = result.get("verification", {})
                complete = evidence.get("state") == "verified"
                content = result.get("response", "") if complete else "任务尚未全部验证完成：" + "、".join(evidence.get("incomplete", []))
                with self.db.transaction():
                    boundary()
                    current = self.store.get(task_id)
                    if not current["final_message_id"]:
                        message_id = StateManager(self.db).append_chat_message(session_id=task["session_id"], role="assistant",
                            content=content or "本轮处理结束，请核对执行记录。", job_id=task_id)
                        self.db.execute("UPDATE workspace_assistant_tasks SET final_message_id=? WHERE job_id=?", (message_id, task_id))
                    waiting_children = not complete and self.db.query_one("""SELECT 1 FROM workspace_assistant_dependencies d JOIN jobs j ON j.job_id=d.child_job_id
                        WHERE d.task_id=? AND j.status IN ('pending','running','awaiting_user')""", (task_id,))
                    self.store.release(task_id, lease, status="completed" if complete else "awaiting_user" if waiting_children else "paused",
                        reason="执行记录已核对" if complete else "child_review" if waiting_children else content)
        except JobCancellationRequested:
            self._release_if_owned(task_id, lease, "cancelled", "任务已停止，已提交操作保留。")
        except (AssistantPaused, JobPauseRequested) as exc:
            self._release_if_owned(task_id, lease, "paused", str(exc))
        except ModelResolutionError as exc:
            self._release_if_owned(task_id, lease, "paused", "模型配置不可用，任务进度已保留：" + exc.message)
        except Exception:
            logger.exception("助手任务 %s 中断", task_id)
            self._release_if_owned(task_id, lease, "paused", "执行中断，进度已保存；请检查配置与运行日志后继续。")
        finally:
            # 累计活跃时间不含人审等待，不随继续或重启归零。
            with self.db.transaction():
                current = self.store.get(task_id)
                usage = current["usage"]
                usage["active_seconds"] = usage.get("active_seconds", 0) + time.monotonic() - started
                self.db.execute("UPDATE workspace_assistant_tasks SET usage_json=? WHERE job_id=?", (json.dumps(usage), task_id))

    def _release_if_owned(self, task_id, lease, status, reason):
        if self.store.get(task_id)["lease_token"] == lease and self.store.get(task_id)["job"]["status"] == "running":
            self.store.release(task_id, lease, status=status, reason=reason)


def install_workspace_assistant(app, *, loop, token):
    service = WorkspaceAssistantService(app, loop=loop, token=token)
    app.state.workspace_assistant = service
    return service
