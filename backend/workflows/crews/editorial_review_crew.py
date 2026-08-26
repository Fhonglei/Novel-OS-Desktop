"""Editorial Review Crew 工厂（规格 9.7）。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from crewai import Agent, Crew, Process, Task

from schemas.writing import Finding


@dataclass(frozen=True)
class EditorialMemberSpec:
    agent_id: str
    role: str
    goal: str
    backstory: str


EDITORIAL_REVIEW_MEMBERS = (
    EditorialMemberSpec("reviewer_reader", "读者视角审校", "检查驱动力与情绪共鸣。", "只依据注入的正文和 ContextPacket。"),
    EditorialMemberSpec("reviewer_professional", "专业视角审校", "检查逻辑、结构与人物一致性。", "只依据注入的正文和 ContextPacket。"),
    EditorialMemberSpec("reviewer_editor", "编辑视角审校", "检查表达、节奏与风格统一。", "只依据注入的正文和 ContextPacket。"),
)
EDITORIAL_REVIEW_MAX_ROUNDS = 2


def build_editorial_review_crew(*, llms: dict[str, Any], context: dict[str, Any]) -> Crew:
    """只装配 Crew；LLM 已由 workflow adapter 显式解析。"""
    missing = [member.agent_id for member in EDITORIAL_REVIEW_MEMBERS if member.agent_id not in llms]
    if missing:
        raise ValueError(f"Editorial Review Crew 缺少显式 LLM：{', '.join(missing)}")
    rendered = json.dumps(context, ensure_ascii=False, sort_keys=True)
    agents = []
    tasks = []
    for member in EDITORIAL_REVIEW_MEMBERS:
        agent = Agent(
            role=member.role,
            goal=member.goal,
            backstory=member.backstory,
            llm=llms[member.agent_id],
            tools=[],
            allow_delegation=False,
            max_iter=EDITORIAL_REVIEW_MAX_ROUNDS,
            verbose=False,
        )
        agents.append(agent)
        tasks.append(Task(
            description=f"{member.backstory}\n请审校以下只读输入：\n{rendered}",
            expected_output=json.dumps(Finding.model_json_schema(), ensure_ascii=False),
            agent=agent,
        ))
    return Crew(
        agents=agents,
        tasks=tasks,
        process=Process.sequential,
        memory=False,
        knowledge_sources=None,
        knowledge=None,
        cache=False,
        verbose=False,
    )
