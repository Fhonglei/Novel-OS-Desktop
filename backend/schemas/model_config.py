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

import json
from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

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


class DiscoveredFrom(str, Enum):
    """这条模型配置的 wire ID 是怎么来的（迁移 013）。

    手填的更容易出错——一次真实故障就是用户把显示名手填进了 wire ID 位置。
    UI 可据此对手填项给出提示。
    """

    MANUAL = "manual"
    PROVIDER_LISTING = "provider_listing"


#: 本项目自己管理、不许被 `extra_body` 覆盖的请求体字段。
#:
#: 覆盖它们会让「发出去的到底是什么」脱离配置界面：`model` 被改掉就回到了
#: 显示名与 wire ID 混用的老问题；`max_tokens` 被改掉会绕开 `_output_tokens()`
#: 的夹取；`messages` / `tools` / `response_format` 是 Agent 的契约本身。
RESERVED_EXTRA_BODY_KEYS: frozenset[str] = frozenset({
    "model", "messages", "system", "max_tokens", "max_completion_tokens",
    "stream", "stream_options", "tools", "tool_choice", "response_format",
    "temperature", "top_p", "n",
})

#: 序列化后的上限。这是给「开关思考」这类小参数用的，不是塞提示词的地方。
EXTRA_BODY_MAX_BYTES = 4096


def validate_extra_body(value: Any) -> dict[str, Any] | None:
    """校验用户填的额外请求体参数。空对象视同未填。

    Raises:
        ValueError: 不是 JSON 对象、覆盖了保留字段，或超长。文案面向用户。
    """
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("额外请求参数必须是 JSON 对象，例如 {\"thinking\": {\"type\": \"disabled\"}}。")
    if not value:
        return None
    clashes = sorted(key for key in value if str(key).lower() in RESERVED_EXTRA_BODY_KEYS)
    if clashes:
        raise ValueError(
            f"额外请求参数不能包含 {'、'.join(clashes)}：这些字段由本项目按配置生成"
            "（模型 ID、输出上限、消息、结构化输出等在各自的配置项里改）。"
        )
    size = len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
    if size > EXTRA_BODY_MAX_BYTES:
        raise ValueError(
            f"额外请求参数过长（{size} 字节，上限 {EXTRA_BODY_MAX_BYTES}）。"
            "这里只放服务商要求的小开关，不要放提示词或密钥。"
        )
    return value


