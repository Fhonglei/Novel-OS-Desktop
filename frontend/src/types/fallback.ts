/**
 * 能力槽位的备用候选（迁移 015）。
 *
 * ## 这不是自动降级链
 *
 * 设计稿的任务分配表上写着「Sonnet 4→DeepSeek V4 Pro」，读起来像失败即自动
 * 换下一个。实际不这么做：候选**不参与模型解析**，只在主模型调用失败时由
 * 界面弹一次确认，用户点了才换。
 *
 * 理由是静默换模型会让不同章节被不同模型写而用户不知情，几十章后表现为
 * 文风漂移且极难追查。所以这里没有 `auto_switch` 之类的字段——后端有一条
 * 测试钉住这件事。
 */

export interface FallbackCandidate {
  fallback_id: string;
  capability_slot: string;
  model_config_id: string;
  /** 发给上游的 wire model ID。 */
  wire_model_id: string;
  display_name: string | null;
  provider_id: string;
  provider_display_name: string;
  /** 1 起，连续。 */
  priority: number;
  /** 这条模型配置当前是否启用。停用的仍会列出来，但闸门上不可选。 */
  enabled: boolean;
  note: string | null;
}

export interface SlotFallbacks {
  capability_slot: string;
  primary_model_config_id: string | null;
  primary_wire_model_id: string | null;
  candidates: FallbackCandidate[];
  /** 可用候选数（排除已停用的）。 */
  usable_count: number;
  message: string;
}

// ============================================================================
// 运行时确认闸门
// ============================================================================

/** 任务里最近一次未成功的调用。数据取自 `agent_runs`。 */
export interface FailedRun {
  run_id: string;
  agent_id: string;
  agent_name: string | null;
  node_name: string | null;
  capability_slot: string;
  /** 失败时用的 wire model ID。用户要能看出「换之前是哪个」。 */
  model_name: string;
  provider: string;
  status: string;
  error_type: string | null;
  /**
   * 上游错误原文。
   *
   * 必须显示出来——「配置错了」（wire ID 写成显示名）与「上游临时故障」
   * 表现相同，但前者该改配置、后者该重试。只说「调用失败」会把配置错误
   * 引向无穷重试。
   */
  error_detail: string | null;
  retry_count: number;
  created_at: string;
}

export interface FallbackOption {
  fallback_id: string;
  model_config_id: string;
  wire_model_id: string;
  display_name: string | null;
  provider_display_name: string;
  priority: number;
  note: string | null;
}

/**
 * 「要不要换模型重试」的待确认信息。
 *
 * `can_retry` 为假时一定伴随 `message` 说清为什么。闸门最容易出的错不是
 * 取不到数，而是给出一个点了没用的按钮。
 */
export interface FallbackOffer {
  job_id: string;
  can_retry: boolean;
  failure: FailedRun | null;
  candidates: FallbackOption[];
  message: string;
}

export interface FallbackRetryResult {
  job: { job_id: string; status: string };
  agent_id: string;
  node_name: string | null;
  wire_model_id: string;
  message: string;
}
