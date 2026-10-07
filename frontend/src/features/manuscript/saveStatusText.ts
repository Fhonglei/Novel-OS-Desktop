import { EMPTY_DRAFT_SAVE_ERROR, type SaveState } from './useAutoSave';

/** 正文头部和底栏使用同一口径，未改动的已存正文不能提示成尚未保存。 */
export function saveStatusText(state: SaveState, savedAt: string | null, error?: string | null): string {
  if (state === 'saving') return '正在保存…';
  if (state === 'dirty') return '有改动，即将自动保存';
  if (state === 'failed') return error === EMPTY_DRAFT_SAVE_ERROR ? '清空未保存，请恢复或继续输入' : '保存失败，内容仍在';
  if (state === 'saved') return savedAt !== null ? `已保存 ${savedAt}` : '已保存';
  return '与已保存内容一致';
}
