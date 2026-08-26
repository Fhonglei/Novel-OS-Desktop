"""对话模式 Roundtable Crew 的服务适配，不进入章节生产图。"""

from __future__ import annotations

from typing import Any

from workflows.crews.roundtable_crew import RoundtableConclusion, RoundtableMemberSpec


class RoundtableService:
    """把对话议题路由给 Roundtable Crew，并只返回 Schema 结果。"""

    def __init__(self, crew_runner: Any) -> None:
        self._crew_runner = crew_runner

    def discuss(
        self,
        *,
        topic: str,
        context_packet: str,
        members: tuple[RoundtableMemberSpec, ...],
    ) -> RoundtableConclusion:
        result = self._crew_runner(topic=topic, context_packet=context_packet, members=members)
        raw = getattr(result, "raw", result)
        if isinstance(raw, RoundtableConclusion):
            return raw
        if isinstance(raw, str):
            import json
            raw = json.loads(raw)
        return RoundtableConclusion.model_validate(raw)
