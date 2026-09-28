"""W26 Crew 工厂与 Editorial adapter 约束测试。"""

from __future__ import annotations

import json

from crewai.tasks.task_output import TaskOutput

from workflows.crews.editorial_review_crew import (
    EDITORIAL_REVIEW_MAX_ROUNDS,
    EDITORIAL_REVIEW_MEMBERS,
    build_editorial_review_crew,
)
from workflows.crews.roundtable_crew import (
    RoundtableConclusion,
    RoundtableMemberSpec,
    build_roundtable_crew,
)
from workflows.editorial_adapter import EditorialReviewCrewAdapter
from services.roundtable_service import RoundtableService


class _Result:
    def __init__(self):
        reader_raw = json.dumps([{
            "source_agent": "reviewer_reader", "category": "style", "severity": "minor",
            "finding_kind": "flat", "description": "节奏可更紧凑。", "auto_fixable": False,
        }], ensure_ascii=False)
        self.tasks_output = [
            TaskOutput(
                name=member.agent_id, agent=member.role, description=member.goal,
                raw=reader_raw if index == 0 else "[]",
            )
            for index, member in enumerate(EDITORIAL_REVIEW_MEMBERS)
        ]
        self.raw = self.tasks_output[-1].raw


class _Crew:
    def kickoff(self):
        return _Result()


def test_editorial_adapter_validates_finding_schema_without_database_access():
    adapter = EditorialReviewCrewAdapter(
        lambda **kwargs: object(),
        crew_builder=lambda **kwargs: _Crew(),
    )
    result = adapter.review(
        context={"prose_draft": "正文", "context_packet_id": "packet", "project_id": "project"},
        job_id="job", node_name="review_editorial",
    )
    assert result[0]["finding_kind"] == "flat"


def test_editorial_crew_has_exactly_three_specified_members_and_two_round_cap():
    assert [member.agent_id for member in EDITORIAL_REVIEW_MEMBERS] == [
        "reviewer_reader", "reviewer_professional", "reviewer_editor",
    ]
    assert EDITORIAL_REVIEW_MAX_ROUNDS == 2


def test_roundtable_crew_requires_user_selected_members():
    try:
        build_roundtable_crew(llms={}, members=(), topic="讨论", context_packet="只读上下文")
    except ValueError as exc:
        assert "用户指定" in str(exc)
    else:
        raise AssertionError("Roundtable must reject empty members")


def test_roundtable_conclusion_is_strict_schema():
    result = RoundtableConclusion(conclusion="采用方案 A", action_points=["补测试"])
    assert result.conclusion == "采用方案 A"
    try:
        RoundtableConclusion.model_validate({"conclusion": "x", "unknown": True})
    except ValueError:
        pass
    else:
        raise AssertionError("RoundtableConclusion must reject unknown fields")


def test_roundtable_service_returns_schema_without_database_write():
    service = RoundtableService(
        lambda **kwargs: {"conclusion": "采用方案 A", "action_points": ["继续修订"]}
    )
    result = service.discuss(
        topic="剧情冲突如何升级", context_packet="只读 ContextPacket",
        members=(RoundtableMemberSpec("plot_planner", "剧情策划", "提出方案", "只读上下文"),),
    )
    assert result.conclusion == "采用方案 A"
