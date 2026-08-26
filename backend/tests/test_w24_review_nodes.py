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
