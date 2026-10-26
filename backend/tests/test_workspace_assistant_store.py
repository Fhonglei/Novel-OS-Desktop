"""提交去重、事务原子性和重启占用的数据库验证，不调用模型。"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys

import pytest

from database.workspace_assistant_store import WorkspaceAssistantStore
from database.state_manager import StateManager
from tests.test_chat_router import client, db, project_id, token  # noqa: F401


def setup_task(client, db, project_id):
    session = client.post("/api/chat/sessions", json={"project_id": project_id, "mode": "chat"}).json()["session_id"]
    store = WorkspaceAssistantStore(db)
    args = {"session_id": session, "request_id": "request-one", "request": {"content": "创建第一卷", "requested_action": "execute"}, "budget": {"max_calls": 10}}
    return store, args


def test_migration_can_replay_after_schema_commit_before_version_record(client, db, project_id):
    store, args = setup_task(client, db, project_id)
    task = store.create(**args)
    migration = Path(__file__).parents[1] / "database/migrations/066_workspace_assistant_tasks.sql"
    db.execute_script(migration.read_text(encoding="utf-8"))
    assert store.get(task["job_id"])["request_id"] == args["request_id"]


def test_concurrent_submission_creates_one_message_and_job(client, db, project_id):
    store, args = setup_task(client, db, project_id)
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = list(pool.map(lambda _: store.create(**args), range(2)))
    assert tasks[0]["job_id"] == tasks[1]["job_id"]
    assert db.query_scalar("SELECT COUNT(*) FROM chat_messages WHERE session_id=?", (args["session_id"],)) == 1
    assert db.query_scalar("SELECT COUNT(*) FROM workspace_assistant_tasks") == 1
    with pytest.raises(ValueError, match="不同内容"):
        store.create(**{**args, "request": {"content": "不同要求"}})


def test_action_and_business_commit_atomically_and_reuse_receipt(client, db, project_id):
    store, args = setup_task(client, db, project_id)
    task = store.create(**args)
    task_id = task["job_id"]
    lease = store.claim(task_id, epoch="first")
    state = StateManager(db)
    arguments = dict(action_id="action-one", operation_key="projects.create_volume", arguments={"title": "第一卷"}, revision=1)
    def write():
        volume_id = state.create_volume(project_id=project_id, volume_number=1, title="第一卷")
        return {"volume_id": volume_id}
    result = store.execute_local(task_id, lease, **arguments, execute=write)
    assert store.execute_local(task_id, lease, **arguments, execute=lambda: pytest.fail("成功动作不得重放")) == result
    assert db.query_scalar("SELECT COUNT(*) FROM volumes WHERE project_id=?", (project_id,)) == 1
    with pytest.raises(ValueError, match="参数"):
        store.execute_local(task_id, lease, **{**arguments, "arguments": {"title": "改名"}}, execute=write)


def test_failed_transaction_leaves_no_business_object_or_success_receipt(client, db, project_id):
    store, args = setup_task(client, db, project_id)
    task = store.create(**args)
    lease = store.claim(task["job_id"], epoch="first")
    def fail_after_write():
        StateManager(db).create_volume(project_id=project_id, volume_number=1, title="应回滚")
        raise RuntimeError("模拟提交前失败")
    with pytest.raises(RuntimeError, match="提交前"):
        store.execute_local(task["job_id"], lease, action_id="a", operation_key="projects.create_volume",
                            arguments={}, revision=1, execute=fail_after_write)
    assert db.query_scalar("SELECT COUNT(*) FROM volumes WHERE project_id=?", (project_id,)) == 0
    assert db.query_scalar("SELECT COUNT(*) FROM workspace_assistant_actions WHERE state='succeeded'") == 0


def test_restart_invalidates_old_executor_and_keeps_task_identity(client, db, project_id):
    store, args = setup_task(client, db, project_id)
    task = store.create(**args)
    task_id = task["job_id"]
    old = store.claim(task_id, epoch="first")
    with pytest.raises(ValueError, match="重复启动"):
        store.claim(task_id, epoch="first")
    assert WorkspaceAssistantStore(db).recover(epoch="second") == [task_id]
    new = store.claim(task_id, epoch="second")
    assert old != new
    with pytest.raises(ValueError, match="失效"):
        store.require_lease(task_id, old)
    store.release(task_id, new, status="paused", reason="作者暂停")
    assert store.create(**args)["job_id"] == task_id


def test_revision_blocks_old_actions_and_does_not_reset_usage(client, db, project_id):
    store, args = setup_task(client, db, project_id)
    task = store.create(**args)
    task_id = task["job_id"]
    lease = store.claim(task_id, epoch="first")
    action = dict(action_id="a", operation_key="projects.create_volume", arguments={}, revision=1)
    store.prepare_action(task_id, lease, **action)
    store.jobs.add_usage(task_id, tokens_delta=15, cost_delta=0.01)
    revised = store.revise(task_id, request_id="edit", content="第四章先别动")
    assert revised["revision"] == 2
    assert store.revise(task_id, request_id="edit", content="第四章先别动")["revision"] == 2
    with pytest.raises(ValueError, match="要求已变化"):
        store.prepare_action(task_id, lease, **action)
    with pytest.raises(ValueError, match="旧版本"):
        store.prepare_action(task_id, lease, **{**action, "revision": 2})
    assert store.get(task_id)["job"]["tokens_used"] == 15


@pytest.mark.parametrize("crash_phase", ["before_commit", "after_commit"])
def test_real_process_termination_preserves_atomic_receipt(client, db, project_id, crash_phase):
    store, args = setup_task(client, db, project_id)
    task = store.create(**args)
    task_id = task["job_id"]
    lease = store.claim(task_id, epoch="child-process")
    script = '''
import sys
from database.connection import Database
from database.workspace_assistant_store import WorkspaceAssistantStore
from database.state_manager import StateManager
db_path, task_id, token, project_id, phase = sys.argv[1:]
database = Database(db_path)
store = WorkspaceAssistantStore(database)
def hold():
    print("ready", flush=True)
    sys.stdin.readline()
def write():
    volume_id = StateManager(database).create_volume(project_id=project_id, volume_number=1, title="volume")
    if phase == "before_commit":
        hold()
    return {"volume_id": volume_id}
store.execute_local(task_id, token, action_id="durable", operation_key="projects.create_volume",
    arguments={"title":"volume"}, revision=1, execute=write)
hold()
'''
    # 只终止本测试创建的隔离子进程，不按端口或进程名杀用户服务。
    process = subprocess.Popen([sys.executable, "-c", script, str(db.path), task_id, lease, project_id, crash_phase],
                               cwd=Path(__file__).parents[1], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        # Future 给读取设置上限，避免子进程异常时测试无限等待。
        with ThreadPoolExecutor(max_workers=1) as pool:
            line = pool.submit(process.stdout.readline)
            try:
                assert line.result(timeout=15).strip() == "ready"
            finally:
                process.kill()
                process.wait(timeout=5)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        process.stdin.close()
        process.stdout.close()
        process.stderr.close()
    expected = int(crash_phase == "after_commit")
    assert db.query_scalar("SELECT COUNT(*) FROM volumes WHERE project_id=?", (project_id,)) == expected
    assert db.query_scalar("SELECT COUNT(*) FROM workspace_assistant_actions WHERE state='succeeded'") == expected
    store.recover(epoch="parent-process")
    resumed = store.claim(task_id, epoch="parent-process")
    def write_once():
        return {"volume_id": StateManager(db).create_volume(project_id=project_id, volume_number=1, title="volume")}
    store.execute_local(task_id, resumed, action_id="durable", operation_key="projects.create_volume",
                        arguments={"title": "volume"}, revision=1, execute=write_once)
    assert db.query_scalar("SELECT COUNT(*) FROM volumes WHERE project_id=?", (project_id,)) == 1
