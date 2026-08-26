import { cleanup } from '@testing-library/react';
import { afterEach, beforeEach, vi } from 'vitest';

/**
 * jsdom 的 Range 没有 getClientRects / getBoundingClientRect。
 *
 * CodeMirror 6 每次 measure 都会建一个 Range 去量字宽（`measureTextSize`），
 * 拿不到这两个方法就在 requestAnimationFrame 里抛未捕获异常，把整个测试
 * 文件带崩——而且报错栈指向 CM6 内部，看不出是环境缺能力。
 *
 * 返回空矩形集合是可以的：CM6 量不到尺寸时退回内置默认值，
 * 文档模型、装饰、按键处理全部照常工作。受影响的只有依赖真实布局的
 * 视口虚拟化与坐标换算——jsdom 里本来就没有布局，测不了那些。
 */
if (typeof Range !== 'undefined') {
  const emptyRectList = () => Object.assign([], {
    item: () => null,
  }) as unknown as DOMRectList;
  const zeroRect = () => ({
    x: 0, y: 0, width: 0, height: 0, top: 0, right: 0, bottom: 0, left: 0,
    toJSON: () => ({}),
  }) as DOMRect;

  if (typeof Range.prototype.getClientRects !== 'function') {
    Range.prototype.getClientRects = emptyRectList;
  }
  if (typeof Range.prototype.getBoundingClientRect !== 'function') {
    Range.prototype.getBoundingClientRect = zeroRect;
  }
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

beforeEach(() => {
  window.localStorage.clear();
  document.documentElement.removeAttribute('data-theme');
});
