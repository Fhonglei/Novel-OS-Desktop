"""能力槽位的备用候选（迁移 015）。

## 这个文件最要紧的一条

**候选不参与模型解析。** `ModelResolver` 刻意不做 fallback，理由是静默换模型
会让不同章节被不同模型写而用户不知情，几十章后表现为文风漂移且极难追查。
本文件有一组用例专门断言：登记了候选之后，解析结果与没登记时完全一样，
解析失败时也仍然抛错而不是回落到候选。

那一组是这块功能的安全底线——它红了说明「弹确认让用户选」已经退化成了
「悄悄换一个」。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from database.connection import Database
from database.model_config_store import ModelConfigError, ModelConfigStore
from main import create_app, generate_launch_token
from models.resolver import ModelNotBoundError, ModelResolver
from schemas.model_config import CapabilitySlot
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths

#: 占位 wire ID。架构守卫会扫全库的真实模型名字面量（最高原则 15），
#: 测试文件也在扫描范围内。
WIRE_A = "wire-model-a"
WIRE_B = "wire-model-b"
WIRE_C = "wire-model-c"

SLOT = "creative_longform"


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
def store(db: Database) -> ModelConfigStore:
    return ModelConfigStore(db)


@pytest.fixture
def models(client: TestClient) -> dict[str, str]:
    """建一个 Provider 与三条模型配置，返回 wire ID → model_config_id。"""
    provider = client.post("/api/providers", json={
        "display_name": "测试供应商",
        "provider_type": "openai_compatible",
        "base_url": "https://example.invalid",
        "api_key": "sk-test-0000",
    }).json()
    ids: dict[str, str] = {}
    for wire in (WIRE_A, WIRE_B, WIRE_C):
        created = client.post("/api/models", json={
            "provider_id": provider["provider_id"],
            "wire_model_id": wire,
            "display_name": wire.upper(),
            "context_window": 128_000,
        })
        assert created.status_code == 201, created.text
        ids[wire] = created.json()["model_config_id"]
    return ids


def bind_primary(client: TestClient, model_config_id: str) -> None:
    response = client.put(f"/api/capability-bindings/{SLOT}", json={
        "model_config_id": model_config_id, "context_budget": None,
    })
    assert response.status_code == 200, response.text


def fallbacks(client: TestClient) -> dict:
    response = client.get(f"/api/capability-bindings/{SLOT}/fallbacks")
    assert response.status_code == 200, response.text
    return dict(response.json())


def add(client: TestClient, model_config_id: str, note: str | None = None) -> dict:
    payload: dict = {"model_config_id": model_config_id}
    if note is not None:
        payload["note"] = note
    response = client.post(f"/api/capability-bindings/{SLOT}/fallbacks", json=payload)
    assert response.status_code == 201, response.text
    return dict(response.json())


class TestResolverIsUntouched:
    """这一组是底线：候选绝不能进解析链。"""

    def test_resolution_is_identical_with_and_without_candidates(
        self, client: TestClient, db: Database, models: dict[str, str]
    ) -> None:
        bind_primary(client, models[WIRE_A])
        resolver = ModelResolver(db)
        before = resolver.resolve_capability_slot(CapabilitySlot.CREATIVE_LONGFORM)

        add(client, models[WIRE_B])
        add(client, models[WIRE_C])
        after = ModelResolver(db).resolve_capability_slot(
            CapabilitySlot.CREATIVE_LONGFORM
        )

        # 登记候选不改变解析结果。变了就说明它进了解析链。
        assert after.resolved_model.wire_model_id == before.resolved_model.wire_model_id
        assert after.resolved_model.wire_model_id == WIRE_A

    def test_unbound_slot_still_raises_even_with_candidates_registered(
        self, client: TestClient, db: Database, models: dict[str, str]
    ) -> None:
        """主模型解除绑定后仍然阻断，不回落到候选。

        回落就是静默换模型——正是 resolver 那条注释拒绝的东西。
        """
        bind_primary(client, models[WIRE_A])
        add(client, models[WIRE_B])
        # 解除主模型绑定，候选仍在。
        client.put(f"/api/capability-bindings/{SLOT}", json={
            "model_config_id": None, "context_budget": None,
        })

        with pytest.raises(ModelNotBoundError):
            ModelResolver(db).resolve_capability_slot(CapabilitySlot.CREATIVE_LONGFORM)

    def test_contract_has_no_auto_switch_field(
        self, client: TestClient, models: dict[str, str]
    ) -> None:
        """契约里不能出现「自动切换」类字段。

        一旦有了 `auto_switch`，下一步就会有人把它默认打开。这条断言让那个
        方向需要先改测试——也就是需要有人明确决定要这么做。
        """
        bind_primary(client, models[WIRE_A])
        body = add(client, models[WIRE_B])
        for forbidden in ("auto_switch", "retry_automatically", "auto_fallback"):
            assert forbidden not in body
            assert forbidden not in body["candidates"][0]


class TestEmptyStatesAreDistinct:
    """三种空各说各的话：主模型没绑、没登记候选、候选全停用。"""

    def test_unbound_primary(self, client: TestClient) -> None:
        body = fallbacks(client)
        assert body["primary_model_config_id"] is None
        assert "还没有绑定主模型" in body["message"]

    def test_no_candidates_says_it_will_ask_not_switch(
        self, client: TestClient, models: dict[str, str]
    ) -> None:
        bind_primary(client, models[WIRE_A])
        body = fallbacks(client)
        assert body["candidates"] == []
        # 文案必须点明不会自动切换——这是这块功能与设计稿最大的差别。
        assert "不会自动切换" in body["message"]

    def test_all_candidates_disabled(
        self, client: TestClient, models: dict[str, str]
    ) -> None:
        bind_primary(client, models[WIRE_A])
        add(client, models[WIRE_B])
        client.patch(f"/api/models/{models[WIRE_B]}", json={"enabled": False})

        body = fallbacks(client)
        assert body["usable_count"] == 0
        assert "全都被停用" in body["message"]
        # 停用的候选仍要显示出来：悄悄少一个选项会让用户以为自己没登记过。
        assert len(body["candidates"]) == 1
        assert body["candidates"][0]["enabled"] is False

    def test_unknown_slot_is_422(self, client: TestClient) -> None:
        response = client.get("/api/capability-bindings/nope/fallbacks")
        assert response.status_code == 422


class TestCrud:
    def test_priority_starts_at_one_and_stays_dense(
        self, client: TestClient, models: dict[str, str]
    ) -> None:
        bind_primary(client, models[WIRE_A])
        add(client, models[WIRE_B])
        body = add(client, models[WIRE_C])
        assert [item["priority"] for item in body["candidates"]] == [1, 2]
        assert [item["wire_model_id"] for item in body["candidates"]] == [WIRE_B, WIRE_C]

    def test_wire_id_comes_from_the_identity_table(
        self, client: TestClient, models: dict[str, str]
    ) -> None:
        """wire ID 必须经 model_config_identity 取（迁移 013）。

        直接读 model_configs.model_name 会在用户改过 wire ID 后拿到旧值——
        那正是本轮 503 故障的根因。
        """
        bind_primary(client, models[WIRE_A])
        add(client, models[WIRE_B])
        client.patch(f"/api/models/{models[WIRE_B]}", json={"wire_model_id": "wire-changed"})

        body = fallbacks(client)
        assert body["candidates"][0]["wire_model_id"] == "wire-changed"

    def test_note_is_kept(self, client: TestClient, models: dict[str, str]) -> None:
        # 半年后回看时，「为什么这里备的是它」通常已经想不起来。
        bind_primary(client, models[WIRE_A])
        body = add(client, models[WIRE_B], note="便宜且够用")
        assert body["candidates"][0]["note"] == "便宜且够用"

    def test_reorder_renumbers_densely(
        self, client: TestClient, models: dict[str, str]
    ) -> None:
        bind_primary(client, models[WIRE_A])
        add(client, models[WIRE_B])
        body = add(client, models[WIRE_C])
        third = next(
            item for item in body["candidates"] if item["wire_model_id"] == WIRE_C
        )

        moved = client.patch(
            f"/api/fallbacks/{third['fallback_id']}", json={"priority": 1}
        ).json()
        assert [item["wire_model_id"] for item in moved["candidates"]] == [WIRE_C, WIRE_B]
        assert [item["priority"] for item in moved["candidates"]] == [1, 2]

    def test_delete_renumbers_the_rest(
        self, client: TestClient, models: dict[str, str]
    ) -> None:
        bind_primary(client, models[WIRE_A])
        first = add(client, models[WIRE_B])["candidates"][0]
        add(client, models[WIRE_C])

        body = client.delete(f"/api/fallbacks/{first['fallback_id']}").json()
        assert [item["wire_model_id"] for item in body["candidates"]] == [WIRE_C]
        assert [item["priority"] for item in body["candidates"]] == [1]

    def test_primary_cannot_be_its_own_fallback(
        self, client: TestClient, models: dict[str, str]
    ) -> None:
        """失败时给出的选项应该是「换成别的」。"""
        bind_primary(client, models[WIRE_A])
        response = client.post(f"/api/capability-bindings/{SLOT}/fallbacks", json={
            "model_config_id": models[WIRE_A],
        })
        assert response.status_code == 400
        assert "主模型" in response.json()["detail"]["message"]

    def test_duplicate_candidate_is_rejected(
        self, client: TestClient, models: dict[str, str]
    ) -> None:
        # 重复项会让确认闸门上出现两个一模一样的选项。
        bind_primary(client, models[WIRE_A])
        add(client, models[WIRE_B])
        response = client.post(f"/api/capability-bindings/{SLOT}/fallbacks", json={
            "model_config_id": models[WIRE_B],
        })
        assert response.status_code == 400
        assert "重复登记" in response.json()["detail"]["message"]

    def test_unknown_model_is_rejected(self, client: TestClient, models: dict[str, str]) -> None:
        bind_primary(client, models[WIRE_A])
        response = client.post(f"/api/capability-bindings/{SLOT}/fallbacks", json={
            "model_config_id": "nope",
        })
        assert response.status_code == 400

    def test_unknown_fallback_is_404(self, client: TestClient) -> None:
        assert client.delete("/api/fallbacks/nope").status_code == 404
        assert client.patch(
            "/api/fallbacks/nope", json={"priority": 1}
        ).status_code == 404

    def test_slots_are_independent(
        self, client: TestClient, models: dict[str, str]
    ) -> None:
        bind_primary(client, models[WIRE_A])
        add(client, models[WIRE_B])

        other = client.get("/api/capability-bindings/review_reasoning/fallbacks").json()
        assert other["candidates"] == []


class TestCascades:
    def test_deleting_a_model_removes_its_candidacy(
        self, client: TestClient, models: dict[str, str]
    ) -> None:
        """指向已删模型的候选会变成一个点了必然失败的选项，所以要连带删掉。"""
        bind_primary(client, models[WIRE_A])
        add(client, models[WIRE_B])
        assert client.delete(f"/api/models/{models[WIRE_B]}").status_code == 200
        assert fallbacks(client)["candidates"] == []

    def test_unbinding_primary_keeps_candidates(
        self, client: TestClient, models: dict[str, str]
    ) -> None:
        """解除主模型绑定不该清掉候选：用户很可能只是换主模型。"""
        bind_primary(client, models[WIRE_A])
        add(client, models[WIRE_B])
        client.put(f"/api/capability-bindings/{SLOT}", json={
            "model_config_id": None, "context_budget": None,
        })
        assert len(fallbacks(client)["candidates"]) == 1


class TestStoreGuards:
    def test_add_to_unbound_slot_is_allowed(
        self, store: ModelConfigStore, client: TestClient, models: dict[str, str]
    ) -> None:
        """主模型没绑也能先登记候选。

        配置顺序不该被强制：用户可能先想清楚备用方案再定主模型。
        界面上的 message 会说清「先绑主模型」。
        """
        store.add_fallback(
            CapabilitySlot.CREATIVE_LONGFORM, model_config_id=models[WIRE_B]
        )
        assert len(store.list_fallbacks(CapabilitySlot.CREATIVE_LONGFORM)) == 1

    def test_unknown_model_raises(self, store: ModelConfigStore) -> None:
        with pytest.raises(ModelConfigError, match="不存在"):
            store.add_fallback(
                CapabilitySlot.CREATIVE_LONGFORM, model_config_id="nope"
            )


class TestAuth:
    def test_requires_launch_token(self, temp_data_dir: Path) -> None:
        paths = RuntimePaths.resolve(str(temp_data_dir))
        app = create_app(launch_token=generate_launch_token(), paths=paths)
        with TestClient(app) as bare:
            assert bare.get(
                f"/api/capability-bindings/{SLOT}/fallbacks"
            ).status_code == 401
