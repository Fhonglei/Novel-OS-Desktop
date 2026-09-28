/**
 * 记忆系统契约。与 `backend/schemas/memory.py` 一一对应。
 *
 * embedding 与聊天模型分开是刻意的：它只看维度与最大输入长度，
 * 且换了它整个向量库都得重建。混进同一张模型列表会让用户绑错槽位。
 */

export interface EmbeddingModelView {
  model_config_id: string;
  /** 发给上游的精确 model ID。 */
  wire_model_id: string;
  display_name: string | null;
  provider_id: string;
  provider_display_name: string;
  provider_type: string;
  /** 用户填的向量维度。null 表示没填，此时无法校验索引一致性。 */
  embedding_dimensions: number | null;
  max_input_tokens: number | null;
  price_input_per_1m: number | null;
  supports_embedding: boolean;
}

export interface VectorIndexStatus {
  /** 恒为 false：向量库是可重建的派生索引，不是事实源（最高原则 14）。 */
  is_source_of_truth: boolean;
  available: boolean;
  backend: string;
  directory: string | null;
  /** null 表示读不到索引，与「索引里有 0 条」不同。 */
  entry_count: number | null;
  indexed_dimensions: number | null;
  pending_outbox_count: number;
  failed_outbox_count: number;
  message: string;
}

export interface KnowledgeCategory {
  key: string;
  label: string;
  count: number;
}

export interface MemorySystemStatus {
  project?: {
    project_id: string;
    project_title: string;
    indexed_count: number | null;
    pending_count: number;
    failed_count: number;
    knowledge: KnowledgeCategory[];
  } | null;
  slot_bound: boolean;
  embedding_model: EmbeddingModelView | null;
  vector_index: VectorIndexStatus;
  /** 语义检索是否**真的在工作**。绑定成功不等于在工作。 */
  semantic_search_enabled: boolean;
  degraded_reason: string | null;
  dimension_note: string | null;
  rebuild_required: boolean;
  knowledge: KnowledgeCategory[];
  /** 只含勾了「支持 embedding」的模型配置。 */
  available_models: EmbeddingModelView[];
  message: string;
}

/** 项目级向量索引重建结果。 */
export interface IndexRebuildResult {
  project_id: string;
  /** 排进队列的来源条数（已去重）。 */
  queued: number;
  /** 实际写进索引的条数。与 queued 不一定相等，所以分开报。 */
  indexed: number;
  failed: number;
  message: string;
}

export interface EmbeddingTestResult {
  success: boolean;
  model_config_id: string | null;
  wire_model_id: string | null;
  /** 实测拿到的维度。这是判断配置对不对的唯一依据。 */
  actual_dimensions: number | null;
  configured_dimensions: number | null;
  dimensions_match: boolean | null;
  latency_ms: number | null;
  request_url: string | null;
  error_type: string | null;
  message: string;
  tested_at: string;
}
