"""AI 编辑部面板测试。

规格依据：第 7 章（Agent 职责）、第 27 章（31 个 agent_id）、18.1（右栏面板）、
3.2（未绑定不得静默）、7.5（确定性任务不做成 Agent）。

## 这组测试主要防什么

1. **不出现编造的进度百分比。** 一次 LLM 调用不上报「完成了 72%」，
   任何百分比都是编的。契约里根本没有这个字段，这里断言它不存在。
2. **未绑定必须报 unbound，不能报 idle。** idle 会被读成「这次没轮到它」，
   而实际是它根本不能运行（规格 3.2、18.5）。
3. **节点映射与 graph.py 同步。** 新增工作流节点忘了更新映射表时立刻失败——
   否则面板会在那个节点上不显示任何 Agent 在跑，看起来像卡住了。
"""

from __future__ import annotations

import re
import ast
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from main import create_app, generate_launch_token
from schemas.agent_catalog import UNIMPLEMENTED_AGENT_IDS
from schemas.editorial import AgentCard
from services.editorial_service import _DUTIES, _GROUPS, _NODE_AGENTS
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths

_BACKEND = Path(__file__).resolve().parent.parent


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


def _all_cards(body: dict) -> list[dict]:
    return [card for group in body["groups"] for card in group["agents"]]


# ============================================================================
# 令牌门禁
# ============================================================================


def test_editorial_requires_launch_token(token: str, temp_data_dir: Path) -> None:
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as bare:
        assert bare.get("/api/editorial/status").status_code == 401


# ============================================================================
# 契约：不允许出现编造的进度
# ============================================================================


def test_agent_card_has_no_progress_percent() -> None:
    """契约里不能有进度百分比字段。

    一次 LLM 调用只有四态（没开始 / 在跑 / 完成 / 失败），不上报中间进度。
    有这个字段就一定会有人去填一个编出来的数字，而用户会据此判断还要等多久。

    真实可得的替代品是 `elapsed_ms`（已耗时）与 `last_latency_ms`（上次耗时）。
    """
    fields = set(AgentCard.model_fields)
    for forbidden in ("progress", "progress_percent", "percent", "completion"):
        assert forbidden not in fields, (
            f"AgentCard 不该有 {forbidden} 字段：LLM 调用没有中间进度，"
            "任何百分比都是编的。"
        )
    # 真实信息必须在。
    assert "elapsed_ms" in fields
    assert "last_latency_ms" in fields


# ============================================================================
# 全新安装
# ============================================================================


def test_fresh_install_lists_every_registered_agent(client: TestClient) -> None:
    """注册表里的每个 Agent 都要列出（规格第 27 章）：已实现的分四组，
    未实现的单独放进 `planned_agents`。

    总数对着**库里的实际行数**减去未实现清单，不写死数字：这个面板的用途是
    让用户看到编辑部的全貌，漏掉的那个正是他永远不会发现没配的那个。
    """
    response = client.get("/api/editorial/status")
    assert response.status_code == 200, response.text
    body = response.json()

    registered = client.app.state.db.query_scalar("SELECT COUNT(*) FROM agents")
    assert body["total_agents"] == registered - len(UNIMPLEMENTED_AGENT_IDS)
    assert len(body["groups"]) == 8
    assert [group["group"] for group in body["groups"]] == [
        "plot", "prose", "review", "revision", "memory", "conversation", "specialist", "legacy",
    ]
    # 种子分组人数是 8 / 8 / 7 / 8（前三组来自规格 27.1-27.3；memory 组是 27.4
    # 的 7 个加上迁移 019 的 conversation_responder）。扣掉未实现的
    # 1 / 7 / 1 / 2 个之后是 7 / 1 / 6 / 6。
    assert [len(group["agents"]) for group in body["groups"]] == [1, 1, 1, 1, 3, 2, 3, 8]
    memory_group = next(group for group in body["groups"] if group["group"] == "memory")
    assert {card["agent_id"] for card in memory_group["agents"]} == {
        "memory_extractor", "summarizer", "setting_structurer",
    }

    # 分组 + 规划中 = 全部，一个不漏、一个不重。
    grouped = {card["agent_id"] for card in _all_cards(body)}
    planned = {card["agent_id"] for card in body["planned_agents"]}
    assert planned == set(UNIMPLEMENTED_AGENT_IDS)
    assert not grouped & planned
    assert len(grouped) + len(planned) == registered


def test_planned_agents_are_marked_unimplemented_not_unbound(client: TestClient) -> None:
    """未实现的 Agent 报 unimplemented，不报 unbound。

    unbound 的出路是「去配模型」，而这些配了也不会跑——报成 unbound
    会把用户引去做一件没用的事。绑定所有槽位之后也一样。
    """
    _bind_all_slots(client)
    body = client.get("/api/editorial/status").json()

    for card in body["planned_agents"]:
        assert card["activity"] == "unimplemented", card
        assert card["implemented"] is False
        assert card["model_name"] is None
        assert "尚未实现" in card["note"]
    # 分母只含已实现的：全绑上之后应当恰好凑满。
    assert body["bound_agents"] == body["total_agents"]
    assert all(card["implemented"] for card in _all_cards(body))


