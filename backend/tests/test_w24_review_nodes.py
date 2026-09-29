"""W24 审校节点的单元测试。

测试三个审校节点：review_editorial、check_continuity、check_redline。
"""

from __future__ import annotations

import pytest

from schemas.workflow import ChapterWorkflowState
from workflows.nodes import (
    make_check_continuity,
    make_check_redline,
    make_review_editorial,
)


class FakeReviewer:
    """三视角审校的 Fake 实现。"""

    def __init__(self, perspective: str, findings_count: int = 1) -> None:
        self.perspective = perspective
        self.findings_count = findings_count
        self.calls = []

    def review(self, *, context: dict, job_id: str, node_name: str) -> list[dict]:
        self.calls.append((job_id, node_name))
        return [
            {
                "source_agent": f"reviewer_{self.perspective}",
                "category": "pacing",
                "severity": "major",
                "description": f"{self.perspective} 发现的问题 {i+1}",
                "finding_kind": "flat",
            }
            for i in range(self.findings_count)
        ]


class FakeChecker:
    """连续性与红线检测的 Fake 实现。"""

    def __init__(self, agent_id: str, findings_count: int = 1) -> None:
        self.agent_id = agent_id
        self.findings_count = findings_count
        self.calls = []

    def check(self, *, context: dict, job_id: str, node_name: str) -> list[dict]:
        self.calls.append((job_id, node_name))
        category = "fact" if "continuity" in self.agent_id else "redline"
        return [
            {
                "source_agent": self.agent_id,
                "category": category,
                "severity": "blocker",
                "description": f"{self.agent_id} 发现的问题 {i+1}",
                "finding_kind": "defect",
            }
            for i in range(self.findings_count)
        ]


class FakeCancellation:
    def check(self, job_id: str) -> None:
        pass


def test_review_editorial_三视角并行产出_findings():
    """三视角审校节点正确调用三个 Agent 并合并 Findings。"""
    reader = FakeReviewer("reader", findings_count=2)
    professional = FakeReviewer("professional", findings_count=1)
    editor = FakeReviewer("editor", findings_count=3)
    cancellation = FakeCancellation()

    node = make_review_editorial(reader, professional, editor, cancellation)

    state = ChapterWorkflowState(
        job_id="job-1",
        project_id="proj-1",
        thread_id="thread-1",
        prose_draft="正文初稿内容",
        chapter_blueprint={"scene_list": [], "key_beats": [], "chapter_goal": "测试"},
        context_packet_id="packet-1",
    )

    result = node(state)

    assert result["current_node"] == "review_editorial"
    assert "review_editorial" in result["completed_nodes"]
    assert len(result["findings"]) == 6  # 2 + 1 + 3
    assert len(reader.calls) == 1
    assert len(professional.calls) == 1
    assert len(editor.calls) == 1


def test_review_editorial_prose_draft_为空时跳过():
    """prose_draft 为空时跳过审校，不调用任何 Agent。"""
    reader = FakeReviewer("reader")
    professional = FakeReviewer("professional")
    editor = FakeReviewer("editor")
    cancellation = FakeCancellation()

    node = make_review_editorial(reader, professional, editor, cancellation)

    state = ChapterWorkflowState(
        job_id="job-1",
        project_id="proj-1",
        thread_id="thread-1",
        prose_draft=None,
    )

    result = node(state)

    assert result["current_node"] == "review_editorial"
    assert "review_editorial" in result["completed_nodes"]
    assert "findings" not in result
    assert len(reader.calls) == 0
    assert len(professional.calls) == 0
    assert len(editor.calls) == 0


def test_check_continuity_产出_findings():
    """连续性校验节点正确调用 Agent 并产出 Findings。"""
    checker = FakeChecker("continuity_checker", findings_count=2)
    cancellation = FakeCancellation()

    node = make_check_continuity(checker, cancellation)

    state = ChapterWorkflowState(
        job_id="job-1",
        project_id="proj-1",
        thread_id="thread-1",
        prose_draft="正文初稿内容",
        chapter_blueprint={"scene_list": [], "key_beats": [], "chapter_goal": "测试"},
        context_packet_id="packet-1",
    )

    result = node(state)

    assert result["current_node"] == "check_continuity"
    assert "check_continuity" in result["completed_nodes"]
    assert len(result["findings"]) == 2
    assert result["findings"][0]["category"] == "fact"
    assert len(checker.calls) == 1


def test_check_redline_产出_findings():
    """红线检测节点正确调用 Agent 并产出 Findings。"""
    checker = FakeChecker("redline_checker", findings_count=1)
    cancellation = FakeCancellation()

    node = make_check_redline(checker, cancellation)

    state = ChapterWorkflowState(
        job_id="job-1",
        project_id="proj-1",
        thread_id="thread-1",
        prose_draft="正文初稿内容",
        chapter_blueprint={"scene_list": [], "key_beats": [], "chapter_goal": "测试"},
        context_packet_id="packet-1",
    )

    result = node(state)

    assert result["current_node"] == "check_redline"
    assert "check_redline" in result["completed_nodes"]
    assert len(result["findings"]) == 1
    assert result["findings"][0]["category"] == "redline"
    assert result["findings"][0]["severity"] == "blocker"
    assert len(checker.calls) == 1


