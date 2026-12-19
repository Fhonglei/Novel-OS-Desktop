"""正文写手的纯文本输出与截断续写（v2 模板，2026-10-26）。

全部走真实的 `LiteLLMProvider` + `httpx.MockTransport`：断言的是**线上真正收到的
请求体**（有没有 `response_format`、`max_tokens`、多轮消息内容），不只断言 state。
上游响应是合成的，不发任何真实模型请求。
"""

from __future__ import annotations

import json
import re
from collections import deque
from typing import Any

import httpx
import pytest

from agents.prose_writer import (
    CONTINUE_INSTRUCTION,
    MAX_CONTINUATIONS,
    MIN_CONTINUATION_WORDS,
    ProseWriterAgent,
    _drop_repeated_head,
    _keep_complete_part,
)
from providers.base import CompletionRequest, ProviderError
from providers.litellm_provider import LiteLLMProvider
from tests.test_native_complete_stream import FragmentedStream
from utils.prose_budget import THINKING_TOKEN_RESERVE, prose_token_budget, tokens_for_words


def _han(text: str) -> int:
    return len(re.findall(r"[一-鿿]", text))


def chat_reply(text: str | None, *, finish: str = "stop", out: int = 20,
               reasoning: int | None = None, reasoning_text: str | None = None) -> dict[str, Any]:
    usage: dict[str, Any] = {"prompt_tokens": 10, "completion_tokens": out, "total_tokens": 10 + out}
    if reasoning is not None:
        usage["completion_tokens_details"] = {"reasoning_tokens": reasoning}
    message: dict[str, Any] = {"role": "assistant", "content": text}
    if reasoning_text is not None:
        message["reasoning_content"] = reasoning_text
    return {"id": "c", "object": "chat.completion", "created": 0, "model": "synthetic",
            "choices": [{"index": 0, "message": message, "finish_reason": finish}], "usage": usage}


def openai_sse(text: str, *, finish: str = "stop", out: int = 20, tools: bool = False,
               usage: bool = True) -> bytes:
    def event(delta: dict, reason: str | None = None) -> dict:
        return {"id": "s", "object": "chat.completion.chunk", "created": 1, "model": "synthetic",
                "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}

    rows = [event({"role": "assistant"})]
    if tools:
        rows.append(event({"tool_calls": [{"index": 0, "id": "call-1", "type": "function",
                                           "function": {"name": "read_one", "arguments": '{"标题":'}}]}))
    else:
        rows += [event({"content": text[i:i + 9]}) for i in range(0, len(text), 9)]
    rows.append(event({}, finish))
    if usage:
        rows.append({"id": "s", "object": "chat.completion.chunk", "created": 1, "model": "synthetic",
                     "choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": out,
                                              "total_tokens": 10 + out}})
    return (b"".join(("data: " + json.dumps(r, ensure_ascii=False) + "\r\n\r\n").encode() for r in rows)
            + b"data: [DONE]\r\n\r\n")


def anthropic_sse(text: str, *, stop: str = "end_turn", out: int = 20) -> bytes:
    rows = [{"type": "message_start", "message": {"id": "m", "type": "message", "role": "assistant",
             "model": "synthetic", "content": [], "stop_reason": None, "stop_sequence": None,
             "usage": {"input_tokens": 10, "output_tokens": 0}}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}]
    rows += [{"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text[i:i + 9]}}
             for i in range(0, len(text), 9)]
    rows += [{"type": "content_block_stop", "index": 0},
             {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
              "usage": {"output_tokens": out}},
             {"type": "message_stop"}]
    return b"".join(("event: " + r["type"] + "\r\ndata: " + json.dumps(r, ensure_ascii=False)
                     + "\r\n\r\n").encode() for r in rows)


class Upstream:
    """按顺序回放合成响应，并记下每次请求体。"""

    def __init__(self, replies: list[Any], *, kind: str = "openai_compatible", stream: bool = False) -> None:
        self.replies = deque(replies)
        self.bodies: list[dict] = []
        self.kind = kind
        self.stream = stream

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content))
        reply = self.replies.popleft() if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, bytes):
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  stream=FragmentedStream(reply))
        return httpx.Response(200, json=reply)

    def provider(self) -> LiteLLMProvider:
        return LiteLLMProvider(provider_type=self.kind, base_url="http://127.0.0.1:19999",
                               api_key="synthetic-key", transport=httpx.MockTransport(self.handler),
                               complete_via_stream=self.stream)

    def writer(self, *, version: str | None = None, max_attempts: int = 1, **kwargs: Any) -> ProseWriterAgent:
        agent = ProseWriterAgent(provider=self.provider(), model_id=f"{self.kind}/synthetic",
                                 max_attempts=max_attempts, **kwargs)
        if version is not None:
            agent.prompt_version = version
        return agent


