/**
 * AI 命令生命周期测试：发起 → 跟进度 → 可取消 → 结果落成补丁。
 *
 * ## 为什么这四件事各要一条断言
 *
 * 选区端点返回 202 + job_id，改写结果要等任务跑完才以 RevisionPatch 的形式
 * 出现。这中间每一件漏掉都有具体后果，而且后果都不是「报错」：
 *
 * 1. 不跟任务 → 界面停在「已提交」，用户不知道它在跑还是卡住了。
 * 2. 不给取消（规格 18.6）→ 几十秒的 LLM 调用里用户只能等或杀进程。
 * 3. 完成后不重载补丁 → 结果在库里而屏幕上什么都没变，用户会再点一次，
 *    于是同一段文字有两份补丁。
 * 4. 失败时不给上游原文 → 「配置错了」与「上游临时故障」在界面上表现相同。
 *
 * ## 占位标记为什么单独测
 *
 * 「已有任务在跑时直接返回，不排队」这条保证原先只由 `jobIdRef` 守，而
 * job_id 要等 POST 回来才有——快速点两下时两个请求都会发出去。占位必须在
 * await 之前同步置上，所以有一条专门的同 tick 用例。
 */

import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useAiCommand } from '@/hooks/useAiCommand';

const startSelectionOperation = vi.fn();
vi.mock('@/services/selectionClient', () => ({
  startSelectionOperation: (...args: unknown[]) => startSelectionOperation(...args),
}));

const getJob = vi.fn();
const cancelJob = vi.fn();
vi.mock('@/services/wizardClient', () => ({
  getJob: (...args: unknown[]) => getJob(...args),
  cancelJob: (...args: unknown[]) => cancelJob(...args),
}));

/** POLL_MS = 1200。推进一次轮询留点余量。 */
const ONE_POLL = 1300;

function job(overrides: Record<string, unknown> = {}) {
  return {
    job_id: 'job-1',
    project_id: 'p1',
    chapter_id: 'c1',
    status: 'running',
    current_node: 'rewrite_selection',
    progress_note: '正在请求模型…',
    ...overrides,
  };
}

const PAYLOAD = {
  projectId: 'p1',
  chapterId: 'c1',
  selectionStart: 3,
  selectionEnd: 9,
};

beforeEach(() => {
  vi.useFakeTimers();
  startSelectionOperation.mockReset();
  startSelectionOperation.mockResolvedValue({ job: job(), stream_url: '/api/jobs/job-1/stream' });
  getJob.mockReset();
  cancelJob.mockReset();
  cancelJob.mockResolvedValue({});
});

afterEach(() => { vi.useRealTimers(); });

function setup(scopeKey = 'default') {
  const onCompleted = vi.fn();
  const view = renderHook(
    ({ scope }: { scope: string }) => useAiCommand({ onCompleted, scopeKey: scope }),
    { initialProps: { scope: scopeKey } },
  );
  return { ...view, onCompleted };
}

describe('发起', () => {
  it('把选区按后端字段名发出去，并立刻进入运行态', async () => {
    const { result } = setup();
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });

    // 字段名必须是 snake_case：后端 SelectionOperationRequest 用的是这一套。
    expect(startSelectionOperation).toHaveBeenCalledWith('rewrite', {
      project_id: 'p1', chapter_id: 'c1', selection_start: 3, selection_end: 9,
    });
    expect(result.current.running).toBe(true);
    expect(result.current.job?.job_id).toBe('job-1');
  });

  it('没填要求时不发 instruction 字段，而不是发一个空串', async () => {
    // 空串与「没有要求」对后端是两件事，前者会进 prompt。
    const { result } = setup();
    await act(async () => { await result.current.run('polish', PAYLOAD); });
    expect(startSelectionOperation.mock.calls[0]?.[1]).not.toHaveProperty('instruction');

    await act(async () => { await result.current.run('polish', { ...PAYLOAD, instruction: '短一点' }); });
    // 上一个任务还占着，所以这次不该发出去——顺带确认占位生效。
    expect(startSelectionOperation).toHaveBeenCalledTimes(1);
  });

  it('发起失败时给出原文，且能立刻重试', async () => {
    const { result } = setup();
    startSelectionOperation.mockRejectedValueOnce(new Error('调用后端接口失败：HTTP 503'));
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });

    expect(result.current.error).toContain('HTTP 503');
    expect(result.current.running).toBe(false);

    /*
     * 失败没占住任何东西，占位必须放开。留着的话这一栏永久不能再发起，
     * 而界面上看不出为什么——按钮是可点的。
     */
    startSelectionOperation.mockResolvedValueOnce({ job: job(), stream_url: '' });
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });
    expect(startSelectionOperation).toHaveBeenCalledTimes(2);
    expect(result.current.running).toBe(true);
  });
});

