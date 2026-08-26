"""Editorial Review Crew 的 workflow 端口适配。"""

from __future__ import annotations

import json
from typing import Any

from schemas.writing import Finding
from workflows.crews.editorial_review_crew import build_editorial_review_crew
from workflows.ports import WorkflowDomainError


class EditorialReviewCrewAdapter:
    """把三视角审校收敛为单一 Editorial Review Crew 调用。"""

    def __init__(self, llm_factory: Any, crew_builder: Any = build_editorial_review_crew) -> None:
        self._llm_factory = llm_factory
        self._crew_builder = crew_builder

    def review(self, *, context: dict[str, Any], job_id: str, node_name: str) -> list[dict[str, Any]]:
        from workflows.crews.editorial_review_crew import EDITORIAL_REVIEW_MEMBERS

        llms = {
            member.agent_id: self._llm_factory(agent_id=member.agent_id, job_id=job_id)
            for member in EDITORIAL_REVIEW_MEMBERS
        }
        crew = self._crew_builder(llms=llms, context=context)
        result = crew.kickoff()
        raw = getattr(result, "raw", result)
        try:
            payload = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError) as exc:
            raise WorkflowDomainError(f"Editorial Review Crew 输出不是合法 JSON：{exc}") from exc
        if isinstance(payload, dict) and "findings" in payload:
            payload = payload["findings"]
        if not isinstance(payload, list):
            raise WorkflowDomainError("Editorial Review Crew 输出必须是 Finding 列表。")
        return [Finding.model_validate(item).model_dump(mode="json") for item in payload]
