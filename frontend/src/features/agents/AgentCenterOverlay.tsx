/**
 * Agent 中心的数据外壳（交接文档阶段 8）。
 *
 * 把取数与状态从展示组件里分出来：`AgentCenter` 是纯展示，
 * 便于用固定入参逐条钉住「数量与分类来自真实 API」这类断言。
 */

import { useCallback, useEffect, useState } from 'react';

import { AgentCenter } from '@/features/agents/AgentCenter';
import { EMPTY_WORKFLOW, type WorkflowState } from '@/features/agents/WorkflowTimeline';
import { fetchJobNodeEvents, fetchJobs } from '@/services/inspectorClient';
import { listAgents } from '@/services/modelsClient';
import type { JobStatus } from '@/types/inspector';
import type { AgentModelStatus, ReadinessReport } from '@/types/models';

interface Props {
  /** 时间线按项目取最近任务。没选项目时不取，走空态。 */
  projectId: string;
  /** readiness 由外壳统一维护，这里只读它判断可选槽位有没有绑。 */
  readiness: ReadinessReport | null;
  onOpenPrompts?: (() => void) | undefined;
  onOpenSettings?: (() => void) | undefined;
}

/**
 * 挑「当前工作流」展示哪个任务：活跃的优先，其次最近一条。
 *
 * 用户打开这一页多半是想看正在跑的任务；没有在跑的，看最近一次
 * 是怎么执行的也有意义（尤其失败之后回来查停在哪）。
 */
const ACTIVE: JobStatus[] = ['pending', 'running', 'awaiting_user', 'paused'];

export function AgentCenterOverlay({ projectId, readiness, onOpenPrompts, onOpenSettings }: Props) {
  const [agents, setAgents] = useState<AgentModelStatus[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [workflow, setWorkflow] = useState<WorkflowState>(EMPTY_WORKFLOW);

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

  const loadWorkflow = useCallback(async () => {
    if (projectId === '') {
      setWorkflow(EMPTY_WORKFLOW);
      return;
    }
    setWorkflow(current => ({ ...current, loading: true }));
    try {
      /*
       * 列表按 created_at 倒序，活跃任务几乎总在最前，20 条足够覆盖
       * 「几条已完成的排在一个活跃任务前面」的情况。
       */
      const jobs = await fetchJobs({ projectId, limit: 20 });
      const job = jobs.items.find(item => ACTIVE.includes(item.status))
        ?? jobs.items[0] ?? null;
      const events = job === null ? null : await fetchJobNodeEvents(job.job_id);
      setWorkflow({ job, events, loading: false, error: null });
    } catch (caught) {
      setWorkflow(current => ({
        ...current,
        loading: false,
        error: caught instanceof Error ? caught.message : '读取任务记录失败。',
      }));
    }
  }, [projectId]);

  useEffect(() => { void loadWorkflow(); }, [loadWorkflow]);

  /*
   * 任务还在往前走时轮询刷新（5s）。SSE 是向导在用的实时通道；
   * 这一页是「回放 + 概览」，轮询的一致性代价低得多，也不用管断线重连。
   * awaiting_user / paused 不轮询：状态只会因用户操作而变，
   * 而操作发生在向导里——那时这个覆盖层已经关了，重新打开会重新取。
   */
  useEffect(() => {
    const status = workflow.job?.status;
    if (status !== 'pending' && status !== 'running') return;
    const timer = window.setInterval(() => { void loadWorkflow(); }, 5000);
    return () => window.clearInterval(timer);
  }, [workflow.job?.status, loadWorkflow]);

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
    workflow={workflow}
    onRetryWorkflow={() => void loadWorkflow()}
  />;
}
