"""右栏审校面板与控制台用量接口测试。

规格依据：第 18.1 节（右栏面板、底部控制台）、第 8.1 节第 10-12 步、
第 7.1 节（伏笔到期）、第 16 章第 8 项（健康报告）、第 19.2 节（令牌）。

## 这批测试真正要钉住的东西

不是「接口返回 200」，而是**空结果不会被说成错误的事实**：

- 审校过、没问题  ≠  还没审校过
- 统计到 0 次调用 ≠  功能没接
- 金额为 0        ≠  这次不花钱（可能只是没配价格）

这三组混淆每一个都会让用户做出错误决定，所以每一组都有独立断言。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from database.connection import Database
from database.state_manager import new_id, utcnow_iso
from main import create_app, generate_launch_token
from tests.conftest_db import make_asset, make_chapter, make_job, make_project, make_volume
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


def add_finding(
    db: Database,
    *,
    job_id: str,
    chapter_id: str,
    source_agent: str = "reviewer_reader",
    category: str = "logic",
    severity: str = "major",
    description: str = "这里的动机没有交代",
    resolved: int = 0,
    auto_fixable: int = 0,
    revision_round: int = 0,
) -> str:
    finding_id = new_id()
    db.execute(
        """
        INSERT INTO findings
            (finding_id, job_id, chapter_id, source_agent, category, severity,
             description, auto_fixable, resolved, revision_round, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (finding_id, job_id, chapter_id, source_agent, category, severity,
         description, auto_fixable, resolved, revision_round, utcnow_iso()),
    )
    return finding_id


def add_agent_run(
    db: Database,
    *,
    agent_id: str = "reviewer_reader",
    job_id: str | None = None,
    node_name: str | None = None,
    capability_slot: str = "review_reasoning",
    input_tokens: int = 1200,
    output_tokens: int = 340,
    cost: float = 0.021,
    latency_ms: int = 800,
    status: str = "ok",
    error_type: str | None = None,
    error_detail: str | None = None,
    created_at: str | None = None,
) -> str:
    """写一条 agent_runs。

    `model_name` 用占位串而不是真实模型名：架构守卫会扫全库的真实模型名
    字面量（规格最高原则 15），测试文件也在扫描范围内。
    """
    run_id = new_id()
    db.execute(
        """
        INSERT INTO agent_runs
            (run_id, job_id, agent_id, node_name, contract_version, schema_version,
             prompt_version, provider, model_name, capability_slot,
             input_tokens, output_tokens, cached_tokens, cost, latency_ms,
             status, error_type, error_detail, retry_count, created_at)
        VALUES (?, ?, ?, ?, '1', '1', 'v1', 'openai_compatible', 'wire-model-a', ?,
                ?, ?, 0, ?, ?, ?, ?, ?, 0, ?)
        """,
        (run_id, job_id, agent_id, node_name, capability_slot, input_tokens,
         output_tokens, cost, latency_ms, status, error_type, error_detail,
         created_at or utcnow_iso()),
    )
    return run_id


def bind_slot(db: Database, slot: str) -> None:
    """给某个能力槽位绑一个模型配置，用于验证降级提示。

    provider 与 model_config 都用占位值：这里只关心「绑了没绑」，
    不关心具体绑的是什么。
    """
    provider_id = new_id()
    config_id = new_id()
    now = utcnow_iso()
    db.execute(
        """
        INSERT INTO model_providers
            (provider_id, provider_type, display_name, base_url, created_at, updated_at)
        VALUES (?, 'openai_compatible', '测试供应商', 'https://example.invalid', ?, ?)
        """,
        (provider_id, now, now),
    )
    db.execute(
        """
        INSERT INTO model_configs
            (model_config_id, provider_id, model_name, display_name,
             context_window, created_at, updated_at)
        VALUES (?, ?, 'wire-model-a', '测试模型', 128000, ?, ?)
        """,
        (config_id, provider_id, now, now),
    )
    db.execute(
        "UPDATE capability_bindings SET model_config_id = ?, updated_at = ? WHERE capability_slot = ?",
        (config_id, now, slot),
    )


