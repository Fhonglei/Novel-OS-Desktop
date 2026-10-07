/**
 * 章节与选区操作契约。与后端 `schemas/chapter_operations.py` 对应。
 *
 * ## 这些操作是异步的
 *
 * 三个选区端点返回 **202 + job_id + stream_url**，不是同步返回改写结果。
 * 所以调用方必须：给进度、可取消（规格 18.6），并且结果走 RevisionPatch
 * 逐条确认（规格 25.1 不放宽项：所有 AI 修改先显示 diff）——不能直接改正文。
 */

/**
 * 后端已实现的选区操作。
 *
 * 与后端枚举严格一致（`schemas/chapter_operations.py` 的 `SelectionOperation`）。
 * 续写与总结**不在这里**：它们的 job_type 已经有了（迁移 017），但后端还没有
 * 对应的端点与工作流分支。在这里先写上会让类型系统认为它们可用，
 * 而实际请求会 404。
 */
export type SelectionOperation = 'polish' | 'rewrite' | 'expand';

/**
 * 续写请求。与选区三个操作分开是因为**对象不同**：这里是光标位置，
 * 不是一段选区。后端也是两个 DTO（`ContinueProseRequest` 没有
 * 「end 必须大于 start」那条校验，因为续写的区间是零宽的）。
 */
export interface ContinueProseRequest {
  cloud_consented?: boolean;
  project_id: string;
  chapter_id: string;
  /** 光标位置。纯字符串字符偏移量，与 RevisionPatch 同一口径。 */
  cursor_offset: number;
  instruction?: string | null;
}

/**
 * 总结请求。不给选区就总结整章。
 *
 * 两个 offset 要么都给要么都不给——只给一个后端会回 422。那是刻意的：
 * 「想总结选区但漏了一半」静默按整章处理会让用户拿到一份他没要的摘要。
 */
export interface SummarizeChapterRequest {
  cloud_consented?: boolean;
  project_id: string;
  chapter_id: string;
  selection_start?: number | null;
  selection_end?: number | null;
}

/**
 * 一次总结的结果。与后端 `ChapterSummary` 对应。
 *
 * **只展示，不落库**：`chapters.summary` 那个字段的语义是「已提交正文的
 * 派生物」，而这里总结的是草稿。草稿摘要写进去会被下游当成 Canon 派生事实读
 * （最高原则 13：草稿不是事实）。
 */
export interface ChapterSummaryResult {
  summary: string;
  key_points: string[];
  covered_chars: number;
}

export interface SelectionOperationRequest {
  cloud_consented?: boolean;
  project_id: string;
  chapter_id: string;
  /** 纯字符串字符偏移量。与 RevisionPatch 同一口径。 */
  selection_start: number;
  selection_end: number;
  /** 用户对这次操作的额外要求。可空。 */
  instruction?: string | null;
}
