/**
 * 右栏审校面板、左栏设定分类、控制台用量与归档的类型。
 *
 * 字段与后端 DTO 逐项对齐（`backend/schemas/inspector.py`、`schemas/bible.py`、
 * `schemas/jobs.py`、`schemas/project_archive.py`）。这里不做重命名或驼峰转换：
 * 两边字段名一致，排查问题时能直接用同一个名字在前后端搜。
 *
 * ## 为什么每个响应都带 message
 *
 * 这批面板最容易出的错不是取不到数，而是取到 0 条却让用户以为坏了。
 * 后端为每个空态给了一句中文说明，前端直接显示，不要自己拼
 * 「暂无数据」——那句话丢掉了「为什么没有」。
 */

// ========================================================================
// 审校意见
// ========================================================================

export type FindingSeverity = 'blocker' | 'major' | 'minor';

export interface Finding {
  finding_id: string;
  job_id: string;
  chapter_id: string | null;
  source_agent: string;
  category: string;
  severity: FindingSeverity;
  finding_kind: string;
  /** 可能为 null：不是所有意见都能定位到具体文字。 */
  span_start: number | null;
  span_end: number | null;
  description: string;
  evidence: string | null;
  suggestion: string | null;
  auto_fixable: boolean;
  resolved: boolean;
  /** 换稿后失效的历史意见，与用户已解决的状态分开。 */
  superseded_at?: string | null;
  superseded_reason?: string | null;
  revision_round: number;
  review_id?: string | null;
  review_batch_id?: string | null;
  source_candidate_id?: string | null;
  source_draft_hash?: string | null;
  created_at: string;
}

export interface FindingReviewRound {
  review_id: string;
  job_id: string;
  completed_at: string;
  review_batch_id: string | null;
  source_candidate_id: string | null;
  source_draft_hash: string | null;
  revision_round: number | null;
  checked_sources: string[];
  superseded_at: string | null;
}

export interface FindingsByChapter {
  current_draft_reviewed?: boolean;
  chapter_id: string;
  items: Finding[];
  by_severity: Record<string, number>;
  by_category: Record<string, number>;
  /** 区分「审校过没问题」与「还没审校过」。 */
  has_any_run: boolean;
  review_rounds?: FindingReviewRound[];
  message: string;
}

/** 矩阵里的一格：某严重度 × 某类别。 */
export interface FindingMatrixCell {
  severity: string;
  category: string;
  count: number;
  /**
   * `finding_kind` 与 severity 完全正交（规格增补文档 4.3），所以拆开给。
   *
   * `flat` 是「没错但完不成叙事功能」，`defect` 是「有错」——要用户做的事不一样。
   * 而 8.3 的「连续两轮 blocker 未下降」只统计 defect 类。
   */
  defect_count: number;
  flat_count: number;
  finding_ids: string[];
}

/**
 * 一个类别这一章有没有被查过。
 *
 * 计数为 0 有两种含义：「查过、没问题」与「根本没查」。只看数字会把后者显示成
 * 前者——那是凭空捏造的结论。`checked` 就是用来分开这两件事的。
 */
export interface FindingCategoryStatus {
  category: string;
  checked: boolean;
  /** 没查过的原因，直接显示。checked 为真时是 null。 */
  reason: string | null;
  scope_note?: string | null;
}

/** 章节维度状态矩阵。刻意不含任何分数（规格 17.2）。 */
export interface ChapterFindingMatrix {
  current_draft_reviewed?: boolean;
  chapter_id: string;
  /** 只含非空格子；空格由前端按 severities × categories 补全。 */
  cells: FindingMatrixCell[];
  severities: string[];
  categories: string[];
  category_status: FindingCategoryStatus[];
  has_any_run: boolean;
  message: string;
}

export interface ReviewPerspective {
  agent_id: string;
  label: string;
  has_run: boolean;
  items: Finding[];
}

export interface ThreePerspectiveReview {
  current_draft_reviewed?: boolean;
  chapter_id: string;
  perspectives: ReviewPerspective[];
  message: string;
}

export interface AiStyleFindings {
  chapter_id: string;
  items: Finding[];
  auto_fixable_count: number;
  /** false 表示 ai_style_detection 槽位未绑定，当前是降级状态。 */
  slot_bound: boolean;
  message: string;
}

// ========================================================================
// 伏笔
// ========================================================================

