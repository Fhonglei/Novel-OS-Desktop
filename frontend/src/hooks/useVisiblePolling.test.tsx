import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useVisiblePolling } from '@/hooks/useVisiblePolling';

/**
 * jsdom 的 document.hidden 是只读 getter，测试要改可见性只能重定义属性。
 * configurable: true 让同一用例里能来回切。
 */
function setHidden(hidden: boolean) {
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
  Object.defineProperty(document, 'visibilityState', {
    configurable: true,
    get: () => (hidden ? 'hidden' : 'visible'),
  });
  document.dispatchEvent(new Event('visibilitychange'));
}

describe('useVisiblePolling', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    // 把可见性还原成 jsdom 默认（可见），不让本文件的重定义漏进别的用例。
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      get: () => 'visible',
    });
  });

  it('可见时按间隔轮询，挂载时不立即执行', () => {
    const tick = vi.fn();
    renderHook(() => useVisiblePolling(tick, 1000, true));

    // 挂载即执行会与调用点各自的「首次加载」effect 撞出重复请求。
    expect(tick).not.toHaveBeenCalled();

    act(() => { vi.advanceTimersByTime(3000); });
    expect(tick).toHaveBeenCalledTimes(3);
  });

  it('enabled 为 false 时完全不跑', () => {
    const tick = vi.fn();
    renderHook(() => useVisiblePolling(tick, 1000, false));
    act(() => { vi.advanceTimersByTime(5000); });
    expect(tick).not.toHaveBeenCalled();
  });

  it('页面隐藏后停表，回到可见立即补一次并恢复间隔', () => {
    const tick = vi.fn();
    renderHook(() => useVisiblePolling(tick, 1000, true));

    act(() => { vi.advanceTimersByTime(1000); });
    expect(tick).toHaveBeenCalledTimes(1);

    act(() => { setHidden(true); });
    act(() => { vi.advanceTimersByTime(10_000); });
    // 后台期间一次都不该发：这正是这个 hook 存在的理由。
    expect(tick).toHaveBeenCalledTimes(1);

    act(() => { setHidden(false); });
    // 回到可见立即补一次，用户不必再等一个周期。
    expect(tick).toHaveBeenCalledTimes(2);

    act(() => { vi.advanceTimersByTime(2000); });
    expect(tick).toHaveBeenCalledTimes(4);
  });

  it('挂载那一刻就在后台则不起表，等回到可见', () => {
    setHidden(true);
    const tick = vi.fn();
    renderHook(() => useVisiblePolling(tick, 1000, true));

    act(() => { vi.advanceTimersByTime(5000); });
    expect(tick).not.toHaveBeenCalled();

    act(() => { setHidden(false); });
    expect(tick).toHaveBeenCalledTimes(1);
    act(() => { vi.advanceTimersByTime(1000); });
    expect(tick).toHaveBeenCalledTimes(2);
  });

  it('卸载后不再触发', () => {
    const tick = vi.fn();
    const { unmount } = renderHook(() => useVisiblePolling(tick, 1000, true));
    unmount();
    act(() => { vi.advanceTimersByTime(5000); });
    expect(tick).not.toHaveBeenCalled();
  });

  it('callback 引用变化不重置计时', () => {
    const first = vi.fn();
    const second = vi.fn();
    const { rerender } = renderHook(
      ({ cb }: { cb: () => void }) => useVisiblePolling(cb, 1000, true),
      { initialProps: { cb: first } },
    );

    act(() => { vi.advanceTimersByTime(500); });
    rerender({ cb: second });
    // 换了 callback 之后剩下的 500ms 走完就该触发，且触发的是新函数——
    // 重建定时器的话这里要再等满 1000ms。
    act(() => { vi.advanceTimersByTime(500); });
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledTimes(1);
  });
});
