"""协作投影必须隔离项目，保留旧活跃任务，且不能把发起状态当成完成。"""
import json

import pytest

from services.workspace_agent import WorkspaceAgentStore
from tests.test_inspector_api import client, db, project_id, chapter_id, token
from tests.conftest_db import make_job, make_project, make_chapter, make_volume


def session(db, project_id, sid="session-a"):
    db.execute("INSERT INTO chat_sessions(session_id,project_id,mode,title,created_at,updated_at) VALUES(?,?,'create','协作会话','2026-01-01','2026-01-01')", (sid, project_id))
    return sid


def delegate(db, sid, chapter_id, job_id=None, task_id=None):
    store = WorkspaceAgentStore(db)
    step = store.add(sid, "turn-a", "POST /api/chapters/{chapter_id}/blueprint", "委派规划", {
        "delegation": {"task_key": "plan", "agent_id": "plot_planner", "chapter_id": chapter_id, "instruction": "只规划冲突"},
        "delegation_parameters": {"blueprint_job_id": "source-blueprint"}}, "running")
    store.update(step, "succeeded", {"data": {"job": {"job_id": job_id}} if job_id else {"task_id": task_id} if task_id else {"status": "not_run"}})
    return step


def test_old_active_jobs_survive_history_paging(client, db, project_id, chapter_id):
    active, _ = make_job(db, project_id, chapter_id=chapter_id)
    db.execute("UPDATE jobs SET created_at='2020-01-01' WHERE job_id=?", (active,))
    for _ in range(35):
        make_job(db, project_id, chapter_id=chapter_id, status="completed")
    first = client.get(f"/api/projects/{project_id}/agent-center").json()
    assert first["history_total"] == 35
    assert len(first["items"]) == 31
    second = client.get(f"/api/projects/{project_id}/agent-center?offset=30").json()
    assert active in {x["id"] for x in first["items"]} & {x["id"] for x in second["items"]}
    assert not ({x["id"] for x in first["items"] if x["id"] != active} & {x["id"] for x in second["items"] if x["id"] != active})


def test_delegations_and_plans_are_real_and_project_scoped(client, db, project_id, chapter_id):
    sid = session(db, project_id)
    job, _ = make_job(db, project_id, chapter_id=chapter_id, status="completed")
    delegate(db, sid, chapter_id, job_id=job)
    store = WorkspaceAgentStore(db)
    step = store.add(sid, "turn-a", "PLAN workspace", "计划", {"steps": [{"title": "规划", "status": "completed"}]}, "succeeded")
    other = make_project(db, title="同名作品")
    foreign, _ = make_job(db, other)
    result = client.get(f"/api/projects/{project_id}/agent-center").json()
    assert [x["id"] for x in result["items"]] == [job]
    item = result["items"][0]
    assert item["delegation"]["session_id"] == sid
    assert item["delegation"]["blueprint_job_id"] is None
    assert item["audit_count"] == 0
    assert item["actions"] == []
    assert result["plans"][sid]["steps"][0]["title"] == "规划"
    assert "arguments_json" not in json.dumps(result)
    assert foreign not in json.dumps(result)
    direct = client.get(f"/api/projects/{other}/agent-center").json()["items"][0]
    assert direct["delegation"] is None


def test_unlaunched_delegation_is_not_a_completed_job(client, db, project_id, chapter_id):
    sid = session(db, project_id)
    step = delegate(db, sid, chapter_id)
    item = client.get(f"/api/projects/{project_id}/agent-center").json()["items"][0]
    assert item["id"] == step and item["kind"] == "delegation"
    assert item["job"] is None and item["actions"] == []
    assert item["status"] == "succeeded"


def test_memory_task_is_separate_and_never_gets_job_controls(client, db, project_id, chapter_id):
    sid = session(db, project_id)
    db.execute("INSERT INTO postcommit_tasks(task_id,chapter_id,task_type,status,created_at,updated_at) VALUES('memory-a',?,'memory_patch','completed','2026-01-01','2026-01-01')", (chapter_id,))
    delegate(db, sid, chapter_id, task_id="memory-a")
    item = client.get(f"/api/projects/{project_id}/agent-center").json()["items"][0]
    assert item["kind"] == "postcommit" and item["id"] == "memory-a"
    assert item["delegation"]["session_id"] == sid
    assert item["job"] is None and item["audit_count"] is None and item["actions"] == []


@pytest.mark.parametrize("status,phrase", [("pending", "等待执行"), ("running", "执行中"), ("completed", "记录缺失"), ("failed", "执行失败"), ("cancelled", "已停止"), ("paused", "已暂停"), ("awaiting_user", "等待作者")])
def test_empty_audit_uses_lifecycle_not_guesses(client, db, project_id, status, phrase):
    job, _ = make_job(db, project_id, status=status)
    result = client.get(f"/api/jobs/{job}/node-events").json()
    assert phrase in result["message"]
    assert "没有产生任何模型调用" not in result["message"]


def test_paused_without_checkpoint_cannot_resume(client, db, project_id):
    make_job(db, project_id, status="paused")
    item = client.get(f"/api/projects/{project_id}/agent-center").json()["items"][0]
    assert "resume" not in item["actions"]


def test_unknown_project_and_auth(client):
    assert client.get('/api/projects/missing/agent-center').status_code == 404
    client.headers.clear()
    assert client.get('/api/projects/missing/agent-center').status_code == 401


def test_blueprint_relation_requires_existing_same_project_chapter(client, db, project_id, chapter_id):
    sid = session(db, project_id)
    source, _ = make_job(db, project_id, chapter_id=chapter_id, status="completed")
    target, _ = make_job(db, project_id, chapter_id=chapter_id)
    step = delegate(db, sid, chapter_id, job_id=target)
    db.execute("UPDATE workspace_agent_steps SET arguments_json=json_set(arguments_json,'$.delegation_parameters.blueprint_job_id',?) WHERE step_id=?", (source, step))
    result = client.get(f'/api/projects/{project_id}/agent-center').json()
    assert next(x for x in result['items'] if x['id'] == target)['delegation']['blueprint_job_id'] == source
    other = make_project(db)
    foreign, _ = make_job(db, other)
    db.execute("UPDATE workspace_agent_steps SET arguments_json=json_set(arguments_json,'$.delegation_parameters.blueprint_job_id',?) WHERE step_id=?", (foreign, step))
    result = client.get(f'/api/projects/{project_id}/agent-center').json()
    assert next(x for x in result['items'] if x['id'] == target)['delegation']['blueprint_job_id'] is None
