"""W24 第2轮测试：终止判定与网关。

测试覆盖：
1. quality_gate_blueprint 的 B1/B5 增强
2. quality_gate_revision 的 B2/B4 终止逻辑
3. human_review_gate 的 interrupt 机制（占位测试）
"""

from __future__ import annotations

import pytest

from schemas.workflow import ChapterWorkflowState, GateDecision
from schemas.writing import QualityAssessment
from workflows.nodes import quality_gate_blueprint, quality_gate_revision
from workflows.ports import GateRejectedError


def _make_state(**overrides) -> ChapterWorkflowState:
    """创建测试用 ChapterWorkflowState，提供合理默认值。"""
    defaults = {
        "job_id": "test-job",
        "project_id": "test-proj",
        "thread_id": "test-thread",
        "chapter_id": "test-chapter",
        "pacing_plan": {"hook_assessment": {}},  # 非空字典
        "foreshadow_plan": {"plants": []},  # 非空字典
        "character_constraints": [{}],  # 提供默认约束
    }
    defaults.update(overrides)
    return ChapterWorkflowState(**defaults)


class TestQualityGateBlueprintB1:
    """测试 B1：reader_pull 检查。"""

    def test_b1a_missing_reader_pull_field(self) -> None:
        """B1.a：reader_pull 缺少必需字段时拒绝。"""
        state = _make_state(
            chapter_blueprint={"reader_pull": {"opening_hook": "测试钩子"}},
        )
        with pytest.raises(GateRejectedError) as exc_info:
            quality_gate_blueprint(state)
        assert "reader_pull 缺少字段" in str(exc_info.value)

    def test_b1b_same_central_question_as_previous_chapter_rejected(self) -> None:
        state = _make_state(
            previous_central_question="测试问题",
            chapter_blueprint={
                "reader_pull": {
                    "opening_hook": "新的开场",
                    "central_question": "测试问题",
                    "question_resolution": "ongoing",
                    "ending_hook": "新的余波",
                    "hook_type": "suspense",
                    "expectation_curve": "逐步升级",
                }
            },
        )
        with pytest.raises(GateRejectedError) as exc_info:
            quality_gate_blueprint(state)
        assert "central_question 与上一章相同" in str(exc_info.value)
        assert exc_info.value.node_name == "quality_gate_blueprint"

    def test_b1b_different_central_question_is_allowed(self) -> None:
        state = _make_state(
            previous_central_question="上一章的问题",
            chapter_blueprint={
                "reader_pull": {
                    "opening_hook": "新的开场",
                    "central_question": "本章的新问题",
                    "question_resolution": "ongoing",
                    "ending_hook": "新的余波",
                    "hook_type": "suspense",
                    "expectation_curve": "逐步升级",
                }
            },
        )
        result = quality_gate_blueprint(state)
        assert result["blueprint_gate"].passed is True

    def test_b1e_three_consecutive_hook_types_rejected(self) -> None:
        state = _make_state(
            recent_hook_types=["suspense", "suspense"],
            chapter_blueprint={
                "reader_pull": {
                    "opening_hook": "新的开场",
                    "central_question": "新的问题",
                    "question_resolution": "ongoing",
                    "ending_hook": "新的余波",
                    "hook_type": "suspense",
                    "expectation_curve": "逐步升级",
                }
            },
        )
        with pytest.raises(GateRejectedError) as exc_info:
            quality_gate_blueprint(state)
        assert "连续三章相同" in str(exc_info.value)

    def test_b1e_non_consecutive_hook_type_is_allowed(self) -> None:
        state = _make_state(
            recent_hook_types=["crisis", "suspense"],
            chapter_blueprint={
                "reader_pull": {
                    "opening_hook": "新的开场",
                    "central_question": "新的问题",
                    "question_resolution": "ongoing",
                    "ending_hook": "新的余波",
                    "hook_type": "suspense",
                    "expectation_curve": "逐步升级",
                }
            },
        )
        result = quality_gate_blueprint(state)
        assert result["blueprint_gate"].passed is True

    def test_b1c_resolved_without_ending_hook(self) -> None:
        """B1.c：question_resolution=resolved 但 ending_hook 为空时拒绝。"""
        state = _make_state(
            chapter_blueprint={
                "reader_pull": {
                    "opening_hook": "测试钩子",
                    "central_question": "测试问题",
                    "question_resolution": "resolved",
                    "ending_hook": "",  # 空
                    "hook_type": "crisis",
                    "expectation_curve": "逐步升级",
                }
            },
        )

        with pytest.raises(GateRejectedError) as exc_info:
            quality_gate_blueprint(state)

        assert "ending_hook 不能为空" in str(exc_info.value)

    def test_b1d_empty_phrase_in_opening_hook(self) -> None:
        """B1.d：opening_hook 含套话时拒绝。"""
        state = _make_state(
            chapter_blueprint={
                "reader_pull": {
                    "opening_hook": "引人入胜的开篇",
                    "central_question": "测试问题",
                    "question_resolution": "ongoing",
                    "ending_hook": "悬念",
                    "hook_type": "suspense",
                    "expectation_curve": "逐步升级",
                }
            },
        )

        with pytest.raises(GateRejectedError) as exc_info:
            quality_gate_blueprint(state)

        assert "opening_hook 空泛" in str(exc_info.value)