def test_review_editorial_续跑时跳过():
    """已完成的审校节点在续跑时不重复执行。"""
    reader = FakeReviewer("reader")
    professional = FakeReviewer("professional")
    editor = FakeReviewer("editor")
    cancellation = FakeCancellation()

    node = make_review_editorial(reader, professional, editor, cancellation)

    state = ChapterWorkflowState(
        job_id="job-1",
        project_id="proj-1",
        thread_id="thread-1",
        prose_draft="正文初稿内容",
        completed_nodes=["review_editorial"],
    )

    result = node(state)

    assert result == {}
    assert len(reader.calls) == 0
    assert len(professional.calls) == 0
    assert len(editor.calls) == 0


# ---------------------------------------------------------------------------
# 字数 Finding（规格 29.3）
#
# 此前审校循环里没有这条：真实模型交出目标六成篇幅，修订者收到的全是文笔
# 意见，两轮修订后仍短。这几条钉住「短了会被说出来、说的是哪一档」。
# ---------------------------------------------------------------------------


def _length_state(prose: str, *, target: int | None = 1000, tolerance: float | None = 0.2):
    payload: dict = {}
    if target is not None:
        payload["chapter_target_words"] = target
    if tolerance is not None:
        payload["chapter_word_tolerance"] = tolerance
    return ChapterWorkflowState(
        job_id="job-1",
        project_id="proj-1",
        thread_id="thread-1",
        prose_draft=prose,
        chapter_blueprint={"scene_list": [], "key_beats": [], "chapter_goal": "测试"},
        context_packet_id="packet-1",
        intent_request={"operation": "generate_chapter", "payload": payload},
    )


def _length_findings(result: dict) -> list[dict]:
    return [f for f in result["findings"] if f["description"].startswith("篇幅不符")]


def _run_review(state: ChapterWorkflowState) -> dict:
    node = make_review_editorial(
        FakeReviewer("reader", findings_count=0),
        FakeReviewer("professional", findings_count=0),
        FakeReviewer("editor", findings_count=0),
        FakeCancellation(),
    )
    return node(state)


@pytest.mark.parametrize(
    ("chars", "severity"),
    [
        (700, "minor"),     # 低于下限 800，但不到一半线以下 → minor
        (400, "blocker"),   # 低于目标一半 → 规格判 blocker，写手没写完
        (1300, "minor"),    # 高于上限 1200 → minor
    ],
)
def test_review_editorial_字数超出容差时产出篇幅_finding(chars: int, severity: str):
    result = _run_review(_length_state("字" * chars))

    found = _length_findings(result)
    assert len(found) == 1
    assert found[0]["severity"] == severity
    assert found[0]["category"] == "pacing"
    # findings.source_agent 有外键指向 agents 表，必须是已登记的 agent_id。
    assert found[0]["source_agent"] == "pacing_controller"
    # 实际字数要写进描述：修订者靠这个数字判断要补多少。
    assert str(chars) in found[0]["description"]


def test_review_editorial_字数在容差内不产出篇幅_finding():
    result = _run_review(_length_state("字" * 1000))

    assert _length_findings(result) == []


def test_review_editorial_未设目标字数时不判篇幅():
    """没有目标就没有可对照的数字，不能编一个出来判它。"""
    result = _run_review(_length_state("字" * 10, target=None))

    assert _length_findings(result) == []


def test_review_editorial_字数口径与章节详情一致():
    """标点与空白不计入字数：与 `build_word_count_report` 同一口径。

    两边各算一套会出现「审校说够了、详情页说太短」。
    """
    # 900 个汉字 + 大量标点：按字符数算会超过 800 下限，按规格口径是 900 → ok。
    prose = "字，" * 900
    result = _run_review(_length_state(prose))

    assert _length_findings(result) == []

    # 700 个汉字夹着标点：总长 1400，按规格口径 700 → 低于下限。
    result = _run_review(_length_state("字。" * 700))
    assert [f["severity"] for f in _length_findings(result)] == ["minor"]


def test_严重超短会挡住质量网关():
    """blocker 必须真的拦住 QUALITY_MET，否则这条 Finding 只是摆设。"""
    from workflows.nodes import quality_gate_revision

    state = _length_state("字" * 400)
    result = _run_review(state)
    gated = quality_gate_revision(state.model_copy(update={"findings": result["findings"]}))

    # 未达标时网关不产出 QualityAssessment（产出即表示「已终止」），而是继续修订。
    assert "quality_assessment" not in gated

    # 对照：同一章去掉这条 blocker 就直接达标——证明拦住它的正是篇幅判定。
    without = [f for f in result["findings"] if not f["description"].startswith("篇幅不符")]
    passed = quality_gate_revision(state.model_copy(update={"findings": without}))
    assert passed["quality_assessment"]["termination_reason"] == "quality_met"
