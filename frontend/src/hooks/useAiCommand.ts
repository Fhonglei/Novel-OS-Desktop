/**
 * 一次 AI 命令的完整生命周期：发起 → 跟进度 → 可取消 → 结果落成补丁。
 *
 * ## 为什么要有这个 hook
 *
 * 选区端点返回 202 + job_id，改写结果要等任务跑完才以 RevisionPatch 的形式
 * 出现。这中间有四件事必须做，且**每一件漏掉都有具体后果**：
 *
 * 1. **跟任务**——不跟的话界面停在「已提交」，用户不知道它在跑还是卡住了。
 * 2. **给取消**（规格 18.6）——LLM 调用可能几十秒，没有取消入口用户唯一的
 *    选择是等或者杀进程。
 * 3. **任务完成后重载补丁**——不重载的话结果在库里而屏幕上什么都没变，
 *    用户会以为失败了然后再点一次，于是同一段文字有两份补丁。
 * 4. **失败时给出上游原文**——「配置错了」与「上游临时故障」在界面上表现相同，
 *    那段文字往往是唯一线索。
 *
 * 这四件事写在一处，不是每个调用点各写一遍。
 *
 * ## 为什么用轮询而不是 SSE
 *
 * 后端给了 `stream_url`，而向导用的是 `streamJob`。这里刻意用轮询：
 *
 * 选区操作是短任务（一段文字的改写，不是整章生成），而 SSE 在这条路上要处理
 * 断流重连、以及组件卸载时的流清理。轮询 1.2 秒一次对短任务够用，代码少一半，
 * 且卸载时只要清一个 timer。整章生成那种长任务才值得 SSE 的复杂度——
 * 向导继续用它。
 *
 * 这不是「SSE 不好」，是两种任务的时长差一个量级。
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { ensureOperationReady } from '@/services/modelsClient';

import {
  fetchChapterSummary, startContinueProse, startSelectionOperation, startSummarize,
} from '@/services/selectionClient';
import { cancelJob, getJob, type JobView } from '@/services/wizardClient';
import type { ChapterSummaryResult, SelectionOperation } from '@/types/chapterOps';

/** 轮询间隔。短任务不需要更密——每 300ms 问一次只是在给后端加压。 */
const POLL_MS = 1200;

export interface AiCommandState {
  /** 正在跑的任务。null 表示空闲。 */
  job: JobView | null;
  /** 面向用户的中文错误。 */
  error: string | null;
  /** 成功或进度提示。 */
  notice: string | null;
  running: boolean;
}

const IDLE: AiCommandState = { job: null, error: null, notice: null, running: false };

/** 任务终态。到了这三个状态就停止轮询。 */
const TERMINAL = new Set(['completed', 'failed', 'cancelled']);

export interface UseAiCommandOptions {
  consented?: boolean;
  /**
   * 任务成功完成。调用方在这里重载补丁，让手稿重画标红。
   *
   * 必须由调用方做而不是这个 hook 自己做：补丁是手稿的状态，
   * 而这个 hook 不该知道手稿怎么存它的。
   */
  onCompleted: () => void;
  /**
   * 当前命令所属的业务对象，例如「项目 ID:章节 ID」。
   *
   * 手稿组件切章时不会卸载；没有这层身份，上一章尚未返回的 POST / 轮询
   * 会继续写这一份 hook 状态，甚至调用新章节的 `onCompleted`。
   */
  scopeKey?: string;
}

export interface UseAiCommandResult extends AiCommandState {
  /** 以下选区与光标坐标均为 API 的 Python Unicode 码点，不能传入 UTF-16。 */
  /** 发起一次选区操作。已有任务在跑时直接拒绝，不排队。 */
  run: (
    operation: SelectionOperation,
    payload: {
      projectId: string;
      chapterId: string;
      selectionStart: number;
      selectionEnd: number;
      instruction?: string;
    },
  ) => Promise<void>;
  /**
   * 从光标处续写。
   *
   * 与 `run` 分开而不是加一个 operation 值：请求体形状不同（光标位置而不是
   * 一对 offset），端点也不同。合成一个函数要么让 payload 变联合类型、
   * 要么让 offset 变可选，两种都会让「忘了传光标位置」在编译期通过。
   */
  runContinue: (payload: {
    projectId: string;
    chapterId: string;
    cursorOffset: number;
    instruction?: string;
  }) => Promise<void>;
  /** 总结整章或选区。不给 selection 就总结整章。 */
  runSummarize: (payload: {
    projectId: string;
    chapterId: string;
    selectionStart?: number;
    selectionEnd?: number;
  }) => Promise<void>;
  /**
   * 最近一次总结的结果。null 表示还没总结过。
   *
   * 只放在这里给界面展示，**不落库**：`chapters.summary` 是已提交正文的派生物，
   * 而这里总结的是草稿（最高原则 13）。
   */
  summary: ChapterSummaryResult | null;
  /** 关掉摘要面板。 */
  dismissSummary: () => void;
  /** 取消当前任务。 */
  cancel: () => Promise<void>;
  /** 清掉提示与错误。 */
  dismiss: () => void;
}

