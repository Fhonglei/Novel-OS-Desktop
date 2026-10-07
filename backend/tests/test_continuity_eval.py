"""离线验证评分及预算，不用模拟模型的通过率宣称真实模型质量。"""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("continuity_eval", ROOT / "scripts/evals/continuity_eval.py")
evaluation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluation)


def buried_case():
    return evaluation.load_dataset()["cases"][0]


def buried_finding(**changes):
    finding = {"category": "fact", "finding_kind": "defect",
               "description": "铁牌埋了七年未取出，却在这七年每晚翻看，状态矛盾。",
               "evidence": "七年前埋下，此后再没取出来；这七年来每晚拿着铁牌翻看。"}
    finding.update(changes)
    return finding


def test_dataset_has_real_gap_and_balanced_negative_examples():
    cases = evaluation.load_dataset()["cases"]
    assert len(cases) == 12
    assert sum(bool(case["expected"]) for case in cases) == 7
    assert {"buried_seal_access", "key_returned_normally", "living_in_flashback", "uncertain_guess"} <= {c["id"] for c in cases}


def test_nonempty_findings_alone_are_not_a_hit():
    result = evaluation.score_case(buried_case(), [{"category": "fact", "description": "角色名称出现错别字。"}])
    assert (result["hits"], result["false_positives"], result["misses"]) == (0, 1, 1)


def test_expected_type_and_evidence_match_once():
    result = evaluation.score_case(buried_case(), [buried_finding(), buried_finding()])
    assert (result["hits"], result["false_positives"], result["misses"]) == (1, 1, 0)
    assert result["manual_review"]["status"] == "pending"
    assert len(result["raw_findings"]) == 2


@pytest.mark.parametrize("changes", [
    {"category": "style"},
    {"finding_kind": "flat"},
    {"description": "地下的物品无法拿着查看。", "evidence": "其他章节有一把钥匙。"},
])
def test_wrong_category_kind_or_evidence_cannot_hit(changes):
    result = evaluation.score_case(buried_case(), [buried_finding(**changes)])
    assert result["hits"] == 0
    assert result["misses"] == 1


def test_specific_span_can_support_matching_issue_type():
    case = buried_case()
    quote = case["expected"][0]["target_quote"]
    start = case["prose"].index(quote)
    finding = buried_finding(description="埋在地下的物品不可能拿着检视。", evidence=None,
                            span_start=start, span_end=start + len(quote))
    result = evaluation.score_case(case, [finding])
    assert result["hits"] == 1
    assert result["matches"][0]["target_span_matched"]
    assert not result["matches"][0]["evidence_groups_matched"]


@pytest.mark.parametrize("start,end", [(-1, 20), (0, 9999), (True, 20), (20, 10)])
def test_invalid_spans_cannot_replace_missing_evidence(start, end):
    finding = buried_finding(description="地下物品不能拿着查看。", evidence=None, span_start=start, span_end=end)
    assert evaluation.score_case(buried_case(), [finding])["hits"] == 0


def test_negative_case_reports_false_positive_and_ignores_style_scope():
    case = next(c for c in evaluation.load_dataset()["cases"] if c["id"] == "key_returned_normally")
    result = evaluation.score_case(case, [{"category": "fact", "description": "钥匙交出后不能再次使用。"},
                                           {"category": "style", "description": "句子可以简化。"}])
    assert (result["hits"], result["false_positives"], result["misses"], result["true_negative"]) == (0, 1, 0, False)
    assert result["outside_scope_finding_indices"] == [1]
    assert evaluation.score_case(case, [])["true_negative"]


def test_not_evaluated_is_neither_pass_nor_miss():
    row = evaluation.score_case(buried_case(), None, reason="call_budget_exhausted")
    assert row["hits"] is row["misses"] is None
    summary = evaluation.summarize_scores([row])
    assert summary["evaluated_cases"] == 0
    assert summary["not_evaluated_cases"] == 1
    assert summary["precision"] is summary["recall"] is None


def test_budget_is_hard_and_does_not_reserve_over_limit():
    budget = evaluation.CallBudget(1, 512)
    budget.reserve("case", "baseline")
    with pytest.raises(RuntimeError):
        budget.reserve("case", "production")
    assert len(budget.calls) == 1
    with pytest.raises(ValueError):
        evaluation.CallBudget(25, 512)
    with pytest.raises(ValueError):
        evaluation.CallBudget(1, 8193)


def test_unknown_usage_or_price_stays_unknown():
    call = {"input_tokens": 10, "output_tokens": 5, "http_request_count": 1}
    assert evaluation.summarize_usage([call], {})["cost_estimate"] is None
    call["input_tokens"] = None
    summary = evaluation.summarize_usage([call], {"price_input_per_1m": 1, "price_output_per_1m": 2})
    assert summary["input_tokens"] is summary["output_tokens"] is summary["cost_estimate"] is None
    assert not summary["usage_complete"]


def test_error_and_report_do_not_leak_credential():
    from providers.base import ProviderError, ProviderErrorType
    secret = "unit-secret/unsafe"
    error = ProviderError(ProviderErrorType.AUTH_FAILED, secret, request_url="https://invalid.test/" + secret, status_code=401)
    safe = evaluation.safe_error(error)
    assert safe == {"error_type": "provider_error", "provider_error_type": "auth_failed", "status_code": 401}
    report = evaluation.redact({"raw_findings": [{"evidence": secret}], "url": "unit-secret%2Funsafe"}, secret)
    assert secret not in json.dumps(report)
    assert "unit-secret%2Funsafe" not in json.dumps(report)


