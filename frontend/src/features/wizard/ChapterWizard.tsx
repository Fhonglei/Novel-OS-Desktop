/** 七步生成流程以任务产物为依据，任何草稿仍须先人审、再确认正文与设定。 */
import { useCallback, useEffect, useRef, useState } from 'react';

import { CopyableCode } from '@/components/CopyableCode';
import { InterceptBar, gateIntercept } from '@/components/InterceptBar';
import { CanonConfirmPanel } from '@/features/phase9/CanonConfirmPanel';
import { BlueprintView } from '@/features/wizard/BlueprintView';
import { CandidateCards } from '@/features/wizard/CandidateCards';
import { FallbackGate } from '@/features/wizard/FallbackGate';
import { PlanPicker } from '@/features/wizard/PlanPicker';
import { recommendSpecialists } from '@/features/wizard/specialistRecommendations';
import { useOperationReadiness } from '@/hooks/useOperationReadiness';
import { ensureOperationReady } from '@/services/modelsClient';
import { countWords } from '@/features/manuscript/wordCount';
import { fetchChapterTargetWords } from '@/services/chapterTargetWordsClient';
import { fetchGenerationParams } from '@/services/novelClient';
import { consumeSse } from '@/services/sseClient';
import {
  cancelJob, generateBlueprint, generateChapter, getCandidates, getFindings, getJob,
  getWorkflowState, listUnfinishedJobs, pauseJob, rerunNode, resumeJob,
  resolveHumanReview, saveBlueprint, saveGenerationDefaults, selectCandidate, streamJob,
} from '@/services/wizardClient';
import type { JobView, SpecialistCheck, WorkflowSnapshot } from '@/services/wizardClient';
import type { ChapterBlueprint } from '@/types/blueprint';
import type { Candidate } from '@/types/candidate';
import type { GenerationParams } from '@/types/novel';
import type { OperationController } from '@/hooks/useOperation';
import type { ReadinessReport } from '@/types/models';
import type { SettingsFocus } from '@/types/ui';
import '@/styles/wizard.css';

interface Finding { severity?: string; description?: string; message?: string; detail?: string; [key: string]: unknown }
const PHASES = [
  { name: '准备', steps: [{ n: 1, label: '目标' }, { n: 2, label: '蓝图' }, { n: 3, label: '计划' }, { n: 4, label: '参数' }] },
  { name: '生成', steps: [{ n: 5, label: '执行' }] },
  { name: '收尾', steps: [{ n: 6, label: '审阅' }, { n: 7, label: '确认本章' }] },
];
const STATUS: Record<string, string> = {
  pending: '等待执行', running: '执行中', paused: '已暂停', awaiting_user: '等待作者审阅',
  completed: '任务已完成', failed: '执行失败', cancelled: '已停止',
};
const NODE: Record<string, string> = {
  confirm_intent: '确认目标', build_context: '准备上下文', update_outline: '核对近纲',
  plan_chapter: '生成章节蓝图', plan_pacing: '规划节奏', plan_foreshadow: '规划伏笔',
  collect_constraints: '收集人物与世界约束', quality_gate_blueprint: '检查蓝图', write_prose: '撰写正文',
  review_editorial: '综合审稿', check_continuity: '检查连续性', check_redline: '检查红线',
  validate_facts: '核验事实', review_specialists: '按需专项复核', review_selection: '综合检查选区',
  detect_ai_style: '检查文风', aggregate_findings: '汇总意见', quality_gate_revision: '评估修订结果',
  revise_draft: '生成修订补丁', apply_revision: '应用草稿修订', reset_review_cycle: '准备重新审校',
  human_review_gate: '等待作者审阅', prepare_canon_proposals: '准备本章确认清单',
};
const SEVERITY: Record<string, string> = { blocker: '阻断问题', major: '重要问题', minor: '一般建议' };
const TERMINAL_STATUSES = new Set(['completed', 'failed', 'cancelled']);
const NODE_ROLE: Record<string, string> = {
  update_outline: '大纲导演', plan_chapter: '剧情规划', plan_pacing: '节奏控制员',
  plan_foreshadow: '伏笔追踪员', collect_constraints: '人物与世界观守护者', write_prose: '正文写手',
  review_editorial: '综合审稿', check_continuity: '连续性检查员',
  check_redline: '红线检查员', detect_ai_style: '文风检查员', revise_draft: '修订写手',
};
const SYSTEM_NODES = new Set([
  'confirm_intent', 'build_context', 'quality_gate_blueprint', 'aggregate_findings',
  'quality_gate_revision', 'apply_revision', 'reset_review_cycle', 'prepare_canon_proposals', 'validate_facts',
]);
type ProgressKind = 'blueprint' | 'plans' | 'generate' | 'pause' | 'resume' | 'stop' | 'retry' | 'revise';
interface WizardNotice {
  message: string;
  failed: boolean;
  progress?: { jobId: string; kind: ProgressKind };
}
/** 同一任务接口已有这些时间字段；局部补充类型，不引入第二套计时来源。 */
interface TimedJobView extends JobView { updated_at?: string; finished_at?: string | null }

