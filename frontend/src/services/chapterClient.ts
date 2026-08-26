import { callSidecar } from '@/services/sidecarClient';

export interface ChapterResponse {
  chapter_id: string;
  project_id: string;
  title: string;
  content: string;
  draft_content: string | null;
  status: string;
  word_count: number;
  [key: string]: unknown;
}

export function getChapter(chapterId: string): Promise<ChapterResponse> {
  return callSidecar<ChapterResponse>(`/api/chapters/${encodeURIComponent(chapterId)}`);
}

export function saveChapterDraft(chapterId: string, draftContent: string): Promise<ChapterResponse> {
  return callSidecar<ChapterResponse>(`/api/chapters/${encodeURIComponent(chapterId)}`, {
    method: 'PUT',
    body: JSON.stringify({ draft_content: draftContent }),
  });
}

/**
 * 只改标题。
 *
 * 与 saveChapterDraft 分成两个函数而不是一个带可选参数的：标题在纸顶内联
 * 编辑，草稿在正文区自动保存，两条路径的触发时机与失败处理都不一样。
 * 合成一个会让「改标题」顺手把草稿也 PUT 一遍。
 */
export function saveChapterTitle(chapterId: string, title: string): Promise<ChapterResponse> {
  return callSidecar<ChapterResponse>(`/api/chapters/${encodeURIComponent(chapterId)}`, {
    method: 'PUT',
    body: JSON.stringify({ title }),
  });
}