export interface ForeshadowReminder {
  asset_id: string;
  name: string;
  summary: string | null;
  state: string;
  hint_description: string | null;
  payoff_description: string | null;
  planted_in_chapter: number | null;
  expected_payoff_chapter: number | null;
  is_visible_to_reader: boolean;
  status: string;
  /** 距到期还有几章；负数表示已过期；null 表示没设预期回收章。 */
  chapters_until_due: number | null;
  is_overdue: boolean;
}

export interface ForeshadowReminders {
  project_id: string;
  current_chapter: number;
  lookahead: number;
  items: ForeshadowReminder[];
  overdue_count: number;
  message: string;
}

// ========================================================================
// 叙事线
// ========================================================================

export interface NarrativeLineStallAlert {
  line_asset_id: string;
  title: string;
  last_active_chapter: number | null;
  current_chapter: number;
  stall_threshold: number;
  inactive_chapters: number;
  state: string;
  message: string;
  suggested_action: string;
}

export interface NarrativeLineHealthReport {
  project_id: string;
  current_chapter: number;
  alerts: NarrativeLineStallAlert[];
  message: string;
}

// ========================================================================
// 故事健康
// ========================================================================

export interface ChapterMetric {
  chapter_number: number;
  title: string;
  word_count: number;
  scene_count: number | null;
  has_hook: boolean | null;
  sentence_len_variance: number | null;
  paragraph_len_variance: number | null;
  idiom_density: number | null;
  repeated_pattern_count: number | null;
  vocabulary_richness: number | null;
  style_deviation: number | null;
  computed_at: string | null;
}

export interface StoryHealthReport {
  project_id: string;
  /** 恒为 false：这些数字是数出来的，不是模型评的。 */
  is_model_generated: boolean;
  open_conflicts: number;
  open_blocker_conflicts: number;
  committed_chapters: number;
  total_chapters: number;
  committed_words: number;
  active_assertions: number;
  pending_proposals: number;
  unresolved_findings: Record<string, number>;
  stalled_line_count: number;
  overdue_foreshadow_count: number;
  recent_metrics: ChapterMetric[];
  attention_items: string[];
  message: string;
}

// ========================================================================
// 设定库命名一致性（后端 schemas/inspector.py 的 NamingConsistencyReport）
// ========================================================================

export type NamingIssueKind = 'duplicate_primary_name' | 'alias_shadows_primary_name' | 'ambiguous_alias';

export interface NamingAssetRef {
  asset_id: string;
  asset_type: string;
  asset_type_label: string;
  name: string;
  status: string;
}

export interface NamingIssue {
  kind: NamingIssueKind;
  kind_label: string;
  /** 应被替换或处理的写法。 */
  original: string;
  /** 建议统一到的写法。 */
  normalized: string;
  reason: string;
  suggestion: string;
  assets: NamingAssetRef[];
}

export interface NamingTypeCount {
  asset_type: string;
  asset_type_label: string;
  count: number;
}

export interface NamingConsistencyReport {
  project_id: string;
  /** 恒为 false：按设定库字段比对，没有模型参与。 */
  is_model_generated: boolean;
  /** 为 0 时 issues 必为空，但那是「没有可比对的名字」，不是「通过」。 */
  checked_asset_count: number;
  checked_by_type: NamingTypeCount[];
  skipped_candidate_count: number;
  issues: NamingIssue[];
  scope_note: string;
  message: string;
}

// ========================================================================
// 上下文来源
// ========================================================================

export interface ContextPacketSummary {
  packet_id: string;
  project_id: string;
  chapter_id: string | null;
  job_id: string | null;
  total_tokens: number;
  budget_limit: number | null;
  section_count: number;
  truncated_count: number;
  content_hash: string;
  builder_version: string;
  built_at: string;
}

export interface SourceTypeBreakdown {
  source_type: string;
  label: string;
  order: number;
  section_count: number;
  token_count: number;
  truncated_count: number;
  /** 这一类不允许被预算裁剪（规格 11.2）。 */
  untrimmable: boolean;
}

// ========================================================================
// token 用量
// ========================================================================

export interface UsageByAgent {
  agent_id: string;
  capability_slot: string;
  model_name: string | null;
  run_count: number;
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number;
  cost: number;
  failed_runs: number;
  avg_latency_ms: number;
  last_run_at: string | null;
}

export interface UsageByDay {
  day: string;
  run_count: number;
  input_tokens: number;
  output_tokens: number;
  cost: number;
}

export interface UsageRun {
  run_id: string;
  job_id: string | null;
  project_id: string | null;
  agent_id: string;
  node_name: string | null;
  capability_slot: string;
  provider: string;
  model_name: string;
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number;
  cost: number;
  latency_ms: number | null;
  status: string;
  error_type: string | null;
  error_detail: string | null;
  retry_count: number;
  created_at: string;
}

