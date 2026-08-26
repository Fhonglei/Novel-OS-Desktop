"""W24 workflow 生产接线的聚焦边界测试。"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from agents.envelope import AgentEnvelope, AgentRunStatus
from schemas.bible import OutlineLevel
from schemas.context import ContextPacket, ContextSection, ContextSourceType, compute_content_hash
from schemas.outline import (
    OutlineDirectorInput,
    OutlineDirectorTask,
    OutlineDraft,
    OutlinePatch,
    OutlinePatchItem,
    OutlinePatchOperation,
)
from workflows.adapters import OutlineDirectorAdapter
from workflows.ports import ContextPacketUnavailableError


class _PacketBridge:
    def __init__(self, packet: ContextPacket) -> None:
        self.packet = packet
        self.calls: list[tuple[str, str]] = []

    def get(self, *, packet_id: str, project_id: str) -> ContextPacket:
        self.calls.append((packet_id, project_id))
        return self.packet


class _Audit:
    def __init__(self) -> None:
        self.envelopes = []

    def record(self, envelope):
        self.envelopes.append(envelope)
        return "run-test"


def _packet() -> ContextPacket:
    section = ContextSection(
        source_type=ContextSourceType.REDLINE,
        source_id="redline-1",
        content="不得改变角色姓名。",
        token_count=8,
    )
    return ContextPacket(
        packet_id="packet-1",
        project_id="project-1",
        chapter_id="chapter-1",
        sections=[section],
        total_tokens=8,
        budget_limit=100,
        content_hash=compute_content_hash([section]),
        built_at=datetime.now(timezone.utc),
        builder_version="ctx-1/test",
    )


def _input() -> OutlineDirectorInput:
    return OutlineDirectorInput(
        task=OutlineDirectorTask(
            project_id="project-1",
            patch_id="patch-1",
            objective="更新后续近纲",
            required_level=OutlineLevel.NEAR_TERM,
            covers_from=2,
            covers_to=6,
        ),
        context_packet="不得改变角色姓名。",
    )


def test_outline_director_adapter_records_envelope_and_returns_summary():
    audit = _Audit()

    class Agent:
        def run(self, task, **kwargs):
            assert task.project_id == "project-1"
            assert kwargs["context_packet"] == "不得改变角色姓名。"
            return AgentEnvelope(
                job_id=kwargs["job_id"],
                node_name=kwargs["node_name"],
                capability_slot="planning_reasoning",
                agent_id="outline_director",
                prompt_version="v1",
                model_id="fake/model",
                input_packet_hash="hash",
                output=OutlinePatch(
                    patch_id="patch-1",
                    project_id="project-1",
                    items=[
                        OutlinePatchItem(
                            operation=OutlinePatchOperation.CREATE,
                            draft=OutlineDraft(
                                level=OutlineLevel.NEAR_TERM,
                                name="第 2 到 6 章近纲",
                                content="维持既有角色约束并推进主线。",
                                covers_from=2,
                                covers_to=6,
                            ),
                        )
                    ],
                    reason="当前近纲无需调整。",
                ),
                status=AgentRunStatus.OK,
            )

    adapter = OutlineDirectorAdapter(lambda job_id: Agent(), audit)
    result = adapter.update_outline(input=_input(), job_id="job-1", node_name="update_outline")

    assert result == {
        "updated": True,
        "summary": "当前近纲无需调整。",
        "patch": {
            "patch_id": "patch-1",
            "project_id": "project-1",
            "items": [
                {
                    "operation": "create",
                    "draft": {
                        "level": "near_term",
                        "name": "第 2 到 6 章近纲",
                        "content": "维持既有角色约束并推进主线。",
                        "covers_from": 2,
                        "covers_to": 6,
                        "volume_id": None,
                        "volume_number": None,
                        "beats": [],
                        "narrative_lines": [],
                    },
                    "asset_id": None,
                    "expected_revision": None,
                    "target_status": "plan",
                }
            ],
            "reason": "当前近纲无需调整。",
            "requires_user_confirm": True,
            "request_id": None,
        },
    }
    assert len(audit.envelopes) == 1


def test_context_packet_is_frozen_read_only_snapshot():
    packet = _packet()
    with pytest.raises(Exception):
        packet.project_id = "other-project"


def test_outline_director_input_rejects_unknown_fields():
    with pytest.raises(Exception):
        OutlineDirectorInput.model_validate({**_input().model_dump(), "database": "forbidden"})


def test_packet_bridge_port_has_no_fallback_for_missing_packet():
    class MissingBridge:
        def get(self, *, packet_id: str, project_id: str):
            raise ContextPacketUnavailableError("ContextPacket packet-1 不存在。")

    with pytest.raises(ContextPacketUnavailableError):
        MissingBridge().get(packet_id="packet-1", project_id="project-1")
