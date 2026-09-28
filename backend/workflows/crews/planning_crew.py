"""Planning Crew 工厂（规格 9.7）。

| Crew | 所在节点 | 成员 | 最大轮数 | 收敛输出 |
| --- | --- | --- | --- | --- |
| Planning Crew | 章节规划节点 | 剧情策划、人物、世界观、连载节奏、伏笔、叙事线 | 3 | ChapterBlueprint |

## 8 条强制约束如何落实（规格 9.7，649-658 行）

| # | 约束 | 本文件的落实方式 |
| --- | --- | --- |
| 1 | 禁用 Memory | `Crew(memory=False)` 显式传，不依赖默认值 |
| 2 | 禁用 Knowledge/RAG | 不传 `knowledge_sources`，显式传 `knowledge=None` |
| 3 | 不用 Tools | 每个 Agent 显式 `tools=[]` |
| 4 | 只用 sequential | 显式 `process=Process.sequential`，不设 manager |
| 5 | Crew 不写库 | 本目录受架构守卫，导入 database 会直接测试失败 |
| 6 | LLM 必须显式注入 | `llm` 由调用方按 agent_id 解析后传入，本工厂不构造 LLM |
| 7 | 关闭遥测 | main.py 最前面设环境变量；本文件不碰遥测配置 |
| 8 | 输出过 Schema 校验 | 工厂只建 Crew；校验在 plan_chapter 节点（工厂不吞错） |

## 为什么工厂不自己解析模型

约束 6 要求「每个 Agent 的 `llm` 由本项目按 agent_id 与能力槽位解析后传入」。
解析要走 ModelResolver + SecretStore + build_provider，而这三样都是本目录的
禁止名单成员（架构守卫）。所以解析发生在 workflows 层，工厂只接收
已构造好的 LLM 实例——这正是约束 6 想要的方向：注入，不是自取。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from crewai import Agent, Crew, Process, Task
from pydantic import BaseModel, Field


class PlanningContribution(BaseModel):
    """中间成员的分析文本，最终蓝图另按完整契约校验。"""
    text: str = Field(min_length=1)


def _accept_output(llm: Any, final: bool):
    def accept(output: Any) -> None:
        if final:
            # 收敛蓝图由适配器校验，不能把非空文本直接算作蓝图成功。
            return
        raw = getattr(output, 'raw', '')
        parsed = PlanningContribution(text=raw.strip())
        callback = getattr(llm, 'accept_task_output', None)
        if callable(callback):
            callback(parsed)
    return accept

#: Planning Crew 的最大讨论轮数（规格 9.7 表格：3）。
#: CrewAI 没有「轮数」概念，用 Agent 的 max_iter 表达单个 Agent 的
#: 最大迭代次数，避免某个成员无限自我追问。
PLANNING_CREW_MAX_ROUNDS = 3


@dataclass(frozen=True)
class CrewMemberSpec:
    """一个 Crew 成员的静态定义。

    role / goal / backstory 是 CrewAI Agent 的三要素。这里只放静态描述，
    具体上下文由 Task 的 description 在 kickoff 时带入
    （规格 9.7 第 3 条：上下文只能来自 ContextPacket）。
    """

    #: 与 agents 表的 agent_id 一致，调用方按它解析 LLM。
    agent_id: str
    #: 中文角色名，与规格 9.7 表格的成员列一致。
    role: str
    #: 该成员在本次规划里要达成的目标。
    goal: str
    #: 该成员的视角与关注点。
    backstory: str


#: 规格 9.7 表格给定的 6 个成员，顺序即 sequential 的执行顺序。
#: 剧情策划先出骨架，人物与世界观校准约束，节奏与伏笔调整分布，
#: 叙事线最后收敛成 ChapterBlueprint。
PLANNING_CREW_MEMBERS: tuple[CrewMemberSpec, ...] = (
    CrewMemberSpec(
        agent_id="plot_planner",
        role="剧情策划",
        goal="产出本章的场景序列与关键情节点，保证与近纲一致。",
        backstory="你擅长把章节目标拆成可写的场景，关注冲突强度与信息释放节奏。",
    ),
    CrewMemberSpec(
        agent_id="character_keeper",
        role="人物",
        goal="校准本章出场角色的行为动机与知识状态，指出不合理处。",
        backstory="你熟记每个角色的性格与已知信息，反对任何越过其认知的行为。",
    ),
    CrewMemberSpec(
        agent_id="worldbuilding_keeper",
        role="世界观",
        goal="校准本章涉及的设定、规则与地理，指出与既有设定冲突处。",
        backstory="你守护世界规则的一致性，任何破例都必须有已确立的理由。",
    ),
    CrewMemberSpec(
        agent_id="pacing_controller",
        role="连载节奏",
        goal="确定本章在连载节奏中的位置，给出张力曲线与章末钩子建议。",
        backstory="你从读者的连载体验出发，关注单章的起伏与追读动力。",
    ),
    CrewMemberSpec(
        agent_id="foreshadow_tracker",
        role="伏笔",
        goal="确定本章要埋的伏笔与要回收的伏笔，标注回收窗口。",
        backstory="你记录所有未回收的伏笔，反对无回收计划的新伏笔。",
    ),
    CrewMemberSpec(
        agent_id="narrative_line_keeper",
        role="叙事线",
        goal="收敛前述讨论，输出结构完整的 ChapterBlueprint。",
        backstory="你负责多线叙事的推进平衡，最终把讨论结果整理成结构化蓝图。",
    ),
)


class PlanningCrewConfigError(RuntimeError):
    """Planning Crew 装配参数不合法。消息中文（规格 23.1）。"""


def build_planning_crew(
    *,
    llms: dict[str, Any],
    task_descriptions: dict[str, str],
    expected_output: str,
    members: tuple[CrewMemberSpec, ...] = PLANNING_CREW_MEMBERS,
) -> Crew:
    """装配 Planning Crew。

    Args:
        llms: agent_id → 已构造好的 LLM 实例（`NovelOSCrewLLM`）。
            必须覆盖 `members` 里的每个 agent_id——缺一个就抛异常，
            不用默认模型兜底（规格 16：找不到就阻止运行）。
        task_descriptions: agent_id → 该成员的 Task description。
            description 里应已包含 ContextPacket 渲染出的上下文
            （规格 9.7 第 3 条：上下文只能来自 ContextPacket）。
        expected_output: 最后一个成员的 expected_output 描述，
            用于引导 ChapterBlueprint 的结构。
        members: 成员定义，默认是规格 9.7 表格的 6 个。

    Returns:
        配置好的 Crew，满足规格 9.7 的 8 条约束。

    Raises:
        PlanningCrewConfigError: llms 或 task_descriptions 缺成员时。
    """
    if not members:
        raise PlanningCrewConfigError("Planning Crew 成员列表为空，无法装配。")

    missing_llms = [m.agent_id for m in members if m.agent_id not in llms]
    if missing_llms:
        raise PlanningCrewConfigError(
            f"以下成员缺少已解析的模型实例：{', '.join(missing_llms)}。"
            "规格 9.7 第 6 条要求每个 Agent 的 llm 显式注入，"
            "不得让 CrewAI 读环境变量自行选模型。"
        )

    missing_tasks = [m.agent_id for m in members if m.agent_id not in task_descriptions]
    if missing_tasks:
        raise PlanningCrewConfigError(
            f"以下成员缺少 Task 描述：{', '.join(missing_tasks)}。"
            "规格 9.7 第 3 条要求上下文由节点一次性放进 ContextPacket 后传入。"
        )

    agents: list[Agent] = []
    tasks: list[Task] = []

    for index, member in enumerate(members):
        agent = Agent(
            role=member.role,
            goal=member.goal,
            backstory=member.backstory,
            # 约束 6：显式注入调用方解析好的 LLM。
            llm=llms[member.agent_id],
            # 约束 3：不给 Tools，Agent 不能自行查库。
            tools=[],
            # 约束 4 的配套：不允许委派，编排权在 LangGraph 而非 Crew 内部。
            allow_delegation=False,
            # 约束：单个成员的最大迭代次数，对应规格 9.7 的最大轮数。
            max_iter=PLANNING_CREW_MAX_ROUNDS,
            verbose=False,
        )
        agents.append(agent)

        # 最后一个成员负责收敛输出 ChapterBlueprint，
        # 因此只有它带 expected_output 的完整结构描述。
        is_last = index == len(members) - 1
        tasks.append(
            Task(
                name=member.agent_id,
                description=task_descriptions[member.agent_id],
                expected_output=(
                    expected_output if is_last else f"{member.role}视角的分析要点。"
                ),
                agent=agent,
                callback=_accept_output(llms[member.agent_id], is_last),
            )
        )

    return Crew(
        agents=agents,
        tasks=tasks,
        # 约束 4：只用 sequential，不用 hierarchical，不设 manager。
        process=Process.sequential,
        # 约束 1：显式禁用 Memory，不依赖默认值。
        memory=False,
        # 约束 2：显式不启用 Knowledge / RAG。
        knowledge_sources=None,
        knowledge=None,
        # 不缓存工具结果（本 Crew 本来就没有工具），也不做速率控制——
        # 限流由 Provider 层统一处理。
        cache=False,
        verbose=False,
        # 规格 9.8：关掉 Crew 自己那条外发通道。它与 main.py 顶部关的 OTEL
        # 遥测是两套东西——tracing 经 `PlusAPI` 把 Task description（里面嵌着
        # ContextPacket，即用户正文与设定）成批 POST 到 CrewAI Enterprise。
        # 详细理由见 editorial_review_crew.py 同一处注释。
        tracing=False,
    )
