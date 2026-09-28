"""Editorial Review Crew 工厂（规格 9.7）。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from crewai import Agent, Crew, Process, Task

from schemas.writing import Finding, ReviewReport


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


def _accept_output(llm: Any, member: EditorialMemberSpec):
    def accept(output: Any) -> None:
        # 已校验成员可独立留账；未通过时交给适配器给出一致的领域错误。
        try:
            if output.name != member.agent_id or output.agent != member.role or getattr(output, 'tool_failures', None):
                return
            payload = json.loads(output.raw)
            if isinstance(payload, dict) and 'findings' in payload:
                payload = payload['findings']
            if not isinstance(payload, list):
                return
            report = ReviewReport(perspective=member.agent_id, findings=[
                Finding.model_validate({**item, 'source_agent': member.agent_id}) for item in payload
            ], summary='')
        except (TypeError, ValueError):
            return
        callback = getattr(llm, 'accept_task_output', None)
        if callable(callback):
            callback(report)
    return accept


def build_editorial_review_crew(*, llms: dict[str, Any], context: dict[str, Any]) -> Crew:
    """只装配 Crew；LLM 已由 workflow adapter 显式解析。"""
    missing = [member.agent_id for member in EDITORIAL_REVIEW_MEMBERS if member.agent_id not in llms]
    if missing:
        raise ValueError(f"Editorial Review Crew 缺少显式 LLM：{', '.join(missing)}")
    # ContextPacket 单独作为**文本块**呈现，不塞进 JSON。
    #
    # `json.dumps` 会把包里的换行压成 `\n` 转义、中文标题混在一行里，而这恰好
    # 是最需要读清楚的部分：`ContextPacket.render()` 已经按规格 11.2 的固定顺序
    # 加好了「## 红线与禁止项」这类中文小标题，正是为了让模型能区分
    # 「这是红线」和「这是前情摘要」。压成一行转义串等于把那层结构又抹掉。
    payload = {key: value for key, value in context.items() if key != "context_packet"}
    rendered = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    packet_text = str(context.get("context_packet") or "").strip()
    packet_block = f"\n\n以下是本章的设定依据（ContextPacket）：\n{packet_text}" if packet_text else ""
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
        configured_prompt = getattr(llms[member.agent_id], 'prompt_text_value', None)
        tasks.append(Task(
            # SDK 把 name 与实际执行者 role 写入 TaskOutput，来源绑定不依赖模型自报。
            name=member.agent_id,
            description=configured_prompt if isinstance(configured_prompt, str) and configured_prompt else (
                f"{member.backstory}\n请审校以下只读输入：\n{rendered}{packet_block}"
            ),
            # 必须说清要的是**数组**。
            #
            # 原本这里只给 `Finding.model_json_schema()`，那描述的是「一条」
            # 意见，而 `EditorialReviewCrewAdapter.review` 要的是列表——照着
            # 提示词老实返回单个对象的模型会被自己的校验拒掉，报
            # 「输出必须是 Finding 列表」。提示词与校验器要求不一致时，
            # 该改的是提示词：校验器的要求（一次审校产出多条意见）才是本意。
            #
            # 空数组也要明说。审校没发现问题是正常结局，不给这句话，模型会
            # 为了「填满格式」编一条无关的意见出来。
            expected_output=(
                "一个 JSON 数组，每个元素是一条审校意见，结构如下 Schema："
                f"{json.dumps(Finding.model_json_schema(), ensure_ascii=False)}"
                "。没有发现问题就返回空数组 []。除数组外不要输出其他内容。"
            ),
            agent=agent,
            callback=_accept_output(llms[member.agent_id], member),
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
        # 规格 9.8：数据不出本机。这是与 OTEL 遥测**不同**的一条外发通道——
        # main.py 顶部关的是 `CREWAI_DISABLE_TELEMETRY` 那套，而 Crew 的
        # tracing 走 `PlusAPI`，把 Task description 与 Agent 输出成批 POST 到
        # CrewAI Enterprise。本项目的 Task description 里嵌着 ContextPacket，
        # 也就是用户的正文与设定。
        #
        # 显式给 False 而不是靠默认：默认值是 None，意思是「去查环境变量与
        # 同意文件」，而那个判据是 `data.get("trace_consent", False) is not False`
        # ——文件里出现一个 null 就会被判成同意。tracing=False 是优先级最高的
        # 覆盖（`should_enable_tracing` 第一条），不经过那段判断。
        tracing=False,
    )
