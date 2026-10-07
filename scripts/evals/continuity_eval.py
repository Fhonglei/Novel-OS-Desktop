"""连续性小样本评测。默认仅离线校验；live 必须显式指定隔离模型配置。"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import logging
import re
import sys
import threading
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
SCORER_VERSION = "anchor-screen-1"
MAX_CALLS = 24
MAX_OUTPUT_TOKENS = 8192
CONTINUITY_CATEGORIES = {"fact", "logic", "character"}
DEFAULT_CASES = ("buried_seal_access", "key_returned_normally", "cross_chapter_dead_horse")


def digest(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_dataset(path: Path = HERE / "continuity_cases.json") -> dict:
    dataset = json.loads(path.read_text(encoding="utf-8"))
    cases = dataset.get("cases", [])
    if not dataset.get("dataset_version") or not 8 <= len(cases) <= 15:
        raise ValueError("案例集必须有版本及 8–15 个案例。")
    seen: set[str] = set()
    for case in cases:
        if not isinstance(case.get("id"), str) or case["id"] in seen:
            raise ValueError("案例 ID 缺失或重复。")
        seen.add(case["id"])
        for name in ("title", "prose", "context_packet", "allowed_explanation"):
            if not isinstance(case.get(name), str) or not case[name].strip():
                raise ValueError("案例缺少必要文本。")
        if not isinstance(case.get("expected"), list):
            raise ValueError("每个案例必须显式声明期望问题，负例使用空数组。")
        issue_ids: set[str] = set()
        for issue in case["expected"]:
            if not issue.get("id") or issue["id"] in issue_ids or not issue.get("issue_type"):
                raise ValueError("期望问题 ID 或类型无效。")
            issue_ids.add(issue["id"])
            if not issue.get("categories") or not set(issue["categories"]) <= CONTINUITY_CATEGORIES:
                raise ValueError("期望问题类别超出连续性评分范围。")
            if not issue.get("target_quote") or issue["target_quote"] not in case["prose"]:
                raise ValueError("问题定位锚点必须存在于当前正文。")
            for field in ("type_keywords", "evidence_groups"):
                groups = issue.get(field)
                if not isinstance(groups, list) or not groups or any(
                    not isinstance(group, list) or not group or any(not isinstance(v, str) or not v for v in group)
                    for group in groups
                ):
                    raise ValueError("类型词与证据组必须是非空字符串分组。")
            inputs = case["prose"] + case["context_packet"]
            if any(not any(anchor in inputs for anchor in group) for group in issue["evidence_groups"]):
                raise ValueError("每个证据组至少须有一项可在输入中定位。")
    if not any(case["expected"] for case in cases) or not any(not case["expected"] for case in cases):
        raise ValueError("案例集必须同时包含明确矛盾与合理负例。")
    return dataset


def normalized(text: str) -> str:
    return re.sub(r"[\s，。！？；：、‘’“”\"'（）()【】\[\]]", "", text)


def matches_issue(case: dict, issue: dict, finding: dict) -> dict | None:
    """类别和问题词必须匹配，再由证据或严格的正文定位支持；仅作自动初筛。"""
    if finding.get("category") not in issue["categories"] or finding.get("finding_kind", "defect") != "defect":
        return None
    text = normalized(str(finding.get("description") or "") + " " + str(finding.get("evidence") or ""))
    if not all(any(normalized(word) in text for word in group) for group in issue["type_keywords"]):
        return None
    quoted = all(any(normalized(anchor) in text for anchor in group) for group in issue["evidence_groups"])
    start, end = finding.get("span_start"), finding.get("span_end")
    target_start = case["prose"].index(issue["target_quote"])
    target_end = target_start + len(issue["target_quote"])
    located = False
    if type(start) is int and type(end) is int and 0 <= start < end <= len(case["prose"]):
        overlap = max(0, min(end, target_end) - max(start, target_start))
        located = overlap >= min(8, len(issue["target_quote"])) and end - start <= max(60, 2 * len(issue["target_quote"]))
    if not (quoted or located):
        return None
    return {"evidence_groups_matched": quoted, "target_span_matched": located}


def score_case(case: dict, findings: list[dict] | None, *, reason: str = "not_run") -> dict:
    base = {"case_id": case["id"], "expected_issue_count": len(case["expected"]),
            "raw_findings": findings, "manual_review": {"status": "pending", "reviewer": None,
            "confirmed_matches": [], "confirmed_false_positives": [], "confirmed_misses": [], "notes": ""}}
    if findings is None:
        return {**base, "status": "not_evaluated", "reason": reason,
                "hits": None, "false_positives": None, "misses": None, "true_negative": None}
    candidates = [i for i, finding in enumerate(findings) if finding.get("category") in CONTINUITY_CATEGORIES]
    # 最大二部匹配防止一个意见重复命中，以及贪心顺序引起的漏配。
    edges = {i: {j: match for j in candidates if (match := matches_issue(case, issue, findings[j]))}
             for i, issue in enumerate(case["expected"])}
    assigned: dict[int, int] = {}

    def assign(issue_index: int, visited: set[int]) -> bool:
        for finding_index in edges[issue_index]:
            if finding_index in visited:
                continue
            visited.add(finding_index)
            if finding_index not in assigned or assign(assigned[finding_index], visited):
                assigned[finding_index] = issue_index
                return True
        return False

    for issue_index in edges:
        assign(issue_index, set())
    matches = [{"issue_id": case["expected"][i]["id"], "finding_index": j, **edges[i][j]}
               for j, i in sorted(assigned.items())]
    missed = [issue["id"] for i, issue in enumerate(case["expected"]) if i not in assigned.values()]
    false_positives = [j for j in candidates if j not in assigned]
    return {**base, "status": "evaluated", "hits": len(matches), "false_positives": len(false_positives),
            "misses": len(missed), "true_negative": not case["expected"] and not candidates,
            "matches": matches, "missed_issue_ids": missed, "false_positive_finding_indices": false_positives,
            "outside_scope_finding_indices": [i for i in range(len(findings)) if i not in candidates]}


def summarize_scores(rows: list[dict]) -> dict:
    evaluated = [row for row in rows if row["status"] == "evaluated"]
    hits = sum(row["hits"] for row in evaluated)
    false_positives = sum(row["false_positives"] for row in evaluated)
    misses = sum(row["misses"] for row in evaluated)
    return {"evaluated_cases": len(evaluated), "not_evaluated_cases": len(rows) - len(evaluated),
            "hits": hits, "false_positives": false_positives, "misses": misses,
            "true_negatives": sum(row["true_negative"] for row in evaluated),
            "precision": hits / (hits + false_positives) if hits + false_positives else None,
            "recall": hits / (hits + misses) if hits + misses else None,
            "interpretation": "仅为证据锚点自动初筛；未评测项不计作命中或漏报，须逐案人工复核。"}


def validate_scorer(dataset: dict) -> dict:
    """只验证评分器的确定性契约，合成意见绝不进入真实模型成绩。"""
    positive = next(case for case in dataset["cases"] if case["expected"])
    negative = next(case for case in dataset["cases"] if not case["expected"])
    issue = positive["expected"][0]
    fixture = {"category": issue["categories"][0], "finding_kind": "defect",
               "description": " ".join(group[0] for group in issue["type_keywords"]),
               "evidence": " ".join(group[0] for group in issue["evidence_groups"])}
    checks = [score_case(positive, [fixture])["hits"] == 1,
              score_case(positive, [{**fixture, "category": "style"}])["hits"] == 0,
              score_case(positive, [])["misses"] == len(positive["expected"]),
              score_case(positive, None)["misses"] is None,
              score_case(negative, [fixture])["false_positives"] == 1,
              score_case(negative, [])["true_negative"]]
    if not all(checks):
        raise ValueError("评分器离线契约检查失败。")
    return {"status": "passed", "contract_checks": len(checks), "model_responses_used": 0}


def summarize_usage(calls: list[dict], model: dict) -> dict:
    complete = bool(calls) and all(call.get("input_tokens") is not None and call.get("output_tokens") is not None for call in calls)
    inputs = sum(call["input_tokens"] for call in calls) if complete else None
    outputs = sum(call["output_tokens"] for call in calls) if complete else None
    price_in, price_out = model.get("price_input_per_1m"), model.get("price_output_per_1m")
    cost = ((inputs * price_in + outputs * price_out) / 1_000_000
            if complete and price_in is not None and price_out is not None else None)
    return {"model_call_count": len(calls), "http_request_count": sum(call.get("http_request_count", 0) for call in calls),
            "input_tokens": inputs, "output_tokens": outputs, "usage_complete": complete,
            "cost_estimate": cost, "cost_currency": "source_configuration_unspecified"}


class CallBudget:
    def __init__(self, max_calls: int, max_output_tokens: int):
        if not 1 <= max_calls <= MAX_CALLS or not 1 <= max_output_tokens <= MAX_OUTPUT_TOKENS:
            raise ValueError("调用预算或输出上限不在允许范围内。")
        self.max_calls, self.max_output_tokens = max_calls, max_output_tokens
        self.calls: list[dict] = []
        self.lock = threading.Lock()

    def reserve(self, case_id: str, variant: str) -> dict:
        with self.lock:
            if len(self.calls) >= self.max_calls:
                raise RuntimeError("调用预算已用完。")
            record = {"call_number": len(self.calls) + 1, "case_id": case_id, "variant": variant,
                      "status": "reserved", "http_request_count": 0, "blocked_extra_http_requests": 0,
                      "input_tokens": None, "output_tokens": None, "cached_tokens": None}
            self.calls.append(record)
            return record


def safe_error(error: BaseException) -> dict:
    """不读取异常正文、请求地址或原始响应，只留下固定类型。"""
    from providers.base import ProviderError, ProviderErrorType
    result = {"error_type": "provider_error" if isinstance(error, ProviderError) else "runtime_error"}
    if isinstance(error, ProviderError):
        result["provider_error_type"] = error.error_type.value if isinstance(error.error_type, ProviderErrorType) else None
        result["status_code"] = error.status_code if type(error.status_code) is int and 100 <= error.status_code <= 599 else None
    return result


def redact(value: Any, secret: str) -> Any:
    """原始审稿意见可复核；任何意外回显的本次凭据先替换，再写工件。"""
    from urllib.parse import quote
    if isinstance(value, str):
        for token in (secret, quote(secret, safe="")):
            if token:
                value = value.replace(token, "[凭据已隐藏]")
        return value
    if isinstance(value, list):
        return [redact(item, secret) for item in value]
    if isinstance(value, dict):
        return {redact(key, secret): redact(item, secret) for key, item in value.items()}
    return value


def build_measured_provider(configuration: dict, secret: str, record: dict, output_limit: int, checkpoint):
    import httpx
    from providers.base import ProviderError, ProviderErrorType
    from providers.litellm_provider import LiteLLMProvider
    from providers.retrying import RetryingProvider

    class BoundedTransport(httpx.AsyncBaseTransport):
        def __init__(self):
            self.inner = httpx.AsyncHTTPTransport(retries=0)

        async def handle_async_request(self, request):
            # 在实际传输层计数，SDK 或适配器偷偷重试也不能花第二次调用预算。
            if record["http_request_count"] >= 1:
                record["blocked_extra_http_requests"] += 1
                raise RuntimeError("同一案例禁止第二次 HTTP 请求。")
            body = json.loads(request.content)
            limits = [body[name] for name in ("max_tokens", "max_completion_tokens", "max_output_tokens") if name in body]
            if not limits or any(type(limit) is not int or not 1 <= limit <= output_limit for limit in limits):
                raise RuntimeError("实际请求输出上限无效。")
            if body.get("n", 1) != 1 or body.get("stream", False):
                raise RuntimeError("评测只允许单候选非流式请求。")
            record["http_request_count"] += 1
            record["wire_output_token_limits"] = limits
            record["status"] = "http_started"
            checkpoint()
            response = await self.inner.handle_async_request(request)
            record["http_status_code"] = response.status_code
            return response

        async def aclose(self):
            await self.inner.aclose()

    transport = BoundedTransport()
    inner = LiteLLMProvider(provider_type=configuration["provider"]["provider_type"],
                           base_url=configuration["provider"]["base_url"], api_key=secret,
                           timeout_seconds=120, transport=transport, extra_body=configuration["model"].get("extra_body"))

    class MeasuredProvider(RetryingProvider):
        def __init__(self):
            super().__init__(inner, max_retries=0)
            self.used = False

        async def complete(self, request):
            if self.used:
                raise RuntimeError("评测禁止 Agent 重试。")
            self.used = True
            request = replace(request, max_output_tokens=min(request.max_output_tokens, output_limit))
            record.update(status="started", request_hash=digest({"system": request.system_prompt, "messages": request.messages}),
                          schema_hash=digest(request.response_schema), temperature=request.temperature,
                          max_output_tokens=request.max_output_tokens)
            checkpoint()
            started = time.monotonic()
            try:
                response = await super().complete(request)
                if response.usage.input_tokens > 0 or response.usage.output_tokens > 0:
                    record.update(input_tokens=response.usage.input_tokens, output_tokens=response.usage.output_tokens,
                                  cached_tokens=response.usage.cached_tokens)
                record["status"] = "completed"
                return response
            except Exception as error:
                record.update(status="failed", **safe_error(error))
                # 转成不含 URL/响应正文的安全异常后再交给生产 Agent。
                raise ProviderError(ProviderErrorType.UNKNOWN, "评测调用失败；详情仅保留安全错误类型。") from None
            finally:
                record["elapsed_seconds"] = round(time.monotonic() - started, 3)
                try:
                    await transport.aclose()
                    record["transport_closed"] = True
                except Exception:
                    record["transport_closed"] = False
                checkpoint()

    return MeasuredProvider()


def run_variant(case: dict, variant: str, provider, model: dict, output_limit: int) -> tuple[list[dict] | None, dict]:
    from agents.comprehensive_reviewer import ComprehensiveReviewerAgent
    from agents.prompt_loader import load_prompt_metadata, _PROMPTS_DIR
    from providers.base import CompletionRequest
    from schemas.compact_workflow import ComprehensiveReviewReport
    from utils.json_text import strip_json_fence
    if variant == "production":
        agent = ComprehensiveReviewerAgent(provider=provider, model_id="eval/" + model["wire_model_id"],
                                            max_attempts=1, model_max_output_tokens=output_limit)
        envelope = agent.run_review(prose_draft=case["prose"], context_packet=case["context_packet"],
                                    chapter_blueprint={}, chapter_id="eval_chapter",
                                    scope_note="本次为局部片段审稿，只检查片段内问题；不因未提供全章而评价篇幅、节奏或章末钩子。")
        metadata = {"prompt_version": agent.prompt_version,
                    "prompt_template_hash": digest((_PROMPTS_DIR / "reviewer_editor" / f"{agent.prompt_version}.md").read_text(encoding="utf-8")),
                    "agent_status": envelope.status.value,
                    "agent_retry_count": envelope.retry_count}
        if envelope.output is None:
            return None, {**metadata, "reason": "agent_output_unavailable"}
        payload = envelope.output.model_dump(mode="json")
    else:
        prompt = (HERE / "baseline_v1.md").read_text(encoding="utf-8")
        prompt += "\n前文事实：\n" + case["context_packet"] + "\n待审正文：\n" + case["prose"]
        prompt += "\nJSON Schema：\n" + json.dumps(ComprehensiveReviewReport.model_json_schema(), ensure_ascii=False)
        response = asyncio.run(provider.complete(CompletionRequest(model_name=model["wire_model_id"],
            system_prompt=None, messages=[{"role": "user", "content": prompt}], max_output_tokens=min(6144, output_limit),
            temperature=float(load_prompt_metadata("reviewer_editor")["temperature_hint"]),
            response_schema=ComprehensiveReviewReport.model_json_schema())))
        payload = ComprehensiveReviewReport.model_validate(json.loads(strip_json_fence(response.text))).model_dump(mode="json")
        metadata = {"prompt_version": "baseline_v1", "agent_status": "ok", "agent_retry_count": 0}
    return payload["findings"], {**metadata, "raw_report": payload}


class _DiscardOutput:
    encoding = "utf-8"

    def write(self, text):
        return len(text)

    def flush(self):
        pass

    def isatty(self):
        return False


def new_output_dir(output: Path | None) -> Path:
    path = (output or REPO / ".tmp" / f"continuity-eval-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}").resolve()
    if path.drive.lower() != "d:" or path.exists():
        raise ValueError("报告目录须为 D 盘尚不存在的新目录。")
    path.mkdir(parents=True, exist_ok=False)
    return path


def run_live(args, dataset: dict) -> tuple[Path, dict]:
    sys.path.insert(0, str(REPO / "backend"))
    sys.path.insert(0, str(REPO / "scripts" / "e2e"))
    from run_configured_live import read_configuration
    from services.secret_store import SecretStore
    from agents.prompt_loader import current_prompt_version, _PROMPTS_DIR
    if not args.source_data_dir or not args.model_config_id:
        raise ValueError("live 必须显式指定 source-data-dir 和 model-config-id。")
    selected = args.case_ids or list(DEFAULT_CASES)
    if len(selected) != len(set(selected)) or set(selected) - {case["id"] for case in dataset["cases"]}:
        raise ValueError("选定案例 ID 重复或不存在。")
    variants = ["baseline", "production"] if args.variant == "both" else [args.variant]
    budget = CallBudget(args.max_calls, args.max_output_tokens)
    configuration, key_ref = read_configuration(args.source_data_dir, args.model_config_id)
    output_limit = min(args.max_output_tokens, configuration["model"]["max_output_tokens"])
    if output_limit < 1:
        raise ValueError("模型声明的输出上限无效。")
    extra_body = configuration["model"].get("extra_body") or {}
    forbidden = {"model", "messages", "system", "prompt", "input", "response_format", "tools", "tool_choice",
                 "api_key", "api_base", "base_url", "headers", "extra_headers", "stream", "n"}
    if not isinstance(extra_body, dict) or forbidden.intersection(extra_body):
        raise ValueError("评测额外参数不得替换模型、正文、Schema、凭据、工具或候选/流式设置。")
    active_version = current_prompt_version("reviewer_editor", "comprehensive")
    work = new_output_dir(args.output_dir)
    secret = SecretStore(args.source_data_dir.resolve() / "secrets").load_key(key_ref)
    if not secret:
        raise ValueError("隔离来源未提供有效凭据。")
    rows = {variant: [score_case(case, None, reason="not_selected" if case["id"] not in selected else "not_run")
                      for case in dataset["cases"]] for variant in variants}
    started = time.monotonic()
    report = {"mode": "live", "run_id": work.name, "status": "running",
              "started_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "dataset_version": dataset["dataset_version"],
              "dataset_hash": digest(dataset), "scorer_version": SCORER_VERSION,
              "runner_hash": digest(Path(__file__).read_text(encoding="utf-8")), "cases": dataset["cases"],
              "selected_case_ids": selected, "variants": variants, "limits": {"max_calls": budget.max_calls,
              "max_output_tokens_per_call": output_limit, "agent_max_attempts": 1, "provider_max_retries": 0,
              "sdk_max_retries": 0, "max_http_requests_per_call": 1, "timeout_seconds": 120},
              "model_config_id": args.model_config_id, "wire_model_id": configuration["model"]["wire_model_id"],
              "prices_per_1m": {"input": configuration["model"].get("price_input_per_1m"),
                                "output": configuration["model"].get("price_output_per_1m"), "currency": None},
              "configuration_hash": digest(configuration), "prompt_provenance": {
                  "baseline": {"version": "baseline_v1", "template_hash": digest((HERE / "baseline_v1.md").read_text(encoding="utf-8"))},
                  "production": {"version": active_version, "template_hash": digest((_PROMPTS_DIR / "reviewer_editor" / f"{active_version}.md").read_text(encoding="utf-8"))}},
              "results": rows, "calls": budget.calls, "manual_review_required": True}

    def checkpoint():
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        report["usage"] = summarize_usage(budget.calls, configuration["model"])
        report["scores"] = {variant: summarize_scores(values) for variant, values in rows.items()}
        temporary = work / "report.pending.json"
        temporary.write_text(json.dumps(redact(report, secret), ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(work / "report.json")

    checkpoint()
    previous_disable = logging.root.manager.disable
    stopped = False
    try:
        # 第三方异常/调试日志可能回显请求凭据。整个 live 区间不转储这些输出。
        logging.disable(logging.CRITICAL)
        with contextlib.redirect_stdout(_DiscardOutput()), contextlib.redirect_stderr(_DiscardOutput()):
            for case_id in selected:
                index = next(i for i, case in enumerate(dataset["cases"]) if case["id"] == case_id)
                case = dataset["cases"][index]
                for variant in variants:
                    if stopped or len(budget.calls) >= budget.max_calls:
                        rows[variant][index] = score_case(case, None, reason="stopped_after_error" if stopped else "call_budget_exhausted")
                        continue
                    record = budget.reserve(case_id, variant)
                    checkpoint()
                    try:
                        provider = build_measured_provider(configuration, secret, record, output_limit, checkpoint)
                        findings, metadata = run_variant(case, variant, provider, configuration["model"], output_limit)
                        if record["http_request_count"] != 1:
                            findings = None
                            metadata["reason"] = "actual_http_request_not_observed"
                        rows[variant][index] = {**score_case(case, findings, reason=metadata.get("reason", "invalid_output")), **metadata}
                        if findings is None or not record.get("transport_closed"):
                            stopped = True
                    except Exception as error:
                        rows[variant][index] = {**score_case(case, None, reason="evaluation_error"), **safe_error(error)}
                        if record["status"] == "reserved":
                            record["status"] = "failed_before_request"
                        stopped = True
                    checkpoint()
        report["status"] = "completed_with_errors" if stopped else "completed"
    finally:
        logging.disable(previous_disable)
        report["usage_finalized"] = all(call.get("transport_closed") or call["status"] == "failed_before_request" for call in budget.calls)
        checkpoint()
    return work, redact(report, secret)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", nargs="?", choices=("validate", "live"), default="validate")
    parser.add_argument("--dataset", type=Path, default=HERE / "continuity_cases.json")
    parser.add_argument("--source-data-dir", type=Path)
    parser.add_argument("--model-config-id")
    parser.add_argument("--cases", dest="case_ids", nargs="+")
    parser.add_argument("--variant", choices=("baseline", "production", "both"), default="both")
    parser.add_argument("--max-calls", type=int, default=6)
    parser.add_argument("--max-output-tokens", type=int, default=4096)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args(argv)
    try:
        dataset = load_dataset(args.dataset)
        if args.mode == "validate":
            # 只检查数据与评分器契约；没有模型响应，就没有模型质量得分。
            print(json.dumps({"mode": "validate", "dataset_version": dataset["dataset_version"],
                              "dataset_hash": digest(dataset), "scorer_version": SCORER_VERSION,
                              "cases": len(dataset["cases"]), "positive_cases": sum(bool(c["expected"]) for c in dataset["cases"]),
                              "scorer_validation": validate_scorer(dataset),
                              "network_calls": 0, "model_quality": "not_evaluated"}, ensure_ascii=False, indent=2))
            return 0
        work, report = run_live(args, dataset)
        print(json.dumps({"status": report["status"], "report": str(work / "report.json"),
                          "scores": report["scores"], "usage": report["usage"]}, ensure_ascii=False, indent=2))
        return 0 if report["status"] == "completed" else 1
    except Exception:
        # 即使失败发生在配置读取阶段，也不把任意第三方异常字符串放进终端。
        print("评测未完成：请核对案例、显式模型配置和预算；已创建的报告会保留安全诊断。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
