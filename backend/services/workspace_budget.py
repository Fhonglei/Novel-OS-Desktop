"""父子任务共用预算；每次实际请求先登记，失败和进程退出也不抹掉用量。"""

import json
import time
from dataclasses import replace
from uuid import uuid4

from providers.base import ModelProvider, CompletionRequest, TokenUsage, ProviderError
from providers.retrying import RetryingProvider
from services.job_execution import JobPauseRequested


def task_usage(db, task_id, own):
    row = db.query_one("""SELECT COUNT(*) AS calls,
        COALESCE(SUM(CASE WHEN state='succeeded' THEN tokens ELSE 0 END),0) AS tokens,
        COALESCE(SUM(CASE WHEN state!='succeeded' THEN tokens ELSE 0 END),0) AS reserved_tokens,
        COALESCE(SUM(cost),0) AS cost, COALESCE(SUM(active_seconds),0) AS seconds,
        COALESCE(SUM(CASE WHEN state!='succeeded' THEN 1 ELSE 0 END),0) AS unknown_calls,
        COALESCE(MAX(cost_unknown OR state!='succeeded'),0) AS cost_unknown
        FROM workspace_assistant_child_calls WHERE task_id=?""", (task_id,))
    return {**own, "calls": own.get("calls", 0) + row["calls"],
        "tokens": own.get("tokens", 0) + row["tokens"], "cost": own.get("cost", 0) + row["cost"],
        "unknown_token_reservation": own.get("unknown_token_reservation", 0) + row["reserved_tokens"],
        "active_seconds": own.get("active_seconds", 0) + row["seconds"],
        "unknown_calls": own.get("unknown_calls", 0) + row["unknown_calls"],
        "cost_unknown": bool(own.get("cost_unknown") or row["cost_unknown"]), "child_calls": row["calls"]}


def check_budget(usage, budget, *, elapsed=0, cost_limit=None):
    if (usage.get("calls", 0) >= budget["max_calls"] or usage.get("tokens", 0) + usage.get("unknown_token_reservation", 0) >= budget["max_total_tokens"]
            or usage.get("active_seconds", 0) + elapsed >= budget["max_seconds"]):
        raise JobPauseRequested("达到父子任务累计预算，已保存进度；继续不会重置预算。")
    limit = budget.get("max_cost") if budget.get("max_cost") is not None else cost_limit
    if limit is not None and (usage.get("cost", 0) >= limit or usage.get("cost_unknown")):
        raise JobPauseRequested("达到累计费用上限或存在未知费用，已保存进度，请核对用量。")


def bound_request(request, usage, budget, *, price_in=None, price_out=None, cost_limit=None):
    """主助手和专业调用共用请求预留口径，缺失用量时保留整个预留。"""
    input_reserve = len(json.dumps({"system": request.system_prompt, "messages": request.messages,
        "tools": request.tools, "schema": request.response_schema}, ensure_ascii=False).encode("utf-8")) + 64
    remaining = budget["max_total_tokens"] - usage.get("tokens", 0) - usage.get("unknown_token_reservation", 0) - input_reserve
    ceiling = min(request.max_output_tokens, budget["max_output_tokens"], remaining)
    if ceiling < 1:
        raise JobPauseRequested("剩余 Token 预算不足以容纳本次输入，已保存进度。")
    limit = budget.get("max_cost") if budget.get("max_cost") is not None else cost_limit
    if limit is not None:
        if price_in is None or price_out is None:
            raise JobPauseRequested("当前模型未配置价格，无法执行费用预算，请补齐价格后继续。")
        balance = limit - usage.get("cost", 0) - input_reserve * price_in / 1000000
        if price_out:
            ceiling = min(ceiling, int(balance * 1000000 / price_out))
        if balance < 0 or ceiling < 1:
            raise JobPauseRequested("剩余费用不足以容纳本次请求的保守预留，已保存进度。")
    return input_reserve + ceiling, replace(request, max_output_tokens=ceiling)


