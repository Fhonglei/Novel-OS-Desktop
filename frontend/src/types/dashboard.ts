/**
 * 首页驾驶舱契约。与 `backend/schemas/dashboard.py` 一一对应。
 *
 * `today_words` 与 `progress_ratio` 都是可空的，且含义不同于 0：
 * null 表示「算不出来」，0 表示「确实是零」。界面必须分开显示。
 */

export interface DashboardProjectCard {
  project_id: string;
  title: string;
  genre: string;
  committed_words: number;
  /** 已保存草稿的独立快照；旧版服务未提供时显示未知。 */
  draft_words?: number;
  target_total_words: number | null;
  /** 0 到 1。null 表示用户没填目标总字数，此时不画进度条。 */
  progress_ratio: number | null;
  chapter_count: number;
  committed_chapter_count: number;
  volume_count: number;
  /** null 表示算不出来，理由在 today_words_note。 */
  today_words: number | null;
  today_words_note: string | null;
  overdue_foreshadow_count: number;
  pending_foreshadow_count: number;
  pending_proposal_count: number;
  /**
   * 未应用的 MemoryPatch 数。与 pending_proposal_count 不同：
   * 那个是「等你确认的提案」，这个是「你当时没勾、此后再没界面提过的更新」。
   * 补丁的确认入口只在章提交面板里，且只列该章——所以要在首屏点出来。
   */
  unapplied_memory_patch_count: number;
  /** 键为 blocker / major / minor，含为 0 的档位。 */
  unresolved_findings: Record<string, number>;
  last_activity_at: string | null;
  updated_at: string;
}

export interface DashboardTask {
  kind: 'job' | 'chapter';
  ref_id: string;
  project_id: string | null;
  chapter_id: string | null;
  label: string;
  status: string;
  /** 需要用户动手。决定用 --needs 还是 --auto 配色。 */
  needs_user: boolean;
  updated_at: string | null;
}

export interface DashboardReadiness {
  ready: boolean;
  unbound_required_count: number;
  unbound_optional_count: number;
  message: string;
}

export interface DashboardResponse {
  projects: DashboardProjectCard[];
  suggested_project_id: string | null;
  suggested_chapter_id: string | null;
  suggested_chapter_label: string | null;
  tasks: DashboardTask[];
  readiness: DashboardReadiness;
  today_words_total: number | null;
  today_run_count: number;
  today_cost: number;
  /** 为真时金额被低估：有模型没填价格。 */
  today_cost_is_partial: boolean;
  message: string;
}
