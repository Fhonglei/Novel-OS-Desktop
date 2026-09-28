"""对话回复 Agent（规格 3.1 `conversation_reasoning` 槽位、4.1 用途清单）。

承载该槽位四项职责里的前三项：对话、问设定、剧情讨论。第四项「自然语言控制」
由 `intent_dispatcher` 承载 —— 两者的分工是「判断要做什么」与「把话说出来」。

它不查库、不写库，只接收调用方注入的 Provider、已渲染上下文与**已经查好的**
数据，并把 Provider 的真实 usage 交给 BaseAgent。

## 为什么把查询结果当参数传进来

架构守卫禁止 `agents/` 访问数据库。但这里还有一层更实际的理由：这个 Agent
的活儿是「把查到的东西说成人话」，让它自己去查就等于让它决定查什么、
查到多少算够 —— 那是服务层已经用确定性代码做完的判断（规格 7.5）。
"""

from __future__ import annotations

import io
import json
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from agents.base import AgentExecutionResult, AgentOutputFormatError, BaseAgent
from agents.envelope import AgentEnvelope, AgentRunStatus
from agents.prompt_loader import load_prompt, load_prompt_metadata
from providers.base import (
    CompletionRequest,
    ModelProvider,
    ProviderError,
    ProviderErrorType,
    TokenUsage,
)
from agents.reply_stream import ReplyTextExtractor
from schemas.chat import ConversationReply
from utils.async_bridge import ensure_single_thread_executor, run_coroutine_sync

#: 回复长度上限。prompt 里要求讨论剧情不超过三百字，中文约 1.5 token/字，
#: 留出 JSON 结构与依据列表的余量后取 2048 —— 够用，又不至于让模型
#: 把「可以长一些」理解成「越长越好」。
_DEFAULT_MAX_OUTPUT_TOKENS = 2048
_BRIDGE_EXECUTOR: Any = None
_BRIDGE_LOCK = threading.Lock()


@dataclass(frozen=True)
class _StreamResult:
    """一次流式调用流完之后的产物。

    `raw_text` 是攒下来的完整响应（含 JSON 结构），不是给用户看的那段字 ——
    校验要用它。`usage` 与 `latency_ms` 是写 `agent_runs` 要的（规格 3.6）：
    流式不记这两项会让审计里出现一批零成本、零耗时的调用。
    """

    raw_text: str
    usage: TokenUsage = field(default_factory=TokenUsage)
    latency_ms: int = 0


