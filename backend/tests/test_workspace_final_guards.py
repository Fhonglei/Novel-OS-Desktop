"""主助手请求前预算和任务收尾必须独立于模型的完成宣称。"""

import json

import pytest

from agents.tool_conversation import RoundResult
from providers.base import CompletionRequest, ToolCall
from services.job_execution import JobPauseRequested
from services.workspace_budget import bound_request
from tests.test_chat_router import client, db, project_id, token  # noqa: F401
from tests.test_workspace_assistant_runtime import create, install_agent, settled


def test_main_input_and_tools_are_budgeted_before_the_model_is_called(client, project_id):
    def forbidden(_):
        pytest.fail("输入与工具契约超过额度时不应调用模型")
    install_agent(client, [forbidden])
    session, task_id, _ = create(client, project_id, budget={"max_total_tokens": 100})
    task = settled(client, session, task_id)
    assert task["status"] == "paused" and "Token" in task["message"], task
    assert task["usage"]["calls"] == 0


def test_unknown_main_usage_holds_reservations_across_resume(client, project_id):
    calls = []
    def unknown(_):
        calls.append(True)
        return RoundResult(text="", tool_calls=[ToolCall(str(len(calls)), "read_project_info", "{}")])
    install_agent(client, [unknown] * 30)
    session, task_id, _ = create(client, project_id, budget={"max_calls": 30, "max_total_tokens": 70000})
    before = settled(client, session, task_id)
    assert before["status"] == "paused" and "Token" in before["message"], before
    assert 0 < len(calls) < 30
    assert before["usage"]["tokens"] == 0
    assert 0 < before["usage"]["unknown_token_reservation"] <= 70000
    assert before["usage"]["unknown_calls"] == len(calls)
    count = len(calls)
    client.post(f"/api/chat/sessions/{session}/tasks/{task_id}/resume").raise_for_status()
    after = settled(client, session, task_id)
    assert after["status"] == "paused" and len(calls) == count
    assert after["usage"]["unknown_token_reservation"] == before["usage"]["unknown_token_reservation"]


def test_known_main_usage_releases_reservation_and_retains_measured_tokens(client, project_id):
    install_agent(client, ["已核对作品信息。"])
    session, task_id, _ = create(client, project_id)
    task = settled(client, session, task_id)
    # 用量结算不以业务完成为前提；只有文字、没有候选产物时必须暂停。
    assert task["status"] == "paused", task
    assert task["usage"]["tokens"] == 15 and task["usage"]["unknown_token_reservation"] == 0
    assert task["usage"]["unknown_calls"] == 0 and not task["usage"]["cost_unknown"]


def test_request_bound_includes_schema_and_limits_output_by_price():
    budget = {"max_total_tokens": 20000, "max_output_tokens": 5000, "max_cost": .001}
    request = CompletionRequest(model_name="synthetic-budget", system_prompt="预算测试", messages=[], max_output_tokens=5000)
    _, bounded = bound_request(request, {}, budget, price_in=1, price_out=10)
    assert 0 < bounded.max_output_tokens < 100
    with pytest.raises(JobPauseRequested, match="Token"):
        bound_request(CompletionRequest(model_name="synthetic-budget", system_prompt=None, messages=[],
            max_output_tokens=10, response_schema={"description": "很长的结构化约束" * 1000}), {}, budget)
    with pytest.raises(JobPauseRequested, match="费用"):
        bound_request(request, {"cost": .000999}, budget, price_in=1, price_out=10)


@pytest.mark.parametrize("corrected", [False, True])
def test_missing_business_object_cannot_be_hidden_by_final_text_or_unrelated_reads(client, db, project_id, monkeypatch, corrected):
    import services.workspace_local_operations as local
    operation = "projects.create_volume"
    arguments = {"operation": operation, "path": {"project_id": project_id}, "body": {"title": "航海卷"}, "reason": "创建目标卷"}
    execute = local.execute_local_operation
    failed_once = False
    def missing_object(database, route, path, body):
        nonlocal failed_once
        if not failed_once and route == "POST /api/projects/{project_id}/volumes":
            failed_once = True
            return {"status_code": 201, "data": {"volume_id": "not-saved", "project_id": project_id, "title": "航海卷"}}
        return execute(database, route, path, body)
    monkeypatch.setattr(local, "execute_local_operation", missing_object)
    decisions = [[("discover_operations", {"operation": operation}), ("execute_operation", arguments)],
        [("read_project_info", {})]]
    if corrected:
        decisions.append([("execute_operation", arguments)])
    decisions.append("全部创建成功。")
    install_agent(client, decisions)
    session, task_id, _ = create(client, project_id, "创建航海卷，核对保存结果")
    result = settled(client, session, task_id)
    assert result["status"] == ("completed" if corrected else "paused"), result
    assert db.query_scalar("SELECT COUNT(*) FROM volumes WHERE project_id=?", (project_id,)) == int(corrected)
    if not corrected:
        assert "全部创建成功" not in client.get(f"/api/chat/sessions/{session}/messages").json()[-1]["content"]


