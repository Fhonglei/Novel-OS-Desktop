import type { ChapterCursor } from '@/features/chapter/ChapterContextProvider';

const KEY = 'novel-os:chapter-cursors:v1';
const LIMIT = 64;

function validCursor(value: unknown): value is ChapterCursor {
  if (value === null || typeof value !== 'object') return false;
  const cursor = value as ChapterCursor;
  return [cursor.selectionStart, cursor.selectionEnd, cursor.scrollTop]
    .every(item => Number.isFinite(item) && item >= 0)
    && Number.isSafeInteger(cursor.selectionStart)
    && Number.isSafeInteger(cursor.selectionEnd)
    && (cursor.pageScrollTop === undefined || (Number.isFinite(cursor.pageScrollTop) && cursor.pageScrollTop >= 0));
}

/** 只保存位置，不缓存正文；损坏或受限制的浏览器存储不影响写作。 */
export function readCursors(): Map<string, ChapterCursor> {
  try {
    const entries: unknown = JSON.parse(localStorage.getItem(KEY) ?? '[]');
    if (!Array.isArray(entries)) return new Map();
    return new Map(entries.filter((entry): entry is [string, ChapterCursor] =>
      Array.isArray(entry) && typeof entry[0] === 'string' && validCursor(entry[1]))
      .slice(-LIMIT));
  } catch { return new Map(); }
}

export function persistCursor(cursors: Map<string, ChapterCursor>, id: string, cursor: ChapterCursor) {
  if (!id || !validCursor(cursor)) return;
  cursors.delete(id);
  cursors.set(id, cursor);
  while (cursors.size > LIMIT) cursors.delete(cursors.keys().next().value as string);
  try { localStorage.setItem(KEY, JSON.stringify([...cursors])); } catch { /* 位置仍留在本次会话。 */ }
}