class ModelConfig(BaseModel):
    """一个模型配置。

    字段对应规格第 3 章「用户必须自己配置」的清单。
    模型 ID 由用户配置，代码中不得出现任何真实模型名（规格最高原则 15）。

    ## 三个名字字段的职责（迁移 013 之后）

    | 字段 | 职责 |
    | --- | --- |
    | `wire_model_id` | **发给上游的精确 model ID**，原样进请求体。唯一真相 |
    | `display_name` | 仅供 UI 展示，永不参与请求 |
    | `model_name` | **历史字段**，与 `wire_model_id` 同值，勿在新代码中使用 |

    `model_name` 在 001 迁移里是唯一的模型标识字段，同时承担了 wire ID
    与展示名两种职责，而 UI 让用户手输它——用户填了显示名，中转站按字面值
    找不到渠道，返回 503。013 把 wire ID 拆到 `model_config_identity` 副表，
    `model_name` 就地降级。它仍然双写同值是为了兼容既有数据与查询，
    有一条测试断言两者恒等。
    """

    model_config = _BASE

    model_config_id: str
    provider_id: str
    #: 历史字段，与 `wire_model_id` 同值。新代码请用 `wire_model_id`。
    model_name: str
    #: 发给上游的精确 model ID（迁移 013）。请求体里的 model 字段用它。
    wire_model_id: str
    #: wire ID 的来源。手填 or 从上游模型列表选取。
    discovered_from: DiscoveredFrom = DiscoveredFrom.MANUAL
    display_name: str | None = None
    context_window: int = Field(gt=0)
    max_output_tokens: int | None = Field(default=None, gt=0)
    supports_structured: bool = False
    supports_streaming: bool = False
    structured_output_mode: Literal['json_schema', 'json_object'] = 'json_schema'
    completion_transport: Literal['default', 'stream'] = 'default'
    supports_embedding: bool = False
    #: 维度变化必须触发向量索引重建（规格 3.4）。
    embedding_dimensions: int | None = Field(default=None, gt=0)
    price_input_per_1m: float | None = Field(default=None, ge=0)
    price_output_per_1m: float | None = Field(default=None, ge=0)
    enabled: bool = True
    #: 用户按服务商文档填写的额外请求体参数，原样合并进每次请求（迁移 026）。
    #: 例：`{"thinking": {"type": "disabled"}}` 关掉默认思考。
    extra_body: dict[str, Any] | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class ResolvedModel(BaseModel):
    """解析后可直接用于调用的模型信息。

    把 Provider 与 ModelConfig 摊平成一个对象，避免调用方再查一次库。
    仍然不含明文 Key——Provider 实例化时才由 SecretStore 解密。
    """

    model_config = _BASE

    model_config_id: str
    #: 历史字段，与 `wire_model_id` 同值。构造上游请求请用 `wire_model_id`。
    model_name: str
    #: 发给上游的精确 model ID（迁移 013）。这是 Provider 唯一该读的字段。
    wire_model_id: str
    provider_id: str
    provider_type: ProviderType
    base_url: str
    api_key_ref: str | None
    context_window: int
    max_output_tokens: int | None
    supports_structured: bool
    supports_streaming: bool
    structured_output_mode: Literal['json_schema', 'json_object'] = 'json_schema'
    completion_transport: Literal['default', 'stream'] = 'default'
    supports_embedding: bool
    embedding_dimensions: int | None
    price_input_per_1m: float | None = None
    price_output_per_1m: float | None = None
    #: 见 `ModelConfig.extra_body`。适配器按它合并请求体。
    extra_body: dict[str, Any] | None = None

    @computed_field
    @property
    def is_local(self) -> bool:
        """协议类型不能代表数据去向，统一使用实际回环地址判断。"""
        return _is_keyless_base_url(self.base_url)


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
        # 成本上限相关（`agents.max_cost`，规格 3.3）。
        # `cost_limit_unenforceable` 比「可能超支」更要紧：它说的是防线根本不存在。
        "cost_limit_unenforceable",
        "cost_limit_likely_exceeded",
        # 模型不接受采样参数（temperature / top_p）。
        # 必须告知而不能静默：九个 Agent 的温度差异是刻意设计的，红线检测按
        # 0.1 跑与按模型默认值跑，确定性不是一个量级。丢弃的实现在
        # `providers/litellm_provider.py` 的 `drop_params`，那里有完整理由。
        "sampling_params_unsupported",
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
    #: 该 Agent 的单次成本上限（`agents.max_cost`，规格 3.3）。None 表示不限。
    #:
    #: 放在解析结果里而不是让 Agent 自己查库：架构守卫禁止 `backend/agents/`
    #: 访问数据库，上限只能像单价那样由外部组装好后传进去。
    max_cost: float | None = None
    #: 本次运行允许的**总尝试次数**（`agents.max_retries`，规格 3.3）。
    #:
    #: 语义是总次数而非「首次之外再试几次」：迁移 001 那一列的默认值 3 对应的
    #: 是现状的三次尝试。按字面理解成「重试 3 次」会静默变成四次上游调用。
    max_attempts: int = Field(default=3, ge=1)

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
    #: 运行限制的当前值（`agents.max_cost` / `max_retries`，规格 3.3）。
    #:
    #: 与 `resolution` 里那两个同源，但**这里必须独立给**：未绑定模型时
    #: `resolution` 是 None，而运行限制与绑定无关——用户在配置页要能看到、
    #: 能改，哪怕这个 Agent 还没绑模型。
    max_cost: float | None = None
    max_retries: int = 3
    #: 该 Agent 有没有实现（`schemas/agent_catalog.py`）。False 表示只有种子行：
    #: 编排图不调用它，绑模型不会生效。UI 据此把它移出「已绑定 / 总数」与绑定入口。
    implemented: bool = True
    #: 解析成功时给出结果，失败时为 None。
    resolution: ModelResolution | None = None
    #: 解析失败的中文原因。
    error: str | None = None

    @property
    def is_ready(self) -> bool:
        return self.resolution is not None


class OperationConsumer(BaseModel):
    model_config = _BASE
    agent_id: str
    model_config_id: str
    wire_model_id: str
    is_local: bool


class OperationIssue(BaseModel):
    """保留问题对应的模型和职责，供界面合并展示与定位。"""

    model_config = _BASE
    agent_id: str
    model_config_id: str | None = None
    message: str


