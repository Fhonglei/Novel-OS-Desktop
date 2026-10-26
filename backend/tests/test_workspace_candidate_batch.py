"""批量部分批准、失败项恢复与原助手任务等待的实际落库验证。"""

import json

import pytest

from database.state_manager import StateManager
from database.workspace_assistant_store import digest
from tests.test_chat_router import client, db, project_id, token  # noqa: F401
from tests.test_workspace_assistant_runtime import create, settled, install_agent


def items(count=5):
    return [{"asset_type": "character", "name": f"角色{n}", "content": f"第{n}位领航员熟悉北港潮汐", "rationale": "合成资料"} for n in range(count)]


def proposal(db, project_id):
    sm = StateManager(db)
    session = sm.create_chat_session(project_id=project_id, mode="chat")
    cards = [{"card_type": "save_as_candidate", "title": "待确认候选", "payload": {"items": items()}}]
    sm.append_chat_message(session_id=session, role="assistant", content="核对后批准", cards=cards)
    return session, cards[0]["request_id"]


def test_selection_is_exact_persistent_and_replay_never_creates_excluded_items(client, db, project_id):
    session, request_id = proposal(db, project_id)
    messages = client.get(f"/api/chat/sessions/{session}/messages").json()
    card = messages[0]["cards"][0]
    selected = {"selected_item_indices": [0, 2], "expected_payload_hash": card["payload_hash"]}
    route = f"/api/chat/actions/{request_id}/confirm"
    assert client.post(route, json={**selected, "expected_payload_hash": "0" * 64}).status_code == 409
    assert client.post(route, json=selected).status_code == 200
    first = client.post("/api/chat/actions/execute", json={"request_id": request_id}).json()
    assert first["status"] == "completed", first
    assert len(first["result"]["result_refs"]) == 2
    assert client.post(route, json=selected).status_code == 200
    assert client.post(route, json={**selected, "selected_item_indices": [0, 1, 2]}).status_code == 409
    again = client.post("/api/chat/actions/execute", json={"request_id": request_id}).json()
    assert again["result"]["result_refs"] == first["result"]["result_refs"]
    assert {row["name"] for row in db.query_all("SELECT name FROM bible_assets WHERE project_id=?", (project_id,))} == {"角色0", "角色2"}
    restored = client.get(f"/api/chat/sessions/{session}/messages").json()[0]["cards"][0]
    assert [item["state"] for item in restored["batch_results"]] == ["succeeded", "rejected", "succeeded", "rejected", "rejected"]


def test_failed_third_item_rolls_back_its_partial_write_and_retry_only_fills_it(client, db, project_id, monkeypatch):
    _, request_id = proposal(db, project_id)
    original = StateManager.create_asset
    called = []
    def fail_after_create(self, **kwargs):
        called.append(kwargs["name"])
        result = original(self, **kwargs)
        if kwargs["name"] == "角色2":
            raise RuntimeError("第三项在资产写入后故障")
        return result
    monkeypatch.setattr(StateManager, "create_asset", fail_after_create)
    assert client.post(f"/api/chat/actions/{request_id}/confirm").status_code == 200
    first = client.post("/api/chat/actions/execute", json={"request_id": request_id}).json()
    assert first["status"] == "partial", first
    assert db.query_scalar("SELECT status FROM chat_action_requests WHERE request_id=?", (request_id,)) == "confirmed"
    assert db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE project_id=?", (project_id,)) == 4
    assert not db.query_one("SELECT 1 FROM bible_assets WHERE project_id=? AND name='角色2'", (project_id,))
    successful_ids = set(first["result"]["result_refs"])
    def repaired(self, **kwargs):
        called.append(kwargs["name"])
        return original(self, **kwargs)
    monkeypatch.setattr(StateManager, "create_asset", repaired)
    second = client.post("/api/chat/actions/execute", json={"request_id": request_id}).json()
    assert second["status"] == "completed", second
    assert successful_ids < set(second["result"]["result_refs"])
    assert called == ["角色0", "角色1", "角色2", "角色3", "角色4", "角色2"]
    assert db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE project_id=?", (project_id,)) == 5
    assert not db.query_one("SELECT 1 FROM bible_assets WHERE project_id=? AND status='canon'", (project_id,))


def test_edit_invalidates_old_selection_hash(client, db, project_id):
    _, request_id = proposal(db, project_id)
    payload = json.loads(db.query_scalar("SELECT payload FROM chat_action_requests WHERE request_id=?", (request_id,)))
    approval = {"selected_item_indices": [0], "expected_payload_hash": digest(payload)}
    changed = items()
    changed[0]["content"] = "作者新编辑的内容"
    assert client.patch(f"/api/chat/actions/{request_id}", json={"changes": {"items": changed}}).status_code == 200
    assert client.post(f"/api/chat/actions/{request_id}/confirm", json=approval).status_code == 409
    assert not db.query_one("SELECT 1 FROM bible_assets WHERE project_id=?", (project_id,))


def test_parent_waits_for_failed_item_then_continues_original_task(client, db, project_id, monkeypatch):
    install_agent(client, [[("propose_settings", {"items": items(3)})], "已核对三条候选。"])
    session, task_id, _ = create(client, project_id)
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    request_id = db.query_scalar("SELECT request_id FROM chat_action_requests WHERE session_id=?", (session,))
    original = StateManager.create_asset
    def fail(self, **kwargs):
        if kwargs["name"] == "角色2":
            raise RuntimeError("暂时不可保存")
        return original(self, **kwargs)
    monkeypatch.setattr(StateManager, "create_asset", fail)
    client.post(f"/api/chat/actions/{request_id}/confirm").raise_for_status()
    assert client.post("/api/chat/actions/execute", json={"request_id": request_id}).json()["status"] == "partial"
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    monkeypatch.setattr(StateManager, "create_asset", original)
    assert client.post("/api/chat/actions/execute", json={"request_id": request_id}).json()["status"] == "completed"
    result = settled(client, session, task_id)
    assert result["status"] == "completed", result
    assert db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE project_id=?", (project_id,)) == 3
