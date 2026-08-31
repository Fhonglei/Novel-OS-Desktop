"""从正文提取设定。

走的是规格 5.2 的结构化链路（`SettingStructurerAgent`，`setting_structuring` 槽位），
只把源文本换成一章**已确认**的正文，由用户在设定页主动发起。

不是规格 5.4：那条是章节确认后 Memory Agent 自动跑、产出 MemoryPatch 的提交后闭环，
测试在 `test_phase9_postcommit.py`。这里测的是手动触发、产出 bible 资产提案的那条。

## 三件最容易做错的事，各有断言

1. **只读已确认正文，不读草稿。** `chapters` 把 `content` 与 `draft_content` 分成两列，
   正是因为草稿不是事实（最高原则 13）。从草稿抽设定，会让设定库跟着一段可能被推翻的
   文字走——而等那段文字真被改掉，抽出的设定不会跟着回滚。

2. **抽出的一律是 candidate。** 即使提案项自称 plan。Agent 产出不是事实
   （最高原则 12、17），必须经用户在待确认列表里逐条拍板。

3. **部分成功要如实返回。** 提案阶段刻意不校验 payload（见 `SettingProposalItem.payload`
   的说明），落库时才校验，所以「抽出 3 条、存下 2 条」是常态而非异常。把它当整体失败
   回滚，用户连能存的那 2 条都拿不到；把失败的那条静默丢掉，用户不知道正文里还有东西
   没进来。所以两组一起返回，且失败项要带上已抽到的字段，好让用户照着手动补录。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agents.setting_structurer import SettingStructurerAgent
from main import create_app, generate_launch_token
from models.resolver import ModelNotBoundError
from providers.fake import FakeProvider, FakeProviderConfig
from schemas.model_config import CapabilitySlot
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths

# 提案里默认抽出的两条：一个角色、一个地点。都给足必填字段，
# 好让「正常路径」与「部分失败」两组测试互不干扰。
DEFAULT_ITEMS: list[dict[str, Any]] = [
    {
        "asset_type": "character",
        "name": "林烬",
        "payload": {"identity": "被青岚宗放逐的前任少主"},
        "summary": "左眼有黑焰印记的少年",
        "tags": ["林烬"],
        "evidence": "他抬起左眼，黑焰印记在暗处一跳。",
    },
    {
        "asset_type": "location",
        "name": "断魂崖",
        "payload": {"description": "青岚宗后山的断崖，风声终年不歇"},
    },
]


class FakeStructurerFactory:
    """假的 Agent 工厂。

    跑的是**真的** `SettingStructurerAgent`，只把 Provider 换成 FakeProvider：
    这样 Envelope 的校验、结构化解析、`SettingProposal` 的 model_validator
    全都真实生效，测试才不会绕过被测契约。
    """

    def __init__(
        self,
        *,
        items: list[dict[str, Any]] | None = None,
        open_questions: list[str] | None = None,
        broken: bool = False,
        unbound: bool = False,
    ) -> None:
        self._items = DEFAULT_ITEMS if items is None else items
        self._open_questions = open_questions or []
        self._broken = broken
        self._unbound = unbound
        #: 记录每次调用的 kwargs，供断言「送进去的是已确认正文」。
        self.calls: list[dict[str, Any]] = []

    def run_structurer(self, **kwargs: Any) -> Any:
        self.calls.append(dict(kwargs))
        if self._unbound:
            raise ModelNotBoundError(
                "setting_structurer", CapabilitySlot.SETTING_STRUCTURING
            )
        if self._broken:
            # 结构化输出解析失败 → Envelope.output is None。这里给一段
            # 根本不是 SettingProposal 的 JSON，让真实 Agent 自己判失败。
            provider = FakeProvider(FakeProviderConfig(
                structured_response={"这不是": "一个提案"}
            ))
        else:
            provider = FakeProvider(FakeProviderConfig(structured_response={
                "source_text": kwargs["source_text"],
                "items": self._items,
                "open_questions": self._open_questions,
            }))
        return SettingStructurerAgent(provider, model_id="fake/test-model").run(**kwargs)


@pytest.fixture
def token() -> str:
    return generate_launch_token()


def make_client(token: str, data_dir: Path, factory: Any) -> TestClient:
    paths = RuntimePaths.resolve(str(data_dir))
    app = create_app(launch_token=token, paths=paths)
    app.state.chat_agent_factory = factory
    client = TestClient(app)
    client.headers.update({TOKEN_HEADER: token})
    return client


@pytest.fixture
def factory() -> FakeStructurerFactory:
    return FakeStructurerFactory()


@pytest.fixture
def client(token: str, temp_data_dir: Path, factory: FakeStructurerFactory):
    with make_client(token, temp_data_dir, factory) as test_client:
        yield test_client


@pytest.fixture
def project_id(client: TestClient) -> str:
    response = client.post("/api/projects", json={"title": "黑焰纪"})
    assert response.status_code == 201, response.text
    return response.json()["project_id"]


@pytest.fixture
def volume_id(client: TestClient, project_id: str) -> str:
    response = client.post(
        f"/api/projects/{project_id}/volumes", json={"title": "第一卷"}
    )
    assert response.status_code == 201, response.text
    return response.json()["volume_id"]


def make_chapter(
    client: TestClient,
    volume_id: str,
    *,
    title: str = "第一章 放逐",
    content: str | None = None,
    draft: str | None = None,
) -> str:
    """建一章。`content` 走已确认正文，`draft` 走草稿，两者刻意分开。"""
    chapter_id = client.post(
        f"/api/volumes/{volume_id}/chapters", json={"title": title}
    ).json()["chapter_id"]
    body: dict[str, Any] = {}
    if content is not None:
        body["content"] = content
    if draft is not None:
        body["draft_content"] = draft
    if body:
        response = client.put(f"/api/chapters/{chapter_id}", json=body)
        assert response.status_code == 200, response.text
    return chapter_id


def extract(
    client: TestClient, project_id: str, chapter_id: str, **body: Any
):
    return client.post(
        f"/api/projects/{project_id}/chapters/{chapter_id}/extract-assets",
        json=body,
    )


def message_of(response) -> str:
    """错误文案。中文且说明下一步（规格 23.1）。"""
    detail = response.json()["detail"]
    return detail["message"] if isinstance(detail, dict) else str(detail)


# ============================================================================
# 令牌校验
# ============================================================================


def test_extract_requires_launch_token(token: str, temp_data_dir: Path) -> None:
    """规格 19.2：新接口不能是漏校验的那一个。

    这条接口会往设定库写数据，漏了令牌就等于让本机任意进程往用户的设定库塞东西。
    """
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as bare:
        response = bare.post(
            "/api/projects/x/chapters/y/extract-assets", json={}
        )
    assert response.status_code == 401
    assert response.json()["error"] == "missing_launch_token"


# ============================================================================
# 只读已确认正文（最高原则 13）
# ============================================================================


class TestOnlyConfirmedProse:
    def test_confirmed_prose_is_what_gets_sent(
        self,
        client: TestClient,
        project_id: str,
        volume_id: str,
        factory: FakeStructurerFactory,
    ) -> None:
        prose = "林烬抬起左眼，黑焰印记在暗处一跳。断魂崖的风声终年不歇。"
        chapter_id = make_chapter(client, volume_id, content=prose)

        response = extract(client, project_id, chapter_id)

        assert response.status_code == 200, response.text
        assert factory.calls[0]["source_text"] == prose

    def test_draft_only_chapter_is_refused_with_the_reason(
        self,
        client: TestClient,
        project_id: str,
        volume_id: str,
        factory: FakeStructurerFactory,
    ) -> None:
        """草稿不是事实。有草稿但没确认正文时必须拒绝，且说清为什么。

        返回空结果是更坏的做法：用户会以为「这一章确实没设定可抽」，
        而实际上是他还没确认这一章。
        """
        chapter_id = make_chapter(client, volume_id, draft="林烬是个草稿人物。")

        response = extract(client, project_id, chapter_id)

        assert response.status_code == 409, response.text
        text = message_of(response)
        assert "草稿" in text
        assert "确认" in text
        # 连 Agent 都不该被调用——没有可提取内容时不该白花一次模型调用。
        assert factory.calls == []

    def test_empty_chapter_is_refused(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        chapter_id = make_chapter(client, volume_id)
        response = extract(client, project_id, chapter_id)
        assert response.status_code == 409, response.text


# ============================================================================
# 抽出的一律是 candidate（最高原则 12、17）
# ============================================================================


class TestAlwaysCandidate:
    def test_created_assets_are_candidates(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        chapter_id = make_chapter(client, volume_id, content="正文若干。")

        result = extract(client, project_id, chapter_id).json()

        assert len(result["created"]) == 2
        for asset in result["created"]:
            assert asset["status"] == "candidate"
            # candidate 绝不自动进生成上下文（最高原则 17）。
            assert asset["affects_generation"] is False
            assert asset["proposed_by_agent"] == "setting_structurer"

    def test_plan_target_status_is_still_written_as_candidate(
        self, token: str, temp_data_dir: Path
    ) -> None:
        """提案项自称 plan 也照样落 candidate。

        `plan` 会进生成上下文（规格 10.1）。让 Agent 自己决定往里塞东西，
        等于绕过用户确认——想落 plan，用户在接受提案时选 plan 就是。
        """
        factory = FakeStructurerFactory(items=[{
            "asset_type": "character",
            "name": "林烬",
            "payload": {"identity": "少主"},
            "target_status": "plan",
        }])
        with make_client(token, temp_data_dir, factory) as client:
            project_id = client.post(
                "/api/projects", json={"title": "黑焰纪"}
            ).json()["project_id"]
            volume_id = client.post(
                f"/api/projects/{project_id}/volumes", json={"title": "第一卷"}
            ).json()["volume_id"]
            chapter_id = make_chapter(client, volume_id, content="正文若干。")

            result = extract(client, project_id, chapter_id).json()

        assert result["created"][0]["status"] == "candidate"

    def test_created_assets_appear_in_the_pending_list(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        """落库了才算数：提取完要能在待确认列表里看到。"""
        chapter_id = make_chapter(client, volume_id, content="正文若干。")
        extract(client, project_id, chapter_id)

        pending = client.get(f"/api/projects/{project_id}/proposals").json()

        assert sorted(item["name"] for item in pending) == ["断魂崖", "林烬"]


# ============================================================================
# 部分成功
# ============================================================================


class TestPartialSuccess:
    def test_invalid_item_is_skipped_and_the_rest_survive(
        self, token: str, temp_data_dir: Path
    ) -> None:
        """一条抽不全，不该拖垮其余条目。

        世界规则的 payload 必填 `description`（`schemas/bible.py` 的契约）。
        提案阶段不校验，落库时才校验——所以这一条注定失败，而角色那条应该照样存下。
        """
        factory = FakeStructurerFactory(items=[
            {
                "asset_type": "character",
                "name": "林烬",
                "payload": {"identity": "少主"},
            },
            {
                "asset_type": "world_rule",
                "name": "黑焰不可外传",
                # 缺 description：这正是 5.2 说的「Agent 可能抽不全」。
                "payload": {},
            },
        ])
        with make_client(token, temp_data_dir, factory) as client:
            project_id = client.post(
                "/api/projects", json={"title": "黑焰纪"}
            ).json()["project_id"]
            volume_id = client.post(
                f"/api/projects/{project_id}/volumes", json={"title": "第一卷"}
            ).json()["volume_id"]
            chapter_id = make_chapter(client, volume_id, content="正文若干。")

            response = extract(client, project_id, chapter_id)

        # 部分成功仍是 200：整体回滚会让用户连能存的那条都拿不到。
        assert response.status_code == 200, response.text
        result = response.json()
        assert [asset["name"] for asset in result["created"]] == ["林烬"]
        assert len(result["skipped"]) == 1

        skip = result["skipped"][0]
        assert skip["name"] == "黑焰不可外传"
        assert skip["asset_type"] == "world_rule"
        # 原因要是中文的、说得出缺什么，用户才知道去手动表单补哪一格。
        assert skip["reason"] != ""

    def test_skipped_item_carries_what_was_extracted(
        self, token: str, temp_data_dir: Path
    ) -> None:
        """失败项要带回已抽到的字段。

        丢掉它们，用户就得自己重读一遍正文。带回来，他可以照着手动表单补完
        缺的那一格——这正是「部分成功」相对「整体失败」的实际价值。
        """
        factory = FakeStructurerFactory(items=[{
            "asset_type": "world_rule",
            "name": "黑焰不可外传",
            "payload": {"rule_type": "magic", "scope": "青岚宗内"},
        }])
        with make_client(token, temp_data_dir, factory) as client:
            project_id = client.post(
                "/api/projects", json={"title": "黑焰纪"}
            ).json()["project_id"]
            volume_id = client.post(
                f"/api/projects/{project_id}/volumes", json={"title": "第一卷"}
            ).json()["volume_id"]
            chapter_id = make_chapter(client, volume_id, content="正文若干。")

            result = extract(client, project_id, chapter_id).json()

        assert result["created"] == []
        assert result["skipped"][0]["payload"] == {
            "rule_type": "magic", "scope": "青岚宗内"
        }

    def test_message_says_results_await_confirmation(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        """提示语必须说明「等你确认」。

        少了这半句，用户会以为设定库已经更新，接着按它写后续章节。
        """
        chapter_id = make_chapter(client, volume_id, content="正文若干。")
        result = extract(client, project_id, chapter_id).json()
        assert "确认" in result["message"]


# ============================================================================
# 限定类型
# ============================================================================


class TestTargetAssetType:
    def test_off_type_items_are_reported_not_silently_dropped(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        """只要角色时，抽出的地点不该被静默丢掉。

        静默丢弃会让用户误以为正文里没有地点可抽；如实报出来，他知道
        「不限定类型再跑一次就能拿到」。
        """
        chapter_id = make_chapter(client, volume_id, content="正文若干。")

        result = extract(
            client, project_id, chapter_id, target_asset_type="character"
        ).json()

        assert [asset["name"] for asset in result["created"]] == ["林烬"]
        assert [skip["name"] for skip in result["skipped"]] == ["断魂崖"]

    def test_unknown_asset_type_is_422(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        chapter_id = make_chapter(client, volume_id, content="正文若干。")
        response = extract(
            client, project_id, chapter_id, target_asset_type="不存在的类型"
        )
        assert response.status_code == 422


# ============================================================================
# 错误路径
# ============================================================================


class TestErrorPaths:
    def test_missing_chapter_is_404(
        self, client: TestClient, project_id: str
    ) -> None:
        response = extract(client, project_id, "chapter-does-not-exist")
        assert response.status_code == 404, response.text

    def test_chapter_from_another_project_is_refused(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        """跨项目引用一定是拼错了 id。

        放过去会把 A 书的正文抽成 B 书的设定，而那种污染事后极难分辨。
        """
        chapter_id = make_chapter(client, volume_id, content="正文若干。")
        other = client.post("/api/projects", json={"title": "另一部书"}).json()

        response = extract(client, other["project_id"], chapter_id)

        assert response.status_code == 404, response.text
        assert "项目" in message_of(response)

    def test_recycled_chapter_cannot_be_extracted(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        """回收站里的章节当作不存在。

        从已删章节提取，等于把用户删掉的内容以「新提案」的面目搬回设定库——
        用户根本不会联想到那是自己删掉的那一章。

        走 `POST /recycle`（软删）而不是 `DELETE`：硬删把 `chapters` 那一行
        物理删掉了，换任何实现都会 404，这条断言就证明不了「读的是
        `active_chapters` 视图」。软删只往 `chapter_lifecycle` 插一行，
        基表纹丝不动——只有真的读视图才会 404。
        """
        chapter_id = make_chapter(client, volume_id, content="写废了的一章。")
        recycled = client.post(f"/api/chapters/{chapter_id}/recycle")
        assert recycled.status_code == 200, recycled.text
        # 前提确认：基表里那一行还在，所以下面的 404 只能来自视图过滤。
        assert client.get(f"/api/chapters/{chapter_id}").status_code == 200

        response = extract(client, project_id, chapter_id)

        assert response.status_code == 404, response.text
        assert "回收站" in message_of(response)

    def test_restored_chapter_can_be_extracted_again(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        """恢复之后要能重新提取——否则「可撤销」只撤了一半。"""
        chapter_id = make_chapter(client, volume_id, content="正文若干。")
        client.post(f"/api/chapters/{chapter_id}/recycle")
        client.post(f"/api/chapters/{chapter_id}/restore")

        response = extract(client, project_id, chapter_id)

        assert response.status_code == 200, response.text

    def test_broken_structurer_output_is_502(
        self, token: str, temp_data_dir: Path
    ) -> None:
        """模型没给出可用结构化输出 → 502，不是 4xx。

        4xx 会让用户以为是自己填错了参数，去反复改——而这条只能重试或换模型。
        """
        factory = FakeStructurerFactory(broken=True)
        with make_client(token, temp_data_dir, factory) as client:
            project_id = client.post(
                "/api/projects", json={"title": "黑焰纪"}
            ).json()["project_id"]
            volume_id = client.post(
                f"/api/projects/{project_id}/volumes", json={"title": "第一卷"}
            ).json()["volume_id"]
            chapter_id = make_chapter(client, volume_id, content="正文若干。")

            response = extract(client, project_id, chapter_id)

        assert response.status_code == 502, response.text
        assert "设定整理" in message_of(response)

    def test_unbound_slot_is_503_naming_the_slot(
        self, token: str, temp_data_dir: Path
    ) -> None:
        """未绑定「设定整理」槽位 → 503，且说清要去配哪个槽位。

        规格 18.5、3.2：不得静默回退到任何内置模型。
        """
        factory = FakeStructurerFactory(unbound=True)
        with make_client(token, temp_data_dir, factory) as client:
            project_id = client.post(
                "/api/projects", json={"title": "黑焰纪"}
            ).json()["project_id"]
            volume_id = client.post(
                f"/api/projects/{project_id}/volumes", json={"title": "第一卷"}
            ).json()["volume_id"]
            chapter_id = make_chapter(client, volume_id, content="正文若干。")

            response = extract(client, project_id, chapter_id)

        assert response.status_code == 503, response.text
        text = message_of(response)
        assert "setting_structuring" in text
        assert "模型设置" in text


# ============================================================================
# 可追溯
# ============================================================================


class TestTraceability:
    def test_change_history_records_the_source_chapter_and_evidence(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        """变更历史要留下「这条设定当初凭什么来的」。

        几十章后回看，没有章节号与原文片段就只剩一个孤立结论，
        无法判断它是抽错了还是正文真这么写的。
        """
        chapter_id = make_chapter(client, volume_id, content="正文若干。")
        result = extract(client, project_id, chapter_id).json()
        asset = next(a for a in result["created"] if a["name"] == "林烬")

        history = client.get(
            f"/api/bible/character/{asset['asset_id']}/history"
        ).json()

        reasons = " ".join(entry["reason"] or "" for entry in history)
        assert "第 1 章" in reasons
        assert "黑焰印记" in reasons  # DEFAULT_ITEMS 里那条 evidence

    def test_open_questions_are_returned(
        self, token: str, temp_data_dir: Path
    ) -> None:
        """抽取时的疑问要带回来，不能替用户填默认值（规格 4.5）。"""
        factory = FakeStructurerFactory(
            open_questions=["没说清林烬是第几代少主"]
        )
        with make_client(token, temp_data_dir, factory) as client:
            project_id = client.post(
                "/api/projects", json={"title": "黑焰纪"}
            ).json()["project_id"]
            volume_id = client.post(
                f"/api/projects/{project_id}/volumes", json={"title": "第一卷"}
            ).json()["volume_id"]
            chapter_id = make_chapter(client, volume_id, content="正文若干。")

            result = extract(client, project_id, chapter_id).json()

        assert result["open_questions"] == ["没说清林烬是第几代少主"]

    def test_tags_from_the_proposal_are_kept(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        """标签决定这条设定将来是否被注入上下文（规格 11.2），不能丢。"""
        chapter_id = make_chapter(client, volume_id, content="正文若干。")
        result = extract(client, project_id, chapter_id).json()
        asset = next(a for a in result["created"] if a["name"] == "林烬")
        assert asset["tags"] == ["林烬"]

