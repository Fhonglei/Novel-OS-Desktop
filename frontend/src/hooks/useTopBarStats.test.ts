import { renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { useTopBarStats } from '@/hooks/useTopBarStats';
import { fetchDashboard } from '@/services/dashboardClient';
import { fetchUsageSummary } from '@/services/inspectorClient';

vi.mock('@/services/dashboardClient', () => ({ fetchDashboard: vi.fn() }));
vi.mock('@/services/inspectorClient', () => ({ fetchUsageSummary: vi.fn() }));

const dashboard = (pending: number) => ({
  projects: [{ project_id: 'p1', pending_proposal_count: pending }],
});

const usage = (runCount: number) => ({
  run_count: runCount, total_tokens: 1234, cost: 0.5, cost_is_partial: false,
});

describe('useTopBarStats', () => {
  beforeEach(() => {
    vi.mocked(fetchDashboard).mockReset().mockResolvedValue(dashboard(3) as never);
    vi.mocked(fetchUsageSummary).mockReset().mockResolvedValue(usage(7) as never);
  });

  it('读到两个聚合的值', async () => {
    const { result } = renderHook(() => useTopBarStats('p1'));
    await waitFor(() => expect(result.current.pendingCanon).toBe(3));
    expect(result.current.totalTokens).toBe(1234);
    expect(result.current.cost).toBe(0.5);
  });

  /*
   * 这一条是拆分 effect 的理由本身。
   *
   * dashboard 把**所有**项目的 pending 加起来，换项目它的值不会变；而它要扫全部
   * 项目，是这一屏最贵的请求之一。原先两个请求共用一个 `[projectId]` 依赖，
   * 每切一次项目就白拉一遍。
   *
   * 断言必须同时查两边：只断言 dashboard 没重拉的话，把 usage 也一起挂到 `[]`
   * 上会让这条测试继续绿——而那是个真缺陷（切了项目 token 数还是上一个项目的）。
   */
  it('切项目只重拉用量，不重拉跨项目的 dashboard', async () => {
    const { result, rerender } = renderHook(
      ({ projectId }) => useTopBarStats(projectId),
      { initialProps: { projectId: 'p1' } },
    );
    await waitFor(() => expect(result.current.pendingCanon).toBe(3));
    expect(fetchDashboard).toHaveBeenCalledTimes(1);
    expect(fetchUsageSummary).toHaveBeenCalledTimes(1);

    rerender({ projectId: 'p2' });
    await waitFor(() => expect(fetchUsageSummary).toHaveBeenCalledTimes(2));
    expect(fetchUsageSummary).toHaveBeenLastCalledWith('p2');
    expect(fetchDashboard).toHaveBeenCalledTimes(1);
  });

  /** 空项目 id 表示全局范围，要传 undefined，不能把空串发上去。 */
  it('空项目 id 按全局范围取用量', async () => {
    renderHook(() => useTopBarStats(''));
    await waitFor(() => expect(fetchUsageSummary).toHaveBeenCalledWith(undefined));
  });

  it('对外的 refresh 把两个都重拉一遍', async () => {
    const { result } = renderHook(() => useTopBarStats('p1'));
    await waitFor(() => expect(result.current.pendingCanon).toBe(3));

    result.current.refresh();
    await waitFor(() => expect(fetchDashboard).toHaveBeenCalledTimes(2));
    expect(fetchUsageSummary).toHaveBeenCalledTimes(2);
  });

  /*
   * 没有调用记录时显示「—」而不是 0：0 是「确实花了 0 元」，— 是「还不知道」。
   * 顶栏是常驻元信息，把「不知道」显示成 0 会让用户以为统计是通的。
   */
  it('没有调用记录时留空而不是显示 0', async () => {
    vi.mocked(fetchUsageSummary).mockResolvedValue(usage(0) as never);
    const { result } = renderHook(() => useTopBarStats('p1'));
    await waitFor(() => expect(result.current.pendingCanon).toBe(3));
    expect(result.current.totalTokens).toBeNull();
    expect(result.current.cost).toBeNull();
  });

  /** 一个失败不该带崩另一个——两个胶囊是各自独立的事实。 */
  it('用量读失败时 Canon 数照显示', async () => {
    vi.mocked(fetchUsageSummary).mockRejectedValue(new Error('读取失败'));
    const { result } = renderHook(() => useTopBarStats('p1'));
    await waitFor(() => expect(result.current.pendingCanon).toBe(3));
    expect(result.current.totalTokens).toBeNull();
  });
});
