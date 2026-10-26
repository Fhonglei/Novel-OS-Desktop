"""工具调用循环（对话模式的 Agentic 驱动）。

规格依据：4.2 节、4.3 节（操作需确认）、3.6 节（运行记账）、17.5 节（重试）、
23.1 节（错误文案要说明「发生了什么、可以怎么做」）。

## 循环的形状

    用户说一句话
      → 模型：我要看现有设定           （工具调用）
      → 执行：读库，把结果回喂
      → 模型：我要问作者题材            （工具调用）
      → 暂停，等用户点选项
      → 用户点了「东方玄幻」
      → 模型：这批设定提交给他确认        （工具调用）
      → 暂停，等用户点确认卡
      → 用户确认 → 落成 candidate

关键点：**循环在需要用户的地方停下来，不替他决定**。这不是限制，而是这套
产品与「AI 直接写文件」那类工具的根本差别 —— 最高原则 13、17 要求草稿与
对话产出不能自动成为事实。

## 为什么轮数上限是必须的，以及撞上限不能装作正常

模型可能反复调同一个工具（读设定 → 觉得不够 → 再读一次），或者在两个工具
之间来回。没有上限，一次提问能烧掉几十次调用的钱。

但撞上限**不是正常结局**：它意味着模型没能在给定轮数内回答完。这时必须
- 再发一次不带工具的调用，让它用已有信息给个答复（否则用户什么都拿不到）；
- 在结果里标明 `MAX_ROUNDS`，界面要明示这一点。

不标明的后果是：用户拿到一个看起来完整、实际上基于不完整信息的答复，
而他没有任何线索知道这件事。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Callable

from agents.envelope import AgentRunStatus
from agents.tool_conversation import RoundResult, ToolConversationAgent
from providers.base import ProviderError, TokenUsage, ToolCall
from schemas.chat import ClarifyingOption
from schemas.chat_tools import ToolKind, ToolLoopStop, ToolName, ToolOutcome, ToolResult, tool_kind

logger = logging.getLogger(__name__)

#: 一次用户提问最多允许的模型调用轮数。
#:
#: 取 6 的依据是实际路径长度：读设定 → 问作者 → 读设定确认 → 提交设定，
#: 四轮走完一次完整的「开新书」流程。留两轮余量给模型改参数重试
#: （工具报错后它会再试一次）。
#:
#: 再大没有收益：走到第七轮还没收敛的，多数是模型在两个读取工具之间来回，
#: 而那种情况多给几轮也不会收敛，只是多花钱。
DEFAULT_MAX_ROUNDS = 6

#: 一轮里最多执行几个工具调用。
#:
#: 模型可以一轮要求调多个（读设定 + 读大纲），那是好事，省一次往返。
#: 但上限是必要的：见过模型一轮要求二十次读取的情况，那会把一轮变成
#: 二十次数据库查询，且结果拼起来超过上下文窗口。
MAX_CALLS_PER_ROUND = 8


@dataclass
class LoopOutcome:
    """一次循环跑完的产物。

    `stop` 决定界面怎么显示，其余字段按 `stop` 取用：

    - `ANSWERED` / `MAX_ROUNDS`：读 `text`。
    - `AWAITING_CONFIRMATION`：读 `cards`（同时 `text` 可能有一段说明）。
    - `AWAITING_ANSWER`：读 `pending_question` 与 `pending_options`。
    - `FAILED`：读 `error`。
    """

    stop: ToolLoopStop
    text: str = ""
    cards: list[dict[str, Any]] = field(default_factory=list)
    pending_question: str | None = None
    pending_options: list[ClarifyingOption] = field(default_factory=list)
    error: str | None = None
    #: 这次循环一共跑了几轮模型调用。给界面与成本排查用。
    rounds: int = 0
    #: 累计用量。**所有轮次之和**，不是最后一轮。
    #:
    #: 只记最后一轮的后果：一次五轮的对话在 `agent_runs` 里看起来只花了
    #: 一轮的钱。那个数字看着完全正常（就是一次对话的价钱），所以偏差
    #: 不会有人发现 —— 本仓库已经踩过一次同形的坑（记账只做在适配器层，
    #: 六个 Agent 漏记）。
    usage: TokenUsage = field(default_factory=TokenUsage)
    #: 这次循环里执行过的工具名，按顺序。排查「它到底查了什么」用。
    tools_used: list[str] = field(default_factory=list)


class ChatToolLoop:
    """驱动模型与工具之间的多轮往返。

    ## 这一层不落库

    它产出 `LoopOutcome`，由 `ChatService` 决定怎么落 —— 消息、卡片、审计
    都在那里写。分开的理由：循环要能在测试里脱离数据库跑（造一个模型响应
    序列，断言它调了哪些工具、停在哪种结局），而那正是这类逻辑最需要覆盖的
    部分。
    """

    def __init__(
        self,
        *,
        agent: ToolConversationAgent,
        executor: Any,
        record_run: Callable[[Any], None] | None = None,
        max_rounds: int = DEFAULT_MAX_ROUNDS,
        allow_write_tools: bool = True,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> None:
        """
        Args:
            agent: 负责一轮调用的 Agent。
            executor: `ChatToolExecutor`。
            record_run: 每轮记一条审计。为 None 时不记 —— 只有测试该这样。
                生产路径必须传，否则 `agent_runs` 里会缺掉全部工具对话的
                成本（规格 3.6）。
            max_rounds: 轮数上限。
        """
        self._agent = agent
        self._executor = executor
        self._record = record_run
        self._max_rounds = max(1, int(max_rounds))
        self._allow_write_tools = allow_write_tools
        self._is_cancelled = is_cancelled or (lambda: False)

    # ------------------------------------------------------------------
    # 入口
    # ------------------------------------------------------------------

    def run(
        self,
        *,
        project_id: str,
        system_prompt: str,
        messages: list[dict[str, Any]],
    ) -> LoopOutcome:
        """跑完一次循环。

        `messages` 是这次对话到目前为止的消息（含用户这一轮的话）。
        循环内部会往它的副本上追加助手消息与工具结果，不改传入的列表 ——
        调用方可能还要用它做别的（例如记日志）。
        """
        thread = list(messages)
        total = TokenUsage()
        tools_used: list[str] = []

        # 成本上限是「单次任务」的上限（规格 3.3），不是 Agent 实例生命期的。
        # 不归零的话，同一个实例服务第二次提问时会带着上一次的账。
        self._agent.reset_spending()

        for round_index in range(self._max_rounds):
            if self._is_cancelled():
                return self._cancelled(round_index, total, tools_used)
            # 预算闸门在**发起下一轮之前**判：这一轮的钱花没花已成事实，
            # 能拦的是下一次。与 `BaseAgent.run` 里那道闸门同一位置逻辑。
            #
            # 第一轮不判：此时 `spent` 必然是 0，而如果用户把上限设成 0，
            # 在这里拦下会让他连一次调用都发不出去，界面上表现为「点了没反应」。
            # 那种配置应当在模型解析阶段提示，不该在这里静默阻断。
            if round_index > 0:
                over = self._agent.over_budget()
                if over is not None:
                    logger.info("工具对话在第 %d 轮前撞成本上限", round_index + 1)
                    return self._answer_within_budget(
                        system_prompt=system_prompt, thread=thread,
                        total=total, tools_used=tools_used,
                        rounds=round_index, note=over,
                    )
            try:
                result = self._agent.call_round(
                    system_prompt=system_prompt, messages=thread
                )
            except ProviderError as exc:
                total = _add_usage(total, exc.usage or TokenUsage())
                self._record_provider_failure(exc)
                return LoopOutcome(
                    stop=ToolLoopStop.FAILED,
                    error=self._describe_failure(exc),
                    rounds=round_index,
                    usage=total,
                    tools_used=tools_used,
                )

            total = _add_usage(total, result.usage)
            self._record_round(
                usage=result.usage, latency_ms=result.latency_ms, round_result=result,
            )

            # 已发往模型的调用仍记账，但停止之后不能继续工具调用或返回待批准卡。
            if self._is_cancelled():
                return self._cancelled(round_index + 1, total, tools_used)

            if not result.wants_tools:
                # 模型给了最终答复，正常收敛。
                return LoopOutcome(
                    stop=ToolLoopStop.ANSWERED,
                    text=result.text,
                    rounds=round_index + 1,
                    usage=total,
                    tools_used=tools_used,
                )

            # 模型要调工具。把它这一轮的发言（含工具调用）追加进线程 ——
            # 少了这一步，下一轮模型看不到自己刚才要求调什么，会重复要求。
            thread.append(_assistant_message(result))

            calls = result.tool_calls[:MAX_CALLS_PER_ROUND]
            if len(result.tool_calls) > MAX_CALLS_PER_ROUND:
                logger.warning(
                    "模型一轮要求了 %d 个工具调用，只执行前 %d 个。",
                    len(result.tool_calls), MAX_CALLS_PER_ROUND,
                )

            pause = self._execute_calls(
                project_id=project_id, calls=calls, thread=thread,
                tools_used=tools_used,
            )
            for skipped in result.tool_calls[MAX_CALLS_PER_ROUND:]:
                thread.append(_tool_message(skipped.call_id, ToolResult(
                    call_id=skipped.call_id, tool_name=skipped.tool_name,
                    outcome=ToolOutcome.FAILED, message="本轮工具数量超限，此操作没有执行。请在后续轮次按需调用。",
                )))
            if self._is_cancelled():
                return self._cancelled(round_index + 1, total, tools_used)
            if pause is not None:
                # 有工具要求停下来等用户。
                #
                # ## 为什么这一轮的其余工具结果照样进了线程
                #
                # `_execute_calls` 把每个调用的结果都追加了 —— 包括暂停之前
                # 那几个。协议要求每个 tool_call 都有对应的 tool 结果消息，
                # 缺一个下一轮就是非法请求。而用户回答之后循环会从这个线程
                # 继续，那些读取结果正好还在。
                return LoopOutcome(
                    stop=pause.stop,
                    text=result.text,
                    cards=pause.cards,
                    pending_question=pause.pending_question,
                    pending_options=pause.pending_options,
                    rounds=round_index + 1,
                    usage=total,
                    tools_used=tools_used,
                )

        # 撞上限。再问一次，不给工具。
        return self._final_answer_round(
            system_prompt=system_prompt, thread=thread,
            total=total, tools_used=tools_used,
        )

    # ------------------------------------------------------------------
    # 工具执行
    # ------------------------------------------------------------------

    @dataclass
    class _Pause:
        """某个工具要求停下来等用户。"""

        stop: ToolLoopStop
        cards: list[dict[str, Any]] = field(default_factory=list)
        pending_question: str | None = None
        pending_options: list[ClarifyingOption] = field(default_factory=list)

    def _execute_calls(
        self,
        *,
        project_id: str,
        calls: list[ToolCall],
        thread: list[dict[str, Any]],
        tools_used: list[str],
    ) -> _Pause | None:
        """执行这一轮的工具调用，结果追加到线程。

        返回非 None 表示要暂停。**即使暂停，也把所有调用的结果都追加进线程**
        —— 协议要求每个 `tool_call_id` 都有对应的结果消息，缺一个下一轮就是
        非法请求（上游会 400，而那个 400 看起来像「模型不支持工具」）。
        """
        pause: ChatToolLoop._Pause | None = None

        for call in calls:
            if self._is_cancelled():
                return self._Pause(stop=ToolLoopStop.CANCELLED)
            if pause is not None and call.tool_name in {
                n.value for n in ToolName if tool_kind(n) is ToolKind.WRITE
            }:
                thread.append(_tool_message(call.call_id, ToolResult(
                    call_id=call.call_id, tool_name=call.tool_name,
                    outcome=ToolOutcome.FAILED, message="已暂停等待作者，此操作尚未执行。",
                )))
                continue
            try:
                writes = tool_kind(ToolName(call.tool_name)) is ToolKind.WRITE
            except ValueError:
                writes = False
            if writes and not self._allow_write_tools:
                # 这是用户指定的权限边界，不能只靠 prompt 希望模型自觉遵守。
                result = ToolResult(
                    call_id=call.call_id, tool_name=call.tool_name,
                    outcome=ToolOutcome.FAILED,
                    message="作者为本条消息选择了只回答。请直接回答或提问，不得生成操作卡或派发任务。",
                )
            else:
                result = self._executor.execute(
                    project_id=project_id,
                    call_id=call.call_id,
                    tool_name=call.tool_name,
                    arguments=call.arguments,
                )
                tools_used.append(call.tool_name)
            thread.append(_tool_message(call.call_id, result))

            if pause is not None:
                # 已经决定暂停了，后面的工具结果照样收进线程（见上），
                # 但不覆盖第一个暂停原因：先提出的那个才是用户看到的。
                continue

            if result.outcome is ToolOutcome.AWAITING_CONFIRMATION:
                pause = self._Pause(
                    stop=ToolLoopStop.AWAITING_CONFIRMATION, cards=list(result.cards)
                )
            elif result.outcome is ToolOutcome.AWAITING_ANSWER:
                pause = self._Pause(
                    stop=ToolLoopStop.AWAITING_ANSWER,
                    pending_question=result.pending_question,
                    pending_options=list(result.pending_options),
                )

        return pause

    # ------------------------------------------------------------------
    # 撞上限后的收尾
    # ------------------------------------------------------------------

    def _final_answer_round(
        self,
        *,
        system_prompt: str,
        thread: list[dict[str, Any]],
        total: TokenUsage,
        tools_used: list[str],
    ) -> LoopOutcome:
        """撞上限后再发一次不带工具的调用，逼出一个答复。

        ## 为什么不直接返回「达到上限」

        那样用户什么都拿不到 —— 他问了一句话，等了五轮模型调用的时间，
        最后看到一句「处理轮数过多」。而模型此时手里已经有前几轮查到的数据，
        足够给出一个有用的（尽管可能不完整的）答复。

        ## 为什么必须去掉工具

        带着工具再问一次，模型会继续要求调用 —— 它不知道自己撞了上限。
        去掉工具是唯一能让它「用现有信息作答」的方式。
        """
        if self._is_cancelled():
            return self._cancelled(self._max_rounds, total, tools_used)
        try:
            result = self._agent.call_round(
                system_prompt=system_prompt, messages=thread, allow_tools=False
            )
        except ProviderError as exc:
            total = _add_usage(total, exc.usage or TokenUsage())
            self._record_provider_failure(exc)
            return LoopOutcome(
                stop=ToolLoopStop.FAILED,
                error=self._describe_failure(exc),
                rounds=self._max_rounds,
                usage=total,
                tools_used=tools_used,
            )

        total = _add_usage(total, result.usage)
        self._record_round(
            usage=result.usage, latency_ms=result.latency_ms, round_result=result,
        )
        if self._is_cancelled():
            return self._cancelled(self._max_rounds + 1, total, tools_used)

        return LoopOutcome(
            stop=ToolLoopStop.MAX_ROUNDS,
            text=result.text,
            rounds=self._max_rounds + 1,
            usage=total,
            tools_used=tools_used,
        )

    def _answer_within_budget(
        self,
        *,
        system_prompt: str,
        thread: list[dict[str, Any]],
        total: TokenUsage,
        tools_used: list[str],
        rounds: int,
        note: str,
    ) -> LoopOutcome:
        """撞成本上限后的收尾。

        ## 为什么还要再发一次调用

        与撞轮数上限同一理由：模型手里已经有前几轮查到的数据，直接返回
        「超支了」会让用户白等。

        ## 为什么这一次不算超支

        判据是「上限拦的是继续**调用工具**」——那才是会无限增长的部分。
        收尾这一次不带工具，长度可控，且它是让用户拿到东西的唯一途径。
        拦掉它省下的钱远小于「用户什么都没得到」的代价。

        这个取舍必须写下来，因为它看起来像是绕过了自己刚设的闸门。
        """
        if self._is_cancelled():
            return self._cancelled(rounds, total, tools_used)
        try:
            result = self._agent.call_round(
                system_prompt=system_prompt, messages=thread, allow_tools=False
            )
        except ProviderError as exc:
            total = _add_usage(total, exc.usage or TokenUsage())
            self._record_provider_failure(exc)
            return LoopOutcome(
                stop=ToolLoopStop.FAILED,
                error=self._describe_failure(exc),
                rounds=rounds, usage=total, tools_used=tools_used,
            )

        total = _add_usage(total, result.usage)
        self._record_round(
            usage=result.usage, latency_ms=result.latency_ms, round_result=result,
        )
        if self._is_cancelled():
            return self._cancelled(rounds + 1, total, tools_used)

        return LoopOutcome(
            stop=ToolLoopStop.COST_LIMIT,
            text=result.text,
            error=note,
            rounds=rounds + 1,
            usage=total,
            tools_used=tools_used,
        )

    # ------------------------------------------------------------------
    # 记账与错误
    # ------------------------------------------------------------------

    @staticmethod
    def _cancelled(rounds: int, usage: TokenUsage, tools_used: list[str]) -> LoopOutcome:
        return LoopOutcome(
            stop=ToolLoopStop.CANCELLED, rounds=rounds,
            usage=usage, tools_used=list(tools_used),
        )

    def _record_provider_failure(self, exc: ProviderError) -> None:
        """记录一次失败调用；上游未提供的用量与费用不能被视为已确认的零。"""
        # 归因前缀与 BaseAgent 保持一致，避免同类失败在报表中分成两行。
        # 既有审计数值列不可空，只能兼容写入 0，并在错误详情中说明未知。
        self._record_round(
            usage=exc.usage or TokenUsage(), latency_ms=0,
            status=AgentRunStatus.MODEL_ERROR,
            error_type=f"provider_{exc.error_type.value}",
            error_detail=(f"{exc}；实际用量已记录，失败内容未交付。" if exc.usage is not None else
                f"{exc}；模型未返回本轮用量，本轮用量与费用未知。"
                "审计数值 0 仅为字段占位，不表示未计费。"
            ),
        )

    def _record_round(
        self,
        *,
        usage: TokenUsage,
        latency_ms: int,
        round_result: RoundResult | None = None,
        status: AgentRunStatus = AgentRunStatus.OK,
        error_type: str | None = None,
        error_detail: str | None = None,
    ) -> None:
        """每轮记一条审计（规格 3.6）。

        成功轮次传入真实结果，只保留必要的审计元数据。失败轮次仍需记录，
        并在错误详情中标明无法获得的用量与费用，避免调用次数出现缺口。
        """
        if self._record is None:
            return
        try:
            self._record(
                self._agent.envelope_for(
                    usage=usage, latency_ms=latency_ms, status=status,
                    round_result=round_result,
                    error_type=error_type, error_detail=error_detail,
                )
            )
        except Exception:  # noqa: BLE001
            # 记账失败不该让用户的这次对话失败。但必须留痕 ——
            # 静默吞掉会让成本统计出现无法解释的缺口。
            logger.exception("工具对话轮次的运行审计写入失败")

    @staticmethod
    def _describe_failure(exc: ProviderError) -> str:
        """把 Provider 错误说成用户能行动的一句话（规格 23.1）。

        不直接给 `str(exc)`：上游原文可能回显凭据或 prompt（规格 19.1），
        而脱敏在 `message` 那一层。这里只按分类给固定文案。
        """
        return (
            f"和模型通信时出错（{exc.error_type.value}）。这一轮没有存入历史，"
            "可以再发一次；如果反复出现，请到「模型与设置」里检查配置，"
            "或查看运行日志里的详细原因。"
        )


# ============================================================================
# 消息构造
#
# 形状必须与 OpenAI 的 function-calling 协议一致：litellm 按这个形状翻译成
# 各家协议。写错的表现是上游 400，而那个 400 很容易被误读成「模型不支持工具」。
# ============================================================================


def _assistant_message(result: RoundResult) -> dict[str, Any]:
    """模型这一轮的发言，含它要求的工具调用。

    `content` 用 `result.text or None`：只发工具调用时正文是空串，而部分
    上游对 `content: ""` 与 `content: null` 的处理不同，null 是协议里
    「这一轮没有正文」的正规表示。
    """
    return {
        "role": "assistant",
        **({'reasoning_content': result.reasoning_content} if result.reasoning_content is not None else {}),
        "content": result.text or None,
        "tool_calls": [
            {
                "id": call.call_id,
                "type": "function",
                "function": {
                    "name": call.tool_name,
                    "arguments": call.arguments,
                },
            }
            for call in result.tool_calls
        ],
    }


def _tool_message(call_id: str, result: ToolResult) -> dict[str, Any]:
    """一个工具的执行结果。

    `tool_call_id` 必须与模型给的 `id` 一致 —— 那是它把结果对应回自己哪次
    请求的唯一依据。对错了不会报错，只会让模型读到属于另一次调用的数据，
    然后照着错的数据往下写。
    """
    return {
        "role": "tool",
        "tool_call_id": call_id,
        "content": result.for_model(),
    }


def _add_usage(left: TokenUsage, right: TokenUsage) -> TokenUsage:
    """累加两轮的用量。

    `TokenUsage` 是 frozen dataclass，所以造一个新的而不是原地改。
    """
    return TokenUsage(
        input_tokens=left.input_tokens + right.input_tokens,
        output_tokens=left.output_tokens + right.output_tokens,
        cached_tokens=left.cached_tokens + right.cached_tokens,
    )
