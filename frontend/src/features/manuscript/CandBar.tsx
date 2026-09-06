/**
 * 中栏候选条（设计稿 `.cand-bar`，方案 A / B / C）。
 *
 * ## 为什么现在能做了——「中栏感知当前生成任务」的数据流
 *
 * 这一条曾整体暂缓（docs/mockup-migration.md）：候选来自
 * `getCandidates(jobId)`，而 job 只存在于生成向导的流程里，放上来会是个
 * 永远空的壳。解法与向导恢复未完成任务是同一个（ChapterWizard 挂载时那段）：
 * `listUnfinishedJobs()` 按 project + chapter 匹配活跃任务。任务是后端的
 * 持久事实，不依赖「向导开没开着」——向导关掉、应用重启，条都能接回来。
 *
 * ## 有候选才渲染
 *
 * 没有活跃任务、或任务还没产出候选时，这个组件渲染 null——
 * 不放一个永远空的壳（那正是当初暂缓它的理由）。
 *
 * ## 选候选不改中栏正文，但跑完了要改
 *
 * 后端 `select_candidate` 改的是工作流 checkpoint 里的 `prose_draft`
 * （进入审校链的稿子），不动 `chapters.draft_content`。所以**换稿时**
 * 这里不重载正文，也必须在文案里说清「不直接替换正文」——否则用户点完
 * 发现纸面没变，会以为坏了。
 *
 * 任务**跑完**是另一回事：人审批准后后端会把定稿写进
 * `chapters.draft_content`（`prepare_canon_proposals` 节点），此时纸面
 * 必须跟上，否则用户看到进度走完、这条候选条消失、正文一个字没有。
 * 所以任务离开活跃状态时回调 `onJobFinished`，由中栏决定怎么重载
 * （有未保存改动时它会改成提示而不是覆盖）。
 *
 * ## 换稿会丢审校结论，先确认
 *
 * 与 CandidateCards 同一条规矩（wizardClient.selectCandidate 的文档注释）：
 * findings 绑定在某一稿的内容哈希上。有结论可丢时先弹确认，没有就不多问。
 *
 * ## 取数失败不打扰写作
 *
 * 这个条是写作时的增强入口，不是唯一通路（向导第 6 步有完整的三卡比较）。
 * 后台取数失败只记 console，不在纸面上方立一块错误——但用户**主动点选**
 * 失败时必须说（那是他的操作丢了）。
 */

import { useCallback, useEffect, useRef, useState } from 'react';

import { MkScope } from '@/components/MkScope';
import {
  getCandidates, getFindings, listUnfinishedJobs, selectCandidate, type JobView,
} from '@/services/wizardClient';
import type { Candidate } from '@/types/candidate';

/** 这些状态下任务属于「进行中的创作流程」，候选条才有意义。failed 交给向导的 FallbackGate。 */
const ACTIVE_STATUSES = ['pending', 'running', 'paused', 'awaiting_user'];

/** 候选还会继续产出的状态（轮询窗口）。 */
const POLLING_STATUSES = ['pending', 'running'];

/** 中文字数口径与全项目一致：去空白字符计（CandidateCards 同款）。 */
function countWords(text: string): number {
  return text.replace(/\s/g, '').length;
}

/** ordinal 1/2/3 → 方案 A/B/C。超出 26 个候选不存在，兜底回数字。 */
function planLetter(ordinal: number): string {
  return ordinal >= 1 && ordinal <= 26 ? String.fromCharCode(64 + ordinal) : String(ordinal);
}

interface Props {
  projectId: string;
  chapterId: string;
  /** 只读模式（看历史版本）下不显示：不该在旧版本上操作进行中的任务。 */
  readOnly: boolean;
  /**
   * 生成任务跑完时调一次，让中栏把刚落库的草稿读上来。
   *
   * 为什么需要它：批准人审之后后端会把定稿写进 `chapters.draft_content`
   * （`prepare_canon_proposals` 那个节点）。但这个组件在任务离开活跃状态的
   * 同一刻就整条卸掉了，中栏那边没有任何东西通知它「库里那份已经变了」——
   * 用户看到进度条走完、候选条消失、纸面一个字没有，只能靠切走再切回来。
   */
  onJobFinished?: () => void;
}