describe('轮询', () => {
  it('未到终态时继续轮询，并把后端的进度说明透出来', async () => {
    const { result } = setup();
    getJob.mockResolvedValue(job({ progress_note: '正在改写第 2 段' }));
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });

    await act(async () => { await vi.advanceTimersByTimeAsync(ONE_POLL); });
    expect(getJob).toHaveBeenCalledWith('job-1');
    expect(result.current.job?.progress_note).toBe('正在改写第 2 段');
    expect(result.current.running).toBe(true);

    // 还没结束就得接着问，否则界面停在最后一次进度上。
    await act(async () => { await vi.advanceTimersByTimeAsync(ONE_POLL); });
    expect(getJob).toHaveBeenCalledTimes(2);
  });

  it('完成时通知调用方重载补丁，并说清结果不会自动进正文', async () => {
    const { result, onCompleted } = setup();
    getJob.mockResolvedValue(job({ status: 'completed', progress_note: null }));
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });
    await act(async () => { await vi.advanceTimersByTimeAsync(ONE_POLL); });

    // 不重载的话结果在库里而屏幕上什么都没变。
    expect(onCompleted).toHaveBeenCalledTimes(1);
    expect(result.current.running).toBe(false);
    // 规格 25.1 不放宽项：先显示 diff、逐条确认，不直接改正文。
    expect(result.current.notice).toContain('逐条接受或拒绝');
    expect(result.current.notice).toContain('接受后才会写进草稿');
    expect(result.current.error).toBeNull();
  });

  it('到终态后停止轮询，不再无谓地问下去', async () => {
    const { result } = setup();
    getJob.mockResolvedValue(job({ status: 'completed' }));
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });
    await act(async () => { await vi.advanceTimersByTimeAsync(ONE_POLL * 3); });
    expect(getJob).toHaveBeenCalledTimes(1);
  });

  it('失败时原样给出上游原文，不折叠成「调用失败」', async () => {
    /*
     * 「配置错了」（wire ID 写成显示名）与「上游临时故障」在界面上表现相同，
     * 但前者该改配置、后者该重试。这段文字往往是唯一能区分两者的线索。
     */
    const { result, onCompleted } = setup();
    getJob.mockResolvedValue(job({
      status: 'failed',
      progress_note: '上游返回 404：模型 wrong-name 不存在。实际请求 URL https://x/v1/v1/messages',
    }));
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });
    await act(async () => { await vi.advanceTimersByTimeAsync(ONE_POLL); });

    expect(result.current.error).toContain('/v1/v1/messages');
    expect(result.current.notice).toBeNull();
    // 失败不该触发补丁重载：没有补丁可重载。
    expect(onCompleted).not.toHaveBeenCalled();
  });

  it('失败原因取 error_detail，不被过期的 progress_note 盖住', async () => {
    /*
     * 终态迁移只写 error_detail，progress_note 被 COALESCE 保留成旧值——
     * 真库里 7 条失败任务全是「任务已开始执行」。先读 progress_note 的话，
     * 界面显示的是一句过期进度提示，还自相矛盾：已失败，却说刚开始执行。
     */
    const { result } = setup();
    getJob.mockResolvedValue(job({
      status: 'failed',
      progress_note: '任务已开始执行',
      error_detail: '工作流异常：TruthEvent 的 chapter_id 必须与当前草稿章节一致。',
    }));
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });
    await act(async () => { await vi.advanceTimersByTimeAsync(ONE_POLL); });

    expect(result.current.error).toContain('TruthEvent');
    expect(result.current.error).not.toContain('任务已开始执行');
  });

  it('没有 error_detail 时退回 progress_note，不丢掉唯一的线索', async () => {
    const { result } = setup();
    getJob.mockResolvedValue(job({
      status: 'failed',
      progress_note: '上游返回 404：模型 wrong-name 不存在',
      error_detail: null,
    }));
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });
    await act(async () => { await vi.advanceTimersByTimeAsync(ONE_POLL); });
    expect(result.current.error).toContain('wrong-name');
  });

  it('后端没给失败原因时说清去哪查，不留一句空话', async () => {
    const { result } = setup();
    getJob.mockResolvedValue(job({ status: 'failed', progress_note: null }));
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });
    await act(async () => { await vi.advanceTimersByTimeAsync(ONE_POLL); });
    expect(result.current.error).toContain('控制台');
  });

  it('查不到状态不等于任务失败，且这一栏要重新可用', async () => {
    /*
     * 把一个还在跑的任务显示成失败，用户会重新发起一次，于是同一段文字有
     * 两份补丁。所以文案说「可能仍在后台运行」。
     *
     * 同时占位要放开：`running` 已经置回 false、按钮重新可点，若还占着，
     * 用户点下去 run() 直接返回——一个可点却毫无反应的按钮。
     */
    const { result } = setup();
    getJob.mockRejectedValue(new Error('调用后端接口失败：连接被拒绝'));
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });
    await act(async () => { await vi.advanceTimersByTimeAsync(ONE_POLL); });

    expect(result.current.error).toContain('仍在后台运行');
    expect(result.current.error).not.toMatch(/任务失败/);
    expect(result.current.running).toBe(false);

    await act(async () => { await result.current.run('rewrite', PAYLOAD); });
    expect(startSelectionOperation).toHaveBeenCalledTimes(2);
  });
});

