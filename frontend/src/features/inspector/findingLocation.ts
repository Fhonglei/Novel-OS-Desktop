import type { Finding } from '@/types/inspector';

export interface FindingLocationRequest { finding: Finding; sequence: number }
export interface PassageLocationRequest { chapterId: string; excerpt: string; sequence: number }

/** 设定来源只有原文片段时，重复或失配都不能猜测偏移。 */
export function locatePassage(content: string, excerpt: string): { from: number; to: number } | null {
  const text = excerpt.trim();
  if (text.length < 2) return null;
  const from = content.indexOf(text);
  return from >= 0 && content.indexOf(text, from + 1) < 0 ? { from, to: from + text.length } : null;
}

/** 原文改变后只用唯一的原文片段重定位，绝不直接套用旧稿偏移。 */
export function locateFinding(content: string, finding: Finding, source: string | null): {
  from: number; to: number; moved: boolean;
} | null {
  const start = finding.span_start;
  const end = finding.span_end;
  let excerpt: string | null = null;
  if (source !== null && start !== null && end !== null && start >= 0 && end > start) {
    const points = Array.from(source);
    if (end <= points.length) {
      excerpt = points.slice(start, end).join('');
      if (source === content) {
        const from = points.slice(0, start).join('').length;
        return { from, to: from + excerpt.length, moved: false };
      }
    }
  }
  const candidates = [excerpt, finding.evidence?.trim()].filter((text): text is string =>
    typeof text === 'string' && text.length >= 2);
  for (const text of candidates) {
    const from = content.indexOf(text);
    if (from >= 0 && content.indexOf(text, from + 1) < 0) {
      return { from, to: from + text.length, moved: source !== content };
    }
  }
  return null;
}