class OperationReadiness(BaseModel):
    model_config = _BASE
    ready: bool
    requires_cloud_consent: bool
    issues: list[str] = Field(default_factory=list)
    issue_details: list[OperationIssue] = Field(default_factory=list)
    consumers: list[OperationConsumer] = Field(default_factory=list)
    # 配置声明和实际连接/结构化/章节效果是不同证据，不预先声称验证通过。
    validation_scope: str = "配置检查；连接、结构化输出与实际任务效果需分别验证。"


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
    #: 既有槽位绑定本身的问题：绑到了停用的配置、或能力位与槽位不符。
    #:
    #: 与 `provider_issues` 分开而不是合成一个列表：两者要去的页面不同
    #: （Provider 卡片 vs 任务分配页的槽位下拉），混在一处用户只知道
    #: 「有问题」，不知道该点哪里。
    binding_issues: list[str] = Field(default_factory=list)
    operations: dict[str, OperationReadiness] = Field(default_factory=dict)


class ConnectionTestResult(BaseModel):
    """连接测试结果（规格 26.1 `POST /api/providers/{id}/test`）。

    规格 25.1.1 第 4 条：不能只探测主机可达，必须真发一次
    `POST /v1/messages` 并断言返回体里有 `content`。
    第 5 条：上游返回 404 时必须给出实际请求 URL。
    """

    model_config = _BASE

    success: bool
    test_id: str | None = None
    provider_id: str
    #: 实际测试用的模型配置；直接测试 wire ID 时为空，不自动选模型。
    model_config_id: str | None = None
    latency_ms: int | None = None
    #: 实际请求地址。失败时尤其重要（规格 25.1.1 第 5 条）。
    request_url: str | None = None
    http_status: int | None = None
    error_type: str | None = None
    #: 本次测试采用的上游协议与最终路径类型，不含主机或查询参数。
    protocol: str | None = None
    #: 面向用户的中文错误说明。
    message: str
    tested_at: datetime


# ============================================================================
# API 请求体（规格 26.1）
# ============================================================================


class ConnectionTestRequest(BaseModel):
    """连接测试的请求体（`POST /api/providers/{id}/test`）。

    ## 为什么允许直接给 wire_model_id

    成熟客户端验证一个模型的流程是：填 URL 与 Key → 拉模型列表 → 选一个 →
    立刻发一次最小请求确认能用。**中间没有「先保存」这一步**。

    原先这个端点只接受 `model_config_id`，意味着用户必须先把一条还没验证过
    的配置写进库里才能测它。顺序是反的：应该先确认能用，再决定要不要留。

    所以两种都支持，`wire_model_id` 走「不保存也能测」的路径。

    ## 为什么放在 body 而不只是查询参数

    查询参数保留兼容，但 body 是首选形态。只带查询串、没有 body 的 POST 是
    安装态里唯一一种失败的调用形状，而带 body 的同类调用一直是好的；
    统一成同一种形状能消掉这个差异面。
    """

    model_config = _BASE

    #: 测一条已保存的模型配置。
    model_config_id: str | None = None
    #: 直接测一个模型 ID，不要求先保存配置。与上者二选一，本字段优先。
    wire_model_id: str | None = None
    #: 临时明文 Key：用户填了但还没保存就想测。不落库、不进日志。
    api_key: str | None = None
    #: 发哪种探测请求。`None` 表示由服务端按该模型的能力绑定推断。
    #:
    #: 需要这个字段是因为**探针类型必须与模型类型匹配**：拿聊天请求去测
    #: embedding 模型，上游回的 404 与「模型名写错」无法区分，用户会照着
    #: 错的方向排查半天。绑到 embedding 槽位的模型自然该发 embeddings。
    probe: Literal["chat", "embed"] | None = None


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
    """新增模型配置（规格 26.1 `POST /api/models`）。

    `wire_model_id` 必填且是唯一真相。`model_name` 保留为可选是为了兼容
    既有调用方，缺省时等于 `wire_model_id`——不允许两者给不同的值。
    """

    model_config = _BASE

    provider_id: str
    #: 发给上游的精确 model ID。填错（例如填了人类可读的显示名）会让上游
    #: 返回 503「找不到渠道」，这是本项目踩过的真实故障。
    wire_model_id: str = Field(min_length=1, max_length=200)
    #: 历史字段。缺省等于 wire_model_id；给了就必须与之相同。
    model_name: str | None = Field(default=None, min_length=1, max_length=200)
    #: 仅供 UI 展示。缺省等于 wire_model_id。
    display_name: str | None = None
    discovered_from: DiscoveredFrom = DiscoveredFrom.MANUAL
    context_window: int = Field(gt=0)
    max_output_tokens: int | None = Field(default=None, gt=0)
    supports_structured: bool = False
    supports_streaming: bool = False
    structured_output_mode: Literal['json_schema', 'json_object'] = 'json_schema'
    completion_transport: Literal['default', 'stream'] = 'default'
    supports_embedding: bool = False
    embedding_dimensions: int | None = Field(default=None, gt=0)
    price_input_per_1m: float | None = Field(default=None, ge=0)
    price_output_per_1m: float | None = Field(default=None, ge=0)
    enabled: bool = True
    extra_body: dict[str, Any] | None = None

    @field_validator("extra_body", mode="before")
    @classmethod
    def check_extra_body(cls, value: Any) -> dict[str, Any] | None:
        return validate_extra_body(value)

    @field_validator("model_name")
    @classmethod
    def reject_blank_model_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    def resolved_names(self) -> tuple[str, str, str]:
        """(wire_model_id, model_name, display_name) 三者的最终取值。

        Raises:
            ValueError: 显式给了 `model_name` 但与 `wire_model_id` 不同。
                两者必须同值——一列一个值会让「发给上游的到底是哪个」
                重新变成没有唯一答案的问题，那正是 013 要消除的状态。
        """
        wire = self.wire_model_id.strip()
        if self.model_name is not None and self.model_name != wire:
            raise ValueError(
                f"model_name（{self.model_name}）必须与 wire_model_id（{wire}）相同。"
                "model_name 是历史字段，已降级为 wire_model_id 的副本，"
                "请只填 wire_model_id。"
            )
        display = (self.display_name or "").strip() or wire
        return wire, wire, display


