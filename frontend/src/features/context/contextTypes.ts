/**
 * 上下文契约的前端类型（ctx-3）。
 *
 * 与后端 `schemas/context.py` 一一对应。字段名不能改：后端 `_DTO` 设了
 * `extra="forbid"`，写错一个名字不会静默忽略，但反过来前端漏掉一个字段
 * 会让「为什么这条没进上下文」永远显示不出来。
 */

/** 未注入或被截断的原因。每一种都要有对应中文文案。 */
export type ExcludedReason =
  | 'budget_exceeded'
  | 'max_tokens_per_entry'
  | 'disabled'
  | 'not_configured'
  | 'no_data'
  | 'unverified_summary'
  | 'stale_summary'
  | 'deferred_phase'
  | 'disabled_by_user';

export const SOURCE_TYPE_LABELS: Record<string, string> = {
  redline: '红线与禁止项', chapter_goal: '章节目标', lorebook_tagged: '标签提醒',
  lorebook_always_on: '常驻提醒', character_canon: '人物设定', world_rule: '世界规则',
  foreshadow_due: '伏笔', narrative_line: '叙事线', rolling_summary: '前情证据与正文',
  semantic_search: '语义检索补充', external_reference: '本章外部参考（非正式事实）',
};

/**
 * 原因的中文文案。
 *
 * 每条都要说清「发生了什么」和「可以怎么做」（规格 23.1），
 * 不能只把枚举值翻译成中文。
 */
export const EXCLUDED_REASON_TEXT: Record<ExcludedReason, string> = {
  budget_exceeded: '超出本次预算，被裁掉了。想让它进去就提高该槽位的上下文预算，或减少引用。',
  max_tokens_per_entry: '超过这条自身的 token 上限。改这条记录的 max_tokens 才会全进。',
  disabled: '这条被禁用了，所以没注入。',
  not_configured: '相关槽位还没绑定模型，这类内容当前不参与组装。',
  no_data: '项目里没有这类数据。如果你确认写过，可能是摘要任务没跑或失败了。',
  unverified_summary: '这份摘要还没有原文证据，本次未使用。请检查前情摘要并重新生成。',
  stale_summary: '正文或摘要已变化，旧证据不再适用。请重新生成摘要后再写下一章。',
  deferred_phase: '这块功能还没做，本次不参与组装。',
  disabled_by_user: '你关掉了这一类，所以没注入。',
};

/** 预算是哪一级定的。 */
export type BudgetSource = 'explicit' | 'capability_slot' | 'model_window' | 'fallback';

export const BUDGET_SOURCE_TEXT: Record<BudgetSource, string> = {
  explicit: '本次调用直接指定',
  capability_slot: '按能力槽位的上下文预算',
  model_window: '从模型上下文窗口推算',
  fallback: '没有任何配置依据，用了保守兜底值',
};

export interface BudgetPlan {
  budget_limit: number;
  source: BudgetSource;
  capability_slot: string | null;
  model_context_window: number | null;
  /** 后端给的中文说明，直接显示，不要在前端重写一份。 */
  note: string;
}

export interface TruncatedSource {
  source_type: string;
  source_id: string | null;
  label: string | null;
  reason: ExcludedReason;
  dropped_tokens: number;
  /** true 表示整条丢弃，false 表示只截了尾部、仍有部分注入。 */
  dropped_entirely: boolean;
}

export interface SourceManifestEntry {
  source_type: string;
  source_id: string | null;
  label: string | null;
  status: 'canon' | 'plan' | 'reference' | 'instruction' | null;
  original_tokens: number;
  injected: boolean;
  section_index: number | null;
  excluded_reason: ExcludedReason | null;
  /**
   * 这条原因的中文说明：发生了什么、可以怎么做（规格 23.1）。
   *
   * `excluded_reason` 只有四个字面量，同一个 `no_data` 背后可能是
   * 「这一章还没写目标」，也可能是「索引里有几条已经过期、重建一次能清掉」——
   * 用户要做的事完全不同。后端一直在算这段文字，之前没有字段带出来。
   */
  excluded_detail: string | null;
}

export interface ContextSection {
  source_type: string;
  source_id: string | null;
  content: string;
  token_count: number;
  status: 'canon' | 'plan' | 'reference' | 'instruction';
  group_priority: number;
  /** 被尾部截断过。UI 要能告诉用户「这段不完整」。 */
  truncated: boolean;
}

export interface ContextPacketDetail {
  packet_id: string;
  project_id: string;
  chapter_id: string | null;
  job_id?: string | null;
  sections: ContextSection[];
  truncated_sources: TruncatedSource[];
  source_manifest: SourceManifestEntry[];
  total_tokens: number;
  budget_limit: number | null;
  budget_plan: BudgetPlan | null;
  builder_version: string;
  built_at: string;
  [key: string]: unknown;
}

/** 按来源类型的用量分解。十类全给，含数量为 0 的。 */
export type SourceTypeBreakdownEntry = import('@/types/inspector').SourceTypeBreakdown;
