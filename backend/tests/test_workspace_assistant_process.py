"""真实终止自建隔离进程，再从原审批和原检查点恢复。"""

import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import time

import httpx
import pytest


ROOT = Path(__file__).resolve().parents[2]


def stop_process(process):
    """Windows 虚拟环境的启动器有子进程，必须一同结束才是真正重启。"""
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, check=False)
    else:
        process.kill()
    process.wait(timeout=10)


def test_c03_real_process_restart_during_approval(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    directory = tmp_path / "assistant-process"
    directory.mkdir()
    processes = []
    client = httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"X-Novel-OS-Token": "isolated-workspace-assistant"}, timeout=10)
    output = (directory / "server.log").open("w", encoding="utf-8")

    def start():
        (directory / "harness.json").unlink(missing_ok=True)
        process = subprocess.Popen([sys.executable, str(ROOT / "scripts/e2e/workspace_assistant_harness.py"),
            "--directory", str(directory), "--port", str(port)], cwd=ROOT, env=os.environ.copy(), stdout=output, stderr=output,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        processes.append(process)
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            assert process.poll() is None, (directory / "server.log").read_text(encoding="utf-8")
            try:
                if (directory / "harness.json").exists() and client.get("/api/chat/sessions", params={"project_id": json.loads((directory / "harness.json").read_text())["project_id"], "mode": "chat"}).status_code == 200:
                    return process
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        raise AssertionError("隔离服务未启动")

    def wait_status(url, status):
        for _ in range(600):
            data = client.get(url).json()
            if data["status"] == status:
                return data
            time.sleep(0.05)
        raise AssertionError(data)

    try:
        first = start()
        ids = json.loads((directory / "harness.json").read_text())
        session = ids["session_id"]
        prefix = f"/api/chat/sessions/{session}"
        response = client.post(prefix + "/tasks", json={"request_id": "restart-one", "content": "按资料提出候选设定", "requested_action": "execute"})
        assert response.status_code == 202, response.text
        task_id = response.json()["task_id"]
        wait_status(prefix + "/tasks/" + task_id, "awaiting_user")
        cards = client.get(prefix + "/messages").json()[-1]["cards"]
        request_id = cards[0]["request_id"]
        stop_process(first)
        start()
        assert client.get(prefix + "/tasks/" + task_id).json()["status"] == "awaiting_user"
        assert client.get(prefix + "/messages").json()[-1]["cards"][0]["request_id"] == request_id
        assert client.post(f"/api/chat/actions/{request_id}/confirm").status_code == 200
        assert client.post("/api/chat/actions/execute", json={"request_id": request_id}).json()["status"] == "completed"
        done = wait_status(prefix + "/tasks/" + task_id, "completed")
        assert done["usage"]["calls"] == 2
        messages = client.get(prefix + "/messages").json()
        assert sum(message["role"] == "user" for message in messages) == 1
        assert client.post(prefix + "/tasks/" + task_id + "/resume").json()["status"] == "completed"
    finally:
        for process in processes:
            stop_process(process)
        output.close()
        client.close()


class IsolatedProcess:
    def __init__(self, directory, *arguments):
        self.directory = directory
        directory.mkdir()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.arguments = arguments
        self.processes = []
        self.output = (directory / "server.log").open("w", encoding="utf-8")
        self.client = httpx.Client(base_url=f"http://127.0.0.1:{self.port}", timeout=12,
            headers={"X-Novel-OS-Token": "isolated-workspace-assistant"})

    def start(self):
        (self.directory / "harness.json").unlink(missing_ok=True)
        process = subprocess.Popen([sys.executable, str(ROOT / "scripts/e2e/workspace_assistant_harness.py"),
            "--directory", str(self.directory), "--port", str(self.port), *self.arguments],
            cwd=ROOT, env=os.environ.copy(), stdout=self.output, stderr=self.output,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        self.processes.append(process)
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            assert process.poll() is None, (self.directory / "server.log").read_text(encoding="utf-8", errors="replace")
            try:
                if (self.directory / "harness.json").exists():
                    self.ids = json.loads((self.directory / "harness.json").read_text())
                    self.prefix = f"/api/chat/sessions/{self.ids['session_id']}/tasks"
                    if self.client.get(self.prefix).status_code == 200:
                        return process
            except httpx.HTTPError:
                pass
            time.sleep(0.05)
        raise AssertionError("隔离进程未就绪")

    def task(self):
        try:
            response = self.client.post(self.prefix, json={"request_id": "original-request", "content": "执行隔离恢复场景", "requested_action": "execute"})
            assert response.status_code == 202, response.text
            self.task_id = response.json()["task_id"]
        except httpx.RemoteProtocolError:
            # 故障点可能先于 202 送达；请求凭据必须已经持久化，不能新建任务补救。
            self.task_id = self.scalar("SELECT job_id FROM workspace_assistant_tasks WHERE request_id='original-request'")
        return self.task_id

    def wait(self, statuses):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            task = self.client.get(self.prefix + "/" + self.task_id).json()
            if task["status"] in statuses:
                return task
            time.sleep(0.05)
        raise AssertionError(task)

    def scalar(self, sql, params=()):
        connection = sqlite3.connect((self.directory / "novel_os.db").resolve().as_uri() + "?mode=ro", uri=True)
        try:
            return connection.execute(sql, params).fetchone()[0]
        finally:
            connection.close()

    def close(self):
        for process in self.processes:
            stop_process(process)
        self.client.close()
        self.output.close()


@pytest.mark.parametrize("fault", ["after-business", "after-receipt"])
@pytest.mark.parametrize("fault_after", [2, 4])
def test_real_process_restart_during_four_writes(tmp_path, fault, fault_after):
    harness = IsolatedProcess(tmp_path / fault, "--scenario", "writes", "--fault", fault, "--fault-after", str(fault_after))
    try:
        first = harness.start()
        harness.task()
        assert first.wait(timeout=30) == 86
        assert harness.scalar("SELECT COUNT(*) FROM chapters") == fault_after
        harness.start()
        recovered = harness.client.get(harness.prefix + "/" + harness.task_id).json()
        assert recovered["status"] == "paused"
        response = harness.client.post(harness.prefix + "/" + harness.task_id + "/resume")
        assert response.status_code == 200, response.text
        result = harness.wait({"completed", "failed", "paused"})
        assert result["status"] == "completed", result
        assert result["usage"]["calls"] == 3
        assert harness.scalar("SELECT COUNT(*) FROM chapters") == 4
        assert harness.scalar("SELECT COUNT(DISTINCT title) FROM chapters") == 4
        assert harness.scalar("SELECT COUNT(*) FROM workspace_assistant_tasks") == 1
        assert harness.scalar("SELECT COUNT(*) FROM chat_messages WHERE role='user'") == 1
        assert harness.client.post(harness.prefix + "/" + harness.task_id + "/resume").json()["status"] == "completed"
    finally:
        harness.close()


def test_real_process_child_receipt_is_reused_after_launch_response_loss(tmp_path):
    harness = IsolatedProcess(tmp_path / "child-launch", "--scenario", "delegation", "--fault", "after-child")
    try:
        first = harness.start()
        harness.task()
        assert first.wait(timeout=30) == 86
        child_id = (harness.directory / "fault-fired").read_text(encoding="utf-8")
        assert harness.scalar("SELECT COUNT(*) FROM workspace_assistant_dependencies") == 1
        harness.start()
        assert harness.client.get(harness.prefix + "/" + harness.task_id).json()["status"] == "paused"
        harness.client.post(harness.prefix + "/" + harness.task_id + "/resume").raise_for_status()
        result = harness.wait({"awaiting_user", "paused", "failed"})
        assert result["status"] != "completed"
        assert harness.scalar("SELECT COUNT(*) FROM workspace_assistant_dependencies") == 1
        assert harness.scalar("SELECT child_job_id FROM workspace_assistant_dependencies") == child_id
        assert harness.scalar("SELECT COUNT(*) FROM jobs WHERE job_type!='chat_message'") == 1
    finally:
        harness.close()


def test_real_process_restore_rejects_inflight_model_and_restart_does_not_auto_call(tmp_path):
    harness = IsolatedProcess(tmp_path / "restore-inflight", "--fault", "block-model")
    try:
        first = harness.start()
        backup = harness.client.post("/api/backups", json={"label": "隔离恢复点"})
        backup.raise_for_status()
        harness.task()
        deadline = time.monotonic() + 15
        while not (harness.directory / "model-entered").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert (harness.directory / "model-entered").exists()
        response = harness.client.post(f"/api/backups/{backup.json()['backup_id']}/restore")
        assert response.status_code == 409, response.text
        stop_process(first)
        harness.start()
        result = harness.client.get(harness.prefix + "/" + harness.task_id).json()
        assert result["status"] == "paused"
        assert result["usage"]["calls"] == 1
        assert harness.scalar("SELECT COUNT(*) FROM chat_messages WHERE role='assistant'") == 0
    finally:
        harness.close()
