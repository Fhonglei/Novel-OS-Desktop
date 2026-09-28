"""Setting Structurer Agent（设定整理 Agent）。

从用户原文抽取待确认的 SettingProposal。Agent 只能消费调用方提供的 ContextPacket
文本与注入 Provider，不访问数据库，也不能把提案直接写入 Canon。
"""

from __future__ import annotations

import json
import threading
from typing import Any

from agents.base import AgentExecutionResult, AgentOutputFormatError, BaseAgent
from agents.prompt_loader import load_prompt_metadata
from providers.base import (
    CompletionRequest,
    ModelProvider,
    ProviderError,
    ProviderErrorType,
)
from schemas.bible import ASSET_TYPE_LABELS, describe_payload_fields
from schemas.chat import SettingProposal
from utils.async_bridge import ensure_single_thread_executor, run_coroutine_sync

# 设定提案可能包含多项，但仍是结构化输出而非章节正文。
_DEFAULT_MAX_OUTPUT_TOKENS = 2048
_BRIDGE_EXECUTOR: Any = None
_BRIDGE_LOCK = threading.Lock()


class SettingStructurerAgent(BaseAgent[SettingProposal]):
    """只把用户原文整理成待确认设定提案，不接触数据库。"""

    def __init__(
        self,
        provider: ModelProvider,
        *,
        model_id: str,
        model_config_id: str | None = None,
        price_input_per_1m: float | None = None,
        price_output_per_1m: float | None = None,
        max_cost: float | None = None,
        model_max_output_tokens: int | None = None,
        max_attempts: int = 3,
        prompt_version: str | None = None,
    ) -> None:
        """接收 composition root 已解析、已构造的 Provider。"""
        super().__init__(
            agent_id="setting_structurer",
            capability_slot="setting_structuring",
            output_schema=SettingProposal,
            model_id=model_id,
            model_config_id=model_config_id,
            price_input_per_1m=price_input_per_1m,
            price_output_per_1m=price_output_per_1m,
            max_cost=max_cost,
            model_max_output_tokens=model_max_output_tokens,
            max_attempts=max_attempts,
            prompt_version=prompt_version,
        )
        self._provider = provider

    def run(
        self,
        source_text: str,
        target_asset_type: str = "",
        context_packet: str = "",
        job_id: str | None = None,
        node_name: str | None = None,
    ):
        """渲染提案抽取所需的原文、资产清单和输出 Schema。"""
        context = {
            "source_text": source_text,
            "target_asset_type": target_asset_type,
            "context_packet": context_packet,
            "asset_type_catalog": self._generate_asset_type_catalog(),
            "asset_payload_fields": self._generate_payload_field_catalog(),
            "output_schema": json.dumps(
                SettingProposal.model_json_schema(),
                ensure_ascii=False,
                indent=2,
            ),
        }
        return super().run(context, job_id=job_id, node_name=node_name)

    def _generate_asset_type_catalog(self) -> str:
        """从 Schema 的资产类型映射生成 prompt 清单，防止双份定义漂移。"""
        return "\n".join(
            f"- {asset_type.value}: {label}"
            for asset_type, label in ASSET_TYPE_LABELS.items()
        )

    def _generate_payload_field_catalog(self) -> str:
        """从 payload 契约反射生成字段清单。

        单独一个方法而不是内联，是为了与上面那个清单同形——两份清单都是
        「从 Schema 生成、不在 prompt 里手抄」，放在一起才看得出这条约定。
        """
        return describe_payload_fields()

    def _execute(
        self, prompt: str, retry_count: int
    ) -> AgentExecutionResult[SettingProposal]:
        """发起一次结构化 Provider 调用并保留其真实 usage。"""
        request = CompletionRequest(
            model_name=self.model_id.split("/", 1)[-1],
            system_prompt=None,
            messages=[{"role": "user", "content": prompt}],
            max_output_tokens=self._output_tokens(_DEFAULT_MAX_OUTPUT_TOKENS),
            temperature=self._temperature(),
            response_schema=SettingProposal.model_json_schema(),
        )
        response = run_coroutine_sync(self._provider.complete(request), _bridge_executor)
        # 成本闸门要算上失败的那几次：解析失败也已经花了钱（规格 3.3）。
        self._charge(response.usage)
        return AgentExecutionResult(
            output=SettingProposal(**self._parse_json_object(response.text)),
            usage=response.usage,
        )

    def _temperature(self) -> float:
        """读取与种子 agents.temperature 对齐的 prompt 元数据。"""
        return float(load_prompt_metadata(self.agent_id)["temperature_hint"])

    @staticmethod
    def _parse_json_object(text: str) -> dict[str, Any]:
        """容忍 Markdown 围栏，但不放松 JSON 对象与 Schema 契约。"""
        stripped = (text or "").strip()
        if not stripped:
            raise ProviderError(
                ProviderErrorType.EMPTY_RESPONSE,
                "模型返回了空内容，无法完成设定整理。",
            )
        if stripped.startswith("```"):
            lines = stripped.splitlines()
            body = lines[1:-1] if len(lines) >= 2 and lines[-1].strip().startswith("```") else lines[1:]
            stripped = "\n".join(body).strip()
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as error:
            raise AgentOutputFormatError(
                "模型响应不是合法 JSON"
                f"（{error.msg}，第 {error.lineno} 行第 {error.colno} 列）。"
            ) from error
        if not isinstance(payload, dict):
            raise AgentOutputFormatError("模型响应顶层必须是 JSON 对象。")
        return payload


def _bridge_executor() -> Any:
    """按需获取 setting-structurer 专属单线程异步桥。"""
    global _BRIDGE_EXECUTOR
    return ensure_single_thread_executor(
        lambda: _BRIDGE_EXECUTOR,
        _set_bridge_executor,
        _BRIDGE_LOCK,
        thread_name_prefix="setting-structurer-bridge",
    )


def _set_bridge_executor(executor: Any) -> None:
    global _BRIDGE_EXECUTOR
    _BRIDGE_EXECUTOR = executor