class TestQualityGateBlueprintB5:
    """测试 B5：hook_assessment 检查。"""

    def test_b5a_weak_hook_strength(self) -> None:
        """B5.a：hook_strength=weak 时拒绝。"""
        state = _make_state(
            chapter_blueprint={
                "reader_pull": {
                    "opening_hook": "李明走进房间",
                    "central_question": "他能找到线索吗",
                    "question_resolution": "ongoing",
                    "ending_hook": "突然响起敲门声",
                    "hook_type": "suspense",
                    "expectation_curve": "逐步升级",
                }
            },
            pacing_plan={
                "hook_assessment": {
                    "strength": "weak",
                    "weakness_reason": "钩子平淡，缺乏冲击力",
                }
            },
        )

        with pytest.raises(GateRejectedError) as exc_info:
            quality_gate_blueprint(state)

        assert "钩子强度不足" in str(exc_info.value)

    def test_b5b_self_reported_streak_without_history_does_not_block(self) -> None:
        """B5.b：节奏 Agent 自报连续 3 章，但已提交章节里没有这段历史——不采信。

        它曾一票否决：真实模型长跑第 3 章被这样拒掉整章，而节奏 Agent 根本看不到
        前几章的钩子。「连续 N 章」改由 B1.e 按确定性历史执行（见下一条）。
        """
        state = _make_state(
            chapter_blueprint={
                "reader_pull": {
                    "opening_hook": "李明发现线索",
                    "central_question": "线索指向哪里",
                    "question_resolution": "ongoing",
                    "ending_hook": "线索断了",
                    "hook_type": "suspense",
                    "expectation_curve": "逐步升级",
                }
            },
            pacing_plan={
                "hook_assessment": {
                    "strength": "moderate",
                    "same_type_streak": 3,  # 模型自报连续三章
                }
            },
        )

        result = quality_gate_blueprint(state)

        assert result["blueprint_gate"].passed is True

    def test_real_history_still_blocks_a_third_same_hook(self) -> None:
        """同一条规则按真实历史执行：前两章都是悬念，本章再悬念就拒。"""
        state = _make_state(
            chapter_blueprint={
                "reader_pull": {
                    "opening_hook": "李明发现线索",
                    "central_question": "线索指向哪里",
                    "question_resolution": "ongoing",
                    "ending_hook": "线索断了",
                    "hook_type": "suspense",
                    "expectation_curve": "逐步升级",
                }
            },
            pacing_plan={"hook_assessment": {"strength": "moderate", "same_type_streak": 1}},
            recent_hook_types=["suspense", "suspense"],
        )

        with pytest.raises(GateRejectedError, match="连续"):
            quality_gate_blueprint(state)


class TestQualityGateRevisionB2:
    """测试 B2：终止条件。"""

    def test_quality_met_all_conditions_pass(self) -> None:
        """质量达标：blocker=0, major≤3, AI味无问题。"""
        state = _make_state(
            revision_round=1,
            findings=[
                {"severity": "minor", "finding_kind": "defect"},
                {"severity": "minor", "finding_kind": "defect"},
            ],
        )

        result = quality_gate_revision(state)

        assert "quality_assessment" in result
        assessment = QualityAssessment.model_validate(result["quality_assessment"])
        assert assessment.quality_met is True
        assert assessment.termination_reason == "quality_met"

    def test_quality_not_met_has_blocker(self) -> None:
        """质量未达标：有 blocker。"""
        state = _make_state(
            revision_round=1,
            findings=[
                {"severity": "blocker", "finding_kind": "defect"},
            ],
        )

        result = quality_gate_revision(state)

        # 未达标时不返回 quality_assessment（继续循环）
        assert "quality_assessment" not in result

    def test_max_rounds_termination(self) -> None:
        """放弃原因：达到最大轮数。"""
        state = _make_state(
            revision_round=3,  # 达到 MAX_ROUNDS
            findings=[
                {"severity": "blocker", "finding_kind": "defect"},
            ],
        )

        result = quality_gate_revision(state)

        assert "quality_assessment" in result
        assessment = QualityAssessment.model_validate(result["quality_assessment"])
        assert assessment.quality_met is False
        assert assessment.termination_reason == "max_rounds"


