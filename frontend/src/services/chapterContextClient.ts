/**
 * 章节聚合上下文的调用。
 *
 * 只读端点，一次请求换来左栏资料区、纸底导航、AI 坞起手信息的全部数据。
 * signal 必填路径：切章时要能取消上一次请求，否则旧响应晚到会覆盖新章节。
 */

import { callSidecar } from '@/services/sidecarClient';
import type { ChapterContextResponse } from '@/features/chapter/chapterContextTypes';

export function fetchChapterContext(
  chapterId: string,
  signal?: AbortSignal,
): Promise<ChapterContextResponse> {
  const init = signal ? { signal } : {};
  return callSidecar<ChapterContextResponse>(
    `/api/chapters/${encodeURIComponent(chapterId)}/context`,
    init,
  );
}