describe('取消（规格 18.6）', () => {
  it('立刻显示「正在取消」，不等服务端往返', async () => {
    /*
     * 等往返才改界面，与「取消没生效」在用户看来是一回事——他会再按四次。
     * 与 AI 坞的停止按钮同一条取舍。
     */
    const { result } = setup();
    getJob.mockResolvedValue(job());
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });

    let release: (() => void) | null = null;
    cancelJob.mockImplementation(() => new Promise<void>(resolve => { release = () => resolve(); }));
    await act(async () => { void result.current.cancel(); });

    expect(result.current.notice).toBe('正在取消…');
    expect(cancelJob).toHaveBeenCalledWith('job-1');
    await act(async () => { release?.(); });
  });

  it('取消是否真的生效由下一次轮询确认', async () => {
    const { result } = setup();
    getJob.mockResolvedValue(job());
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });
    await act(async () => { await result.current.cancel(); });

    // 服务端确认之前不擅自宣布已取消：任务可能已经跑完了。
    getJob.mockResolvedValue(job({ status: 'cancelled' }));
    await act(async () => { await vi.advanceTimersByTimeAsync(ONE_POLL); });
    expect(result.current.notice).toBe('已取消。');
    expect(result.current.running).toBe(false);
  });

  it('取消之后这一栏重新可用', async () => {
    const { result } = setup();
    getJob.mockResolvedValue(job({ status: 'cancelled' }));
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });
    await act(async () => { await result.current.cancel(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(ONE_POLL); });

    await act(async () => { await result.current.run('rewrite', PAYLOAD); });
    expect(startSelectionOperation).toHaveBeenCalledTimes(2);
  });

  it('取消失败时说出来，任务状态不被伪装', async () => {
    const { result } = setup();
    getJob.mockResolvedValue(job());
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });
    cancelJob.mockRejectedValue(new Error('调用后端接口失败：HTTP 409'));
    await act(async () => { await result.current.cancel(); });

    expect(result.current.error).toContain('HTTP 409');
    expect(result.current.notice).toBeNull();
  });

  it('空闲时点取消什么也不发', async () => {
    const { result } = setup();
    await act(async () => { await result.current.cancel(); });
    expect(cancelJob).not.toHaveBeenCalled();
  });
});