def test_default_validate_does_not_read_configuration_or_network(monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        raise AssertionError("离线校验不应调用 live")
    monkeypatch.setattr(evaluation, "run_live", forbidden)
    assert evaluation.main([]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["network_calls"] == 0
    assert result["model_quality"] == "not_evaluated"


def test_both_variants_receive_same_text_without_answer_key():
    from agents.prompt_loader import current_prompt_version
    from providers.base import CompletionResponse
    requests = []

    class Capture:
        async def complete(self, request):
            requests.append(request)
            return CompletionResponse(text='{"perspective":"comprehensive","findings":[],"truth_events":[],"summary":""}',
                                      model_name="unit-model")

    case = buried_case()
    for variant in ("baseline", "production"):
        findings, metadata = evaluation.run_variant(case, variant, Capture(), {"wire_model_id": "unit-model"}, 512)
        assert findings == []
        if variant == "production":
            assert metadata["prompt_version"] == current_prompt_version("reviewer_editor", "comprehensive")
            assert len(metadata["prompt_template_hash"]) == 64
    assert len(requests) == 2
    for request in requests:
        text = request.messages[0]["content"]
        assert case["prose"] in text and case["context_packet"] in text
        assert case["expected"][0]["rationale"] not in text
        assert "item_access_during_burial" not in text
        assert case["id"] not in text
        assert request.max_output_tokens == 512


def test_production_schema_error_has_one_attempt():
    from providers.base import CompletionResponse
    requests = []

    class Invalid:
        async def complete(self, request):
            requests.append(request)
            return CompletionResponse(text='{}', model_name="unit-model")

    findings, metadata = evaluation.run_variant(buried_case(), "production", Invalid(), {"wire_model_id": "unit-model"}, 512)
    assert findings is None
    assert metadata["agent_status"] == "schema_error"
    assert metadata["agent_retry_count"] == 0
    assert len(requests) == 1


def test_provider_failure_is_not_retried_or_exposed(monkeypatch):
    from providers.base import CompletionRequest, ProviderError, ProviderErrorType
    from providers.litellm_provider import LiteLLMProvider
    calls = []

    async def fail(self, request):
        calls.append(request)
        raise ProviderError(ProviderErrorType.TIMEOUT, "unit-key-must-not-leak")

    monkeypatch.setattr(LiteLLMProvider, "complete", fail)
    configuration = {"provider": {"provider_type": "openai_compatible", "base_url": "https://invalid.test"}, "model": {}}
    record = evaluation.CallBudget(1, 256).reserve("test", "production")
    provider = evaluation.build_measured_provider(configuration, "unit-key-must-not-leak", record, 256, lambda: None)
    request = CompletionRequest(model_name="unit-model", system_prompt=None, messages=[], max_output_tokens=512)
    with pytest.raises(ProviderError) as captured:
        asyncio.run(provider.complete(request))
    assert len(calls) == 1
    assert calls[0].max_output_tokens == 256
    assert record["transport_closed"]
    assert "unit-key-must-not-leak" not in str(captured.value)
    assert "unit-key-must-not-leak" not in json.dumps(record)
    with pytest.raises(RuntimeError):
        asyncio.run(provider.complete(request))
    assert len(calls) == 1


def test_transport_blocks_hidden_http_retry_and_output_override(monkeypatch):
    import httpx
    from providers.base import CompletionRequest, ProviderError
    from providers.litellm_provider import LiteLLMProvider
    sent = []

    class FakeTransport:
        async def handle_async_request(self, request):
            sent.append(request)
            return httpx.Response(200, json={"unused": True}, request=request)

        async def aclose(self):
            pass

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: FakeTransport())

    async def retry(self, request):
        wire = httpx.Request("POST", "https://invalid.test", json={"max_tokens": 64})
        await self._transport.handle_async_request(wire)
        await self._transport.handle_async_request(wire)

    monkeypatch.setattr(LiteLLMProvider, "complete", retry)
    configuration = {"provider": {"provider_type": "openai_compatible", "base_url": "https://invalid.test"}, "model": {}}
    record = evaluation.CallBudget(1, 64).reserve("test", "production")
    provider = evaluation.build_measured_provider(configuration, "unit-credential", record, 64, lambda: None)
    request = CompletionRequest(model_name="unit-model", system_prompt=None, messages=[], max_output_tokens=64)
    with pytest.raises(ProviderError):
        asyncio.run(provider.complete(request))
    assert len(sent) == 1
    assert record["http_request_count"] == record["blocked_extra_http_requests"] == 1

    async def oversized(self, request):
        wire = httpx.Request("POST", "https://invalid.test", json={"max_tokens": 1024})
        await self._transport.handle_async_request(wire)

    monkeypatch.setattr(LiteLLMProvider, "complete", oversized)
    record2 = evaluation.CallBudget(1, 64).reserve("test", "baseline")
    provider2 = evaluation.build_measured_provider(configuration, "unit-credential", record2, 64, lambda: None)
    with pytest.raises(ProviderError):
        asyncio.run(provider2.complete(request))
    assert len(sent) == 1
    assert record2["http_request_count"] == 0
