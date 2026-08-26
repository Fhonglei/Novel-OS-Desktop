/**
 * 知识库契约（顶栏「知识库」）。与后端 `schemas/knowledge.py` 一一对应。
 *
 * ## 知识库不是设定
 *
 * 这里的每个类型都只描述**外部资料**：用户导进来的参考小说、别人的设定集、
 * 自己以前写的章节、文风样本。它们是检索材料，不是小说本体数据。
 *
 * 所以这里刻意**没有** `status: 'canon' | 'plan' | 'candidate'`，也没有
 * 「确认为设定」这类动作——外部资料永远不会成为 Canon（最高原则 17）。
 * 想把资料里的一条设定变成本作的设定，仍然要走设定那边的确认通路。
 */

/** 一个切块的状态。不带文本——列表接口不返回正文（规格 19.3）。 */
export interface KnowledgeChunk {
  chunk_id: string;
  seq: number;
  char_count: number;
  /** 切分时按字符保守估算的 token 数，不是上游返回的真实值。 */
  estimated_tokens: number;
  index_status: 'pending' | 'indexed' | 'failed';
  /** 向量化失败的中文原因。上游 413（单条超限）从这里读。 */
  index_error: string | null;
}

export interface KnowledgeDocument {
  document_id: string;
  project_id: string;
  category: string;
  title: string;
  /** 小写扩展名，不带点。 */
  source_format: string;
  byte_size: number;
  /** 去空白字符数，与章节字数同一口径。 */
  char_count: number;
  parse_status: 'pending' | 'parsed' | 'failed';
  parse_error: string | null;
  chunk_count: number;
  indexed_chunk_count: number;
  failed_chunk_count: number;
  created_at: string;
  updated_at: string;
}

export interface KnowledgeCategoryCount {
  category: string;
  label: string;
  document_count: number;
}

export interface KnowledgeOverview {
  project_id: string;
  documents: KnowledgeDocument[];
  categories: KnowledgeCategoryCount[];
  /** 已绑定的 embedding 模型 wire ID。未绑定时 null。 */
  embedding_wire_model_id: string | null;
  /** 语义检索当前是否真的可用。绑定成功不等于在工作。 */
  semantic_search_enabled: boolean;
  /** 不可用时说明是哪一项不成立。 */
  degraded_reason: string | null;
  max_input_tokens: number | null;
  max_input_tokens_is_default: boolean;
  message: string;
}

export interface KnowledgeImportResult {
  document: KnowledgeDocument;
  chunk_count: number;
  /** 解析阶段做了什么处理（去 BOM、统一 CRLF、按 GB18030 解码）。 */
  notes: string[];
  message: string;
}

export interface KnowledgeDeleteResult {
  document_id: string;
  removed_chunks: number;
  /** 原始文件删掉了没有。已被用户挪走时为 false，且不算失败。 */
  removed_file: boolean;
  message: string;
}

export interface KnowledgeReindexResult {
  indexed: number;
  failed: number;
  message: string;
}

/**
 * 检索测试命中的一条。
 *
 * `relevance` 是后端由 `distance` 换算出来的 0–1 值，**不是余弦相似度**：
 * 它只用于让几条结果之间可比较，不该当成百分比精度的语义相似度。
 * `distance` 原样带上供排查——相关度是加工后的数，距离是原始事实。
 */
export interface KnowledgeSearchHit {
  source_type: string;
  source_id: string;
  snippet: string;
  distance: number;
  relevance: number;
}

/**
 * 检索测试的结果。
 *
 * `available=false` 是「语义检索没开」，`available=true` 且 hits 为空是
 * 「检索跑了但没命中」。两者的下一步完全不同，所以不能合成一句「没有结果」。
 */
export interface KnowledgeSearchResult {
  project_id: string;
  query: string;
  available: boolean;
  unavailable_reason: string | null;
  hits: KnowledgeSearchHit[];
  message: string;
}