def test_fresh_install_reports_unbound_not_idle(client: TestClient) -> None:
    """未绑定必须报 unbound 并说明不能运行，不能报 idle。

    idle 会被读成「这次没轮到它」，而实际是它根本没有可用模型。
    """
    body = client.get("/api/editorial/status").json()

    assert body["bound_agents"] == 0
    cards = _all_cards(body)
    assert all(card["activity"] == "unbound" for card in cards)
    assert all("未绑定" in (card["note"] or "") for card in cards)
    assert "还没有 Agent 绑定" in body["message"]


def test_no_active_job_reports_zero_running(client: TestClient) -> None:
    body = client.get("/api/editorial/status").json()
    assert body["running_count"] == 0
    assert body["active_job_id"] is None
    assert body["active_job_elapsed_ms"] is None


def test_every_agent_has_a_duty_sentence(client: TestClient) -> None:
    """每个 Agent 都要有职责说明。空白一行用户看不出它是干什么的。"""
    body = client.get("/api/editorial/status").json()
    for card in _all_cards(body) + body["planned_agents"]:
        assert card["duty"], f"{card['agent_id']} 缺职责说明"


# ============================================================================
# 静态表与数据库、与 graph.py 的一致性
# ============================================================================


def test_duties_cover_exactly_every_registered_agent(client: TestClient) -> None:
    """职责表必须与 agents 表一一对应。

    多一个说明规格改了没同步，少一个会让面板出现空白职责。

    数量写死一份：31 = 迁移 003 的 30 个 + 迁移 019 的 conversation_responder。
    留着这个数字是为了让「种子整个没插进去」也能被抓到 —— 只比两个集合相等
    的话，两边同时为空也算通过。
    """
    from database.connection import Database

    database: Database = client.app.state.db
    rows = database.query_all("SELECT agent_id FROM agents")
    registered = {row["agent_id"] for row in rows}

    assert len(registered) == 31
    assert set(_DUTIES) == registered


def test_node_agent_map_references_real_agents(client: TestClient) -> None:
    """映射表里的 agent_id 必须真的存在于 agents 表。"""
    from database.connection import Database

    database: Database = client.app.state.db
    registered = {row["agent_id"] for row in database.query_all("SELECT agent_id FROM agents")}

    for node, agents in _NODE_AGENTS.items():
        for agent_id in agents:
            assert agent_id in registered, f"节点 {node} 映射到不存在的 Agent {agent_id}"
            # 节点会调用它，它就不可能是「未实现」。两边矛盾时面板会把一个
            # 正在跑的 Agent 藏进「规划中」，而它的运行状态永远看不到。
            assert agent_id not in UNIMPLEMENTED_AGENT_IDS, (
                f"节点 {node} 用到了 {agent_id}，但它在 UNIMPLEMENTED_AGENT_IDS 里。"
                "实现了就从 schemas/agent_catalog.py 的清单里删掉。"
            )


def test_node_agent_map_covers_every_graph_node() -> None:
    """graph.py 里的每个节点都要在映射表里。

    这是本文件最重要的守卫：新增工作流节点忘了更新映射表时，面板会在那个
    节点上不显示任何 Agent 在运行——界面看起来像卡住了，而实际在跑。
    这类问题没有报错，只能靠测试守。

    没有 Agent 的确定性节点也必须显式列成空元组（规格 7.5），
    这样「忘了配」与「本来就没有」能区分开。
    """
    graph_source = "\n".join((_BACKEND / "workflows" / name).read_text(encoding="utf-8")
                             for name in ("graph.py", "compact_graph.py"))
    # 旧流程经局部 add_node 包装器记账，新流程直接注册；两种注册都必须覆盖。
    graph_nodes = set(re.findall(r'\b(?:graph\.)?add_node\(\s*"([^"]+)"', graph_source))
    compact_tree = ast.parse((_BACKEND / "workflows" / "compact_graph.py").read_text(encoding="utf-8"))
    for node in ast.walk(compact_tree):
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "nodes" for target in node.targets):
            if isinstance(node.value, ast.Dict):
                graph_nodes.update(key.value for key in node.value.keys if isinstance(key, ast.Constant))

    assert graph_nodes, "没有从 graph.py 里解析出任何节点，测试本身失效了"

    missing = graph_nodes - set(_NODE_AGENTS)
    assert not missing, (
        f"graph.py 新增了节点但 editorial_service._NODE_AGENTS 没更新：{sorted(missing)}。"
        "确定性节点也要显式写成空元组。"
    )

    stale = set(_NODE_AGENTS) - graph_nodes
    assert not stale, (
        f"_NODE_AGENTS 里有 graph.py 已不存在的节点：{sorted(stale)}。"
    )


