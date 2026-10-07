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
  /** 去空白字符数。导入资料的体积，不是章节字数——章节走规格 29.3，还要排除标点。 */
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

/** 按需读取一份资料的原文，列表接口仍只返回元数据。 */
export interface KnowledgeDocumentContent {
  document_id: string;
  project_id: string;
  title: string;
  text: string;
  source_url: string | null;
}

/** 引用进入输入框供作者核对，不直接写入正文或正式设定。 */
export interface KnowledgeReference {
  title: string;
  text: string;
  source_type: string;
  source_id: string;
  document_id?: string | undefined;
  source_url?: string | null | undefined;
}

export type KnowledgeReferenceTarget = 'chat' | 'chapter' | 'chapter_reference' | 'proposal';

/**
 * 一个命名知识库（后端迁移 021）。
 *
 * ## retrieval_enabled 管的是检索范围，不是权限
 *
 * 关掉它，这个库里的资料就不出现在检索结果里；资料、切块、向量都还在，
 * 打开就恢复，不用重建索引。
 *
 * 它**不是**「防止外部资料变成设定」的那道闸门——那道闸门是后端
 * `knowledge_documents` 与 `bible_assets` 是两张独立的表（最高原则 17）。
 * 开关开着也不会让参考资料成为 Canon。
 */
export interface KnowledgeLibrary {
  library_id: string;
  project_id: string;
  name: string;
  description: string;
  /** 参与检索。关掉时这个库检索不到，但数据与索引都保留。 */
  retrieval_enabled: boolean;
  document_count: number;
  chunk_count: number;
  indexed_chunk_count: number;
  sort_order: number;
  /** 内置库不能删，只能改名与关检索。 */
  is_builtin: boolean;
  /** 这个库单独绑的 embedding 模型配置。null = 跟随全局槽位。 */
  embedding_model_config_id: string | null;
  /** 上面那个配置的 wire ID 与展示名。未绑定时都是 null。 */
  embedding_wire_model_id: string | null;
  embedding_display_name: string | null;
  /**
   * 绑定当时记下的 wire ID 与配置现在的不一致——用户原地把配置换成了
   * 另一个模型，于是这个库的向量是上一个模型算的。
   *
   * 为真时界面必须要求重建这个库的索引。不提示的表现是「检索突然全是
   * 不相关的结果」，而没有任何地方说明原因。
   */
  embedding_stale: boolean;
  created_at: string;
  updated_at: string;
}

/** 能给知识库绑的 embedding 模型候选。 */
export interface KnowledgeEmbeddingOption {
  model_config_id: string;
  /** 发给上游的 wire ID。两份配置显示名相同时，只有它能区分。 */
  wire_model_id: string;
  display_name: string;
  provider_name: string;
  /** 模型与 Provider 都启用。false 的也会列出来，但要标出来。 */
  usable: boolean;
  /** 用户自己在模型配置里声明的「这是个 embedding 模型」。只做提示不做过滤。 */
  declares_embedding: boolean;
  /** 用户声明的维度。null = 没填。 */
  dimensions: number | null;
}

export interface KnowledgeLibraryEmbeddingResult {
  library: KnowledgeLibrary;
  /** 改绑后被标成待索引的切块数。 */
  invalidated_chunks: number;
  /** 从旧 collection 清掉的向量数。 */
  removed_vectors: number;
  message: string;
}

export interface KnowledgeLibraryDeleteResult {
  library_id: string;
  /** 移到「外部资料」的资料数。删库不删资料。 */
  moved_documents: number;
  message: string;
}

export interface KnowledgeOverview {
  project_id: string;
  documents: KnowledgeDocument[];
  categories: KnowledgeCategoryCount[];
  /**
   * 命名知识库。与 `categories` 一一对应，多了名字、说明与检索开关。
   *
   * `categories` 留给既有筛选逻辑（它读的是文档上的 `category` 那一列，
   * 而那一列存的就是 `library_id`）。新代码读这个。
   */
  libraries: KnowledgeLibrary[];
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
  document_id?: string | null;
  title?: string | null;
  library_name?: string | null;
  chunk_seq?: number | null;
  source_url?: string | null;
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
  /**
   * 这次检索实际覆盖了哪些库。空数组 = 没有任何库参与检索。
   *
   * 要显示出来：用户看到「命中 0 条」时，第一件要排除的事是「是不是我把库的
   * 检索开关关了」。不给范围的话这件事看不出来。
   */
  searched_library_ids: string[];
  /** 被开关排除在外的库名。有内容时要显示。 */
  excluded_library_names: string[];
  message: string;
}
