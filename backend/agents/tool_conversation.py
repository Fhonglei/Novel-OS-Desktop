"""工具对话 Agent：一轮带工具的模型调用（规格 3.1 `conversation_reasoning` 槽位）。

## 与 `conversation_responder` 的分工

`conversation_responder` 的活儿是「把服务层查好的数据说成人话」——一次调用、
结构化输出、结束。它拿到的数据由服务层决定查什么。

这个 Agent 反过来：它**自己决定**要什么数据，通过工具调用说出来。所以它的
一次调用不产出最终答复，只产出「下一步动作」——要么是几个工具调用，要么是
一段最终答复。多轮怎么串由服务层的循环负责（`services/chat_tool_loop.py`）。

## 为什么不继承 `BaseAgent`

`BaseAgent.run()` 的形状是「prompt → 校验成某个 Schema → 信封」，其中重试
逻辑与 `max_attempts` 绑在一次调用上。工具对话没有输出 Schema（响应可能是
工具调用，那不符合任何业务模型），而「轮数」与「重试次数」是两个不能混的
概念：三轮对话里每轮都可以各自重试三次。

所以这里只复用 `BaseAgent` 的两件真正通用的东西——输出上限的夹取与成本计算
——通过组合而不是继承拿到。

## 这个 Agent 不访问数据库

架构守卫（`test_architecture_guards.py`）静态禁止 `agents/` 导入数据库相关
模块。工具**定义**是纯契约（`schemas/chat_tools.py`），工具**执行**在服务层。
这个 Agent 只负责：把工具清单交给模型、把模型要调什么读出来。
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agents.envelope import AgentEnvelope, AgentRunStatus
from agents.prompt_loader import load_prompt, current_prompt_version
from providers.base import (
    CompletionRequest,
    ModelProvider,
    ProviderError,
    TokenUsage,
    ToolCall,
)
from schemas.chat_tools import all_tool_schemas
from utils.async_bridge import ensure_single_thread_executor, run_coroutine_sync

logger = logging.getLogger(__name__)

_BRIDGE_EXECUTOR: Any = None
_BRIDGE_LOCK = threading.Lock()

#: 一轮的输出上限。
#:
#: 取 4096 而不是更大：这个 Agent 的产出是「工具调用参数」或「一段回复」，
#: 两者都不长。而 `propose_settings` 一次可以带二十条设定，每条含正文与依据
#: ——那是这里最长的一种产出，实测在 3000 token 上下，留出余量取 4096。
_DEFAULT_MAX_OUTPUT_TOKENS = 4096

#: 这个 Agent 的标识与槽位。与 `agents` 表、`003_seed_agents.sql` 对齐。
AGENT_ID = "conversation_responder"
CAPABILITY_SLOT = "conversation_reasoning"


@dataclass(frozen=True)
class RoundResult:
    """一轮调用的产物。

    `tool_calls` 非空表示模型要继续；空表示 `text` 是最终答复。两者不会同时
    为空——那种情况在适配器层就报 EMPTY_RESPONSE 了。
    """

    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: TokenUsage = field(default_factory=TokenUsage)
    latency_ms: int = 0
    reasoning_content: str | None = None

    @property
    def wants_tools(self) -> bool:
        return bool(self.tool_calls)


class ToolConversationRoundAudit(BaseModel):
    """已完成模型调用的最小审计载荷，不保存输入、回复或工具内容。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["tool_conversation_round"] = "tool_conversation_round"
    response_kind: Literal["tool_calls", "answer"]
    tool_call_count: int = Field(ge=0)
    text_length: int = Field(ge=0)


