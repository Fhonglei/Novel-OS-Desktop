"""W24 第1轮修订循环测试（prose_writer → aggregate_findings → revise → apply）。

使用 FakeProvider 验证数据流转：
1. write_prose 生成正文
2. detect_ai_style 检测 AI 味
3. aggregate_findings 汇总 Findings
4. revise_draft 产出修订补丁
5. apply_revision 应用修订
"""

from __future__ import annotations

import pytest

from agents.ai_style_detector import AiStyleDetectorAgent
from agents.draft_revisor import DraftRevisorAgent
from agents.prose_writer import ProseWriterAgent
from providers.fake import FakeProvider, FakeProviderConfig
from schemas.writing import AiStyleReport, ProseDraft, RevisionPatch


class TestProseWriter:
    """测试 prose_writer Agent。"""

    def test_prose_writer_output_contract(self) -> None:
        """prose_writer 输出符合 ProseDraft 契约。"""
        config = FakeProviderConfig(
            structured_response={
                "content": "测试正文内容",
                "word_count": 6,
                "paragraph_count": 1,
            }
        )
        provider = FakeProvider(config)

        agent = ProseWriterAgent(provider=provider, model_id="fake/model")
        envelope = agent.write_prose(
            context_packet="测试上下文",
            chapter_blueprint={"scene_list": [], "key_beats": [], "chapter_goal": "测试目标", "reader_pull": {}},
            pacing_plan={},
            foreshadow_plan={},
            character_constraints=[],
            worldbuilding_constraints=[],
        )

        assert envelope.output is not None
        assert isinstance(envelope.output, ProseDraft)
        assert envelope.output.content == "测试正文内容"
        assert envelope.output.word_count == 6
        assert envelope.output.paragraph_count == 1


class TestAiStyleDetector:
    """测试 ai_style_detector Agent。"""

    def test_ai_style_detector_rule_layer(self) -> None:
        """ai_style_detector 规则层检测 AI 味词汇。"""
        provider = FakeProvider()  # 本地检测不调用模型
        agent = AiStyleDetectorAgent(provider=provider, model_id="fake/model")

        # 包含 AI 味词汇的正文
        prose = "首先，李明走进房间。总之，他决定离开。"

        envelope = agent.detect_ai_style(prose_draft=prose)

        assert envelope.output is not None
        assert isinstance(envelope.output, AiStyleReport)
        assert len(envelope.output.rule_hits) == 2  # "首先" + "总之"
        assert envelope.output.rule_hits[0].pattern == "首先"
        assert envelope.output.rule_hits[1].pattern == "总之"
        assert envelope.output.rules_skipped is False
        assert envelope.output.stats_skipped is True  # StyleProfile 未配置

    def test_ai_style_detector_no_hits(self) -> None:
        """ai_style_detector 无 AI 味时返回空列表。"""
        provider = FakeProvider()
        agent = AiStyleDetectorAgent(provider=provider, model_id="fake/model")

        prose = "李明推开门，走进房间，目光在昏暗的空间里扫过。"

        envelope = agent.detect_ai_style(prose_draft=prose)

        assert envelope.output is not None
        assert len(envelope.output.rule_hits) == 0


class TestDraftRevisor:
    """测试 reviser Agent。"""

    def test_draft_revisor_output_contract(self) -> None:
        """reviser 输出符合 RevisionPatch 契约。"""
        config = FakeProviderConfig(
            structured_response={
                "edits": [
                    {
                        "edit_id": "edit_001",
                        "span_start": 0,
                        "span_end": 10,
                        "original_text": "首先，李明",
                        "revised_text": "李明",
                        "based_on_finding_ids": [],
                        "reason": "删除 AI 味",
                    }
                ],
                "unresolved_finding_ids": [],
                "summary": "删除了 1 处 AI 味",
            }
        )
        provider = FakeProvider(config)

        agent = DraftRevisorAgent(provider=provider, model_id="fake/model")
        envelope = agent.revise_draft(
            prose_draft="首先，李明走进房间",
            findings=[],
            chapter_blueprint={},
        )

        assert envelope.output is not None
        assert isinstance(envelope.output, RevisionPatch)
        assert len(envelope.output.edits) == 1
        assert envelope.output.edits[0].edit_id == "edit_001"
        assert envelope.output.summary == "删除了 1 处 AI 味"


class TestAggregateFindingsLogic:
    """测试 aggregate_findings 节点的去重逻辑。"""

    def test_deduplication(self) -> None:
        """重复的 Findings 被去重。"""
        findings = [
            {
                "source_agent": "reviewer_reader",
                "description": "节奏拖沓",
                "span_start": 100,
                "span_end": 200,
                "severity": "major",
            },
            {
                "source_agent": "reviewer_reader",
                "description": "节奏拖沓",
                "span_start": 100,
                "span_end": 200,
                "severity": "major",
            },
            {
                "source_agent": "reviewer_editor",
                "description": "用词重复",
                "span_start": 300,
                "span_end": 350,
                "severity": "minor",
            },
        ]

        # 去重逻辑（从 aggregate_findings 节点复制）
        seen = set()
        deduplicated = []
        for finding in findings:
            key = (
                finding.get("source_agent", ""),
                finding.get("description", ""),
                finding.get("span_start"),
                finding.get("span_end"),
            )
            if key not in seen:
                seen.add(key)
                deduplicated.append(finding)

        assert len(deduplicated) == 2  # 第一条重复被去掉


class TestApplyRevisionLogic:
    """测试 apply_revision 节点的应用逻辑。"""

    def test_apply_single_edit(self) -> None:
        """应用单个修订编辑。"""
        prose = "首先，李明走进房间。"
        edit = {
            "edit_id": "edit_001",
            "span_start": 0,
            "span_end": 3,
            "original_text": "首先，",
            "revised_text": "",
        }

        # 应用修订
        result = prose[: edit["span_start"]] + edit["revised_text"] + prose[edit["span_end"] :]

        assert result == "李明走进房间。"

    def test_apply_multiple_edits_reverse_order(self) -> None:
        """从后往前应用多个修订，避免偏移量失效。"""
        prose = "首先，李明走进房间。总之，他决定离开。"
        edits = [
            {
                "edit_id": "edit_001",
                "span_start": 0,
                "span_end": 2,
                "original_text": "首先",
                "revised_text": "",
            },
            {
                "edit_id": "edit_002",
                "span_start": 10,
                "span_end": 12,
                "original_text": "总之",
                "revised_text": "",
            },
        ]

        # 按 span_start 降序应用（从后往前）
        edits_sorted = sorted(edits, key=lambda e: e["span_start"], reverse=True)

        result = prose
        for edit in edits_sorted:
            result = (
                result[: edit["span_start"]]
                + edit["revised_text"]
                + result[edit["span_end"] :]
            )

        assert result == "，李明走进房间。，他决定离开。"
