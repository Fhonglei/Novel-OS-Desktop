"""正文修订 Agent（规格 8.1 第 14 步、增补文档 4.3）。

draft_revisor Agent 根据审校 Findings 对正文进行定点修订：
- 输入：prose_draft + findings + chapter_blueprint
- 输出：RevisionPatch（定点 diff，不整章重写）
- edits 列表：span_start/end + original/revised text

硬约束 17：不整章重写，只产出 diff。

注意：数据库注册名为 'reviser'，类名为 DraftRevisorAgent 保持代码语义清晰。
"""

from __future__ import annotations

import hashlib
import json
import threading
from typing import Any

from agents.base import AgentExecutionResult, AgentOutputFormatError, BaseAgent
from agents.prompt_loader import load_prompt_metadata
from providers.base import CompletionRequest, ModelProvider, ProviderError, ProviderErrorType
from schemas.writing import RevisionPatch
from utils.async_bridge import ensure_single_thread_executor, run_coroutine_sync

_BRIDGE_EXECUTOR: Any = None
_BRIDGE_LOCK = threading.Lock()


def _bridge_executor() -> Any:
    """模块级单例桥执行器，惰性创建。"""
    global _BRIDGE_EXECUTOR
    if _BRIDGE_EXECUTOR is None:
        with _BRIDGE_LOCK:
            if _BRIDGE_EXECUTOR is None:
                _BRIDGE_EXECUTOR = ensure_single_thread_executor("draft_revisor-bridge")
    return _BRIDGE_EXECUTOR


class DraftRevisorAgent(BaseAgent[RevisionPatch]):
    """正文修订 Agent。

    根据 Findings 产出定点修订补丁，不整章重写。
    """

    def __init__(
        self,
        *,
        provider: ModelProvider,
        model_id: str,
        model_config_id: str | None = None,
        price_input_per_1m: float | None = None,
        price_output_per_1m: float | None = None,
    ) -> None:
        super().__init__(
            agent_id="reviser",  # 数据库注册名
            # `creative_longform` 而不是 `creative_writing`：后者不是
            # `CapabilitySlot` 的合法值，`capability_bindings` 表里也没有这一行。
            # `BaseAgent` 不校验这个参数（自由字符串），所以写错不会报错——它会
            # 一路进审计信封，落到 `agent_runs.capability_slot` 上，于是运行记录
            # 里这个 Agent 用的槽位与库里 `agents.capability_slot` 说的不一致，
            # 而按槽位聚合用量或排查「哪个槽位在烧钱」时会漏掉这些行。
            capability_slot="creative_longform",
            output_schema=RevisionPatch,
            model_id=model_id,
            model_config_id=model_config_id,
            price_input_per_1m=price_input_per_1m,
            price_output_per_1m=price_output_per_1m,
        )
        self._provider = provider
        self._active_draft_hash: str | None = None

    def revise_draft(
        self,
        *,
        prose_draft: str,
        findings: list[dict[str, Any]],
        chapter_blueprint: dict[str, Any],
        job_id: str | None = None,
        node_name: str | None = None,
    ):
        """执行修订，返回 Envelope[RevisionPatch]。"""
        context = {
            "prose_draft": prose_draft,
            "findings": json.dumps(findings, ensure_ascii=False, indent=2),
            "chapter_blueprint": json.dumps(chapter_blueprint, ensure_ascii=False, indent=2),
            "output_schema": json.dumps(
                self.output_schema.model_json_schema(), ensure_ascii=False, indent=2
            ),
        }
        self._active_draft_hash = hashlib.sha256(prose_draft.encode("utf-8")).hexdigest()
        return super().run(context, job_id=job_id, node_name=node_name)

    def _execute(self, prompt: str, retry_count: int):
        response = run_coroutine_sync(
            self._provider.complete(
                CompletionRequest(
                    model_name=self.model_id.split("/", 1)[-1],
                    system_prompt=None,
                    messages=[{"role": "user", "content": prompt}],
                    max_output_tokens=4096,
                    temperature=float(load_prompt_metadata(self.agent_id)["temperature_hint"]),
                    response_schema=self.output_schema.model_json_schema(),
                )
            ),
            _bridge_executor,
        )

        stripped = (response.text or "").strip()
        if not stripped:
            raise ProviderError(ProviderErrorType.EMPTY_RESPONSE, "模型返回了空内容。")

        if stripped.startswith("```"):
            lines = stripped.splitlines()
            stripped = "\n".join(
                lines[1:-1] if len(lines) >= 2 and lines[-1].strip().startswith("```") else lines[1:]
            ).strip()

        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as error:
            raise AgentOutputFormatError(
                f"模型响应不是合法 JSON（{error.msg}，第 {error.lineno} 行第 {error.colno} 列）。"
            ) from error

        if not isinstance(payload, dict):
            raise AgentOutputFormatError("模型响应顶层必须是 JSON 对象。")

        raw = self.output_schema.model_validate(payload)
        if self._active_draft_hash is not None:
            raw.base_draft_hash = self._active_draft_hash
        return AgentExecutionResult(output=raw, usage=response.usage)
