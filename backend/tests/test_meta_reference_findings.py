"""正文里的章节元信息（「第8章末」「上一章」）由代码查出、交给修订。

真实模型长跑第 9 章：规划 Crew 的关键节拍写着「比第8章末又前了半寸」，写手照抄，
三个审校与修订者都没拦住，修订后的稿子里还在。
"""

from __future__ import annotations

from schemas.workflow import ChapterWorkflowState
from workflows.nodes import meta_reference_findings


def _state(prose: str, revision_round: int = 0) -> ChapterWorkflowState:
    return ChapterWorkflowState(
        job_id="j", project_id="p", thread_id="t", chapter_id="c",
        prose_draft=prose, revision_round=revision_round,
    )


def test_chapter_number_in_prose_is_a_blocker_with_span() -> None:
    prose = "他再听一遍，咬断的位置比第8章末又前了半寸，比第 12 章也近。"
    [finding] = meta_reference_findings(_state(prose, revision_round=1))
    assert finding["severity"] == "blocker"
    assert finding["finding_kind"] == "defect"
    assert prose[finding["span_start"]:finding["span_end"]] == "第8章"
    assert "「第8章」" in finding["description"] and "「第 12 章」" in finding["description"]
    assert "代码统计" in finding["description"]
    assert finding["revision_round"] == 1


def test_chinese_numerals_and_relative_references() -> None:
    assert meta_reference_findings(_state("第十二章里他已经走过这条水。"))
    assert meta_reference_findings(_state("上一章末他没有回头。"))


def test_in_story_counters_are_not_flagged() -> None:
    """「第三回」「第二节」「第六夜」是故事内的说法，不是元信息。"""
    assert meta_reference_findings(_state("这是他第三回探手，竹竿第二节裂了，第六夜的雾更重。")) == []


def test_empty_draft_yields_nothing() -> None:
    assert meta_reference_findings(_state("")) == []


def test_review_node_appends_it() -> None:
    """审校节点两条返回路径都要带上它，否则单审稿人配置下它不生效。"""
    import inspect

    from workflows import nodes

    source = inspect.getsource(nodes.make_review_editorial)
    assert source.count("meta_reference_findings(state)") == 2
