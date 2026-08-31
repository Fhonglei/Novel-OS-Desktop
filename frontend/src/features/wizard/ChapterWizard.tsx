/**
 * 章节生成向导。
 *
 * ## 步骤数不动，呈现方式换掉
 *
 * 规格要求七步，所以步骤数保持七步。但一排七个等权按钮读不出任何结构：
 * 用户看不出现在在哪、下一步能不能点、为什么点不了。
 * 所以按「准备 / 生成 / 收尾」三段分组，每步三态明确——
 * 已完成、当前、还不可达。
 *
 * 「步骤 N」是这些按钮的可访问名（键盘与读屏都靠它定位），
 * 可见文案则给阶段词，两者不冲突。
 *
 * ## 步骤 5 不会自己「完成」
 *
 * 任务可能仍在跑。只要任务已存在，读取 Findings 与 Canon 确认就应该可达，
 * 否则生成之后向导直接断头，步骤 6、7 永远点不开。
 */

import { useEffect, useState } from 'react';

import { CanonConfirmPanel } from '@/features/phase9/CanonConfirmPanel';
import { CandidateCards } from '@/features/wizard/CandidateCards';
import { FallbackGate } from '@/features/wizard/FallbackGate';
import type { Candidate } from '@/types/candidate';
import type { OperationController } from '@/hooks/useOperation';
import { consumeSse } from '@/services/sseClient';
import {
  cancelJob, generateBlueprint, generateChapter, getCandidates, getFindings, getJob,
  listUnfinishedJobs, pauseJob, rerunNode, resumeJob, selectCandidate, streamJob,
} from '@/services/wizardClient';
import type { ReadinessReport } from '@/types/models';

interface Finding { severity?: string; message?: string; detail?: string; [key: string]: unknown; }

/** 七步分三段。分组只是呈现，步骤编号与规格一致。 */
const PHASES: { name: string; steps: { n: number; label: string }[] }[] = [
  { name: '准备', steps: [{ n: 1, label: '目标' }, { n: 2, label: 'Blueprint' }, { n: 3, label: '计划' }, { n: 4, label: '选项' }] },
  { name: '生成', steps: [{ n: 5, label: '执行' }] },
  { name: '收尾', steps: [{ n: 6, label: '审校' }, { n: 7, label: '入库' }] },
];

