"""章节规划链路的无数据库 Agent。

这些 Agent 只消费 workflow 已组装的 ContextPacket 文本与普通业务输入，统一通过
BaseAgent 输出 Pydantic Schema + AgentEnvelope。模型解析、Provider 构造与审计均留在
workflow/composition root，不得从这里反向访问。
"""

from __future__ import annotations

import json
import threading
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ValidationError

from agents.base import AgentExecutionResult, AgentOutputFormatError, BaseAgent
from agents.prompt_loader import load_prompt_metadata
from providers.base import CompletionRequest, ModelProvider, ProviderError, ProviderErrorType
from schemas.writing import ChapterBlueprint, ConstraintPlan, ForeshadowPlan, PacingPlan
from utils.async_bridge import ensure_single_thread_executor, run_coroutine_sync

OutputT = TypeVar("OutputT", bound=BaseModel)
_DEFAULT_MAX_OUTPUT_TOKENS = 2048
_BRIDGE_EXECUTOR: Any = None
_BRIDGE_LOCK = threading.Lock()


class _WorkflowPlannerAgent(BaseAgent[OutputT], Generic[OutputT]):
    """四个规划 Agent 共用的无状态、结构化调用实现。"""

    def __init__(
        self,
        *,
        agent_id: str,
        capability_slot: str,
        output_schema: type[OutputT],
        provider: ModelProvider,
        model_id: str,
        model_config_id: str | None = None,
        price_input_per_1m: float | None = None,
        price_output_per_1m: float | None = None,
        max_cost: float | None = None,
        model_max_output_tokens: int | None = None,
        max_attempts: int = 3,
    ) -> None:
        super().__init__(
            agent_id=agent_id,
            capability_slot=capability_slot,
            output_schema=output_schema,
            model_id=model_id,
            model_config_id=model_config_id,
            price_input_per_1m=price_input_per_1m,
            price_output_per_1m=price_output_per_1m,
            max_cost=max_cost,
            model_max_output_tokens=model_max_output_tokens,
            max_attempts=max_attempts,
        )
        self._provider = provider

    def run_for_chapter(
        self,
        *,
        context_packet: str,
        chapter_blueprint: ChapterBlueprint,
        job_id: str | None = None,
        node_name: str | None = None,
    ):
        context = {
            "context_packet": context_packet,
            "chapter_blueprint": json.dumps(
                chapter_blueprint.model_dump(mode="json"), ensure_ascii=False, indent=2
            ),
            "output_schema": json.dumps(
                self.output_schema.model_json_schema(), ensure_ascii=False, indent=2
            ),
        }
        return super().run(context, job_id=job_id, node_name=node_name)

    def _execute(self, prompt: str, retry_count: int) -> AgentExecutionResult[OutputT]:
        response = run_coroutine_sync(
            self._provider.complete(
                CompletionRequest(
                    model_name=self.model_id.split("/", 1)[-1],
                    system_prompt=None,
                    messages=[{"role": "user", "content": prompt}],
                    max_output_tokens=self._output_tokens(_DEFAULT_MAX_OUTPUT_TOKENS),
                    temperature=float(load_prompt_metadata(self.agent_id)["temperature_hint"]),
                    response_schema=self.output_schema.model_json_schema(),
                )
            ),
            _bridge_executor,
        )
        # 成本闸门要算上失败的那几次：解析失败也已经花了钱（规格 3.3）。
        self._charge(response.usage)
        return AgentExecutionResult(
            output=self.output_schema.model_validate(self._parse_json_object(response.text)),
            usage=response.usage,
        )

    @staticmethod
    def _parse_json_object(text: str) -> dict[str, Any]:
        stripped = (text or "").strip()
        if not stripped:
            raise ProviderError(ProviderErrorType.EMPTY_RESPONSE, "模型返回了空内容，无法生成结构化规划结果。")
        if stripped.startswith("```"):
            lines = stripped.splitlines()
            stripped = "\n".join(lines[1:-1] if len(lines) >= 2 and lines[-1].strip().startswith("```") else lines[1:]).strip()
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as error:
            raise AgentOutputFormatError(
                f"模型响应不是合法 JSON（{error.msg}，第 {error.lineno} 行第 {error.colno} 列）。"
            ) from error
        if not isinstance(payload, dict):
            raise AgentOutputFormatError("模型响应顶层必须是 JSON 对象。")
        return payload


class PacingControllerAgent(_WorkflowPlannerAgent[PacingPlan]):
    def __init__(self, provider: ModelProvider, *, model_id: str, **kwargs: Any) -> None:
        super().__init__(agent_id="pacing_controller", capability_slot="planning_reasoning", output_schema=PacingPlan, provider=provider, model_id=model_id, **kwargs)


class ForeshadowTrackerAgent(_WorkflowPlannerAgent[ForeshadowPlan]):
    def __init__(self, provider: ModelProvider, *, model_id: str, **kwargs: Any) -> None:
        super().__init__(agent_id="foreshadow_tracker", capability_slot="extraction_structured", output_schema=ForeshadowPlan, provider=provider, model_id=model_id, **kwargs)


class CharacterKeeperAgent(_WorkflowPlannerAgent[ConstraintPlan]):
    def __init__(self, provider: ModelProvider, *, model_id: str, **kwargs: Any) -> None:
        super().__init__(agent_id="character_keeper", capability_slot="planning_reasoning", output_schema=ConstraintPlan, provider=provider, model_id=model_id, **kwargs)


class WorldbuildingKeeperAgent(_WorkflowPlannerAgent[ConstraintPlan]):
    def __init__(self, provider: ModelProvider, *, model_id: str, **kwargs: Any) -> None:
        super().__init__(agent_id="worldbuilding_keeper", capability_slot="planning_reasoning", output_schema=ConstraintPlan, provider=provider, model_id=model_id, **kwargs)


def _bridge_executor() -> Any:
    global _BRIDGE_EXECUTOR
    return ensure_single_thread_executor(
        lambda: _BRIDGE_EXECUTOR,
        _set_bridge_executor,
        _BRIDGE_LOCK,
        thread_name_prefix="workflow-planner-bridge",
    )


def _set_bridge_executor(executor: Any) -> None:
    global _BRIDGE_EXECUTOR
    _BRIDGE_EXECUTOR = executor
