/**
 * 手稿排版偏好。
 *
 * ## 为什么默认改成宋体
 *
 * 改版前默认是 Microsoft YaHei UI —— 那是界面字体，不是正文字体。
 * 界面字体为小字号、短标签优化；连续读几千字的正文需要衬线的笔画对比
 * 来分辨字形。所以正文默认宋体，界面保持无衬线。
 *
 * 存的是 CSS font-family 栈而不是单个族名：思源宋体装了就用，
 * 没装退回系统宋体。存单个族名的话，用户机器上没装就直接掉到浏览器默认。
 */

import { useEffect, useState } from 'react';
import { persistPreference } from './preferencePersistence';

export const PROSE_STORAGE_KEY = 'novel-os.prose.v2';

export interface ProsePreferences {
  /** CSS font-family 栈。 */
  font: string;
  fontSize: number;
  lineHeight: number;
  pageWidth: number;
}

/** 可选字体。宋体在前，它是正文默认。 */
export const PROSE_FONTS: { label: string; value: string }[] = [
  {
    label: '宋体（思源宋体优先）',
    value: '"Source Han Serif SC", "Noto Serif CJK SC", 思源宋体, SimSun, serif',
  },
  {
    label: '楷体',
    value: '"Kaiti SC", KaiTi, STKaiti, serif',
  },
  {
    label: '黑体（界面字体）',
    value: '"Microsoft YaHei UI", "Segoe UI", system-ui, sans-serif',
  },
];

export const DEFAULT_PROSE: ProsePreferences = {
  font: PROSE_FONTS[0]!.value,
  /**
   * 字号与行距取自设计稿 `.ed-paper`：`font:15px/2.18 var(--serif)`。
   *
   * 此前是 16px/1.9（一个自行选定的值）。设计稿是视觉权威，这两个数
   * 直接照抄——它们决定一屏能看几行、一行几个字，是正文阅读体验的主参数。
   * 用户仍可在排版浮层里调，这里只是**默认值**。
   */
  fontSize: 15,
  lineHeight: 2.18,
  pageWidth: 690,
};

function clamp(value: number, min: number, max: number, fallback: number): number {
  return Number.isFinite(value) ? Math.min(max, Math.max(min, value)) : fallback;
}

export function clampProsePreference(
  key: 'fontSize' | 'lineHeight' | 'pageWidth',
  value: number,
): number {
  if (key === 'fontSize') return clamp(value, 12, 28, DEFAULT_PROSE.fontSize);
  if (key === 'lineHeight') return clamp(value, 1.2, 2.6, DEFAULT_PROSE.lineHeight);
  return clamp(value, 480, 1200, DEFAULT_PROSE.pageWidth);
}

/** 损坏值整体回退；合法对象的数值字段逐项钳制，与 usePersistentLayout 一致。 */
export function parseProse(raw: string | null): ProsePreferences {
  if (!raw) return DEFAULT_PROSE;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return DEFAULT_PROSE;
    const source = parsed as Record<string, unknown>;
    if (typeof source.font !== 'string'
      || typeof source.fontSize !== 'number'
      || typeof source.lineHeight !== 'number'
      || typeof source.pageWidth !== 'number') return DEFAULT_PROSE;
    return {
      font: source.font,
      fontSize: clampProsePreference('fontSize', source.fontSize),
      lineHeight: clampProsePreference('lineHeight', source.lineHeight),
      pageWidth: clampProsePreference('pageWidth', source.pageWidth),
    };
  } catch { return DEFAULT_PROSE; }
}

export function useProsePreferences() {
  const [preferences, setPreferences] = useState<ProsePreferences>(() => {
    try { return parseProse(localStorage.getItem(PROSE_STORAGE_KEY)); } catch { return DEFAULT_PROSE; }
  });
  useEffect(() => {
    const reload = () => { try { setPreferences(parseProse(localStorage.getItem(PROSE_STORAGE_KEY))); } catch { /* 保存失败由任务面板展示。 */ } };
    window.addEventListener('novel-os:preferences-updated', reload);
    return () => window.removeEventListener('novel-os:preferences-updated', reload);
  }, []);
  useEffect(() => {
    persistPreference(PROSE_STORAGE_KEY, JSON.stringify(preferences), '正文排版');
  }, [preferences]);
  const update = (next: ProsePreferences) => setPreferences({
    ...next,
    fontSize: clampProsePreference('fontSize', next.fontSize),
    lineHeight: clampProsePreference('lineHeight', next.lineHeight),
    pageWidth: clampProsePreference('pageWidth', next.pageWidth),
  });
  return { preferences, setPreferences: update };
}
