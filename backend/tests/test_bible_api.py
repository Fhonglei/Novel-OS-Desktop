"""Story Bible API 测试。

规格依据：第 26.3 节（接口清单）、第 10.1 节（三层分层）、
第 23.1 节（错误处理与中文文案）、最高原则 11、12、17。

## HTTP 状态码的约定

| 码 | 含义 | 用户的下一步 |
| --- | --- | --- |
| 400 | 参数有问题（契约校验失败、缺必填、类型不匹配） | 改参数重试 |
| 404 | 资产不存在或已被移除 | 查回收站，或确认 id |
| 409 | 参数没问题，但当前状态不允许（Canon 降级、类型禁止） | 换一种操作 |

400 与 409 的区分不是形式主义：前者是「你写错了」，
后者是「你没写错，但这件事在当前状态下做不了」。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from main import create_app, generate_launch_token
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
def project_id(client: TestClient) -> str:
    response = client.post("/api/projects", json={"title": "黑焰纪"})
    assert response.status_code == 201, response.text
    return response.json()["project_id"]


def create_character(client: TestClient, project_id: str, **overrides) -> dict:
    body = {
        "name": "林烬",
        "payload": {"identity": "被青岚宗放逐的前任少主", "appearance": "左眼有黑焰印记"},
        "tags": ["林烬", "黑焰"],
    }
    body.update(overrides)
    response = client.post(f"/api/projects/{project_id}/bible/character", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def message_of(response) -> str:
    return response.json()["detail"]["message"]


# ============================================================================
# 令牌校验覆盖新接口
# ============================================================================


class TestNewEndpointsRequireToken:
    """规格 19.2：前端所有请求必须携带启动令牌。

    Phase 0 的中间件对所有路径生效，但新增路由后要确认没有例外——
    一个漏校验的接口就足以让本地任意进程读写用户的设定库。
    """

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", "/api/projects"),
            ("POST", "/api/projects"),
            ("GET", "/api/projects/x/bible/character"),
            ("POST", "/api/projects/x/bible/character"),
            ("GET", "/api/projects/x/proposals"),
            ("POST", "/api/proposals/x/accept"),
            ("POST", "/api/proposals/x/reject"),
            ("GET", "/api/bible/character/x/history"),
            ("DELETE", "/api/bible/character/x"),
            ("POST", "/api/search"),
        ],
    )
    def test_missing_token_is_rejected(
        self, token: str, temp_data_dir: Path, method: str, path: str
    ) -> None:
        paths = RuntimePaths.resolve(str(temp_data_dir))
        app = create_app(launch_token=token, paths=paths)
        with TestClient(app) as bare_client:
            response = bare_client.request(method, path, json={})
        assert response.status_code == 401
        assert response.json()["error"] == "missing_launch_token"


# ============================================================================
# 16 类资产 CRUD
# ============================================================================


class TestAssetCrud:
    def test_create_defaults_to_candidate(
        self, client: TestClient, project_id: str
    ) -> None:
        asset = create_character(client, project_id)
        assert asset["status"] == "candidate"
        assert asset["lifecycle"] == "active"
        assert asset["affects_generation"] is False
        assert sorted(asset["allowed_transitions"]) == ["canon", "plan"]

    def test_create_canon_directly(self, client: TestClient, project_id: str) -> None:
        """规格 5.1：用户手动表单录入可以直接建 Canon。"""
        asset = create_character(client, project_id, status="canon")
        assert asset["status"] == "canon"
        assert asset["affects_generation"] is True

    def test_invalid_payload_returns_400_with_field_name(
        self, client: TestClient, project_id: str
    ) -> None:
        response = client.post(
            f"/api/projects/{project_id}/bible/character",
            json={"name": "林烬", "payload": {"身份": "前任少主"}},
        )
        assert response.status_code == 400
        assert "身份" in message_of(response)
        assert "custom_fields" in message_of(response)

    def test_unknown_asset_type_returns_422(
        self, client: TestClient, project_id: str
    ) -> None:
        """路径里的 asset_type 是枚举，FastAPI 在进入处理函数前就拒绝。"""
        response = client.post(
            f"/api/projects/{project_id}/bible/不存在的类型",
            json={"name": "x", "payload": {}},
        )
        assert response.status_code == 422

    def test_nonexistent_project_returns_404(self, client: TestClient) -> None:
        response = client.post(
            "/api/projects/no-such/bible/character",
            json={"name": "林烬", "payload": {}},
        )
        assert response.status_code == 404

    def test_list_all_layers_by_default(
        self, client: TestClient, project_id: str
    ) -> None:
        create_character(client, project_id, name="已确认", status="canon")
        create_character(client, project_id, name="待确认")

        response = client.get(f"/api/projects/{project_id}/bible/character")
        assert response.status_code == 200
        assert {a["name"] for a in response.json()} == {"已确认", "待确认"}

    def test_list_for_generation_excludes_candidate(
        self, client: TestClient, project_id: str
    ) -> None:
        """规格最高原则 17。Phase 4 的 Context Builder 会用这个参数。"""
        create_character(client, project_id, name="已确认", status="canon")
        create_character(client, project_id, name="待确认")

        response = client.get(
            f"/api/projects/{project_id}/bible/character", params={"for_generation": True}
        )
        assert [a["name"] for a in response.json()] == ["已确认"]

    def test_list_filtered_by_status(self, client: TestClient, project_id: str) -> None:
        create_character(client, project_id, name="已确认", status="canon")
        create_character(client, project_id, name="待确认")

        response = client.get(
            f"/api/projects/{project_id}/bible/character", params={"status": "canon"}
        )
        assert [a["name"] for a in response.json()] == ["已确认"]

    def test_list_filtered_by_tags(self, client: TestClient, project_id: str) -> None:
        create_character(client, project_id, name="林烬", tags=["黑焰"])
        create_character(client, project_id, name="苏挽", tags=["青岚宗"])

        response = client.get(
            f"/api/projects/{project_id}/bible/character", params={"tags": ["黑焰"]}
        )
        assert [a["name"] for a in response.json()] == ["林烬"]

    def test_get_single_asset(self, client: TestClient, project_id: str) -> None:
        asset = create_character(client, project_id)
        response = client.get(f"/api/bible/character/{asset['asset_id']}")
        assert response.status_code == 200
        assert response.json()["asset_id"] == asset["asset_id"]

    def test_type_mismatch_in_path_returns_400(
        self, client: TestClient, project_id: str
    ) -> None:
        """静默忽略路径里的类型会让「用角色的 URL 改了世界规则」无从发现。"""
        asset = create_character(client, project_id)
        response = client.get(f"/api/bible/world_rule/{asset['asset_id']}")
        assert response.status_code == 400
        assert "character" in message_of(response)
        assert "world_rule" in message_of(response)

    def test_update_candidate_needs_no_reason(
        self, client: TestClient, project_id: str
    ) -> None:
        asset = create_character(client, project_id)
        response = client.put(
            f"/api/bible/character/{asset['asset_id']}",
            json={"payload": {"identity": "改了"}},
        )
        assert response.status_code == 200
        assert response.json()["payload"]["identity"] == "改了"

    def test_update_canon_requires_reason(
        self, client: TestClient, project_id: str
    ) -> None:
        asset = create_character(client, project_id, status="canon")
        response = client.put(
            f"/api/bible/character/{asset['asset_id']}",
            json={"payload": {"identity": "改了"}},
        )
        assert response.status_code == 400
        assert "变更原因" in message_of(response)

    def test_update_canon_with_reason_succeeds(
        self, client: TestClient, project_id: str
    ) -> None:
        asset = create_character(client, project_id, status="canon")
        response = client.put(
            f"/api/bible/character/{asset['asset_id']}",
            json={"payload": {"identity": "青岚宗前任少主"}, "reason": "修正称号"},
        )
        assert response.status_code == 200
        assert response.json()["payload"]["identity"] == "青岚宗前任少主"

    def test_update_missing_asset_returns_404(self, client: TestClient) -> None:
        response = client.put("/api/bible/character/no-such", json={"name": "x"})
        assert response.status_code == 404

    def test_extra_field_in_request_body_is_rejected(
        self, client: TestClient, project_id: str
    ) -> None:
        """DTO 也是 extra="forbid"：拼错请求字段名要立刻报错。"""
        response = client.post(
            f"/api/projects/{project_id}/bible/character",
            json={"name": "林烬", "payload": {}, "statuss": "canon"},
        )
        assert response.status_code == 422


# ============================================================================
# 标签
# ============================================================================


class TestTags:
    def test_replace_tags(self, client: TestClient, project_id: str) -> None:
        asset = create_character(client, project_id, tags=["旧标签"])
        response = client.put(
            f"/api/bible/character/{asset['asset_id']}/tags", json=["新标签", "另一个"]
        )
        assert response.status_code == 200
        assert sorted(response.json()["tags"]) == ["另一个", "新标签"]

    def test_tag_list_with_counts(self, client: TestClient, project_id: str) -> None:
        create_character(client, project_id, name="林烬", tags=["青岚宗", "黑焰"])
        create_character(client, project_id, name="苏挽", tags=["青岚宗"])

        response = client.get(f"/api/projects/{project_id}/bible-tags")
        assert response.status_code == 200
        counts = {t["tag"]: t["asset_count"] for t in response.json()}
        assert counts == {"青岚宗": 2, "黑焰": 1}

    def test_tag_search_match_all(self, client: TestClient, project_id: str) -> None:
        create_character(client, project_id, name="林烬", tags=["青岚宗", "黑焰"])
        create_character(client, project_id, name="苏挽", tags=["青岚宗"])

        response = client.post(
            f"/api/projects/{project_id}/bible-search",
            params={"match_all": True},
            json=["青岚宗", "黑焰"],
        )
        assert response.status_code == 200
        assert [a["name"] for a in response.json()] == ["林烬"]

    def test_tag_search_defaults_to_any_match(
        self, client: TestClient, project_id: str
    ) -> None:
        create_character(client, project_id, name="林烬", tags=["青岚宗", "黑焰"])
        create_character(client, project_id, name="苏挽", tags=["青岚宗"])

        response = client.post(
            f"/api/projects/{project_id}/bible-search", json=["青岚宗", "黑焰"]
        )
        assert {a["name"] for a in response.json()} == {"林烬", "苏挽"}


# ============================================================================
# 提案流程
# ============================================================================


class TestProposalEndpoints:
    def test_pending_list(self, client: TestClient, project_id: str) -> None:
        create_character(client, project_id)
        response = client.get(f"/api/projects/{project_id}/proposals")
        assert response.status_code == 200
        assert len(response.json()) == 1

    def test_canon_asset_is_not_a_pending_proposal(
        self, client: TestClient, project_id: str
    ) -> None:
        create_character(client, project_id, status="canon")
        response = client.get(f"/api/projects/{project_id}/proposals")
        assert response.json() == []

    def test_accept_to_canon(self, client: TestClient, project_id: str) -> None:
        asset = create_character(client, project_id)
        response = client.post(
            f"/api/proposals/{asset['asset_id']}/accept",
            json={"target_status": "canon", "reason": "用户确认", "canon_since_chapter": 1},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "canon"
        assert body["canon_since_chapter"] == 1
        assert body["allowed_transitions"] == []

    def test_accept_defaults_to_canon(self, client: TestClient, project_id: str) -> None:
        """接受提案最常见的意图是「确认为事实」。"""
        asset = create_character(client, project_id)
        response = client.post(f"/api/proposals/{asset['asset_id']}/accept", json={})
        assert response.json()["status"] == "canon"

    def test_accept_as_plan(self, client: TestClient, project_id: str) -> None:
        asset = create_character(client, project_id)
        response = client.post(
            f"/api/proposals/{asset['asset_id']}/accept",
            json={"target_status": "plan", "reason": "先记为计划"},
        )
        assert response.json()["status"] == "plan"

    def test_canon_demotion_returns_409(
        self, client: TestClient, project_id: str
    ) -> None:
        """规格最高原则 13：Canon 不可自动降级。"""
        asset = create_character(client, project_id, status="canon")
        response = client.post(
            f"/api/proposals/{asset['asset_id']}/accept",
            json={"target_status": "candidate"},
        )
        assert response.status_code == 409
        assert "不可自动降级" in message_of(response)

    def test_reference_to_canon_returns_409(
        self, client: TestClient, project_id: str
    ) -> None:
        response = client.post(
            f"/api/projects/{project_id}/bible/reference",
            json={"name": "灵感片段", "payload": {"content": "某段环境描写"}},
        )
        asset_id = response.json()["asset_id"]

        response = client.post(f"/api/proposals/{asset_id}/accept", json={})
        assert response.status_code == 409
        assert "外部素材" in message_of(response)

    def test_accept_with_inline_edit(self, client: TestClient, project_id: str) -> None:
        asset = create_character(client, project_id)
        response = client.post(
            f"/api/proposals/{asset['asset_id']}/accept",
            json={
                "payload": {"identity": "青岚宗前任少主"},
                "reason": "确认时顺手修正",
            },
        )
        assert response.status_code == 200
        assert response.json()["payload"]["identity"] == "青岚宗前任少主"

    def test_reject_requires_reason(self, client: TestClient, project_id: str) -> None:
        asset = create_character(client, project_id)
        response = client.post(f"/api/proposals/{asset['asset_id']}/reject", json={})
        assert response.status_code == 422

    def test_reject_removes_from_pending(
        self, client: TestClient, project_id: str
    ) -> None:
        asset = create_character(client, project_id)
        response = client.post(
            f"/api/proposals/{asset['asset_id']}/reject",
            json={"reason": "与现有世界规则冲突"},
        )
        assert response.status_code == 200
        assert response.json()["lifecycle"] == "rejected"
        assert client.get(f"/api/projects/{project_id}/proposals").json() == []

    def test_rejecting_canon_returns_409(
        self, client: TestClient, project_id: str
    ) -> None:
        asset = create_character(client, project_id, status="canon")
        response = client.post(
            f"/api/proposals/{asset['asset_id']}/reject", json={"reason": "想撤回"}
        )
        assert response.status_code == 409
        assert "删除" in message_of(response)

    def test_accept_missing_asset_returns_404(self, client: TestClient) -> None:
        response = client.post("/api/proposals/no-such/accept", json={})
        assert response.status_code == 404


# ============================================================================
# 删除、回收站、恢复
# ============================================================================


class TestDeleteAndArchive:
    def test_delete_is_soft(self, client: TestClient, project_id: str) -> None:
        asset = create_character(client, project_id, status="canon")
        response = client.delete(
            f"/api/bible/character/{asset['asset_id']}", params={"reason": "重复录入"}
        )
        assert response.status_code == 200
        assert response.json()["lifecycle"] == "deleted"

        # 从正常查询消失。
        assert client.get(f"/api/bible/character/{asset['asset_id']}").status_code == 404
        assert client.get(f"/api/projects/{project_id}/bible/character").json() == []

    def test_deleted_asset_in_archive(self, client: TestClient, project_id: str) -> None:
        asset = create_character(client, project_id, status="canon")
        client.delete(f"/api/bible/character/{asset['asset_id']}")

        response = client.get(f"/api/projects/{project_id}/bible-archive")
        assert response.status_code == 200
        assert [(a["name"], a["lifecycle"]) for a in response.json()] == [
            ("林烬", "deleted")
        ]

    def test_archive_filtered_by_lifecycle(
        self, client: TestClient, project_id: str
    ) -> None:
        rejected = create_character(client, project_id, name="被否的")
        deleted = create_character(client, project_id, name="被删的", status="canon")
        client.post(f"/api/proposals/{rejected['asset_id']}/reject", json={"reason": "否"})
        client.delete(f"/api/bible/character/{deleted['asset_id']}")

        response = client.get(
            f"/api/projects/{project_id}/bible-archive", params={"lifecycle": "rejected"}
        )
        assert [a["name"] for a in response.json()] == ["被否的"]

    def test_archive_rejects_active_filter(
        self, client: TestClient, project_id: str
    ) -> None:
        response = client.get(
            f"/api/projects/{project_id}/bible-archive", params={"lifecycle": "active"}
        )
        assert response.status_code == 400

    def test_restore(self, client: TestClient, project_id: str) -> None:
        asset = create_character(client, project_id, status="canon")
        client.delete(f"/api/bible/character/{asset['asset_id']}")

        response = client.post(f"/api/bible/character/{asset['asset_id']}/restore")
        assert response.status_code == 200
        assert response.json()["lifecycle"] == "active"
        # 恢复不改分层。
        assert response.json()["status"] == "canon"

    def test_restore_active_asset_returns_409(
        self, client: TestClient, project_id: str
    ) -> None:
        asset = create_character(client, project_id)
        response = client.post(f"/api/bible/character/{asset['asset_id']}/restore")
        assert response.status_code == 409

    def test_history_survives_deletion(
        self, client: TestClient, project_id: str
    ) -> None:
        """「它当时为什么被删」正是用户最需要查的信息。"""
        asset = create_character(client, project_id, status="canon")
        client.delete(
            f"/api/bible/character/{asset['asset_id']}", params={"reason": "与另一条重复"}
        )

        response = client.get(f"/api/bible/character/{asset['asset_id']}/history")
        assert response.status_code == 200
        assert response.json()[0]["change_type"] == "delete"
        assert response.json()[0]["reason"] == "与另一条重复"


# ============================================================================
# 变更历史
# ============================================================================


class TestHistoryEndpoint:
    def test_full_lifecycle(self, client: TestClient, project_id: str) -> None:
        asset = create_character(client, project_id)
        client.post(
            f"/api/proposals/{asset['asset_id']}/accept", json={"reason": "确认"}
        )
        client.put(
            f"/api/bible/character/{asset['asset_id']}",
            json={"payload": {"identity": "改了"}, "reason": "修正"},
        )

        response = client.get(f"/api/bible/character/{asset['asset_id']}/history")
        assert [h["change_type"] for h in response.json()] == [
            "update",
            "status_change",
            "create",
        ]

    def test_attribution_is_user_for_api_writes(
        self, client: TestClient, project_id: str
    ) -> None:
        """经 HTTP 来的写入都是用户动作。"""
        asset = create_character(client, project_id, status="canon")
        response = client.get(f"/api/bible/character/{asset['asset_id']}/history")
        assert response.json()[0]["changed_by"] == "user"

    def test_agent_proposal_attribution(
        self, client: TestClient, project_id: str
    ) -> None:
        """Agent 提案落 candidate 记为 state_manager——

        不是用户直接动作，但也不是 Agent 自己写的库。
        """
        asset = create_character(
            client, project_id, proposed_by_agent="setting_structurer"
        )
        response = client.get(f"/api/bible/character/{asset['asset_id']}/history")
        assert response.json()[0]["changed_by"] == "state_manager"

    def test_missing_asset_returns_404(self, client: TestClient) -> None:
        assert client.get("/api/bible/character/no-such/history").status_code == 404


# ============================================================================
# 类型总览与便捷读取
# ============================================================================


class TestSummaryAndConvenienceEndpoints:
    def test_summary_lists_all_sixteen_types(
        self, client: TestClient, project_id: str
    ) -> None:
        response = client.get(f"/api/projects/{project_id}/bible")
        assert response.status_code == 200
        body = response.json()
        assert len(body) == 17
        assert all(item["label"] for item in body)

    def test_summary_counts_by_layer(self, client: TestClient, project_id: str) -> None:
        create_character(client, project_id, name="已确认", status="canon")
        create_character(client, project_id, name="待确认")

        response = client.get(f"/api/projects/{project_id}/bible")
        characters = next(i for i in response.json() if i["asset_type"] == "character")
        assert characters["canon_count"] == 1
        assert characters["candidate_count"] == 1

    def test_foreshadows_endpoint(self, client: TestClient, project_id: str) -> None:
        client.post(
            f"/api/projects/{project_id}/bible/foreshadow",
            json={
                "name": "黑焰印记",
                "payload": {
                    "hint_description": "左眼的印记偶尔发烫",
                    "expected_payoff_chapter": 50,
                },
            },
        )
        response = client.get(f"/api/projects/{project_id}/foreshadows")
        assert response.status_code == 200
        assert [a["name"] for a in response.json()] == ["黑焰印记"]

    def test_narrative_lines_endpoint(self, client: TestClient, project_id: str) -> None:
        client.post(
            f"/api/projects/{project_id}/bible/narrative_line",
            json={"name": "复仇主线", "payload": {"line_type": "main"}},
        )
        response = client.get(f"/api/projects/{project_id}/narrative-lines")
        assert [a["name"] for a in response.json()] == ["复仇主线"]

    def test_character_knowledge_endpoint(
        self, client: TestClient, project_id: str
    ) -> None:
        """规格第 20 章第 7 项：显式建模每个角色知道什么。"""
        character = create_character(client, project_id)
        client.post(
            f"/api/projects/{project_id}/bible/character_knowledge",
            json={
                "name": "林烬是否知道真实血脉",
                "payload": {
                    "character_asset_id": character["asset_id"],
                    "subject": "真实血脉",
                    "knowledge_level": "suspects",
                    "forbidden_before_chapter": 50,
                },
            },
        )
        # 另一个角色的知识状态不该混进来。
        other = create_character(client, project_id, name="苏挽")
        client.post(
            f"/api/projects/{project_id}/bible/character_knowledge",
            json={
                "name": "苏挽是否知道真实血脉",
                "payload": {
                    "character_asset_id": other["asset_id"],
                    "subject": "真实血脉",
                },
            },
        )

        response = client.get(f"/api/characters/{character['asset_id']}/knowledge")
        assert response.status_code == 200
        assert len(response.json()) == 1
        assert response.json()[0]["payload"]["knowledge_level"] == "suspects"

    def test_knowledge_endpoint_rejects_non_character(
        self, client: TestClient, project_id: str
    ) -> None:
        response = client.post(
            f"/api/projects/{project_id}/bible/world_rule",
            json={"name": "灵力法则", "payload": {"description": "灵力不可逆行"}},
        )
        asset_id = response.json()["asset_id"]

        response = client.get(f"/api/characters/{asset_id}/knowledge")
        assert response.status_code == 400
        assert "不是角色" in message_of(response)

    def test_character_facts_endpoint_is_empty_until_phase9(
        self, client: TestClient, project_id: str
    ) -> None:
        """事实断言由提交后闭环写入（Phase 9）。

        本阶段只提供读取接口，返回空是正常的——响应里带说明，
        避免用户以为是 bug（规格 23.1：不允许静默失败）。
        """
        character = create_character(client, project_id, status="canon")
        response = client.get(f"/api/characters/{character['asset_id']}/facts")
        assert response.status_code == 200
        body = response.json()
        assert body["facts"] == []
        assert "Phase 9" in body["note"]
