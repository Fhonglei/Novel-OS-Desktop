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
  supports_streaming: boolean;
  supports_embedding: boolean;
  embedding_dimensions: number | null;
  price_input_per_1m: number | null;
  price_output_per_1m: number | null;
  enabled: boolean;
  created_at: string | null;
  updated_at: string | null;
}

export interface CompatibilityWarning {
  kind: string;
  message: string;
}

export interface ResolvedModel {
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
}

export interface AgentModelStatus {
  agent_id: string;
  agent_name: string;
  agent_group: string;
  capability_slot: CapabilitySlot;
  requires_structured_output: boolean;
  requires_streaming: boolean;
  resolution: ModelResolution | null;
  error: string | null;
}

export interface ReadinessReport {
  ready: boolean;
  unbound_required_slots: CapabilitySlot[];
  unbound_optional_slots: CapabilitySlot[];
  blocked_features: string[];
  degraded_features: string[];
  provider_issues: string[];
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
}

/** 改模型配置（PATCH /api/models/{id}）。全部字段可选，只传要改的。 */
export interface ModelConfigUpdateRequest {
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

export interface CapabilityBinding {
  capability_slot: CapabilitySlot;
  model_config_id: string | null;
  context_budget: number | null;
}