@pytest.mark.parametrize("case", ["same_attachment", "duplicate_attachment", "different_attachment", "different_session", "missing_identity"])
def test_attachment_parameter_correction_only_resolves_the_original_source(client, db, project_id, case):
    session = client.post("/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}).json()["session_id"]
    attachments = []
    for name in ("第一份资料", "第二份资料"):
        response = client.post(f"/api/chat/sessions/{session}/attachments", files={"file": (name + ".txt", name.encode(), "text/plain")})
        response.raise_for_status()
        attachments.append(response.json()["attachment_id"])
    operation = "chat.read_workspace_attachment"
    invalid = {"operation": operation, "attachment_id": attachments[0], "reason": "读取原资料"}
    if case == "duplicate_attachment":
        invalid["path"] = {"session_id": session, "attachment_id": attachments[0]}
    if case == "different_session":
        invalid = {"operation": operation, "path": {"session_id": "other-session", "attachment_id": attachments[0]}, "reason": "会话参数错误"}
    elif case == "missing_identity":
        invalid.pop("attachment_id")
    target = attachments[1] if case == "different_attachment" else attachments[0]
    corrected = {"operation": operation, "path": {"session_id": session, "attachment_id": target}, "reason": "查证后按契约读取"}
    install_agent(client, [[("update_plan", {"steps": [{"title": "读取原资料", "status": "in_progress"}], "goals": ["读取第一份资料"], "completion_mode": "read_only"})], [("discover_operations", {"operation": operation})],
        [("read_workspace", invalid)], [("read_workspace", corrected)], "已读取全部目标资料。"])
    response = client.post(f"/api/chat/sessions/{session}/tasks", json={"request_id": "source-correction", "content": "读取第一份资料", "requested_action": "execute"})
    response.raise_for_status()
    task_id = response.json()["task_id"]
    result = settled(client, session, task_id)
    assert result["status"] == ("completed" if case in {"same_attachment", "duplicate_attachment"} else "paused"), result
    if case == "duplicate_attachment":
        failure = json.loads(db.query_scalar("SELECT result_json FROM workspace_assistant_actions WHERE task_id=? AND operation_key='read_workspace' AND state='failed'", (task_id,)))
        assert "删除顶层 attachment_id" in failure["message"]
        assert "本次没有读取附件" in failure["message"]
    assert db.query_scalar("SELECT COUNT(*) FROM workspace_assistant_actions WHERE task_id=? AND operation_key='read_workspace' AND state='failed'", (task_id,)) == 1
    assert db.query_scalar("SELECT COUNT(*) FROM workspace_assistant_actions WHERE task_id=? AND operation_key='read_workspace' AND state='succeeded'", (task_id,)) == 1


@pytest.mark.parametrize("case", ["implicit_current_project", "explicit_other_project", "write_operation"])
def test_missing_scope_correction_keeps_foreign_targets_blocked(client, db, project_id, case):
    operation = "projects.create_volume" if case == "write_operation" else "projects.list_volumes"
    tool = "execute_operation" if case == "write_operation" else "read_workspace"
    invalid = {"operation": operation, "reason": "查询当前作品目录"}
    if case == "explicit_other_project":
        invalid["path"] = {"project_id": "other-project"}
    if case == "write_operation":
        invalid["body"] = {"title": "目标卷"}
    corrected = {**invalid, "path": {"project_id": project_id}, "reason": "使用真实作品 ID 修正参数"}
    install_agent(client, [[("update_plan", {"steps": [{"title": "核对目录", "status": "in_progress"}], "goals": ["核对当前作品目录"], "completion_mode": "read_only" if case != "write_operation" else "business"})], [("discover_operations", {"operation": operation})],
        [(tool, invalid)], [(tool, corrected)], "目录任务已完成。"])
    session, task_id, _ = create(client, project_id, "核对当前作品目录")
    result = settled(client, session, task_id)
    assert result["status"] == ("paused" if case == "explicit_other_project" else "completed"), result
    assert db.query_scalar("SELECT COUNT(*) FROM workspace_assistant_actions WHERE task_id=? AND operation_key=? AND state='failed'", (task_id, tool)) == 1


@pytest.mark.parametrize("case", ["same_request", "changed_body", "different_project", "unclassified_error", "missing_volume"])
def test_preflight_write_correction_requires_exact_request_and_known_scope(client, db, project_id, monkeypatch, case):
    from database.state_manager import StateManager
    from services.workspace_agent import WorkspaceAgentGateway
    operation = "projects.create_volume"
    invalid = {"operation": operation, "body": {"title": "目标卷"}, "reason": "创建指定卷"}
    corrected = {**invalid, "path": {"project_id": project_id}}
    if case == "changed_body":
        corrected["body"] = {"title": "另一个卷"}
    elif case == "different_project":
        invalid["path"] = {"project_id": "other-project"}
    elif case == "unclassified_error":
        original_call = WorkspaceAgentGateway.call
        def call(self, **kwargs):
            if not kwargs.get("path"):
                raise ValueError("没有结构化的未执行凭据，不能凭文案解除旧失败。")
            return original_call(self, **kwargs)
        monkeypatch.setattr(WorkspaceAgentGateway, "call", call)
    elif case == "missing_volume":
        volume = StateManager(db).create_volume(project_id=project_id, volume_number=1, title="已有卷")
        operation = "volumes.create_chapter"
        invalid.update(operation=operation, body={"title": "新章"})
        corrected = {**invalid, "path": {"volume_id": volume}}
    install_agent(client, [[("discover_operations", {"operation": operation})],
        [("execute_operation", invalid)], [("execute_operation", corrected)], "全部完成。"])
    session, task_id, _ = create(client, project_id, "创建指定对象后核对")
    task = settled(client, session, task_id)
    assert task["status"] == ("completed" if case == "same_request" else "paused"), task
    failures = db.query_all("SELECT result_json FROM workspace_assistant_actions WHERE task_id=? AND operation_key='execute_operation' AND state='failed'", (task_id,))
    assert len(failures) == 1
    if case == "same_request":
        assert json.loads(failures[0]["result_json"])["data"] == {"executed": False, "preflight_rejection": "path_parameters"}
        assert db.query_scalar("SELECT COUNT(*) FROM volumes WHERE project_id=? AND title='目标卷'", (project_id,)) == 1


def test_failed_main_response_keeps_actual_usage_without_delivering_content(client, project_id):
    from providers.base import ProviderError, ProviderErrorType, TokenUsage
    def failed(_):
        raise ProviderError(ProviderErrorType.INVALID_RESPONSE, "正文截断", usage=TokenUsage(32, 19))
    install_agent(client, [failed])
    session, task_id, _ = create(client, project_id)
    task = settled(client, session, task_id)
    assert task["status"] == "paused"
    assert task["usage"]["tokens"] == 51
    assert task["usage"]["unknown_calls"] == task["usage"]["unknown_token_reservation"] == 0
    assert "实际 Token 用量已记录" in task["message"]


@pytest.mark.parametrize("mode,read,expected", [(None, True, "paused"), ("business", True, "paused"),
    ("read_only", False, "paused"), ("read_only", True, "completed")])
def test_empty_acceptance_requires_business_output_or_explicit_read_evidence(client, db, project_id, mode, read, expected):
    decisions = []
    if mode:
        decisions.append([("update_plan", {"steps": [{"title": "核对资料", "status": "in_progress"}],
            "goals": ["核对作品资料"], "completion_mode": mode})])
    if read:
        decisions.append([("read_project_info", {})])
    decisions.append("全部完成，候选已经准备好。")
    install_agent(client, decisions)
    session, task_id, _ = create(client, project_id, "核对作品资料" if mode == "read_only" else "从资料整理人物候选，先确认再保存")
    result = settled(client, session, task_id)
    assert result["status"] == expected, result
    assert db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE project_id=?", (project_id,)) == 0
    if expected == "paused":
        assert "尚无目标产物" in result["message"]


def test_business_goal_cannot_be_downgraded_to_read_only_without_user_revision(client, project_id):
    plan = {"steps": [{"title": "创建候选", "status": "in_progress"}], "goals": ["创建人物候选"], "completion_mode": "business"}
    install_agent(client, [[("update_plan", plan)], [("read_project_info", {})],
        [("update_plan", {**plan, "completion_mode": "read_only"})], "已经完成。"])
    session, task_id, _ = create(client, project_id)
    result = settled(client, session, task_id)
    assert result["status"] == "paused"
    assert "尚无目标产物" in result["message"]