class ToolConversationAgent:
    """驱动一轮带工具的对话调用。"""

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
        self._provider = provider
        self.model_id = model_id
        self.model_config_id = model_config_id
        self.agent_id = AGENT_ID
        self.capability_slot = CAPABILITY_SLOT
        self.prompt_version = prompt_version if prompt_version is not None else current_prompt_version(AGENT_ID, "tool")
        self._price_in = price_input_per_1m
        self._price_out = price_output_per_1m
        self._model_max_output = model_max_output_tokens
        #: 用户配的单次成本上限（`agents.max_cost`，规格 3.3）。
        #:
        #: ## 为什么工具循环比一次性 Agent 更需要它
        #:
        #: `BaseAgent` 那边这个上限拦的是「失败后的重试」——最坏三次调用。
        #: 工具循环一次能跑六轮，每轮都是一次完整的模型调用，而且每轮的输入
        #: 都比上一轮长（工具结果不断累加进线程）。也就是说这里的最坏花费
        #: 比一次性调用高一个量级。
        #:
        #: 我最初的判断是「轮数上限已经够了，不必再要成本闸门」。那是错的：
        #: 轮数管的是次数，而同样六轮在便宜模型与贵模型上差几十倍。用户在界面
        #: 上填了金额上限，循环无视它，就是架构守卫
        #: （`test_max_cost_reaches_the_agent`）说的那种「静默失效的防线」。
        self.max_cost = max_cost
        #: 保留以对齐其余 Agent 的构造签名。工具循环自己不重试
        #: （重试在 `RetryingProvider` 那一层，见 `call_round` 的说明），
        #: 所以这个值只作记录，不参与控制流。
        self.max_attempts = max_attempts
        self._spent = 0.0

    # ------------------------------------------------------------------
    # prompt
    # ------------------------------------------------------------------

    def render_system_prompt(self, context: dict[str, Any]) -> str:
        """渲染这次对话的系统提示。

        用 `load_prompt` 而不是在代码里拼字符串：prompt 是可版本化的资产
        （规格 28.1），写进代码就没法在不改代码的情况下调整，也不会被
        `test_prompt_files.py` 检查。

        目录名取 `self.agent_id` 而不是写死一个字符串。这里曾经写死
        `"tool_conversation"` —— 而 prompt 实际在 `conversation_responder/v2.md`
        （这个 Agent 复用那个 agent_id 与槽位，见模块 docstring）。
        结果是生产路径上必然 `FileNotFoundError`，而循环的单测用的替身
        根本不调这个方法，所以全绿。是 e2e 那一步照出来的。
        """
        return load_prompt(self.agent_id, context, self.prompt_version)

    # ------------------------------------------------------------------
    # 一轮调用
    # ------------------------------------------------------------------

    def call_round(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        allow_tools: bool = True,
    ) -> RoundResult:
        """发一次调用，返回模型这一轮想做什么。

        Args:
            allow_tools: 是否给模型工具。撞轮数上限时循环层会把它设成 False
                再发最后一次——那一次要的是「用你已经拿到的东西给个答复」，
                给了工具它会继续要求调用，于是永远收不到答复
                （见 `chat_tool_loop` 的 `_final_answer_round`）。

        ## 为什么不重试

        重试策略由 `RetryingProvider` 在下面一层做（规格 17.5，只重试三类
        瞬时错误）。在这里再包一层会让真实调用次数变成两层相乘——那正是
        本仓库修过一次的缺陷（一次持续超时打出九次上游调用）。
        """
        request = CompletionRequest(
            model_name=self.model_id.split("/", 1)[-1],
            system_prompt=system_prompt,
            messages=messages,
            max_output_tokens=self._output_tokens(),
            # 刻意不传 `response_schema`：它与 `tools` 争夺同一个出口，
            # 同时给会让上游忽略其中一个而不给任何提示
            # （见 `CompletionRequest.tools` 的说明）。
            tools=all_tool_schemas() if allow_tools else None,
        )

        start = time.time()
        response = run_coroutine_sync(
            self._provider.complete(request), _bridge_executor
        )
        latency_ms = int((time.time() - start) * 1000)
        # 记账在解析之前，与 `BaseAgent._charge` 同一位置、同一理由：
        # 失败路径上 usage 拿不到，只按成功路径累计会让最贵的那条路径
        # （反复失败）恰好完全不计费。
        self._charge(response.usage)

        return RoundResult(
            text=response.text,
            tool_calls=list(response.tool_calls),
            usage=response.usage,
            latency_ms=latency_ms,
            reasoning_content=response.reasoning_content,
        )

    def _output_tokens(self) -> int:
        """把想要的输出长度夹到模型声明的上限之内。

        与 `BaseAgent._output_tokens` 同一判据：Agent 的数字是需求，
        模型的数字是天花板，取 min。直接用天花板会让每轮都去申请模型的最大
        额度，在按额度预留显存的本地推理后端上明显变慢。
        """
        if self._model_max_output is None or self._model_max_output <= 0:
            return _DEFAULT_MAX_OUTPUT_TOKENS
        return min(_DEFAULT_MAX_OUTPUT_TOKENS, int(self._model_max_output))

    # ------------------------------------------------------------------
    # 记账
    # ------------------------------------------------------------------

    def envelope_for(
        self,
        *,
        usage: TokenUsage,
        latency_ms: int,
        round_result: RoundResult | None = None,
        status: AgentRunStatus = AgentRunStatus.OK,
        input_packet_hash: str = "",
        error_type: str | None = None,
        error_detail: str | None = None,
        job_id: str | None = None,
        node_name: str | None = None,
    ) -> AgentEnvelope[ToolConversationRoundAudit]:
        """造一条运行审计信封（规格 3.6）。

        ## 为什么每轮都要记一条

        本仓库已经踩过一次：记账只做在适配器层，六个 Agent 漏记，其中包括最贵
        的正文生成。工具循环更容易漏——一次用户提问可能打出五轮调用，只记
        最后一轮的话，成本统计会低到只有实际的五分之一，而那个数字看起来
        完全正常（就是一次对话的价钱）。

        成功信封使用这一轮真实结果的类型与数量作为结构化输出，满足统一信封
        的校验约束。审计不保存完整 prompt、对话正文、工具参数或工具结果。
        失败时没有轮次结果，`output` 保持 None，并记录错误分类与详情。
        """
        output: ToolConversationRoundAudit | None = None
        if status == AgentRunStatus.OK:
            if round_result is None:
                raise ValueError("成功的工具对话审计必须提供这一轮的真实结果。")
            output = ToolConversationRoundAudit(
                response_kind="tool_calls" if round_result.wants_tools else "answer",
                tool_call_count=len(round_result.tool_calls),
                text_length=len(round_result.text),
            )

        return AgentEnvelope[ToolConversationRoundAudit](
            job_id=job_id,
            node_name=node_name,
            capability_slot=self.capability_slot,
            agent_id=self.agent_id,
            prompt_version=getattr(self, "_effective_prompt_version", self.prompt_version),
            model_id=self.model_id,
            model_config_id=self.model_config_id,
            input_packet_hash=input_packet_hash,
            output=output,
            tokens_in=usage.input_tokens,
            tokens_out=usage.output_tokens,
            cached_tokens=usage.cached_tokens,
            cost=self.cost_of(usage),
            latency_ms=latency_ms,
            status=status,
            error_type=error_type,
            error_detail=error_detail,
            retry_count=0,
        )

    def cost_of(self, usage: TokenUsage) -> float:
        """按当次单价算这轮的钱。缺单价时返回 0。

        返回 0 而不是估一个：编出来的数字会让成本统计看起来正常，而偏差
        无从发现。缺单价本身应当由模型配置那一层提示用户。
        """
        if self._price_in is None and self._price_out is None:
            return 0.0
        price_in = self._price_in or 0.0
        price_out = self._price_out or 0.0
        return (
            usage.input_tokens * price_in / 1_000_000
            + usage.output_tokens * price_out / 1_000_000
        )

    def _charge(self, usage: TokenUsage) -> None:
        """累计这次调用的花费，供成本闸门判断（规格 3.3）。

        与 `BaseAgent._charge` 同名同语义：架构守卫按这个名字静态检查
        「调了模型的模块有没有记账」，改名会让守卫认不出来。
        """
        self._spent += self.cost_of(usage)

    @property
    def spent(self) -> float:
        """本次循环至今累计花费。循环层按它判预算。"""
        return self._spent

    def over_budget(self) -> str | None:
        """超出成本上限时给出中文说明，未超返回 None。

        缺单价时 `cost_of` 恒为 0，于是永远不超 —— 与 `BaseAgent._over_budget`
        同一取舍：算不出花费就不该凭空拦人。那种情况在模型解析阶段已经发过
        `cost_limit_unenforceable` 警告。
        """
        if self.max_cost is None:
            return None
        if self._spent <= self.max_cost:
            return None
        return (
            f"这次对话已累计花费 {self._spent:.4f}，超过该 Agent 的单次成本上限 "
            f"{self.max_cost}，已停止继续调用工具。"
            "可以在 Agent 配置里调高上限，或换用更便宜的模型再问一次。"
        )

    def reset_spending(self) -> None:
        """把累计花费归零。

        循环层在每次 `run()` 开始时调一次：上限是「单次任务」的上限
        （规格 3.3），不是这个 Agent 实例生命期的。不归零的话，同一个实例
        服务第二次提问时会带着上一次的账，第二次对话可能一轮都跑不了。
        """
        self._spent = 0.0


def _bridge_executor() -> Any:
    """按需获取工具对话专属的单线程异步桥。

    与 `conversation_responder` 同一形状但**独立一个**：两者会在同一进程里
    并存，共用一个单线程执行器意味着一条路的调用会排在另一条后面。
    """
    global _BRIDGE_EXECUTOR
    return ensure_single_thread_executor(
        lambda: _BRIDGE_EXECUTOR,
        _set_bridge_executor,
        _BRIDGE_LOCK,
        thread_name_prefix="tool-conversation-bridge",
    )


def _set_bridge_executor(executor: Any) -> None:
    global _BRIDGE_EXECUTOR
    _BRIDGE_EXECUTOR = executor
