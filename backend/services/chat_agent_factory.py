"""对话 Agent 的惰性 composition root。"""

from __future__ import annotations

from typing import Any

from agents.envelope import AgentEnvelope
from agents.intent_dispatcher import IntentDispatcherAgent
from agents.setting_structurer import SettingStructurerAgent
from database.agent_run_audit import AgentRunAuditStore
from database.connection import Database
from models.resolver import ModelResolver
from providers.registry import build_provider
from services.secret_store import SecretStore


class ChatAgentFactory:
    """仅在实际运行 Agent 时解析模型、构造 Provider 并完成审计。"""

    def __init__(self, db: Database, secret_store: SecretStore) -> None:
        self._resolver = ModelResolver(db)
        self._secret_store = secret_store
        self._audit = AgentRunAuditStore(db)

    def run_intent(self, **kwargs: Any) -> AgentEnvelope:
        resolution = self._resolver.resolve("intent_dispatcher", job_id=kwargs.get("job_id"))
        model = resolution.resolved_model
        agent = IntentDispatcherAgent(
            build_provider(model, self._secret_store),
            model_id=f"{model.provider_type.value}/{model.model_name}",
            model_config_id=model.model_config_id,
            price_input_per_1m=model.price_input_per_1m,
            price_output_per_1m=model.price_output_per_1m,
        )
        envelope = agent.run(**kwargs)
        self._audit.record(envelope)
        return envelope

    def run_structurer(self, **kwargs: Any) -> AgentEnvelope:
        resolution = self._resolver.resolve("setting_structurer", job_id=kwargs.get("job_id"))
        model = resolution.resolved_model
        agent = SettingStructurerAgent(
            build_provider(model, self._secret_store),
            model_id=f"{model.provider_type.value}/{model.model_name}",
            model_config_id=model.model_config_id,
            price_input_per_1m=model.price_input_per_1m,
            price_output_per_1m=model.price_output_per_1m,
        )
        envelope = agent.run(**kwargs)
        self._audit.record(envelope)
        return envelope


class DeferredAgent:
    """保留可替换 run 边界，同时将模型解析延迟到实际调用。"""

    def __init__(self, runner: Any) -> None:
        self._runner = runner

    def run(self, **kwargs: Any) -> AgentEnvelope:
        return self._runner(**kwargs)
