/**
 * 编辑器显示元素的开关（设计稿 scrSet「编辑器 · 显示」，4375-4383）。
 *
 * ## 为什么与 `useProsePreferences` 分开
 *
 * 那一份存的是**排版度量**——字体、字号、行距、宽度，改完是同一段文字换个样子。
 * 这一份存的是**显示什么**——章节目标、字数、AI 修改标记、行号，改完是某一块
 * 元素在不在。两者的取值域也不同：前者要范围钳制（字号 12-28），后者只有真假。
 * 混在一个对象里，`clampProsePreference` 那套逻辑就得对布尔值开特例。
 *
 * ## 为什么只有四项，而稿上那四项全在这里
 *
 * 稿画了四个复选框，四个都有真实的消费点：章节目标是 `GoalChecklist`
 * （`ManuscriptPane.tsx` 标题下那一处）、行号是 `showLineNumbers`（原先是组件内 state）、
 * 字数与 AI 修改标记在手稿工具条上。**没有一项是画着好看的**——这是这一组
 * 能整组做成可点开关的前提。其余几页的行多数还没有消费点，所以照稿画出来但置灰。
 *
 * ## 行号从组件内 state 提上来
 *
 * 原先 `ManuscriptPane` 自己 `useState(true)`，于是关掉行号、切一次章节又回来了，
 * 而且设置页里改不到它。提到这里之后工具条上那个「行号」钮与设置页里的复选框
 * 是同一个值的两个入口——两处都能改，改完都记住。
 */

import { useEffect, useState } from 'react';
import { persistPreference } from './preferencePersistence';

export const EDITOR_DISPLAY_STORAGE_KEY = 'novel-os.editor-display.v1';

export interface EditorDisplay {
  /** 正文上方的章节目标勾选清单。 */
  goal: boolean;
  /** 状态条上的当前字数。 */
  wordCount: boolean;
  /** 正文里 AI 改动的高亮标记与「跳到下一处」入口。 */
  aiMarks: boolean;
  /** 正文左侧行号列。 */
  lineNumbers: boolean;
}

/**
 * 默认全开（稿上四个复选框都是 checked）。
 *
 * 默认开而不是默认关：这四项都是「告诉你正文的当前状况」，新用户最需要它们。
 * 嫌挤的人会自己去关，而不知道有这些信息的人不会想到去开。
 */
export const DEFAULT_EDITOR_DISPLAY: EditorDisplay = {
  goal: true,
  wordCount: true,
  aiMarks: true,
  lineNumbers: true,
};

/**
 * 损坏值整体回退，与 `parseProse` 同一惯例。
 *
 * 逐字段校验类型而不是直接展开：localStorage 里的东西可能是上一版写的，
 * 也可能被手改过。把 `lineNumbers: "true"`（字符串）当真值用，之后
 * `aria-pressed` 会拿到一个字符串，读屏播报就错了。
 */
export function parseEditorDisplay(raw: string | null): EditorDisplay {
  if (!raw) return DEFAULT_EDITOR_DISPLAY;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return DEFAULT_EDITOR_DISPLAY;
    const source = parsed as Record<string, unknown>;
    const pick = (key: keyof EditorDisplay): boolean =>
      typeof source[key] === 'boolean' ? source[key] as boolean : DEFAULT_EDITOR_DISPLAY[key];
    return {
      goal: pick('goal'),
      wordCount: pick('wordCount'),
      aiMarks: pick('aiMarks'),
      lineNumbers: pick('lineNumbers'),
    };
  } catch { return DEFAULT_EDITOR_DISPLAY; }
}

export function useEditorDisplay() {
  const [display, setDisplay] = useState<EditorDisplay>(() => {
    try { return parseEditorDisplay(localStorage.getItem(EDITOR_DISPLAY_STORAGE_KEY)); }
    catch { return DEFAULT_EDITOR_DISPLAY; }
  });
  useEffect(() => {
    const reload = () => { try { setDisplay(parseEditorDisplay(localStorage.getItem(EDITOR_DISPLAY_STORAGE_KEY))); } catch { /* 保存失败由任务面板展示。 */ } };
    window.addEventListener('novel-os:preferences-updated', reload);
    return () => window.removeEventListener('novel-os:preferences-updated', reload);
  }, []);
  useEffect(() => {
    persistPreference(EDITOR_DISPLAY_STORAGE_KEY, JSON.stringify(display), '编辑器显示');
  }, [display]);
  /** 单项翻转。工具条上的行号钮与设置页的复选框都走这一个入口。 */
  const toggle = (key: keyof EditorDisplay) =>
    setDisplay(current => ({ ...current, [key]: !current[key] }));
  return { display, setDisplay, toggle };
}
