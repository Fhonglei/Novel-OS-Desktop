"""验证作者控制入口、历史分页及停止请求的持久化边界。"""

import threading
import json

import pytest

from agents.tool_conversation import RoundResult
from database.workspace_assistant_store import WorkspaceAssistantStore
from services.workspace_agent import WorkspaceAgentStore
from tests.test_chat_router import client, db, project_id, token  # noqa: F401
from tests.test_workspace_assistant_runtime import create, install_agent, settled


def stored_task(client, project_id, *, session=None, request_id="control-task"):
    service = client.app.state.workspace_assistant
    session = session or client.post("/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}).json()["session_id"]
    task = service.store.create(session_id=session, request_id=request_id,
        request={"content": "整理隔离测试作品", "requested_action": "execute"},
        budget={"max_calls": 30, "max_total_tokens": 10000, "max_output_tokens": 1000, "max_seconds": 300})
    return session, task["job_id"]


def test_pause_waiting_parent_keeps_child_and_cancel_all_preserves_other_jobs(client, db, project_id):
    service = client.app.state.workspace_assistant
    session, task_id = stored_task(client, project_id)
    lease = service.store.claim(task_id, epoch=service.epoch)
    service.store.release(task_id, lease, status="awaiting_user", reason="等待子任务")
    own = service.store.jobs.create(project_id=project_id, job_type="chapter_generate")
    unrelated = service.store.jobs.create(project_id=project_id, job_type="chapter_generate")
    step = WorkspaceAgentStore(db).add(session, task_id, "DELEGATE", "规划", {}, "started")
    db.execute("INSERT INTO workspace_assistant_dependencies(child_job_id,task_id,source_step_id,intent_json,task_revision) VALUES(?,?,?,?,1)",
               (own["job_id"], task_id, step, "{}"))
    prefix = f"/api/chat/sessions/{session}/tasks/{task_id}"
    paused = client.post(prefix + "/pause")
    assert paused.status_code == 200, paused.text
    assert paused.json()["status"] == "paused"
    assert service.store.jobs.get_required(own["job_id"])["status"] == "pending"
    cancelled = client.post(prefix + "/cancel", json={"include_children": True})
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["children"][0]["status"] == "cancelled"
    assert service.store.jobs.get_required(unrelated["job_id"])["status"] == "pending"
    assert client.post(prefix + "/resume").json()["status"] == "cancelled"
    assert client.post(prefix + "/cancel", json={"include_children": True}).status_code == 200


@pytest.mark.parametrize("model_fails", [False, True])
def test_cancel_inflight_is_saved_and_stops_before_next_tool(client, db, project_id, model_fails):
    entered, release = threading.Event(), threading.Event()
    def blocked(messages):
        entered.set()
        assert release.wait(10)
        if model_fails:
            from providers.base import ProviderError, ProviderErrorType
            raise ProviderError(ProviderErrorType.TIMEOUT, "隔离请求超时")
        return RoundResult(text="尚未验证的模型结论")
    install_agent(client, [blocked])
    session, task_id, _ = create(client, project_id)
    try:
        assert entered.wait(5)
        result = client.post(f"/api/chat/sessions/{session}/tasks/{task_id}/cancel", json={"include_children": True})
        assert result.status_code == 200, result.text
        assert result.json()["status"] == "running"
        assert result.json()["control_pending"]
        assert db.query_scalar("SELECT waiting_reason FROM workspace_assistant_tasks WHERE job_id=?", (task_id,)) == "cancel_requested"
    finally:
        release.set()
    assert settled(client, session, task_id)["status"] == "cancelled"
    assert not db.query_scalar("SELECT COUNT(*) FROM chat_messages WHERE job_id=? AND role='assistant'", (task_id,))


def test_cancel_survives_restart_before_inflight_return(client, db, project_id):
    service = client.app.state.workspace_assistant
    _, task_id = stored_task(client, project_id)
    service.store.claim(task_id, epoch="old-process")
    db.execute("UPDATE workspace_assistant_tasks SET waiting_reason='cancel_requested' WHERE job_id=?", (task_id,))
    recovered = WorkspaceAssistantStore(db)
    recovered.recover(epoch="new-process")
    assert recovered.get(task_id)["job"]["status"] == "cancelled"
    with pytest.raises(ValueError, match="已经结束"):
        recovered.claim(task_id, epoch="new-process")


def test_task_and_step_history_have_stable_cursors_and_session_scope(client, db, project_id):
    session, first = stored_task(client, project_id)
    with db.transaction():
        for number in range(65):
            stored_task(client, project_id, session=session, request_id=f"page-{number}")
    prefix = f"/api/chat/sessions/{session}/tasks"
    seen, cursor = [], None
    while True:
        response = client.get(prefix + "/history", params={"limit": 20, **({"before": cursor} if cursor else {})})
        assert response.status_code == 200
        page = response.json()
        seen.extend(row["task_id"] for row in page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == 66
    assert seen[-1] == first
    other_session, other = stored_task(client, project_id)
    steps = WorkspaceAgentStore(db)
    with db.transaction():
        for number in range(115):
            steps.add(session, first, "GET evidence", f"读取第 {number} 段", {}, "succeeded")
        steps.add(other_session, other, "GET evidence", "其他会话", {}, "succeeded")
    seen, cursor = [], None
    while True:
        page = client.get(prefix + f"/{first}/steps", params={"limit": 40, **({"before": cursor} if cursor else {})}).json()
        seen.extend(row["step_id"] for row in page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == 115
    assert client.get(prefix + f"/{other}/steps").status_code == 404


def test_same_approval_retries_are_idempotent_and_opposite_decision_conflicts(client, db, project_id):
    session, task_id = stored_task(client, project_id)
    store = WorkspaceAgentStore(db)
    step = store.add(session, task_id, "PUT chapter", "改章名", {}, "pending")
    prefix = f"/api/chat/sessions/{session}/steps/{step}/decision"
    assert client.post(prefix, json={"approved": True}).status_code == 200
    assert client.post(prefix, json={"approved": True}).status_code == 200
    assert client.post(prefix, json={"approved": False}).status_code == 409


def test_cancel_pending_proposal_prevents_later_confirmation(client, db, project_id):
    install_agent(client, [[("propose_settings", {"items": [
        {"asset_type": "character", "name": "领航员", "content": "合成资料中的人物", "rationale": "资料第一段"}
    ]})]])
    session, task_id, _ = create(client, project_id)
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    response = client.post(f"/api/chat/sessions/{session}/tasks/{task_id}/cancel", json={"include_children": True})
    assert response.status_code == 200, response.text
    request_id = db.query_scalar("SELECT request_id FROM chat_action_requests WHERE session_id=?", (session,))
    assert db.query_scalar("SELECT status FROM chat_action_requests WHERE request_id=?", (request_id,)) == "rejected"
    assert client.post(f"/api/chat/actions/{request_id}/confirm").status_code == 409
    assert not db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE project_id=?", (project_id,))


def test_answer_resumes_original_task_with_options_and_same_budget(client, db, project_id):
    def after_answer(messages):
        assert "北港" in messages[-1]["content"]
        return RoundResult(text="已按作者补充的信息核对。")
    install_agent(client, [[("ask_user", {"question": "选择哪座港口？", "options": [
        {"label": "北港", "description": "调查北港", "fills": "请调查北港"},
        {"label": "南港", "description": "调查南港", "fills": "请调查南港"}]})], after_answer])
    session, task_id, _ = create(client, project_id)
    waiting = settled(client, session, task_id)
    assert waiting["waiting_kind"] == "answer", waiting
    assert waiting["pending_question"] == "选择哪座港口？"
    prefix = f"/api/chat/sessions/{session}/tasks/{task_id}"
    response = client.post(prefix + "/revisions", json={"request_id": "answer-one", "content": "北港"})
    assert response.status_code == 200, response.text
    result = settled(client, session, task_id)
    assert result["status"] == "paused", result
    assert "尚无目标产物" in result["message"]
    assert result["revision"] == 2
    assert result["usage"]["calls"] == 2
    assert db.query_scalar("SELECT COUNT(*) FROM workspace_assistant_tasks") == 1


@pytest.mark.parametrize("fingerprint_key,label", [("model_id", "模型"), ("prompt_version", "提示词版本"), ("input_schemas", "参数契约")])
def test_changed_configuration_needs_explicit_adoption_and_keeps_task(client, db, project_id, fingerprint_key, label):
    install_agent(client, [[("ask_user", {"question": "先等待配置变更？", "options": []})], "原任务结束。"])
    session, task_id, _ = create(client, project_id)
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    saved = json.loads(db.query_scalar("SELECT configuration_json FROM workspace_assistant_tasks WHERE job_id=?", (task_id,)))
    saved["fingerprint"][fingerprint_key] = "fake/previous-configuration"
    db.execute("UPDATE workspace_assistant_tasks SET configuration_json=? WHERE job_id=?", (json.dumps(saved), task_id))
    prefix = f"/api/chat/sessions/{session}/tasks/{task_id}"
    client.post(prefix + "/resume").raise_for_status()
    paused = settled(client, session, task_id)
    assert paused["status"] == "paused"
    assert label in paused["configuration_change"]["changes"]
    assert paused["usage"]["calls"] == 1
    assert client.post(prefix + "/resume", json={"adopt_configuration_hash": "0" * 64}).status_code == 409
    client.post(prefix + "/resume", json={"adopt_configuration_hash": paused["configuration_change"]["hash"]}).raise_for_status()
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    configuration = json.loads(db.query_scalar("SELECT configuration_json FROM workspace_assistant_tasks WHERE job_id=?", (task_id,)))
    assert configuration["history"][0]["fingerprint"][fingerprint_key] == "fake/previous-configuration"
    client.post(prefix + "/revisions", json={"request_id": "continue-new-config", "content": "继续"}).raise_for_status()
    result = settled(client, session, task_id)
    # 采纳新配置只恢复执行权限，不能使没有实际产物的任务变成完成。
    assert result["status"] == "paused", result
    assert "尚无目标产物" in result["message"]
    assert result["usage"]["calls"] == 2


def test_unknown_model_usage_is_not_reported_as_free(client, project_id):
    install_agent(client, [lambda messages: RoundResult(text="已完成查询。")])
    session, task_id, _ = create(client, project_id)
    result = settled(client, session, task_id)
    assert result["status"] == "paused"
    assert "尚无目标产物" in result["message"]
    assert result["usage"]["cost_unknown"] is True


def test_unchanged_contract_uses_submission_snapshot_even_when_registered_late(client, db, project_id):
    from database.state_manager import StateManager
    from services.workspace_task_contract import update_contract, verify_contract
    from types import SimpleNamespace
    sm = StateManager(db)
    volume = sm.create_volume(project_id=project_id, volume_number=1, title="原卷")
    chapter = sm.create_chapter(volume_id=volume, chapter_number=1, title="原章")
    db.execute("UPDATE chapters SET content='任务前的正文' WHERE chapter_id=?", (chapter,))
    _, task_id = stored_task(client, project_id)
    db.execute("UPDATE chapters SET content='被提前改过的正文' WHERE chapter_id=?", (chapter,))
    gateway = SimpleNamespace(store=WorkspaceAgentStore(db), durable=True, turn_id=task_id, project_id=project_id)
    update_contract(gateway, goals=["整理标题"], prohibitions=["正文不动"], acceptance=[
        {"item_id": "body", "chapter_id": chapter, "field": "content", "kind": "unchanged"}])
    contract = client.app.state.workspace_assistant.store.get(task_id)["contract"]
    assert verify_contract(db, contract, project_id)[0]["passed"] is False


def test_scoped_revision_preserves_other_approval_and_blocks_protected_chapter(client, db, project_id):
    from database.state_manager import StateManager
    from services.workspace_agent import WorkspaceAgentGateway
    sm = StateManager(db)
    volume = sm.create_volume(project_id=project_id, volume_number=1, title="卷")
    chapters = [sm.create_chapter(volume_id=volume, chapter_number=n, title=f"原章{n}") for n in range(1, 6)]
    service = client.app.state.workspace_assistant
    session, task_id = stored_task(client, project_id)
    lease = service.store.claim(task_id, epoch=service.epoch)
    gateway = WorkspaceAgentGateway(app=client.app, token="unused-local", loop=service.loop, store=WorkspaceAgentStore(db),
        session_id=session, turn_id=task_id, project_id=project_id, cancelled=lambda: False, allow_execute=True, durable=True)
    operation = "PUT /api/chapters/{chapter_id}"
    gateway.discover(operation=operation)
    gateway.action_id = "second-old"
    second = gateway.call(operation=operation, path={"chapter_id": chapters[1]}, query={}, body={"title": "风暴"}, reason="改第二章")
    second_step = second["waiting"]["step_id"]
    db.execute("UPDATE workspace_agent_steps SET status='approved' WHERE step_id=?", (second_step,))
    gateway.action_id = "fourth-old"
    fourth = gateway.call(operation=operation, path={"chapter_id": chapters[3]}, query={}, body={"title": "潮汐"}, reason="改第四章")
    service.store.release(task_id, lease, status="awaiting_user", reason="等待作者")
    revised = service.store.revise(task_id, request_id="protect-fourth", content="第四章先别动，其他继续")
    assert revised["contract"]["preserved_approvals"] == [second_step]
    assert db.query_scalar("SELECT status FROM workspace_agent_steps WHERE step_id=?", (fourth["waiting"]["step_id"],)) == "cancelled"
    service.store.claim(task_id, epoch=service.epoch)
    gateway.action_id = "second-new-round"
    result = gateway.call(operation=operation, path={"chapter_id": chapters[1]}, query={}, body={"title": "风暴"}, reason="按原批准继续")
    assert result["business_complete"] is True, result
    assert db.query_scalar("SELECT COUNT(*) FROM workspace_agent_steps WHERE turn_id=?", (task_id,)) == 2
    with pytest.raises(ValueError, match="先别动"):
        gateway.call(operation=operation, path={"chapter_id": chapters[3]}, query={}, body={"title": "仍然修改"}, reason="换新动作标识")
    assert db.query_scalar("SELECT title FROM chapters WHERE chapter_id=?", (chapters[3],)) == "原章4"
    service.store.revise(task_id, request_id="release-fourth", content="第四章可以继续修改")
    assert not service.store.get(task_id)["contract"]["protected_chapters"]


def test_scope_release_only_restores_children_suspended_by_that_scope(client, db, project_id):
    from database.state_manager import StateManager
    sm = StateManager(db)
    volume = sm.create_volume(project_id=project_id, volume_number=1, title="卷")
    chapters = [sm.create_chapter(volume_id=volume, chapter_number=n, title=f"章{n}") for n in (2, 4)]
    service = client.app.state.workspace_assistant
    session, task_id = stored_task(client, project_id)
    children = []
    for chapter in chapters:
        child = service.store.jobs.create(project_id=project_id, chapter_id=chapter, job_type="chapter_generate")["job_id"]
        children.append(child)
        step = WorkspaceAgentStore(db).add(session, task_id, "DELEGATE", "规划", {}, "started")
        db.execute("INSERT INTO workspace_assistant_dependencies(child_job_id,task_id,source_step_id,intent_json,task_revision) VALUES(?,?,?,?,1)", (child, task_id, step, "{}"))
    service.store.revise(task_id, request_id="hold", content="第四章先别动，其他继续")
    revisions = lambda: [db.query_scalar("SELECT task_revision FROM workspace_assistant_dependencies WHERE child_job_id=?", (child,)) for child in children]
    assert revisions() == [2, 1]
    service.store.revise(task_id, request_id="release", content="第四章可以继续修改")
    assert revisions() == [3, 3]
    service.store.revise(task_id, request_id="hold-again", content="第四章先别动，其他继续")
    service.store.revise(task_id, request_id="change-all", content="重新考虑所有章节的写作方向，先核对原计划")
    service.store.revise(task_id, request_id="release-after-complex", content="第四章可以继续修改")
    assert revisions() == [4, 3]


@pytest.mark.parametrize("text", ["第十十章先别动，其他继续", "第零章先别动，其他继续", "第四章不要动其他继续也别写第五章"])
def test_ambiguous_chapter_scope_does_not_preserve_authorizations(client, db, project_id, text):
    from database.workspace_revision_scope import protected_chapters_for_revision
    assert protected_chapters_for_revision(db, project_id, text) is None