export function CandBar({ projectId, chapterId, readOnly, onJobFinished }: Props) {
  const [job, setJob] = useState<JobView | null>(null);
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  /** 等确认的候选 id 与将被丢弃的结论数。null = 没在确认。 */
  const [confirming, setConfirming] = useState<{ id: string; findings: number } | null>(null);
  const [busy, setBusy] = useState(false);
  /** 用户主动操作的失败。后台取数失败不进这里。 */
  const [error, setError] = useState<string | null>(null);

  /*
   * 上一轮看到的活跃任务 id。用来分辨「一直没有任务」与「刚才那个跑完了」——
   * `listUnfinishedJobs` 只列未完成任务，任务一完成就从列表里消失，两种情况
   * 在返回值上长得一模一样。用 ref 而不是 state：它只是判据，不该触发重渲染。
   */
  const activeJobRef = useRef<string | null>(null);

  const load = useCallback(async () => {
    if (projectId === '' || chapterId === '') {
      setJob(null);
      setCandidates([]);
      activeJobRef.current = null;
      return;
    }
    try {
      const items = await listUnfinishedJobs();
      const match = items.find(item => item.project_id === projectId
        && item.chapter_id === chapterId
        && ACTIVE_STATUSES.includes(item.status)) ?? null;
      setJob(match);
      if (match === null) {
        setCandidates([]);
        if (activeJobRef.current !== null) {
          // 刚才还在跑的那个已经不在未完成列表里了：定稿应该已经落库。
          activeJobRef.current = null;
          onJobFinished?.();
        }
        return;
      }
      activeJobRef.current = match.job_id;
      const response = await getCandidates(match.job_id);
      setCandidates(response.items ?? []);
    } catch (caught) {
      // 后台刷新失败不立错误块（见文件头）；下一轮轮询或重开章节会再试。
      console.warn('候选条取数失败', caught);
    }
  }, [projectId, chapterId, onJobFinished]);

  useEffect(() => { void load(); }, [load]);

  /*
   * 任务还在跑时轮询：候选是逐个产出的（第一稿好了第二稿还在写）。
   * awaiting_user / paused 不轮询——候选集不会自己变，等用户操作。
   */
  useEffect(() => {
    if (job === null || !POLLING_STATUSES.includes(job.status)) return;
    const timer = window.setInterval(() => { void load(); }, 5000);
    return () => window.clearInterval(timer);
  }, [job, load]);

  /** 点了某个候选：有审校结论可丢就先确认，没有就直接换。 */
  const requestSelect = useCallback(async (candidate: Candidate) => {
    if (job === null || busy || candidate.selected || candidate.status === 'stale') return;
    setBusy(true);
    setError(null);
    try {
      // 现查而不是用轮询缓存：结论数在生成过程中会变，确认框里的数字必须是真的。
      const findings = await getFindings(job.job_id) as { items?: unknown[] };
      const count = findings.items?.length ?? 0;
      if (count > 0) {
        setConfirming({ id: candidate.candidate_id, findings: count });
      } else {
        await doSelect(job.job_id, candidate.candidate_id);
      }
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '选择候选失败。');
    } finally {
      setBusy(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job, busy]);

  async function doSelect(jobId: string, candidateId: string) {
    const response = await selectCandidate(jobId, candidateId);
    setCandidates(response.items ?? []);
    setConfirming(null);
  }

  /*
   * 渲染门槛：有活跃任务**且**已有候选。两个条件都不满足时是 null，
   * 不是一个空条——空条就是当初暂缓这块时要避免的东西。
   */
  if (readOnly || job === null || candidates.length === 0) return null;

  const running = POLLING_STATUSES.includes(job.status);

  return <MkScope>
    <div className="cand-bar" role="group" aria-label="草稿候选切换">
      <span className="lbl">候选</span>
      {candidates.map(candidate => {
        const stale = candidate.status === 'stale';
        return <button
          key={candidate.candidate_id}
          type="button"
          className={`cand${candidate.selected ? ' on' : ''}`}
          disabled={stale || busy}
          title={stale
            ? '正文已变化，这一稿不能再选用'
            : candidate.selected
              ? '当前进入审校的就是这一稿'
              : undefined}
          aria-pressed={candidate.selected}
          onClick={() => void requestSelect(candidate)}
        >
          方案 {planLetter(candidate.ordinal)} · {stale
            ? '已失效'
            : `${countWords(candidate.content).toLocaleString('zh-CN')} 字`}
        </button>;
      })}
      <span className="hint" style={{ marginLeft: 'auto' }}>
        {running
          ? '任务进行中，候选可能继续增加'
          : '选中的稿子进入审校与入库流程，不直接替换这里的正文'}
      </span>
    </div>

    {confirming !== null && <div
      className="candidate-confirm"
      role="group"
      aria-label="确认换稿"
    >
      <p>
        换稿会丢掉当前这 {confirming.findings} 条审校问题与已生成的修订补丁，
        需要重新审校一轮。审校结论是针对某一稿的内容做的，换了稿就不再适用。
      </p>
      <div className="candidate-confirm-actions">
        {/* 与 CandidateCards 共用 `.candidate-confirm-actions` 容器，档位必须一致。 */}
        <button
          type="button"
          className="btn primary small"
          disabled={busy}
          onClick={() => {
            if (job === null || confirming === null) return;
            setBusy(true);
            setError(null);
            doSelect(job.job_id, confirming.id)
              .catch(caught => {
                setError(caught instanceof Error ? caught.message : '选择候选失败。');
              })
              .finally(() => setBusy(false));
          }}
        >确认换稿</button>
        <button type="button" className="btn small" disabled={busy} onClick={() => setConfirming(null)}>
          取消
        </button>
      </div>
    </div>}

    {/* 「知道了」内联在 `<p>` 的文字流里，刻意保持 `.btn-sm`：`.btn` 是块级
        按钮片，塞进这一行会把行高顶开（同 AiDock 的「去设置」）。 */}
    {error !== null && <p className="op-error" role="alert">
      {error}
      <button type="button" className="btn-sm" onClick={() => setError(null)}>知道了</button>
    </p>}
  </MkScope>;
}
