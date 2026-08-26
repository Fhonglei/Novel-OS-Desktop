import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { useOperation } from '@/hooks/useOperation';

describe('useOperation', () => {
  it('取消会 abort 正在等待的请求，并准确提示已停止等待', async () => {
    const { result } = renderHook(() => useOperation());
    let signal: AbortSignal | undefined;
    let rejectTask: ((error: Error) => void) | undefined;
    const pending = new Promise<void>((_resolve, reject) => {
      rejectTask = reject;
    });

    let running: Promise<void | undefined> | undefined;
    act(() => {
      running = result.current.run('读取测试数据', async nextSignal => {
        signal = nextSignal;
        await pending;
      });
    });
    expect(result.current.operation.status).toBe('running');
    expect(result.current.operation.cancellable).toBe(true);

    act(() => result.current.cancel());
    expect(signal?.aborted).toBe(true);
    expect(result.current.operation.status).toBe('cancelling');

    await act(async () => {
      rejectTask?.(new DOMException('The operation was aborted.', 'AbortError'));
      await running;
    });
    expect(result.current.operation.notice).toContain('已停止等待');
    expect(result.current.operation.notice).toContain('后端可能仍在处理');
    expect(result.current.entries.at(-1)?.message).toContain('已取消等待');
  });
});