def test_groups_cover_database_agents_without_changing_historical_groups(client: TestClient) -> None:
    """新职责分类覆盖全部 Agent，原库分组继续保留。"""
    from database.connection import Database

    database: Database = client.app.state.db
    rows = database.query_all("SELECT DISTINCT agent_group FROM agents")
    assert {row["agent_group"] for row in rows} == {"planning", "writing", "review", "memory"}
    assert [key for key, _ in _GROUPS][:5] == ["plot", "prose", "review", "revision", "memory"]


# ============================================================================
# 绑定后的状态
# ============================================================================


def _bind_all_slots(client: TestClient) -> None:
    """给全部 7 个必需槽位 + 2 个可选槽位绑一个模型。"""
    provider = client.post("/api/providers", json={
        "display_name": "测试网关",
        "provider_type": "openai_compatible",
        "base_url": "https://gateway.example.com",
        "api_key": "sk-test-value",
        "enabled": True,
    })
    assert provider.status_code == 201, provider.text
    provider_id = provider.json()["provider_id"]

    model = client.post("/api/models", json={
        "provider_id": provider_id,
        "wire_model_id": "test-model-id",
        "context_window": 200_000,
        "supports_structured": True,
        "supports_streaming": True,
        "supports_embedding": False,
        "enabled": True,
    })
    assert model.status_code == 201, model.text
    model_id = model.json()["model_config_id"]

    from schemas.model_config import CapabilitySlot

    for slot in CapabilitySlot:
        if slot is CapabilitySlot.EMBEDDING:
            continue  # embedding 走记忆系统那条通路，要求 supports_embedding。
        response = client.put(
            f"/api/capability-bindings/{slot.value}",
            json={"model_config_id": model_id},
        )
        assert response.status_code == 200, response.text


def test_bound_agents_report_model_and_never_run(client: TestClient) -> None:
    """绑定后但没跑过：activity 是 never_run，且带上 wire model ID。

    never_run 与 idle 分开：前者是「从来没用过」，后者是「这次没轮到」。
    """
    _bind_all_slots(client)
    body = client.get("/api/editorial/status").json()

    registered = client.app.state.db.query_scalar("SELECT COUNT(*) FROM agents")
    implemented = registered - len(UNIMPLEMENTED_AGENT_IDS)
    assert body["bound_agents"] == implemented
    cards = _all_cards(body)
    assert all(card["model_name"] == "test-model-id" for card in cards)
    assert all(card["activity"] == "never_run" for card in cards)
    assert all(card["elapsed_ms"] is None for card in cards)
    assert f"{implemented}/{implemented} 个 Agent 已就绪" in body["message"]


def test_disabled_provider_returns_agents_to_unbound(client: TestClient) -> None:
    """Provider 被禁用后，Agent 要回到 unbound。

    绑了一个禁用的模型等于没绑，显示成已绑定会让用户以为能跑。
    """
    _bind_all_slots(client)
    providers = client.get("/api/providers").json()
    provider_id = providers[0]["provider_id"]
    assert client.put(
        f"/api/providers/{provider_id}", json={"enabled": False}
    ).status_code == 200

    body = client.get("/api/editorial/status").json()
    assert body["bound_agents"] == 0
    assert all(card["activity"] == "unbound" for card in _all_cards(body))


# ============================================================================
# 运行中：耗时是真实经过时间
# ============================================================================


def _seed_running_job(client: TestClient, *, node: str) -> str:
    """造一个停在指定节点的 running 任务。

    直接写库而不是真跑工作流：这里要验的是「面板怎么读状态」，
    真跑一遍会引入模型调用，而测试不得依赖真实 API Key（规格 24.1）。
    """
    from database.connection import Database

    project = client.post("/api/projects", json={"title": "九天剑主"})
    project_id = project.json()["project_id"]
    volume = client.post(
        f"/api/projects/{project_id}/volumes", json={"title": "魔域篇"}
    ).json()
    chapter = client.post(
        f"/api/volumes/{volume['volume_id']}/chapters", json={"title": "血月之夜"}
    ).json()

    database: Database = client.app.state.db
    with database.transaction():
        database.execute(
            """
            INSERT INTO jobs (job_id, project_id, chapter_id, job_type, status,
                              current_node, thread_id, created_at, updated_at)
            VALUES ('job-1', ?, ?, 'chapter_generate', 'running', ?, 'thread-1',
                    '2026-08-20T13:00:00+00:00', '2026-08-20T13:00:00+00:00')
            """,
            (project_id, chapter["chapter_id"], node),
        )
    return project_id