# ============================================================================
# 令牌
# ============================================================================


class TestEndpointsRequireToken:
    """规格 19.2：新增接口同样必须校验启动令牌。

    一个漏校验的只读接口就足以让本地任意进程读出用户的全部审校意见
    与用量账单。
    """

    @pytest.mark.parametrize("path", [
        "/api/chapters/x/findings",
        "/api/chapters/x/review",
        "/api/chapters/x/ai-style",
        "/api/projects/x/foreshadow-reminders",
        "/api/projects/x/story-health",
        "/api/usage/summary",
    ])
    def test_missing_token_is_rejected(
        self, token: str, temp_data_dir: Path, path: str
    ) -> None:
        """用不带令牌头的裸客户端，而不是把头置空。

        `client` 夹具已经在 session 上设了令牌头，传 `headers={...: ""}`
        只是覆盖成空串，中间件可能仍按「带了头」处理——那样这条测试
        就变成了永远通过的空壳。
        """
        paths = RuntimePaths.resolve(str(temp_data_dir))
        app = create_app(launch_token=token, paths=paths)
        with TestClient(app) as bare_client:
            response = bare_client.get(path)
        assert response.status_code == 401, response.text


# ============================================================================
# 审校意见
# ============================================================================


class TestChapterFindings:
    @pytest.mark.parametrize("severities,expected", [
        (["blocker", "major", "minor"], 6.5),
        (["blocker"] * 5, 0.0),
    ])
    def test_review_score_matches_disclosed_counts_and_excludes_resolved(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str,
        severities: list[str], expected: float,
    ) -> None:
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        for severity in severities:
            add_finding(db, job_id=job_id, chapter_id=chapter_id, severity=severity)
        add_finding(db, job_id=job_id, chapter_id=chapter_id, severity="blocker", resolved=1)
        response = client.get(f"/api/chapters/{chapter_id}/review-report")
        assert response.status_code == 200
        report = response.json()
        assert report["overall"] == expected
        assert report["blocker_count"] == severities.count("blocker")
        assert next(item for item in report["dimensions"] if item["category"] == "logic")["score"] == expected
        assert "不是质量判断" in report["score_basis"]

    def test_unknown_chapter_returns_404_in_chinese(self, client: TestClient) -> None:
        response = client.get("/api/chapters/not-exist/findings")
        assert response.status_code == 404
        assert "不存在" in response.json()["detail"]

    def test_no_run_and_no_findings_are_distinguished(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """这条是本文件最重要的断言之一。

        「没跑过」和「跑过但没问题」在数组上都是空，但对用户意味着
        完全相反的两件事：前者是「你还有一步没做」，后者是「可以提交了」。
        """
        # 还没有任何 job：属于「没跑过」。
        before = client.get(f"/api/chapters/{chapter_id}/findings").json()
        assert before["has_any_run"] is False
        assert before["items"] == []
        assert "暂无完整审校记录" in before["message"]

        # 跑过一轮但没有意见：属于「跑过、没问题」。
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        pending = client.get(f"/api/chapters/{chapter_id}/findings").json()
        assert pending["has_any_run"] is False
        db.execute(
            "INSERT INTO finding_review_rounds (review_id, job_id, chapter_id, completed_at) VALUES (?, ?, ?, ?)",
            (new_id(), job_id, chapter_id, utcnow_iso()),
        )
        after = client.get(f"/api/chapters/{chapter_id}/findings").json()
        assert after["has_any_run"] is True
        assert after["items"] == []
        assert "没有待处理意见" in after["message"]
        report = client.get(f"/api/chapters/{chapter_id}/review-report").json()
        assert report["has_any_run"] is True
        assert report["overall"] == 10.0
        assert "没有待处理意见" in report["message"]

    @pytest.mark.parametrize("status,node_name", [
        ("failed", "review_editorial"), ("completed", "quality_gate_blueprint"),
    ])
    def test_job_without_review_result_does_not_claim_a_clean_chapter(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str,
        status: str, node_name: str,
    ) -> None:
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id, status=status)
        db.execute("UPDATE jobs SET current_node = ? WHERE job_id = ?", (node_name, job_id))
        if status == "failed":
            add_agent_run(db, job_id=job_id, status="model_error", error_detail="测试审校失败")
        for suffix in ("findings", "review-report", "finding-matrix"):
            body = client.get(f"/api/chapters/{chapter_id}/{suffix}").json()
            assert body["has_any_run"] is False
            assert "暂无完整审校记录" in body["message"]
            if suffix == "review-report":
                assert body["overall"] is None and body["stars"] is None
            if suffix == "finding-matrix":
                assert all(not item["checked"] for item in body["category_status"])
        perspectives = client.get(f"/api/chapters/{chapter_id}/review").json()
        assert all(not item["has_run"] for item in perspectives["perspectives"])

    def test_aggregates_across_multiple_jobs(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """一章多轮运行的意见必须都在。

        只取最后一个 job 会漏掉前几轮未解决的意见——那正是用户还没处理的。
        """
        first_job, _ = make_job(db, project_id, chapter_id=chapter_id)
        second_job, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_finding(db, job_id=first_job, chapter_id=chapter_id, severity="minor")
        add_finding(db, job_id=second_job, chapter_id=chapter_id, severity="blocker")

        body = client.get(f"/api/chapters/{chapter_id}/findings").json()
        assert len(body["items"]) == 2
        # blocker 排最前：它会挡住提交。
        assert body["items"][0]["severity"] == "blocker"
        assert body["by_severity"] == {"blocker": 1, "major": 0, "minor": 1}
        assert "阻塞项" in body["message"]

    def test_resolved_findings_are_hidden_by_default(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """已处理的意见默认不出现，否则用户会反复确认同一条。"""
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_finding(db, job_id=job_id, chapter_id=chapter_id, resolved=1)

        hidden = client.get(f"/api/chapters/{chapter_id}/findings").json()
        assert hidden["items"] == []
        assert hidden["has_any_run"] is True

        shown = client.get(
            f"/api/chapters/{chapter_id}/findings", params={"include_resolved": True}
        ).json()
        assert len(shown["items"]) == 1
        assert shown["items"][0]["resolved"] is True

    def test_category_filter(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_finding(db, job_id=job_id, chapter_id=chapter_id, category="logic")
        add_finding(db, job_id=job_id, chapter_id=chapter_id, category="pacing")

        body = client.get(
            f"/api/chapters/{chapter_id}/findings", params={"category": "pacing"}
        ).json()
        assert [item["category"] for item in body["items"]] == ["pacing"]


class TestThreePerspectiveReview:
    def test_three_perspectives_always_present(
        self, client: TestClient, chapter_id: str
    ) -> None:
        """三个视角固定返回。少一项会让用户以为界面坏了。"""
        body = client.get(f"/api/chapters/{chapter_id}/review").json()
        assert [item["agent_id"] for item in body["perspectives"]] == [
            "reviewer_reader", "reviewer_professional", "reviewer_editor",
        ]
        assert all(item["has_run"] is False for item in body["perspectives"])
        assert "都还没完成" in body["message"]

    def test_has_run_comes_from_current_review_provenance_not_findings(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """审校通过时意见为空，但「跑过」必须仍为真。

        用「有没有意见」判断「跑没跑过」会把审校通过显示成没审校，
        用户于是又跑一遍——白花一次钱。
        """
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_agent_run(db, agent_id="reviewer_reader", job_id=job_id)
        # 独立调用没有绑定稿件版本，不能冒充当前候选已完成。
        before = client.get(f"/api/chapters/{chapter_id}/review").json()
        assert all(not item["has_run"] for item in before["perspectives"])
        from database.state_manager import StateManager
        from services.workflow_finding_writer import WorkflowFindingWriter

        WorkflowFindingWriter(StateManager(db)).record_review(
            project_id=project_id, chapter_id=chapter_id, job_id=job_id,
            review_batch_id="读者空轮", selected_candidate_id="候选 A", prose_draft="被检查的稿件",
            revision_round=0, review_round=0, findings=[], checked_sources=["reviewer_reader"],
        )

        body = client.get(f"/api/chapters/{chapter_id}/review").json()
        reader = next(p for p in body["perspectives"] if p["agent_id"] == "reviewer_reader")
        assert reader["has_run"] is True
        assert reader["items"] == []
        assert "没有提出待处理意见" in body["message"]

    def test_findings_are_split_by_source_agent(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_agent_run(db, agent_id="reviewer_editor", job_id=job_id)
        add_finding(
            db, job_id=job_id, chapter_id=chapter_id,
            source_agent="reviewer_editor", category="style",
            description="连续三段都用了同一个句式",
        )

        body = client.get(f"/api/chapters/{chapter_id}/review").json()
        by_agent = {p["agent_id"]: p for p in body["perspectives"]}
        assert len(by_agent["reviewer_editor"]["items"]) == 1
        assert by_agent["reviewer_reader"]["items"] == []
        assert by_agent["reviewer_editor"]["has_run"] is False
        assert "版本来源未记录" in body["message"]


class TestAiStyleFindings:
    def test_unbound_slot_is_reported_as_degraded(
        self, client: TestClient, chapter_id: str
    ) -> None:
        """`ai_style_detection` 是可选槽位（规格 3.1）。

        未绑定必须说成降级，不能说成「没有 AI 味问题」——
        后者是在陈述一个没有依据的结论。
        """
        body = client.get(f"/api/chapters/{chapter_id}/ai-style").json()
        assert body["slot_bound"] is False
        assert "无需绑定模型" in body["message"]
        assert "不代表当前稿已检查" in body["message"]
        assert "不产出整改项" not in body["message"]

    def test_bound_slot_with_no_findings_says_checked(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        bind_slot(db, "ai_style_detection")
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        before = client.get(f"/api/chapters/{chapter_id}/ai-style").json()
        assert "不代表当前稿已检查" in before["message"]
        add_agent_run(db, agent_id="ai_style_detector", node_name="manual_style_diagnosis", capability_slot="ai_style_detection")
        manual = client.get(f"/api/chapters/{chapter_id}/ai-style").json()
        assert manual["message"] == before["message"] and manual["items"] == []
        add_agent_run(db, job_id=job_id, agent_id="ai_style_detector", capability_slot="ai_style_detection")

        body = client.get(f"/api/chapters/{chapter_id}/ai-style").json()
        assert body["slot_bound"] is True
        assert "不代表当前稿已检查" in body["message"]
        assert "没有发现 AI 味问题" not in body["message"]
        assert "可选文风诊断" in body["message"]

    def test_auto_fixable_count(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        bind_slot(db, "ai_style_detection")
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_finding(
            db, job_id=job_id, chapter_id=chapter_id,
            category="ai_style", auto_fixable=1, description="「不禁」出现了 7 次",
        )
        add_finding(
            db, job_id=job_id, chapter_id=chapter_id,
            category="ai_style", auto_fixable=0, description="段落节奏过于均匀",
        )
        # 别的类别不能混进来。
        add_finding(db, job_id=job_id, chapter_id=chapter_id, category="logic")

        body = client.get(f"/api/chapters/{chapter_id}/ai-style").json()
        assert len(body["items"]) == 2
        assert body["auto_fixable_count"] == 1
        assert "可自动修复" in body["message"]


# ============================================================================
# 伏笔到期
# ============================================================================


class TestForeshadowReminders:
    def test_unknown_project_returns_404(self, client: TestClient) -> None:
        response = client.get("/api/projects/nope/foreshadow-reminders")
        assert response.status_code == 404
        assert "不存在" in response.json()["detail"]

    def test_empty_is_stated_with_the_baseline_chapter(
        self, client: TestClient, project_id: str
    ) -> None:
        body = client.get(f"/api/projects/{project_id}/foreshadow-reminders").json()
        assert body["items"] == []
        # 说明里必须带基准章号，否则用户不知道这个结论是相对哪一章算的。
        assert f"第 {body['current_chapter']} 章" in body["message"]

    def test_overdue_foreshadow_is_flagged_and_first(
        self, client: TestClient, db: Database, project_id: str
    ) -> None:
        """已过期的排最前并标记，这是最该处理的一类。"""
        volume_id = make_volume(db, project_id)
        make_chapter(db, project_id, volume_id, number=1, status="committed")
        make_chapter(db, project_id, volume_id, number=8, status="committed")

        make_asset(
            db, project_id, asset_type="foreshadow", name="黑焰印记的来历",
            status="canon",
            payload={
                "hint_description": "左眼印记在夜里发烫",
                "state": "planted", "planted_in_chapter": 2,
                "expected_payoff_chapter": 5,
            },
        )
        make_asset(
            db, project_id, asset_type="foreshadow", name="宗主的旧伤",
            status="canon",
            payload={
                "hint_description": "宗主右手始终不用剑",
                "state": "planted", "planted_in_chapter": 3,
                "expected_payoff_chapter": 12,
            },
        )

        body = client.get(f"/api/projects/{project_id}/foreshadow-reminders").json()
        assert body["current_chapter"] == 8
        assert body["overdue_count"] == 1
        first = body["items"][0]
        assert first["name"] == "黑焰印记的来历"
        assert first["is_overdue"] is True
        assert first["chapters_until_due"] == -3
        assert "已经过了" in body["message"]

    def test_paid_off_foreshadow_is_excluded(
        self, client: TestClient, db: Database, project_id: str
    ) -> None:
        """规格 24.3 验收清单：已回收伏笔不再被当作未回收。"""
        volume_id = make_volume(db, project_id)
        make_chapter(db, project_id, volume_id, number=6, status="committed")
        make_asset(
            db, project_id, asset_type="foreshadow", name="已经填上的坑",
            status="canon",
            payload={
                "hint_description": "早就交代过了",
                "state": "paid_off", "planted_in_chapter": 1,
                "expected_payoff_chapter": 3, "paid_off_in_chapter": 4,
            },
        )
        body = client.get(f"/api/projects/{project_id}/foreshadow-reminders").json()
        assert body["items"] == []


# ============================================================================
# 故事健康
# ============================================================================


class TestStoryHealth:
    def test_report_is_marked_as_not_model_generated(
        self, client: TestClient, project_id: str
    ) -> None:
        """确定性计数不得被当成模型诊断。

        标注写在响应里而不是只写在前端文案，这样「这不是模型评估」
        不依赖前端记得加说明。
        """
        body = client.get(f"/api/projects/{project_id}/story-health").json()
        assert body["is_model_generated"] is False

    def test_no_score_field_exists(self, client: TestClient, project_id: str) -> None:
        """不能有健康分。

        规格 17.2 已经为 findings 拒绝过无法校准的百分制总分：
        用户会把它当成可信结论。这条测试防止后来有人「顺手加个总分」。
        """
        body = client.get(f"/api/projects/{project_id}/story-health").json()
        for banned in ("score", "health_score", "rating", "grade"):
            assert banned not in body, f"健康报告不应含 {banned} 字段"

    def test_empty_project_says_statistics_are_limited(
        self, client: TestClient, project_id: str
    ) -> None:
        body = client.get(f"/api/projects/{project_id}/story-health").json()
        assert body["committed_chapters"] == 0
        assert "还没有已提交的章节" in body["message"]

    def test_attention_items_are_ordered_by_urgency(
        self, client: TestClient, db: Database, project_id: str
    ) -> None:
        """阻塞项必须排最前：它会挡住提交。"""
        volume_id = make_volume(db, project_id)
        chapter = make_chapter(db, project_id, volume_id, number=1, status="committed")
        job_id, _ = make_job(db, project_id, chapter_id=chapter)

        db.execute(
            """
            INSERT INTO fact_conflicts
                (conflict_id, project_id, chapter_id, conflict_type, severity,
                 description, resolution, created_at)
            VALUES (?, ?, ?, 'timeline_contradiction', 'blocker',
                    '第 1 章的时间与既有事实矛盾', 'open', ?)
            """,
            (new_id(), project_id, chapter, utcnow_iso()),
        )
        make_asset(db, project_id, name="待确认的新角色", status="candidate")

        body = client.get(f"/api/projects/{project_id}/story-health").json()
        assert body["open_blocker_conflicts"] == 1
        assert body["pending_proposals"] == 1
        assert "阻塞级事实冲突" in body["attention_items"][0]
        assert any("设定提案" in item for item in body["attention_items"])

    def test_counts_match_the_postcommit_snapshot_shape(
        self, client: TestClient, project_id: str
    ) -> None:
        """四项与 postcommit 健康快照同名，便于两边数字对账。"""
        body = client.get(f"/api/projects/{project_id}/story-health").json()
        for key in (
            "open_conflicts", "open_blocker_conflicts",
            "committed_chapters", "active_assertions",
        ):
            assert key in body


# ============================================================================
# token 用量
# ============================================================================


class TestUsageSummary:
    def test_no_runs_says_no_calls_not_zero_cost(self, client: TestClient) -> None:
        """0 次调用要说成「还没有调用记录」。

        显示成「花费 0 元」会让用户以为功能免费或者没接上。
        """
        body = client.get("/api/usage/summary").json()
        assert body["run_count"] == 0
        assert body["cost_is_partial"] is False
        assert "还没有模型调用记录" in body["message"]

    def test_totals_and_grouping(
        self, client: TestClient, db: Database, project_id: str
    ) -> None:
        volume_id = make_volume(db, project_id)
        chapter = make_chapter(db, project_id, volume_id)
        job_id, _ = make_job(db, project_id, chapter_id=chapter)

        add_agent_run(db, agent_id="reviewer_reader", job_id=job_id,
                      input_tokens=1000, output_tokens=200, cost=0.01)
        add_agent_run(db, agent_id="prose_writer", job_id=job_id,
                      capability_slot="creative_longform",
                      input_tokens=4000, output_tokens=3000, cost=0.25)

        body = client.get("/api/usage/summary").json()
        assert body["run_count"] == 2
        assert body["input_tokens"] == 5000
        assert body["output_tokens"] == 3200
        assert body["total_tokens"] == 8200
        assert body["cost"] == pytest.approx(0.26)
        # 花得最多的排最前：用户问的是「钱花在哪」。
        assert body["by_agent"][0]["agent_id"] == "prose_writer"
        assert len(body["by_day"]) == 1

    def test_missing_price_config_is_disclosed(
        self, client: TestClient, db: Database, project_id: str
    ) -> None:
        """没配价格时金额偏低，必须说出来。

        把一个偏低的数字当账单显示，比不显示金额更糟——用户会据此
        判断「这功能很便宜」然后放开用。
        """
        job_id, _ = make_job(db, project_id)
        add_agent_run(db, job_id=job_id, input_tokens=9000, output_tokens=2000, cost=0.0)

        body = client.get("/api/usage/summary").json()
        assert body["runs_without_cost"] == 1
        assert body["cost_is_partial"] is True
        assert "金额被低估" in body["message"]

    def test_project_filter_only_counts_that_project(
        self, client: TestClient, db: Database, project_id: str
    ) -> None:
        other_project = make_project(db, title="另一本")
        mine, _ = make_job(db, project_id)
        theirs, _ = make_job(db, other_project)
        add_agent_run(db, job_id=mine, input_tokens=100, output_tokens=10)
        add_agent_run(db, job_id=theirs, input_tokens=7777, output_tokens=999)

        body = client.get("/api/usage/summary", params={"project_id": project_id}).json()
        assert body["run_count"] == 1
        assert body["input_tokens"] == 100

    def test_unknown_project_filter_returns_404(self, client: TestClient) -> None:
        response = client.get("/api/usage/summary", params={"project_id": "nope"})
        assert response.status_code == 404

    def test_failed_runs_are_counted(
        self, client: TestClient, db: Database, project_id: str
    ) -> None:
        """失败的调用也花了钱，必须计入并单独计数。"""
        job_id, _ = make_job(db, project_id)
        add_agent_run(db, job_id=job_id, status="schema_error", cost=0.005)

        body = client.get("/api/usage/summary").json()
        assert body["run_count"] == 1
        assert body["failed_runs"] == 1

    def test_recent_runs_exclude_output_payload(
        self, client: TestClient, db: Database, project_id: str
    ) -> None:
        """明细不返回输出正文（规格 19.3：不记录完整 prompt，只留 hash）。"""
        job_id, _ = make_job(db, project_id)
        add_agent_run(db, job_id=job_id)

        body = client.get("/api/usage/summary").json()
        assert len(body["recent_runs"]) == 1
        run = body["recent_runs"][0]
        assert "output_payload" not in run
        assert "input_packet_hash" not in run


class TestChapterFindingMatrix:
    """章节维度状态矩阵（J-a）：严重度 × 类别，不做评分。"""

    URL = "/api/chapters/{}/finding-matrix"

    def test_cells_group_by_severity_and_category(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_finding(db, job_id=job_id, chapter_id=chapter_id,
                    category="pacing", severity="major")
        add_finding(db, job_id=job_id, chapter_id=chapter_id,
                    category="pacing", severity="major")
        add_finding(db, job_id=job_id, chapter_id=chapter_id,
                    category="logic", severity="blocker")

        body = client.get(self.URL.format(chapter_id)).json()
        cells = {(c["severity"], c["category"]): c for c in body["cells"]}
        assert cells[("major", "pacing")]["count"] == 2
        assert cells[("blocker", "logic")]["count"] == 1
        # 只回非空格子，24 个空格由前端补。
        assert len(body["cells"]) == 2

    def test_axes_are_constant_and_ordered(
        self, client: TestClient, chapter_id: str
    ) -> None:
        """轴恒定返回，顺序即显示顺序——前端不该自己排。"""
        body = client.get(self.URL.format(chapter_id)).json()
        assert body["severities"] == ["blocker", "major", "minor"]
        assert body["categories"] == [
            "logic", "character", "pacing", "style",
            "fact", "redline", "ai_style", "naming",
        ]

    def test_checked_and_clean_differs_from_never_checked(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """这是整块功能的要害：0 条有两种含义，不能混。

        跑过 redline_checker 但它没提意见 → redline 这一列「查过、没问题」。
        没跑过 reviewer_professional → logic 这一列「没查过」。
        两者的计数都是 0，但要告诉用户的是相反的事。
        """
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        from database.state_manager import StateManager
        from services.workflow_finding_writer import WorkflowFindingWriter

        WorkflowFindingWriter(StateManager(db)).record_review(
            project_id=project_id, chapter_id=chapter_id, job_id=job_id,
            review_batch_id="红线空轮", selected_candidate_id="候选 A", prose_draft="被检查的稿件",
            revision_round=0, review_round=0, findings=[], checked_sources=["redline_checker"],
        )

        body = client.get(self.URL.format(chapter_id)).json()
        status = {s["category"]: s for s in body["category_status"]}

        assert status["redline"]["checked"] is True
        assert status["redline"]["reason"] is None

        assert status["logic"]["checked"] is False
        assert status["logic"]["reason"], "没查过必须给出原因"
        assert body["has_any_run"] is True
        assert "已查 1 类" in body["message"]

    def test_checked_is_not_inferred_from_having_findings(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """判据是当前稿的成功来源记录，不是「有没有意见」。

        审校通过时意见为空，那时两种判据的答案相反。
        """
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        from database.state_manager import StateManager
        from services.workflow_finding_writer import WorkflowFindingWriter

        WorkflowFindingWriter(StateManager(db)).record_review(
            project_id=project_id, chapter_id=chapter_id, job_id=job_id,
            review_batch_id="事实空轮", selected_candidate_id="候选 A", prose_draft="被检查的稿件",
            revision_round=0, review_round=0, findings=[], checked_sources=["continuity_checker"],
        )
        # 没有任何 fact 类 finding，但该稿的 continuity_checker 确实完成了。
        body = client.get(self.URL.format(chapter_id)).json()
        status = {s["category"]: s for s in body["category_status"]}
        assert status["fact"]["checked"] is True
        assert not [c for c in body["cells"] if c["category"] == "fact"]

    def test_unbound_optional_slot_says_so(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """`ai_style_detection` 是可选槽位：未绑定时降级要在 UI 明示。

        规格 3.1、AGENTS.md 能力槽位一节：不得静默跳过。文案要说清是「槽位没绑」
        而不是笼统的「没跑过」——前者用户能自己解决。
        """
        make_job(db, project_id, chapter_id=chapter_id)
        body = client.get(self.URL.format(chapter_id)).json()
        status = {s["category"]: s for s in body["category_status"]}
        assert status["ai_style"]["checked"] is False
        assert "槽位" in status["ai_style"]["reason"]

    def test_naming_column_is_permanently_unchecked(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """图里没有命名归一化节点，所以这一列永远查不了。

        `FindingCategory` 与迁移 002 的 CHECK 都有 `naming`，但
        `workflows/graph.py` 里没有对应节点。如实显示成「没查过」，
        不能让它看起来像「没问题」。补上节点之后这条测试要跟着改。
        """
        make_job(db, project_id, chapter_id=chapter_id)
        body = client.get(self.URL.format(chapter_id)).json()
        status = {s["category"]: s for s in body["category_status"]}
        assert status["naming"]["checked"] is False
        assert "命名" in status["naming"]["reason"]

    def test_defect_and_flat_are_counted_apart(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """`finding_kind` 与 severity 正交（增补文档 4.3），不能合成一个数。

        `blocker/flat`（没错但完不成叙事功能）与 `blocker/defect`（有错）
        要用户做的事不一样。而 8.3 的「连续两轮 blocker 未下降」只算 defect。
        """
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        first = add_finding(db, job_id=job_id, chapter_id=chapter_id,
                            category="pacing", severity="blocker")
        second = add_finding(db, job_id=job_id, chapter_id=chapter_id,
                             category="pacing", severity="blocker")
        db.execute("UPDATE findings SET finding_kind = 'flat' WHERE finding_id = ?",
                   (second,))

        body = client.get(self.URL.format(chapter_id)).json()
        cell = next(c for c in body["cells"]
                    if c["severity"] == "blocker" and c["category"] == "pacing")
        assert cell["count"] == 2
        assert cell["defect_count"] == 1
        assert cell["flat_count"] == 1
        assert set(cell["finding_ids"]) == {first, second}

    def test_no_score_anywhere_in_response(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """规格 17.2：不使用无法校准的百分制总分。

        库层已禁止存分数（findings 表没有 score 列，
        `test_migrations.py::test_findings_has_no_score_column` 钉住）。
        端点层保持一致：不给也不算。
        """
        job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
        add_finding(db, job_id=job_id, chapter_id=chapter_id)
        raw = client.get(self.URL.format(chapter_id)).text
        for word in ("score", "评分", "总分", "rating"):
            assert word not in raw, f"响应里出现了 {word}"

    def test_brand_new_chapter_says_nothing_ran(
        self, client: TestClient, chapter_id: str
    ) -> None:
        """全新章节：不能显示成一片「没问题」。"""
        body = client.get(self.URL.format(chapter_id)).json()
        assert body["has_any_run"] is False
        assert body["cells"] == []
        assert "暂无完整审校记录" in body["message"]
        assert all(s["checked"] is False for s in body["category_status"])

    def test_category_sources_match_the_enum(self) -> None:
        """`CATEGORY_SOURCES` 必须覆盖 `FindingCategory` 的全部取值。

        漏一类会让那一列在界面上整个消失——而少一列不会报错，
        用户只会觉得「怎么没有文风那一栏」。
        """
        from api.inspector_router import CATEGORY_SOURCES, CATEGORY_LABELS
        from schemas.writing import FindingCategory

        mapped = [category for category, _ in CATEGORY_SOURCES]
        assert set(mapped) == {item.value for item in FindingCategory}
        assert len(mapped) == len(set(mapped)), "有重复类别"
        # 每一类都要有中文列名，否则表头会显示英文枚举值。
        assert set(CATEGORY_LABELS) == set(mapped)
