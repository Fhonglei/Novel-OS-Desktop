"""真实 SSE 字节经过 LiteLLM 汇总后，工具、结束证据和用量必须完整。"""

import json
from types import SimpleNamespace

import httpx
import pytest

from providers.base import CompletionRequest, ProviderError, ProviderErrorType
from providers.litellm_provider import LiteLLMProvider


def events(*, tools=True, finished=True, usage=True):
    result = [{"type": "message_start", "message": {"id": "msg_synthetic", "type": "message",
        "role": "assistant", "model": "synthetic", "content": [], "stop_reason": None,
        "stop_sequence": None, "usage": {"input_tokens": 0, "output_tokens": 0} if usage else {}}}]
    for index in range(2 if tools else 1):
        block = {"type": "tool_use", "id": f"call_{index}", "name": f"read_{index}", "input": {}} if tools else {"type": "text", "text": ""}
        result.append({"type": "content_block_start", "index": index, "content_block": block})
        for part in ('{"标题":', '"北港"}'):
            delta = {"type": "input_json_delta", "partial_json": part} if tools else {"type": "text_delta", "text": part}
            result.append({"type": "content_block_delta", "index": index, "delta": delta})
        result.append({"type": "content_block_stop", "index": index})
    if finished:
        result.extend([{"type": "message_delta", "delta": {"stop_reason": "tool_use" if tools else "end_turn", "stop_sequence": None},
            "usage": {"input_tokens": 23, "output_tokens": 12} if usage else {}}, {"type": "message_stop"}])
    return result


class FragmentedStream(httpx.AsyncByteStream):
    def __init__(self, data):
        self.data, self.closed = data, False

    async def __aiter__(self):
        # 切在任意 UTF-8 字节和 SSE 行中间，不能靠一个 HTTP chunk 等于一个事件。
        for start in range(0, len(self.data), 17):
            yield self.data[start:start + 17]

    async def aclose(self):
        self.closed = True


def transport_for(records, sink):
    data = b"".join(("event: " + event["type"] + "\r\ndata: " + json.dumps(event, ensure_ascii=False) + "\r\n\r\n").encode() for event in records)

    def handler(request):
        sink.append(json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=FragmentedStream(data))

    return httpx.MockTransport(handler)


def provider(records, sink):
    return LiteLLMProvider(provider_type="anthropic", base_url="http://127.0.0.1:19999", api_key="synthetic-key",
        transport=transport_for(records, sink), complete_via_stream=True)


def request(**changes):
    return CompletionRequest(model_name="synthetic", system_prompt=None,
        messages=[{"role": "user", "content": "测试"}], max_output_tokens=100, **changes)


@pytest.mark.asyncio
async def test_buffered_native_completion_preserves_all_tool_calls_and_final_input_usage():
    sink = []
    result = await provider(events(), sink).complete(request())
    assert len(sink) == 1 and sink[0]["stream"] is True
    assert [(c.call_id, c.tool_name, json.loads(c.arguments)) for c in result.tool_calls] == [
        ("call_0", "read_0", {"标题": "北港"}), ("call_1", "read_1", {"标题": "北港"})]
    assert result.usage.input_tokens == 23 and result.usage.output_tokens == 12


@pytest.mark.asyncio
async def test_buffered_native_completion_preserves_structured_text():
    sink = []
    result = await provider(events(tools=False), sink).complete(request(response_schema={
        "type": "object", "properties": {"标题": {"type": "string"}}, "required": ["标题"]}))
    assert json.loads(result.text) == {"标题": "北港"}
    assert result.usage.input_tokens == 23


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["no_finish", "no_usage", "unfinished_block", "error_event"])
async def test_native_completion_never_returns_partial_tools_or_estimated_usage(change):
    rows = events(finished=change != "no_finish", usage=change != "no_usage")
    if change == "unfinished_block":
        rows = [e for e in rows if e["type"] != "content_block_stop"]
    if change == "error_event":
        rows.insert(-2, {"type": "error", "error": {"type": "api_error", "message": "合成中断"}})
    with pytest.raises(ProviderError):
        await provider(rows, []).complete(request())


@pytest.mark.asyncio
@pytest.mark.parametrize("tools", [True, False])
@pytest.mark.parametrize("stop,finish", [("max_tokens", "length"), ("refusal", "content_filter"),
                                         ("pause_turn", "pause_turn")])
async def test_native_stream_not_ending_normally_is_never_delivered(tools, stop, finish):
    """`max_tokens` 截断的工具调用不得交付执行；正文截断带上已生成部分供写手续写。

    此前这条路不看 stop_reason，截断照常返回——两个半截工具调用会被执行助手执行。
    """
    rows = events(tools=tools)
    rows[-2]["delta"]["stop_reason"] = stop
    with pytest.raises(ProviderError) as caught:
        await provider(rows, []).complete(request())
    error = caught.value
    assert error.finish_reason == finish
    assert (error.usage.input_tokens, error.usage.output_tokens) == (23, 12), "截断的那次也已计费"
    if tools or finish != "length":
        assert error.partial_text is None
    else:
        assert error.partial_text == '{"标题":"北港"}'


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["end_turn", "stop_sequence"])
async def test_native_stream_normal_stops_are_delivered(stop):
    rows = events(tools=False)
    rows[-2]["delta"]["stop_reason"] = stop
    result = await provider(rows, []).complete(request())
    assert result.text == '{"标题":"北港"}'


@pytest.mark.asyncio
async def test_native_stream_failure_preserves_http_category_and_never_retries():
    calls = []

    def fail(req):
        calls.append(req)
        return httpx.Response(503, json={"error": {"type": "api_error", "message": "synthetic-key unavailable"}})

    value = LiteLLMProvider(provider_type="anthropic", base_url="http://127.0.0.1:19999", api_key="synthetic-key",
        transport=httpx.MockTransport(fail), complete_via_stream=True)
    with pytest.raises(ProviderError) as caught:
        await value.complete(request())
    assert len(calls) == 1
    assert caught.value.error_type == ProviderErrorType.UPSTREAM_UNAVAILABLE
    assert caught.value.status_code == 503


@pytest.mark.asyncio
async def test_stream_usage_counts_cached_input_and_keeps_initial_fields():
    rows = events()
    rows[0]["message"]["usage"] = {"input_tokens": 23, "output_tokens": 0,
        "cache_read_input_tokens": 7, "cache_creation_input_tokens": 4}
    rows[-2]["usage"] = {"output_tokens": 12}
    result = await provider(rows, []).complete(request())
    assert result.usage.input_tokens == 34 and result.usage.cached_tokens == 7
    assert result.usage.output_tokens == 12


@pytest.mark.parametrize("kind,declared,expected", [("anthropic", True, True), ("anthropic", False, False), ("openai_compatible", True, False)])
def test_registry_only_enables_native_aggregation_when_streaming_is_declared(kind, declared, expected):
    from providers.registry import build_provider
    from schemas.model_config import ProviderType
    resolved = SimpleNamespace(provider_type=ProviderType(kind), model_config_id="chosen", api_key_ref=None,
        base_url="http://127.0.0.1:19999", extra_body=None, supports_streaming=declared)
    value = build_provider(resolved, None)
    assert value.inner._complete_via_stream is expected
