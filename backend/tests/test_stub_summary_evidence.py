"""端到端桩使用真实摘要模板与输入正文，不能造出能过验收的假证据。"""

import importlib.util
import json
from pathlib import Path

import pytest

from agents.prompt_loader import current_prompt_version, load_prompt
from schemas.writing import ChapterSummary
from utils.summary_evidence import verify_evidence


def _stub():
    path = Path(__file__).resolve().parents[2] / "scripts" / "e2e" / "stub_upstream.py"
    spec = importlib.util.spec_from_file_location("summary_stub_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("source", [
    "  他并未交出铜印。\r\n\r\n🙂那只是他的猜测。  ",
    "他没有开口。\n\n他没有开口。\n\n最后他仍未交出铜印。",
    "风声一直没有停。" * 350 + "他只是猜测。铜印归属仍无证据。  ",
])
@pytest.mark.parametrize("structured", [False, True])
def test_stub_summary_uses_actual_rendered_source_and_valid_evidence(source, structured):
    schema = ChapterSummary.model_json_schema()
    prompt = load_prompt("summarizer", {
        "source_text": source, "scope_note": "已提交正文",
        "output_schema": json.dumps(schema, ensure_ascii=False),
    }, version=current_prompt_version("summarizer"))
    body = {"messages": [{"role": "user", "content": prompt}]}
    if structured:
        body["response_format"] = {"json_schema": {"schema": schema}}
    module = _stub()
    handler = object.__new__(module.Handler)
    payload = json.loads(handler._answer(body))
    ChapterSummary.model_validate(payload)
    assert payload["covered_chars"] == len(source)
    verified = verify_evidence(source, payload["evidence"])
    assert all(source[item["span_start"]:item["span_end"]] == item["quote"] for item in verified)
    assert payload["evidence"][-1]["span_start"] > 0


def test_stub_refuses_missing_template_source_instead_of_fabricating_evidence():
    with pytest.raises(ValueError, match="拒绝伪造证据"):
        _stub()._summary_from_prompt("没有原文，只有输出schema。")