class ModelConfigUpdateRequest(BaseModel):
    """改模型配置（`PATCH /api/models/{id}`）。

    全部字段可选，只传要改的。「一个 Key 下多个模型独立启停」靠这个端点的
    `enabled` 实现——013 之前没有任何改/删模型配置的路由。
    """

    model_config = _BASE

    #: 改 wire ID 会同步改 model_name（两者恒等）。
    wire_model_id: str | None = Field(default=None, min_length=1, max_length=200)
    display_name: str | None = None
    discovered_from: DiscoveredFrom | None = None
    context_window: int | None = Field(default=None, gt=0)
    max_output_tokens: int | None = Field(default=None, gt=0)
    supports_structured: bool | None = None
    supports_streaming: bool | None = None
    structured_output_mode: Literal['json_schema', 'json_object'] | None = None
    completion_transport: Literal['default', 'stream'] | None = None
    supports_embedding: bool | None = None
    embedding_dimensions: int | None = Field(default=None, gt=0)
    price_input_per_1m: float | None = Field(default=None, ge=0)
    price_output_per_1m: float | None = Field(default=None, ge=0)
    enabled: bool | None = None
    #: 显式传 null（或空对象）表示清除。不传表示不改。
    extra_body: dict[str, Any] | None = None

    @field_validator("extra_body", mode="before")
    @classmethod
    def check_extra_body(cls, value: Any) -> dict[str, Any] | None:
        return validate_extra_body(value)


class DiscoveredModel(BaseModel):
    """上游模型列表里的一项（`POST /api/providers/{id}/models/discover`）。

    这是**上游真实存在的 model id**，与用户手填的显示名不是一回事。
    """

    model_config = _BASE

    wire_model_id: str
    owned_by: str | None = None
    #: 上游返回的原始顺序。UI 按此排序，与用户在其他客户端看到的次序一致。
    raw_index: int
    #: 该 wire ID 是否已经在本 Provider 下建过模型配置，UI 据此去重。
    already_configured: bool = False


class ModelDiscoveryResult(BaseModel):
    """模型发现的结果。

    失败时也返回 200 + `success=false`，与连接测试同一套呈现方式：
    前端要展示失败原因，而不是拿到一个 500。拉取失败不阻断手动输入通道
    （用户仍可手填 wire ID），但必须给出中文原因。
    """

    model_config = _BASE

    success: bool
    provider_id: str
    models: list[DiscoveredModel] = Field(default_factory=list)
    #: 实际请求路径，不含主机与查询参数。失败时尤其重要。
    request_url: str | None = None
    http_status: int | None = None
    error_type: str | None = None
    protocol: str | None = None
    #: 面向用户的中文说明（规格 23.1）。
    message: str
    fetched_at: datetime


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