export function useAiCommand({ onCompleted, scopeKey, consented }: UseAiCommandOptions): UseAiCommandResult {
  const [state, setState] = useState<AiCommandState>(IDLE);
  const [summary, setSummary] = useState<ChapterSummaryResult | null>(null);
  /**
   * 这次跑的是不是总结。
   *
   * 总结完成后要多取一次结果（摘要不落库，只在工作流状态里），而改写完成后
   * 要重载补丁。两条收尾动作不同，所以要记住这一次是哪种。
   */
  const isSummarizeRef = useRef(false);
  const timerRef = useRef<number | null>(null);
  /**
   * 组件是否还挂着。
   *
   * 轮询回来时组件可能已经卸载（用户切了章节、关了覆盖层）。往一个卸载了的
   * 组件里 setState 是 React 的警告，但更实际的问题是：`onCompleted` 会去
   * 重载一个已经不显示的章节的补丁。
   */
  const aliveRef = useRef(true);
  const jobIdRef = useRef<string | null>(null);
  /**
   * 这一栏是否已经被一个任务占住。
   *
   * 不能只用 `jobIdRef` 判断：job_id 要等 POST 回来才有，而在那之前
   * `run()` 已经 await 过一次了。用户快速点两下「改写」时两次调用都会看到
   * `jobIdRef === null`，于是**两个请求都发出去**——正是下面那段注释说要
   * 挡住的情形（两份补丁指向同一段文字）。按钮的 disabled 也挡不住：
   * React 提交那次 setState 之前第二次点击就已经进来了。
   *
   * 所以占位标记必须在 await 之前**同步**置上。
   */
  const busyRef = useRef(false);
  /**
   * 作用域代次。
   *
   * 只比较 scopeKey 不够：A → B → A 后，第一段 A 的迟到回调会再次匹配。
   * 每次身份变化都递增，旧回调必须同时匹配代次和 job_id 才能落状态。
   * 这里在渲染阶段先递增，是为了堵住新章节已经渲染、清理 effect 尚未执行
   * 的窄窗口；那时旧 Promise 也不能再被视为当前任务。
   */
  const scopeRef = useRef(scopeKey);
  const generationRef = useRef(0);
  if (scopeRef.current !== scopeKey) {
    scopeRef.current = scopeKey;
    generationRef.current += 1;
  }

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const isCurrent = useCallback((generation: number, jobId?: string) => (
    aliveRef.current
    && generationRef.current === generation
    && (jobId === undefined || jobIdRef.current === jobId)
  ), []);

  useEffect(() => {
    aliveRef.current = true;
    return () => { aliveRef.current = false; clearTimer(); };
  }, [clearTimer]);

  useEffect(() => {
    clearTimer();
    jobIdRef.current = null;
    busyRef.current = false;
    isSummarizeRef.current = false;
    setState(IDLE);
    setSummary(null);
  }, [clearTimer, scopeKey]);

  const poll = useCallback(async (jobId: string, generation: number) => {
    if (!isCurrent(generation, jobId)) return;
    let next: JobView;
    try {
      next = await getJob(jobId);
    } catch (caught) {
      /*
       * 查询任务状态失败**不等于任务失败**。
       *
       * 后端可能只是这一次没响应，而任务还在跑。所以这里不把状态改成 failed，
       * 只如实说「看不到状态了」并停止轮询——把一个还在跑的任务显示成失败，
       * 会让用户重新发起一次，于是同一段文字有两份补丁。
       */
      /*
       * 放开占位。
       *
       * 这一栏的按钮由 `running` 驱动，上面刚把它置回 false，按钮就重新可点了。
       * 若同时留着占位标记，用户点下去 `run()` 会直接返回——一个可点但毫无
       * 反应的按钮，比一个说明了原因的禁用按钮更糟。
       *
       * 代价是那个看不到状态的任务若还在跑，可能产出第二份补丁。这是可接受的：
       * 补丁要用户逐条确认，且 offset 对不上时不会标红；而上面的错误文案已经
       * 告诉用户去控制台看那个任务。
       */
      // 旧章节的查询返回时不能清掉新章节已经占用的任务。
      if (!isCurrent(generation, jobId)) return;
      jobIdRef.current = null;
      busyRef.current = false;
      setState(current => ({
        ...current,
        running: false,
        error: caught instanceof Error
          ? `${caught.message}（任务可能仍在后台运行，可到控制台的后台任务里查看）`
          : '读取任务状态失败。任务可能仍在后台运行。',
      }));
      return;
    }
    if (!isCurrent(generation, jobId)) return;

    if (!TERMINAL.has(next.status)) {
      setState(current => ({ ...current, job: next, running: true }));
      if (!isCurrent(generation, jobId)) return;
      timerRef.current = window.setTimeout(
        () => void poll(jobId, generation), POLL_MS,
      );
      return;
    }

    if (next.status === 'completed') {
      if (isSummarizeRef.current) {
        /*
         * 总结的收尾与改写不同：没有补丁要重载，要取的是摘要本身。
         *
         * 摘要不落库（它是草稿的派生物，不是 Canon 的），只活在工作流状态里，
         * 所以这里多取一次。取不到就如实说——任务是成功的，只是结果拿不回来，
         * 把它显示成失败会让用户以为白花了一次调用。
         */
        try {
          const fetched = await fetchChapterSummary(jobId);
          if (!isCurrent(generation, jobId)) return;
          jobIdRef.current = null;
          busyRef.current = false;
          setSummary(fetched.summary);
          setState({
            job: next,
            running: false,
            error: null,
            notice: fetched.summary === null
              ? '任务完成了，但没取到摘要内容。可到控制台的后台任务里查看这次运行。'
              : null,
          });
        } catch (caught) {
          if (!isCurrent(generation, jobId)) return;
          jobIdRef.current = null;
          busyRef.current = false;
          setState({
            job: next,
            running: false,
            notice: null,
            error: caught instanceof Error
              ? `总结跑完了，但读取结果失败：${caught.message}`
              : '总结跑完了，但读取结果失败。',
          });
        }
        return;
      }
      if (!isCurrent(generation, jobId)) return;
      jobIdRef.current = null;
      busyRef.current = false;
      setState({
        job: next,
        running: false,
        error: null,
        // 说清结果在哪、要做什么：补丁不会自动进正文（规格 25.1）。
        notice: '改动已生成。请查看修改对比，逐条接受或拒绝；接受后才会写进草稿。',
      });
      // setState 可能同步触发父组件切章；回调前再验一次，避免迟到的旧章
      // 结果调用新章节的补丁重载。
      if (!isCurrent(generation)) return;
      onCompleted();
      return;
    }
    if (!isCurrent(generation, jobId)) return;
    jobIdRef.current = null;
    busyRef.current = false;
    if (next.status === 'cancelled') {
      setState({ job: next, running: false, error: null, notice: '已取消。' });
      return;
    }
    setState({
      job: next,
      running: false,
      notice: null,
      /*
       * 上游错误原文不折叠不截断：「配置错了」与「上游临时故障」在界面上
       * 表现相同，而这段文字往往是唯一能区分两者的线索。
       *
       * error_detail 优先于 progress_note：失败时后端只写 error_detail，
       * progress_note 是被 COALESCE 保留的旧值（多为「任务已开始执行」）。
       * 先读 progress_note 就等于用一句过期的进度提示盖住真正的失败原因。
       */
      error: next.error_detail
        ?? next.progress_note
        ?? '任务失败，后端没有给出原因。可到控制台查看运行日志。',
    });
  }, [isCurrent, onCompleted]);

  /**
   * 三种发起共用的那一半：占位、发请求、开始轮询、失败时放开占位。
   *
   * 三个入口（改写 / 续写 / 总结）只有「发哪个请求」不同，其余完全一样。
   * 抄三遍的话占位与放开占位那几行会各自漂移，而那正是最容易出错的部分——
   * 漏一处放开就得到一个可点但毫无反应的按钮。
   */
  const launch = useCallback(async (
    send: () => Promise<{ job: JobView }>,
    options: { summarize: boolean },
  ) => {
    // 不排队：并发两个改写会让两份补丁指向同一段文字，先确认的那条改了草稿
    // 之后，后一条的 offset 就指到别的字上了。
    // 判据用 busyRef 而不是 jobIdRef——后者要等 POST 回来才有值，见它的说明。
    if (busyRef.current) return;
    const generation = generationRef.current;
    busyRef.current = true;
    isSummarizeRef.current = options.summarize;

    setState({ job: null, running: true, error: null, notice: null });
    try {
      const accepted = await send();
      if (!isCurrent(generation)) return;
      jobIdRef.current = accepted.job.job_id;
      setState({ job: accepted.job, running: true, error: null, notice: null });
      if (!isCurrent(generation, accepted.job.job_id)) return;
      timerRef.current = window.setTimeout(
        () => void poll(accepted.job.job_id, generation), POLL_MS,
      );
    } catch (caught) {
      // 发不出去就没有占住任何东西，占位必须放开——否则一次失败之后
      // 这一栏永久不能再发起，而界面上看不出为什么。
      if (!isCurrent(generation)) return;
      jobIdRef.current = null;
      busyRef.current = false;
      setState({
        job: null,
        running: false,
        notice: null,
        error: caught instanceof Error ? caught.message : '发起操作失败。',
      });
    }
  }, [isCurrent, poll]);

  const run = useCallback((
    operation: SelectionOperation,
    payload: {
      projectId: string;
      chapterId: string;
      selectionStart: number;
      selectionEnd: number;
      instruction?: string;
    },
  ) => launch(async () => {
    const generation = generationRef.current;
    if (consented !== undefined) await ensureOperationReady('selection_polish', consented);
    if (!isCurrent(generation)) throw new Error('章节已切换，已取消发起选区操作。');
    return startSelectionOperation(operation, {
    project_id: payload.projectId,
    chapter_id: payload.chapterId,
    selection_start: payload.selectionStart,
    selection_end: payload.selectionEnd,
    ...(payload.instruction ? { instruction: payload.instruction } : {}),
    ...(consented !== undefined ? { cloud_consented: consented } : {}),
  }); }, { summarize: false }), [launch, consented, isCurrent]);

  const runContinue = useCallback((payload: {
    projectId: string;
    chapterId: string;
    cursorOffset: number;
    instruction?: string;
  }) => launch(async () => {
    const generation = generationRef.current;
    if (consented !== undefined) await ensureOperationReady('chapter_continue', consented);
    if (!isCurrent(generation)) throw new Error('章节已切换，已取消发起续写。');
    return startContinueProse({
    project_id: payload.projectId,
    chapter_id: payload.chapterId,
    cursor_offset: payload.cursorOffset,
    ...(payload.instruction ? { instruction: payload.instruction } : {}),
    ...(consented !== undefined ? { cloud_consented: consented } : {}),
  }); }, { summarize: false }), [launch, consented, isCurrent]);

  const runSummarize = useCallback((payload: {
    projectId: string;
    chapterId: string;
    selectionStart?: number;
    selectionEnd?: number;
  }) => launch(async () => {
    const generation = generationRef.current;
    if (consented !== undefined) await ensureOperationReady('summary', consented);
    if (!isCurrent(generation)) throw new Error('章节已切换，已取消发起总结。');
    return startSummarize({
    project_id: payload.projectId,
    chapter_id: payload.chapterId,
    ...(consented !== undefined ? { cloud_consented: consented } : {}),
    /*
     * 两个 offset 要么都给要么都不给。只给一个后端会回 422——那是刻意的，
     * 「想总结选区但漏了一半」静默按整章处理会让用户拿到一份他没要的摘要。
     * 所以这里也成对处理，不各自 undefined 判断。
     */
    ...(payload.selectionStart !== undefined && payload.selectionEnd !== undefined
      ? { selection_start: payload.selectionStart, selection_end: payload.selectionEnd }
      : {}),
  }); }, { summarize: true }), [launch, consented, isCurrent]);

  const cancel = useCallback(async () => {
    const jobId = jobIdRef.current;
    if (jobId === null) return;
    const generation = generationRef.current;
    if (!isCurrent(generation, jobId)) return;
    /*
     * 先落「正在取消」再发请求。
     *
     * 等服务端往返才改界面，与「取消没生效」在用户看来是一回事——他会再按
     * 四次。这与 AI 坞的停止按钮同一条取舍。
     */
    setState(current => ({ ...current, notice: '正在取消…' }));
    try {
      await cancelJob(jobId);
    } catch (caught) {
      if (!isCurrent(generation, jobId)) return;
      setState(current => ({
        ...current,
        notice: null,
        error: caught instanceof Error ? caught.message : '取消失败。',
      }));
    }
    // 不在这里清 jobIdRef：取消是否真的生效由下一次轮询确认。
  }, [isCurrent]);

  const dismiss = useCallback(() => {
    setState(current => ({ ...current, error: null, notice: null }));
  }, []);

  const dismissSummary = useCallback(() => { setSummary(null); }, []);

  return {
    ...state, run, runContinue, runSummarize, cancel, dismiss,
    summary, dismissSummary,
  };
}
