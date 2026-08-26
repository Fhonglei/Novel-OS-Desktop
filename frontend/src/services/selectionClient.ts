import { callSidecar } from '@/services/sidecarClient';
import type { JobAcceptedResponse } from '@/services/wizardClient';
import type {
  ChapterSummaryResult, ContinueProseRequest, SelectionOperation,
  SelectionOperationRequest, SummarizeChapterRequest,
} from '@/types/chapterOps';

/**
 * 发起一次选区操作。
 *
 * ## 返回的是任务，不是结果
 *
 * 后端回 202 + `job_id` + `stream_url`。改写后的文字要等任务跑完，
 * 以 RevisionPatch 的形式出现，再由用户逐条确认（规格 25.1 不放宽项）。
 *
 * 所以调用方拿到这个响应之后还有三件事要做：跟任务（`streamJob` 或 `getJob`）、
 * 给取消入口（`cancelJob`）、任务完成后重载补丁让手稿重画标红。
 * 这些在 `useAiCommand` 里，不要在别处各写一遍。
 *
 * ## 端点名与操作名一一对应
 *
 * `/api/selection/{operation}`。不做成一个带 operation 字段的统一端点，
 * 是因为后端已经是三条路由——前端拼一条「统一」的 URL 只会在拼错时得到 404，
 * 而 TypeScript 拦不住字符串拼接。
 */
export function startSelectionOperation(
  operation: SelectionOperation,
  payload: SelectionOperationRequest,
): Promise<JobAcceptedResponse> {
  return callSidecar<JobAcceptedResponse>(`/api/selection/${operation}`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

/**
 * 从光标处续写。
 *
 * 单独一个函数而不是并进 `startSelectionOperation`：请求体形状不同
 * （`cursor_offset` 而不是一对 offset），端点也是另一条
 * （`/api/selection/continue`）。硬塞进同一个函数要么让 payload 变成联合类型、
 * 要么让 offset 字段变成可选——两种都会让「忘了传光标位置」在编译期通过。
 */
export function startContinueProse(
  payload: ContinueProseRequest,
): Promise<JobAcceptedResponse> {
  return callSidecar<JobAcceptedResponse>('/api/selection/continue', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

/** 总结整章或一段选区。不给 offset 就总结整章。 */
export function startSummarize(
  payload: SummarizeChapterRequest,
): Promise<JobAcceptedResponse> {
  return callSidecar<JobAcceptedResponse>('/api/selection/summarize', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

/**
 * 取一次总结的结果。
 *
 * ## 为什么摘要要单独取一次，不像补丁那样直接落库
 *
 * 摘要**不落库**：`chapters.summary` 那个字段的语义是「已提交正文的派生物」，
 * 而这里总结的是草稿。写进去会被下游当成 Canon 派生事实读（最高原则 13）。
 *
 * 所以它只活在工作流状态里，任务跑完由前端取一次显示。`summary` 为 null
 * 表示还没跑到出摘要那一步。
 */
export function fetchChapterSummary(
  jobId: string,
): Promise<{ summary: ChapterSummaryResult | null }> {
  return callSidecar<{ summary: ChapterSummaryResult | null }>(
    `/api/jobs/${encodeURIComponent(jobId)}/summary`,
  );
}
