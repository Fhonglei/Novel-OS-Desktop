export type ProviderType =
  | 'anthropic'
  | 'deepseek'
  | 'openai'
  | 'openai_compatible'
  | 'local'
  | 'custom';

export type CapabilitySlot =
  | 'conversation_reasoning'
  | 'setting_structuring'
  | 'creative_longform'
  | 'planning_reasoning'
  | 'review_reasoning'
  | 'extraction_structured'
  | 'continuity_check'
  | 'ai_style_detection'
  | 'embedding';

export type ResolvedBy = 'run_override' | 'agent_binding' | 'capability_slot';

/**
 * 这条模型配置的 wire ID 是怎么来的（迁移 013）。
 * 手填的更容易出错——一次真实故障就是用户把显示名手填进了 wire ID 位置。
 */
export type DiscoveredFrom = 'manual' | 'provider_listing';

export interface ProviderView {
  provider_id: string;
  display_name: string;
  provider_type: ProviderType;
  base_url: string;
  has_api_key: boolean;
  api_key_last4: string | null;
  enabled: boolean;
  /**
   * 这个 Provider 需不需要 API Key。本机无鉴权端点（Ollama / llama.cpp /
   * LM Studio 之类）不需要，UI 不该把它标成「缺凭据」。
   *
   * 由后端算好再下发。前端刻意**不**照着 base_url 自己判一遍：同一条判据
   * 在两种语言里各写一遍迟早分叉，而分叉那天的表现是「后端放行、前端置灰」。
   */
  requires_api_key: boolean;
  model_count: number;
  last_test_success: boolean | null;
  last_tested_at: string | null;
}