describe('不排队：一次只能跑一个', () => {
  it('已有任务在跑时 run 直接返回，不发第二个请求', async () => {
    const { result } = setup();
    getJob.mockResolvedValue(job());
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });
    await act(async () => { await result.current.run('polish', PAYLOAD); });

    expect(startSelectionOperation).toHaveBeenCalledTimes(1);
    // 第一个任务的状态不能被第二次调用清掉。
    expect(result.current.job?.job_id).toBe('job-1');
    expect(result.current.running).toBe(true);
  });

  it('同一 tick 里连点两次也只发一个请求（回归锁）', async () => {
    /*
     * 缺陷原状：占位判据是 `jobIdRef !== null`，而 job_id 要等 POST 回来才有。
     * 用户快速点两下「改写」时，第二次调用进来时第一次还在 await，
     * `jobIdRef` 仍是 null，于是**两个请求都发出去**。
     *
     * 后果正是这条判据要挡的：两份补丁指向同一段文字，先确认的那条改写了
     * draft_content，后一条的 offset 就指到别的字上——而 RevisionPatch 的
     * offset 校验只能发现「对不上」，说不出是这个原因。
     *
     * 按钮的 disabled 也挡不住：React 提交那次 setState 之前第二次点击
     * 就已经进来了。
     */
    let release: ((value: unknown) => void) | null = null;
    startSelectionOperation.mockImplementation(
      () => new Promise(resolve => { release = resolve; }),
    );

    const { result } = setup();
    await act(async () => {
      // 两次都不 await：模拟第一个请求还在飞的时候第二次点击进来。
      void result.current.run('rewrite', PAYLOAD);
      void result.current.run('rewrite', PAYLOAD);
    });

    expect(startSelectionOperation).toHaveBeenCalledTimes(1);
    await act(async () => { release?.({ job: job(), stream_url: '' }); });
    expect(result.current.job?.job_id).toBe('job-1');
  });
});

describe('卸载', () => {
  it('卸载后停止轮询，也不再往一个不显示的章节里重载补丁', async () => {
    /*
     * 轮询回来时组件可能已经卸载（切了章、关了覆盖层）。此时 onCompleted
     * 会去重载一个已经不显示的章节的补丁。
     */
    const { result, unmount, onCompleted } = setup();
    getJob.mockResolvedValue(job({ status: 'completed' }));
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });

    unmount();
    await act(async () => { await vi.advanceTimersByTimeAsync(ONE_POLL * 2); });
    expect(getJob).not.toHaveBeenCalled();
    expect(onCompleted).not.toHaveBeenCalled();
  });
});

describe('切换作用域', () => {
  it('切章后旧任务的迟到轮询不能清掉或完成新章节的任务', async () => {
    let releaseOld: ((value: unknown) => void) | null = null;
    startSelectionOperation
      .mockResolvedValueOnce({
        job: job({ job_id: 'old-job', chapter_id: 'c1' }),
        stream_url: '',
      })
      .mockResolvedValueOnce({
        job: job({ job_id: 'new-job', chapter_id: 'c2' }),
        stream_url: '',
      });
    getJob.mockImplementationOnce(
      () => new Promise(resolve => { releaseOld = resolve; }),
    );

    const { result, rerender, onCompleted } = setup('p1:c1');
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });
    await act(async () => { await vi.advanceTimersByTimeAsync(ONE_POLL); });
    expect(getJob).toHaveBeenCalledWith('old-job');

    // ManuscriptPane 切章时组件仍挂着；作用域变化应同步让旧任务失效并清空界面。
    await act(async () => { rerender({ scope: 'p1:c2' }); });
    expect(result.current.running).toBe(false);
    expect(result.current.job).toBeNull();

    getJob.mockResolvedValue(job({ job_id: 'new-job', chapter_id: 'c2', status: 'completed' }));
    await act(async () => { await result.current.run('rewrite', { ...PAYLOAD, chapterId: 'c2' }); });
    expect(result.current.job?.job_id).toBe('new-job');

    // 旧请求此刻才返回；它不能调用新章节的 onCompleted，也不能清掉 new-job。
    await act(async () => {
      releaseOld?.(job({ job_id: 'old-job', chapter_id: 'c1', status: 'completed' }));
      await Promise.resolve();
    });
    expect(result.current.job?.job_id).toBe('new-job');
    expect(result.current.running).toBe(true);
    expect(onCompleted).not.toHaveBeenCalled();

    await act(async () => { await vi.advanceTimersByTimeAsync(ONE_POLL); });
    expect(onCompleted).toHaveBeenCalledTimes(1);
    expect(result.current.running).toBe(false);
  });
});

describe('清掉提示', () => {
  it('dismiss 只清提示与错误，不动任务本身', async () => {
    const { result } = setup();
    getJob.mockResolvedValue(job({ status: 'failed', progress_note: '上游 500' }));
    await act(async () => { await result.current.run('rewrite', PAYLOAD); });
    await act(async () => { await vi.advanceTimersByTimeAsync(ONE_POLL); });
    expect(result.current.error).toContain('上游 500');

    await act(async () => { result.current.dismiss(); });
    expect(result.current.error).toBeNull();
    expect(result.current.notice).toBeNull();
    // 任务记录留着：用户可能还要看它的 job_id 去控制台查。
    expect(result.current.job?.job_id).toBe('job-1');
  });
});
