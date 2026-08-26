"""正文写手 Agent（规格 8.1 第 9 步）。

prose_writer Agent 根据章节蓝图、节奏计划、伏笔计划与约束，生成章节正文初稿。

输入：
- context_packet：已确认的设定与正文上下文
- chapter_blueprint：章节蓝图（Planning Crew 产出）
- pacing_plan：节奏计划（pacing_controller 产出）
- foreshadow_plan：伏笔计划（foreshadow_tracker 产出）
- character_constraints：角色约束（character_keeper 产出）
- worldbuilding_constraints：世界观约束（worldbuilding_keeper 产出）

输出：
- ProseDraft：正文初稿（content + word_count + paragraph_count）

Prompt 必须强调：
1. 严格遵循蓝图的场景列表与关键节拍
2. 实现 reader_pull 的钩子（opening_hook + ending_hook）
3. 埋伏笔（plant）与回收伏笔（payoff）
4. 遵守角色与世界观约束
"""

from __future__ import annotations

import json
import threading
from typing import Any

from agents.base import AgentExecutionResult, BaseAgent
from agents.prompt_loader import load_prompt_metadata
from providers.base import CompletionRequest, ModelProvider, ProviderError, ProviderErrorType
from schemas.writing import ProseDraft
from utils.async_bridge import ensure_single_thread_executor, run_coroutine_sync

_BRIDGE_EXECUTOR: Any = None
_BRIDGE_LOCK = threading.Lock()


def _bridge_executor() -> Any:
    """模块级单例桥执行器，惰性创建。"""
    global _BRIDGE_EXECUTOR
    if _BRIDGE_EXECUTOR is None:
        with _BRIDGE_LOCK:
            if _BRIDGE_EXECUTOR is None:
                _BRIDGE_EXECUTOR = ensure_single_thread_executor("prose_writer-bridge")
    return _BRIDGE_EXECUTOR


class ProseWriterAgent(BaseAgent[ProseDraft]):
    """正文写手 Agent。

    根据蓝图、节奏、伏笔、约束生成章节正文初稿。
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
            agent_id="prose_writer",
            # 与 draft_revisor 同一处修正：`creative_writing` 不是合法槽位，
            # 库里 `agents.prose_writer.capability_slot` 是 `creative_longform`。
            # 详细理由见 draft_revisor.py 同一行的注释。
            capability_slot="creative_longform",
            output_schema=ProseDraft,
            model_id=model_id,
            model_config_id=model_config_id,
            price_input_per_1m=price_input_per_1m,
            price_output_per_1m=price_output_per_1m,
        )
        self._provider = provider

    def write_prose(
        self,
        *,
        context_packet: str,
        chapter_blueprint: dict[str, Any],
        pacing_plan: dict[str, Any],
        foreshadow_plan: dict[str, Any],
        character_constraints: list[dict[str, Any]],
        worldbuilding_constraints: list[dict[str, Any]],
        job_id: str | None = None,
        node_name: str | None = None,
    ):
        """执行正文写作，返回 Envelope[ProseDraft]。"""
        context = {
            "context_packet": context_packet,
            "chapter_blueprint": json.dumps(chapter_blueprint, ensure_ascii=False, indent=2),
            "pacing_plan": json.dumps(pacing_plan, ensure_ascii=False, indent=2),
            "foreshadow_plan": json.dumps(foreshadow_plan, ensure_ascii=False, indent=2),
            "character_constraints": json.dumps(
                character_constraints, ensure_ascii=False, indent=2
            ),
            "worldbuilding_constraints": json.dumps(
                worldbuilding_constraints, ensure_ascii=False, indent=2
            ),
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
                    max_output_tokens=8192,  # 正文可能较长
                    temperature=float(load_prompt_metadata(self.agent_id)["temperature_hint"]),
                    response_schema=self.output_schema.model_json_schema(),
                )
            ),
            _bridge_executor,
        )

        stripped = (response.text or "").strip()
        if not stripped:
            raise ProviderError(ProviderErrorType.EMPTY_RESPONSE, "模型返回了空内容。")

        # 去除可能的代码块标记
        if stripped.startswith("```"):
            lines = stripped.splitlines()
            stripped = "\n".join(
                lines[1:-1] if len(lines) >= 2 and lines[-1].strip().startswith("```") else lines[1:]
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
