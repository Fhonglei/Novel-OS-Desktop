import type { OutlineProjection } from '@/types/inspector';
import type { ChapterSummary, VolumeWithChapters } from '@/types/novel';

export interface OutlineChapterTarget {
  projectId: string;
  chapterId: string;
  destination: 'manuscript' | 'wizard';
  excerpt?: string | undefined;
}

export type OutlineChapterNavigation = (target: OutlineChapterTarget) => Promise<void>;

interface OutlineDetails {
  title: string;
  summary: string;
  content: string;
  from: number | null;
  to: number | null;
  invalidRange: boolean;
  chapterId: string | null;
  volumeId: string | null;
  volumeNumber: number | null;
}

export interface OutlineChapterOption extends ChapterSummary {
  volumeNumber: number;
  volumeTitle: string;
}

function text(value: unknown): string {
  return typeof value === 'string' ? value.trim() : '';
}

function positiveInteger(value: unknown): number | null {
  return typeof value === 'number' && Number.isInteger(value) && value > 0 ? value : null;
}

/** 投影接口返回 covers_*、content 与 JSON payload；旧展示字段仍可读取。 */
export function outlineDetails(item: OutlineProjection, fallbackTitle: string): OutlineDetails {
  let payload: Record<string, unknown> = {};
  try {
    const parsed: unknown = typeof item.payload === 'string' ? JSON.parse(item.payload) : item.payload;
    if (parsed !== null && typeof parsed === 'object' && !Array.isArray(parsed)) {
      payload = parsed as Record<string, unknown>;
    }
  } catch { /* 损坏的辅助字段不影响投影中仍可读取的正文和章节范围。 */ }
  const fromValue = item.covers_from !== undefined ? item.covers_from
    : item.chapter_from !== undefined ? item.chapter_from : payload.covers_from;
  const toValue = item.covers_to !== undefined ? item.covers_to
    : item.chapter_to !== undefined ? item.chapter_to : payload.covers_to;
  const from = positiveInteger(fromValue);
  const to = positiveInteger(toValue);
  return {
    title: text(item.title) || text(payload.name) || fallbackTitle,
    summary: text(item.summary) || text(payload.summary),
    content: text(item.content) || text(payload.content),
    from, to,
    invalidRange: (fromValue != null && from === null) || (toValue != null && to === null)
      || (from !== null && to !== null && to < from),
    chapterId: text(item.chapter_id) || null,
    volumeId: text(item.volume_id) || text(payload.volume_id) || null,
    volumeNumber: positiveInteger(payload.volume_number),
  };
}

export function outlineRange(details: OutlineDetails): string | null {
  const { from, to } = details;
  if (from !== null && to !== null) return from === to ? `第 ${from} 章` : `第 ${from}-${to} 章`;
  if (from !== null) return `第 ${from} 章起`;
  if (to !== null) return `至第 ${to} 章`;
  return null;
}

/** 只用真实卷归属、章节 ID 和项目内唯一章节号匹配，不按标题猜测。 */
export function outlineChapters(
  level: string, details: OutlineDetails, tree: VolumeWithChapters[],
): { options: OutlineChapterOption[]; directChapterId: string; reason: string | null } {
  const unavailable = (reason: string) => ({ options: [], directChapterId: '', reason });
  if (details.invalidRange) return unavailable('大纲的章节范围不完整或顺序有误，请先核对大纲。');
  const { from, to, volumeId, volumeNumber, chapterId } = details;
  const hasVolume = volumeId !== null || volumeNumber !== null;
  const volumes = tree.filter(({ volume }) => (volumeId === null || volume.volume_id === volumeId)
    && (volumeNumber === null || volume.volume_number === volumeNumber));
  if (hasVolume && volumes.length !== 1) {
    return unavailable('大纲对应的卷暂不可用，请从章节目录核对卷归属。');
  }
  if (chapterId === null && !(from !== null && to !== null) && !(level === 'volume' && hasVolume)) {
    return unavailable('这条大纲尚未关联明确的章节范围。');
  }
  const options = volumes.flatMap(({ volume, chapters }) => chapters
    .filter(chapter => (chapterId === null || chapter.chapter_id === chapterId)
      && (from === null || chapter.chapter_number >= from)
      && (to === null || chapter.chapter_number <= to))
    .map(chapter => ({ ...chapter, volumeNumber: volume.volume_number, volumeTitle: volume.title })))
    .sort((a, b) => a.chapter_number - b.chapter_number || a.volumeNumber - b.volumeNumber);
  if (options.length === 0) {
    return unavailable('对应章节暂不可用，可从章节目录或回收站查看。');
  }
  const exactChapter = chapterId !== null || (from !== null && from === to);
  return {
    options,
    // 卷纲与多章范围必须由作者选择，即使当前只建好其中一章也不代选。
    directChapterId: exactChapter && options.length === 1 ? options[0]!.chapter_id : '',
    reason: null,
  };
}

export function outlineChapterLabel(chapter: OutlineChapterOption): string {
  return `第 ${chapter.volumeNumber} 卷 · 第 ${chapter.chapter_number} 章 ${chapter.title}`;
}
