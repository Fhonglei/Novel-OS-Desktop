/**
 * 显示开关的解析与持久化。
 *
 * 重点在 `parseEditorDisplay`：localStorage 里的东西可能是上一版写的，也可能
 * 被手改过。把 `lineNumbers: "false"`（字符串）当成布尔值用，`aria-checked`
 * 会拿到一个字符串，读屏播报就错了——而这种错在界面上看不出来。
 */

import { describe, expect, it } from 'vitest';

import { DEFAULT_EDITOR_DISPLAY, parseEditorDisplay } from '@/hooks/useEditorDisplay';

describe('parseEditorDisplay', () => {
  it('没有存过时给默认值：四项全开', () => {
    expect(parseEditorDisplay(null)).toEqual(DEFAULT_EDITOR_DISPLAY);
    /*
      默认全开而不是全关（稿 4378-4381 四个复选框都是 checked）：
      这四项都是「告诉你正文的当前状况」，不知道有这些信息的人不会想到去开。
    */
    expect(DEFAULT_EDITOR_DISPLAY.goal).toBe(true);
    expect(DEFAULT_EDITOR_DISPLAY.lineNumbers).toBe(true);
  });

  it('读回存下来的值', () => {
    const stored = JSON.stringify({ goal: false, wordCount: true, aiMarks: false, lineNumbers: true });
    expect(parseEditorDisplay(stored)).toEqual({
      goal: false, wordCount: true, aiMarks: false, lineNumbers: true,
    });
  });

  it('缺字段的按默认值补，不当成 false', () => {
    /*
      缺字段回落到默认（true）而不是 false：将来加第五项时，老用户存的那份
      里没有它。当成 false 会让新功能对所有老用户默认关闭，而他们不知道
      有这个开关，于是永远看不到。
    */
    expect(parseEditorDisplay(JSON.stringify({ goal: false }))).toEqual({
      goal: false, wordCount: true, aiMarks: true, lineNumbers: true,
    });
  });

  it('类型不对的字段单独回落，不整份丢掉', () => {
    /* 一个字段被手改坏，不该把其余三项一起重置。 */
    const stored = JSON.stringify({ goal: 'yes', wordCount: false, aiMarks: 1, lineNumbers: false });
    expect(parseEditorDisplay(stored)).toEqual({
      goal: true, wordCount: false, aiMarks: true, lineNumbers: false,
    });
  });

  it('坏 JSON、数组、null 一律整份回退', () => {
    expect(parseEditorDisplay('{ 不是 JSON')).toEqual(DEFAULT_EDITOR_DISPLAY);
    expect(parseEditorDisplay('[]')).toEqual(DEFAULT_EDITOR_DISPLAY);
    expect(parseEditorDisplay('null')).toEqual(DEFAULT_EDITOR_DISPLAY);
    /* 空串走 `!raw` 那一支，不进 try。 */
    expect(parseEditorDisplay('')).toEqual(DEFAULT_EDITOR_DISPLAY);
  });
});
