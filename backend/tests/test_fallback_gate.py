"""备用模型确认闸门（迁移 015 的运行时那一半）。

## 这个文件要钉住的东西

1. **不自动换。** 闸门只给出候选；写模型覆盖必须由用户的一次显式请求触发。
   有一条用例断言：任务失败后不调重试接口，覆盖表里一条记录都没有。
2. **换过之后事后可查。** 覆盖写在 `agent_run_overrides`（规格 3.2 第 1 级），
   重跑产生的 `agent_runs` 行会记下实际用的模型。查不到就说明「弹确认」
   退化成了心理安慰。
3. **不给点了没用的按钮。** `can_retry=False` 时一定伴随说清为什么的 message：
   没有失败记录、失败不是调不通、没登记候选、任务已终态，四种各说各的话。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from database.connection import Database
from database.state_manager import new_id, utcnow_iso
from main import create_app, generate_launch_token
from services.fallback_gate_service import FallbackGateError, FallbackGateService
from tests.conftest_db import make_chapter, make_job, make_project, make_volume
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths

WIRE_A = "wire-model-a"
WIRE_B = "wire-model-b"
SLOT = "creative_longform"
#: 该槽位下的一个真实 agent_id（迁移 003 的种子行）。
AGENT = "prose_writer"


@pytest.fixture
def client(temp_data_dir: Path):
    token = generate_launch_token()
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        yield test_client


@pytest.fixture
def db(client: TestClient) -> Database:
    return client.app.state.db


@pytest.fixture
def env(client: TestClient, db: Database) -> dict[str, Any]:
    """建 Provider、两条模型、绑定主模型、登记一个候选、建一个 job。"""
    provider = client.post("/api/providers", json={
        "display_name": "测试供应商",
        "provider_type": "openai_compatible",
        "base_url": "https://example.invalid",
        "api_key": "sk-test-0000",
    }).json()
    ids: dict[str, str] = {}
    for wire in (WIRE_A, WIRE_B):
        ids[wire] = client.post("/api/models", json={
            "provider_id": provider["provider_id"],
            "wire_model_id": wire,
            "display_name": wire.upper(),
            "context_window": 128_000,
        }).json()["model_config_id"]

    client.put(f"/api/capability-bindings/{SLOT}", json={
        "model_config_id": ids[WIRE_A], "context_budget": None,
    })
    fallback = client.post(f"/api/capability-bindings/{SLOT}/fallbacks", json={
        "model_config_id": ids[WIRE_B], "note": "便宜且够用",
    }).json()["candidates"][0]

    project_id = make_project(db, title="黑焰纪")
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=1, content="正文")
    # 备用模型只允许对明确失败的任务写入任务级覆盖；运行中、完成或取消
    # 的任务必须在写入口被拒绝，避免跨任务残留配置。
    job_id, _ = make_job(db, project_id, chapter_id=chapter_id, status="failed")
    return {
        "models": ids, "fallback_id": fallback["fallback_id"],
        "job_id": job_id, "project_id": project_id, "chapter_id": chapter_id,
    }


def add_run(
    db: Database, job_id: str, *, status: str, agent_id: str = AGENT,
    slot: str = SLOT, node: str = "write_prose", error_detail: str | None = None,
) -> str:
    """写一条 agent_runs。model_name 用占位串（架构守卫会扫真实模型名）。"""
    run_id = new_id()
    db.execute(
        """
        INSERT INTO agent_runs
            (run_id, job_id, agent_id, node_name, contract_version, schema_version,
             prompt_version, provider, model_name, capability_slot,
             input_tokens, output_tokens, cached_tokens, cost, latency_ms,
             status, error_type, error_detail, retry_count, created_at)
        VALUES (?, ?, ?, ?, '1', '1', 'v1', 'openai_compatible', ?, ?,
                100, 0, 0, 0, 500, ?, 'provider_network', ?, 2, ?)
        """,
        (run_id, job_id, agent_id, node, WIRE_A, slot, status,
         error_detail, utcnow_iso()),
    )
    return run_id


def offer(client: TestClient, job_id: str) -> dict:
    response = client.get(f"/api/jobs/{job_id}/fallback-offer")
    assert response.status_code == 200, response.text
    return dict(response.json())


def override_count(db: Database, job_id: str) -> int:
    return int(db.query_scalar(
        "SELECT COUNT(*) FROM agent_run_overrides WHERE job_id = ?", (job_id,)
    ) or 0)


class TestNothingHappensWithoutTheUser:
    def test_failure_alone_writes_no_override(
        self, client: TestClient, db: Database, env: dict
    ) -> None:
        """这是最要紧的一条。

        任务失败、候选也登记了，但只要用户没点，覆盖表里就该是空的。
        有记录就说明某处在自动换模型。
        """
        add_run(db, env["job_id"], status="model_error")
        body = offer(client, env["job_id"])

        assert body["can_retry"] is True
        assert len(body["candidates"]) == 1
        # 看过候选不等于用了候选。
        assert override_count(db, env["job_id"]) == 0

    def test_reading_the_offer_twice_still_writes_nothing(
        self, client: TestClient, db: Database, env: dict
    ) -> None:
        add_run(db, env["job_id"], status="model_error")
        offer(client, env["job_id"])
        offer(client, env["job_id"])
        assert override_count(db, env["job_id"]) == 0


class TestOfferTellsWhyItCannotRetry:
    """四种不可重试各说各的话。给一个点了没用的按钮是这类闸门最容易出的错。"""

    def test_no_failed_run(self, client: TestClient, env: dict) -> None:
        body = offer(client, env["job_id"])
        assert body["can_retry"] is False
        assert body["failure"] is None
        assert "没有失败的模型调用记录" in body["message"]

    def test_schema_error_is_not_a_model_problem(
        self, client: TestClient, db: Database, env: dict
    ) -> None:
        """换模型只对「调不通上游」有意义。

        schema_error 是模型回了东西但不合契约，换一个也可能同样不合——
        那属于 prompt 或契约问题。提供候选会把用户引向无穷重试。
        """
        add_run(db, env["job_id"], status="schema_error")
        body = offer(client, env["job_id"])
        assert body["can_retry"] is False
        assert "不合契约" in body["message"]
        # 失败详情仍然给出来：用户要能看到到底怎么了。
        assert body["failure"]["status"] == "schema_error"

    def test_blocked_is_not_a_model_problem(
        self, client: TestClient, db: Database, env: dict
    ) -> None:
        add_run(db, env["job_id"], status="blocked")
        body = offer(client, env["job_id"])
        assert body["can_retry"] is False
        assert "前置条件" in body["message"]

    def test_no_candidates_points_at_where_to_register(
        self, client: TestClient, db: Database, env: dict
    ) -> None:
        client.delete(f"/api/fallbacks/{env['fallback_id']}")
        add_run(db, env["job_id"], status="model_error")

        body = offer(client, env["job_id"])
        assert body["can_retry"] is False
        assert "备用策略" in body["message"]

    def test_disabled_candidates_do_not_count_as_usable(
        self, client: TestClient, db: Database, env: dict
    ) -> None:
        client.patch(f"/api/models/{env['models'][WIRE_B]}", json={"enabled": False})
        add_run(db, env["job_id"], status="model_error")

        body = offer(client, env["job_id"])
        assert body["can_retry"] is False
        assert body["candidates"] == []

    def test_terminal_job_cannot_be_resumed(
        self, client: TestClient, db: Database, env: dict
    ) -> None:
        """终态任务不能续跑，所以按钮不该可点。

        executor 的终态守卫会拒绝，但让用户点了才被拒绝是最差的顺序。
        """
        add_run(db, env["job_id"], status="model_error")
        db.execute(
            "UPDATE jobs SET status = 'cancelled' WHERE job_id = ?", (env["job_id"],)
        )
        body = offer(client, env["job_id"])
        assert body["can_retry"] is False
        assert "终态" in body["message"]
        # 候选仍然列出来：用户要能看到自己配过什么。
        assert len(body["candidates"]) == 1


class TestFailureDetailIsSurfaced:
    def test_upstream_error_text_and_the_failing_model_are_both_given(
        self, client: TestClient, db: Database, env: dict
    ) -> None:
        """必须给出上游错误原文与失败时用的模型。

        「配置错了」（wire ID 写成显示名）与「上游临时故障」表现相同，
        但前者该改配置、后者该重试。只说「调用失败」会把配置错误引向无穷重试。
        """
        add_run(
            db, env["job_id"], status="model_error",
            error_detail="上游返回 503 No available channel for model …",
        )
        body = offer(client, env["job_id"])
        failure = body["failure"]
        assert "503" in failure["error_detail"]
        # 换之前是哪个模型，用户要能看出来。
        assert failure["model_name"] == WIRE_A
        assert failure["node_name"] == "write_prose"
        assert failure["agent_name"] is not None

    def test_latest_failure_wins(
        self, client: TestClient, db: Database, env: dict
    ) -> None:
        add_run(db, env["job_id"], status="model_error", node="plan_chapter")
        add_run(db, env["job_id"], status="model_error", node="write_prose")
        assert offer(client, env["job_id"])["failure"]["node_name"] == "write_prose"

    def test_successful_runs_are_ignored(
        self, client: TestClient, db: Database, env: dict
    ) -> None:
        add_run(db, env["job_id"], status="model_error", node="write_prose")
        add_run(db, env["job_id"], status="ok", node="review_editorial")
        # 「最后一次未成功」而不是「最后一次」：成功之后的失败才该被问。
        assert offer(client, env["job_id"])["failure"]["node_name"] == "write_prose"


class TestPrepareRetry:
    @pytest.mark.parametrize('status', ['running', 'completed', 'cancelled', 'paused', 'awaiting_user'])
    def test_only_failed_job_can_modify_override(self, db, env, status):
        add_run(db, env['job_id'], status='model_error')
        db.execute('UPDATE jobs SET status = ? WHERE job_id = ?', (status, env['job_id']))
        with pytest.raises(FallbackGateError, match='只有失败任务'):
            FallbackGateService(db).prepare_retry(env['job_id'], env['fallback_id'])
        assert override_count(db, env['job_id']) == 0

    def test_history_failure_cannot_replace_current_node_model(self, db, env):
        add_run(db, env['job_id'], status='model_error', node='plan_chapter')
        db.execute('UPDATE jobs SET current_node = ? WHERE job_id = ?', ('write_prose', env['job_id']))
        with pytest.raises(FallbackGateError, match='当前失败节点'):
            FallbackGateService(db).prepare_retry(env['job_id'], env['fallback_id'])
        assert override_count(db, env['job_id']) == 0

    def test_writes_a_job_level_override(
        self, db: Database, env: dict
    ) -> None:
        """覆盖写在 agent_run_overrides（规格 3.2 第 1 级）。

        resolver 一行不改——它按原本规则解析，只是第 1 级多了一条用户
        刚写下的覆盖。
        """
        add_run(db, env["job_id"], status="model_error")
        gate = FallbackGateService(db)
        prepared = gate.prepare_retry(env["job_id"], env["fallback_id"])

        assert prepared["wire_model_id"] == WIRE_B
        row = db.query_one(
            "SELECT agent_id, model_config_id FROM agent_run_overrides WHERE job_id = ?",
            (env["job_id"],),
        )
        assert row["agent_id"] == AGENT
        assert row["model_config_id"] == env["models"][WIRE_B]

    def test_resolver_then_picks_the_chosen_model(
        self, db: Database, env: dict
    ) -> None:
        """写完覆盖后，解析结果真的变成用户选的那个。

        这一条把「写了覆盖」与「覆盖真的生效」分开验证——只验前者的话，
        覆盖写进一张没人读的表也会绿。
        """
        from models.resolver import ModelResolver

        add_run(db, env["job_id"], status="model_error")
        before = ModelResolver(db).resolve(AGENT)
        assert before.resolved_model.wire_model_id == WIRE_A

        FallbackGateService(db).prepare_retry(env["job_id"], env["fallback_id"])
        after = ModelResolver(db).resolve(AGENT, job_id=env["job_id"])
        assert after.resolved_model.wire_model_id == WIRE_B

    def test_override_is_scoped_to_this_job_only(
        self, db: Database, env: dict, client: TestClient
    ) -> None:
        """覆盖只作用于这一次任务，不改全局绑定。

        改了全局就是「悄悄换了主模型」——用户以为自己只是重试了一次。
        """
        from models.resolver import ModelResolver

        add_run(db, env["job_id"], status="model_error")
        FallbackGateService(db).prepare_retry(env["job_id"], env["fallback_id"])

        # 不带 job_id 解析（也就是别的任务）仍然是主模型。
        assert ModelResolver(db).resolve(AGENT).resolved_model.wire_model_id == WIRE_A
        binding = client.get("/api/capability-bindings").json()
        current = next(item for item in binding if item["capability_slot"] == SLOT)
        assert current["model_config_id"] == env["models"][WIRE_A]

    def test_switching_twice_does_not_stack(
        self, db: Database, env: dict, client: TestClient
    ) -> None:
        """连续换两次候选，最后一次生效，不叠加。"""
        third = client.post("/api/models", json={
            "provider_id": client.get("/api/providers").json()[0]["provider_id"],
            "wire_model_id": "wire-model-c",
            "context_window": 128_000,
        }).json()
        other = client.post(f"/api/capability-bindings/{SLOT}/fallbacks", json={
            "model_config_id": third["model_config_id"],
        }).json()["candidates"][-1]

        add_run(db, env["job_id"], status="model_error")
        gate = FallbackGateService(db)
        gate.prepare_retry(env["job_id"], env["fallback_id"])
        gate.prepare_retry(env["job_id"], other["fallback_id"])

        rows = db.query_all(
            "SELECT model_config_id FROM agent_run_overrides WHERE job_id = ?",
            (env["job_id"],),
        )
        assert len(rows) == 1
        assert rows[0]["model_config_id"] == third["model_config_id"]

    def test_cross_slot_candidate_is_rejected(
        self, db: Database, env: dict, client: TestClient
    ) -> None:
        """跨槽位用错候选会让这次重试用上一个完全不相干的模型。"""
        client.put("/api/capability-bindings/review_reasoning", json={
            "model_config_id": env["models"][WIRE_A], "context_budget": None,
        })
        foreign = client.post(
            "/api/capability-bindings/review_reasoning/fallbacks",
            json={"model_config_id": env["models"][WIRE_B]},
        ).json()["candidates"][0]

        add_run(db, env["job_id"], status="model_error")
        with pytest.raises(FallbackGateError, match="必须一致"):
            FallbackGateService(db).prepare_retry(
                env["job_id"], foreign["fallback_id"]
            )

    def test_disabled_model_is_rejected_with_a_next_step(
        self, db: Database, env: dict, client: TestClient
    ) -> None:
        client.patch(f"/api/models/{env['models'][WIRE_B]}", json={"enabled": False})
        add_run(db, env["job_id"], status="model_error")

        with pytest.raises(FallbackGateError, match="启用"):
            FallbackGateService(db).prepare_retry(env["job_id"], env["fallback_id"])
        assert override_count(db, env["job_id"]) == 0

    def test_unknown_fallback_is_rejected(self, db: Database, env: dict) -> None:
        add_run(db, env["job_id"], status="model_error")
        with pytest.raises(FallbackGateError, match="不存在"):
            FallbackGateService(db).prepare_retry(env["job_id"], "nope")

    def test_no_failure_is_rejected(self, db: Database, env: dict) -> None:
        with pytest.raises(FallbackGateError, match="无从重试"):
            FallbackGateService(db).prepare_retry(env["job_id"], env["fallback_id"])

    def test_schema_error_is_rejected_at_the_write_entry_too(
        self, db: Database, env: dict
    ) -> None:
        # API 层已经拦了；写入口再拦一次，绕过 API 直接调服务时同样不能写。
        add_run(db, env["job_id"], status="schema_error")
        with pytest.raises(FallbackGateError, match="调用失败"):
            FallbackGateService(db).prepare_retry(env["job_id"], env["fallback_id"])


class TestRetryEndpoint:
    def test_registration_failure_rolls_back_override_and_status(self, client, db, env, monkeypatch):
        from tests.test_w23_executor import make_executor
        from database.job_store import JobStore
        executor = make_executor(db, JobStore(db))
        client.app.state.job_executor = executor
        monkeypatch.setattr(executor, '_load_state', lambda *args, **kwargs: {'thread_id': 'thread'})
        def fail(*args, **kwargs):
            raise RuntimeError('模拟线程池登记失败')
        monkeypatch.setattr(executor._pool, 'submit', fail)
        add_run(db, env['job_id'], status='model_error')
        response = client.post(f"/api/jobs/{env['job_id']}/retry-with-fallback", json={'fallback_id': env['fallback_id']})
        assert response.status_code >= 400
        assert override_count(db, env['job_id']) == 0
        assert db.query_scalar('SELECT status FROM jobs WHERE job_id = ?', (env['job_id'],)) == 'failed'

    def test_rejects_when_not_applicable_and_writes_nothing(
        self, client: TestClient, db: Database, env: dict
    ) -> None:
        add_run(db, env["job_id"], status="schema_error")
        response = client.post(
            f"/api/jobs/{env['job_id']}/retry-with-fallback",
            json={"fallback_id": env["fallback_id"]},
        )
        assert response.status_code == 400
        assert "调用失败" in response.json()["detail"]["message"]
        assert override_count(db, env["job_id"]) == 0

    def test_unknown_job_is_404(self, client: TestClient, env: dict) -> None:
        response = client.post(
            "/api/jobs/nope/retry-with-fallback",
            json={"fallback_id": env["fallback_id"]},
        )
        assert response.status_code == 404

    def test_without_executor_rolls_back_the_override(
        self, client: TestClient, db: Database, env: dict
    ) -> None:
        """续跑登记失败时，模型覆盖与登记一起回滚，避免半成品配置残留。"""
        add_run(db, env["job_id"], status="model_error")
        response = client.post(
            f"/api/jobs/{env['job_id']}/retry-with-fallback",
            json={"fallback_id": env["fallback_id"]},
        )
        # 测试环境没接执行器，续跑必然失败。
        assert response.status_code >= 400
        assert override_count(db, env["job_id"]) == 0


class TestAuth:
    def test_requires_launch_token(self, env: dict, temp_data_dir: Path) -> None:
        paths = RuntimePaths.resolve(str(temp_data_dir))
        app = create_app(launch_token=generate_launch_token(), paths=paths)
        with TestClient(app) as bare:
            assert bare.get(
                f"/api/jobs/{env['job_id']}/fallback-offer"
            ).status_code == 401
