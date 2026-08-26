/**
 * Agent 中心的数据外壳（交接文档阶段 8）。
 *
 * 把取数与状态从展示组件里分出来：`AgentCenter` 是纯展示，
 * 便于用固定入参逐条钉住「数量与分类来自真实 API」这类断言。
 */

import { useCallback, useEffect, useState } from 'react';

import { AgentCenter } from '@/features/agents/AgentCenter';
import { listAgents } from '@/services/modelsClient';
import type { AgentModelStatus, ReadinessReport } from '@/types/models';

interface Props {
  /** readiness 由外壳统一维护，这里只读它判断可选槽位有没有绑。 */
  readiness: ReadinessReport | null;
  onOpenPrompts?: (() => void) | undefined;
  onOpenSettings?: (() => void) | undefined;
}

export function AgentCenterOverlay({ readiness, onOpenPrompts, onOpenSettings }: Props) {
  const [agents, setAgents] = useState<AgentModelStatus[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setAgents(await listAgents());
      setError(null);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '读取 Agent 清单失败。');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  /*
   * `ai_style_detection` 在未绑定可选槽位清单里就是「没绑」。
   * readiness 还没取到时按已绑定处理：那时显示「降级」是在陈述一个未知的事实，
   * 而这一页会在 readiness 到位后立刻重渲染。
   */
  const aiStyleSlotBound = readiness === null
    || !readiness.unbound_optional_slots.includes('ai_style_detection');

  return <AgentCenter
    agents={agents}
    loading={loading}
    error={error}
    onRetry={() => void load()}
    onOpenPrompts={onOpenPrompts}
    onOpenSettings={onOpenSettings}
    aiStyleSlotBound={aiStyleSlotBound}
  />;
}
