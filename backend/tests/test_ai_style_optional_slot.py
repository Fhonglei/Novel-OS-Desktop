"""`ai_style_detection` 是可选槽位：未绑定时降级运行，而不是让整章生成中途失败。

此前工厂一律走模型解析，未绑定时抛 `ModelNotBoundError`。开写预检不查这个
可选槽位，任务照样放行，正文写完、到审校前一步才失败——调用费已经花掉。
规格 3.4、15.2 与 AGENTS.md 都要求可选槽位未绑定时降级运行并在 UI 明示。

这里用真实的工厂与解析器、刚迁移完的空库，而不是替身：缺陷就在「工厂 → 解析器」
这一段，替身会把它整个替掉。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from database.connection import Database
from database.agent_run_audit import AgentRunAuditStore
from database.model_config_store import ModelConfigStore
from models.resolver import ModelResolutionError
from providers.base import ProviderError
from schemas.model_config import CapabilitySlot, ProviderType
from services.chapter_operations_service import REQUIRED_GENERATION_AGENT_IDS
from tests.conftest_db import make_test_db
from workflows.agent_factory import UNBOUND_LOCAL_ONLY_MODEL_ID, WorkflowAgentFactory


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


def _factory(db: Database) -> WorkflowAgentFactory:
    # 未绑定这条路不该碰密钥：给一个用到就会炸的对象，证明它确实没用到。
    return WorkflowAgentFactory(db, secret_store=object())  # type: ignore[arg-type]


def test_preflight_does_not_require_the_optional_slot() -> None:
    """前提：开写预检确实放行未绑定的 AI 味槽位。不成立的话下面那条就不是缺陷。"""
    assert "ai_style_detector" not in REQUIRED_GENERATION_AGENT_IDS


def test_unbound_detector_still_runs_local_rules(db: Database) -> None:
    detector = _factory(db).ai_style_detector(None)

    envelope = detector.detect_ai_style(prose_draft="总之，他走了。", job_id=None, node_name="t")

    assert envelope.status.value == "ok"
    report = envelope.output
    assert [hit.pattern for hit in report.rule_hits] == ["总之"]
    # 报告自己说清「模型层没参与」，UI 据此明示降级（规格 15.2）。
    assert report.model_layer_status == "unavailable"
    # 用量页上看到的是「没有模型参与」，不是一个编出来的模型名。
    assert envelope.model_id == UNBOUND_LOCAL_ONLY_MODEL_ID
    # 本地检测同样必须留下记录，不能在审计转换时丢失。
    run_id = AgentRunAuditStore(db).record(envelope)
    audit = db.query_one("SELECT * FROM agent_runs WHERE run_id=?", (run_id,))
    assert audit["provider"] == "local"
    assert audit["model_name"] == "未绑定（仅本地检测）"
    assert audit["input_tokens"] == audit["output_tokens"] == 0
    assert audit["model_config_id"] is None


def test_unbound_provider_refuses_instead_of_calling_any_model(db: Database) -> None:
    """占位 provider 不是回退模型：谁要是给检测器加了模型层却没处理未绑定，这里立刻报错。"""
    detector = _factory(db).ai_style_detector(None)

    with pytest.raises(ProviderError, match="没有绑定模型"):
        asyncio.run(detector._provider.test_connection())


def test_bound_but_disabled_model_still_fails_loudly(db: Database) -> None:
    """只在「没绑定」时降级。绑定了却坏了是配置错误，不能静默当成没配（规格 3.2）。"""
    store = ModelConfigStore(db)
    provider = store.create_provider(
        display_name="测试中转站", provider_type=ProviderType.OPENAI_COMPATIBLE,
        base_url="https://provider.example.com", api_key_ref="ref-fake-0001", api_key_last4="0001",
    )
    model = store.create_model_config(
        provider_id=provider.provider_id, model_name="fake-model-for-test", context_window=200_000,
    )
    store.bind_capability_slot(CapabilitySlot.AI_STYLE_DETECTION, model_config_id=model.model_config_id)
    store.update_model_config(model.model_config_id, enabled=False)

    with pytest.raises(ModelResolutionError):
        _factory(db).ai_style_detector(None)
