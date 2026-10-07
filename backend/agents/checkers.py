"""连续性校验与红线检测 Agent（规格第 14 章、8.1 第 11-12 步）。

- continuity_checker：检查事实连续性（规格第 14 章）。
- redline_checker：检查红线违规。

两个 Agent 各自独立运行，产出各自的 Finding 列表。
"""

from __future__ import annotations

from utils.json_text import fence_body
import json
import threading
from typing import Any

from agents.base import AgentExecutionResult, BaseAgent
from agents.prompt_loader import load_prompt_metadata
from providers.base import CompletionRequest, ModelProvider, ProviderError, ProviderErrorType
from schemas.writing import ReviewReport
from utils.async_bridge import ensure_single_thread_executor, run_coroutine_sync

_BRIDGE_EXECUTOR: Any = None
_BRIDGE_LOCK = threading.Lock()


def _bridge_executor() -> Any:
    """模块级单例桥执行器，惰性创建。

    `run_coroutine_sync` 的第二个参数不是可选的：当前线程已经在事件循环里时
    （FastAPI 的 async 处理函数），它要把协程丢到这个执行器里跑——不能嵌套
    `asyncio.run()`。

    此前这个文件漏了它，`run_coroutine_sync` 只传了一个实参，于是
    `check_continuity` 与 `check_redline` 两个节点一调用就 `TypeError`。
    单测没抓到：它们在适配器层就替掉了 Agent。实测才暴露。
    """
    return ensure_single_thread_executor(
        lambda: _BRIDGE_EXECUTOR,
        _set_bridge_executor,
        _BRIDGE_LOCK,
        thread_name_prefix="checkers-bridge",
    )


def _set_bridge_executor(executor: Any) -> None:
    global _BRIDGE_EXECUTOR
    _BRIDGE_EXECUTOR = executor


class CheckerAgent(BaseAgent[ReviewReport]):
    """连续性与红线检测的 Agent 基类。

    两个检测 Agent 共用这个实现，差异只在 agent_id 和 perspective。
    """

    def __init__(
        self,
        *,
        agent_id: str,
        perspective: str,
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
            capability_slot="quality_reasoning",
            output_schema=ReviewReport,
            model_id=model_id,
            model_config_id=model_config_id,
            price_input_per_1m=price_input_per_1m,
            price_output_per_1m=price_output_per_1m,
            max_cost=max_cost,
            model_max_output_tokens=model_max_output_tokens,
            max_attempts=max_attempts,
        )
        self._provider = provider
        self._perspective = perspective

    def run_check(
        self,
        *,
        prose_draft: str,
        context_packet: str,
        chapter_blueprint: dict[str, Any],
        job_id: str | None = None,
        node_name: str | None = None,
    ):
        """执行检测，返回 Envelope[ReviewReport]。"""
        context = {
            "prose_draft": prose_draft,
            "context_packet": context_packet,
            "chapter_blueprint": json.dumps(chapter_blueprint, ensure_ascii=False, indent=2),
            "output_schema": json.dumps(
                self.output_schema.model_json_schema(), ensure_ascii=False, indent=2
            ),
        }
        return super().run(context, job_id=job_id, node_name=node_name)

    def _execute(self, prompt: str, retry_count: int):
        response = run_coroutine_sync(
            self._provider.complete(
                CompletionRequest(
                    model_name=self.model_id.split("/", 1)[-1],
                    system_prompt=None,
                    messages=[{"role": "user", "content": prompt}],
                    max_output_tokens=self._output_tokens(4096),
                    temperature=float(load_prompt_metadata(self.agent_id)["temperature_hint"]),
                    response_schema=self.output_schema.model_json_schema(),
                )
            ),
            # 第二个实参不是可选的，见 _bridge_executor 的说明。
            _bridge_executor,
        )

        # 成本闸门要算上失败的那几次：解析失败也已经花了钱（规格 3.3）。
        self._charge(response.usage)

        stripped = (response.text or "").strip()
        if not stripped:
            raise ProviderError(ProviderErrorType.EMPTY_RESPONSE, "模型返回了空内容。")
        if stripped.startswith("```"):
            lines = stripped.splitlines()
            stripped = "\n".join(
                fence_body(lines)
            ).strip()
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as error:
            from agents.base import AgentOutputFormatError
            raise AgentOutputFormatError(
                f"模型响应不是合法 JSON（{error.msg}，第 {error.lineno} 行第 {error.colno} 列）。"
            ) from error
        if not isinstance(payload, dict):
            from agents.base import AgentOutputFormatError
            raise AgentOutputFormatError("模型响应顶层必须是 JSON 对象。")

        return AgentExecutionResult(
            output=self.output_schema.model_validate(payload),
            usage=response.usage,
        )


class ContinuityCheckerAgent(CheckerAgent):
    def __init__(self, provider: ModelProvider, *, model_id: str, **kwargs: Any) -> None:
        super().__init__(
            agent_id="continuity_checker",
            perspective="continuity",
            provider=provider,
            model_id=model_id,
            **kwargs,
        )


class RedlineCheckerAgent(CheckerAgent):
    def __init__(self, provider: ModelProvider, *, model_id: str, **kwargs: Any) -> None:
        super().__init__(
            agent_id="redline_checker",
            perspective="redline",
            provider=provider,
            model_id=model_id,
            **kwargs,
        )
