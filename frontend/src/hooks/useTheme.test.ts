import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { DEFAULT_THEME_MODE, THEME_STORAGE_KEY, resolveTheme, useTheme } from '@/hooks/useTheme';

/**
 * 让 matchMedia 可控。
 *
 * jsdom 默认没有 matchMedia，而「跟随系统」整条通路都靠它。
 * 这个桩同时记录监听器，用来验证两件事：system 档位下挂了监听、
 * 换到显式档位后撤掉了——不撤会让系统切换覆盖用户的显式选择。
 */
function stubMatchMedia(prefersDark: boolean) {
  const listeners = new Set<() => void>();
  const mql = {
    matches: prefersDark,
    addEventListener: (_: string, fn: () => void) => { listeners.add(fn); },
    removeEventListener: (_: string, fn: () => void) => { listeners.delete(fn); },
  };
  vi.stubGlobal('matchMedia', vi.fn(() => mql));
  return {
    get listenerCount() { return listeners.size; },
    /** 模拟操作系统切换主题。 */
    emit(nextPrefersDark: boolean) {
      mql.matches = nextPrefersDark;
      listeners.forEach(fn => fn());
    },
  };
}

beforeEach(() => {
  window.localStorage.clear();
  delete document.documentElement.dataset.theme;
  document.documentElement.style.colorScheme = '';
});

afterEach(() => { vi.unstubAllGlobals(); });

describe('useTheme', () => {
  it('默认深色并向根节点写入 data-theme', () => {
    stubMatchMedia(false);
    const { result } = renderHook(() => useTheme());
    expect(result.current.mode).toBe(DEFAULT_THEME_MODE);
    expect(result.current.theme).toBe('dark');
    expect(document.documentElement.dataset.theme).toBe('dark');
    expect(document.documentElement.style.colorScheme).toBe('dark');
  });

  it('切换浅色后持久化，重新挂载时恢复', () => {
    stubMatchMedia(false);
    const initial = renderHook(() => useTheme());
    act(() => initial.result.current.toggleTheme());
    expect(initial.result.current.theme).toBe('light');
    expect(document.documentElement.dataset.theme).toBe('light');
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe('light');
    initial.unmount();

    const restored = renderHook(() => useTheme());
    expect(restored.result.current.theme).toBe('light');
  });
});

/**
 * 「跟随系统」这一档。
 *
 * 它不是第三种配色，而是「跟着操作系统走」：解析成 dark 或 light 之后才写 DOM。
 * 所以 `data-theme` 上永远不该出现 `system`——一旦出现，tokens.css 会两组变量
 * 都不匹配，整页退回未设主题的样子。
 */
describe('跟随系统', () => {
  it('存的是 system，但 DOM 上写的是解析后的值', () => {
    stubMatchMedia(true);
    const { result } = renderHook(() => useTheme());
    act(() => result.current.setTheme('system'));

    expect(result.current.mode).toBe('system');
    expect(result.current.theme).toBe('dark');
    // 关键：DOM 上不能是 system。
    expect(document.documentElement.dataset.theme).toBe('dark');
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe('system');
  });

  it('系统偏好为浅色时解析成浅色', () => {
    stubMatchMedia(false);
    const { result } = renderHook(() => useTheme());
    act(() => result.current.setTheme('system'));
    expect(result.current.theme).toBe('light');
    expect(document.documentElement.dataset.theme).toBe('light');
  });

  it('system 档位下，操作系统切换会跟着变', () => {
    const media = stubMatchMedia(true);
    const { result } = renderHook(() => useTheme());
    act(() => result.current.setTheme('system'));
    expect(result.current.theme).toBe('dark');

    act(() => media.emit(false));
    expect(result.current.theme).toBe('light');
    expect(document.documentElement.dataset.theme).toBe('light');
  });

  it('换到显式档位后撤掉监听，系统切换不再影响', () => {
    const media = stubMatchMedia(true);
    const { result } = renderHook(() => useTheme());
    act(() => result.current.setTheme('system'));
    expect(media.listenerCount).toBe(1);

    act(() => result.current.setTheme('light'));
    expect(media.listenerCount).toBe(0);

    // 用户已显式选了浅色，系统转深色也不该把它改回去。
    act(() => media.emit(true));
    expect(result.current.theme).toBe('light');
    expect(document.documentElement.dataset.theme).toBe('light');
  });

  it('从 system 出发 toggle 时按当前解析结果的反面走，不会点了没反应', () => {
    stubMatchMedia(true);
    const { result } = renderHook(() => useTheme());
    act(() => result.current.setTheme('system'));
    expect(result.current.theme).toBe('dark');

    act(() => result.current.toggleTheme());
    expect(result.current.mode).toBe('light');
    expect(result.current.theme).toBe('light');
  });

  it('resolveTheme 对显式档位原样返回', () => {
    stubMatchMedia(true);
    expect(resolveTheme('dark')).toBe('dark');
    expect(resolveTheme('light')).toBe('light');
    expect(resolveTheme('system')).toBe('dark');
  });
});
