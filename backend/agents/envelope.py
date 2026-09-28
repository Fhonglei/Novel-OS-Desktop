"""Agent 输出信封（规格 17.1）。

AgentEnvelope 是 Agent 业务输出的统一审计契约。`to_agent_run_dict()` 按规格表 1
将字段映射为既有 `agent_runs` 表的插入字典；调用方只负责生成 run_id 与事务写入。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field, model_validator


class AgentRunStatus(str, Enum):
    """agent_runs.status 的受限取值。"""

    OK = "ok"
    SCHEMA_ERROR = "schema_error"
    MODEL_ERROR = "model_error"
    BLOCKED = "blocked"


class Evidence(BaseModel):
    """支撑结论的来源引用。Agent 不能凭空断言，必须指出依据。"""

    source_type: str
    source_id: str | None = None
    excerpt: str | None = None
    chapter_number: int | None = None


#: 各 Agent 自己的业务载荷类型，必须是 Pydantic BaseModel 子类。
PayloadT = TypeVar("PayloadT", bound=BaseModel)


class AgentEnvelope(BaseModel, Generic[PayloadT]):
    """所有 Agent 输出的统一信封，与 agent_runs 审计字段一一对应。"""

    #: 所属异步任务；对话同步调用可为空。
    job_id: str | None = None
    #: 图节点名；普通对话调用可为空。
    node_name: str | None = None
    #: 从 agents 注册表得到的能力槽位。
    capability_slot: str
    #: 固定 Agent 标识，用于模型解析与运行追溯。
    agent_id: str
    #: 实际渲染的 prompt 版本。
    prompt_version: str
    #: 实际使用的模型，格式为 provider/model_name。
    model_id: str
    #: 当次解析得到的配置标识；NULL 表示历史/测试调用无可反查配置。
    model_config_id: str | None = None
    #: 输入 Context 的 hash；不记录完整 prompt。
    input_packet_hash: str
    #: 已通过 Pydantic 校验的业务输出；失败时严格为 None。
    output: PayloadT | None = None
    #: 输出结论所引用的可追溯证据。
    evidence: list[Evidence] = Field(default_factory=list)
    #: Provider 返回的真实输入 token 数。
    tokens_in: int = 0
    #: Provider 返回的真实输出 token 数。
    tokens_out: int = 0
    #: Provider 返回的真实缓存 token 数。
    cached_tokens: int = 0
    #: 依据当次公开定价计算的成本；未配置价格时为 0。
    cost: float = 0.0
    #: 单次最终尝试的调用耗时。
    latency_ms: int = 0
    #: 终局运行状态。
    status: AgentRunStatus
    #: provider_* / validation_error 等可归因失败分类。
    error_type: str | None = None
    #: 面向用户和排障的中文失败详情。
    error_detail: str | None = None
    #: 0-indexed 的最终尝试序号。
    retry_count: int = 0
    #: 统一信封构造时间。
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @model_validator(mode="after")
    def output_required_when_ok(self) -> AgentEnvelope:
        """落实规格 17.5：成功必须有输出，失败必须有可归因详情。

        禁止以 status=ok + 空 output 伪造成功；三次失败后的信封也不能静默，
        否则工作流和 API 无法向用户说明是 schema 还是模型调用问题。
        """
        if self.status is AgentRunStatus.OK and self.output is None:
            raise ValueError("status 为 ok 时 output 不得为空。")
        if self.status is not AgentRunStatus.OK and self.error_detail is None:
            raise ValueError("非 ok 状态必须填写 error_detail，不允许静默失败。")
        return self

    def to_agent_run_dict(self) -> dict[str, Any]:
        """转换为 `agent_runs` 的插入字段（规格表 1 映射）。

        映射规则：
        - `model_id` 用第一个 `/` 拆为 provider 与 model_name；
        - `model_config_id` 保留当次解析结果，供历史配置与价格追溯；
        - output_payload 与 evidence 以 JSON 持久化，失败时 output_payload 为 NULL；
        - tokens_in/out/cached_tokens 映射为对应三列真实 Provider usage；
        - `cost` 保留调用当次按真实 token 计算的结果；
        - contract_version / schema_version 本轮维持既有的 "1.0"。
        """
        provider, model_name = self.model_id.split("/", 1)
        return {
            "run_id": None,  # 由独立审计写入口生成。
            "job_id": self.job_id,
            "agent_id": self.agent_id,
            "node_name": self.node_name,
            "contract_version": "1.0",
            "schema_version": "1.0",
            "prompt_version": self.prompt_version,
            "provider": provider,
            "model_name": model_name,
            "model_config_id": self.model_config_id,
            "capability_slot": self.capability_slot,
            "input_packet_hash": self.input_packet_hash,
            "output_payload": (
                json.dumps(self.output.model_dump(mode="json"), ensure_ascii=False)
                if self.output
                else None
            ),
            "evidence": json.dumps(
                [evidence.model_dump() for evidence in self.evidence],
                ensure_ascii=False,
            ),
            "input_tokens": self.tokens_in,
            "output_tokens": self.tokens_out,
            "cached_tokens": self.cached_tokens,
            "cost": self.cost,
            "latency_ms": self.latency_ms,
            "status": self.status.value,
            "error_type": self.error_type,
            "error_detail": self.error_detail,
            "retry_count": self.retry_count,
            "created_at": self.created_at.isoformat(),
        }
