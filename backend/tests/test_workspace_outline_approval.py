"""大纲通过原任务等待人审，检查独立产物、拒绝、修订与重复决定。"""

import pytest

from tests.test_chat_router import client, db, project_id, token  # noqa: F401
from tests.conftest_outline import ScriptedOutlineProvider, create_outline_patch
from tests.test_workspace_assistant_runtime import create, install_agent, settled


def propose(client, project_id):
    patch = create_outline_patch(project_id, level="volume", name="航海卷纲", covers=None, volume_number=1)
    client.app.state.outline_director_provider = ScriptedOutlineProvider(patch.model_dump(mode="json"))
    client.app.state.outline_director_model_id = "fake/outline"
    operation = "POST /api/projects/{project_id}/outline/coldstart/volume"
    install_agent(client, [[("discover_operations", {"operation": operation})], [
        ("execute_operation", {"operation": operation, "path": {"project_id": project_id}, "reason": "生成航海卷纲"})], "已核对作者决定和实际大纲。"])
    session, task_id, _ = create(client, project_id, "准备第一卷大纲，批准后应用")
    result = settled(client, session, task_id)
    assert result["status"] == "awaiting_user", result
    step = client.get(f"/api/chat/sessions/{session}/tasks/{task_id}/steps").json()["items"][-1]
    assert step["status"] == "waiting_proposal", step
    return session, task_id, step


@pytest.mark.parametrize("approved", [True, False])
def test_outline_waits_for_exact_decision_then_resumes_once(client, db, project_id, approved):
    session, task_id, step = propose(client, project_id)
    assert db.query_scalar("SELECT COUNT(*) FROM outlines WHERE project_id=?", (project_id,)) == 0
    url = f"/api/chat/sessions/{session}/tasks/{task_id}/proposals/{step['step_id']}/decision"
    body = {"approved": approved, "proposal_hash": step["result"]["proposal"]["hash"]}
    assert client.post(url, json={**body, "proposal_hash": "0" * 64}).status_code == 409
    response = client.post(url, json=body)
    assert response.status_code == 200, response.text
    if approved:
        target = response.json()["affected_entities"][0]
        asset = db.query_one("SELECT asset_id,asset_type FROM bible_assets WHERE project_id=?", (project_id,))
        assert target["asset_id"] == asset["asset_id"] and target["asset_type"] == asset["asset_type"]
    assert settled(client, session, task_id)["status"] == "completed"
    assert client.post(url, json=body).status_code == 200
    assert client.post(url, json={**body, "approved": not approved}).status_code == 409
    assert db.query_scalar("SELECT COUNT(*) FROM outlines WHERE project_id=?", (project_id,)) == int(approved)
    assert db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE project_id=? AND status='canon'", (project_id,)) == 0
    assert db.query_scalar("SELECT COUNT(*) FROM outline_patch_proposals WHERE project_id=?", (project_id,)) == 1


def test_outline_revision_invalidates_old_preview(client, db, project_id):
    session, task_id, step = propose(client, project_id)
    prefix = f"/api/chat/sessions/{session}/tasks/{task_id}"
    client.post(prefix + "/revisions", json={"request_id": "no-outline", "content": "先不要应用大纲"}).raise_for_status()
    assert client.post(prefix + f"/proposals/{step['step_id']}/decision", json={
        "approved": True, "proposal_hash": step["result"]["proposal"]["hash"]}).status_code == 409
    assert db.query_scalar("SELECT COUNT(*) FROM outlines WHERE project_id=?", (project_id,)) == 0


def test_configured_outline_factory_creates_proposal_and_charges_original_task(client, db, project_id, monkeypatch):
    import providers.registry as registry
    patch = create_outline_patch(project_id, level="volume", name="生产绑定卷纲", covers=None, volume_number=1)
    provider = ScriptedOutlineProvider(patch.model_dump(mode="json"))
    monkeypatch.setattr(registry, "_instantiate", lambda **_: provider)
    account = client.post("/api/providers", json={"provider_type": "openai_compatible",
        "display_name": "隔离模型", "base_url": "http://127.0.0.1:19999"}).json()
    model = client.post("/api/models", json={"provider_id": account["provider_id"],
        "wire_model_id": "fixture-outline-wire", "display_name": "大纲测试配置", "context_window": 128000,
        "max_output_tokens": 2048, "supports_structured": True, "price_input_per_1m": 1, "price_output_per_1m": 2}).json()
    client.put("/api/agents/outline_director/binding", json={"model_config_id": model["model_config_id"]}).raise_for_status()
    assert getattr(client.app.state, "outline_director_provider", None) is None
    operation = "POST /api/projects/{project_id}/outline/coldstart/volume"
    install_agent(client, [[("discover_operations", {"operation": operation}), ("execute_operation", {
        "operation": operation, "path": {"project_id": project_id}, "reason": "按已绑定模型准备卷纲"})], "已核对确认后的卷纲。"])
    session, task_id, _ = create(client, project_id, "按已配置的大纲导演生成卷纲，批准后应用")
    waiting = settled(client, session, task_id)
    assert waiting["status"] == "awaiting_user", waiting
    assert waiting["usage"]["calls"] == 2 and waiting["usage"]["child_calls"] == 1
    assert len(provider.calls) == 1 and provider.calls[0].model_name == "fixture-outline-wire"
    assert provider.calls[0].max_output_tokens == 2048
    audit = db.query_one("SELECT model_config_id,job_id FROM agent_runs WHERE agent_id='outline_director'")
    assert dict(audit) == {"model_config_id": model["model_config_id"], "job_id": task_id}
    step = client.get(f"/api/chat/sessions/{session}/tasks/{task_id}/steps").json()["items"][-1]
    assert step["status"] == "waiting_proposal"
    assert db.query_scalar("SELECT COUNT(*) FROM outlines WHERE project_id=?", (project_id,)) == 0
    client.post(f"/api/chat/sessions/{session}/tasks/{task_id}/proposals/{step['step_id']}/decision", json={
        "approved": True, "proposal_hash": step["result"]["proposal"]["hash"]}).raise_for_status()
    assert settled(client, session, task_id)["status"] == "completed"
    assert len(provider.calls) == 1
    assert db.query_scalar("SELECT COUNT(*) FROM outlines WHERE project_id=?", (project_id,)) == 1
