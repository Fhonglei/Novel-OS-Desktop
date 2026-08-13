"""模型配置契约。

规格依据：第 3 章（模型配置系统）、第 3.1 节（能力槽位）、
第 3.2 节（模型解析优先级）、第 3.3 节（Agent 配置字段）、
第 3.4 节（模型兼容性校验）、第 26.1 节（API 清单）。
设计依据：docs/phase-0-design.md 第 5 项。

## 与设计文档的一处偏差

设计文档草案写的是 `ModelResolution.model_config: ModelConfig`。
Pydantic v2 **禁止**把 `model_config` 用作字段名——它是 BaseModel 的
配置属性（实测报 `PydanticUserError: 'model_config' cannot be used as
a model field name`）。因此该字段改名为 `resolved_model`。

字段名以 `model_` 开头本身没问题（实测 2.12.5 不告警），
但仍统一设 `protected_namespaces=()` 显式声明意图，
避免将来 Pydantic 收紧默认行为时批量报警。
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# ============================================================================
# 枚举
# ============================================================================


class CapabilitySlot(str, Enum):
    """规格 3.1 的 9 个能力槽位。

    新增槽位必须同时改：规格 3.1 表格、
    `001_initial_schema.sql` 的 CHECK 约束、`003_seed_agents.sql` 的种子行。
    """

    CONVERSATION_REASONING = "conversation_reasoning"
    SETTING_STRUCTURING = "setting_structuring"
    CREATIVE_LONGFORM = "creative_longform"
    PLANNING_REASONING = "planning_reasoning"
    REVIEW_REASONING = "review_reasoning"
    EXTRACTION_STRUCTURED = "extraction_structured"
    CONTINUITY_CHECK = "continuity_check"
    AI_STYLE_DETECTION = "ai_style_detection"
    EMBEDDING = "embedding"


#: 未绑定即阻断相关功能的必需槽位。
#:
#: `ai_style_detection` 与 `embedding` 刻意不在此列：
#: - 规格 15.2：AI 味检测未绑定模型层时降级到规则层 + 统计层，
#:   并在 UI 明确提示「模型层未启用」，禁止静默跳过。
#: - 规格 11.2：语义检索只是补充，未绑定 embedding 时标签检索仍然工作。
REQUIRED_SLOTS: frozenset[CapabilitySlot] = frozenset(
    {
        CapabilitySlot.CONVERSATION_REASONING,
        CapabilitySlot.SETTING_STRUCTURING,
        CapabilitySlot.CREATIVE_LONGFORM,
        CapabilitySlot.PLANNING_REASONING,
        CapabilitySlot.REVIEW_REASONING,
        CapabilitySlot.EXTRACTION_STRUCTURED,
        CapabilitySlot.CONTINUITY_CHECK,
    }
)

#: 可留空的槽位。与 REQUIRED_SLOTS 互补，两者并集必须覆盖全部 9 个。
OPTIONAL_SLOTS: frozenset[CapabilitySlot] = frozenset(CapabilitySlot) - REQUIRED_SLOTS


class ProviderType(str, Enum):
    """规格第 3 章支持的 Provider 类型。

    `local` 与 `custom` 是规格中的「预留」项：枚举里有，Phase 2 不实现适配器。
    """

    ANTHROPIC = "anthropic"
    DEEPSEEK = "deepseek"
    OPENAI = "openai"
    OPENAI_COMPATIBLE = "openai_compatible"
    LOCAL = "local"
    CUSTOM = "custom"


#: Phase 2 已实现适配器的类型。选了未实现的类型要给出明确中文提示，
#: 不能静默失败（规格 23.1）。
IMPLEMENTED_PROVIDER_TYPES: frozenset[ProviderType] = frozenset(
    {
        ProviderType.ANTHROPIC,
        ProviderType.DEEPSEEK,
        ProviderType.OPENAI,
        ProviderType.OPENAI_COMPATIBLE,
    }
)


class ResolvedBy(str, Enum):
    """模型是在哪一级解析出来的（规格 3.2）。

    用于日志与 UI 展示「这个模型是哪一级定的」，便于排查
    「为什么这个 Agent 用了这个模型」。
    """

    RUN_OVERRIDE = "run_override"
    AGENT_BINDING = "agent_binding"
    CAPABILITY_SLOT = "capability_slot"


# ============================================================================
# 核心模型
# ============================================================================

_BASE = ConfigDict(protected_namespaces=(), extra="forbid")


class ProviderConfig(BaseModel):
    """一个 Provider 的配置。

    注意没有 `api_key` 字段。明文 Key 绝不进入任何 Pydantic 模型——
    它只在「用户提交 → DPAPI 加密落盘」这条极短路径上以字符串形式存在，
    之后一律用 `api_key_ref` 引用（规格 19.1）。
    """

    model_config = _BASE

    provider_id: str
    display_name: str
    provider_type: ProviderType
    #: 只含协议加主机，无尾斜杠、无 `/v1`（规格 25.1.1）。
    base_url: str
    #: DPAPI 密文文件的引用键。None 表示尚未配置 Key。
    api_key_ref: str | None = None
    #: Key 的尾 4 位，仅供 UI 显示（规格 19.3）。
    api_key_last4: str | None = None
    enabled: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @property
    def has_api_key(self) -> bool:
        """UI 只显示 Key 是否已配置，不显示明文（规格第 3 章）。"""
        return self.api_key_ref is not None


class ModelConfig(BaseModel):
    """一个模型配置。

    字段对应规格第 3 章「用户必须自己配置」的清单。
    `model_name` 由用户填写，代码中不得出现任何真实模型名
    （规格最高原则 15）。
    """

    model_config = _BASE

    model_config_id: str
    provider_id: str
    model_name: str
    display_name: str | None = None
    context_window: int = Field(gt=0)
    max_output_tokens: int | None = Field(default=None, gt=0)
    supports_structured: bool = False
    supports_streaming: bool = False
    supports_embedding: bool = False
    #: 维度变化必须触发向量索引重建（规格 3.4）。
    embedding_dimensions: int | None = Field(default=None, gt=0)
    price_input_per_1m: float | None = Field(default=None, ge=0)
    price_output_per_1m: float | None = Field(default=None, ge=0)
    enabled: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None


class ResolvedModel(BaseModel):
    """解析后可直接用于调用的模型信息。

    把 Provider 与 ModelConfig 摊平成一个对象，避免调用方再查一次库。
    仍然不含明文 Key——Provider 实例化时才由 SecretStore 解密。
    """

    model_config = _BASE

    model_config_id: str
    model_name: str
    provider_id: str
    provider_type: ProviderType
    base_url: str
    api_key_ref: str | None
    context_window: int
    max_output_tokens: int | None
    supports_structured: bool
    supports_streaming: bool
    supports_embedding: bool
    embedding_dimensions: int | None
    price_input_per_1m: float | None = None
    price_output_per_1m: float | None = None


class CompatibilityWarning(BaseModel):
    """兼容性警告（规格 3.4）。

    警告不阻断运行，但必须在 UI 显示。用结构化对象而非纯字符串，
    让前端能按 kind 决定怎么呈现（例如流式不支持时置灰流式开关）。
    """

    model_config = _BASE

    kind: Literal[
        "structured_output_unsupported",
        "streaming_unsupported",
        "context_window_small",
        "embedding_dimension_changed",
        "provider_untested",
        "provider_last_test_failed",
    ]
    #: 面向用户的中文说明（规格 23.1）。
    message: str


class ModelResolution(BaseModel):
    """四级解析的结果（规格 3.2）。

    字段名 `resolved_model` 而非设计文档草案里的 `model_config`：
    后者是 Pydantic v2 的保留名，用作字段名会直接报错。
    """

    model_config = _BASE

    agent_id: str
    capability_slot: CapabilitySlot
    resolved_model: ResolvedModel
    resolved_by: ResolvedBy
    warnings: list[CompatibilityWarning] = Field(default_factory=list)

    @property
    def has_warnings(self) -> bool:
        return bool(self.warnings)


class AgentModelStatus(BaseModel):
    """单个 Agent 的模型解析状态（规格 26.1 `GET /api/agents`）。

    解析失败不抛异常，而是把失败原因放进 `error`——
    这个接口要列出**全部** Agent 及其状态，不能因为一个未绑定就整体 500。
    """

    model_config = _BASE

    agent_id: str
    agent_name: str
    agent_group: str
    capability_slot: CapabilitySlot
    requires_structured_output: bool
    requires_streaming: bool
    #: 解析成功时给出结果，失败时为 None。
    resolution: ModelResolution | None = None
    #: 解析失败的中文原因。
    error: str | None = None

    @property
    def is_ready(self) -> bool:
        return self.resolution is not None


class ReadinessReport(BaseModel):
    """整体就绪状态（规格 26.1 `GET /api/readiness`）。

    UI 用它决定哪些按钮置灰（规格 18.5：未绑定必需槽位时相关功能按钮置灰
    并提示需要先配置，不得静默失败或回退到任何内置模型）。
    """

    model_config = _BASE

    ready: bool
    unbound_required_slots: list[CapabilitySlot] = Field(default_factory=list)
    unbound_optional_slots: list[CapabilitySlot] = Field(default_factory=list)
    #: 因必需槽位未绑定而完全不可用的功能，中文描述。
    blocked_features: list[str] = Field(default_factory=list)
    #: 因可选槽位未绑定而降级运行的功能，中文描述。
    degraded_features: list[str] = Field(default_factory=list)
    #: Provider 层面的问题：未做连接测试、最近一次测试失败等。
    provider_issues: list[str] = Field(default_factory=list)


class ConnectionTestResult(BaseModel):
    """连接测试结果（规格 26.1 `POST /api/providers/{id}/test`）。

    规格 25.1.1 第 4 条：不能只探测主机可达，必须真发一次
    `POST /v1/messages` 并断言返回体里有 `content`。
    第 5 条：上游返回 404 时必须给出实际请求 URL。
    """

    model_config = _BASE

    success: bool
    provider_id: str
    #: 实际测试用的模型配置。未指定时取该 Provider 下第一个启用的模型。
    model_config_id: str | None = None
    latency_ms: int | None = None
    #: 实际请求地址。失败时尤其重要（规格 25.1.1 第 5 条）。
    request_url: str | None = None
    http_status: int | None = None
    error_type: str | None = None
    #: 面向用户的中文错误说明。
    message: str
    tested_at: datetime


# ============================================================================
# API 请求体（规格 26.1）
# ============================================================================


class ProviderCreateRequest(BaseModel):
    """新增 Provider。

    `api_key` 是**唯一**会出现明文 Key 的地方：请求体进来后立刻
    DPAPI 加密落盘，不写库、不写日志、不回传（规格 19.1）。
    """

    model_config = _BASE

    display_name: str = Field(min_length=1, max_length=100)
    provider_type: ProviderType
    #: 用户可以粘贴带 `/v1` 或尾斜杠的 URL，服务端负责规范化（规格 25.1.1）。
    base_url: str = Field(min_length=1)
    api_key: str | None = Field(default=None, repr=False)
    enabled: bool = True

    @field_validator("api_key")
    @classmethod
    def reject_blank_key(cls, value: str | None) -> str | None:
        """空白串按「未提供」处理，避免存下一个无意义的密文。"""
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class ProviderUpdateRequest(BaseModel):
    """修改 Provider。

    全部字段可选：只传要改的。`api_key` 为 None 表示不改动现有 Key，
    要清除 Key 请用 `clear_api_key=True`——否则无法区分
    「不改」与「改成空」。
    """

    model_config = _BASE

    display_name: str | None = Field(default=None, min_length=1, max_length=100)
    base_url: str | None = Field(default=None, min_length=1)
    api_key: str | None = Field(default=None, repr=False)
    clear_api_key: bool = False
    enabled: bool | None = None

    @field_validator("api_key")
    @classmethod
    def reject_blank_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class ModelConfigCreateRequest(BaseModel):
    """新增模型配置（规格 26.1 `POST /api/models`）。"""

    model_config = _BASE

    provider_id: str
    model_name: str = Field(min_length=1, max_length=200)
    display_name: str | None = None
    context_window: int = Field(gt=0)
    max_output_tokens: int | None = Field(default=None, gt=0)
    supports_structured: bool = False
    supports_streaming: bool = False
    supports_embedding: bool = False
    embedding_dimensions: int | None = Field(default=None, gt=0)
    price_input_per_1m: float | None = Field(default=None, ge=0)
    price_output_per_1m: float | None = Field(default=None, ge=0)
    enabled: bool = True


class CapabilityBindingRequest(BaseModel):
    """绑定能力槽位到模型（规格 26.1 `PUT /api/capability-bindings/{slot}`）。

    `model_config_id` 为 None 表示解除绑定。解除后相关功能必须被阻断
    并提示用户配置，不得回退到任何内置模型（规格 3.2）。
    """

    model_config = _BASE

    model_config_id: str | None = None
    #: 该槽位的上下文预算上限（规格 11.4）。
    context_budget: int | None = Field(default=None, gt=0)


class AgentBindingRequest(BaseModel):
    """Agent 级模型覆盖（规格 26.1 `PUT /api/agents/{agent_id}/binding`）。

    `model_config_id` 为 None 表示清除覆盖，回落到能力槽位绑定。
    """

    model_config = _BASE

    model_config_id: str | None = None


class ProviderView(BaseModel):
    """Provider 的对外视图。

    这是给前端的形态。**永不含明文 Key**——只有
    `has_api_key` 与 `api_key_last4`（规格第 3 章：UI 中只显示
    Key 是否已配置，不显示明文）。
    """

    model_config = _BASE

    provider_id: str
    display_name: str
    provider_type: ProviderType
    base_url: str
    has_api_key: bool
    api_key_last4: str | None
    enabled: bool
    #: 该 Provider 下的模型数量，便于 UI 展示。
    model_count: int = 0
    #: 最近一次连接测试的结论，None 表示从未测试。
    last_test_success: bool | None = None
    last_tested_at: datetime | None = None

    @classmethod
    def from_config(
        cls,
        config: ProviderConfig,
        *,
        model_count: int = 0,
        last_test_success: bool | None = None,
        last_tested_at: datetime | None = None,
    ) -> ProviderView:
        return cls(
            provider_id=config.provider_id,
            display_name=config.display_name,
            provider_type=config.provider_type,
            base_url=config.base_url,
            has_api_key=config.has_api_key,
            api_key_last4=config.api_key_last4,
            enabled=config.enabled,
            model_count=model_count,
            last_test_success=last_test_success,
            last_tested_at=last_tested_at,
        )
