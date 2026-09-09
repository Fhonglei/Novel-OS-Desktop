import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { useChapterPresence, type PresenceChannelLike } from '@/hooks/useChapterPresence';

/**
 * 假总线：不模拟两个 hook 实例（TAB_ID 是模块级的，同进程里两个实例
 * 分不出彼此），而是直接往总线上注入「另一个标签页」的消息。
 */
class FakeChannel implements PresenceChannelLike {
  sent: Array<Record<string, unknown>> = [];
  closed = false;
  private listeners = new Set<(event: MessageEvent) => void>();

  postMessage(data: unknown): void {
    this.sent.push(data as Record<string, unknown>);
  }

  addEventListener(_type: 'message', listener: (event: MessageEvent) => void): void {
    this.listeners.add(listener);
  }

  removeEventListener(_type: 'message', listener: (event: MessageEvent) => void): void {
    this.listeners.delete(listener);
  }

  close(): void {
    this.closed = true;
  }

  /** 模拟总线上出现别的标签页的消息。 */
  emit(data: unknown): void {
    for (const listener of [...this.listeners]) {
      listener({ data } as MessageEvent);
    }
  }
}

function setup(chapterId: string) {
  const channel = new FakeChannel();
  const factory = () => channel;
  const view = renderHook(
    ({ id }: { id: string }) => useChapterPresence(id, factory),
    { initialProps: { id: chapterId } },
  );
  return { channel, ...view };
}

describe('useChapterPresence', () => {
  it('挂载即自报状态并请求他人自报', () => {
    const { channel } = setup('ch-1');

    const kinds = channel.sent.map(message => message.kind);
    expect(kinds).toContain('state');
    expect(kinds).toContain('hello');
    const state = channel.sent.find(message => message.kind === 'state');
    expect(state?.chapterId).toBe('ch-1');
  });

  it('别的标签页报了同一章 → 冲突为真；报的是别章 → 为假', () => {
    const { channel, result } = setup('ch-1');
    expect(result.current).toBe(false);

    act(() => { channel.emit({ kind: 'state', tabId: 'other', chapterId: 'ch-2' }); });
    expect(result.current).toBe(false);

    act(() => { channel.emit({ kind: 'state', tabId: 'other', chapterId: 'ch-1' }); });
    expect(result.current).toBe(true);
  });

  it('对端关页（bye）或切走（state null）后警告消失', () => {
    const { channel, result } = setup('ch-1');

    act(() => { channel.emit({ kind: 'state', tabId: 'other', chapterId: 'ch-1' }); });
    expect(result.current).toBe(true);

    act(() => { channel.emit({ kind: 'bye', tabId: 'other' }); });
    expect(result.current).toBe(false);

    act(() => { channel.emit({ kind: 'state', tabId: 'again', chapterId: 'ch-1' }); });
    expect(result.current).toBe(true);
    act(() => { channel.emit({ kind: 'state', tabId: 'again', chapterId: null }); });
    expect(result.current).toBe(false);
  });

  it('收到 hello 时应答自己的状态（新标签页靠这个看到全景）', () => {
    const { channel } = setup('ch-1');
    channel.sent.length = 0;

    act(() => { channel.emit({ kind: 'hello', tabId: 'other' }); });

    const state = channel.sent.find(message => message.kind === 'state');
    expect(state?.chapterId).toBe('ch-1');
    // 只回 state 不回 hello：回声就此止步，不能形成互相触发的风暴。
    expect(channel.sent.every(message => message.kind !== 'hello')).toBe(true);
  });

  it('没在编辑（chapterId 空串）时不报章节也不报冲突', () => {
    const { channel, result } = setup('');

    const state = channel.sent.find(message => message.kind === 'state');
    expect(state?.chapterId).toBeNull();

    act(() => { channel.emit({ kind: 'state', tabId: 'other', chapterId: 'ch-1' }); });
    expect(result.current).toBe(false);
  });

  it('切章后按新章判定冲突', () => {
    const { channel, result, rerender } = setup('ch-1');

    act(() => { channel.emit({ kind: 'state', tabId: 'other', chapterId: 'ch-2' }); });
    expect(result.current).toBe(false);

    rerender({ id: 'ch-2' });
    expect(result.current).toBe(true);
  });

  it('关标签页（pagehide）时广播 bye，别的标签页立刻解除警告', () => {
    const { channel } = setup('ch-1');
    channel.sent.length = 0;

    act(() => { window.dispatchEvent(new Event('pagehide')); });

    expect(channel.sent.some(message => message.kind === 'bye')).toBe(true);
  });

  it('卸载时自报离场（state null）并关闭总线', () => {
    const { channel, unmount } = setup('ch-1');
    channel.sent.length = 0;

    unmount();

    const state = channel.sent.find(message => message.kind === 'state');
    expect(state?.chapterId).toBeNull();
    expect(channel.closed).toBe(true);
  });

  it('畸形消息与自己的回声一律忽略', () => {
    const { channel, result } = setup('ch-1');

    act(() => {
      channel.emit(null);
      channel.emit('乱来');
      channel.emit({ kind: 'state' });
      channel.emit({ kind: '未知', tabId: 'x', chapterId: 'ch-1' });
    });

    expect(result.current).toBe(false);
  });
});
