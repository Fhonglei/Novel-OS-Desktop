import { act, renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { getReadiness } from '@/services/modelsClient';
import { useReadiness } from '@/hooks/useReadiness';

vi.mock('@/services/modelsClient', () => ({ getReadiness: vi.fn() }));

const mockedGetReadiness = vi.mocked(getReadiness);

describe('useReadiness', () => {
  it('读取 readiness 并提供显式刷新', async () => {
    mockedGetReadiness.mockResolvedValue({ ready: false, unbound_required_slots: ['creative_longform'], unbound_optional_slots: [], blocked_features: ['正文生成'], degraded_features: [], provider_issues: [] });
    const { result } = renderHook(() => useReadiness());
    await vi.waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.readiness?.unbound_required_slots).toEqual(['creative_longform']);
    await act(async () => { await result.current.refresh(); });
    expect(mockedGetReadiness).toHaveBeenCalledTimes(2);
  });

  it('读取失败时不把状态伪装为就绪', async () => {
    mockedGetReadiness.mockRejectedValue(new Error('后端不可用'));
    const { result } = renderHook(() => useReadiness());
    await vi.waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.readiness).toBeNull();
    expect(result.current.error).toContain('后端不可用');
  });
});