export interface UsageSummary {
  project_id: string | null;
  run_count: number;
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number;
  total_tokens: number;
  cost: number;
  retry_count: number;
  failed_runs: number;
  runs_without_cost: number;
  /** true 表示金额被低估：有调用没配价格。必须显示出来。 */
  cost_is_partial: boolean;
  first_run_at: string | null;
  last_run_at: string | null;
  by_agent: UsageByAgent[];
  by_day: UsageByDay[];
  recent_runs: UsageRun[];
  message: string;
}

// ========================================================================
// 创作日志
// ========================================================================

/**
 * `agent_runs.status` 的四态（迁移 002 的 CHECK 约束）。
 *
 * 设计稿上创作日志那一列全是绿对勾，实际有四种。`schema_error` 与
 * `model_error` 对用户意味着完全不同的下一步：前者是模型回了东西但不合契约
 * （重试或改 prompt），后者是调用本身失败（看网络与配置）。
 */
export type RunStatus = 'ok' | 'schema_error' | 'model_error' | 'blocked';

/**
 * 创作日志的一条。
 *
 * 字段照抄后端 `schemas/inspector.py` 的 `ActivityLogEntry`。**没有**
 * 「发现 1 条可回收伏笔」这类结论字段：那出自 Agent 的结构化输出，
 * 而列表接口不返回它（规格 19.3）。
 */
export interface ActivityLogEntry {
  prompt_version?: string | null;
  run_id: string;
  job_id: string;
  job_type: string | null;
  agent_id: string;
  /** Agent 中文名。取不到时后端已回落为 agent_id，前端不必再判空。 */
  agent_name: string;
  agent_group: string | null;
  agent_group_label: string | null;
  node_name: string | null;
  capability_slot: string;
  /** 实际发给上游的 wire model ID。 */
  model_name: string;
  provider: string;
  status: RunStatus | string;
  status_label: string;
  succeeded: boolean;
  latency_ms: number | null;
  input_tokens: number;
  output_tokens: number;
  cost: number;
  retry_count: number;
  error_type: string | null;
  error_detail: string | null;
  created_at: string;
}

export interface ActivityLog {
  chapter_id: string;
  entries: ActivityLogEntry[];
  /** 各状态的**总**条数，不受 limit 影响。筛选器上的数字用它。 */
  counts_by_status: Record<string, number>;
  total_count: number;
  /** 列表被截断了。不显示的话用户会以为这就是全部。 */
  truncated: boolean;
  message: string;
}

/**
 * 一次任务的节点执行时间线（`GET /api/jobs/{id}/node-events`）。
 *
 * `entries` 复用 ActivityLogEntry（后端同一张 `agent_runs`、同一批 JOIN），
 * 但方向相反：创作日志倒序（最近的在上），时间线**正序**（从头到尾）。
 *
 * 只有已发生的调用。后端没有「计划节点清单」，所以没有「等待中」的行——
 * 设计稿画的 wait 态在真实数据下不存在，正在跑的节点靠 `current_node` 画。
 */
export interface JobNodeEvents {
  job_id: string;
  job_type: string;
  job_status: string;
  current_node: string | null;
  entries: ActivityLogEntry[];
  total_count: number;
  truncated: boolean;
  message: string;
}

// ========================================================================
// 后台任务
// ========================================================================

export type JobStatus =
  | 'pending' | 'running' | 'paused' | 'awaiting_user'
  | 'completed' | 'failed' | 'cancelled';

export interface JobView {
  job_id: string;
  project_id: string;
  chapter_id: string | null;
  /** 列表查询补充的展示信息，兼容单条任务与较早的响应。 */
  project_title?: string | null;
  chapter_title?: string | null;
  chapter_number?: number | null;
  job_type: string;
  status: JobStatus;
  current_node: string | null;
  thread_id: string;
  progress_note: string | null;
  error_type: string | null;
  error_detail: string | null;
  tokens_used: number;
  cost_used: number;
  revision_round: number;
  created_at: string;
  updated_at: string;
  finished_at: string | null;
}

export interface JobListResponse {
  items: JobView[];
  total: number;
  limit: number;
  offset: number;
}

// ========================================================================
// 设定资产（左栏分类）
// ========================================================================

export type AssetStatus = 'canon' | 'plan' | 'candidate';