class ConversationResponderAgent(BaseAgent[ConversationReply]):
    """把服务层查好的数据与作者的话，变成一段能读的回复。"""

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
            agent_id="conversation_responder",
            capability_slot="conversation_reasoning",
            output_schema=ConversationReply,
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
        #: 上一次 `stream()` 流完之后的产物。`stream()` 是异步生成器，没法
        #: 在产出文本之外再返回一个值，所以结果挂在实例上由调用方取。
        #: 一个 Agent 实例只服务一次调用（工厂每次现造），不存在串场。
        self.last_stream_result: _StreamResult | None = None

    def run(
        self,
        user_message: str,
        reply_task: str,
        retrieved_data: str = "",
        recent_turns: str = "",
        context_packet: str = "",
        job_id: str | None = None,
        node_name: str | None = None,
    ):
        """渲染回复所需的 prompt 上下文。

        `reply_task` 没有默认值：它决定这一轮要不要依据数据作答，
        漏传会让 Agent 在「闲聊」与「答设定」之间自行选择 —— 而那正是
        服务层已经根据意图判定过的事。
        """
        return super().run(
            self._build_context(
                user_message=user_message,
                reply_task=reply_task,
                retrieved_data=retrieved_data,
                recent_turns=recent_turns,
                context_packet=context_packet,
            ),
            job_id=job_id,
            node_name=node_name,
        )

    @staticmethod
    def _build_context(
        *,
        user_message: str,
        reply_task: str,
        retrieved_data: str,
        recent_turns: str,
        context_packet: str,
    ) -> dict[str, Any]:
        """两条路共用同一份 prompt 变量。

        分开写会让流式与非流式的提示词慢慢分叉，而分叉的表现是「流式回复的
        口吻和非流式不一样」—— 极难归因。
        """
        return {
            "user_message": user_message,
            "reply_task": reply_task,
            "retrieved_data": retrieved_data,
            "recent_turns": recent_turns,
            "context_packet": context_packet,
            "output_schema": json.dumps(
                ConversationReply.model_json_schema(),
                ensure_ascii=False,
                indent=2,
            ),
        }

    async def stream(
        self,
        *,
        user_message: str,
        reply_task: str,
        retrieved_data: str = "",
        recent_turns: str = "",
        context_packet: str = "",
    ) -> AsyncIterator[str]:
        """流式产出回复文本，流完后把完整结果留在 `last_stream_result` 上。

        ## 结构化输出与流式的冲突，以及这里怎么折中

        契约 `ConversationReply` 要校验 `grounded_in` 与 `answered_from_data`
        一致，那必须拿到**完整** JSON。而流式的意义正是不等完整结果。

        折中：流式期间只把 `reply` 字段的内容推出去（`ReplyTextExtractor` 负责
        从没写完的 JSON 里增量取它），同时把原始文本全部攒下来；流结束后再解析、
        再校验。所以用户看到的字来自模型的真实增量，而契约仍然被验。

        ## 为什么这条路不重试

        `BaseAgent.run` 的三次重试建立在「失败了没人看见」之上。流式下前面的字
        已经在用户屏幕上，第二次尝试会把它们换成另一段话，而用户不知道发生了
        什么。所以这里失败就是失败，由调用方如实告知，让用户自己决定要不要重发。

        校验失败时**不落库**：那条回复不进历史，前端刷新后它不存在。这一点是
        故意的 —— 界面上残留一段没通过校验的回复，比没有回复更糟。
        """
        prompt = self._render_prompt(
            user_message=user_message,
            reply_task=reply_task,
            retrieved_data=retrieved_data,
            recent_turns=recent_turns,
            context_packet=context_packet,
        )
        request = CompletionRequest(
            model_name=self.model_id.split("/", 1)[-1],
            system_prompt=None,
            messages=[{"role": "user", "content": prompt}],
            max_output_tokens=self._output_tokens(_DEFAULT_MAX_OUTPUT_TOKENS),
            temperature=self._temperature(),
            response_schema=ConversationReply.model_json_schema(),
        )

        extractor = ReplyTextExtractor()
        raw = io.StringIO()
        usage_box: list[TokenUsage] = []
        started = time.time()

        async for chunk in self._provider.stream_complete(
            request, usage_sink=usage_box.append
        ):
            raw.write(chunk)
            visible = extractor.feed(chunk)
            if visible:
                yield visible

        self.last_stream_result = _StreamResult(
            raw_text=raw.getvalue(),
            usage=usage_box[-1] if usage_box else TokenUsage(),
            latency_ms=int((time.time() - started) * 1000),
        )

    def stream_envelope(
        self,
        output: ConversationReply | None,
        *,
        error_detail: str | None = None,
    ) -> AgentEnvelope[ConversationReply]:
        """按流式结果造审计信封（规格 3.6）。

        复用 `BaseAgent._envelope` 而不是另写一份：`agent_runs` 的字段口径
        必须与非流式完全一致，否则同一个 Agent 在两条路上的记录长得不一样，
        统计时要先判断「这条是哪条路来的」。

        `input_packet_hash` 传空串：流式路径没有走 `BaseAgent.run` 那套输入
        哈希（它在 run 里算），而这里如实留空比编一个哈希好 —— 编出来的值
        会让「按输入哈希找同一次调用」这类排查得到错误结果。
        """
        result = self.last_stream_result or _StreamResult(raw_text="")
        return self._envelope(
            job_id=None,
            node_name=None,
            input_packet_hash="",
            output=output,
            usage=result.usage,
            latency_ms=result.latency_ms,
            status=(
                AgentRunStatus.OK
                if output is not None
                else AgentRunStatus.SCHEMA_ERROR
            ),
            #: 与 `_classify_failure` 对校验失败的归因保持字面一致。这一列会
            #: 被按值分组统计，写成别的字符串会凭空多出一类错误。
            error_type=None if output is not None else "output_format_error",
            error_detail=error_detail,
            retry_count=0,
        )

    def parse_stream_result(self) -> ConversationReply:
        """解析并校验流式攒下来的完整文本。

        单独一步而不是塞进 `stream()`：生成器抛出的异常会在调用方的 `async for`
        里冒出来，那时已经推了半段文本给前端，处理路径与「一开始就失败」不同。
        分开之后调用方能明确区分「流本身断了」与「流完了但内容不合契约」。
        """
        if self.last_stream_result is None:
            raise RuntimeError("还没有流式结果可解析。")
        return ConversationReply(
            **self._parse_json_object(self.last_stream_result.raw_text)
        )

    def _render_prompt(
        self,
        *,
        user_message: str,
        reply_task: str,
        retrieved_data: str,
        recent_turns: str,
        context_packet: str,
    ) -> str:
        """渲染 prompt。流式与非流式共用，避免两条路的提示词逐渐分叉。"""
        return load_prompt(
            self.agent_id,
            self._build_context(
                user_message=user_message,
                reply_task=reply_task,
                retrieved_data=retrieved_data,
                recent_turns=recent_turns,
                context_packet=context_packet,
            ),
            self.prompt_version,
        )

    def _execute(
        self, prompt: str, retry_count: int
    ) -> AgentExecutionResult[ConversationReply]:
        """发起一次结构化 Provider 调用并保留其真实 usage。"""
        request = CompletionRequest(
            model_name=self.model_id.split("/", 1)[-1],
            system_prompt=None,
            messages=[{"role": "user", "content": prompt}],
            max_output_tokens=self._output_tokens(_DEFAULT_MAX_OUTPUT_TOKENS),
            temperature=self._temperature(),
            response_schema=ConversationReply.model_json_schema(),
        )
        response = run_coroutine_sync(self._provider.complete(request), _bridge_executor)
        # 成本闸门要算上失败的那几次：解析失败也已经花了钱（规格 3.3）。
        self._charge(response.usage)
        return AgentExecutionResult(
            output=ConversationReply(**self._parse_json_object(response.text)),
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
                "模型返回了空内容，无法生成回复。",
            )
        if stripped.startswith("```"):
            lines = stripped.splitlines()
            body = (
                lines[1:-1]
                if len(lines) >= 2 and lines[-1].strip().startswith("```")
                else lines[1:]
            )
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
    """按需获取 conversation-responder 专属单线程异步桥。"""
    global _BRIDGE_EXECUTOR
    return ensure_single_thread_executor(
        lambda: _BRIDGE_EXECUTOR,
        _set_bridge_executor,
        _BRIDGE_LOCK,
        thread_name_prefix="conversation-responder-bridge",
    )


def _set_bridge_executor(executor: Any) -> None:
    global _BRIDGE_EXECUTOR
    _BRIDGE_EXECUTOR = executor
