"""隔离验收的全局调用门控，包含主助手、专业任务及失败尝试。"""

from contextlib import contextmanager
from dataclasses import replace
import json
import threading
import time


class LiveBudgetExceeded(RuntimeError):
    pass


def configuration_conflicts(configurations):
    identities, conflicts = {}, []
    for config_id, item in configurations.items():
        identity = (item["provider"]["base_url"].rstrip("/"), item["model"]["wire_model_id"])
        if identity in identities:
            conflicts.append(f"{identities[identity]} 与 {config_id} 的请求地址和模型 ID 相同，计量时无法区分；请为这些职责选用同一个配置 ID。")
        identities[identity] = config_id
    return conflicts


class InvocationMeter:
    def __init__(self, *, budget, configurations, output):
        conflicts = configuration_conflicts(configurations)
        if conflicts:
            raise LiveBudgetExceeded("；".join(conflicts))
        self.budget, self.output = budget, output
        self.started = time.monotonic()
        self.calls = []
        self.lock = threading.RLock()
        self.closed = False
        self.resources_drained = True
        self.attempt = None
        self.configurations = {(item["provider"]["base_url"].rstrip("/"), item["model"]["wire_model_id"]):
                               (key, item["model"]) for key, item in configurations.items()}

    def totals(self):
        with self.lock:
            return {"calls": len(self.calls), "tokens": sum(item.get("tokens") or 0 for item in self.calls),
                    "unknown_token_reservation": sum(item["reserved_tokens"] for item in self.calls if item["status"] != "running" and item.get("tokens") is None),
                    "cost": sum(item.get("cost") or 0 for item in self.calls),
                    "cost_unknown": any(item.get("cost") is None for item in self.calls),
                    "failed_calls": sum(item["status"] == "failed" for item in self.calls),
                    "active_calls": sum(item["status"] == "running" for item in self.calls),
                    "elapsed_seconds": time.monotonic() - self.started}

    def _persist(self):
        temporary = self.output / "live-calls.json.tmp"
        temporary.write_text(json.dumps(self.calls, ensure_ascii=False, indent=2), encoding="utf-8")
        # Windows 上只读报告进程短暂占用目标文件时，原子替换可能遇到共享冲突。
        # 这里只重试本地保存，绝不重发模型；失败时保留临时账本供对账。
        for attempt in range(20):
            try:
                temporary.replace(self.output / "live-calls.json")
                return
            except OSError as exc:
                if isinstance(exc, PermissionError) and attempt < 19:
                    time.sleep(.05)
                    continue
                (self.output / "ledger-write-error.json").write_text(json.dumps({
                    "error_type": type(exc).__name__, "errno": exc.errno,
                    "winerror": getattr(exc, "winerror", None), "stage": "atomic_replace",
                    "call_count": len(self.calls), "local_attempts": attempt + 1,
                    "message": "账本保存失败，临时账本保留；未通过保存步骤的请求不得派发。",
                }, ensure_ascii=False, indent=2), encoding="utf-8")
                raise

    def reserve(self, provider, request):
        with self.lock:
            key = (provider._base_url.rstrip("/"), request.model_name)
            if key not in self.configurations:
                raise LiveBudgetExceeded("请求使用了未在本次验收中指定的模型，已拦截。")
            config_id, price = self.configurations[key]
            totals = self.totals()
            if self.closed or totals["elapsed_seconds"] >= self.budget["max_seconds"] or totals["calls"] >= self.budget["max_calls"]:
                raise LiveBudgetExceeded("本轮验收已关闭或达到总调用/时长预算。")
            # UTF-8 字节数作为保守输入预留，不能把并发中的调用当作零用量。
            input_reservation = len(json.dumps({"system": request.system_prompt, "messages": request.messages,
                "tools": request.tools, "schema": request.response_schema}, ensure_ascii=False).encode()) + 256
            outstanding = sum(item["reserved_tokens"] for item in self.calls if item["status"] == "running")
            available = self.budget["max_total_tokens"] - totals["tokens"] - totals["unknown_token_reservation"] - outstanding - input_reservation
            ceiling = min(self.budget["max_output_tokens"], request.max_output_tokens, available)
            if ceiling < 1:
                raise LiveBudgetExceeded("剩余 Token 预算不足以容纳下一次请求的保守预留。")
            pin, pout = price.get("price_input_per_1m"), price.get("price_output_per_1m")
            reserved_cost = None if pin is None or pout is None else (input_reservation * pin + ceiling * pout) / 1_000_000
            cap = self.budget.get("max_cost")
            if cap is not None:
                pending_cost = sum(item.get("reserved_cost") or 0 for item in self.calls if item["status"] == "running")
                unknown = any(item["status"] != "running" and item.get("cost") is None for item in self.calls)
                if reserved_cost is None or unknown or totals["cost"] + pending_cost + reserved_cost > cap:
                    raise LiveBudgetExceeded("剩余费用不足或存在未知费用，未发出下一次请求。")
            record = {"call_number": len(self.calls) + 1, "attempt": self.attempt, "model_config_id": config_id,
                "wire_model_id": request.model_name, "status": "running", "tokens": None, "input_tokens": None,
                "output_tokens": None, "cost": None, "elapsed_seconds": None,
                "reserved_tokens": input_reservation + ceiling, "reserved_cost": reserved_cost}
            self.calls.append(record)
            self._persist()
            return record, replace(request, max_output_tokens=ceiling), price

    def finish(self, record, *, started, usage, price, error=None):
        from providers.base import ProviderError

        with self.lock:
            record.update(status="failed" if error else "completed", elapsed_seconds=round(time.monotonic() - started, 3))
            if error:
                record["error_type"] = type(error).__name__
                if isinstance(error, ProviderError):
                    record["error_category"] = error.error_type.value
                code = getattr(error, "status_code", None)
                if type(code) is int:
                    record["status_code"] = code
            if usage and usage.input_tokens + usage.output_tokens:
                record.update(input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                              tokens=usage.input_tokens + usage.output_tokens)
                if price.get("price_input_per_1m") is not None and price.get("price_output_per_1m") is not None:
                    record["cost"] = (usage.input_tokens * price["price_input_per_1m"] + usage.output_tokens * price["price_output_per_1m"]) / 1_000_000
            self._persist()

    @contextmanager
    def install(self):
        from providers import registry
        from providers.base import ProviderError
        original = registry.LiteLLMProvider
        meter = self

        class MeasuredProvider(original):
            async def complete(self, request):
                record, bounded, price = meter.reserve(self, request)
                started, usage, failure = time.monotonic(), None, None
                try:
                    result = await super().complete(bounded)
                    usage = result.usage
                    return result
                except Exception as exc:
                    failure = exc
                    # 保留生产错误分类供恢复判断；只替换可能回显凭据的第三方正文。
                    if isinstance(exc, ProviderError):
                        usage = exc.usage
                        raise ProviderError(
                            exc.error_type,
                            f"隔离真实请求失败，类别：{exc.error_type.value}；调用已计入报告。",
                            request_url=exc.request_url,
                            status_code=exc.status_code,
                            usage=usage,
                            finish_reason=exc.finish_reason,
                        ) from None
                    raise RuntimeError(f"隔离真实请求失败，类别：{type(exc).__name__}；调用已计入报告。") from None
                finally:
                    meter.finish(record, started=started, usage=usage, price=price, error=failure)

            async def stream_complete(self, request, usage_sink=None):
                raise LiveBudgetExceeded("助手验收使用结构化非流式调用，意外流式请求已拦截。")
                yield ""  # pragma: no cover

            async def embed(self, texts, *, model_name):
                raise LiveBudgetExceeded("本场景集未授权向量模型请求，资料检索使用已明确可用的原文通路。")

        registry.LiteLLMProvider = MeasuredProvider
        try:
            yield self
        finally:
            with self.lock:
                self.closed = True
            if self.resources_drained:
                registry.LiteLLMProvider = original
