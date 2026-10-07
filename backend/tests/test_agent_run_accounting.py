"""每个调模型的适配器都必须把运行记进 `agent_runs`。

## 为什么需要这一层测试

实测一次整章生成：上游桩收到 23 次请求，`GET /api/jobs/{id}/node-events`
只返回 9 条。差额里包含**写正文**那一次——全链 prompt 最大、输出最长、最贵的
一次调用。写正文、AI 味检测、修订、选区改写、续写、摘要六个适配器都拿到了
`AgentEnvelope`（里面有 tokens 与 cost），然后直接丢掉。

漏记不会报错，因为没人断言「记了几行」。而下游读 `agent_runs` 的地方有四处：
  - 首页成本与 token 统计（`dashboard_service.py:491`）；
  - 估算器校准（`test_estimator_calibration.py`）；
  - 失败后的降级建议（`fallback_gate_service.py`）；
  - 检查器时间线（`GET /api/jobs/{id}/node-events`）。

所以这里不断言「适配器返回了什么」（那部分既有测试已覆盖），只断言
「审计入口被调用了」，以及生产装配真的把入口传进去了。
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

from agents.envelope import AgentEnvelope, AgentRunStatus

BACKEND_ROOT = Path(__file__).resolve().parents[1]


class _Audit:
    """审计替身，只数调用次数。"""

    def __init__(self) -> None:
        self.records: list[Any] = []

    def record(self, envelope: Any) -> str:
        self.records.append(envelope)
        return "run-fake"


class _Edit:
    """非修订调用共用的最小兼容产出。"""

    revised_text = "改写后的一段。"

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        return {"revised_text": self.revised_text}


class _Output:
    """够用的产出替身：适配器只会 `.model_dump()` 或读某个字段。"""

    content = "一段正文。"
    edits = [_Edit()]
    revised_text = "改写后的一段。"

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        return {"content": self.content, "revised_text": self.revised_text, "edits": []}


def _envelope() -> Any:
    """伪信封。适配器只把它整个交给审计，并读 status / output。"""

    class _Envelope:
        status = AgentRunStatus.OK
        output = _Output()
        error_detail = None
        agent_id = "fake"
        node_name = "fake_node"
        job_id = "job-fake"

    return _Envelope()


class _Agent:
    """一个 Agent 替身，所有方法都返回同一个信封。"""

    def __getattr__(self, name: str):
        def call(**kwargs: Any) -> Any:
            envelope = _envelope()
            if name == "revise_draft":
                import hashlib
                from schemas.writing import RevisionPatch
                prose = kwargs["prose_draft"]
                # 记账测试也使用真实补丁契约，避免无坐标假输出绕过正文保护。
                envelope.output = RevisionPatch(
                    patch_id="audit-patch", target_finding_id="f", original_text=prose,
                    replacement_text="改写后的一段。", start_offset=0, end_offset=len(prose),
                    reason="审计测试", base_draft_hash=hashlib.sha256(prose.encode("utf-8")).hexdigest(),
                    created_at="2026-10-06T00:00:00+00:00",
                )
            return envelope
        return call


def _factory(job_id: Any = None) -> _Agent:
    return _Agent()


class _Bridge:
    def get(self, **kwargs: Any) -> Any:
        class _Packet:
            def render(self) -> str:
                return "上下文"
        return _Packet()


class _BibleRepo:
    """空 Canon 就够：这里测的是记不记账，不是清单渲染。"""

    def list_canon(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return []


CHAPTER_CONTEXT = {
    "context_packet_id": "packet",
    "project_id": "p1",
    "chapter_blueprint": {"scene_list": []},
    "prose_draft": "待修订正文。",
    "findings": [],
    "selected_text": "一段选区。",
    "instruction": "润色",
    "preceding_text": "前文。",
    "source_text": "要摘要的文本。",
}


def _call_prose_writer(audit):
    from workflows.adapters import ProseWriterAdapter
    ProseWriterAdapter(_factory, _Bridge(), audit).write(
        context=CHAPTER_CONTEXT, job_id="job-1", node_name="write_prose"
    )


def _call_ai_style(audit):
    from workflows.adapters import AiStyleDetectorAdapter
    AiStyleDetectorAdapter(_factory, audit).detect(
        prose_draft="正文", job_id="job-1", node_name="detect_ai_style"
    )


def _call_draft_revisor(audit):
    from workflows.adapters import DraftRevisorAdapter
    DraftRevisorAdapter(_factory, audit).revise(
        context=CHAPTER_CONTEXT, job_id="job-1", node_name="revise_draft"
    )


def _call_selection_revisor(audit):
    from workflows.adapters import SelectionRevisorAdapter
    SelectionRevisorAdapter(_factory, audit).revise(
        context=CHAPTER_CONTEXT, job_id="job-1", node_name="rewrite_selection"
    )


def _call_prose_continuer(audit):
    from workflows.adapters import ProseContinuerAdapter
    ProseContinuerAdapter(_factory, audit).continue_prose(
        context=CHAPTER_CONTEXT, job_id="job-1", node_name="continue_prose"
    )


def _call_summarizer(audit):
    from workflows.adapters import SummarizerAdapter
    SummarizerAdapter(_factory, audit).summarize(
        context=CHAPTER_CONTEXT, job_id="job-1", node_name="summarize_selection"
    )


def _call_chapter_summarizer(audit):
    from workflows.adapters import ChapterSummarizerAdapter
    ChapterSummarizerAdapter(_factory, audit)({"content": "已提交的正文。"})


def _call_memory_extractor(audit):
    from workflows.adapters import MemoryPatchExtractorAdapter
    MemoryPatchExtractorAdapter(_factory, _BibleRepo(), audit)(
        {"content": "已提交的正文。", "project_id": "p1", "chapter_number": 1, "title": "起风"}
    )


@pytest.mark.parametrize(
    ("label", "invoke"),
    [
        ("正文写手", _call_prose_writer),
        ("AI 味检测", _call_ai_style),
        ("整章修订", _call_draft_revisor),
        ("选区改写", _call_selection_revisor),
        ("续写", _call_prose_continuer),
        ("摘要", _call_summarizer),
        ("提交后章节摘要", _call_chapter_summarizer),
        ("提交后事实提取", _call_memory_extractor),
    ],
)
def test_adapter_records_the_run(label: str, invoke) -> None:
    """每个适配器跑一次就要留下一条运行记录。"""
    audit = _Audit()
    invoke(audit)
    assert len(audit.records) == 1, f"{label} 调了模型但没记进 agent_runs"


def test_audit_failure_does_not_break_generation() -> None:
    """审计写失败只丢统计，不能让用户等了半分钟的正文一起失败。"""

    class _Broken:
        def record(self, envelope: Any) -> str:
            raise RuntimeError("磁盘满")

    from workflows.adapters import ProseWriterAdapter

    text = ProseWriterAdapter(_factory, _Bridge(), _Broken()).write(
        context=CHAPTER_CONTEXT, job_id="job-1", node_name="write_prose"
    )
    assert text == "一段正文。"


def test_audit_serializes_datetime_in_validated_output() -> None:
    from datetime import datetime, timezone
    from pydantic import BaseModel
    class TimedOutput(BaseModel):
        created_at: datetime
    from agents.envelope import AgentEnvelope, AgentRunStatus
    envelope = AgentEnvelope(
        agent_id='reviser', capability_slot='rewrite_polish', prompt_version='v1',
        model_id='fake/test-wire', input_packet_hash='0' * 64, status=AgentRunStatus.OK,
        output=TimedOutput(created_at=datetime(2026, 9, 12, tzinfo=timezone.utc)),
    )
    assert '2026-09-12' in envelope.to_agent_run_dict()['output_payload']


#: 生产装配里必须带审计入口的适配器。漏一个的症状是「统计偏低」，不报错。
MUST_BE_AUDITED = (
    "ProseWriterAdapter",
    "AiStyleDetectorAdapter",
    "DraftRevisorAdapter",
    "SelectionRevisorAdapter",
    "ProseContinuerAdapter",
    "SummarizerAdapter",
    "ChapterSummarizerAdapter",
    "MemoryPatchExtractorAdapter",
)


@pytest.mark.parametrize("adapter_name", MUST_BE_AUDITED)
def test_production_assembly_passes_the_audit_store(adapter_name: str) -> None:
    """扫 `runtime/services.py`：这些适配器构造时必须带上 `audit_store`。

    单测适配器会记账不足以说明生产在记账——上一个版本的适配器根本不收这个参数，
    而所有单测都是绿的。
    """
    tree = ast.parse((BACKEND_ROOT / "runtime/services.py").read_text(encoding="utf-8"), filename="runtime/services.py")
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == adapter_name
    ]
    assert calls, f"runtime/services.py 没有构造 {adapter_name}"
    for call in calls:
        rendered = ast.unparse(call)
        assert "audit_store" in rendered, (
            f"{adapter_name} 在 runtime/services.py 的这次构造没传审计入口，"
            f"它调的模型不会进成本统计：{rendered}"
        )
