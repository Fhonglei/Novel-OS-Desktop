"""对话 Agent 的惰性 composition root。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agents.conversation_responder import ConversationResponderAgent
from agents.envelope import AgentEnvelope
from agents.intent_dispatcher import IntentDispatcherAgent
from agents.setting_structurer import SettingStructurerAgent
from database.agent_run_audit import AgentRunAuditStore
from database.connection import Database
from models.resolver import ModelResolver
from providers.registry import build_provider
from services.secret_store import SecretStore


@dataclass(frozen=True)
class ResponderBuild:
    """`build_responder` 的产物：Agent 本体，加上它背后模型的流式能力。

    用具名结构而不是二元组：调用点是 `if not build.supports_streaming`
    这种判断，写成 `build[1]` 时读的人无从知道那一位是什么意思。
    """

    agent: ConversationResponderAgent
    supports_streaming: bool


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
            max_cost=resolution.max_cost,
            # 模型声明的输出上限与总尝试次数都由外部传入：架构守卫禁止
            # `backend/agents/` 碰数据库，Agent 只能被动接收（规格 3.3）。
            model_max_output_tokens=model.max_output_tokens,
            max_attempts=resolution.max_attempts,
        )
        envelope = agent.run(**kwargs)
        self._audit.record(envelope)
        return envelope

    def run_responder(self, **kwargs: Any) -> AgentEnvelope:
        resolution = self._resolver.resolve(
            "conversation_responder", job_id=kwargs.get("job_id")
        )
        model = resolution.resolved_model
        agent = ConversationResponderAgent(
            build_provider(model, self._secret_store),
            model_id=f"{model.provider_type.value}/{model.model_name}",
            model_config_id=model.model_config_id,
            price_input_per_1m=model.price_input_per_1m,
            price_output_per_1m=model.price_output_per_1m,
            max_cost=resolution.max_cost,
            model_max_output_tokens=model.max_output_tokens,
            max_attempts=resolution.max_attempts,
        )
        envelope = agent.run(**kwargs)
        self._audit.record(envelope)
        return envelope

    def build_responder(self) -> ResponderBuild:
        """造一个对话回复 Agent 交给调用方自己驱动（流式用）。

        `run_responder` 把「解析模型 → 跑 → 记审计」一次做完，那对同步调用
        正好。流式不行：调用方要边收边推，审计只能等流完再写。所以这里只负责
        解析与构造，跑由调用方驱动，记审计走本类的 `record`。

        一并把 `supports_streaming` 交出去：这是用户在模型配置里勾的，
        没勾就不能对它发流式请求（`resolver` 对此只给警告不拦，警告原文
        承诺的是「禁用流式显示，需等全文生成完毕」）。判断留给调用方，
        因为「退回非流式」是服务层的编排决定，不是工厂的事。
        """
        resolution = self._resolver.resolve("conversation_responder")
        model = resolution.resolved_model
        return ResponderBuild(
            agent=ConversationResponderAgent(
                build_provider(model, self._secret_store),
                model_id=f"{model.provider_type.value}/{model.model_name}",
                model_config_id=model.model_config_id,
                price_input_per_1m=model.price_input_per_1m,
                price_output_per_1m=model.price_output_per_1m,
                max_cost=resolution.max_cost,
                model_max_output_tokens=model.max_output_tokens,
                max_attempts=resolution.max_attempts,
            ),
            supports_streaming=model.supports_streaming,
        )

    def record(self, envelope: AgentEnvelope) -> None:
        """写一条 Agent 运行审计（规格 3.6）。

        流式路径要用：它自己造信封（因为 usage 与耗时在流完之后才知道），
        但审计仍然必须落 —— 少了它，`agent_runs` 里会缺掉全部流式调用，
        成本与耗时统计变成只统计非流式的那一半。
        """
        self._audit.record(envelope)

    def run_structurer(self, **kwargs: Any) -> AgentEnvelope:
        resolution = self._resolver.resolve("setting_structurer", job_id=kwargs.get("job_id"))
        model = resolution.resolved_model
        agent = SettingStructurerAgent(
            build_provider(model, self._secret_store),
            model_id=f"{model.provider_type.value}/{model.model_name}",
            model_config_id=model.model_config_id,
            price_input_per_1m=model.price_input_per_1m,
            price_output_per_1m=model.price_output_per_1m,
            max_cost=resolution.max_cost,
            model_max_output_tokens=model.max_output_tokens,
            max_attempts=resolution.max_attempts,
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
