/**
 * 数据统计（作者视角）契约。与 `backend/schemas/stats.py` 一一对应。
 *
 * ## 可空字段的含义
 *
 * 所有 `| null` 的比率都表示「算不出来」，而不是 0。除数为零时后端给 null，
 * 界面要显示「还没有数据」而不是一个看着像事实的 0%。
 *
 * ## 口径不在前端硬编码
 *
 * `note` / `streak_note` / `unavailable[].reason` 都是后端下发的中文说明。
 * 不要在组件里另写一套措辞——两处各自演化之后，界面上的说法就会和后端
 * 实际算的东西对不上。
 */

export interface StatsDailyOutput {
  /** 本地日期，YYYY-MM-DD。 */
  day: string;
  /** 当日净产出，可为负（那天删的字比加的多）。 */
  words: number;
}

export interface StatsWriting {
  committed_words: number;
  draft_words?: number;
  committed_chapter_count: number;
  chapter_count: number;
  target_total_words: number | null;
  /** null 表示用户没填目标总字数，此时不画进度条。 */
  progress_ratio: number | null;
  /** null 表示一章都还没有。 */
  chapter_completion_ratio: number | null;
  avg_chapter_words: number | null;
  /**
   * 只含**有产出记录**的那些天，不补零。
   *
   * 「那天净写了 0 字」（改了又删回去）与「那天没碰过正文」在库里是两件事，
   * 后端不把后者伪装成前者。要画满窗口就用 `window_start` / `window_end`
   * 自己铺格子。
   */
  daily_output: StatsDailyOutput[];
  window_days: number;
  /**
   * 窗口两端，本地日期 YYYY-MM-DD，含首含尾。
   *
   * 必须用它而不是在前端算 `new Date()`：窗口是按**服务端本地今天**取的，
   * 两边跨零点或时区不一致时会错开一天，柱子就和轴标对不上。
   */
  window_start: string;
  window_end: string;
  /** 除数是「有产出的天数」，不是窗口长度。 */
  avg_daily_words: number | null;
  active_day_count: number;
  streak_days: number;
  streak_note: string;
  /** 字数口径，必须显示。 */
  note: string;
}

export interface StatsReview {
  review_run_count?: number;
  finding_total: number;
  /** 键为 blocker / major / minor，三档恒在，值可为 0。 */
  by_severity: Record<string, number>;
  /** 只含出现过的类别。 */
  by_category: Record<string, number>;
  resolved_count: number;
  unresolved_count: number;
  /** null 表示还没有任何审校意见。 */
  resolved_ratio: number | null;
  unresolved_blocker_count: number;
  reviewed_chapter_count: number;
  max_revision_round: number;
  avg_revision_round: number | null;
  note: string;
}

export interface StatsRevision {
  patch_total: number;
  accepted_count: number;
  partial_count: number;
  rejected_count: number;
  pending_count: number;
  /** （全部接受 + 部分接受）÷ 已处置数。null 表示一条都还没处置。 */
  acceptance_ratio: number | null;
  decided_count: number;
  note: string;
}

/** 一个刻意不提供的指标，与不提供的原因。 */
export interface StatsUnavailable {
  metric: string;
  reason: string;
}

export interface StatsResponse {
  project_id: string;
  project_title: string;
  writing: StatsWriting;
  review: StatsReview;
  revision: StatsRevision;
  unavailable: StatsUnavailable[];
  message: string;
}
