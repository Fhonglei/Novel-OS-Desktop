/** 本章任务入口以持久化状态和真实产物为准，列表中消失不等于生成成功。 */
import { useCallback, useEffect, useRef, useState } from 'react';

import { MkScope } from '@/components/MkScope';
import { countWords } from '@/features/manuscript/wordCount';
import { useVisiblePolling } from '@/hooks/useVisiblePolling';
import { findLatestChapterTask } from '@/services/chapterTaskClient';
import {
  getCandidates, getFindings, getJob, getWorkflowState, selectCandidate,
  type JobView, type WorkflowSnapshot,
} from '@/services/wizardClient';
import type { Candidate } from '@/types/candidate';
import '@/styles/chapter-task.css';

const ACTIVE_STATUSES = ['pending', 'running', 'paused', 'awaiting_user'];
const SELECTABLE_STATUSES = ['running', 'paused', 'awaiting_user'];
const STATUS: Record<string, string> = {
  pending: '等待开始', running: '正在执行', paused: '已暂停', awaiting_user: '等待你处理',
  failed: '执行失败', cancelled: '已停止', completed: '任务已结束',
};

function planLetter(ordinal: number): string {
  return ordinal >= 1 && ordinal <= 26 ? String.fromCharCode(64 + ordinal) : String(ordinal);
}

function hasSavedDraft(snapshot: WorkflowSnapshot | null): boolean {
  return Boolean(snapshot?.prose_draft?.trim()) && (
    snapshot?.completed_nodes.includes('prepare_canon_proposals') === true
    || snapshot?.awaiting_explicit_commit === true
  );
}

interface Props {
  projectId: string;
  chapterId: string;
  readOnly: boolean;
  /** 仅在观测到当前任务完成且草稿确已落库时通知；调用方继续保护未保存正文。 */
  onJobFinished?: (() => void) | undefined;
  onOpenWorkflow?: ((jobId: string) => void) | undefined;
}

export function CandBar(props: Props) {
  if (props.readOnly || !props.projectId || !props.chapterId) return null;
  // 用作品和章节一起界定实例，换章首帧便隔离候选、确认框以及尚未返回的请求。
  return <ChapterTaskBar key={JSON.stringify([props.projectId, props.chapterId])} {...props} />;
}

