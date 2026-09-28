import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { usePanelData } from '@/hooks/usePanelData';

describe('面板数据的章节隔离', () => {
  it('切到空选择后，旧请求返回也不会重现旧章数据', async () => {
    let finish!: (value: string) => void;
    const pending = new Promise<string>(resolve => { finish = resolve; });
    const view = renderHook(({ id }) => usePanelData(() => id ? pending : null, [id], '读取失败'), {
      initialProps: { id: 'c1' },
    });
    view.rerender({ id: '' });
    await act(async () => { finish('上一章'); });
    expect(view.result.current.data).toBeNull();
    expect(view.result.current.loading).toBe(false);
  });

  it('同章刷新失败保留数据，换章失败不冒用旧数据', async () => {
    const fetcher = vi.fn().mockResolvedValueOnce('第一章').mockRejectedValue(new Error('网络失败'));
    const view = renderHook(({ id }) => usePanelData(() => fetcher(), [id], '读取失败'), {
      initialProps: { id: 'c1' },
    });
    await waitFor(() => expect(view.result.current.data).toBe('第一章'));
    await act(async () => { await view.result.current.reload(); });
    expect(view.result.current.data).toBe('第一章');
    expect(view.result.current.error).toBe('网络失败');
    view.rerender({ id: 'c2' });
    expect(view.result.current.data).toBeNull();
    await waitFor(() => expect(view.result.current.loading).toBe(false));
    expect(view.result.current.data).toBeNull();
  });
});
