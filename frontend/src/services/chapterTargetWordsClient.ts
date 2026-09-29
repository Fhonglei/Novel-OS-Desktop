/**
 * 章节级目标字数客户端（迁移 027）。
 *
 * 单独一组端点，不并进 `PUT /api/chapters/{id}`：那条走正文乐观锁，而目标
 * 字数与正文无关——编辑器里有未保存的正文时，改目标字数不该被 409 拒掉，
 * 也不该推进正文的锁基线。
 */

import { callSidecar } from '@/services/sidecarClient';

export interface ChapterTargetWords {
  chapter_id: string;
  /** 本章单独设定的值；没设过为 null。 */
  target_words: number | null;
  default_target_words: number;
  /** 写手收到、字数判定用的那个数。 */
  effective_target_words: number;
  source: 'chapter' | 'project';
  message: string;
}

/** 与后端、向导、作品设置同一区间。 */
export const TARGET_WORDS_MIN = 200;
export const TARGET_WORDS_MAX = 50_000;

const q = encodeURIComponent;

export function fetchChapterTargetWords(chapterId: string): Promise<ChapterTargetWords> {
  return callSidecar<ChapterTargetWords>(`/api/chapters/${q(chapterId)}/target-words`);
}

/** 传 null 回到「跟随作品默认」。 */
export function setChapterTargetWords(
  chapterId: string, targetWords: number | null,
): Promise<ChapterTargetWords> {
  return callSidecar<ChapterTargetWords>(`/api/chapters/${q(chapterId)}/target-words`, {
    method: 'PUT',
    body: JSON.stringify({ target_words: targetWords }),
  });
}