export interface ModelConfig {
  model_config_id: string;
  provider_id: string;
  /**
   * 历史字段，与 wire_model_id 同值。新代码请用 wire_model_id。
   * 迁移 013 之前它同时承担 wire ID 与展示名两种职责，而 UI 让用户手输它——
   * 用户填了人类可读的显示名，上游按字面值找不到渠道，返回 503。
   */
  model_name: string;
  /** 发给上游的精确 model ID。请求体里的 model 字段用它。 */
  wire_model_id: string;
  /** wire ID 的来源：手填 or 从上游模型列表选取。 */
  discovered_from: DiscoveredFrom;
  /** 仅供 UI 展示，永不参与请求。 */
  display_name: string | null;
  context_window: number;
  max_output_tokens: number | null;
  supports_structured: boolean;
  structured_output_mode?: 'json_schema' | 'json_object';
  completion_transport?: 'default' | 'stream';
  supports_streaming: boolean;
  supports_embedding: boolean;
  embedding_dimensions: number | null;
  price_input_per_1m: number | null;
  price_output_per_1m: number | null;
  enabled: boolean;
  /**
   * 额外请求体参数（迁移 026），按服务商文档填写、原样合并进每次请求。
   * 例：`{"thinking": {"type": "disabled"}}` 关掉默认思考——不关的话思考 token
   * 会吃掉输出额度，上游回空正文。
   */
  extra_body: Record<string, unknown> | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface CompatibilityWarning {
  kind: string;
  message: string;
}

export interface ResolvedModel {
  /** 由服务端按实际端点判定，本机兼容协议也可为 true。 */
  is_local?: boolean;
  model_config_id: string;
  /** 历史字段，与 wire_model_id 同值。 */
  model_name: string;
  /** 发给上游的精确 model ID。 */
  wire_model_id: string;
  provider_id: string;
  provider_type: ProviderType;
  base_url: string;
  api_key_ref: string | null;
  context_window: number;
  max_output_tokens: number | null;
  supports_structured: boolean;
  supports_streaming: boolean;
  supports_embedding: boolean;
  embedding_dimensions: number | null;
  price_input_per_1m: number | null;
  price_output_per_1m: number | null;
}

export interface ModelResolution {
  agent_id: string;
  capability_slot: CapabilitySlot;
  resolved_model: ResolvedModel;
  resolved_by: ResolvedBy;
  warnings: CompatibilityWarning[];
  /**
   * 该 Agent 的单次成本上限（规格 3.3）。null 表示不限。
   *
   * 超限的实际后果是「不再重试」，不是「任务失败」——已经拿到的合格产出
   * 不会因为超限被作废（详见 backend/agents/base.py 的成本闸门）。
   */
  max_cost: number | null;
  /**
   * 本次运行允许的**总尝试次数**（`agents.max_retries`，规格 3.3）。
   *
   * 是总次数，不是「首次之外再试几次」：3 意味着最多调三次上游。
   */
  max_attempts: number;
}

export interface AgentModelStatus {
  agent_id: string;
  agent_name: string;
  agent_group: string;
  capability_slot: CapabilitySlot;
  requires_structured_output: boolean;
  requires_streaming: boolean;
  /**
   * 运行限制的当前值。与 `resolution` 里那两个同源，但这里**独立给**：
   * 未绑定模型时 `resolution` 是 null，而运行限制与绑定无关——用户要能
   * 看到、能改，哪怕这个 Agent 还没绑模型。
   */
  max_cost: number | null;
  max_retries: number;
  /**
   * 有没有实现（后端 `schemas/agent_catalog.py`）。false＝只有种子行：编排图
   * 不调用它，给它绑模型不会生效。前端据此把它移出统计分母与绑定入口，
   * 判据只认这个字段，不在前端另写一份 id 清单。
   */
  implemented: boolean;
  resolution: ModelResolution | null;
  error: string | null;
}

export interface OperationReadiness {
  ready: boolean;
  requires_cloud_consent: boolean;
  issues: string[];
  issue_details?: { agent_id: string; model_config_id: string | null; message: string }[];
  consumers: { agent_id: string; model_config_id: string; wire_model_id: string; is_local: boolean }[];
}

export interface ReadinessReport {
  operations?: Record<string, OperationReadiness>;
  ready: boolean;
  unbound_required_slots: CapabilitySlot[];
  unbound_optional_slots: CapabilitySlot[];
  blocked_features: string[];
  degraded_features: string[];
  provider_issues: string[];
  /**
   * 既有槽位绑定本身的问题：绑到停用的配置、能力位与槽位不符。
   *
   * 可选而不是必填 —— 与 `requires_api_key` 那个刻意做成必填的字段不同：
   * 那个是承重的（界面按它置灰），漏填是会静默出错的 bug，值得让 tsc 拦住。
   * 这个只是展示用的列表，「空」与「没有」是同一个意思，做成必填只会逼着
   * 六个跟它无关的测试 fixture 各加一行噪音。
   */
  binding_issues?: string[];
}

export interface ConnectionTestResult {
  success: boolean;
  provider_id: string;
  model_config_id: string | null;
  latency_ms: number | null;
  request_url: string | null;
  http_status: number | null;
  error_type: string | null;
  protocol: 'messages' | 'chat/completions' | null;
  message: string;
  tested_at: string;
}

export interface ProviderCreateRequest {
  display_name: string;
  provider_type: ProviderType;
  base_url: string;
  api_key?: string;
  enabled: boolean;
}

export interface ProviderUpdateRequest {
  display_name?: string;
  base_url?: string;
  api_key?: string;
  clear_api_key?: boolean;
  enabled?: boolean;
}

export interface ModelConfigCreateRequest {
  structured_output_mode?: 'json_schema' | 'json_object';
  completion_transport?: 'default' | 'stream';
  provider_id: string;
  /**
   * 发给上游的精确 model ID，必填。
   * 填错（例如填了人类可读的显示名）会让上游返回 503「找不到渠道」。
   * 优先从「获取模型列表」的结果里选，而不是手输。
   */
  wire_model_id: string;
  /** 历史字段。缺省等于 wire_model_id；给了就必须与之相同。 */
  model_name?: string | null;
  /** 仅供 UI 展示。缺省等于 wire_model_id。 */
  display_name?: string | null;
  discovered_from?: DiscoveredFrom;
  context_window: number;
  max_output_tokens?: number | null;
  supports_structured: boolean;
  supports_streaming: boolean;
  supports_embedding: boolean;
  embedding_dimensions?: number | null;
  price_input_per_1m?: number | null;
  price_output_per_1m?: number | null;
  enabled: boolean;
  extra_body?: Record<string, unknown> | null;
}

/** 改模型配置（PATCH /api/models/{id}）。全部字段可选，只传要改的。 */
export interface ModelConfigUpdateRequest {
  structured_output_mode?: 'json_schema' | 'json_object';
  completion_transport?: 'default' | 'stream';
  wire_model_id?: string;
  display_name?: string | null;
  discovered_from?: DiscoveredFrom;
  context_window?: number;
  max_output_tokens?: number | null;
  supports_structured?: boolean;
  supports_streaming?: boolean;
  supports_embedding?: boolean;
  embedding_dimensions?: number | null;
  price_input_per_1m?: number | null;
  price_output_per_1m?: number | null;
  enabled?: boolean;
  /** `null` 表示清除。 */
  extra_body?: Record<string, unknown> | null;
}

/** 上游模型列表里的一项。这是上游真实存在的 model id。 */
export interface DiscoveredModel {
  wire_model_id: string;
  owned_by: string | null;
  /** 上游返回的原始顺序。UI 按此排序。 */
  raw_index: number;
  /** 该 wire ID 是否已在本 Provider 下建过模型配置，UI 据此去重。 */
  already_configured: boolean;
}

/**
 * 模型发现的结果。
 * 失败时也返回 200 + success=false，与连接测试同一套呈现方式：
 * 前端要展示失败原因并保留手动输入通道，而不是拿到一个 500。
 */
export interface ModelDiscoveryResult {
  success: boolean;
  provider_id: string;
  models: DiscoveredModel[];
  request_url: string | null;
  http_status: number | null;
  error_type: string | null;
  protocol: string | null;
  message: string;
  fetched_at: string;
}

export interface CapabilityBindingRequest {
  model_config_id: string | null;
  context_budget?: number | null;
}

export interface AgentBindingRequest {
  model_config_id: string | null;
}

/**
 * 改 Agent 的运行限制（`PATCH /api/agents/{agent_id}/limits`，规格 3.3）。
 *
 * 字段省略＝这一项不改。所以取消成本上限要用 `clear_max_cost`，
 * 不能传 null——否则「不改」与「取消」在线上无从区分。
 */
export interface AgentLimitsRequest {
  max_cost?: number;
  max_retries?: number;
  clear_max_cost?: boolean;
}

export interface AgentLimitsView {
  agent_id: string;
  max_cost: number | null;
  max_retries: number;
  message: string;
}

export interface CapabilityBinding {
  capability_slot: CapabilitySlot;
  model_config_id: string | null;
  context_budget: number | null;
}
