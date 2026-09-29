"""AI 编辑部面板契约（右栏 31 个 Agent 的实时状态）。

规格依据：第 7 章（Agent 职责）、第 27 章（31 个 agent_id）、18.1（右栏面板）、
3.6（运行记录字段）、23.1（空态说明原因）。

## 为什么没有「进度百分比」

一次 LLM 调用只有四态：没开始 / 在跑 / 完成 / 失败。它不上报「完成了 72%」，
所以任何百分比都是编的。编出来的进度条会让用户据此判断还要等多久，
而那个判断没有依据。

这里给的是**真实可得的信息**：
- `elapsed_ms`：从节点开始到现在，由 `jobs.updated_at` 算出，一直在走；
- `last_latency_ms`：上一次同一个 Agent 跑完用了多久，可作参照；
- 一个呼吸点表示「确实在动」（全页唯一的连续动画，ai-console §10）。

「已耗时 18.2 秒，上次 16.4 秒」比「72%」信息量大且不骗人。

## 为什么状态要分「本次任务」与「历史」

Agent 在当前任务里没跑过，和它从来没跑过，是两件事。前者可能是
Agent Router 判断本章不需要它（规格 7.4 的 agent_router），后者说明
这个能力一直没被用到。两者在界面上必须能区分。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

_DTO = ConfigDict(protected_namespaces=())

#: Agent 在当前视角下的状态。
#:
#: `idle` 与 `never_run` 分开：前者是「这次没轮到它」，
#: 后者是「它从来没被用过」。
#:
#: `unimplemented` 是第三种「没跑」：它根本没有实现，只有种子行
#: （`schemas/agent_catalog.py`）。与 `unbound` 分开——后者配个模型就能跑，
#: 前者配什么都不会跑，两者混用会让用户去配一个配了也没用的东西。
AgentActivity = Literal[
    "running", "done", "failed", "idle", "never_run", "unbound", "unimplemented",
]


class AgentCard(BaseModel):
    """一个 Agent 在编辑部面板上的一行。"""

    model_config = _DTO

    agent_id: str
    agent_name: str
    agent_group: str
    capability_slot: str
    #: 职责一句话。来自规格第 7 章的职责列。
    duty: str = ""
    activity: AgentActivity = "never_run"
    #: 正在跑哪个节点。非 running 时为 None。
    current_node: str | None = None
    #: 本次运行已耗时。**只有 running 时有值**，由 jobs.updated_at 算出。
    #: 这是真实经过的时间，不是进度估算。
    elapsed_ms: int | None = None
    #: 该 Agent 最近一次跑完的耗时，作为「大概还要多久」的参照。
    last_latency_ms: int | None = None
    #: 最近一次运行的时间。从未跑过时为 None。
    last_run_at: str | None = None
    #: 该 Agent 累计运行次数（全部项目）。
    run_count: int = 0
    #: 累计失败次数。
    failed_count: int = 0
    #: 本次任务里该 Agent 消耗的 token。没跑过时为 0。
    tokens: int = 0
    #: 当前绑定的 wire model ID。未绑定时为 None，activity 为 unbound。
    model_name: str | None = None
    #: 未绑定或出错时的中文说明。
    note: str | None = None
    #: 是否已实现。False 时 activity 恒为 unimplemented，且不在 `groups` 里。
    implemented: bool = True


class AgentGroupView(BaseModel):
    """一组 Agent。规格第 7 章分四组。"""

    model_config = _DTO

    group: str
    label: str
    agents: list[AgentCard] = Field(default_factory=list)
    running_count: int = 0


class EditorialStatus(BaseModel):
    """编辑部面板一屏所需的全部状态。"""

    model_config = _DTO

    #: **已实现**的 Agent 总数。写在响应里，UI 不必自己数。
    #:
    #: 不含 `planned_agents`：那些永远不会跑，算进分母会让「已绑定 / 总数」
    #: 永远凑不满，用户会以为有一批没配好。
    total_agents: int = 0
    #: 已绑定到可用模型的 Agent 数（同样只算已实现的）。
    bound_agents: int = 0
    running_count: int = 0
    groups: list[AgentGroupView] = Field(default_factory=list)
    #: 规格里有、代码里还没有的 Agent。单独列出，不混进 `groups`。
    planned_agents: list[AgentCard] = Field(default_factory=list)
    #: 当前正在运行的任务。没有时为 None。
    active_job_id: str | None = None
    active_job_node: str | None = None
    active_job_status: str | None = None
    #: 当前任务已耗时。没有活动任务时为 None。
    active_job_elapsed_ms: int | None = None
    message: str