function currentNotice(notice: WizardNotice | null, job: JobView | null, state: WorkflowSnapshot | null): WizardNotice | null {
  if (!notice?.progress) return notice;
  if (!job || notice.progress.jobId !== job.job_id) return null;
  const result = (message: string, failed = false) => ({ message, failed });
  if (job.status === 'failed') return result('任务执行失败，已产生的内容仍保留。请查看失败原因后重试。', true);
  if (job.status === 'cancelled') return result('任务已停止，已产生的草稿与记录仍保留。');
  if (job.status === 'paused') return result(notice.progress.kind === 'resume'
    ? '已请求恢复任务，等待服务端确认。' : '任务已暂停，可从检查点继续。');
  if (job.status === 'awaiting_user') return result('当前稿已进入作者审阅，请核对正文与意见。');
  if (job.status === 'completed') {
    const snapshot = state?.job_id === job.job_id ? state : null;
    if (snapshot?.operation === 'blueprint_generate') {
      if (snapshot.blueprint && snapshot.pacing_plan && snapshot.foreshadow_plan) {
        return result('蓝图与配套计划已生成，请核对后继续。');
      }
      if (snapshot.blueprint) return result('蓝图已生成，请核对并补齐配套计划。');
    }
    return result(snapshot?.awaiting_explicit_commit
      ? '当前稿已通过作者审阅，请继续确认正文与设定变化。'
      : '任务已完成，可查看已生成的产物。');
  }
  if (job.status === 'pending' && !['pause', 'stop'].includes(notice.progress.kind)) {
    return result('任务已创建，等待执行。');
  }
  if (job.status === 'running' && notice.progress.kind === 'resume') return result('任务已恢复，正在继续执行。');
  return notice;
}

