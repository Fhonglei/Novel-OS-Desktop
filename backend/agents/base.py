"""Agent 基类（规格 17.5 三次重试逻辑）。

BaseAgent 是所有具体 Agent 的抽象基类，统一处理：
1. 三次重试逻辑（第二次追加严格输出要求，第三次追加错误上下文）
2. Schema 校验失败的处理
3. Provider 调用失败（超时 / 限流 / 空响应等）的归一化处理
4. AgentEnvelope 的构造与真实 token 用量传递

子类必须实现 `_execute()`，返回已通过 Pydantic 校验的业务输出及该次
Provider 调用的 TokenUsage。原始 CompletionResponse 与 raw_meta 不跨越此边界。

模型输出不合契约归为 schema_error；调不通模型归为 model_error。两类失败
都走同一套三次重试，最终返回统一信封而非伪造业务 output。retry_count 保持
0-indexed：第三次也是最后一次失败时为 2。
"""

from __future__ import annotations

import hashlib
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ValidationError

from agents.envelope import AgentEnvelope, AgentRunStatus
from agents.prompt_loader import load_prompt
from providers.base import ProviderError, TokenUsage

# 子类的输出类型（必须是 Pydantic BaseModel）。
OutputT = TypeVar("OutputT", bound=BaseModel)


@dataclass(frozen=True)
class AgentExecutionResult(Generic[OutputT]):
    """一次成功 Provider 调用的已校验业务输出与真实用量。

    Provider 原始响应和 raw_meta 绝不跨越 Agent 业务边界；只有 text 经解析、
    Pydantic 校验后的 output 与 usage 可进入统一信封。
    """

    output: OutputT
    usage: TokenUsage


class AgentOutputFormatError(ValueError):
    """模型响应不是可解析的结构化输出。

    JSON 解析失败发生在 Pydantic 校验之前，故与 ValidationError 分开定义；
    两者都必须归类为 schema_error，允许严格提示后的重试。
    """


# Provider 错误类型 → 面向用户的中文说明（规格 23.1）。
_PROVIDER_ERROR_LABELS: dict[str, str] = {
    "timeout": "模型调用超时",
    "rate_limited": "模型服务限流",
    "auth_failed": "模型服务鉴权失败",
    "not_found": "模型服务返回 404",
    "invalid_response": "模型返回了无法解析的响应",
    "empty_response": "模型返回了空内容",
    "network": "网络连接失败",
    "unknown": "模型调用失败",
}


