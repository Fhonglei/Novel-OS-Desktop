"""委派契约：复用任务接口、稳定身份、跨轮恢复与当前作品范围。"""

import asyncio
import json

import pytest

from tests.test_workspace_agent import environment, gateway  # noqa: F401
from services.workspace_delegation import ROLES


@pytest.fixture
def delegated(environment):
    app, store, saved = environment
    store.db.execute("INSERT INTO chapters VALUES('chapter','book')")
    store.db.execute_script("CREATE TABLE jobs(job_id TEXT,status TEXT,current_node TEXT,progress_note TEXT,tokens_used INTEGER,cost_used REAL,error_detail TEXT,chapter_id TEXT,project_id TEXT);")
    store.db.execute_script("CREATE TABLE findings(finding_id TEXT PRIMARY KEY,job_id TEXT);")

    def endpoint(name):
        def run(chapter_id: str, body: dict | None = None):
            saved.append({"chapter_id": chapter_id, "body": body, "name": name})
            job_id = f"job-{len(saved)}"
            store.db.execute("INSERT INTO jobs VALUES(?, 'running', 'plan_chapter', '处理中', 12, 0, NULL, ?, 'book')", (job_id, chapter_id))
            return {"job": {"job_id": job_id, "status": "pending"}, "stream_url": f"/api/jobs/{job_id}/stream"}
        run.__name__ = name
        return run

    names = ["generate_blueprint", "generate_chapter", "review_chapter", "revise_chapter", "extract_chapter_memory"]
    for role, name in zip(ROLES.values(), names):
        app.add_api_route("/api/chapters/{chapter_id}/" + role[1], endpoint(name), methods=["POST"], status_code=202)

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str):
        return dict(store.db.query_one("SELECT * FROM jobs WHERE job_id=?", (job_id,)))

    @app.get("/api/jobs/{job_id}/workflow-state")
    def snapshot(job_id: str):
        return {"job_id": job_id, "blueprint_hash": "a" * 64, "blueprint": {"title": "新蓝图"}}

    @app.get("/api/jobs/{job_id}/findings")
    def findings(job_id: str):
        return {"items": [{"finding_id": "finding-1"}]}

    return environment


@pytest.mark.parametrize("role", ROLES)
def test_each_role_uses_existing_endpoint(delegated, role):
    async def run():
        g = gateway(delegated)
        params = {"finding_ids": ["f1"]} if role == "reviser" else {}
        result = await asyncio.to_thread(g.delegation.delegate, agent_id=role, chapter_id="chapter",
                                         instruction="完成指定任务", parameters=params, task_key=role)
        assert result["status_code"] == 202
        assert result["outcome"] == "started"
        assert result["verification"]["state"] == "pending"
        row = g.store.list("session")[0]
        assert row["arguments"]["delegation"]["agent_id"] == role
        assert row["job"]["status"] == "running"
        if role != "memory_extractor":
            assert delegated[2][0]["body"]["instruction"] == "完成指定任务"
            assert delegated[2][0]["body"]["project_id"] == "book"
    asyncio.run(run())


def test_repeated_task_key_reuses_job_across_turns_and_detects_changed_payload(delegated):
    async def run():
        kwargs = dict(agent_id="plot_planner", chapter_id="chapter", instruction="规划", parameters={}, task_key="plan-1")
        g = gateway(delegated)
        await asyncio.to_thread(g.delegation.delegate, **kwargs)
        resumed = gateway(delegated)
        resumed.turn_id = "new-turn"
        assert (await asyncio.to_thread(resumed.delegation.delegate, **kwargs))["reused"]
        assert len(delegated[2]) == 1
        with pytest.raises(ValueError, match="task_key"):
            await asyncio.to_thread(resumed.delegation.delegate, **{**kwargs, "instruction": "另一项任务"})
        assert json.loads(resumed.context())["delegations"][0]["task_key"] == "plan-1"
    asyncio.run(run())


def test_inspect_waits_for_actual_artifacts_and_never_treats_launch_as_completed(delegated):
    async def run():
        g = gateway(delegated)
        await asyncio.to_thread(g.delegation.delegate, agent_id="plot_planner", chapter_id="chapter",
                                instruction="规划", parameters={}, task_key="plan")
        running = await asyncio.to_thread(g.delegation.inspect, task_key="plan")
        assert running["job"]["data"]["status"] == "running"
        assert "artifacts" not in running
        g.store.db.execute("UPDATE jobs SET status='completed'")
        finished = await asyncio.to_thread(g.delegation.inspect, task_key="plan")
        assert finished["artifacts"]["data"]["blueprint_hash"] == "a" * 64
        assert finished["findings"]["data"]["items"][0]["finding_id"] == "finding-1"
    asyncio.run(run())


@pytest.mark.parametrize("overrides", [{"execute": False}, {"cancelled": lambda: True}])
def test_no_dispatch_after_stop_or_in_discussion(delegated, overrides):
    async def run():
        g = gateway(delegated, **overrides)
        with pytest.raises(ValueError):
            await asyncio.to_thread(g.delegation.delegate, agent_id="plot_planner", chapter_id="chapter",
                                    instruction="规划", parameters={}, task_key="plan")
        assert not delegated[2]
    asyncio.run(run())


def test_scope_and_unknown_task_are_rejected(delegated):
    async def run():
        g = gateway(delegated)
        with pytest.raises(ValueError, match="当前作品"):
            await asyncio.to_thread(g.delegation.delegate, agent_id="plot_planner", chapter_id="other",
                                    instruction="规划", parameters={}, task_key="plan")
        with pytest.raises(ValueError, match="没有这个子任务"):
            g.delegation.inspect(task_key="missing")
        g.delegation.plan(steps=[{"title": "规划", "status": "in_progress"}], explanation="只需要规划")
        assert json.loads(g.context())["plan"]["data"]["steps"][0]["title"] == "规划"
    asyncio.run(run())


def test_independent_chapters_can_run_but_same_chapter_cannot_race(delegated):
    async def run():
        g = gateway(delegated)
        g.store.db.execute("INSERT INTO chapters VALUES('chapter-2','book')")
        args = dict(agent_id="plot_planner", instruction="规划", parameters={})
        await asyncio.to_thread(g.delegation.delegate, **args, chapter_id="chapter", task_key="first")
        with pytest.raises(ValueError, match="已有未结束任务"):
            await asyncio.to_thread(g.delegation.delegate, **args, chapter_id="chapter", task_key="duplicate")
        await asyncio.to_thread(g.delegation.delegate, **args, chapter_id="chapter-2", task_key="second")
        assert len(delegated[2]) == 2
    asyncio.run(run())