function taskDuration(job: TimedJobView | null, now: number): string | null {
  if (!job?.created_at) return null;
  const start = Date.parse(job.created_at);
  const endpoint = TERMINAL_STATUSES.has(job.status) ? job.finished_at : job.updated_at;
  const end = ['pending', 'running'].includes(job.status) ? now : endpoint ? Date.parse(endpoint) : NaN;
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return null;
  const seconds = Math.floor((end - start) / 1000);
  if (seconds < 60) return `${seconds} 秒`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} 分 ${seconds % 60} 秒`;
  return `${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分`;
}

function pickParams(value: GenerationParams): GenerationParams {
  return {
    candidate_count: value.candidate_count, revision_max_rounds: value.revision_max_rounds,
    chapter_target_words: value.chapter_target_words, chapter_word_tolerance: value.chapter_word_tolerance,
    chapter_token_budget: value.chapter_token_budget,
  };
}

function paramsError(params: GenerationParams | null): string | null {
  if (!params) return '请先读取作品的生成参数。';
  if (!Number.isInteger(params.candidate_count) || params.candidate_count < 1 || params.candidate_count > 5) return '候选稿数应为 1 至 5。';
  if (!Number.isInteger(params.revision_max_rounds) || params.revision_max_rounds < 0 || params.revision_max_rounds > 10) return '最多修订轮数应为 0 至 10。';
  if (!Number.isInteger(params.chapter_target_words) || params.chapter_target_words < 200 || params.chapter_target_words > 50000) return '单章目标字数应为 200 至 50000。';
  if (!Number.isFinite(params.chapter_word_tolerance) || params.chapter_word_tolerance <= 0 || params.chapter_word_tolerance > 1) return '允许偏差应大于 0%，且不超过 100%。';
  if (params.chapter_token_budget !== null && (!Number.isInteger(params.chapter_token_budget) || params.chapter_token_budget < 1000)) return 'token 预算至少为 1000，留空表示不限。';
  return null;
}

export function ChapterWizard({ chapterId, projectId, operation, readiness, consented, onOpenSettings,
  initialJobId, onOpenReview, onEditDraft, onBeforeGenerate, onCommitted, onReviewChanged,
}: {
  chapterId: string; projectId: string; operation: OperationController; readiness: ReadinessReport | null; consented: boolean;
  onOpenSettings: (focus: SettingsFocus) => void;
  initialJobId?: string | undefined;
  onOpenReview?: (() => void) | undefined;
  onEditDraft?: (() => void) | undefined;
  onBeforeGenerate?: (() => Promise<boolean>) | undefined;
  onCommitted?: (() => void) | undefined;
  onReviewChanged?: (() => void) | undefined;
}) {
  const [step, setStep] = useState(1);
  const [jobId, setJobId] = useState('');
  const [job, setJob] = useState<TimedJobView | null>(null);
  const [snapshot, setSnapshot] = useState<WorkflowSnapshot | null>(null);
  const [chapterGoal, setChapterGoal] = useState('');
  const [goalConfirmed, setGoalConfirmed] = useState(false);
  const [confirmedBlueprintHash, setConfirmedBlueprintHash] = useState<string | null>(null);
  const [plansConfirmed, setPlansConfirmed] = useState(false);
  const [paramsConfirmed, setParamsConfirmed] = useState(false);
  const [params, setParams] = useState<GenerationParams | null>(null);
  const [specialistChecks, setSpecialistChecks] = useState<SpecialistCheck[]>([]);
  const [findings, setFindings] = useState<Finding[]>([]);
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  const [notice, setNotice] = useState<WizardNotice | null>(null);
  const [now, setNow] = useState(Date.now);
  const [artifactError, setArtifactError] = useState('');
  const [actionBusy, setActionBusy] = useState(false);
  const [selectingCandidate, setSelectingCandidate] = useState(false);
  const [savingBlueprint, setSavingBlueprint] = useState(false);
  const [editingBlueprint, setEditingBlueprint] = useState(false);
  const [cancelRequested, setCancelRequested] = useState(false);
  const [feedback, setFeedback] = useState('');
  const [committedVersion, setCommittedVersion] = useState<string | null>(null);
  const activeJob = useRef('');
  const lastReviewSignature = useRef('');
  const reviewChangedRef = useRef(onReviewChanged);
  reviewChangedRef.current = onReviewChanged;

  const report = (message: string, failed = false, progress?: WizardNotice['progress']) => {
    setNotice({ message, failed, ...(progress ? { progress } : {}) });
  };
  const actionModels = useOperationReadiness(readiness, step <= 3 ? 'blueprint_generate' : 'chapter_generate', step <= 3 ? [] : specialistChecks, params?.revision_max_rounds ?? 3);
  const actionReadiness = actionModels.value;
  const intercept = actionModels.loading || actionModels.error
    ? { reason: actionModels.error || '正在检查本次操作的模型配置…', focus: 'assignment' as const }
    : actionReadiness && !actionReadiness.ready
    ? { reason: actionReadiness.issues.join(' ') || '本次操作的模型尚未配置。', focus: 'assignment' as const }
    : gateIntercept({ readiness, needsConsent: actionReadiness?.requires_cloud_consent ?? true, consented, checkModelReadiness: false, slotPrefix: '生成前需绑定必需槽位：' });
  const blocked = intercept?.reason ?? '';
  const busy = actionBusy || operation.busy;
  const running = job?.status === 'pending' || job?.status === 'running';
  const displayedNotice = currentNotice(notice, job, snapshot);
  const duration = taskDuration(job, now);
  // 检查点已完成的节点不能再冒充当前执行位置；未上报时不猜下一个节点。
  const unfinishedNode = job?.current_node && !snapshot?.completed_nodes.includes(job.current_node) ? job.current_node : null;
  const activeNode = job?.status === 'running' ? unfinishedNode : null;
  const activeRole = activeNode ? NODE_ROLE[activeNode] ?? (SYSTEM_NODES.has(activeNode) ? '系统处理' : null) : null;
  const generating = snapshot?.operation === 'chapter_generate';
  const blueprint = snapshot?.blueprint ?? null;
  const blueprintReady = blueprint !== null && Boolean(snapshot?.blueprint_hash) && (generating || !running);
  const blueprintConfirmed = blueprintReady && confirmedBlueprintHash === snapshot?.blueprint_hash;
  const hasPlans = snapshot?.pacing_plan != null && snapshot.foreshadow_plan != null;
  const hasDraft = Boolean(snapshot?.prose_draft);
  const committed = snapshot?.prose_committed === true
    || Boolean(snapshot?.draft_hash && committedVersion === `${jobId}:${snapshot.draft_hash}`);
  const awaitingCommit = !committed && snapshot?.awaiting_explicit_commit === true;
  const canReview = job?.status === 'awaiting_user' && hasDraft && Boolean(snapshot?.draft_hash);
  const validation = paramsError(params);
  const canGenerate = blueprintConfirmed && hasPlans && plansConfirmed && paramsConfirmed && validation === null
    && !generating && !running && !busy && !blocked;
  const completed = new Set([
    ...(goalConfirmed ? [1] : []), ...(blueprintConfirmed ? [2] : []), ...(plansConfirmed && hasPlans ? [3] : []),
    ...(paramsConfirmed ? [4] : []), ...(hasDraft ? [5] : []), ...(awaitingCommit || committed ? [6] : []), ...(committed ? [7] : []),
  ]);
  const reachable = (target: number) => target === 1 || target === 2 && (goalConfirmed || Boolean(jobId))
    || target === 3 && blueprintReady || target === 4 && blueprintConfirmed
    || target === 5 && (paramsConfirmed || Boolean(jobId)) || target === 6 && hasDraft || target === 7 && (awaitingCommit || committed);

  useEffect(() => {
    setNow(Date.now());
    if (!running) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [job?.job_id, job?.status, running]);

  const refresh = useCallback(async (id: string): Promise<WorkflowSnapshot | null> => {
    const [jobResult, stateResult, findingResult, candidateResult] = await Promise.allSettled([
      getJob(id), getWorkflowState(id), getFindings(id), getCandidates(id),
    ]);
    if (activeJob.current !== id) return null;
    const errors = [jobResult, stateResult, findingResult, candidateResult]
      .filter(item => item.status === 'rejected').map(item => item.status === 'rejected'
        ? item.reason instanceof Error ? item.reason.message : '读取任务产物失败。' : '');
    setArtifactError([...new Set(errors)].join(' '));
    if (jobResult.status === 'fulfilled') {
      setJob(jobResult.value);
      if (TERMINAL_STATUSES.has(jobResult.value.status)) setCancelRequested(false);
    }
    if (findingResult.status === 'fulfilled') setFindings((findingResult.value as { items?: Finding[] }).items ?? []);
    if (candidateResult.status === 'fulfilled') setCandidates(candidateResult.value.items);
    if (stateResult.status === 'fulfilled') {
      setSnapshot(stateResult.value);
      if (stateResult.value.draft_hash && jobResult.status === 'fulfilled') {
        const signature = JSON.stringify([id, stateResult.value.draft_hash, stateResult.value.selected_candidate_id,
          stateResult.value.revision_round, stateResult.value.completed_nodes, jobResult.value.status,
          findingResult.status === 'fulfilled' ? findingResult.value : null]);
        if (signature !== lastReviewSignature.current) {
          lastReviewSignature.current = signature;
          // 只通知审阅数据刷新；不借此重载编辑器，以免覆盖作者未保存的缓冲。
          reviewChangedRef.current?.();
        }
      }
      if (jobResult.status === 'fulfilled' && jobResult.value.status === 'awaiting_user' && stateResult.value.prose_draft) {
        setStep(current => current === 5 ? 6 : current);
      }
      return stateResult.value;
    }
    return null;
  }, []);

  useEffect(() => {
    let active = true;
    /*
      目标字数从本章的设定起步，而不是作品默认（迁移 027）。向导提交的是一整套
      参数、优先级最高——初值若取作品默认，用户在纸上给这一章定的字数会被向导
      悄悄盖回去。其余参数仍是作品级的，照旧取作品默认。
    */
    void Promise.all([fetchGenerationParams(projectId), fetchChapterTargetWords(chapterId)]).then(([next, target]) => {
      if (active) setParams(current => current ?? pickParams({ ...next, chapter_target_words: target.effective_target_words }));
    }).catch(error => { if (active) report(error instanceof Error ? error.message : '读取作品参数失败。', true); });
    void (async () => {
      try {
        const existing = initialJobId ? await getJob(initialJobId) : (await listUnfinishedJobs()).find(item =>
          item.project_id === projectId && item.chapter_id === chapterId
          && (!item.job_type || ['chapter_generate', 'chapter_review', 'chapter_revise'].includes(item.job_type)));
        if (!active || !existing) return;
        if (existing.project_id !== projectId || existing.chapter_id !== chapterId) {
          report('该任务不属于当前章节，请从原章节打开。', true); return;
        }
        activeJob.current = existing.job_id;
        setJobId(existing.job_id); setJob(existing); setGoalConfirmed(true);
        const restored = await refresh(existing.job_id);
        if (!active || !restored) { if (active) setStep(5); return; }
        setChapterGoal(restored.instruction ?? restored.blueprint?.chapter_goal ?? '');
        setSpecialistChecks(restored.specialist_checks ?? []);
        if (restored.operation !== 'blueprint_generate') {
          setConfirmedBlueprintHash(restored.blueprint_hash); setPlansConfirmed(true); setParamsConfirmed(true);
          if (Object.keys(restored.generation_params).length > 0) {
            setParams(current => current ? pickParams({ ...current, ...restored.generation_params }) : null);
          }
        }
        setStep(restored.prose_committed || restored.awaiting_explicit_commit ? 7 : existing.status === 'awaiting_user' && restored.prose_draft
          ? 6 : restored.operation === 'blueprint_generate' ? 2 : 5);
        report(restored.prose_committed ? '本轮正文已确认，可查看后续处理与待确认的设定变化。' : '已恢复本章任务，已完成的产物会自动显示。');
      } catch (error) { if (active) report(error instanceof Error ? error.message : '读取本章任务失败。', true); }
    })();
    return () => { active = false; };
  }, [chapterId, projectId, initialJobId, refresh]);

  useEffect(() => {
    if (!jobId) return;
    let active = true;
    let refreshing = false;
    const controller = new AbortController();
    const sync = async () => {
      if (!active || refreshing) return;
      refreshing = true;
      try { await refresh(jobId); } finally { refreshing = false; }
    };
    void sync();
    // SSE 提供即时变化；低频回读补足断流或恢复任务时缺失的事件。
    void streamJob(jobId, controller.signal).then(response => consumeSse(response, () => { void sync(); }))
      .catch(() => { /* 已有回读恢复通道，断流不覆盖任务原始错误。 */ });
    const timer = window.setInterval(() => { void sync(); }, 2500);
    return () => { active = false; controller.abort(); window.clearInterval(timer); };
  }, [jobId, refresh]);

  async function createBlueprint(reuse = false) {
    if (blocked || busy || running) return;
    setActionBusy(true);
    try {
      if (onBeforeGenerate && !await onBeforeGenerate()) {
        report('当前草稿未保存成功，请返回正文处理保存失败后再生成。', true);
        return;
      }
      if (readiness?.operations) await ensureOperationReady('blueprint_generate', consented);
      const accepted = await generateBlueprint(chapterId, {
        project_id: projectId, instruction: chapterGoal.trim() || null,
        ...(reuse && jobId ? { blueprint_job_id: jobId, blueprint_hash: snapshot?.blueprint_hash } : {}),
      });
      activeJob.current = accepted.job.job_id;
      setJobId(accepted.job.job_id); setJob(accepted.job); setSnapshot(null); setFindings([]); setCandidates([]);
      setCancelRequested(false);
      setPlansConfirmed(false); setParamsConfirmed(false);
      if (!reuse) setConfirmedBlueprintHash(null);
      setStep(reuse ? 3 : 2);
      report(reuse ? '正在按已保存的蓝图更新节奏与伏笔计划。' : '正在生成蓝图与配套计划，完成后可直接核对。', false,
        { jobId: accepted.job.job_id, kind: reuse ? 'plans' : 'blueprint' });
    } catch (error) { report(error instanceof Error ? error.message : '生成蓝图失败。', true); }
    finally { setActionBusy(false); }
  }

  async function saveGeneratedBlueprint(next: ChapterBlueprint): Promise<boolean> {
    if (!jobId) return false;
    setSavingBlueprint(true);
    try {
      await saveBlueprint(chapterId, { project_id: projectId, job_id: jobId, blueprint: next });
      setConfirmedBlueprintHash(null); setPlansConfirmed(false);
      await refresh(jobId);
      report('蓝图已保存。请重新确认，并按新蓝图更新节奏与伏笔计划。');
      return true;
    } catch (error) { report(error instanceof Error ? error.message : '保存蓝图失败，修改已保留。', true); return false; }
    finally { setSavingBlueprint(false); }
  }

  async function runGenerate() {
    if (!canGenerate || !params) return;
    setActionBusy(true);
    try {
      if (onBeforeGenerate && !await onBeforeGenerate()) {
        report('当前草稿未保存成功，请返回正文处理保存失败后再生成。', true);
        return;
      }
      if (readiness?.operations) await ensureOperationReady('chapter_generate', consented, specialistChecks, params.revision_max_rounds);
      const accepted = await generateChapter(chapterId, {
        project_id: projectId, instruction: chapterGoal.trim() || null,
        blueprint_job_id: jobId, blueprint_hash: confirmedBlueprintHash, generation_params: params,
        specialist_checks: specialistChecks,
      });
      activeJob.current = accepted.job.job_id;
      setJobId(accepted.job.job_id); setJob(accepted.job); setSnapshot(null); setStep(5);
      setCancelRequested(false);
      report('已采用确认的蓝图与本轮参数，正在生成正文。', false, { jobId: accepted.job.job_id, kind: 'generate' });
    } catch (error) { report(error instanceof Error ? error.message : '生成章节失败。', true); }
    finally { setActionBusy(false); }
  }

  async function controlJob(action: () => Promise<unknown>, success: string, progress?: ProgressKind) {
    if (busy) return false;
    setActionBusy(true);
    try {
      await action(); if (jobId) await refresh(jobId);
      report(success, false, progress ? { jobId, kind: progress } : undefined);
      return true;
    }
    catch (error) { report(error instanceof Error ? error.message : '任务操作失败，请重试。', true); return false; }
    finally { setActionBusy(false); }
  }

  async function chooseCandidate(candidateId: string) {
    if (busy) return;
    setSelectingCandidate(true);
    try {
      await controlJob(async () => {
        const response = await selectCandidate(jobId, candidateId);
        setCandidates(response.items); setFindings([]); setFeedback('');
      }, '已切换候选并启动重新审校。旧稿意见保留在历史记录中。');
    } finally { setSelectingCandidate(false); }
  }

  async function review(decision: 'approved' | 'revise' | 'abort') {
    if (!snapshot?.draft_hash || !canReview || busy || decision === 'revise' && (!feedback.trim() || blocked)) return;
    if (decision === 'abort' && !window.confirm('放弃本轮生成？已产生的草稿与记录仍会保留。')) return;
    setActionBusy(true);
    try {
      await resolveHumanReview(jobId, decision, {
        draft_hash: snapshot.draft_hash, candidate_id: snapshot.selected_candidate_id,
        ...(decision === 'revise' ? { feedback: feedback.trim() } : {}),
      });
      const next = await refresh(jobId);
      if (decision === 'approved' && next?.awaiting_explicit_commit) setStep(7);
      if (decision === 'revise') setFeedback('');
      report(decision === 'approved' ? '当前稿已通过作者审阅，请继续确认正文与设定变化。'
        : decision === 'revise' ? '修订意见已送达，将在修订后重新审校。' : '本轮已放弃，草稿与记录已保留。', false,
      decision === 'revise' ? { jobId, kind: 'revise' } : undefined);
    } catch (error) { report(error instanceof Error ? error.message : '提交人审决定失败，意见已保留。', true); }
    finally { setActionBusy(false); }
  }

  const grouped = findings.reduce<Record<string, Finding[]>>((all, item) => {
    (all[item.severity ?? 'minor'] ??= []).push(item); return all;
  }, {});
  const blockers = findings.filter(item => item.severity === 'blocker').length;
  const statusLabel = job ? STATUS[job.status] ?? job.status : '尚未开始';
  const changeParam = (key: keyof GenerationParams, value: number | null) => {
    setParams(current => current ? { ...current, [key]: value } : current); setParamsConfirmed(false);
  };

  return <section className="wizard wizard-flow">
    <nav className="step-rail" aria-label="向导步骤">
      {PHASES.map(phase => <div className="rail-phase" key={phase.name}>
        <span className="rail-phase-name">{phase.name}</span>
        <div className="rail-steps">{phase.steps.map(item => <button type="button" key={item.n}
          className={`step-chip ${step === item.n ? 'is-current' : completed.has(item.n) ? 'is-done' : ''}`}
          aria-label={`步骤 ${item.n}`} aria-current={step === item.n ? 'step' : undefined}
          disabled={!reachable(item.n)} title={!reachable(item.n) ? '请先完成所需的目标、产物核对或作者审阅' : undefined}
          onClick={() => setStep(item.n)}>
          <span className="n" aria-hidden="true">{completed.has(item.n) && step !== item.n ? '✓' : item.n}</span>
          <span aria-hidden="true">{item.label}</span>
        </button>)}</div>
      </div>)}
    </nav>
    {intercept && <InterceptBar reason={intercept.reason} focus={intercept.focus} onOpenSettings={onOpenSettings} className="warning" />}
    {displayedNotice?.message && <p className={displayedNotice.failed ? 'error-note' : 'notice'}
      role={displayedNotice.failed ? 'alert' : 'status'}>{displayedNotice.message}</p>}
    {artifactError && <div className="error-note" role="alert">{artifactError} 已读取的内容仍保留。
      <button type="button" className="btn small" onClick={() => void refresh(jobId)}>重新读取任务</button>
    </div>}
    <div className="job-line">
      <span>第 <b>{step}</b> 步 / 7</span><span>状态 <b>{statusLabel}</b></span>
      {duration && <span title="从任务创建到当前状态的历时，包含排队、暂停与等待作者的时间。">任务历时 <b>{duration}</b></span>}
      {job?.status === 'running' && <>
        <span>当前环节 <b>{activeNode ? NODE[activeNode] ?? '等待任务上报' : '等待任务上报'}</b></span>
        <span>执行角色 <b>{activeRole ?? '等待任务上报'}</b></span>
      </>}
      {job?.status === 'failed' && unfinishedNode && <span>失败节点 <b>{NODE[unfinishedNode] ?? '详见任务信息'}</b></span>}
      {/* 任务 id 是报障时要贴的东西，配复制钮而不是让用户手选 32 位 hex。 */}
      {jobId && <details><summary>任务信息</summary><CopyableCode label="任务 ID" value={jobId} />
        {job?.current_node && <p>最后记录节点：{NODE[job.current_node] ?? job.current_node}</p>}
        {snapshot?.blueprint_hash && <p>蓝图版本 {snapshot.blueprint_hash.slice(0, 10)}</p>}
        {snapshot?.blueprint_source_job_id && <p>蓝图来源 {snapshot.blueprint_source_job_id}</p>}
      </details>}
    </div>
    {job?.status === 'failed' && job.error_detail && <p className="error-note" role="alert">{job.error_detail}</p>}

    {step === 1 && <div className="step-panel wizard-preparation">
      <div className="step-panel-head"><h3>本章要推进什么</h3><p className="hint">写下本章目标，也可以从已有大纲计划填入。</p></div>
      <label>章节目标<textarea rows={6} value={chapterGoal} disabled={Boolean(jobId)}
        placeholder="本章发生什么、人物做出什么选择、结尾留下什么悬念。"
        onChange={event => { setChapterGoal(event.target.value); setGoalConfirmed(false); }} /></label>
      {!jobId && <PlanPicker projectId={projectId} onPick={text => {
        setChapterGoal(current => current.trim() ? `${current.trim()}\n\n${text}` : text); setGoalConfirmed(false);
      }} />}
      {jobId && <p className="hint">这是当前任务采用的目标。可在蓝图步骤调整本章目标与关键节拍。</p>}
      <div className="actions"><button type="button" className="btn primary" disabled={!chapterGoal.trim()}
        onClick={() => { setGoalConfirmed(true); setStep(2); }}>确认目标，下一步</button></div>
    </div>}

    {step === 2 && <div className="step-panel wizard-preparation">
      <div className="step-panel-head"><h3>核对章节蓝图</h3><p className="hint">规划组形成目标、场景与关键节拍。确认后的版本会随正文任务提交。</p></div>
      {!blueprint && <p className="empty">{running ? '规划组正在生成，产物完成后会显示在这里。' : '还没有蓝图。先生成，再核对内容。'}</p>}
      {blueprint && <BlueprintView blueprint={blueprint} saving={savingBlueprint}
        onEditingChange={setEditingBlueprint} {...(!running && !generating ? { onSave: saveGeneratedBlueprint } : {})} />}
      <div className="actions">
        {!generating && <button type="button" className="btn" disabled={busy || running || Boolean(blocked)} title={blocked || undefined}
          onClick={() => void createBlueprint()}>{blueprint ? '重新生成蓝图' : '生成蓝图'}</button>}
        <button type="button" className="btn primary" disabled={!blueprintReady || editingBlueprint || savingBlueprint}
          onClick={() => { setConfirmedBlueprintHash(snapshot!.blueprint_hash); setStep(3); }}>确认蓝图，查看计划</button>
      </div>
    </div>}

    {step === 3 && <div className="step-panel wizard-preparation">
      <div className="step-panel-head"><h3>节奏与伏笔计划</h3><p className="hint">配套计划来自当前蓝图；修改蓝图后，需要重新形成计划。</p></div>
      {hasPlans ? <div className="wizard-plans">
        <PlanSummary title="节奏计划" value={snapshot!.pacing_plan!} />
        <PlanSummary title="伏笔计划" value={snapshot!.foreshadow_plan!} />
      </div> : <p className="empty">{running ? '正在形成节奏与伏笔计划…' : '当前蓝图还没有有效的配套计划。'}</p>}
      <div className="actions">
        {!hasPlans && <button type="button" className="btn" disabled={busy || running || !blueprint || Boolean(blocked)}
          title={blocked || undefined} onClick={() => void createBlueprint(true)}>更新节奏与伏笔计划</button>}
        <button type="button" className="btn primary" disabled={!hasPlans || !blueprintConfirmed || running}
          onClick={() => { setPlansConfirmed(true); setStep(4); }}>确认计划，设置参数</button>
      </div>
    </div>}

    {step === 4 && <div className="step-panel wizard-preparation">
      <div className="step-panel-head"><h3>本轮生成参数</h3><p className="hint">修改只用于本轮。也可单独保存为这部作品的默认值。</p></div>
      {params ? <fieldset className="wizard-param-fields" disabled={busy || generating}>
        <label>候选稿数<select value={params.candidate_count} onChange={event => changeParam('candidate_count', Number(event.target.value))}>
          {[1, 2, 3, 4, 5].map(value => <option key={value} value={value}>{value} 稿</option>)}</select></label>
        <label>最多修订轮数<input type="number" min={0} max={10} value={params.revision_max_rounds}
          onChange={event => changeParam('revision_max_rounds', Number(event.target.value))} /></label>
        <label>单章目标字数<input type="number" min={200} max={50000} step={100} value={params.chapter_target_words}
          onChange={event => changeParam('chapter_target_words', Number(event.target.value))} /></label>
        <label>允许偏差（%）<input type="number" min={1} max={100} value={Math.round(params.chapter_word_tolerance * 100)}
          onChange={event => changeParam('chapter_word_tolerance', Number(event.target.value) / 100)} /></label>
        <label>本章 token 预算<input type="number" min={1000} step={1000} placeholder="不限" value={params.chapter_token_budget ?? ''}
          onChange={event => changeParam('chapter_token_budget', event.target.value === '' ? null : Number(event.target.value))} /></label>
      </fieldset> : <p className="empty">正在读取作品默认参数…</p>}
      {validation && <p className="hint" role="status">{validation}</p>}
      <fieldset disabled={busy || generating}>
        <legend>额外专项复核（可选）</legend>
        <p className="hint">综合审稿已覆盖设定与创作红线。复杂章节可增加独立复核，仅使用时需要配置对应模型。</p>
        {recommendSpecialists(chapterGoal, blueprint).map(item => <div key={item.check} className="hint">
          <strong>建议考虑{item.check === 'continuity' ? '连续性复核' : '创作红线复核'}</strong>
          <ul>{item.reasons.map(reason => <li key={reason}>{reason}</li>)}</ul>
        </div>)}
        <p className="hint">以上仅按目标与蓝图线索推荐，不代表已有问题。是否增加模型调用由你勾选决定。</p>
        {([['continuity', '连续性复核'], ['redline', '创作红线复核']] as const).map(([check, label]) => <label key={check}>
          <input type="checkbox" checked={specialistChecks.includes(check)} onChange={event => {
            setSpecialistChecks(current => event.target.checked ? [...current, check] : current.filter(value => value !== check));
            setParamsConfirmed(false);
          }} />{label}
        </label>)}
      </fieldset>
      <p className="hint">通常生成 1 至 3 份候选稿，最多 5 份。稿数越多，调用次数越多；采用剧情规划、完整执笔、综合审稿和必要时定向修订。</p>
      <div className="actions">
        <button type="button" className="btn" disabled={busy || generating} onClick={() => {
          void fetchGenerationParams(projectId).then(next => { setParams(pickParams(next)); setParamsConfirmed(false); })
            .catch(error => report(error instanceof Error ? error.message : '读取默认参数失败。', true));
        }}>读取作品默认值</button>
        <button type="button" className="btn" disabled={busy || validation !== null} onClick={() => void controlJob(async () => {
          await saveGenerationDefaults(projectId, params!);
        }, '已保存为这部作品的生成默认值。')}>设为作品默认</button>
        <button type="button" className="btn primary" disabled={validation !== null || busy}
          onClick={() => { setParamsConfirmed(true); setStep(5); }}>确认参数，下一步</button>
      </div>
    </div>}

    {step === 5 && <div className="step-panel">
      <div className="step-panel-head"><h3>{generating ? '正文生成进度' : '开始本轮写作'}</h3>
        <p className="hint">{generating ? '当前稿形成后可随时进入审阅。停止操作会等待服务端确认。' : '将使用已确认的蓝图、配套计划和本轮参数。'}</p></div>
      {running && job?.progress_note && <p role="status">{job.progress_note}</p>}
      {generating && <section className="wizard-current-draft wizard-draft-progress" aria-label="正文产出">
        <header><h4>{hasDraft ? '已形成的正文' : '正文产出'}</h4>
          {snapshot?.prose_draft && <span>{countWords(snapshot.prose_draft)} 字 · 第 {snapshot.revision_round} 轮修订</span>}
        </header>
        {snapshot?.prose_draft
          ? <div className="wizard-prose" tabIndex={0} aria-label="已形成的正文">
            {snapshot.prose_draft.split('\n').map((line, index) => <p key={index}>{line || '　'}</p>)}
          </div>
          : <p className="hint">服务端尚未返回正文，产出后会显示在这里。</p>}
        {hasDraft && <p className="hint">这是服务端最近保存的正文，可进入审阅查看意见。</p>}
      </section>}
      <div className="actions">
        {!generating && <button type="button" className="btn primary" disabled={!canGenerate} title={blocked || undefined}
          onClick={() => void runGenerate()}>开始生成</button>}
        <button type="button" className="btn" disabled={!running || busy} onClick={() => void controlJob(() => pauseJob(jobId), '已请求暂停，请以任务状态为准。', 'pause')}>暂停</button>
        <button type="button" className="btn" disabled={job?.status !== 'paused' || busy}
          onClick={() => void controlJob(() => resumeJob(jobId), '已请求恢复任务。', 'resume')}>恢复</button>
        <button type="button" className="btn danger" disabled={!jobId || busy || cancelRequested || !['pending', 'running', 'paused', 'awaiting_user'].includes(job?.status ?? '')}
          onClick={() => { setCancelRequested(true); void controlJob(() => cancelJob(jobId), '已发送停止请求，请以服务端状态为准。', 'stop')
            .then(success => { if (!success) setCancelRequested(false); }); }}>停止</button>
        <button type="button" className="btn" disabled={!job?.current_node || job.status !== 'failed' || busy || Boolean(blocked)} title={blocked || undefined}
          onClick={() => void controlJob(() => rerunNode(jobId, job!.current_node!), '已请求重跑失败节点。', 'retry')}>重跑失败节点</button>
        {hasDraft && <button type="button" className="btn primary" onClick={() => setStep(6)}>查看当前稿与审阅意见</button>}
      </div>
      {job?.status === 'failed' && <FallbackGate jobId={jobId} failureDetail={job.error_detail ?? null}
        onRetried={message => { report(message, false, { jobId, kind: 'retry' }); void refresh(jobId); }} />}
    </div>}

    {step === 6 && <div className="step-panel">
      <div className="step-panel-head"><h3>审阅当前稿</h3>
        <p className="hint">共 {findings.length} 条意见，{blockers} 条阻断。{running ? '审校仍在进行，结果会自动更新。' : '核对正文与意见后，再决定是否接受。'}</p></div>
      <div className="actions"><button type="button" className="btn" onClick={() => void refresh(jobId)}>刷新审阅结果</button>
        {onOpenReview && <button type="button" className="btn" onClick={onOpenReview}>查看修订差异与问题定位</button>}</div>
      {snapshot?.prose_draft && <section className="wizard-current-draft">
        <header><h4>当前审阅正文</h4><span>{countWords(snapshot.prose_draft)} 字 · 第 {snapshot.revision_round} 轮修订</span>
          <span title={snapshot.draft_hash ?? undefined}>版本 {snapshot.draft_hash?.slice(0, 10)}</span></header>
        <div className="wizard-prose" tabIndex={0} aria-label="当前审阅正文">{snapshot.prose_draft.split('\n').map((line, index) => <p key={index}>{line || '　'}</p>)}</div>
      </section>}
      {Object.entries(grouped).sort(([a], [b]) => ['blocker', 'major', 'minor'].indexOf(a) - ['blocker', 'major', 'minor'].indexOf(b))
        .map(([severity, items]) => <section className="finding-group" key={severity}>
          <h4>{SEVERITY[severity] ?? severity}（{items.length}）</h4>
          {items.map((finding, index) => <p className="finding-row" key={index}>{finding.description ?? finding.message ?? finding.detail ?? '该意见未提供说明，请刷新后重试。'}</p>)}
        </section>)}
      {findings.length === 0 && <p className="hint">{running ? '本轮审校意见尚未完成。' : '当前轮次没有返回审校问题；仍需作者核对正文。'}</p>}
      <CandidateCards candidates={candidates} findingCount={findings.length}
        selecting={selectingCandidate} canSelect={canReview && !busy && !running && !blocked}
        disabledReason={blocked || (running ? '审校仍在进行，请等待作者审阅阶段再切换候选。' : '当前任务不在候选选择阶段。')}
        onSelect={id => void chooseCandidate(id)} />
      <section className="wizard-human-review" aria-labelledby="human-review-title">
        <h4 id="human-review-title">作者确认</h4>
        {canReview ? <>
          <label>需要再改的地方<textarea rows={3} value={feedback} disabled={busy}
            placeholder="例如：保留城门冲突，把主角脱身的动机交代得更清楚。" onChange={event => setFeedback(event.target.value)} /></label>
          <div className="actions">
            <button type="button" className="btn primary" disabled={busy} onClick={() => void review('approved')}>接受当前稿，进入本章确认</button>
            <button type="button" className="btn" disabled={busy || !feedback.trim() || Boolean(blocked)} title={blocked || undefined}
              onClick={() => void review('revise')}>按意见再改</button>
            <button type="button" className="btn danger" disabled={busy} onClick={() => void review('abort')}>放弃本轮</button>
          </div>
        </> : committed ? <button type="button" className="btn" onClick={() => setStep(7)}>查看确认结果与后续处理</button>
          : awaitingCommit ? <button type="button" className="btn primary" onClick={() => setStep(7)}>继续确认本章</button>
          : <p className="hint">{running ? '审校完成后，才能接受当前稿或带意见再改。' : '当前任务不在人审阶段，请先查看执行状态。'}</p>}
      </section>
    </div>}

    {step === 7 && <div className="step-panel">
      <div className="step-panel-head"><h3>{committed ? '本轮正文已确认' : '确认本章'}</h3>
        <p className="hint">{committed ? '可以返回正文继续写作，也可核对后续处理和待确认的设定变化。' : '本次确认当前版本正文，并接受你勾选的设定变化。冲突项需要单独处理。'}</p>
        {committed && onEditDraft && <button type="button" className="btn primary" onClick={onEditDraft}>返回正文</button>}
      </div>
      <CanonConfirmPanel chapterId={chapterId} projectId={projectId} disabled={operation.busy}
        onBusyChange={value => value ? operation.beginBusy('本章确认') : operation.endBusy()}
        onNotice={message => { operation.reportNotice(message); if (message) report(message); }}
        onError={message => { operation.reportError(message); if (message) report(message, true); }}
        onEditDraft={onEditDraft} onCommitted={() => {
          setCommittedVersion(snapshot?.draft_hash ? `${jobId}:${snapshot.draft_hash}` : null);
          onCommitted?.();
        }} />
    </div>}
  </section>;
}

const PLAN_LABEL: Record<string, string> = {
  tension_curve: '张力变化', hook_assessment: '结尾钩子', hook: '结尾安排', strength: '强度', reason: '理由',
  same_type_streak: '同类钩子连续章数', plant: '计划埋设', payoff: '计划回收', items: '伏笔安排',
  description: '说明', payoff_window: '回收区间', action: '安排', hook_type: '钩子类型', hook_text: '结尾句',
  opening_hook: '开篇吸引点', central_question: '本章疑问', question_resolution: '疑问处理',
  ending_hook: '章末安排', expectation_curve: '读者期待',
};
function planText(value: unknown): string {
  if (value == null) return '无';
  if (typeof value === 'string' && !value.trim()) return '未提供';
  if (Array.isArray(value)) return value.length ? value.map(planText).join('；') : '本章无此安排';
  if (typeof value === 'object') return Object.entries(value).filter(([key]) => !key.endsWith('_id'))
    .map(([key, item]) => `${PLAN_LABEL[key] ?? key}：${planText(item)}`).join('；') || '未提供';
  return ({ strong: '强', moderate: '适中', medium: '中', weak: '弱', suspense: '悬念', crisis: '危机',
    twist: '反转', promise: '承诺', emotion: '情绪', conflict: '冲突', cliffhanger: '悬念收尾', plant: '埋设', payoff: '回收',
    resolved: '已解答', partial: '部分解答', escalated: '升级',
  } as Record<string, string>)[String(value)] ?? String(value);
}
function PlanSummary({ title, value }: { title: string; value: Record<string, unknown> }) {
  return <section><h4>{title}</h4><dl>{Object.entries(value).map(([key, item]) => <div key={key}>
    <dt>{PLAN_LABEL[key] ?? key}</dt><dd>{planText(item)}</dd></div>)}</dl></section>;
}
