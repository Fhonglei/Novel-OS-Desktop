"""批量导入设定文档。

这条链路补的缺口：在此之前唯一的设定抽取入口读的是**已确认章节正文**
（最高原则 13），所以「我手上有八份写好的设定文档」这件事没有任何一条路
能处理，用户只能对着几百个表单手工录入。

## 四件最容易做错的事，各有断言

1. **出计划不能调模型。** 用户有权在开跑之前知道「这份文件要花多少次调用」，
   而算这个数字本身就去花掉几十次调用是荒唐的。

2. **单块失败不能让整次失败。** 75 块里有几块模型输出不合结构是常态。
   回 5xx 会让前端循环停下，而正确行为是继续跑下一块。

3. **「这块没有设定」不是失败。** 索引表、卷首编辑说明确实抽不出东西，
   落 `skipped`。合成一个失败状态会让用户去反复重跑那些永远抽不出东西的块。

4. **抽出的一律是 candidate。** 这条链路没有任何路径能写 Canon
   （最高原则 12、13、17）。

## 为什么复用 `test_asset_extraction.FakeStructurerFactory`

它跑的是**真的** `SettingStructurerAgent`，只把 Provider 换成 FakeProvider，
所以 Envelope 校验、结构化解析、`SettingProposal` 的两个 model_validator
全都真实生效。自己再写一个假件会绕过这些契约——而其中一条正是
「空提案必须带解释」，那是本轮才加的。
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.test_asset_extraction import (  # noqa: F401  (fixtures)
    FakeStructurerFactory,
    make_client,
    project_id,
    token,
)

#: 一份缩小版的设定文档，形状照用户真实文件：一级标题 + 若干二级小节，
#: 小节之间用 `---` 分隔（用户四份文档全都这么写）。
SAMPLE_DOC = (
    "# 《测试之书》宇宙设定圣经\n\n"
    "> 正文永不解释本文档。\n\n"
    "## 卷首：三条地基\n\n"
    + "地基说明。" * 80 + "\n\n"
    "---\n\n"
    "## 01 甲文明\n\n"
    + "甲文明的档案正文。" * 80 + "\n\n"
    "---\n\n"
    "## 02 乙文明\n\n"
    + "乙文明的档案正文。" * 80 + "\n"
)


@pytest.fixture
def factory() -> FakeStructurerFactory:
    return FakeStructurerFactory()


@pytest.fixture
def client(token: str, temp_data_dir, factory: FakeStructurerFactory):
    with make_client(token, temp_data_dir, factory) as test_client:
        yield test_client


def _create(client: TestClient, project: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "title": "测试之书设定",
        "source_text": SAMPLE_DOC,
        "source_format": "md",
        # 显式压低切块目标，让这份缩小版文档真的切成多块。
        # 用默认的 3000 字符，整篇会作为一块整体返回——那样「多块推进」
        # 「面包屑」「部分失败」几组断言全都在空转，测试会通过但什么都没验。
        "target_chars": 400,
    }
    body.update(overrides)
    response = client.post(f"/api/projects/{project}/setting-imports", json=body)
    assert response.status_code == 201, response.text
    return response.json()


class TestPlanning:
    """建会话与出计划。这一步不调模型。"""

    def test_plan_does_not_call_the_model(
        self, client: TestClient, project_id: str, factory: FakeStructurerFactory
    ) -> None:
        """算「要花多少次调用」本身不能去花掉那些调用。"""
        _create(client, project_id)
        assert factory.calls == [], "出计划阶段调用了模型"

    def test_plan_reports_the_call_count(self, client: TestClient, project_id: str) -> None:
        """块数就是调用次数，必须出现在给用户看的那句话里。

        对按量计费的模型这是真金白银，用户有权在点「开始」之前知道。
        """
        session = _create(client, project_id)
        assert session["status"] == "planning"
        assert len(session["chunks"]) >= 2
        assert str(len(session["chunks"])) in session["message"]
        assert "调用" in session["message"]

    def test_plan_carries_heading_breadcrumbs(
        self, client: TestClient, project_id: str
    ) -> None:
        """面包屑要在计划里就能看到——用户靠它判断切点对不对。"""
        session = _create(client, project_id)
        joined = [" › ".join(chunk["heading_path"]) for chunk in session["chunks"]]
        assert any("01 甲文明" in item for item in joined), joined

    def test_all_chunks_start_pending(self, client: TestClient, project_id: str) -> None:
        session = _create(client, project_id)
        assert all(chunk["status"] == "pending" for chunk in session["chunks"])
        assert session["pending_count"] == len(session["chunks"])
        assert session["created_total"] == 0

    def test_empty_source_is_rejected_with_reason(
        self, client: TestClient, project_id: str
    ) -> None:
        response = client.post(
            f"/api/projects/{project_id}/setting-imports",
            json={"source_text": "   \n\n  ", "title": "空的"},
        )
        # Pydantic 的 min_length 先拦下纯空白（strip 之后为空）→ 422；
        # 有实质内容但无可切块时才走到服务层的 400。两者都不能是 500。
        assert response.status_code in (400, 422), response.text

    def test_oversized_source_is_rejected(
        self, client: TestClient, project_id: str
    ) -> None:
        """上限的理由是模型调用次数，不是磁盘——错误文案要说清这一点，
        否则用户会去找「怎么放宽文件大小限制」。"""
        response = client.post(
            f"/api/projects/{project_id}/setting-imports",
            json={"source_text": "字" * 400_001, "title": "太长"},
        )
        assert response.status_code == 400, response.text
        assert "调用" in response.json()["detail"]["message"]

    def test_unknown_project_is_rejected(self, client: TestClient) -> None:
        response = client.post(
            "/api/projects/no-such-project/setting-imports",
            json={"source_text": SAMPLE_DOC},
        )
        assert response.status_code == 400, response.text


class TestRunningChunks:
    """逐块推进。"""

    def test_run_extracts_and_persists_candidates(
        self, client: TestClient, project_id: str
    ) -> None:
        session = _create(client, project_id)
        response = client.post(f"/api/setting-imports/{session['session_id']}/run")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["chunk"]["status"] == "done"
        assert len(body["created"]) == 2
        # 抽出的一律是 candidate，即使提案项自称别的（最高原则 12）。
        assert all(asset["status"] == "candidate" for asset in body["created"])

    def test_created_asset_ids_survive_reloading_and_confirmation(
        self, client: TestClient, project_id: str
    ) -> None:
        """本批候选定位使用持久化编号；确认后来源关联仍保留。"""
        session = _create(client, project_id)
        body = client.post(f"/api/setting-imports/{session['session_id']}/run").json()
        ids = [asset["asset_id"] for asset in body["created"]]
        assert ids
        assert body["chunk"]["created_asset_ids"] == ids
        first = body["created"][0]
        confirmed = client.post(f"/api/proposals/{first['asset_id']}/accept", json={"target_status": "plan"})
        assert confirmed.status_code == 200, confirmed.text
        reloaded = client.get(f"/api/setting-imports/{session['session_id']}").json()
        assert reloaded["chunks"][0]["created_asset_ids"] == ids
        pending = client.get(f"/api/projects/{project_id}/proposals").json()
        remaining = {asset["asset_id"] for asset in pending} & set(ids)
        assert first["asset_id"] not in remaining

    def test_run_sends_the_breadcrumb_to_the_model(
        self, client: TestClient, project_id: str, factory: FakeStructurerFactory
    ) -> None:
        """`### 1.1 六纪` 单独喂过去，「六纪」属于什么范畴就丢了。"""
        session = _create(client, project_id)
        # 第一块是文档开头（含 h1 标题），跑到有面包屑的那一块为止。
        for _ in range(len(session["chunks"])):
            client.post(f"/api/setting-imports/{session['session_id']}/run")
        sent = "\n".join(call["source_text"] for call in factory.calls)
        assert "所属层级：" in sent, "面包屑没有送进模型"

    def test_change_history_records_which_chunk_it_came_from(
        self, client: TestClient, project_id: str
    ) -> None:
        """几十章后回看，没有出处就只剩一个孤立结论。

        出处要带文档名与块序号，不只有小节名：用户会分几次导入好几份文档。
        """
        session = _create(client, project_id)
        body = client.post(
            f"/api/setting-imports/{session['session_id']}/run"
        ).json()
        asset = body["created"][0]
        history = client.get(
            f"/api/bible/{asset['asset_type']}/{asset['asset_id']}/history"
        )
        assert history.status_code == 200, history.text
        reasons = " ".join(entry.get("reason") or "" for entry in history.json())
        assert "测试之书设定" in reasons
        assert "第 1 块" in reasons

    def test_run_advances_one_chunk_at_a_time(
        self, client: TestClient, project_id: str
    ) -> None:
        session = _create(client, project_id)
        total = len(session["chunks"])
        first = client.post(f"/api/setting-imports/{session['session_id']}/run").json()
        assert first["pending_count"] == total - 1
        assert first["session_status"] == "running"

    def test_running_all_chunks_finishes_the_session(
        self, client: TestClient, project_id: str
    ) -> None:
        session = _create(client, project_id)
        for _ in range(len(session["chunks"])):
            client.post(f"/api/setting-imports/{session['session_id']}/run")
        final = client.get(f"/api/setting-imports/{session['session_id']}").json()
        assert final["status"] == "done"
        assert final["pending_count"] == 0

    def test_run_past_the_end_is_not_an_error(
        self, client: TestClient, project_id: str
    ) -> None:
        """没有待办块时回 200 加一句说明，不是 4xx。

        前端是循环调用的，多调一次很正常。回 4xx 会让循环的最后一轮
        看起来像出错了。
        """
        session = _create(client, project_id)
        for _ in range(len(session["chunks"]) + 2):
            response = client.post(f"/api/setting-imports/{session['session_id']}/run")
            assert response.status_code == 200, response.text
        assert response.json()["chunk"]["seq"] == -1

    def test_specific_chunk_can_be_targeted(
        self, client: TestClient, project_id: str
    ) -> None:
        session = _create(client, project_id)
        target = session["chunks"][-1]
        body = client.post(
            f"/api/setting-imports/{session['session_id']}/run",
            params={"chunk_id": target["chunk_id"]},
        ).json()
        assert body["chunk"]["chunk_id"] == target["chunk_id"]


class TestEmptyChunkIsNotFailure:
    """「这块确实没有设定」与「抽取失败」必须分开。"""

    def test_empty_proposal_marks_chunk_skipped(
        self, token: str, temp_data_dir, project_id: str
    ) -> None:
        """索引表那种块抽不出东西是正常结果，落 skipped 而不是 failed。

        合成一个失败状态会让用户去反复重跑那些永远抽不出东西的块。
        """
        factory = FakeStructurerFactory(
            items=[], open_questions=["这一段是目录索引，没有可结构化的设定。"]
        )
        with make_client(token, temp_data_dir, factory) as client:
            project = client.post("/api/projects", json={"title": "空抽测试"}).json()
            session = _create(client, project["project_id"])
            body = client.post(f"/api/setting-imports/{session['session_id']}/run").json()
            assert body["chunk"]["status"] == "skipped"
            assert body["created"] == []
            assert "不算失败" in body["message"], body["message"]

    def test_empty_proposal_without_reason_is_rejected_by_the_contract(
        self, token: str, temp_data_dir
    ) -> None:
        """空提案不带解释 = 与模型偷懒长得一样，契约要拦下来。

        `SettingProposal.check_empty_is_explained` 守的就是这条。不带解释的
        空结果会被 Agent 判成结构错误，于是这一块落 failed —— 那是对的，
        它确实需要重跑。
        """
        factory = FakeStructurerFactory(items=[], open_questions=[])
        with make_client(token, temp_data_dir, factory) as client:
            project = client.post("/api/projects", json={"title": "无解释空抽"}).json()
            session = _create(client, project["project_id"])
            body = client.post(f"/api/setting-imports/{session['session_id']}/run").json()
            assert body["chunk"]["status"] == "failed"

    def test_open_questions_are_kept_on_the_chunk(
        self, token: str, temp_data_dir
    ) -> None:
        """有疑问要问，不替用户填默认值（规格 4.5）。"""
        factory = FakeStructurerFactory(
            open_questions=["没说清这条红线到第几章解除。"]
        )
        with make_client(token, temp_data_dir, factory) as client:
            project = client.post("/api/projects", json={"title": "疑问保留"}).json()
            session = _create(client, project["project_id"])
            body = client.post(f"/api/setting-imports/{session['session_id']}/run").json()
            assert body["chunk"]["open_questions"] == [
                "没说清这条红线到第几章解除。"
            ]


class TestPartialFailure:
    """单块失败不是整次失败。"""

    def test_broken_output_marks_only_that_chunk_failed(
        self, token: str, temp_data_dir
    ) -> None:
        """回 200 而不是 5xx：前端是循环调用的，5xx 会让它停在第一个坏块上。

        而正确行为是继续跑——75 块里有几块模型输出不合结构是常态。
        """
        factory = FakeStructurerFactory(broken=True)
        with make_client(token, temp_data_dir, factory) as client:
            project = client.post("/api/projects", json={"title": "坏输出"}).json()
            session = _create(client, project["project_id"])
            response = client.post(f"/api/setting-imports/{session['session_id']}/run")
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["chunk"]["status"] == "failed"
            assert body["chunk"]["error"]
            assert "其余块不受影响" in body["message"]

    def test_retry_failed_resets_only_failed_chunks(
        self, token: str, temp_data_dir
    ) -> None:
        """重跑只放回 failed，不动 skipped——重跑 skipped 只会再花一次调用
        换同一个结论。"""
        factory = FakeStructurerFactory(broken=True)
        with make_client(token, temp_data_dir, factory) as client:
            project = client.post("/api/projects", json={"title": "重跑"}).json()
            session = _create(client, project["project_id"])
            sid = session["session_id"]
            for _ in range(len(session["chunks"])):
                client.post(f"/api/setting-imports/{sid}/run")
            before = client.get(f"/api/setting-imports/{sid}").json()
            assert before["failed_count"] > 0
            assert before["pending_count"] == 0

            after = client.post(f"/api/setting-imports/{sid}/retry-failed").json()
            assert after["failed_count"] == 0
            assert after["pending_count"] == before["failed_count"]

    def test_unbound_slot_returns_503_not_a_failed_chunk(
        self, token: str, temp_data_dir
    ) -> None:
        """槽位没绑模型时每一块都会失败，继续跑只是白耗时间——所以这一种
        要回 5xx 让前端停下，并提示去配置（规格 18.5、3.2）。"""
        factory = FakeStructurerFactory(unbound=True)
        with make_client(token, temp_data_dir, factory) as client:
            project = client.post("/api/projects", json={"title": "未绑定"}).json()
            session = _create(client, project["project_id"])
            response = client.post(f"/api/setting-imports/{session['session_id']}/run")
            assert response.status_code == 503, response.text
            assert response.json()["detail"]["error"] == "model_not_bound"


class TestSessionLifecycle:
    def test_cancel_keeps_extracted_proposals(
        self, client: TestClient, project_id: str
    ) -> None:
        """停下不删已抽出的提案——那些是用户的东西。"""
        session = _create(client, project_id)
        sid = session["session_id"]
        client.post(f"/api/setting-imports/{sid}/run")
        cancelled = client.post(f"/api/setting-imports/{sid}/cancel").json()
        assert cancelled["status"] == "cancelled"
        assert cancelled["created_total"] == 2

    def test_cancel_is_not_silently_undone_by_running_a_chunk(
        self, client: TestClient, project_id: str
    ) -> None:
        """用户明确停过，手点某一块不该让状态悄悄回到 running——
        那会让「我停了」这个动作看起来没生效。"""
        session = _create(client, project_id)
        sid = session["session_id"]
        client.post(f"/api/setting-imports/{sid}/cancel")
        client.post(f"/api/setting-imports/{sid}/run")
        assert client.get(f"/api/setting-imports/{sid}").json()["status"] == "cancelled"

    def test_delete_session_keeps_the_proposals(
        self, client: TestClient, project_id: str
    ) -> None:
        """删过程记录不该带走产物：那会让用户点一下「清理导入历史」
        就丢掉几十条还没确认的设定。"""
        session = _create(client, project_id)
        sid = session["session_id"]
        created = client.post(f"/api/setting-imports/{sid}/run").json()["created"]
        asset = created[0]

        response = client.delete(f"/api/setting-imports/{sid}")
        assert response.status_code == 200, response.text
        assert "没有被删" in response.json()["message"]

        still_there = client.get(f"/api/bible/{asset['asset_type']}/{asset['asset_id']}")
        assert still_there.status_code == 200, "删导入记录带走了已抽出的提案"

    def test_list_sessions_is_scoped_to_the_project(
        self, client: TestClient, project_id: str
    ) -> None:
        other = client.post("/api/projects", json={"title": "另一本"}).json()["project_id"]
        _create(client, project_id)
        assert len(client.get(f"/api/projects/{project_id}/setting-imports").json()) == 1
        assert client.get(f"/api/projects/{other}/setting-imports").json() == []

    def test_missing_session_is_404_with_a_reassuring_message(
        self, client: TestClient
    ) -> None:
        response = client.get("/api/setting-imports/no-such-session")
        assert response.status_code == 404, response.text
        # 记录没了不等于设定没了，这一点要说出来。
        assert "提案不受影响" in response.json()["detail"]["message"]

    def test_chunk_source_can_be_read_back(
        self, client: TestClient, project_id: str
    ) -> None:
        """「这块抽错了，我看看它到底写了什么」——没有这个入口，用户只能
        回原文件里数标题，而硬切块与文件里的小节不是一对一。"""
        session = _create(client, project_id)
        chunk = session["chunks"][1]
        response = client.get(
            f"/api/setting-imports/{session['session_id']}"
            f"/chunks/{chunk['chunk_id']}/source"
        )
        assert response.status_code == 200, response.text
        assert len(response.json()["source_text"]) == chunk["char_count"]


class TestCanonGate:
    """这条链路不得写 Canon（最高原则 12、13、17）。"""

    def test_no_extracted_asset_is_canon(
        self, token: str, temp_data_dir
    ) -> None:
        """即使提案项自称 plan 也一样落 candidate。

        `target_status` 的类型已经排除了 canon，这条断言守的是落库那一步：
        `_persist` 里写死 `AssetStatus.CANDIDATE`，将来有人把它改成
        「按提案项的意愿」时这里会立刻失败。
        """
        factory = FakeStructurerFactory(items=[{
            "asset_type": "character",
            "name": "自称已确认的角色",
            "payload": {"identity": "测试用"},
            "target_status": "plan",
        }])
        with make_client(token, temp_data_dir, factory) as client:
            project = client.post("/api/projects", json={"title": "闸门"}).json()
            pid = project["project_id"]
            session = _create(client, pid)
            client.post(f"/api/setting-imports/{session['session_id']}/run")
            assets = client.get(f"/api/projects/{pid}/bible/character").json()
            assert assets, "什么都没抽出来，这条断言就没有意义"
            assert all(item["status"] == "candidate" for item in assets)
