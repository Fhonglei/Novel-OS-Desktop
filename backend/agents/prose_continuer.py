"""续写 Agent（从光标处接着写）。

## 为什么不复用 prose_writer

`prose_writer` 写的是**整章**：它吃 ChapterBlueprint、PacingPlan、
ForeshadowPlan 与两组约束，产出 `ProseDraft`，经人审网关后成为章节正文。

续写吃的是**光标之前的一段正文**，产出一小段新文，落地形态是一处插入补丁
（`RevisionPatch` 的零宽区间），要用户逐条确认（规格 25.1 不放宽项）。

两者共用一份 prompt 会带来一个具体问题：prose_writer 的 prompt 要求「严格遵循
蓝图的场景列表与关键节拍」并实现章末钩子。续写时没有蓝图，也不该收尾——
用那份 prompt 续写，模型会试图把这一段写成一个完整的章节结构，于是续写出来的
两百字里带着一个章末钩子。

## 注册名与 prompt 版本

`agent_id` 沿用 `prose_writer`：`agents` 表的行由迁移 003 播种，加行要新迁移；
而续写用的是同一个能力槽位与同一份模型绑定，审计上记成 `prose_writer` 是准确的
——它确实是正文写手在写正文。调用点靠 `agent_runs.node_name`
（`continue_prose`）区分，那个字段本来就是干这个的。

prompt 走 `prompt_version="v1_continue"`，落在
`prompts/prose_writer/v1_continue.md`。`BaseAgent.run` 只按
`prompts/{agent_id}/{version}.md` 取 prompt，没有换目录的钩子，所以用版本名
承载「哪一份 prompt」——这个值会进 `agent_runs.prompt_version`，写在那里是
准确的。

不另起一个 `prose_continuer` Agent 的理由：规格 7.2 与第 27 章的命名表都把
「正文写手」定为一个 Agent。新增 prompt 目录会被守卫要求在 `agents` 表里加一行
（prompt 目录必须对应已注册的 agent_id），进而动规格两张表与五处 agent 数量
断言——为一份 prompt 变体改这些是本末倒置。
"""

from __future__ import annotations

from utils.json_text import fence_body
import json
import threading
from typing import Any

from agents.base import AgentExecutionResult, AgentOutputFormatError, BaseAgent
from agents.prompt_loader import load_prompt_metadata, current_prompt_version
from providers.base import CompletionRequest, ModelProvider, ProviderError, ProviderErrorType
from schemas.writing import ProseDraft
from utils.async_bridge import ensure_single_thread_executor, run_coroutine_sync

_BRIDGE_EXECUTOR: Any = None
_BRIDGE_LOCK = threading.Lock()


def _bridge_executor() -> Any:
    """模块级单例桥执行器，惰性创建。"""
    return ensure_single_thread_executor(
        lambda: _BRIDGE_EXECUTOR,
        _set_bridge_executor,
        _BRIDGE_LOCK,
        thread_name_prefix="prose_continuer-bridge",
    )


def _set_bridge_executor(executor: Any) -> None:
    global _BRIDGE_EXECUTOR
    _BRIDGE_EXECUTOR = executor


class ProseContinuerAgent(BaseAgent[ProseDraft]):
    """续写 Agent。光标前文 + 章节目标 → 一段新文。

    ## 输出用 `ProseDraft`，不另立 schema

    一个 prompt 目录只能有一个输出契约（`test_prompt_files` 的
    `OUTPUT_CONTRACTS` 按 agent_id 索引，正例 JSON 逐条按它校验）。既然续写
    共用 `prose_writer` 这个目录，输出就必须是 `ProseDraft`。

    这不是妥协：续写产出的确实是「一段正文」，`ProseDraft` 的三个字段都适用。
    原先设想的 `continues_from`（模型自报接的是哪一句，用于查它有没有接错位置）
    改由节点用代码检查——「续写有没有重复前文的尾巴」是确定性判断，
    规格 7.5 要求这类任务用普通代码实现，不做成 Agent 输出字段。
    """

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
            agent_id="prose_writer",
            capability_slot="creative_longform",
            output_schema=ProseDraft,
            model_id=model_id,
            model_config_id=model_config_id,
            price_input_per_1m=price_input_per_1m,
            price_output_per_1m=price_output_per_1m,
            max_cost=max_cost,
            model_max_output_tokens=model_max_output_tokens,
            max_attempts=max_attempts,
            # prompt 用 `prompts/prose_writer/v1_continue.md`。
            #
            # `BaseAgent.run` 按 `load_prompt(self.agent_id, ..., prompt_version)`
            # 取 prompt，也就是 `prompts/{agent_id}/{version}.md`——没有「换目录」
            # 这个钩子，只能换版本名。而版本文件按 `v*.md` 收集，所以叫
            # `v1_continue` 而不是 `continue_v1`。
            #
            # 这个值会落到 `agent_runs.prompt_version` 上，写在那里是准确的：
            # 这一次调用用的确实是那份 prompt。
            prompt_version=current_prompt_version("prose_writer", "continue"),
        )
        self._provider = provider

    def continue_prose(
        self,
        *,
        preceding_text: str,
        context_packet: str,
        chapter_goal: str,
        instruction: str,
        job_id: str | None = None,
        node_name: str | None = None,
    ):
        """执行续写，返回 Envelope[ProseContinuation]。"""
        context = {
            "preceding_text": preceding_text,
            "context_packet": context_packet,
            "chapter_goal": chapter_goal,
            "instruction": instruction,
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
                    # 续写上限 2000 字符（INSERTION_MAX_CHARS），留足 token。
                    max_output_tokens=self._output_tokens(4096),
                    # 温度取 prose_writer 那份 meta.yaml（0.9）：续写与写整章
                    # 是同一种创作任务，没有理由用不同的温度。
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
                fence_body(lines)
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
