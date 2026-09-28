import { callSidecar } from '@/services/sidecarClient';
import type { JobView } from '@/services/wizardClient';

const CHAPTER_WORKFLOWS = new Set(['chapter_generate', 'chapter_review', 'chapter_revise']);

/** 未完成接口不含失败或待启动任务；按已有分页接口找本章最近的完整工作流。 */
export async function findLatestChapterTask(projectId: string, chapterId: string, signal?: AbortSignal): Promise<JobView | null> {
  if (!projectId || !chapterId) return null;
  let offset = 0;
  while (!signal?.aborted) {
    const params = new URLSearchParams({ project_id: projectId, limit: '200', offset: String(offset) });
    const page = await callSidecar<{ items: JobView[]; total: number }>(`/api/jobs?${params}`, signal ? { signal } : {});
    if (signal?.aborted) return null;
    const found = page.items.find(item => item.project_id === projectId && item.chapter_id === chapterId
      && (!item.job_type || CHAPTER_WORKFLOWS.has(item.job_type)));
    if (found) return found;
    offset += page.items.length;
    if (page.items.length === 0 || offset >= page.total) return null;
  }
  return null;
}
