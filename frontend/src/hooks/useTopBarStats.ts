/**
 * 顶栏右侧那几个状态胶囊的数据（设计稿 `.top-actions` 的 Canon / Token / 费用）。
 *
 * ## 为什么单独一个 hook 而不是塞进 useReadiness
 *
 * 这三个数字来自两个互不相干的后端聚合：Canon 待确认数在 dashboard，
 * token 与费用在 usage。它们的失败也互不影响——用量取不到时 Canon 数仍该
 * 显示。合进 readiness 会让「模型有没有绑好」这件事被一次用量请求的失败带崩。
 *
 * ## 取不到就显示「—」，不显示 0
 *
 * 设计稿里首次启动那一档写的是 `<b style="color:var(--faint)">—</b>`：
 * 还没有任何调用记录时显示破折号。0 是「确实花了 0 元」，— 是「还不知道」。
 * 顶栏是常驻元信息，把「不知道」显示成 0 会让用户以为统计是通的。
 */

import { useCallback, useEffect, useState } from 'react';

import { fetchDashboard } from '@/services/dashboardClient';
import { fetchUsageSummary } from '@/services/inspectorClient';

export interface TopBarStats {
  /** 待确认的 Canon 变更条数。null = 还没取到。 */
  pendingCanon: number | null;
  /** 累计 token。null = 还没取到或没有调用记录。 */
  totalTokens: number | null;
  /** 累计费用。null = 还没取到。 */
  cost: number | null;
  /** 金额被低估（有调用没配价格）。文案要说明，否则用户会当成账单。 */
  costIsPartial: boolean;
  refresh: () => void;
}

/** 12_800_000 → 12.8M。顶栏空间小，长数字会把别的胶囊挤掉。 */
export function formatTokens(value: number): string {
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1)}K`;
  return String(value);
}

/** 金额。小于 1 元时多给两位，否则一堆 $0.00 分不出大小。 */
export function formatCost(value: number): string {
  return value >= 1 ? `$${value.toFixed(2)}` : `$${value.toFixed(4)}`;
}

export function useTopBarStats(projectId: string): TopBarStats {
  const [pendingCanon, setPendingCanon] = useState<number | null>(null);
  const [totalTokens, setTotalTokens] = useState<number | null>(null);
  const [cost, setCost] = useState<number | null>(null);
  const [costIsPartial, setCostIsPartial] = useState(false);

  /*
   * 两个请求各自 catch、各自一个 effect。
   *
   * 各自 catch：一个失败不该把另一个的结果也丢掉——顶栏胶囊是各自独立的事实，
   * 没有「要么全有要么全无」的道理。
   *
   * 各自一个 effect 而不是合成一个：Canon 待确认数是**跨项目**聚合
   * （dashboard 把所有项目的 pending 加起来），换项目它的值不会变。原先两个请求
   * 挂在同一个 `[projectId]` 依赖上，于是每切一次项目就白拉一次 dashboard——
   * 那个接口要扫全部项目，是这一屏最贵的请求之一。
   */
  const refreshCanon = useCallback(() => {
    void fetchDashboard()
      .then(data => {
        const total = data.projects.reduce(
          (sum, item) => sum + item.pending_proposal_count, 0,
        );
        setPendingCanon(total);
      })
      .catch(() => setPendingCanon(null));
  }, []);

  const refreshUsage = useCallback(() => {
    void fetchUsageSummary(projectId === '' ? undefined : projectId)
      .then(usage => {
        // run_count 为 0 时不显示 0 token，显示「还没有调用」——见文件头。
        setTotalTokens(usage.run_count === 0 ? null : usage.total_tokens);
        setCost(usage.run_count === 0 ? null : usage.cost);
        setCostIsPartial(usage.cost_is_partial);
      })
      .catch(() => { setTotalTokens(null); setCost(null); });
  }, [projectId]);

  useEffect(() => { refreshCanon(); }, [refreshCanon]);
  useEffect(() => { refreshUsage(); }, [refreshUsage]);

  /*
   * 对外仍然是一个 refresh：调用方要的是「把顶栏数字刷新一遍」，
   * 不该让它去关心内部分了几个请求。
   */
  const refresh = useCallback(() => {
    refreshCanon();
    refreshUsage();
  }, [refreshCanon, refreshUsage]);

  return { pendingCanon, totalTokens, cost, costIsPartial, refresh };
}
