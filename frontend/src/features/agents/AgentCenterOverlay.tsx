/** Agent 中心：协作记录与职责配置分别展示，切换作品时重建状态。 */
import { useCallback, useEffect, useState } from 'react';
import { AgentCenter } from './AgentCenter';
import { CurrentCollaboration } from './CurrentCollaboration';
import { listAgents } from '@/services/modelsClient';
import type { AgentModelStatus, ReadinessReport } from '@/types/models';
interface Props {
  projectId: string; readiness: ReadinessReport | null;
  onOpenPrompts?: ((agentId: string) => void) | undefined;
  onOpenSettings?: (() => void) | undefined;
  onOpenJob?: ((jobId: string, chapterId: string) => void) | undefined;
  onOpenMemory?: (() => void) | undefined;
  initialAgentId?: string | null;
}
export function AgentCenterOverlay({ projectId, readiness, onOpenPrompts, onOpenSettings,
  onOpenJob, onOpenMemory, initialAgentId = null }: Props) {
  const [mode, setMode] = useState(initialAgentId ? 'roles' : 'current');
  const [agents, setAgents] = useState<AgentModelStatus[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => {
    setLoading(true);
    try { setAgents(await listAgents()); setError(null); }
    catch (e) { setError(e instanceof Error ? e.message : '读取 Agent 清单失败。'); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  return <div className="agent-center-shell">
    <div className="agent-center-tabs" role="group" aria-label="Agent 中心视图">
      <button type="button" aria-pressed={mode === 'current'} onClick={() => setMode('current')}>当前协作</button>
      <button type="button" aria-pressed={mode === 'roles'} onClick={() => setMode('roles')}>全部职责</button>
      <span>按需分工，成果可追溯</span>
    </div>
    {mode === 'current' ? <CurrentCollaboration key={projectId} projectId={projectId} onOpenJob={onOpenJob} onOpenMemory={onOpenMemory} />
      : <AgentCenter agents={agents} loading={loading} error={error} onRetry={() => void load()}
        onOpenPrompts={onOpenPrompts} onOpenSettings={onOpenSettings} initialAgentId={initialAgentId}
        aiStyleSlotBound={readiness === null || !readiness.unbound_optional_slots.includes('ai_style_detection')} />}
  </div>;
}
