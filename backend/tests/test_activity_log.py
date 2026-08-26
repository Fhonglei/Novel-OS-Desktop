"""章节创作日志接口测试。

规格依据：第 18.1 节（底部控制台运行日志）、第 3.6 节（运行记录字段）。

## 这个文件要钉住的东西

**日志只报记录在案的事实。** 设计稿上那一列写着「伏笔检查完成，发现 1 条
可回收伏笔」——那种结论出自 Agent 的结构化输出，而列表接口不返回它
（规格 19.3）。所以断言集中在「谁跑的、成没成、用了多久」这些确实存在的
字段上，并且**四种状态要说成四句不同的话**：设计稿上全是绿对勾，
而 schema_error 与 model_error 对用户意味着完全不同的下一步。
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


def log_of(client: TestClient, chapter_id: str, **params) -> dict:
    response = client.get(f"/api/chapters/{chapter_id}/activity-log", params=params)
    assert response.status_code == 200, response.text
    return dict(response.json())


class TestEmptyStates:
    def test_no_runs_says_why_it_is_empty_and_what_to_do(
        self, client: TestClient, chapter_id: str
    ) -> None:
        """0 条不能只说「没有日志」。

        用户分不清「功能没接」与「还没跑过」，前者是缺陷后者是事实。
        """
        body = log_of(client, chapter_id)
        assert body["entries"] == []
        assert body["total_count"] == 0
        assert "章节生成向导" in body["message"]

    def test_filtered_to_zero_is_not_the_same_as_no_runs(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """筛出 0 条与一条都没有是两件事，文案必须不同。"""
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_agent_run(db, job_id=job_id, status="ok")

        body = log_of(client, chapter_id, status="model_error")
        assert body["entries"] == []
        # 总数仍然报出来，否则用户会以为整章的记录都没了。
        assert body["total_count"] == 1
        assert "调用失败" in body["message"]
        assert "章节生成向导" not in body["message"]

    def test_unknown_chapter_is_404(self, client: TestClient) -> None:
        response = client.get("/api/chapters/nope/activity-log")
        assert response.status_code == 404


class TestOrderingAndScope:
    def test_entries_are_newest_first(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_agent_run(db, job_id=job_id, agent_id="outline_director",
                      capability_slot="planning_reasoning",
                      created_at="2026-08-21T13:42:00+00:00")
        add_agent_run(db, job_id=job_id, agent_id="prose_writer",
                      capability_slot="creative_longform",
                      created_at="2026-08-21T13:45:00+00:00")

        body = log_of(client, chapter_id)
        assert [e["agent_id"] for e in body["entries"]] == [
            "prose_writer", "outline_director",
        ]

    def test_only_this_chapter(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        # 同一卷下加第二章。另建一卷会撞 volumes(project_id, volume_number) 的唯一约束。
        volume_id = str(db.query_scalar(
            "SELECT volume_id FROM chapters WHERE chapter_id = ?", (chapter_id,)
        ))
        other = make_chapter(db, project_id, volume_id, number=2, content="第二章")
        mine, _ = make_job(db, project_id, chapter_id=chapter_id)
        theirs, _ = make_job(db, project_id, chapter_id=other)
        add_agent_run(db, job_id=mine, agent_id="prose_writer",
                      capability_slot="creative_longform")
        add_agent_run(db, job_id=theirs, agent_id="prose_writer",
                      capability_slot="creative_longform")

        assert log_of(client, chapter_id)["total_count"] == 1
        assert log_of(client, other)["total_count"] == 1

    def test_runs_without_a_job_are_not_in_any_chapter_log(
        self, client: TestClient, db: Database, chapter_id: str
    ) -> None:
        """没有 job 的调用不属于任何一章。

        对话模式里的意图分发就是这一类。它出现在用量统计里（那是按项目算的），
        但不该出现在某一章的创作日志里——它不是这一章创作过程的一部分。
        """
        add_agent_run(db, job_id=None, agent_id="intent_dispatcher",
                      capability_slot="conversation_reasoning")
        assert log_of(client, chapter_id)["total_count"] == 0


class TestStatusIsNotAllGreen:
    """设计稿上创作日志那一列全是绿对勾，实际有四态。"""

    @pytest.mark.parametrize(
        ("status", "label"),
        [
            ("ok", "成功"),
            ("schema_error", "输出不合契约"),
            ("model_error", "调用失败"),
            ("blocked", "被拦下"),
        ],
    )
    def test_each_status_gets_its_own_wording(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str,
        status: str, label: str,
    ) -> None:
        """四态说成四句不同的话。

        schema_error 是「模型回了东西但不合契约」（该重试或改 prompt），
        model_error 是「调用本身失败」（该看网络与配置）。合并成一个「失败」
        会让用户不知道下一步做什么。
        """
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_agent_run(db, job_id=job_id, status=status)

        entry = log_of(client, chapter_id)["entries"][0]
        assert entry["status"] == status
        assert entry["status_label"] == label
        assert entry["succeeded"] is (status == "ok")

    def test_message_counts_failures(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_agent_run(db, job_id=job_id, status="ok")
        add_agent_run(db, job_id=job_id, status="model_error")
        add_agent_run(db, job_id=job_id, status="schema_error")

        body = log_of(client, chapter_id)
        assert "共 3 条" in body["message"]
        assert "2 条未成功" in body["message"]

    def test_all_ok_says_so(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_agent_run(db, job_id=job_id, status="ok")
        assert "全部成功" in log_of(client, chapter_id)["message"]


class TestAgentIdentity:
    def test_agent_chinese_name_and_group_come_from_the_agents_table(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """日志上要显示中文名，不是 agent_id。

        用量统计那边显示 agent_id 是对的（它是账单，要能对上配置），
        但创作日志是给人读的——「prose_writer」读不出「这是写正文的」。
        """
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_agent_run(db, job_id=job_id, agent_id="prose_writer",
                      capability_slot="creative_longform")

        entry = log_of(client, chapter_id)["entries"][0]
        # 种子行的中文名由 003_seed_agents.sql 提供，这里只断言「不是 id」。
        assert entry["agent_name"] != "prose_writer"
        assert entry["agent_name"].strip() != ""
        assert entry["agent_group"] == "writing"
        assert entry["agent_group_label"] == "写作"

    def test_missing_agent_row_falls_back_to_the_id(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """JOIN 不到名字时回落到 agent_id，而不是留空。

        一条没有主体的日志读不出任何意义。
        """
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_agent_run(db, job_id=job_id, agent_id="prose_writer",
                      capability_slot="creative_longform")
        # `agents` 有外键约束，删不掉那一行；把名字置空等价地让 JOIN 落空。
        db.execute("UPDATE agents SET agent_name = '' WHERE agent_id = 'prose_writer'")

        entry = log_of(client, chapter_id)["entries"][0]
        assert entry["agent_name"] == "prose_writer"

    def test_model_wire_id_is_reported(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """显示实际发给上游的 wire model ID（原则 15、16）。

        用户要能回答「这一段是哪个模型写的」。
        """
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_agent_run(db, job_id=job_id)

        entry = log_of(client, chapter_id)["entries"][0]
        # add_agent_run 用的占位串。断言字段被如实带出来，不关心具体值。
        assert entry["model_name"] == "wire-model-a"
        assert entry["provider"] == "openai_compatible"


class TestFilteringAndTruncation:
    def test_counts_by_status_covers_all_records_not_just_this_page(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """筛选器上的数字必须是总数。

        拿已截断的列表去数，得到的是「这一页有几条」——而筛选器旁边写的
        数字，用户理解成「一共有几条」。
        """
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        for _ in range(5):
            add_agent_run(db, job_id=job_id, status="ok")
        for _ in range(2):
            add_agent_run(db, job_id=job_id, status="model_error")

        body = log_of(client, chapter_id, limit=3)
        assert len(body["entries"]) == 3
        assert body["counts_by_status"] == {"ok": 5, "model_error": 2}
        assert body["total_count"] == 7

    def test_truncated_is_reported(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """截断了要说出来，否则用户以为这就是全部。"""
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        for _ in range(4):
            add_agent_run(db, job_id=job_id)

        assert log_of(client, chapter_id, limit=2)["truncated"] is True
        assert log_of(client, chapter_id, limit=10)["truncated"] is False

    def test_status_filter_narrows_the_list(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_agent_run(db, job_id=job_id, status="ok")
        add_agent_run(db, job_id=job_id, status="model_error")

        body = log_of(client, chapter_id, status="model_error")
        assert len(body["entries"]) == 1
        assert body["entries"][0]["status"] == "model_error"

    def test_truncation_flag_accounts_for_the_filter(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """带筛选时按该状态的条数判断截断。

        拿全量总数去比会误报：整章 10 条、失败只有 1 条时，
        `limit=1&status=model_error` 已经给全了，却会被报成截断。
        """
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        for _ in range(9):
            add_agent_run(db, job_id=job_id, status="ok")
        add_agent_run(db, job_id=job_id, status="model_error")

        body = log_of(client, chapter_id, status="model_error", limit=1)
        assert len(body["entries"]) == 1
        assert body["truncated"] is False

    def test_unknown_status_is_400_not_silently_ignored(
        self, client: TestClient, chapter_id: str
    ) -> None:
        """「筛选没生效」比「参数错了」难查得多。"""
        response = client.get(
            f"/api/chapters/{chapter_id}/activity-log", params={"status": "nope"}
        )
        assert response.status_code == 400
        assert "可选值" in response.json()["detail"]


class TestPayloadIsNotLeaked:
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

        entry = log_of(client, chapter_id)["entries"][0]
        assert "output_payload" not in entry
        assert "evidence" not in entry
        assert "这里是几万字的输出" not in str(entry)


class TestAuth:
    def test_requires_launch_token(self, chapter_id: str, temp_data_dir: Path) -> None:
        """规格 19.2：前端所有请求必须携带启动令牌。"""
        paths = RuntimePaths.resolve(str(temp_data_dir))
        app = create_app(launch_token=generate_launch_token(), paths=paths)
        with TestClient(app) as bare:
            assert bare.get(
                f"/api/chapters/{chapter_id}/activity-log"
            ).status_code == 401
