"""任务节点时间线接口测试（`GET /api/jobs/{id}/node-events`）。

规格依据：第 18.1 节（Agent 中心「当前工作流」）、第 3.6 节（运行记录字段）。

## 这个文件要钉住的东西

1. **时间线是正序的。** 创作日志倒序（最近的在上），时间线从头到尾
   （总编先跑、审校后跑）。方向弄反，因果就读反了。
2. **只有已发生的调用。** 后端没有「计划节点清单」，接口不编一份
   「等待中」的节点出来——设计稿画的 wait 行在真实数据下不存在。
3. **SSE 断了之后这里是唯一的回放来源。** 所以跨请求可重复读，
   且 job 的当前状态（status / current_node）随响应一起给。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from database.connection import Database
from main import create_app, generate_launch_token
from tests.conftest_db import make_chapter, make_job, make_project, make_volume
from tests.test_inspector_api import add_agent_run
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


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


@pytest.fixture
def db(client: TestClient) -> Database:
    return client.app.state.db


@pytest.fixture
def project_id(db: Database) -> str:
    return make_project(db, title="黑焰纪")


@pytest.fixture
def chapter_id(db: Database, project_id: str) -> str:
    volume_id = make_volume(db, project_id)
    return make_chapter(db, project_id, volume_id, number=1, content="林烬走进祠堂。")


def events_of(client: TestClient, job_id: str, **params) -> dict:
    response = client.get(f"/api/jobs/{job_id}/node-events", params=params)
    assert response.status_code == 200, response.text
    return dict(response.json())


class TestEmptyAndMissing:
    def test_unknown_job_is_404(self, client: TestClient) -> None:
        response = client.get("/api/jobs/nope/node-events")
        assert response.status_code == 404
        assert "不存在" in response.json()["detail"]

    def test_job_without_runs_says_why_it_is_empty(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """任务存在但一次调用都没发生（刚创建、还没跑到模型节点）。

        「任务不存在」（404）与「任务还没跑」是两件事，后者要拿回
        任务自身的状态，不能只给一个空列表。
        """
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id, status="pending")

        body = events_of(client, job_id)
        assert body["entries"] == []
        assert body["total_count"] == 0
        assert "还没有产生任何模型调用" in body["message"]
        assert body["job_status"] == "pending"
        assert body["job_type"] == "chapter_generate"


class TestTimelineOrder:
    def test_entries_are_oldest_first(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """时间线正序：总编先跑、写手后跑，倒过来因果就反了。

        插入顺序刻意与时间顺序相反，钉住排序来自 created_at 而不是
        插入顺序。
        """
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_agent_run(db, job_id=job_id, agent_id="prose_writer",
                      node_name="write_prose",
                      capability_slot="creative_longform",
                      created_at="2026-08-26T10:05:00+00:00")
        add_agent_run(db, job_id=job_id, agent_id="outline_director",
                      node_name="plan_chapter",
                      capability_slot="planning_reasoning",
                      created_at="2026-08-26T10:01:00+00:00")

        body = events_of(client, job_id)
        assert [entry["node_name"] for entry in body["entries"]] == [
            "plan_chapter", "write_prose",
        ]

    def test_only_this_job(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """同一章可以有多个任务（生成过又润色过），时间线只属于一个。"""
        mine, _ = make_job(db, project_id, chapter_id=chapter_id)
        theirs, _ = make_job(db, project_id, chapter_id=chapter_id,
                             job_type="selection_polish")
        add_agent_run(db, job_id=mine, agent_id="prose_writer",
                      capability_slot="creative_longform")
        add_agent_run(db, job_id=theirs, agent_id="prose_writer",
                      capability_slot="creative_longform")

        assert events_of(client, mine)["total_count"] == 1
        assert events_of(client, theirs)["total_count"] == 1


class TestRealFieldsOnly:
    def test_agent_chinese_name_latency_and_wire_model_are_reported(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """时间线一行 = 中文名 + 节点 + 耗时 + wire 模型，全部来自记录。"""
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_agent_run(db, job_id=job_id, agent_id="prose_writer",
                      node_name="write_prose",
                      capability_slot="creative_longform", latency_ms=9800)

        entry = events_of(client, job_id)["entries"][0]
        # 中文名来自 003 种子行；只断言「不是 id」，不写死具体中文。
        assert entry["agent_name"] != "prose_writer"
        assert entry["agent_name"].strip() != ""
        assert entry["node_name"] == "write_prose"
        assert entry["latency_ms"] == 9800
        assert entry["model_name"] == "wire-model-a"

    def test_failed_run_keeps_its_error(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """失败的调用留在时间线上并带原因——它是执行历史的一部分。

        把失败行藏掉，时间线会显示「一路成功然后停了」，用户查不出停在哪。
        """
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id, status="failed")
        add_agent_run(db, job_id=job_id, status="ok",
                      created_at="2026-08-26T10:01:00+00:00")
        add_agent_run(db, job_id=job_id, status="model_error",
                      error_type="upstream_5xx", error_detail="上游服务暂时不可用",
                      created_at="2026-08-26T10:02:00+00:00")

        body = events_of(client, job_id)
        failed = body["entries"][1]
        assert failed["succeeded"] is False
        assert failed["error_type"] == "upstream_5xx"
        assert "1 次未成功" in body["message"]

    def test_current_node_and_status_come_from_the_job_row(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """「正在跑哪个节点」由 jobs 行给出。

        运行中的节点还没有 agent_runs 记录（记录在调用结束时落库），
        前端画「正在执行」那一行只能靠 current_node。
        """
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id, status="running")
        db.execute(
            "UPDATE jobs SET current_node = 'review_editorial' WHERE job_id = ?",
            (job_id,),
        )

        body = events_of(client, job_id)
        assert body["job_status"] == "running"
        assert body["current_node"] == "review_editorial"

    def test_output_payload_and_evidence_are_not_returned(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """列表接口不带输出正文与证据（规格 19.3、几万字的体积）。"""
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_agent_run(db, job_id=job_id)
        db.execute(
            "UPDATE agent_runs SET output_payload = ?, evidence = ?",
            ("这里是几万字的输出", "这里是证据"),
        )

        entry = events_of(client, job_id)["entries"][0]
        assert "output_payload" not in entry
        assert "evidence" not in entry


class TestTruncation:
    def test_truncated_is_reported_and_total_is_full(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        for _ in range(4):
            add_agent_run(db, job_id=job_id)

        body = events_of(client, job_id, limit=2)
        assert len(body["entries"]) == 2
        assert body["total_count"] == 4
        assert body["truncated"] is True
        assert events_of(client, job_id, limit=10)["truncated"] is False


class TestAuth:
    def test_requires_launch_token(self, temp_data_dir: Path) -> None:
        """规格 19.2：前端所有请求必须携带启动令牌。"""
        paths = RuntimePaths.resolve(str(temp_data_dir))
        app = create_app(launch_token=generate_launch_token(), paths=paths)
        with TestClient(app) as bare:
            assert bare.get("/api/jobs/x/node-events").status_code == 401