class WorkspaceBudgetProvider(ModelProvider):
    def __init__(self, delegate, *, db, dependency, model):
        self._delegate, self._db, self._dependency, self._model = delegate, db, dict(dependency), model
        self.provider_type = delegate.provider_type
        if isinstance(delegate, RetryingProvider):
            delegate.limit_attempts(1)

    def _reserve(self, request):
        with self._db.transaction():
            row = self._db.query_one("""SELECT t.*,j.status FROM workspace_assistant_tasks t
                JOIN jobs j ON j.job_id=t.job_id WHERE t.job_id=?""", (self._dependency["task_id"],))
            if not row or row["status"] in {"completed", "cancelled", "failed"}:
                raise JobPauseRequested("原助手任务已结束，子任务不会发出新的模型请求。")
            saved_dependency = self._db.query_one("SELECT task_revision FROM workspace_assistant_dependencies WHERE task_id=? AND child_job_id=?", (row["job_id"], self._dependency["child_job_id"]))
            dependency_revision = saved_dependency["task_revision"] if saved_dependency else self._dependency["task_revision"]
            if row["revision"] != dependency_revision:
                raise JobPauseRequested("作者已追加要求，子任务在调用边界暂停，请核对新要求后继续。")
            if self._dependency.get("lease") and row["lease_token"] != self._dependency["lease"]:
                raise JobPauseRequested("助手执行占用已失效，本次调用尚未发出。")
            budget = json.loads(row["budget_json"])
            usage = task_usage(self._db, row["job_id"], json.loads(row["usage_json"]))
            check_budget(usage, budget)
            reserved, bounded = bound_request(request, usage, budget,
                price_in=getattr(self._model, "price_input_per_1m", None), price_out=getattr(self._model, "price_output_per_1m", None))
            call_id = uuid4().hex
            self._db.execute("""INSERT INTO workspace_assistant_child_calls(call_id,task_id,child_job_id,state,tokens,cost_unknown)
                VALUES(?,?,?,'running',?,1)""", (call_id, row["job_id"], self._dependency["child_job_id"], reserved))
            return call_id, bounded

    def _finish(self, call_id, usage, started):
        known = usage is not None and usage.input_tokens + usage.output_tokens > 0
        tokens = usage.input_tokens + usage.output_tokens if known else self._db.query_scalar(
            "SELECT tokens FROM workspace_assistant_child_calls WHERE call_id=?", (call_id,))
        price_in, price_out = getattr(self._model, "price_input_per_1m", None), getattr(self._model, "price_output_per_1m", None)
        cost_unknown = not known or price_in is None or price_out is None
        cost = ((usage.input_tokens * (price_in or 0) + usage.output_tokens * (price_out or 0)) / 1000000) if known else 0
        self._db.execute("""UPDATE workspace_assistant_child_calls SET state=?,tokens=?,cost=?,cost_unknown=?,active_seconds=?
            WHERE call_id=?""", ("succeeded" if known else "unknown", tokens, cost, int(cost_unknown), time.monotonic() - started, call_id))

    async def complete(self, request):
        call_id, bounded = self._reserve(request)
        started, usage = time.monotonic(), None
        try:
            response = await self._delegate.complete(bounded)
            usage = response.usage
            return response
        except ProviderError as exc:
            usage = exc.usage
            raise
        finally:
            self._finish(call_id, usage, started)

    async def stream_complete(self, request, usage_sink=None):
        call_id, bounded = self._reserve(request)
        started, received = time.monotonic(), []
        def charge(usage):
            received.append(usage)
            if usage_sink:
                usage_sink(usage)
        try:
            async for chunk in self._delegate.stream_complete(bounded, charge):
                yield chunk
        finally:
            self._finish(call_id, received[-1] if received else None, started)

    async def test_connection(self):
        raise JobPauseRequested("专业子任务不能通过连接测试绕过累计调用预算。")

    async def test_connection_with_model(self, model_name, *, max_output_tokens=16):
        request = CompletionRequest(model_name=model_name, system_prompt=None,
            messages=[{"role": "user", "content": "ping"}], max_output_tokens=max_output_tokens)
        call_id, bounded = self._reserve(request)
        started, usage = time.monotonic(), None
        try:
            result = await self._delegate.test_connection_with_model(model_name, max_output_tokens=bounded.max_output_tokens)
            if isinstance(result.get("input_tokens"), int) and isinstance(result.get("output_tokens"), int):
                usage = TokenUsage(input_tokens=result["input_tokens"], output_tokens=result["output_tokens"])
            return result
        finally:
            self._finish(call_id, usage, started)

    async def test_embedding_with_model(self, model_name):
        request = CompletionRequest(model_name=model_name, system_prompt=None,
            messages=[{"role": "user", "content": "ping"}], max_output_tokens=1)
        call_id, _ = self._reserve(request)
        started = time.monotonic()
        try:
            return await self._delegate.test_embedding_with_model(model_name)
        finally:
            self._finish(call_id, None, started)

    async def embed(self, texts, *, model_name):
        request = CompletionRequest(model_name=model_name, system_prompt=None,
            messages=[{"role": "user", "content": text} for text in texts], max_output_tokens=1)
        call_id, _ = self._reserve(request)
        started = time.monotonic()
        try:
            return await self._delegate.embed(texts, model_name=model_name)
        finally:
            # 现有 embed 接口不返回 usage；次数计入预算，费用不能伪造成零。
            self._finish(call_id, None, started)


def budget_for_invocation(provider, model):
    from services.workspace_invocation import workspace_invocation
    invocation = workspace_invocation.get()
    if not invocation or not invocation.get("db"):
        return provider
    dependency = {"task_id": invocation["task_id"], "child_job_id": invocation["task_id"],
                  "task_revision": invocation["revision"], "lease": invocation["lease"]}
    return WorkspaceBudgetProvider(provider, db=invocation["db"], dependency=dependency, model=model)