export function ChapterWizard({ chapterId, projectId, operation, readiness, consented }: {
  chapterId: string; projectId: string; operation: OperationController; readiness: ReadinessReport | null; consented: boolean;
}) {
  const [step, setStep] = useState(1);
  const [completed, setCompleted] = useState<Set<number>>(new Set());
  const [jobId, setJobId] = useState('');
  const [job, setJob] = useState<Record<string, unknown> | null>(null);
  const [blueprint, setBlueprint] = useState<unknown>(null);
  const [findings, setFindings] = useState<Finding[]>([]);
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  /** 后端对候选列表的说明，例如「当前任务尚未生成可选草稿候选」。 */
  const [candidateMessage, setCandidateMessage] = useState<string | null>(null);
  const [selecting, setSelecting] = useState(false);
  const [notice, setNotice] = useState('');
  const [isError, setIsError] = useState(false);
  const [cancelRequested, setCancelRequested] = useState(false);
  const [chapterGoal, setChapterGoal] = useState('');

  function report(message: string, failed = false) { setNotice(message); setIsError(failed); }

  useEffect(() => {
    let active = true;
    if (!projectId) return () => { active = false; };
    void listUnfinishedJobs().then(items => {
      if (!active) return;
      const match = items.find(item => item.project_id === projectId && item.chapter_id === chapterId
        && ['pending', 'running', 'paused', 'awaiting_user', 'failed'].includes(item.status));
      if (match) {
        setJobId(match.job_id);
        setJob(match as unknown as Record<string, unknown>);
        report(`发现未完成任务 ${match.job_id}，可继续读取或恢复。`);
        setStep(5);
      }
    }).catch(error => {
      if (active) report(error instanceof Error ? error.message : '读取未完成任务失败。', true);
    });
    return () => { active = false; };
  }, [chapterId, projectId]);

  const blocked = !readiness?.ready
    ? `生成前需绑定必需槽位：${readiness?.unbound_required_slots.join('、') ?? '未读取'}`
    : !consented ? '请先在设置中同意云端传输告知。' : '';
  const canGenerate = !blocked && Boolean(chapterId && projectId) && [1, 2, 3, 4].every(item => completed.has(item));
  const markDone = (current: number, next: number) => {
    setCompleted(items => new Set([...items, current]));
    setStep(next);
  };
  const reachable = (target: number) => target <= step || completed.has(target - 1) || (target >= 6 && Boolean(jobId));
  const go = (target: number) => { if (reachable(target)) setStep(target); };

  async function refreshJob(id = jobId) {
    if (!id) return;
    try {
      const next = await getJob(id);
      setJob(next as unknown as Record<string, unknown>);
      if (next.status === 'cancelled') { setCancelRequested(false); report('已取消。'); }
    } catch (error) {
      report(error instanceof Error ? error.message : '读取任务状态失败。', true);
    }
  }

  async function createBlueprint() {
    if (blocked) { report(blocked, true); return; }
    try {
      const accepted = await generateBlueprint(chapterId, {
        project_id: projectId, instruction: chapterGoal.trim() || null,
      });
      setJobId(accepted.job.job_id);
      setJob(accepted.job as unknown as Record<string, unknown>);
      setBlueprint(null);
      report('Blueprint 生成任务已创建。');
    } catch (error) {
      report(error instanceof Error ? error.message : '生成 Blueprint 失败。', true);
    }
  }

  async function runGenerate() {
    if (!canGenerate || operation.busy) return;
    try {
      const accepted = await generateChapter(chapterId, {
        project_id: projectId, instruction: chapterGoal.trim() || null,
      });
      setJobId(accepted.job.job_id);
      setJob(accepted.job as unknown as Record<string, unknown>);
      setStep(5);
      const response = await streamJob(accepted.job.job_id);
      await consumeSse(response, event => {
        if (!['status_changed', 'node_entered', 'node_left', 'progress', 'tokens', 'completed', 'failed', 'cancelled', 'snapshot', 'done'].includes(event.event)) {
          console.warn('忽略未知 Job SSE 事件', event.event); return;
        }
        try {
          const data = JSON.parse(event.data) as { status?: string };
          if (data.status === 'cancelled' || event.event === 'cancelled') {
            setCancelRequested(false); report('已取消。');
          }
          void refreshJob(accepted.job.job_id);
        } catch { /* heartbeat 或非 JSON 帧不改变任务状态。 */ }
      });
    } catch (error) {
      report(error instanceof Error ? error.message : '生成章节失败。', true);
    }
  }

  async function loadResults() {
    if (!jobId) return;
    try {
      const [findingResponse, candidateResponse] = await Promise.all([
        getFindings(jobId), getCandidates(jobId),
      ]) as [{ items?: Finding[] }, Awaited<ReturnType<typeof getCandidates>>];
      setFindings(findingResponse.items ?? []);
      setCandidates(candidateResponse.items ?? []);
      setCandidateMessage(candidateResponse.message ?? null);
    } catch (error) {
      report(error instanceof Error ? error.message : '读取 Findings 与候选失败。', true);
    }
  }

  /**
   * 选用某一稿。用户已在卡片里确认过（有审校结论时）。
   *
   * 换稿后必须重取 Findings：后端把它们清掉了，界面上留着旧的会让用户
   * 以为那些问题是针对新稿说的。
   */
  async function chooseCandidate(candidateId: string) {
    if (!jobId || selecting) return;
    setSelecting(true);
    try {
      const response = await selectCandidate(jobId, candidateId);
      setCandidates(response.items ?? []);
      setCandidateMessage(response.message ?? null);
      // 重取而不是就地清空：服务端是权威，而且重新审校可能已经开始产出。
      const findingResponse = await getFindings(jobId) as { items?: Finding[] };
      setFindings(findingResponse.items ?? []);
      report('已换稿，审校结论已重置，需要重新审校一轮。');
    } catch (error) {
      report(error instanceof Error ? error.message : '选择候选失败。', true);
    } finally {
      setSelecting(false);
    }
  }

  async function saveGeneratedBlueprint() {
    report('当前仅支持读取生成任务状态；请等待 Blueprint 产物后再编辑。');
  }

  async function controlJob(action: () => Promise<unknown>, successNotice?: string) {
    try {
      await action();
      await refreshJob();
      if (successNotice) report(successNotice);
    } catch (error) {
      report(error instanceof Error ? error.message : '任务操作失败。', true);
    }
  }

  const grouped = findings.reduce<Record<string, Finding[]>>((all, item) => {
    const key = item.severity ?? '未分级';
    (all[key] ??= []).push(item);
    return all;
  }, {});
  const jobStatus = String(job?.status ?? '未开始');

  /*
    这里不再自己渲染标题。
    OverlayHost 已经在 `.ov-h` 里渲染了 `OVERLAY_TITLES.wizard`
    —— 也是「章节生成向导」四个字，字字相同。两个 h2 叠在一起，读屏软件
    会连念两遍标题，视觉上也是同一句话重复。
  */
  return <section className="wizard">
    <nav className="step-rail" aria-label="向导步骤">
      {PHASES.map((phase, index) => <div className="rail-phase" key={phase.name}>
        <span className="rail-phase-name">{phase.name}</span>
        <div className="rail-steps">
          {phase.steps.map(item => {
            const done = completed.has(item.n);
            const current = step === item.n;
            return <button
              type="button"
              key={item.n}
              className={`step-chip ${current ? 'is-current' : done ? 'is-done' : ''}`}
              aria-label={`步骤 ${item.n}`}
              aria-current={current ? 'step' : undefined}
              disabled={!reachable(item.n)}
              title={reachable(item.n) ? undefined : '前一步还没完成，这一步暂不可达'}
              onClick={() => go(item.n)}
            >
              <span className="n" aria-hidden="true">{done && !current ? '✓' : item.n}</span>
              <span aria-hidden="true">{item.label}</span>
            </button>;
          })}
        </div>
        {index < PHASES.length - 1 && <span className="rail-sep" aria-hidden="true" />}
      </div>)}
    </nav>

    {/* 阻断原因常驻可见。置灰而不说原因是这类界面最不该有的东西。 */}
    {blocked !== '' && <p className="warning">{blocked}</p>}
    {notice !== '' && <p className={isError ? 'error-note' : 'notice'} role={isError ? 'alert' : 'status'}>{notice}</p>}

    <div className="job-line">
      <span>当前步骤 <b>{step}</b> / 7</span>
      <span>任务 <b>{jobId || '尚未创建'}</b></span>
      <span>状态 <b>{jobStatus}</b></span>
    </div>

    {step === 1 && <div className="step-panel">
      <div className="step-panel-head">
        <h3>本章目标</h3>
        <p className="hint">这段话会作为生成指令随任务提交。这一步不写入小说记忆。</p>
      </div>
      <label>章节目标
        <textarea rows={6} value={chapterGoal} placeholder="这一章要发生什么、要推进哪条线、要留下什么钩子。"
          onChange={event => setChapterGoal(event.target.value)} />
      </label>
      {/*
        本文件的动作行统一到 `.btn` 那套（主 `.btn primary`、次 `.btn`），
        34px 档而非 small：稿里覆盖层的「下一步」「确认」就是 `.btn primary`
        （2065 / 2141 / 2847），只有 dock 与卡片内部才降到 small。
        整行一起转是必须的——只换主钮会让它比同行的裸钮高 8px。
      */}
      <div className="actions">
        <button type="button" className="btn primary" onClick={() => markDone(1, 2)}>确认目标，下一步</button>
      </div>
    </div>}

    {step === 2 && <div className="step-panel">
      <div className="step-panel-head">
        <h3>生成 Blueprint</h3>
        <p className="hint">会创建一个后台任务，可在步骤 3 读取它的产物。</p>
      </div>
      <div className="actions">
        <button type="button" className="btn primary" disabled={Boolean(blocked)} title={blocked || undefined}
          onClick={() => void createBlueprint()}>生成 Blueprint</button>
        <button type="button" className="btn" disabled={!jobId || !blueprint} title="Blueprint 编辑暂不可用"
          onClick={() => void saveGeneratedBlueprint()}>保存调整</button>
        <button type="button" className="btn" onClick={() => markDone(2, 3)}>完成 Blueprint，下一步</button>
      </div>
    </div>}

    {step === 3 && <div className="step-panel">
      <div className="step-panel-head">
        <h3>查看任务产物</h3>
        <p className="hint">原样显示后端返回的任务对象，不做美化——这里是用来核对的。</p>
      </div>
      <div className="actions">
        <button type="button" className="btn primary" disabled={!jobId} onClick={() => void refreshJob()}>读取 Job 产物</button>
      </div>
      {job ? <pre className="job-output">{JSON.stringify(job, null, 2)}</pre> : <p className="empty">当前 Job 无此产物</p>}
      <div className="actions">
        <button type="button" className="btn primary" onClick={() => markDone(3, 4)}>完成计划查看，下一步</button>
      </div>
    </div>}

    {step === 4 && <div className="step-panel">
      <div className="step-panel-head">
        <h3>生成选项</h3>
      </div>
      <p className="hint">本轮支持快速生成；精写模式暂不可用。</p>
      <p className="hint">候选数量只读来自项目设置，修改请前往设置。</p>
      <div className="actions">
        <button type="button" className="btn primary" onClick={() => markDone(4, 5)}>确认选项，下一步</button>
      </div>
    </div>}

    {step === 5 && <div className="step-panel">
      <div className="step-panel-head">
        <h3>执行生成</h3>
        <p className="hint">生成过程中的取消只是发出请求，服务端确认后状态才会变。</p>
      </div>
      <div className="actions">
        <button type="button" className="btn primary" disabled={!canGenerate || operation.busy} title={blocked}
          onClick={() => void runGenerate()}>开始生成</button>
        <button type="button" className="btn" disabled={!jobId} onClick={() => void controlJob(() => pauseJob(jobId))}>暂停</button>
        <button type="button" className="btn" disabled={!jobId} onClick={() => void controlJob(() => resumeJob(jobId))}>恢复</button>
        <button type="button" className="btn danger" disabled={!jobId || cancelRequested}
          onClick={() => void (async () => {
            try {
              await cancelJob(jobId);
              setCancelRequested(true);
              report('已发送取消请求，等待服务端确认。');
            } catch (error) {
              report(error instanceof Error ? error.message : '取消任务失败。', true);
            }
          })()}>取消</button>
        {/*
          * 重跑节点会真的再跑一遍 LangGraph 节点，也就是真的再调模型，
          * 所以它和「开始生成」受同一道门禁（规格 18.5）。
          *
          * 原先这里只判 `!jobId`。首次启动状态下没有 jobId，所以看不出问题；
          * 出问题的路径是「绑好槽位 → 生成过一次 → 回设置里解绑 → 回来点重跑」：
          * 按钮是亮的，点下去在服务端才失败。暂停 / 恢复 / 取消不加这道门禁，
          * 它们是控制操作而非模型调用——恰恰在未就绪时更需要能取消。
          */}
        <button type="button" className="btn" disabled={!jobId || blocked !== ''} title={blocked || undefined}
          onClick={() => void controlJob(() => rerunNode(jobId, 'current'), '已请求重跑当前节点。')}>重跑节点</button>
      </div>
      <p className="hint">状态：{jobStatus}</p>

      {/*
        任务失败时问一句「要不要换个模型重试这一节点」。
        只在 failed 时出现：别的状态下没有失败的调用可谈。
        换不换由用户决定——系统不会自己换（见 FallbackGate 文件头）。
      */}
      {jobStatus === 'failed' && jobId !== '' && <FallbackGate
        jobId={jobId}
        onRetried={message => { report(message); void refreshJob(); }}
      />}
    </div>}

    {step === 6 && <div className="step-panel">
      <div className="step-panel-head">
        <h3>审校结果与候选</h3>
      </div>
      <div className="actions">
        <button type="button" className="btn primary" disabled={!jobId} onClick={() => void loadResults()}>
          读取 Findings 与候选
        </button>
      </div>
      {Object.keys(grouped).length === 0 && candidates.length === 0
        && <p className="empty">还没有读取过审校结果。</p>}
      {Object.entries(grouped).map(([severity, values]) => <section className="finding-group" key={severity}>
        <h4>{severity}</h4>
        {values.map((item, index) => <p className="finding-row" key={index}>
          {item.message ?? item.detail ?? JSON.stringify(item)}
        </p>)}
      </section>)}
      {/*
        三卡并排替代原先的一串 radio。原先屏幕上没有任何一个字来自那些稿子，
        用户只能靠序号盲选。理由详见 CandidateCards.tsx 文件头。
      */}
      <CandidateCards
        candidates={candidates}
        findingCount={findings.length}
        selecting={selecting}
        onSelect={id => void chooseCandidate(id)}
      />

      {candidates.length === 0 && candidateMessage !== null
        && <p className="hint">{candidateMessage}</p>}

      <p className="hint">修订补丁需在 RevisionPatch 视图里逐条确认；整章重写暂不可用。</p>
    </div>}

    {step === 7 && <div className="step-panel">
      <div className="step-panel-head">
        <h3>写入小说记忆</h3>
        <p className="hint">只有在这里确认过的变更才会成为正式事实。冲突项默认不勾选。</p>
      </div>
      <CanonConfirmPanel
        chapterId={chapterId}
        disabled={operation.busy}
        onBusyChange={busy => busy ? operation.beginBusy('Canon 变更确认') : operation.endBusy()}
        onNotice={operation.reportNotice}
        onError={operation.reportError}
      />
    </div>}
  </section>;
}