function ChapterTaskBar({ projectId, chapterId, onJobFinished, onOpenWorkflow }: Props) {
  const [job, setJob] = useState<JobView | null>(null);
  const [snapshot, setSnapshot] = useState<WorkflowSnapshot | null>(null);
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  const [confirming, setConfirming] = useState<{ jobId: string; id: string; findings: number } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const alive = useRef(true);
  const requestVersion = useRef(0);
  const request = useRef<AbortController | null>(null);
  const knownJob = useRef<JobView | null>(null);
  const observedActive = useRef<string | null>(null);
  const notifiedDraft = useRef<string | null>(null);
  const finishedCallback = useRef(onJobFinished);
  finishedCallback.current = onJobFinished;

  const load = useCallback(async () => {
    const version = ++requestVersion.current;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const current = () => alive.current && version === requestVersion.current;
    try {
      const latest = await findLatestChapterTask(projectId, chapterId, controller.signal);
      if (!current()) return;
      // 找不到列表记录时仍核查上一条任务，不能把失败、取消或列表变动当作成功。
      const candidateJob = latest ?? knownJob.current;
      if (candidateJob === null) {
        setJob(null); setSnapshot(null); setCandidates([]); setRefreshError(null);
        return;
      }
      const nextJob = await getJob(candidateJob.job_id);
      if (!current()) return;
      if (nextJob.project_id !== projectId || nextJob.chapter_id !== chapterId) {
        throw new Error('任务与当前章节不匹配，请刷新后重试。');
      }
      const changedJob = knownJob.current?.job_id !== nextJob.job_id;
      knownJob.current = nextJob;
      setJob(nextJob);
      if (changedJob) {
        setSnapshot(null); setCandidates([]); setConfirming(null); setError(null);
      }
      if (!SELECTABLE_STATUSES.includes(nextJob.status)) setConfirming(null);
      if (ACTIVE_STATUSES.includes(nextJob.status)) observedActive.current = nextJob.job_id;
      const [stateResult, candidateResult] = await Promise.allSettled([
        getWorkflowState(nextJob.job_id), getCandidates(nextJob.job_id),
      ]);
      if (!current()) return;
      const problems: string[] = [];
      if (stateResult.status === 'fulfilled') {
        const nextSnapshot = stateResult.value;
        if (nextSnapshot.job_id !== nextJob.job_id) throw new Error('任务产物不匹配，请刷新后重试。');
        setSnapshot(nextSnapshot);
        const notificationKey = nextJob.job_id + ':' + (nextSnapshot.draft_hash ?? nextSnapshot.prose_draft);
        if (nextJob.status === 'completed' && observedActive.current === nextJob.job_id
          && hasSavedDraft(nextSnapshot) && notifiedDraft.current !== notificationKey) {
          notifiedDraft.current = notificationKey;
          finishedCallback.current?.();
        }
      } else {
        problems.push('任务产物暂未读到');
      }
      if (candidateResult.status === 'fulfilled') setCandidates(candidateResult.value.items ?? []);
      else problems.push('候选稿暂未读到');
      setRefreshError(problems.length ? problems.join('，') + '，请重试。' : null);
    } catch (caught) {
      if (current() && !controller.signal.aborted) {
        setRefreshError(caught instanceof Error ? caught.message : '任务状态未能刷新，请重试。');
      }
    }
  }, [projectId, chapterId]);

  useEffect(() => {
    alive.current = true;
    void load();
    return () => {
      alive.current = false;
      requestVersion.current += 1;
      request.current?.abort();
    };
  }, [load]);

  // 无任务时也定期发现新任务；暂停、人审仍须感知向导里的继续和停止操作。
  useVisiblePolling(() => { void load(); }, job && ACTIVE_STATUSES.includes(job.status) ? 5000 : 15000, !busy);

  const isCurrentJob = (id: string) => alive.current && knownJob.current?.job_id === id;
  function startAction() {
    requestVersion.current += 1;
    request.current?.abort();
    setBusy(true); setError(null);
  }

  async function doSelect(jobId: string, candidateId: string) {
    const response = await selectCandidate(jobId, candidateId);
    if (!isCurrentJob(jobId)) return;
    setCandidates(response.items ?? []);
    setConfirming(null);
    await load();
  }

  async function requestSelect(candidate: Candidate) {
    if (!job || busy || candidate.selected || candidate.status === 'stale'
      || !SELECTABLE_STATUSES.includes(job.status) || refreshError) return;
    const jobId = job.job_id;
    startAction();
    try {
      const findings = await getFindings(jobId) as { items?: unknown[] };
      if (!isCurrentJob(jobId)) return;
      const count = findings.items?.length ?? 0;
      if (count > 0) setConfirming({ jobId, id: candidate.candidate_id, findings: count });
      else await doSelect(jobId, candidate.candidate_id);
    } catch (caught) {
      if (isCurrentJob(jobId)) setError(caught instanceof Error ? caught.message : '选择候选失败，请重试。');
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  async function confirmSelect() {
    if (!confirming || busy || !isCurrentJob(confirming.jobId)) return;
    const choice = confirming;
    startAction();
    try {
      await doSelect(choice.jobId, choice.id);
    } catch (caught) {
      if (isCurrentJob(choice.jobId)) setError(caught instanceof Error ? caught.message : '选择候选失败，请重试。');
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  if (!job && !refreshError) return null;
  const running = job?.status === 'pending' || job?.status === 'running';
  const proseCommitted = snapshot?.prose_committed === true;
  const savedDraft = job?.status === 'completed' && hasSavedDraft(snapshot);
  const blueprintOnly = job?.status === 'completed' && snapshot?.operation === 'blueprint_generate';
  const label = proseCommitted ? '本轮正文已确认' : savedDraft ? '草稿已准备好' : blueprintOnly && snapshot?.blueprint ? '蓝图已生成'
    : STATUS[job?.status ?? ''] ?? '任务状态待核对';
  const detail = job?.status === 'failed' ? job.error_detail || '任务未完成，打开任务可查看原因并重试。'
    : job?.status === 'cancelled' ? '本次任务已停止，当前正文仍可继续编辑。'
      : proseCommitted ? '可继续写作，或查看后续处理与待确认的设定变化。'
        : savedDraft ? '本轮草稿已生成，可继续查看正文与设定确认。'
        : blueprintOnly ? '下一步确认蓝图与生成参数，再生成正文。'
          : job?.status === 'completed' ? '本次执行已经结束，打开任务核对产物。'
            : job?.status === 'awaiting_user' ? '打开任务审阅候选稿，决定接受、再改或放弃。'
              : job?.status === 'paused' ? '可打开任务继续执行，当前正文仍可编辑。'
                : job?.progress_note || '任务正在准备，可继续编辑正文。';
  const canSelect = job !== null && SELECTABLE_STATUSES.includes(job.status);

  return <MkScope>
    {job && <div className="cand-task-summary" data-status={job.status} role="group" aria-label="本章最近一次任务">
      <div className="cand-task-main">
        <p><span className="tag">{label}</span><span className="hint">本章最近一次任务</span></p>
        <p className="hint">{detail}</p>
      </div>
      {onOpenWorkflow && <button type="button" className="btn small"
        onClick={() => onOpenWorkflow(job.job_id)}>
        {proseCommitted ? '查看确认结果' : savedDraft ? '继续确认本章' : ACTIVE_STATUSES.includes(job.status) ? '继续当前任务' : blueprintOnly ? '继续生成本章' : '查看任务'}
      </button>}
    </div>}
    {canSelect && candidates.length > 0 && <div className="cand-bar" role="group" aria-label="草稿候选切换">
      <span className="lbl">候选</span>
      {candidates.map(candidate => {
        const stale = candidate.status === 'stale';
        return <button key={candidate.candidate_id} type="button"
          className={'cand' + (candidate.selected ? ' on' : '')}
          disabled={stale || busy || Boolean(refreshError)}
          title={stale ? '正文已变化，这一稿不能再选用' : candidate.selected ? '当前进入审校的就是这一稿' : undefined}
          aria-pressed={candidate.selected} onClick={() => void requestSelect(candidate)}>
          {'方案 ' + planLetter(candidate.ordinal) + ' · ' + (stale ? '已失效' : countWords(candidate.content).toLocaleString('zh-CN') + ' 字')}
        </button>;
      })}
      <span className="hint">{running ? '任务进行中，候选可能继续增加'
        : '选中的稿子进入审校与入库流程，不直接替换这里的正文'}</span>
    </div>}
    {confirming && canSelect && <div className="candidate-confirm" role="group" aria-label="确认换稿">
      <p>换稿后，当前这 {confirming.findings} 条审校结论不再适用于新稿，需要重新审校。修订补丁也将重新准备。</p>
      <div className="candidate-confirm-actions">
        <button type="button" className="btn primary small" disabled={busy} onClick={() => void confirmSelect()}>确认换稿</button>
        <button type="button" className="btn small" disabled={busy} onClick={() => setConfirming(null)}>取消</button>
      </div>
    </div>}
    {refreshError && <div className="cand-task-error" role="status">
      <span>{refreshError}</span>
      <button type="button" className="btn small" disabled={busy} onClick={() => void load()}>刷新任务</button>
    </div>}
    {error && <p className="op-error" role="alert">{error}
      <button type="button" className="btn-sm" onClick={() => setError(null)}>知道了</button>
    </p>}
  </MkScope>;
}