class BaseAgent(ABC, Generic[OutputT]):
    """所有具体 Agent 的重试、归类和信封构造边界。"""

    def __init__(
        self,
        agent_id: str,
        capability_slot: str,
        output_schema: type[OutputT],
        *,
        model_id: str,
        model_config_id: str | None = None,
        price_input_per_1m: float | None = None,
        price_output_per_1m: float | None = None,
        prompt_version: str = "v1",
    ) -> None:
        """初始化运行审计所需的不可变模型元数据。"""
        self.agent_id = agent_id
        self.capability_slot = capability_slot
        self.output_schema = output_schema
        self.model_id = model_id
        self.model_config_id = model_config_id
        self.price_input_per_1m = price_input_per_1m
        self.price_output_per_1m = price_output_per_1m
        self.prompt_version = prompt_version

    def run(
        self,
        context: dict[str, Any],
        job_id: str | None = None,
        node_name: str | None = None,
    ) -> AgentEnvelope[OutputT]:
        """运行 Agent，处理三次重试并返回唯一的统一信封。"""
        input_packet_hash = self._compute_input_hash(context)
        base_prompt = load_prompt(self.agent_id, context, self.prompt_version)
        errors: list[str] = []
        last_failure: tuple[AgentRunStatus, str] | None = None

        for retry_count in range(3):
            prompt = self._build_prompt_for_retry(base_prompt, retry_count, errors)
            start_time = time.time()
            try:
                result = self._execute(prompt, retry_count)
                latency_ms = int((time.time() - start_time) * 1000)
                return self._envelope(
                    job_id=job_id,
                    node_name=node_name,
                    input_packet_hash=input_packet_hash,
                    output=result.output,
                    usage=result.usage,
                    latency_ms=latency_ms,
                    status=AgentRunStatus.OK,
                    retry_count=retry_count,
                )
            except (ValidationError, AgentOutputFormatError, ProviderError) as error:
                latency_ms = int((time.time() - start_time) * 1000)
                last_failure = self._classify_failure(error)
                errors.append(
                    f"第 {retry_count + 1} 次尝试失败：{self._describe_failure(error)}"
                )
                if retry_count == 2:
                    status, error_type = last_failure
                    return self._envelope(
                        job_id=job_id,
                        node_name=node_name,
                        input_packet_hash=input_packet_hash,
                        output=None,
                        usage=TokenUsage(),
                        latency_ms=latency_ms,
                        status=status,
                        error_type=error_type,
                        error_detail="\n".join(errors),
                        retry_count=retry_count,
                    )

        raise RuntimeError("三次尝试全部失败，但未正确返回失败信封。")

    def _envelope(
        self,
        *,
        job_id: str | None,
        node_name: str | None,
        input_packet_hash: str,
        output: OutputT | None,
        usage: TokenUsage,
        latency_ms: int,
        status: AgentRunStatus,
        retry_count: int,
        error_type: str | None = None,
        error_detail: str | None = None,
    ) -> AgentEnvelope[OutputT]:
        """将业务输出、真实 usage 和模型审计元数据封装为信封。"""
        return AgentEnvelope(
            job_id=job_id,
            node_name=node_name,
            capability_slot=self.capability_slot,
            agent_id=self.agent_id,
            prompt_version=self.prompt_version,
            model_id=self.model_id,
            model_config_id=self.model_config_id,
            input_packet_hash=input_packet_hash,
            output=output,
            tokens_in=usage.input_tokens,
            tokens_out=usage.output_tokens,
            cached_tokens=usage.cached_tokens,
            cost=self._cost(usage),
            latency_ms=latency_ms,
            status=status,
            error_type=error_type,
            error_detail=error_detail,
            retry_count=retry_count,
        )

    def _cost(self, usage: TokenUsage) -> float:
        """在两个公开单价齐备时，按当次真实 usage 计算成本。"""
        if self.price_input_per_1m is None or self.price_output_per_1m is None:
            return 0.0
        return (
            usage.input_tokens * self.price_input_per_1m
            + usage.output_tokens * self.price_output_per_1m
        ) / 1_000_000

    @abstractmethod
    def _execute(
        self, prompt: str, retry_count: int
    ) -> AgentExecutionResult[OutputT]:
        """执行一次真实调用，返回已校验输出与 Provider usage。"""

    @staticmethod
    def _classify_failure(error: Exception) -> tuple[AgentRunStatus, str]:
        """把异常归一化成 (status, error_type)，保持历史归因值不变。"""
        if isinstance(error, ProviderError):
            return AgentRunStatus.MODEL_ERROR, f"provider_{error.error_type.value}"
        if isinstance(error, AgentOutputFormatError):
            return AgentRunStatus.SCHEMA_ERROR, "output_format_error"
        return AgentRunStatus.SCHEMA_ERROR, "validation_error"

    @staticmethod
    def _describe_failure(error: Exception) -> str:
        """生成带 Provider 分类标签的中文失败说明。"""
        if isinstance(error, ProviderError):
            label = _PROVIDER_ERROR_LABELS.get(
                error.error_type.value,
                _PROVIDER_ERROR_LABELS["unknown"],
            )
            return f"{label}：{error}"
        return str(error)

    def _build_prompt_for_retry(
        self,
        base_prompt: str,
        retry_count: int,
        errors: list[str],
    ) -> str:
        """按 0/1/2 次序构造普通、严格、带失败上下文的 prompt。"""
        if retry_count == 0:
            return base_prompt

        prompt = base_prompt + (
            "\n\n---\n"
            "【重要提醒】\n"
            "请严格遵守上述 JSON Schema。字段名、类型、必填项必须完全一致。"
            "不要增删字段，不要改写字段名，不要为了填满字段而编造内容。"
        )
        if retry_count == 2:
            prompt += "\n\n---\n【重试上下文】\n" + "\n".join(errors)
        return prompt

    @staticmethod
    def _compute_input_hash(context: dict[str, Any]) -> str:
        """计算稳定的 Context 输入 hash，不记录完整 prompt。"""
        stable_str = str(sorted(context.items()))
        return hashlib.sha256(stable_str.encode("utf-8")).hexdigest()[:16]
