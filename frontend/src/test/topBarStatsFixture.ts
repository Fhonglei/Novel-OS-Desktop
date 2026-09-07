import { vi } from 'vitest';

import type { TopBarStats } from '@/hooks/useTopBarStats';

/**
 * 顶栏统计的测试替身。
 *
 * 默认全空（`null`），对应「还没取到」那一档——顶栏此时显示「—」。
 * 默认选空值而不是随手给几个数字：多数用例根本不关心这几个胶囊，
 * 给了数字反而要读代码才知道那些数字是不是断言的一部分。
 */
export function topBarStatsStub(overrides: Partial<TopBarStats> = {}): TopBarStats {
  return {
    pendingCanon: null,
    totalTokens: null,
    cost: null,
    costIsPartial: false,
    refresh: vi.fn(),
    ...overrides,
  };
}
