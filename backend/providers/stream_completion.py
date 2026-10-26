"""只观察原生流的结束与用量证据，正文和工具参数仍由 LiteLLM 解析。"""

import json

import httpx

from providers.base import ProviderError, ProviderErrorType, TokenUsage


class AnthropicStreamEvidence:
    def __init__(self):
        self.buffer = b""
        self.data = []
        self.frame_bytes = 0
        self.blocks = set()
        self.started = False
        self.finished = False
        self.invalid = False
        self.usage = {}

    def feed(self, chunk):
        self.buffer += chunk
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            line = line.rstrip(b"\r")
            if not line:
                self._event()
                self.data, self.frame_bytes = [], 0
            elif line.startswith(b"data:"):
                self.data.append(line[5:].lstrip(b" "))
                self.frame_bytes += len(line)
        if len(self.buffer) + self.frame_bytes > 1024 * 1024:
            raise ProviderError(ProviderErrorType.INVALID_RESPONSE, "上游流式事件过大，已停止读取。")

    def _event(self):
        if not self.data:
            return
        try:
            event = json.loads(b"\n".join(self.data))
        except (ValueError, UnicodeDecodeError):
            self.invalid = True
            return
        if not isinstance(event, dict):
            self.invalid = True
            return
        kind = event.get("type")
        usage = None
        if kind == "message_start":
            self.started = True
            usage = event.get("message", {}).get("usage")
        elif kind == "content_block_start":
            self.blocks.add(event.get("index"))
        elif kind == "content_block_stop":
            self.blocks.discard(event.get("index"))
        elif kind == "message_delta":
            # SDK 在 stop_reason 后可能不再读取 message_stop；这条原生终止证据必须实际到达。
            self.finished = bool(event.get("delta", {}).get("stop_reason"))
            usage = event.get("usage")
        elif kind == "error":
            self.invalid = True
        if isinstance(usage, dict):
            # 部分中转在最后的 message_delta 才报告 input_tokens，不能只取开头的零值。
            self.usage.update({k: v for k, v in usage.items() if k in {
                "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"}})

    def verified_usage(self, url):
        if not self.started or not self.finished or self.blocks or self.invalid:
            raise ProviderError(ProviderErrorType.INVALID_RESPONSE,
                "上游流式响应未完整结束，本次正文和工具调用未交付执行。", request_url=url)
        values = [self.usage.get(k) for k in ("input_tokens", "output_tokens")]
        cache = [self.usage.get(k, 0) for k in ("cache_read_input_tokens", "cache_creation_input_tokens")]
        if any(type(v) is not int or v < 0 for v in values + cache):
            raise ProviderError(ProviderErrorType.INVALID_RESPONSE,
                "上游流式响应缺少有效用量，未将估算值记为实际消耗。", request_url=url)
        return TokenUsage(input_tokens=values[0] + sum(cache), output_tokens=values[1], cached_tokens=cache[0])


class OpenAIStreamEvidence(AnthropicStreamEvidence):
    """只接受完整单候选 SSE，实际用量必须来自服务端终止事件。"""

    def __init__(self):
        super().__init__()
        self.done = False
        self.finish_reason = None

    def _event(self):
        if not self.data:
            return
        raw = b'\n'.join(self.data)
        if raw == b'[DONE]':
            self.done = True
            return
        if self.done:
            self.invalid = True
            return
        try:
            event = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            self.invalid = True
            return
        if not isinstance(event, dict) or event.get('error'):
            self.invalid = True
            return
        for choice in event.get('choices') or []:
            if not isinstance(choice, dict) or choice.get('index', 0) != 0:
                self.invalid = True
                continue
            self.started = True
            reason = choice.get('finish_reason')
            if reason:
                if self.finish_reason is not None:
                    self.invalid = True
                self.finish_reason = reason
        usage = event.get('usage')
        if isinstance(usage, dict):
            self.usage = usage

    def verified_usage(self, url):
        if (not self.started or not self.done or self.invalid or self.buffer.strip() or self.data
                or self.finish_reason not in {'stop', 'tool_calls', 'function_call'}):
            measured = None
            if self.started and self.done and not self.invalid and not self.buffer.strip() and not self.data:
                try:
                    measured = self.reported_usage(url)
                except ProviderError:
                    pass
            raise ProviderError(ProviderErrorType.INVALID_RESPONSE,
                '上游流未正常结束或输出达到长度上限，完整回复与工具调用未交付执行。',
                request_url=url, usage=measured, finish_reason=self.finish_reason)
        return self.reported_usage(url)

    def reported_usage(self, url):
        """校验独立的用量证据；截断正文仍须计入实际消耗。"""
        pin, pout, total = (self.usage.get(k) for k in ('prompt_tokens', 'completion_tokens', 'total_tokens'))
        if (any(type(v) is not int or v < 0 for v in (pin, pout, total))
                or pin + pout != total or total == 0):
            raise ProviderError(ProviderErrorType.INVALID_RESPONSE,
                '上游流缺少可核实的实际用量，未采用 SDK 的估算值。', request_url=url)
        cached = (self.usage.get('prompt_tokens_details') or {}).get('cached_tokens', 0)
        if type(cached) is not int or not 0 <= cached <= pin:
            raise ProviderError(ProviderErrorType.INVALID_RESPONSE, '上游缓存用量无效。', request_url=url)
        return TokenUsage(input_tokens=pin, output_tokens=pout, cached_tokens=cached)


class ObservedStream(httpx.AsyncByteStream):
    def __init__(self, inner, evidence):
        self.inner, self.evidence = inner, evidence

    async def __aiter__(self):
        async for chunk in self.inner:
            self.evidence.feed(chunk)
            yield chunk

    async def aclose(self):
        await self.inner.aclose()