class TestQualityGateRevisionB4:
    """测试 B4：finding_kind 与 severity 正交（增补文档 4.3）。

    两个维度必须分开统计。混在一起时的具体后果见
    `test_three_flat_majors_block_quality_met`：那是本组最重要的一条。
    """

    def test_flat_blocker_blocks_quality_met_and_is_counted_separately(self) -> None:
        """flat 类 blocker 会拦住达标，且单独计数。

        原断言写成 `"quality_assessment" not in result or ...`，而前半句
        恒为真——短路后整条永远通过，测什么都绿。改成分别钉住两件事：
        拦住了（不返回 assessment），且计到了 flat 桶而不是 defect 桶。
        """
        state = _make_state(
            revision_round=1,
            findings=[
                {
                    "severity": "blocker",
                    "finding_kind": "flat",
                    "source_agent": "ai_style_detector",
                },
            ],
        )

        result = quality_gate_revision(state)

        # blocker_count == 0 是达标的前置条件，flat 类也算 blocker：
        # 「该段无法完成叙事功能」不因为它不是错误就可以放过。
        assert "quality_assessment" not in result, (
            "flat/blocker 没有拦住达标判定。它的语义是「该段无法完成叙事"
            "功能」，一条都不允许通过。"
        )
        # 未达标分支不返回 details，所以换一个能看到计数的场景验证归桶。
        counted = quality_gate_revision(
            _make_state(
                revision_round=3,  # 走 MAX_ROUNDS 退出，才拿得到 details
                findings=[
                    {"severity": "blocker", "finding_kind": "flat"},
                ],
            )
        )
        details = counted["quality_assessment"]["details"]
        assert details["flat_blocker_count"] == 1
        assert details["defect_blocker_count"] == 0, (
            "flat 被计进了 defect 桶。BLOCKER_NOT_DECREASING 用的是 "
            "defect_blocker_count——归错桶会让「平庸没有减少」被误判成"
            "「缺陷没有减少」而提前放弃。"
        )

    def test_three_flat_majors_block_quality_met(self) -> None:
        """三条 flat/major 不得判达标。

        这是拆分 major_count 的**唯一目的**。拆分前的条件是
        `major_count <= 3`，而 major_count 混着两类，所以一章
        「逻辑严密、无任何错误、但明显低于本作品既有水平」的稿子
        会带着三条 flat/major 判 QUALITY_MET 直接交给用户。
        增补文档 1.3 把平庸列为弃书主因，网关此前对它没有任何阈值。
        """
        state = _make_state(
            revision_round=1,
            findings=[
                {"severity": "major", "finding_kind": "flat"},
                {"severity": "major", "finding_kind": "flat"},
                {"severity": "major", "finding_kind": "flat"},
            ],
        )

        result = quality_gate_revision(state)

        assert "quality_assessment" not in result, (
            "三条 flat/major 判了达标。这正是拆分 major_count 前的缺陷："
            "一章无错但平庸的稿子会直接通过。"
        )

    def test_three_defect_majors_still_meet_quality(self) -> None:
        """三条 defect/major 仍然达标——缺陷类配额不许被顺手改严。

        与上一条配对：只钉「flat 被拦」不钉「defect 没变」时，把两类
        阈值一起改严也能全绿，而那会让修订循环对正常稿子跑满轮数。
        """
        state = _make_state(
            revision_round=1,
            findings=[
                {"severity": "major", "finding_kind": "defect"},
                {"severity": "major", "finding_kind": "defect"},
                {"severity": "major", "finding_kind": "defect"},
            ],
        )

        result = quality_gate_revision(state)

        assessment = QualityAssessment.model_validate(result["quality_assessment"])
        assert assessment.quality_met is True
        assert assessment.termination_reason == "quality_met"

    def test_one_flat_major_still_meets_quality(self) -> None:
        """一条 flat/major 仍达标——阈值不设成 0 是有意的。

        flat 来自 LLM 判断，本身有波动。卡到 0 会让每章都跑满修订轮数后
        以 MAX_ROUNDS 退出，QUALITY_MET 永远达不到，「达标」这个信号
        就失去意义。所以留 1 条余量，并在这里钉住。
        """
        state = _make_state(
            revision_round=1,
            findings=[{"severity": "major", "finding_kind": "flat"}],
        )

        result = quality_gate_revision(state)

        assessment = QualityAssessment.model_validate(result["quality_assessment"])
        assert assessment.quality_met is True

    def test_missing_finding_kind_counts_as_defect(self) -> None:
        """没写 finding_kind 的 Finding 按 defect 计（增补文档 4.3 的默认值）。

        为什么要钉：老数据与部分内部检查器不带这个字段。如果默认落进 flat 桶，
        既有项目的历史 Findings 会突然把章节判成平庸。
        """
        state = _make_state(
            revision_round=3,
            findings=[
                {"severity": "major"},
                {"severity": "blocker"},
            ],
        )

        details = quality_gate_revision(state)["quality_assessment"]["details"]
        assert details["defect_major_count"] == 1
        assert details["defect_blocker_count"] == 1
        assert details["flat_major_count"] == 0
        assert details["flat_blocker_count"] == 0

    def test_continue_reason_names_flat_in_log(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """被平庸拦住时，日志必须点名平庸。

        未达标分支不返回 QualityAssessment（否则 UI 会把「还在改」显示成
        「已终止」），所以 details 里那条 continue_reason 到此就被丢弃了——
        日志是它唯一的出口。查「为什么这章跑满了三轮」时只能靠这行。

        为什么点名很重要：Findings 里全是 flat 而提示写「仍存在可自动修订的
        问题」，用户会以为网关坏了。两类的下一步动作也不同——缺陷改细节，
        平庸要重写段落（规格 23.1）。
        """
        import logging

        state = _make_state(
            revision_round=1,
            findings=[
                {"severity": "major", "finding_kind": "flat"},
                {"severity": "major", "finding_kind": "flat"},
            ],
        )

        with caplog.at_level(logging.INFO, logger="novel_os.workflows.nodes"):
            result = quality_gate_revision(state)

        assert "quality_assessment" not in result
        combined = "\n".join(record.getMessage() for record in caplog.records)
        assert "存在平庸问题" in combined, (
            f"被 flat 拦住却没在日志里点名平庸，实际日志：{combined!r}"
        )

    def test_continue_reason_stays_generic_for_defects(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """缺陷类拦住时不要谎报平庸——与上一条配对。

        只钉「flat 时说平庸」时，把提示写成无条件说平庸也能通过，
        而那会把用户引向错误的下一步动作。
        """
        import logging

        state = _make_state(
            revision_round=1,
            findings=[{"severity": "blocker", "finding_kind": "defect"}],
        )

        with caplog.at_level(logging.INFO, logger="novel_os.workflows.nodes"):
            quality_gate_revision(state)

        combined = "\n".join(record.getMessage() for record in caplog.records)
        assert "存在平庸问题" not in combined, (
            "Findings 里只有缺陷类，却报成了平庸问题。"
        )
        assert "仍存在可自动修订的问题" in combined


class TestQualityGateBlueprintPass:
    """测试完整通过的情况。"""

    def test_all_checks_pass(self) -> None:
        """所有检查通过时返回 GateDecision(passed=True)。"""
        state = _make_state(
            chapter_blueprint={
                "reader_pull": {
                    "opening_hook": "李明推开门，一股血腥味扑面而来",
                    "central_question": "凶手是谁",
                    "question_resolution": "ongoing",
                    "ending_hook": "墙上血字：下一个是你",
                    "hook_type": "crisis",
                    "expectation_curve": "逐步升级",
                }
            },
            pacing_plan={
                "hook_assessment": {
                    "strength": "strong",
                    "same_type_streak": 1,
                }
            },
        )

        result = quality_gate_blueprint(state)

        assert "blueprint_gate" in result
        # GateDecision 应该是字典，不是 Pydantic 对象
        gate = result["blueprint_gate"]
        assert gate.passed is True
