import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { NARROW_VIEWPORT_QUERY, useNarrowViewport } from '@/hooks/useNarrowViewport';

/**
 * 让 matchMedia 可控。形状跟 `useTheme.test.ts` 那份一样：jsdom 默认没有
 * matchMedia，而这条 hook 整条通路都靠它。
 */
function stubMatchMedia(matches: boolean) {
  const listeners = new Set<() => void>();
  const mql = {
    matches,
    addEventListener: (_: string, fn: () => void) => { listeners.add(fn); },
    removeEventListener: (_: string, fn: () => void) => { listeners.delete(fn); },
  };
  vi.stubGlobal('matchMedia', vi.fn(() => mql));
  return {
    get listenerCount() { return listeners.size; },
    emit(next: boolean) {
      mql.matches = next;
      listeners.forEach(fn => fn());
    },
  };
}

afterEach(() => { vi.unstubAllGlobals(); });

describe('useNarrowViewport', () => {
  it('阈值就是 1280 以下，不是 1280 本身', () => {
    // 写错成 max-width: 1280px 的话，刚好 1280 的窗口会被当成窄，
    // 三栏被收掉——阈值本身是产品决策，不能悄悄漂。
    expect(NARROW_VIEWPORT_QUERY).toBe('(max-width: 1279px)');
  });

  it('matchMedia 不可用时按宽屏算', () => {
    vi.stubGlobal('matchMedia', undefined);
    const { result } = renderHook(() => useNarrowViewport());
    expect(result.current).toBe(false);
  });

  it('视口窄时为 true，宽时为 false', () => {
    stubMatchMedia(true);
    const narrow = renderHook(() => useNarrowViewport());
    expect(narrow.result.current).toBe(true);
    narrow.unmount();

    stubMatchMedia(false);
    const wide = renderHook(() => useNarrowViewport());
    expect(wide.result.current).toBe(false);
  });

  it('视口拉宽 / 拉窄会跟着变，卸载后撤掉监听', () => {
    const media = stubMatchMedia(true);
    const { result, unmount } = renderHook(() => useNarrowViewport());
    expect(result.current).toBe(true);
    expect(media.listenerCount).toBe(1);

    act(() => media.emit(false));
    expect(result.current).toBe(false);

    unmount();
    expect(media.listenerCount).toBe(0);

    // 卸了之后系统再变，不能把已经不在的订阅者叫回来。
    act(() => media.emit(true));
  });
});
