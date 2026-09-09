import { renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { useUnloadGuard } from '@/hooks/useUnloadGuard';

function fireBeforeUnload(): Event {
  // jsdom 没有 BeforeUnloadEvent 构造器；cancelable 的普通 Event 足以
  // 验证 preventDefault 是否被调（那正是浏览器弹确认框的开关）。
  const event = new Event('beforeunload', { cancelable: true });
  window.dispatchEvent(event);
  return event;
}

describe('useUnloadGuard', () => {
  it('有未保存内容时拦下 beforeunload（这是浏览器弹确认框的开关）', () => {
    renderHook(() => useUnloadGuard({
      hasPendingWork: () => true,
      onLeave: vi.fn(),
    }));

    expect(fireBeforeUnload().defaultPrevented).toBe(true);
  });

  it('没有未保存内容时不拦：每次关页都弹框会让用户学会无视它', () => {
    renderHook(() => useUnloadGuard({
      hasPendingWork: () => false,
      onLeave: vi.fn(),
    }));

    expect(fireBeforeUnload().defaultPrevented).toBe(false);
  });

  it('pagehide 且有未保存内容时触发最后一搏', () => {
    const onLeave = vi.fn();
    renderHook(() => useUnloadGuard({ hasPendingWork: () => true, onLeave }));

    window.dispatchEvent(new Event('pagehide'));

    expect(onLeave).toHaveBeenCalledTimes(1);
  });

  it('pagehide 但内容已保存时不做多余请求', () => {
    const onLeave = vi.fn();
    renderHook(() => useUnloadGuard({ hasPendingWork: () => false, onLeave }));

    window.dispatchEvent(new Event('pagehide'));

    expect(onLeave).not.toHaveBeenCalled();
  });

  it('判定函数取的是关页那一刻的值，不是挂载时的闭包', () => {
    let pending = false;
    renderHook(() => useUnloadGuard({
      hasPendingWork: () => pending,
      onLeave: vi.fn(),
    }));

    expect(fireBeforeUnload().defaultPrevented).toBe(false);
    pending = true;
    expect(fireBeforeUnload().defaultPrevented).toBe(true);
  });

  it('卸载后不再拦截', () => {
    const { unmount } = renderHook(() => useUnloadGuard({
      hasPendingWork: () => true,
      onLeave: vi.fn(),
    }));
    unmount();

    expect(fireBeforeUnload().defaultPrevented).toBe(false);
  });
});