class AgentLimitsRequest(BaseModel):
    """改单个 Agent 的运行限制（`agents.max_cost` / `max_retries`，规格 3.3）。

    两个字段都可省，省了就是「这一项不改」。所以取消成本上限不能靠传 None，
    要用 `clear_max_cost=true`——否则「不改」与「取消」在线上无从区分。
    """

    model_config = _BASE

    #: 单次运行（含全部重试）的成本上限。必须 > 0，取消请用 `clear_max_cost`。
    max_cost: float | None = Field(default=None, gt=0)
    #: 本次运行允许的**总尝试次数**，不是「首次之外再试几次」。
    max_retries: int | None = Field(default=None, ge=1, le=10)
    #: 置 true 表示取消成本上限。与 `max_cost` 互斥。
    clear_max_cost: bool = False


class AgentLimitsView(BaseModel):
    """运行限制改完之后的实际值。

    回显库里的值而不是请求里的值：两者不一致时用户该看到真正生效的那个。
    """

    model_config = _BASE

    agent_id: str
    max_cost: float | None
    max_retries: int
    message: str


def _is_keyless_base_url(base_url: str) -> bool:
    """这个地址是否属于「本来就不需要凭据」那一类。

    函数内导入：`providers.base` 会导入本模块（要用 `ProviderType` 等），
    模块顶层互相导入会成环。这条判据只在组装视图时用一次，放进函数里成本
    可以忽略，比在两处各写一遍回环判定要好 —— 两份实现分叉的那天，
    表现是「后端放行、前端置灰」，很难查。
    """
    from providers.base import is_loopback_base_url

    return is_loopback_base_url(base_url)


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
    #: 这个 Provider 需不需要 API Key。
    #:
    #: 本机无鉴权端点（Ollama / llama.cpp / LM Studio 之类）不需要，
    #: UI 不该把它标成「缺凭据」—— 那会让配置检查清单永远清不空，
    #: 而清不空的清单等于没有清单。
    #:
    #: 由后端算好再给前端，而不是让前端照着 base_url 自己判断：
    #: 同一条判据在两种语言里各写一遍，迟早会分叉，而分叉的那天
    #: 表现是「后端放行、前端置灰」，很难查。
    requires_api_key: bool = True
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
            requires_api_key=not _is_keyless_base_url(config.base_url),
            model_count=model_count,
            last_test_success=last_test_success,
            last_tested_at=last_tested_at,
        )


# ============================================================================
# 能力槽位的备用候选（迁移 015）
# ============================================================================


class FallbackCandidateView(BaseModel):
    """一个备用候选。

    ## 这不是降级链的一环

    候选**不参与模型解析**。`ModelResolver` 刻意不做 fallback，理由是静默换
    模型会让不同章节被不同模型写而用户不知情，几十章后表现为文风漂移且
    极难追查。这些候选只在「主模型调用失败」时由界面弹出，用户点了才用。

    所以这个契约里没有 `auto_switch` / `retry_automatically` 之类的字段——
    有了它，下一步就会有人把它默认打开。
    """

    model_config = _BASE

    fallback_id: str
    capability_slot: CapabilitySlot
    model_config_id: str
    #: 发给上游的 wire model ID（迁移 013 的三层拆分，取自 model_config_identity）。
    wire_model_id: str
    display_name: str | None = None
    provider_id: str
    provider_display_name: str
    #: 1 起，连续。由服务层归一化。
    priority: int
    #: 这条模型配置当前是否启用。停用的候选在闸门上不可选，但仍要显示出来——
    #: 悄悄少一个选项会让用户以为自己没登记过。
    enabled: bool
    note: str | None = None


class SlotFallbackView(BaseModel):
    """一个槽位的备用配置全貌。"""

    model_config = _BASE

    capability_slot: CapabilitySlot
    #: 主模型。未绑定时为 None——此时候选也无从谈起。
    primary_model_config_id: str | None = None
    primary_wire_model_id: str | None = None
    candidates: list[FallbackCandidateView] = Field(default_factory=list)
    #: 可用候选数（排除已停用的）。为 0 时闸门上没有可点的选项。
    usable_count: int = 0
    #: 面向用户的中文说明（规格 23.1）。
    message: str


class FallbackCreateRequest(BaseModel):
    model_config = _BASE

    model_config_id: str = Field(min_length=1, max_length=200)
    note: str | None = Field(default=None, max_length=500)


class FallbackMoveRequest(BaseModel):
    model_config = _BASE

    priority: int = Field(ge=1)
