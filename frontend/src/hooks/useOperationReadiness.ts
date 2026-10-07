import { useEffect, useState } from 'react';
import { getOperationReadiness } from '@/services/modelsClient';
import type { OperationReadiness, ReadinessReport } from '@/types/models';

/** 专项与修订轮次会改变实际消费者，旧默认报告不能覆盖本轮选择。 */
export function useOperationReadiness(report: ReadinessReport | null, operation: string, checks: string[], rounds: number) {
  const key = `${operation}:${checks.join(',')}:${rounds}`;
  const [state, setState] = useState<{ key: string; report: ReadinessReport; value?: OperationReadiness; error?: string } | null>(null);
  useEffect(() => {
    if (!report?.operations) return;
    let active = true;
    void getOperationReadiness(operation, checks, rounds).then(value => {
      if (active) setState({ key, report, value });
    }).catch(error => {
      if (active) setState({ key, report, error: error instanceof Error ? error.message : '读取本次操作的模型配置失败。' });
    });
    return () => { active = false; };
    // key 已包含数组内容，避免每次渲染重新查询。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [report, key]);
  const current = state?.key === key && state.report === report ? state : null;
  return { value: current?.value, error: current?.error, loading: Boolean(report?.operations && !current) };
}
