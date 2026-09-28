export type ProposalKind = 'asset' | 'truth_event' | 'fact_assertion' | 'memory_patch';
export type ProposalStatus = 'candidate' | 'proposed' | 'confirmed' | 'rejected' | 'applied';
export type ConflictStatus = 'none' | 'open' | 'intentional' | 'fixed' | 'ignored';
export type TaskStatus = 'pending' | 'running' | 'completed' | 'failed';

export interface CanonChangeProposal {
  proposal_id: string;
  kind: ProposalKind;
  project_id: string;
  chapter_id: string;
  source_id: string;
  entity_label: string | null;
  attribute: string | null;
  old_value: string | null;
  new_value: string | null;
  source: string | null;
  conflict_id: string | null;
  conflict_status: ConflictStatus;
  status: ProposalStatus;
  created_at: string;
  selected_by_default: boolean;
}

export interface ConflictView {
  conflict_id: string;
  project_id: string;
  chapter_id: string;
  conflict_type: string;
  severity: 'blocker' | 'major' | 'minor';
  description: string;
  resolution: Exclude<ConflictStatus, 'none'>;
  resolution_reason: string | null;
  created_at: string;
}

export interface PrepareCommitResponse {
  chapter_id: string;
  project_id: string;
  job_id: string | null;
  draft_hash: string;
  chapter_status: string;
  awaiting_explicit_commit: boolean;
  proposals: CanonChangeProposal[];
  conflicts: ConflictView[];
  blocker_count: number;
  message: string | null;
}

export interface CommitChapterRequest {
  base_draft_hash: string;
  selected_proposal_ids: string[];
  explicit_confirmation: boolean;
}

/** 已提交章节补应用记忆更新的结果（`POST /chapters/{id}/memory-updates/apply`）。 */
export interface ApplyMemoryUpdatesResponse {
  chapter_id: string;
  fact_assertions_written: number;
  assertions_closed: number;
  message: string;
}

export interface CommitChapterResponse {
  chapter_id: string;
  word_count: number;
  version_number: number;
  assets_updated: number;
  truth_events_written: number;
  fact_assertions_written: number;
  assertions_closed: number;
  postcommit_tasks_scheduled: number;
  idempotent: boolean;
  message: string | null;
  /**
   * 随本次提交自动跑完的闭环结果。
   *
   * `null` 表示没跑：请求关掉了自动闭环，或本次是幂等重复提交。
   * 形状与手动触发 `/postcommit-tasks/run` 完全一致，所以两处可共用同一段展示逻辑。
   */
  postcommit: PostcommitRunResponse | null;
}

export interface PostcommitTaskView {
  task_id: string;
  chapter_id: string;
  project_id: string;
  task_type: string;
  status: TaskStatus;
  attempt_count: number;
  last_error: string | null;
  created_at: string;
  updated_at: string;
}

export interface PostcommitTaskListResponse {
  items: PostcommitTaskView[];
  /**
   * 尚未成功完成的任务数（pending + failed）。
   *
   * 不用 items.length 推断：列表可能被 status 过滤，数出来的结果会把
   * 「只看已完成」误读成「已无待办」。桌面单机没有常驻 worker，
   * 用户必须能看到还剩多少（规格第 16 章）。
   */
  pending_count: number;
  message: string | null;
}

/** 受控前台批量执行的逐项结果。 */
export interface PostcommitRunResultView {
  task_id: string;
  task_type: string;
  status: string;
  attempt_no: number | null;
  audit_id: string | null;
  error: string | null;
}

export interface PostcommitRunResponse {
  executed: PostcommitRunResultView[];
  completed: number;
  failed: number;
  pending_remaining: number;
  limit: number;
  message: string;
}

export interface PostcommitRetryResponse {
  task: PostcommitTaskView;
  message: string;
}

/** 一笔未应用的记忆更新，带它所在的章。 */
export interface UnappliedMemoryUpdate {
  patch_id: string;
  chapter_id: string;
  chapter_number: number;
  field: string;
  old_value: string | null;
  new_value: string | null;
  source: string | null;
  created_at: string;
}

/**
 * 某实体名下全部未应用的更新。
 *
 * 按实体聚合而不是按章：同一角色的三笔更新可能散在第 12、40、97 章，
 * 按章列会把它们放到三个相隔很远的位置。
 */
export interface UnappliedEntityUpdates {
  entity_id: string;
  entity_label: string;
  updates: UnappliedMemoryUpdate[];
  /** 名下最早那一笔的章号。越早没处理的越该先看。 */
  earliest_chapter: number;
}

export interface UnappliedMemoryUpdatesResponse {
  items: UnappliedEntityUpdates[];
  /** 更新笔数，不是实体数。 */
  total_updates: number;
  message: string;
}