export interface AssetView {
  asset_id: string;
  project_id: string;
  asset_type: string;
  name: string;
  summary: string | null;
  payload: Record<string, unknown>;
  status: AssetStatus;
  lifecycle: string;
  proposed_by_agent: string | null;
  proposed_in_run: string | null;
  canon_since_chapter: number | null;
  tags: string[];
  created_at: string | null;
  updated_at: string | null;
  allowed_transitions: AssetStatus[];
  /** 是否会进入生成上下文（规格 10.1 表格第 4 列）。 */
  affects_generation: boolean;
}

/**
 * 一类资产的三层计数（后端 `AssetTypeSummary`）。
 *
 * 设定页左栏的八个分类徽标用它。三层分开给而不是给一个总数：
 * `candidate_count` 是待办件数，它和「已有多少条正式设定」是两件事，
 * 合成一个数字之后用户就看不出「有东西等我确认」（最高原则 17）。
 */
export interface AssetTypeSummary {
  asset_type: string;
  label: string;
  canon_count: number;
  plan_count: number;
  candidate_count: number;
}

/**
 * 一条没能存下的提取结果（后端 `ExtractionSkip`）。
 *
 * 带上已抽到的 `payload`：丢掉它们，用户就得自己重读一遍正文；带回来，
 * 他可以照着手动表单补完缺的那一格。
 */
export interface ExtractionSkip {
  asset_type: string;
  name: string;
  /** 为什么没存下。中文，说得出缺什么。 */
  reason: string;
  payload: Record<string, unknown>;
}

/**
 * 从正文提取设定的结果（后端 `ExtractionResult`）。
 *
 * `created` 与 `skipped` 一起返回，**部分成功是正常结果**：提案阶段不校验
 * payload，落库时才校验，所以「抽出 5 条、存下 3 条」是常态。前端要把两组
 * 都显示出来——只显示成功的那几条，用户不知道正文里还有东西没进来。
 */
export interface ExtractionResult {
  chapter_id: string;
  chapter_number: number;
  /** 存下的提案。全部是 candidate，等用户逐条确认。 */
  created: AssetView[];
  skipped: ExtractionSkip[];
  /** 抽取时的疑问。有疑问要问，不替用户填默认值（规格 4.5）。 */
  open_questions: string[];
  message: string;
}

/** 一条设定的变更历史（后端 `AssetHistoryEntry`）。设定详情的「出处」用它。 */
export interface AssetHistoryEntry {
  history_id: string;
  change_type: 'create' | 'update' | 'status_change' | 'delete';
  old_status: AssetStatus | null;
  new_status: AssetStatus | null;
  changed_by: 'user' | 'state_manager' | 'import';
  reason: string | null;
  chapter_id: string | null;
  changed_at: string;
  payload_changed: boolean;
}

export interface OutlineProjection {
  outline_id?: string;
  asset_id?: string;
  level: string;
  status: string;
  volume_id?: string | null;
  chapter_id?: string | null;
  covers_from?: number | null;
  covers_to?: number | null;
  content?: string | null;
  payload?: string | Record<string, unknown> | null;
  title?: string | null;
  summary?: string | null;
  chapter_from?: number | null;
  chapter_to?: number | null;
  [key: string]: unknown;
}

export interface OutlineQueryResponse {
  project_id: string;
  outlines: OutlineProjection[];
  by_level: Record<string, OutlineProjection[]>;
  message: string;
}

// ========================================================================
// 导出 / 导入 / 还原点
// ========================================================================

export interface ProjectExportResult {
  /** 导出文件的绝对路径。导入时必须原样回传（后端只接受导出目录内的路径）。 */
  path: string;
  archive_id: string;
  bytes: number;
  table_counts: Record<string, number>;
  content_digest: string;
}

export interface ArchiveManifest {
  format: string;
  format_version: number;
  created_at: string;
  app_version: string;
  project_id: string;
  project_title: string;
  archive_id: string;
  table_counts: Record<string, number>;
  content_digest: string;
  optional_entities: string[];
  excluded_entities: Record<string, string>;
}

export interface InspectArchiveResult {
  manifest: ArchiveManifest;
  message: string;
}

export interface UploadArchiveResult extends InspectArchiveResult {
  upload_id: string;
  bytes: number;
  expires_at: string;
}

export interface ProjectImportResult {
  project_id: string;
  title: string;
  imported_counts: Record<string, number>;
}

export interface RestorePoint {
  backup_id: string;
  created_at: string;
  label: string;
  filename: string;
  bytes: number;
  sha256: string;
  integrity_check: string;
}

export interface RestoreResult {
  message: string;
  [key: string]: unknown;
}

export interface VerifyResult {
  backup_id?: string;
  integrity_check?: string;
  [key: string]: unknown;
}
