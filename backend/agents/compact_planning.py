"""把剧情、节奏、伏笔与设定约束合并为一次章节规划。"""

from __future__ import annotations

import json
from typing import Any

from agents.structured_workflow import StructuredWorkflowAgent
from providers.base import ModelProvider
from schemas.compact_workflow import ChapterPlanBundle


class CompactPlanningAgent(StructuredWorkflowAgent[ChapterPlanBundle]):
    def __init__(self, *, provider: ModelProvider, model_id: str, **kwargs: Any) -> None:
        super().__init__(
            agent_id="plot_planner",
            capability_slot="planning_reasoning",
            output_schema=ChapterPlanBundle,
            prompt_usage="compact",
            provider=provider,
            model_id=model_id,
            **kwargs,
        )

    def run_plan(
        self,
        *,
        context_packet: str,
        chapter_goal: str,
        job_id: str | None = None,
        node_name: str | None = None,
    ):
        return super().run(
            {
                "context_packet": context_packet,
                "chapter_goal": chapter_goal,
                "output_schema": json.dumps(self.output_schema.model_json_schema(), ensure_ascii=False),
            },
            job_id=job_id,
            node_name=node_name,
        )
