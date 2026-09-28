import type { ConnectionTestResult } from '@/types/models';

/** 每条结果携带发起测试时的对象，切页或切服务商不会改变它的归属。 */
export interface ModelConnectionTest {
  providerId: string;
  providerName: string;
  modelConfigId: string | null;
  wireModelId: string;
  result: ConnectionTestResult | null;
  error: string | null;
  testedAt: string;
}

export function modelTestKey(providerId: string, modelConfigId: string | null, wireModelId: string) {
  return JSON.stringify([providerId, modelConfigId, wireModelId]);
}
