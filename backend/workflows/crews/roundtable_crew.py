"""对话模式 Roundtable Crew 工厂（规格 9.7）。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from crewai import Agent, Crew, Process, Task
from pydantic import BaseModel, ConfigDict, Field


class RoundtableConclusion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conclusion: str = Field(min_length=1, max_length=10000)
    action_points: list[str] = Field(default_factory=list)
    unresolved_questions: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class RoundtableMemberSpec:
    agent_id: str
    role: str
    goal: str
    backstory: str


ROUNDTABLE_MAX_ROUNDS = 3


def build_roundtable_crew(*, llms: dict[str, Any], members: tuple[RoundtableMemberSpec, ...], topic: str, context_packet: str) -> Crew:
    """按用户指定成员装配对话 Crew，不拥有 LangGraph 编排权。"""
    if not members:
        raise ValueError("Roundtable Crew 至少需要一名用户指定的 Agent。")
    missing = [member.agent_id for member in members if member.agent_id not in llms]
    if missing:
        raise ValueError(f"Roundtable Crew 缺少显式 LLM：{', '.join(missing)}")
    shared = json.dumps({"topic": topic, "context_packet": context_packet}, ensure_ascii=False)
    agents = []
    tasks = []
    for index, member in enumerate(members):
        agent = Agent(
            role=member.role,
            goal=member.goal,
            backstory=member.backstory,
            llm=llms[member.agent_id],
            tools=[],
            allow_delegation=False,
            max_iter=ROUNDTABLE_MAX_ROUNDS,
            verbose=False,
        )
        agents.append(agent)
        tasks.append(Task(
            description=f"只依据以下输入参与圆桌讨论：{shared}",
            expected_output=(
                "最终成员必须输出 RoundtableConclusion JSON："
                + json.dumps(RoundtableConclusion.model_json_schema(), ensure_ascii=False)
                if index == len(members) - 1 else "一份结构化讨论意见。"
            ),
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
        # 规格 9.8：关掉 Crew 经 `PlusAPI` 的 tracing 外发。圆桌的 Task
        # description 里同样嵌着用户的设定与讨论内容。
        # 详细理由见 editorial_review_crew.py 同一处注释。
        tracing=False,
    )
