"""成果定位与按需验收详情，不能跨作品打开或靠状态读取启动任务。"""

import json

import pytest

from database.state_manager import StateManager
from tests.test_chat_router import client, db, project_id, token  # noqa: F401
from tests.test_workspace_assistant_runtime import create, install_agent, settled


@pytest.mark.parametrize("kind", ["asset", "document", "job"])
def test_navigation_carries_real_result_identity_and_requires_exact_receipt(client, db, project_id, kind):
    sm = StateManager(db)
    volume = sm.create_volume(project_id=project_id, volume_number=1, title="成果卷")
    chapter = sm.create_chapter(volume_id=volume, chapter_number=1, title="成果章")
    if kind == "asset":
        object_id = sm.create_asset(project_id=project_id, asset_type="location", name="北港", payload={}, status="candidate", reason="隔离定位")
        arguments = {"view": "bible", "asset_id": object_id}
        target = {**arguments, "chapter_id": None, "asset_type": "location"}
    elif kind == "document":
        response = client.post(f"/api/knowledge/{project_id}/documents", files={"file": ("资料.txt", "北港冬季通航。".encode(), "text/plain")})
        assert response.status_code == 201, response.text
        object_id = response.json()["document"]["document_id"]
        arguments = {"view": "knowledge", "document_id": object_id}
        target = {**arguments, "chapter_id": None}
    else:
        job = client.app.state.job_store.create(project_id=project_id, chapter_id=chapter, job_type="chapter_generate")
        object_id = job["job_id"]
        arguments = {"view": "wizard", "job_id": object_id}
        target = {**arguments, "chapter_id": chapter}
    install_agent(client, [[("open_workspace_view", {**arguments, "reason": "定位实际成果"})], "目标已打开。"])
    session, task_id, _ = create(client, project_id)
    assert settled(client, session, task_id)["status"] == "awaiting_user"
    step = client.get(f"/api/chat/sessions/{session}/steps").json()[-1]
    assert step["arguments"]["navigation"] == target
    endpoint = f"/api/chat/sessions/{session}/tasks/{task_id}/commands/{step['step_id']}"
    command_hash = step["arguments"]["command_hash"]
    claim = client.post(endpoint + "/claim", json={"command_hash": command_hash, "device_id": "result-browser"}).json()
    receipt = {"command_hash": command_hash, "claim_id": claim["claim_id"], "observed": {"view": target["view"], "chapter_id": target["chapter_id"]}}
    assert client.post(endpoint + "/receipt", json=receipt).status_code == 409
    receipt["observed"] = target
    assert client.post(endpoint + "/receipt", json=receipt).status_code == 200
    assert settled(client, session, task_id)["status"] == "completed"
    if kind == "job":
        assert db.query_scalar("SELECT status FROM jobs WHERE job_id=?", (object_id,)) == "pending"


def test_foreign_result_and_wrong_result_view_never_dispatch_navigation(client, db, project_id):
    sm = StateManager(db)
    other = sm.create_project(title="其他作品")
    asset = sm.create_asset(project_id=other, asset_type="location", name="别处", payload={}, status="candidate", reason="隔离对照")
    for view in ("bible", "knowledge"):
        install_agent(client, [[("open_workspace_view", {"view": view, "asset_id": asset, "reason": "错误目标"})], "应停止并说明。"])
        session, task_id, _ = create(client, project_id)
        assert settled(client, session, task_id)["status"] != "completed"
        assert not db.query_scalar("SELECT COUNT(*) FROM workspace_agent_steps WHERE session_id=? AND operation='OPEN workspace'", (session,))


def test_task_details_recheck_actual_fields_paginate_revisions_and_keep_session_scope(client, db, project_id):
    sm = StateManager(db)
    volume = sm.create_volume(project_id=project_id, volume_number=1, title="核验卷")
    chapter = sm.create_chapter(volume_id=volume, chapter_number=1, title="原名")
    install_agent(client, [[("update_plan", {"steps": [{"title": "改标题", "status": "pending"}], "goals": ["标题为起航"],
        "prohibitions": ["正文不改"], "acceptance": [{"item_id": "title", "chapter_id": chapter, "field": "title", "kind": "equals", "expected": "起航"}]})],
        [("ask_user", {"question": "等待作者核对"})]])
    session, task_id, _ = create(client, project_id)
    task = settled(client, session, task_id)
    prefix = f"/api/chat/sessions/{session}/tasks/{task_id}"
    assert "details" not in client.get(prefix).json()
    first = client.get(prefix, params={"details": True}).json()["details"]
    assert first["goals"] == ["标题为起航"] and first["prohibitions"] == ["正文不改"]
    assert first["acceptance"][0]["passed"] is False
    assert first["acceptance"][0]["chapter_label"] == "第 1 章 原名"
    assert "initial_chapters" not in first
    db.execute("UPDATE chapters SET title='起航' WHERE chapter_id=?", (chapter,))
    assert client.get(prefix, params={"details": True}).json()["details"]["acceptance"][0]["passed"] is True
    db.execute_many("INSERT INTO workspace_assistant_revisions(task_id,revision,request_id,content) VALUES(?,?,?,?)",
        [(task_id, number, str(number), f"第 {number} 次补充要求") for number in range(2, 28)])
    page = client.get(prefix, params={"details": True}).json()["details"]
    assert [item["revision"] for item in page["revisions"]] == list(range(27, 7, -1))
    next_page = client.get(prefix, params={"details": True, "before_revision": page["next_revision_cursor"]}).json()["details"]
    assert [item["revision"] for item in next_page["revisions"]] == list(range(7, 1, -1))
    assert next_page["next_revision_cursor"] is None
    other_session = sm.create_chat_session(project_id=project_id, mode="chat")
    assert client.get(f"/api/chat/sessions/{other_session}/tasks/{task_id}", params={"details": True}).status_code == 404
    assert client.get(prefix).json()["usage"]["calls"] == task["usage"]["calls"]