def test_running_node_marks_its_agents_running_with_elapsed(client: TestClient) -> None:
    """运行中的节点，其 Agent 报 running 且有已耗时。

    耗时来自 jobs.updated_at，是真实经过的时间。用一个很早的时间戳，
    所以耗时必须是个大正数——如果实现里拿错了字段（比如用 created_at
    算整个任务耗时，或者干脆返回 0），这条会失败。
    """
    _bind_all_slots(client)
    _seed_running_job(client, node="write_prose")

    body = client.get("/api/editorial/status").json()
    assert body["active_job_id"] == "job-1"
    assert body["active_job_node"] == "write_prose"
    assert body["active_job_elapsed_ms"] is not None
    assert body["active_job_elapsed_ms"] > 0

    cards = {card["agent_id"]: card for card in _all_cards(body)}
    prose = cards["prose_writer"]
    assert prose["activity"] == "running"
    assert prose["current_node"] == "write_prose"
    assert prose["elapsed_ms"] is not None and prose["elapsed_ms"] > 0

    # 其他 Agent 不该被标成 running。
    assert body["running_count"] == 1
    assert cards["reviewer_reader"]["activity"] != "running"


def test_multi_agent_node_marks_all_of_them(client: TestClient) -> None:
    """一个节点用多个 Agent 时全部标 running（三视角审校是一个 Crew）。"""
    _bind_all_slots(client)
    _seed_running_job(client, node="review_editorial")

    body = client.get("/api/editorial/status").json()
    running = {
        card["agent_id"] for card in _all_cards(body) if card["activity"] == "running"
    }
    assert running == {"reviewer_reader", "reviewer_professional", "reviewer_editor"}
    assert body["running_count"] == 3


@pytest.mark.parametrize(("node", "checks", "expected"), [
    ("review_editorial", [], {"reviewer_editor"}),
    ("review_specialists", [], set()),
    ("review_specialists", ["redline"], {"redline_checker"}),
])
def test_compact_running_roles_follow_selected_checks(client, monkeypatch, node, checks, expected):
    from types import SimpleNamespace
    from workflows.checkpointer import NovelOSCheckpointer

    _bind_all_slots(client)
    _seed_running_job(client, node=node)
    monkeypatch.setattr(NovelOSCheckpointer, "get_tuple", lambda *args: SimpleNamespace(checkpoint={
        "channel_values": {"workflow_profile": "compact", "intent_request": {"payload": {"specialist_checks": checks}}},
    }))
    body = client.get("/api/editorial/status").json()
    assert {card["agent_id"] for card in _all_cards(body) if card["activity"] == "running"} == expected


def test_deterministic_node_marks_nobody_and_says_why(client: TestClient) -> None:
    """确定性节点不标记任何 Agent，并说明这一步不调用 Agent（规格 7.5）。

    不说明的话，用户看到「有任务在跑但没有 Agent 在动」会以为界面坏了。
    """
    _bind_all_slots(client)
    _seed_running_job(client, node="build_context")

    body = client.get("/api/editorial/status").json()
    assert body["running_count"] == 0
    assert body["active_job_node"] == "build_context"
    assert "不调用 Agent" in body["message"]


def test_paused_job_does_not_mark_agents_running(client: TestClient) -> None:
    """暂停的任务不该让呼吸点一直呼吸——没有任何 Agent 在动。"""
    _bind_all_slots(client)
    project_id = _seed_running_job(client, node="write_prose")
    from database.connection import Database

    database: Database = client.app.state.db
    with database.transaction():
        database.execute("UPDATE jobs SET status = 'paused' WHERE job_id = 'job-1'")

    body = client.get("/api/editorial/status", params={"project_id": project_id}).json()
    assert body["running_count"] == 0
    assert body["active_job_status"] == "paused"
    assert "已暂停" in body["message"]


def test_awaiting_user_job_shows_node_but_nobody_running(client: TestClient) -> None:
    """等用户处理时保留节点名，但没有 Agent 在跑。"""
    _bind_all_slots(client)
    _seed_running_job(client, node="human_review_gate")
    from database.connection import Database

    database: Database = client.app.state.db
    with database.transaction():
        database.execute(
            "UPDATE jobs SET status = 'awaiting_user' WHERE job_id = 'job-1'"
        )

    body = client.get("/api/editorial/status").json()
    assert body["running_count"] == 0
    assert body["active_job_node"] == "human_review_gate"
    assert "等你处理" in body["message"]


def test_unknown_node_name_marks_nobody(client: TestClient) -> None:
    """未知节点名不猜。宁可没有 Agent 显示为运行中，也不标错一个。"""
    _bind_all_slots(client)
    _seed_running_job(client, node="some_future_node")

    body = client.get("/api/editorial/status").json()
    assert body["running_count"] == 0