def write(agent: ProseWriterAgent, target: int | None = None, tolerance: float | None = None):
    return agent.write_prose(
        context_packet="合成背景", chapter_blueprint={"scene_list": [{"summary": "离港"}]},
        pacing_plan={}, foreshadow_plan={}, character_constraints=[], worldbuilding_constraints=[],
        chapter_target_words=target, chapter_word_tolerance=tolerance,
    )


def user_text(body: dict) -> str:
    return " ".join(str(m.get("content", "")) for m in body["messages"] if m["role"] == "user")


INDENTED = "　　火把是子时前点起来的。\n\n　　李明数了三遍城下的火把。"


class TestPlainTextOutput:
    def test_v2_request_has_no_schema_and_v1_keeps_json(self) -> None:
        plain = Upstream([chat_reply(INDENTED)])
        assert write(plain.writer()).output is not None
        body = plain.bodies[0]
        assert "response_format" not in body
        assert "只输出正文本身" in user_text(body)
        assert '"word_count"' not in user_text(body), "v2 不应再把 Schema 渲染进提示"

        pinned = Upstream([chat_reply(json.dumps({"content": INDENTED, "word_count": 0}, ensure_ascii=False))])
        result = write(pinned.writer(version="v1"))
        assert result.output is not None and result.output.content == INDENTED
        assert pinned.bodies[0]["response_format"]["type"] == "json_schema"
        assert result.prompt_version == "v1"

    @pytest.mark.parametrize("reply", [
        INDENTED,
        "\n\n" + INDENTED + "\n",
        "```\n" + INDENTED + "\n```",
        "```text\n" + INDENTED + "\n```\n以上是本章正文。",
        json.dumps({"content": INDENTED}, ensure_ascii=False),
    ], ids=["plain", "blank-lines", "fence", "fence-with-note", "json-wrapped"])
    def test_shell_removed_and_first_line_indent_kept(self, reply: str) -> None:
        result = write(Upstream([chat_reply(reply)]).writer())
        assert result.output is not None, result.error_detail
        assert result.output.content == INDENTED
        assert result.output.content.startswith("　　"), "全角缩进不得被 strip 掉"
        assert (result.output.word_count, result.output.paragraph_count) == (_han(INDENTED), 2)

    @pytest.mark.parametrize("reply", ['{"', '{"word_count": 3}', '{"content": ""}'])
    def test_json_instead_of_prose_is_rejected(self, reply: str) -> None:
        result = write(Upstream([chat_reply(reply)]).writer())
        assert result.output is None
        assert result.error_type == "output_format_error"

    def test_retry_reminder_does_not_ask_for_json(self) -> None:
        upstream = Upstream([chat_reply("```\n```")])
        result = write(upstream.writer(max_attempts=3))
        assert result.output is None and len(upstream.bodies) == 3
        last = user_text(upstream.bodies[-1])
        assert "【重要提醒】" in last
        assert "JSON Schema" not in last.split("【重要提醒】", 1)[1]
        assert "只输出正文本身" in last.split("【重要提醒】", 1)[1]
        # 三次失败的用量都进了最终信封：每次解析前都先记了账。
        assert (result.tokens_in, result.tokens_out) == (30, 60)

    def test_v1_retry_reminder_still_names_the_schema(self) -> None:
        upstream = Upstream([chat_reply("不是 JSON 的一句话。")])
        write(upstream.writer(version="v1", max_attempts=3))
        assert "严格遵守上述 JSON Schema" in user_text(upstream.bodies[-1])

    def test_charged_before_parsing_so_cost_gate_sees_failed_attempts(self) -> None:
        """格式失败的那次也计费：成本闸门因此拦下第二次尝试。"""
        upstream = Upstream([chat_reply('{"word_count": 3}', out=100)])
        result = write(upstream.writer(max_attempts=3, max_cost=0.00005,
                                       price_input_per_1m=1.0, price_output_per_1m=1.0))
        assert len(upstream.bodies) == 1
        assert result.error_type == "cost_limit_exceeded"
        assert (result.tokens_in, result.tokens_out) == (10, 100)


