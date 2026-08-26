/**
 * 章节目标清单客户端（迁移 014）。
 *
 * 每个写操作都返回**整份清单**，不是被改的那一条。理由是勾选或删除会牵动
 * 别的字段（`done_count`、其余条目的 `position`），只更新一条会让界面上的
 * 计数与顺序与服务端不一致，而那种不一致要等下次刷新才暴露。
 */

import { callSidecar } from '@/services/sidecarClient';
import type { ChapterGoal } from '@/types/chapterGoal';

const q = encodeURIComponent;

export function fetchChapterGoal(chapterId: string): Promise<ChapterGoal> {
  return callSidecar<ChapterGoal>(`/api/chapters/${q(chapterId)}/goal`);
}

export function addGoalItem(chapterId: string, text: string): Promise<ChapterGoal> {
  return callSidecar<ChapterGoal>(`/api/chapters/${q(chapterId)}/goal/items`, {
    method: 'POST',
    body: JSON.stringify({ text }),
  });
}

/**
 * 改一条目标。三个字段可单独给。
 *
 * 用 PATCH 而不是 PUT：一次交互只改一件事（勾选、改字、移动），
 * PUT 语义要求带全字段，那会让「只勾一下」也把用户正在编辑的文字发上去。
 */
export function updateGoalItem(
  itemId: string,
  patch: { text?: string; done?: boolean; position?: number },
): Promise<ChapterGoal> {
  return callSidecar<ChapterGoal>(`/api/goal-items/${q(itemId)}`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  });
}

export function deleteGoalItem(itemId: string): Promise<ChapterGoal> {
  return callSidecar<ChapterGoal>(`/api/goal-items/${q(itemId)}`, { method: 'DELETE' });
}

/**
 * 把自由文本目标按行拆成清单项。
 *
 * 由用户显式触发，后端不在读取时自动做——把一段散文静默切成条目会产出
 * 一堆读不通的项。原文保留，拆得不满意时删掉条目即可回到原状。
 */
export function splitGoalText(chapterId: string): Promise<ChapterGoal> {
  return callSidecar<ChapterGoal>(`/api/chapters/${q(chapterId)}/goal/split`, {
    method: 'POST',
  });
}
