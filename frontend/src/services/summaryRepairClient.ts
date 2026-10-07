/** 前情摘要的只读核验与作者显式触发的单章重建。 */
import { callSidecar } from '@/services/sidecarClient';

export type SummaryReason = 'no_data' | 'unverified_summary' | 'stale_summary';
export interface SummaryHealthItem {
  chapter_id: string;
  chapter_number: number;
  title: string;
  reason: SummaryReason | null;
}
export interface SummaryHealthResponse {
  items: SummaryHealthItem[];
  next_offset: number | null;
}
export interface SummaryRebuildResponse {
  chapter_id: string;
  task_id: string | null;
  status: 'completed' | 'failed';
  idempotent: boolean;
  message: string;
}

export function fetchSummaryHealth(projectId: string, beforeChapterId: string, offset = 0) {
  const query = new URLSearchParams({ before_chapter_id: beforeChapterId, offset: String(offset), limit: '10' });
  return callSidecar<SummaryHealthResponse>(`/api/projects/${encodeURIComponent(projectId)}/summary-health?${query}`);
}

export function rebuildSummary(chapterId: string) {
  return callSidecar<SummaryRebuildResponse>(`/api/chapters/${encodeURIComponent(chapterId)}/summary/rebuild`, { method: 'POST' });
}
