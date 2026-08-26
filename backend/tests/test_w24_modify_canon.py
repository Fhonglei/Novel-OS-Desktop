"""W24 第3轮测试：提交到Canon。

测试 W24 遗留调用形状的适配器
（`make_prepare_canon_proposals_adapter`，W30 前名为 `make_modify_canon`）。

改名只换符号，不换行为：三条断言与 W24 原文一致——按旧形状调用只能拿到
待确认提案，拿不到任何 Canon 写入。
"""

from __future__ import annotations

import pytest

from schemas.workflow import ChapterWorkflowState
from services.job_execution import CancellationRegistry
from workflows.nodes import make_prepare_canon_proposals_adapter


class FakeStateManager:
    """测试用的 StateManager 桩。"""

    def __init__(self):
        self.submissions = []

    def submit_chapter_content(
        self,
        *,
        project_id: str,
        chapter_id: str,
        content: str,
        word_count: int,
        revision_round: int,
    ) -> None:
        """记录提交。"""
        self.submissions.append({
            "project_id": project_id,
            "chapter_id": chapter_id,
            "content": content,
            "word_count": word_count,
            "revision_round": revision_round,
        })


class TestModifyCanon:
    """测试 W24 遗留调用形状的适配器。"""

    def test_submit_prose_to_canon(self) -> None:
        """成功提交正文到 Canon。"""
        state_manager = FakeStateManager()
        cancellation = CancellationRegistry()
        modify_canon = make_prepare_canon_proposals_adapter(state_manager, cancellation)

        state = ChapterWorkflowState(
            job_id="test-job",
            project_id="test-proj",
            thread_id="test-thread",
            chapter_id="chapter-001",
            prose_draft="这是测试正文内容。" * 100,  # 1000字
            revision_round=2,
        )

        result = modify_canon(state)

        assert "completed_nodes" in result
        assert "prepare_canon_proposals" in result["completed_nodes"]
        assert state_manager.submissions == []

    def test_missing_prose_draft_raises_error(self) -> None:
        """prose_draft 为空时抛出异常。"""
        state_manager = FakeStateManager()
        cancellation = CancellationRegistry()
        modify_canon = make_prepare_canon_proposals_adapter(state_manager, cancellation)

        state = ChapterWorkflowState(
            job_id="test-job",
            project_id="test-proj",
            thread_id="test-thread",
            chapter_id="chapter-001",
            prose_draft=None,  # 空
            revision_round=1,
        )

        with pytest.raises(ValueError, match="prose_draft 为空"):
            modify_canon(state)

    def test_missing_chapter_id_raises_error(self) -> None:
        """chapter_id 为空时抛出异常。"""
        state_manager = FakeStateManager()
        cancellation = CancellationRegistry()
        modify_canon = make_prepare_canon_proposals_adapter(state_manager, cancellation)

        state = ChapterWorkflowState(
            job_id="test-job",
            project_id="test-proj",
            thread_id="test-thread",
            chapter_id=None,  # 空
            prose_draft="测试正文",
            revision_round=1,
        )

        with pytest.raises(ValueError, match="chapter_id 为空"):
            modify_canon(state)