class TestEmptyAndThinking:
    def test_empty_body_keeps_usage_and_reports_thinking_split(self) -> None:
        upstream = Upstream([chat_reply(None, finish="length", out=8192, reasoning=8000,
                                        reasoning_text="思考" * 50)])
        result = write(upstream.writer(max_attempts=3))
        assert result.output is None
        assert len(upstream.bodies) == 1, "思考吃满额度时换提示也没用，不重试"
        assert (result.tokens_in, result.tokens_out) == (10, 8192), "空正文那次调用照样计费"
        assert "思考占 8000、正文占 192" in result.error_detail
        assert "额外请求参数" in result.error_detail

    def test_no_thinking_figures_are_invented(self) -> None:
        result = write(Upstream([chat_reply(None, finish="length", out=8192)]).writer())
        assert "思考占" not in result.error_detail


#: 填充用的汉字循环。长度 13 与切块大小 9 互质，相邻流式块不会完全相同——
#: litellm 对「连续重复同一块」有自己的保护，会把合成流判成模型复读而中断。
_FILLER = "海潮礁灯图船港帆风雨岸桨绳"


def para(tag: str, han: int) -> str:
    """一段恰好 `han` 个汉字、以句号结尾、带全角缩进的正文。tag 让每段开头互不相同。"""
    count = han - _han(tag)
    return "　　" + tag + (_FILLER * (count // len(_FILLER) + 1))[:count] + "。"


def content_text(message: dict) -> str:
    """两种协议的消息内容：OpenAI 是字符串，Anthropic 可能是文本块数组。"""
    content = message.get("content")
    if isinstance(content, list):
        return "".join(block.get("text", "") for block in content if isinstance(block, dict))
    return content or ""


P1, P2, P3 = para("北港潮落", 1000), para("船长认字", 800), para("灯下压图", 1000)
CUT = "　　半截的段落写到这里"

MODES = {
    "openai-plain": ("openai_compatible", False, lambda text, end, out: chat_reply(
        text, finish="length" if end == "cut" else "stop", out=out)),
    "openai-stream": ("openai_compatible", True, lambda text, end, out: openai_sse(
        text, finish="length" if end == "cut" else "stop", out=out)),
    "anthropic-stream": ("anthropic", True, lambda text, end, out: anthropic_sse(
        text, stop="max_tokens" if end == "cut" else "end_turn", out=out)),
}


def upstream_for(mode: str, replies: list[tuple[str, str, int]]) -> Upstream:
    kind, stream, build = MODES[mode]
    return Upstream([build(text, end, out) for text, end, out in replies], kind=kind, stream=stream)


class TestTruncationContinuation:
    @pytest.mark.parametrize("mode", list(MODES))
    def test_continues_from_breakpoint_and_stitches(self, mode: str) -> None:
        first = P1 + "\n\n" + P2 + "\n\n" + CUT
        # 续写开头把上一段的末尾 20 字又抄了一遍，拼接时要去掉。
        second = P2[-20:] + "\n\n" + P3
        upstream = upstream_for(mode, [(first, "cut", 3000), (second, "stop", 1500)])
        result = write(upstream.writer(max_attempts=3), 3000, 0.2)

        assert result.output is not None, result.error_detail
        kept = P1 + "\n\n" + P2
        assert result.output.content == kept + "\n\n" + P3
        assert "半截" not in result.output.content, "不完整的末段必须丢掉"
        assert result.output.word_count == 2800 and result.output.paragraph_count == 3
        assert result.retry_count == 0

        # 线上请求体：两次都不带 Schema；第二次是多轮续写，额度按剩余所需计算。
        assert len(upstream.bodies) == 2
        assert all("response_format" not in body for body in upstream.bodies)
        assert upstream.bodies[0]["max_tokens"] == prose_token_budget(3000, 0.2).preferred_tokens
        assert upstream.bodies[1]["max_tokens"] == tokens_for_words(3600 - 1800) + THINKING_TOKEN_RESERVE
        tail = [(m["role"], content_text(m)) for m in upstream.bodies[1]["messages"]][-2:]
        assert tail == [("assistant", kept), ("user", CONTINUE_INSTRUCTION)]
        assert "只输出正文本身" in content_text(upstream.bodies[1]["messages"][0])

        # 每次调用都计费：信封里是两次的合计。
        assert (result.tokens_in, result.tokens_out) == (20, 4500)

    def test_continuation_budget_has_a_floor_for_the_ending(self) -> None:
        first = para("北港潮落", 3500) + "\n\n" + CUT
        upstream = upstream_for("openai-plain", [(first, "cut", 5000), (para("收束", 50), "stop", 80)])
        write(upstream.writer(), 3000, 0.2)
        assert upstream.bodies[1]["max_tokens"] == (
            tokens_for_words(MIN_CONTINUATION_WORDS) + THINKING_TOKEN_RESERVE)

    def test_single_paragraph_is_cut_at_last_sentence_end(self) -> None:
        first = "　　他推开门。风灌进来，「灯晃了一下。」他没有回头，只是"
        upstream = upstream_for("openai-plain", [(first, "cut", 30), ("　　说了一句：走吧。", "stop", 10)])
        result = write(upstream.writer())
        assert result.output is not None, result.error_detail
        assert content_text(upstream.bodies[1]["messages"][-2]) == "　　他推开门。风灌进来，「灯晃了一下。」"

    def test_cut_before_first_sentence_fails_without_retry(self) -> None:
        upstream = upstream_for("openai-plain", [("　　他推开", "cut", 8192)])
        result = write(upstream.writer(max_attempts=3))
        assert result.output is None and len(upstream.bodies) == 1
        assert "第一个完整句子之前" in result.error_detail

    def test_exhausted_continuations_fail_without_retry_and_keep_usage(self) -> None:
        replies = [(para(f"第{i}段落", 300) + "\n\n" + CUT, "cut", 500) for i in "一二三四五"]
        upstream = upstream_for("openai-plain", replies)
        result = write(upstream.writer(max_attempts=3))
        assert len(upstream.bodies) == 1 + MAX_CONTINUATIONS
        assert result.output is None
        assert result.retry_count == 0, "续写用尽是明确失败，不再整章重来"
        assert f"续写 {MAX_CONTINUATIONS} 次后仍被输出上限截断" in result.error_detail
        assert (result.tokens_in, result.tokens_out) == (30, 1500)

    def test_each_continuation_is_charged_against_max_cost(self) -> None:
        """每次 30 token 按每百万 1 元计 0.00003：第一次后未超限，第二次后超限，停止续写。"""
        replies = [(para(f"第{i}段落", 300) + "\n\n" + CUT, "cut", 20) for i in "一二三四"]
        upstream = upstream_for("openai-plain", replies)
        result = write(upstream.writer(max_attempts=3, max_cost=0.00004,
                                       price_input_per_1m=1.0, price_output_per_1m=1.0))
        assert len(upstream.bodies) == 2
        assert result.error_type == "cost_limit_exceeded"
        assert (result.tokens_in, result.tokens_out) == (20, 40), "用量只记一次，不因异常重复记账"

    def test_stitched_chapter_is_range_checked_and_not_retried(self) -> None:
        first = P1 + "\n\n" + CUT
        upstream = upstream_for("openai-plain", [(first, "cut", 1500), (para("灯下压图", 200), "stop", 300)])
        result = write(upstream.writer(max_attempts=3), 3000, 0.2)
        assert result.output is None
        assert "正文实测1200个汉字" in result.error_detail
        assert len(upstream.bodies) == 2, "续写过的整章不再从头重写"


@pytest.mark.asyncio
async def test_non_stream_truncated_tool_call_is_not_delivered() -> None:
    reply = chat_reply(None, finish="length", out=100)
    reply["choices"][0]["message"]["tool_calls"] = [{"id": "call-1", "type": "function",
        "function": {"name": "read_one", "arguments": '{"标题": "北'}}]
    upstream = Upstream([reply])
    with pytest.raises(ProviderError) as raised:
        await upstream.provider().complete(CompletionRequest(
            model_name="synthetic", system_prompt=None,
            messages=[{"role": "user", "content": "合成"}], max_output_tokens=100))
    assert raised.value.finish_reason == "length"
    assert raised.value.usage.output_tokens == 100


class TestProviderPartialText:
    async def _complete(self, data: bytes) -> ProviderError:
        upstream = Upstream([data], stream=True)
        with pytest.raises(ProviderError) as raised:
            await upstream.provider().complete(CompletionRequest(
                model_name="synthetic", system_prompt=None,
                messages=[{"role": "user", "content": "合成"}], max_output_tokens=100))
        return raised.value

    @pytest.mark.asyncio
    async def test_truncated_text_stream_carries_partial_text_and_usage(self) -> None:
        error = await self._complete(openai_sse("已经写出的正文。", finish="length", out=19))
        assert error.finish_reason == "length"
        assert error.partial_text == "已经写出的正文。"
        assert error.usage.output_tokens == 19

    @pytest.mark.asyncio
    async def test_truncated_tool_call_is_still_rejected_without_partial_text(self) -> None:
        error = await self._complete(openai_sse("", finish="length", tools=True))
        assert error.finish_reason == "length"
        assert error.partial_text is None

    @pytest.mark.asyncio
    async def test_unverified_usage_gets_no_partial_text(self) -> None:
        error = await self._complete(openai_sse("已经写出的正文。", finish="length", usage=False))
        assert error.partial_text is None


def test_stub_markers_match_the_v2_template_and_continue_instruction() -> None:
    """两个桩靠一句原文认出写手 v2（它们不 import 后端，只能照抄）。

    改了 v2 的措辞却没改桩，e2e 会把写手请求答成蓝图，报错指向「正文不是正文」，
    方向完全错。所以在这里钉住：措辞一改，这条先红，且直接说清要改哪两处。
    """
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    template = (root / "backend/prompts/prose_writer/v2.md").read_text(encoding="utf-8")
    for name in ("stub_upstream", "workspace_assistant_deterministic"):
        path = root / "scripts/e2e" / f"{name}.py"
        source = path.read_text(encoding="utf-8")
        marker = re.search(r'^PLAIN_PROSE_MARKER = "(.+)"$', source, re.MULTILINE)
        assert marker, f"{path.name} 找不到 PLAIN_PROSE_MARKER"
        text = marker.group(1)
        assert text in template, f"{path.name} 的标记「{text}」已不在 v2.md 里：改模板时同步改桩"
        assert text in CONTINUE_INSTRUCTION, f"续写指令里也要有「{text}」，否则桩认不出续写请求"
    assert importlib.util.find_spec("agents.prose_writer") is not None


class TestHelpers:
    @pytest.mark.parametrize("raw,kept", [
        ("甲。\n\n乙写到一半", "甲。"),
        ("甲。\n\n乙写完了。\n", "甲。\n\n乙写完了。"),
        ("「走。」他说，「快", "「走。」"),
        ("他说完了。」然后", "他说完了。」"),
        ("没有句末标点", ""),
    ])
    def test_keep_complete_part(self, raw: str, kept: str) -> None:
        assert _keep_complete_part(raw) == kept

    def test_repeated_head_dropped_including_reindented_copy(self) -> None:
        previous = "　　林舟把海图压在灯下，潮水正在退。"
        assert _drop_repeated_head(previous, "\n林舟把海图压在灯下，潮水正在退。\n\n　　新段。") == "　　新段。"
        assert _drop_repeated_head(previous, "　　新段落开头。") == "　　新段落开头。"
