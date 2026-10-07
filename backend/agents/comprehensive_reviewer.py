"""综合审稿在一次调用中检查成稿质量、连续性、红线并提取候选事实。"""

from __future__ import annotations

import json
from typing import Any

from agents.structured_workflow import StructuredWorkflowAgent
from providers.base import ModelProvider
from schemas.compact_workflow import ComprehensiveReviewReport


class ComprehensiveReviewerAgent(StructuredWorkflowAgent[ComprehensiveReviewReport]):
    def __init__(self, *, provider: ModelProvider, model_id: str, **kwargs: Any) -> None:
        super().__init__(
            agent_id="reviewer_editor",
            capability_slot="review_reasoning",
            output_schema=ComprehensiveReviewReport,
            prompt_usage="comprehensive",
            provider=provider,
            model_id=model_id,
            **kwargs,
        )

    def run_review(
        self,
        *,
        prose_draft: str,
        context_packet: str,
        chapter_blueprint: dict[str, Any],
        chapter_id: str,
        scope_note: str | None = None,
        pacing_plan: dict[str, Any] | None = None,
        foreshadow_plan: dict[str, Any] | None = None,
        character_constraints: list[dict[str, Any]] | None = None,
        worldbuilding_constraints: list[dict[str, Any]] | None = None,
        job_id: str | None = None,
        node_name: str | None = None,
    ):
        return super().run(
            {
                "prose_draft": prose_draft,
                "context_packet": context_packet,
                "chapter_label": (
                    f"当前章节 ID：{chapter_id}；待审文本长度：{len(prose_draft)} 个字符。\n"
                    + (scope_note or "本次审稿范围为整章正文；检查完整章节并提取候选事实。")
                ),
                "chapter_blueprint": json.dumps(chapter_blueprint, ensure_ascii=False),
                "pacing_plan": json.dumps(pacing_plan or {}, ensure_ascii=False),
                "foreshadow_plan": json.dumps(foreshadow_plan or {}, ensure_ascii=False),
                "character_constraints": json.dumps(character_constraints or [], ensure_ascii=False),
                "worldbuilding_constraints": json.dumps(worldbuilding_constraints or [], ensure_ascii=False),
                "output_schema": json.dumps(self.output_schema.model_json_schema(), ensure_ascii=False),
            },
            job_id=job_id,
            node_name=node_name,
        )
