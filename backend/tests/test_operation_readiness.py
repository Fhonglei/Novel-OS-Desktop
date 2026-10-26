"""操作级可用性在隔离 SQLite 中验证实际消费者、地址与失效覆盖。"""

import pytest

from database.model_config_store import ModelConfigStore
from models.resolver import ModelResolutionError, ModelResolver
from schemas.model_config import CapabilitySlot, ProviderType
from tests.conftest_db import make_test_db
from tests.test_resolver import make_model, make_provider


@pytest.fixture
def setup(tmp_path):
    db = make_test_db(tmp_path)
    store = ModelConfigStore(db)
    provider = make_provider(store, provider_type=ProviderType.OPENAI_COMPATIBLE,
                             base_url="http://127.0.0.1:18999", api_key_ref=None)
    model = make_model(store, provider.provider_id)
    yield db, store, ModelResolver(db), model
    db.close()


def test_conversation_uses_responder_override_and_actual_endpoint(setup):
    db, store, resolver, local = setup
    store.bind_agent_model("conversation_responder", model_config_id=local.model_config_id)
    remote_provider = make_provider(store)
    remote = make_model(store, remote_provider.provider_id)
    store.bind_agent_model("intent_dispatcher", model_config_id=remote.model_config_id)
    result = resolver.operation_readiness("conversation")
    assert result.ready and not result.requires_cloud_consent
    assert [x.agent_id for x in result.consumers] == ["conversation_responder"]
    assert result.consumers[0].wire_model_id == local.wire_model_id
    assert resolver.resolve("conversation_responder").model_dump()["resolved_model"]["is_local"]


def test_specialist_cloud_model_is_only_required_when_selected(setup):
    db, store, resolver, local = setup
    store.bind_agent_model("reviewer_editor", model_config_id=local.model_config_id)
    assert resolver.operation_readiness("chapter_review").ready
    assert not resolver.operation_readiness("chapter_review", specialist_checks=["redline"]).ready
    remote_provider = make_provider(store)
    remote = make_model(store, remote_provider.provider_id)
    store.bind_agent_model("redline_checker", model_config_id=remote.model_config_id)
    selected = resolver.operation_readiness("chapter_review", specialist_checks=["redline"])
    assert selected.ready and selected.requires_cloud_consent
    assert not resolver.operation_readiness("chapter_review").requires_cloud_consent


def test_broken_override_does_not_fall_back_to_local_slot(setup):
    db, store, resolver, local = setup
    store.bind_capability_slot(CapabilitySlot.REVIEW_REASONING, model_config_id=local.model_config_id)
    remote_provider = make_provider(store)
    remote = make_model(store, remote_provider.provider_id)
    store.bind_agent_model("reviewer_editor", model_config_id=remote.model_config_id)
    db.execute("UPDATE model_configs SET enabled = 0 WHERE model_config_id = ?", (remote.model_config_id,))
    report = resolver.operation_readiness("chapter_review")
    assert not report.ready and report.issues and not report.consumers


def test_configured_chat_does_not_prove_structured_task_capability(setup):
    db, store, resolver, local = setup
    store.bind_agent_model("setting_structurer", model_config_id=local.model_config_id)
    db.execute("UPDATE model_configs SET supports_structured = 0 WHERE model_config_id = ?", (local.model_config_id,))
    report = resolver.operation_readiness("setting_structuring")
    assert not report.ready
    assert any("结构化" in issue for issue in report.issues)
    assert len(report.issue_details) == 1
    assert report.issue_details[0].model_config_id == local.model_config_id
    assert report.issue_details[0].agent_id == "setting_structurer"
    with pytest.raises(ModelResolutionError):
        resolver.assert_ready_for(["setting_structurer"])


def test_generation_does_not_require_unselected_specialist_or_unused_revision(setup):
    db, store, resolver, local = setup
    for agent_id in ("plot_planner", "prose_writer", "reviewer_editor"):
        store.bind_agent_model(agent_id, model_config_id=local.model_config_id)
    assert resolver.operation_readiness("chapter_generate", revision_max_rounds=0).ready
    assert not resolver.operation_readiness("chapter_generate").ready
    assert not resolver.get_readiness().ready
    assert resolver.get_readiness().operations["blueprint_generate"].ready


def test_operation_api_validates_scope_without_model_calls(tmp_path):
    from fastapi.testclient import TestClient
    from main import create_app, generate_launch_token
    from utils.auth import TOKEN_HEADER
    from utils.paths import RuntimePaths

    token = generate_launch_token()
    app = create_app(launch_token=token, paths=RuntimePaths.resolve(str(tmp_path / "data")))
    with TestClient(app) as client:
        client.headers[TOKEN_HEADER] = token
        result = client.get("/api/readiness/operations/chapter_review")
        assert result.status_code == 200 and result.json()["ready"] is False
        assert client.get("/api/readiness/operations/unknown").status_code == 400
        assert client.get("/api/readiness/operations/chapter_review?specialist_checks=unknown").status_code == 400
        assert client.get("/api/readiness/operations/chapter_generate?revision_max_rounds=-1").status_code == 422
