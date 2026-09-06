"""失败任务从首页待办里划掉（迁移 023 的 ``dismissed_at``）。

## 这组测试防什么

首页「待你处理」的价值全在「这里列的都是还需要我做的事」。`failed` 是终态，
不会自己走掉，而在这之前没有任何接口能让它消失——实机上出现过待办 8 个格子
被两周前 7 条调试失败占满、首页常驻「7 项等你」的状态，真正新来的待办被挤出
`MAX_TASKS` 上限看不见了。

所以这里锁三件事：
- 划掉之后**不再出现在待办里**（这是这个功能唯一的目的）；
- 划掉**不删记录**：状态不变、日志与列表接口照样能翻到（不然运行日志、
  ``agent_runs`` 记账、项目归档全都跟着断）；
- 还在跑的任务**划不掉**，且报错要说清该用暂停还是取消（划掉一条在跑的任务
  只会让用户以为它停了，而它还在花钱）。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from database.connection import Database
from database.job_store import JobNotTerminalError, JobStore
from main import create_app, generate_launch_token
from schemas.jobs import JobStatus
from tests.conftest_db import make_project, make_test_db
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


@pytest.fixture
def db(tmp_path: Path) -> Database:
    value = make_test_db(tmp_path)
    yield value
    value.close()


def _failed_job(store: JobStore, project_id: str) -> str:
    """造一条失败任务。失败必须经 running 到达，状态机不许直接跳。"""
    job = store.create(project_id=project_id, job_type="chapter_generate")
    store.transition(job["job_id"], JobStatus.RUNNING)
    store.transition(
        job["job_id"], JobStatus.FAILED, error_detail="工作流异常：测试用"
    )
    return str(job["job_id"])


class TestJobStoreDismiss:
    def test_dismissed_at_gets_set(self, db: Database) -> None:
        store = JobStore(db)
        job_id = _failed_job(store, make_project(db))
        assert store.get_required(job_id)["dismissed_at"] is None

        store.dismiss(job_id)

        assert store.get_required(job_id)["dismissed_at"]

    def test_status_and_error_detail_survive(self, db: Database) -> None:
        """划掉不是删除：失败原因要留着，运行日志还要显示它。"""
        store = JobStore(db)
        job_id = _failed_job(store, make_project(db))

        store.dismiss(job_id)

        row = store.get_required(job_id)
        assert row["status"] == "failed"
        assert row["error_detail"] == "工作流异常：测试用"

    def test_dismiss_twice_is_idempotent(self, db: Database) -> None:
        """重复点两次「不用管了」不该报错。"""
        store = JobStore(db)
        job_id = _failed_job(store, make_project(db))

        first = store.dismiss(job_id)
        second = store.dismiss(job_id)

        assert second["dismissed_at"] == first["dismissed_at"]

    def test_completed_job_can_be_dismissed(self, db: Database) -> None:
        """终态就行，不限于失败：已完成的任务也可能停在待办里。"""
        store = JobStore(db)
        job = store.create(project_id=make_project(db), job_type="chapter_generate")
        store.transition(job["job_id"], JobStatus.RUNNING)
        store.finish(job["job_id"])

        store.dismiss(job["job_id"])

        assert store.get_required(job["job_id"])["dismissed_at"]

    @pytest.mark.parametrize(
        "status", [JobStatus.PENDING, JobStatus.RUNNING, JobStatus.AWAITING_USER]
    )
    def test_unfinished_job_cannot_be_dismissed(
        self, db: Database, status: JobStatus
    ) -> None:
        """在跑的任务划不掉：那要的是暂停或取消，不是把它从视野里拿走。"""
        store = JobStore(db)
        job = store.create(project_id=make_project(db), job_type="chapter_generate")
        if status is not JobStatus.PENDING:
            store.transition(job["job_id"], JobStatus.RUNNING)
        if status is JobStatus.AWAITING_USER:
            store.transition(job["job_id"], JobStatus.AWAITING_USER)

        with pytest.raises(JobNotTerminalError) as caught:
            store.dismiss(job["job_id"])

        # 规格 23.1：错误要说明可以怎么做，不能只说不行。
        assert "暂停" in str(caught.value)
        assert "取消" in str(caught.value)
        assert store.get_required(job["job_id"])["dismissed_at"] is None


@pytest.fixture
def token() -> str:
    return generate_launch_token()


@pytest.fixture
def client(token: str, temp_data_dir: Path):
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        yield test_client


def _api_failed_job(client: TestClient) -> tuple[str, str]:
    """经真实 app 造一条失败任务，返回 (project_id, job_id)。

    直接拿 app 的 job_store 造，不走工作流：这里要测的是待办过滤与划掉接口，
    让一个真实工作流跑失败会引入模型调用与不确定性。
    """
    created = client.post("/api/projects", json={"title": "划掉测试"})
    assert created.status_code == 201, created.text
    project_id = created.json()["project_id"]

    store = client.app.state.job_store
    job = store.create(project_id=project_id, job_type="chapter_generate")
    store.transition(job["job_id"], JobStatus.RUNNING)
    store.transition(job["job_id"], JobStatus.FAILED, error_detail="工作流异常：测试用")
    return project_id, str(job["job_id"])


class TestDismissApiAndDashboard:
    def test_failed_job_shows_in_pending_until_dismissed(self, client: TestClient) -> None:
        """这条是整个功能的目的：划掉之后待办里就没有它了。"""
        _project_id, job_id = _api_failed_job(client)

        before = client.get("/api/dashboard")
        assert before.status_code == 200, before.text
        assert any(task["ref_id"] == job_id for task in before.json()["tasks"])

        dismissed = client.post(f"/api/jobs/{job_id}/dismiss")
        assert dismissed.status_code == 200, dismissed.text
        assert dismissed.json()["job"]["dismissed_at"]

        after = client.get("/api/dashboard")
        assert after.status_code == 200, after.text
        assert all(task["ref_id"] != job_id for task in after.json()["tasks"])

    def test_dismissed_job_still_listed_by_jobs_api(self, client: TestClient) -> None:
        """划掉只影响待办。任务列表照样能翻到它，否则运行日志就断了。"""
        project_id, job_id = _api_failed_job(client)
        client.post(f"/api/jobs/{job_id}/dismiss")

        listed = client.get("/api/jobs", params={"project_id": project_id})
        assert listed.status_code == 200, listed.text
        found = [item for item in listed.json()["items"] if item["job_id"] == job_id]
        assert len(found) == 1
        assert found[0]["status"] == "failed"
        assert found[0]["error_detail"] == "工作流异常：测试用"

    def test_dismiss_running_job_returns_409_with_actionable_message(
        self, client: TestClient
    ) -> None:
        created = client.post("/api/projects", json={"title": "划掉测试"})
        project_id = created.json()["project_id"]
        store = client.app.state.job_store
        job = store.create(project_id=project_id, job_type="chapter_generate")
        store.transition(job["job_id"], JobStatus.RUNNING)

        response = client.post(f"/api/jobs/{job['job_id']}/dismiss")

        assert response.status_code == 409, response.text
        assert "取消" in response.json()["detail"]

    def test_dismiss_unknown_job_returns_404(self, client: TestClient) -> None:
        response = client.post("/api/jobs/does-not-exist/dismiss")
        assert response.status_code == 404, response.text

    def test_dismiss_requires_launch_token(self, client: TestClient) -> None:
        """待办是项目数据的一部分，这个写接口不为任何理由免鉴权。"""
        _project_id, job_id = _api_failed_job(client)

        response = client.post(
            f"/api/jobs/{job_id}/dismiss", headers={TOKEN_HEADER: "wrong-token"}
        )

        assert response.status_code == 403, response.text
