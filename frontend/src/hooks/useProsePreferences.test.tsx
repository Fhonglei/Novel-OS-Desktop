/**
 * 排版偏好的纯函数部分。
 *
 * 原先这个文件还渲染 `ProseEditor` 来验「手工输入越界值后写入容器的是钳制
 * 结果」。那个组件已删（生产路径是 App → DesktopShell → ManuscriptPane，
 * 没有任何地方渲染它），而那条断言在
 * `features/manuscript/ManuscriptPane.test.tsx` 里已有更强的版本：
 * 它逐字符敲入并断言**打字过程中**框里显示什么，而不只是最终值——
 * 最终值那一条在「每次 onChange 立刻钳制」的缺陷下也可能凑对。
 */

import { describe, expect, it } from 'vitest';

import { clampProsePreference, parseProse } from '@/hooks/useProsePreferences';

describe('prose 偏好', () => {
  it('解析越界值时钳制到合法区间', () => {
    expect(parseProse('{"font":"Segoe UI","fontSize":999,"lineHeight":0,"pageWidth":9999}'))
      .toEqual({ font: 'Segoe UI', fontSize: 28, lineHeight: 1.2, pageWidth: 1200 });
    expect(clampProsePreference('fontSize', -1)).toBe(12);
  });
});
