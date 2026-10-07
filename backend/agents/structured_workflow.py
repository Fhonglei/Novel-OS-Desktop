"""单次结构化工作流 Agent 共用的 Provider 调用边界。"""

from __future__ import annotations

import json
import threading
from typing import Any, Generic, TypeVar

from pydantic import BaseModel

from agents.base import AgentExecutionResult, AgentOutputFormatError, BaseAgent
from agents.prompt_loader import current_prompt_version, load_prompt_metadata
from providers.base import CompletionRequest, ModelProvider, ProviderError, ProviderErrorType
from utils.async_bridge import ensure_single_thread_executor, run_coroutine_sync
from utils.json_text import strip_json_fence

OutputT = TypeVar("OutputT", bound=BaseModel)
_BRIDGE_EXECUTOR: Any = None
_BRIDGE_LOCK = threading.Lock()


class StructuredWorkflowAgent(BaseAgent[OutputT], Generic[OutputT]):
    """复用重试与成本闸门，并按用途选择模板，保留历史工作流的旧模板。"""

    def __init__(
        self,
        *,
        agent_id: str,
        capability_slot: str,
        output_schema: type[OutputT],
        prompt_usage: str,
        provider: ModelProvider,
        model_id: str,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            agent_id=agent_id,
            capability_slot=capability_slot,
            output_schema=output_schema,
            model_id=model_id,
            prompt_version=current_prompt_version(agent_id, prompt_usage),
            **kwargs,
        )
        self._provider = provider

    def _execute(self, prompt: str, retry_count: int) -> AgentExecutionResult[OutputT]:
        response = run_coroutine_sync(
            self._provider.complete(
                CompletionRequest(
                    model_name=self.model_id.split("/", 1)[-1],
                    system_prompt=None,
                    messages=[{"role": "user", "content": prompt}],
                    # 合并后的规划及事实报告比原单角色输出长，仍服从模型配置上限。
                    max_output_tokens=self._output_tokens(6144),
                    temperature=float(load_prompt_metadata(self.agent_id)["temperature_hint"]),
                    response_schema=self.output_schema.model_json_schema(),
                )
            ),
            _bridge_executor,
        )
        self._charge(response.usage)
        raw = (response.text or "").strip()
        if not raw:
            raise ProviderError(ProviderErrorType.EMPTY_RESPONSE, "模型返回了空内容。")
        try:
            payload = json.loads(strip_json_fence(raw))
        except json.JSONDecodeError as error:
            raise AgentOutputFormatError(
                f"模型响应不是合法 JSON（{error.msg}，第 {error.lineno} 行第 {error.colno} 列）。"
            ) from error
        if not isinstance(payload, dict):
            raise AgentOutputFormatError("模型响应顶层必须是 JSON 对象。")
        return AgentExecutionResult(
            output=self.output_schema.model_validate(payload), usage=response.usage
        )


def _bridge_executor() -> Any:
    return ensure_single_thread_executor(
        lambda: _BRIDGE_EXECUTOR,
        _set_bridge_executor,
        _BRIDGE_LOCK,
        thread_name_prefix="structured-workflow-bridge",
    )


def _set_bridge_executor(executor: Any) -> None:
    global _BRIDGE_EXECUTOR
    _BRIDGE_EXECUTOR = executor
