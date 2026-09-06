"""摘要 Agent（规格 7.4「摘要 Agent」）。

把整章或一段选区压缩成摘要与要点。

## 结果只展示，不落库

`chapters.summary` 那个字段的语义是「**已提交**正文的派生物」——
`StateManager.save_chapter_summary` 的注释写明了这一点，写它的是提交后闭环
（规格第 16 章）。而这个 Agent 跑的是**草稿**。

草稿摘要写进那个字段，下游会把它当成 Canon 的派生事实读（最高原则 13：
草稿不是事实）。所以这里产出的 `ChapterSummary` 只回给界面，不进 State Manager。

## 与提交后闭环那份确定性摘要的关系

`postcommit_service._handle_summary` 现在用的是确定性截断（前 500 字加省略号），
它自己的注释写着「真实摘要模型应以注入 handler 覆盖本实现」。本 Agent 就是那个
真实实现的候选，但**接进提交后闭环是另一件事**——那条路会写 Canon 派生字段，
要单独评估。本轮只接工具栏的「总结」按钮。
"""

from __future__ import annotations

import json
import threading
from typing import Any

from agents.base import AgentExecutionResult, AgentOutputFormatError, BaseAgent
from agents.prompt_loader import load_prompt_metadata
from providers.base import CompletionRequest, ModelProvider, ProviderError, ProviderErrorType
from schemas.writing import ChapterSummary
from utils.async_bridge import ensure_single_thread_executor, run_coroutine_sync

_BRIDGE_EXECUTOR: Any = None
_BRIDGE_LOCK = threading.Lock()


def _bridge_executor() -> Any:
    """模块级单例桥执行器，惰性创建。"""
    global _BRIDGE_EXECUTOR
    if _BRIDGE_EXECUTOR is None:
        with _BRIDGE_LOCK:
            if _BRIDGE_EXECUTOR is None:
                _BRIDGE_EXECUTOR = ensure_single_thread_executor("summarizer-bridge")
    return _BRIDGE_EXECUTOR


class SummarizerAgent(BaseAgent[ChapterSummary]):
    """摘要 Agent。整章或选区 → 摘要 + 要点。"""

    def __init__(
        self,
        *,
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
            agent_id="summarizer",
            # 与库里 agents.summarizer 那一行一致（迁移 003 的种子数据）。
            # 摘要属确定性档任务，走 extraction_structured 而不是创作槽位。
            capability_slot="extraction_structured",
            output_schema=ChapterSummary,
            model_id=model_id,
            model_config_id=model_config_id,
            price_input_per_1m=price_input_per_1m,
            price_output_per_1m=price_output_per_1m,
            max_cost=max_cost,
            model_max_output_tokens=model_max_output_tokens,
            max_attempts=max_attempts,
        )
        self._provider = provider

    def summarize(
        self,
        *,
        source_text: str,
        scope_note: str,
        job_id: str | None = None,
        node_name: str | None = None,
    ):
        """执行总结，返回 Envelope[ChapterSummary]。"""
        context = {
            "source_text": source_text,
            # 说清这段文字是整章还是选区。选区往往前后文残缺，
            # 模型不知道这件事就会为了让摘要读起来完整而脑补上下文。
            "scope_note": scope_note,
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
                    # 摘要上限 2000 字符 + 8 条要点，2048 token 够用。
                    max_output_tokens=self._output_tokens(2048),
                    temperature=float(load_prompt_metadata(self.agent_id)["temperature_hint"]),
                    response_schema=self.output_schema.model_json_schema(),
                )
            ),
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

        return AgentExecutionResult(
            output=self.output_schema.model_validate(payload),
            usage=response.usage,
        )
