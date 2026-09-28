/**
 * 备用模型确认闸门测试。
 *
 * ## 要守的三件事
 *
 * 1. **打开闸门不等于换模型。** 渲染这个组件只发一次 GET；只有用户选中候选
 *    并点确认才发 POST。这一条是整块功能的语义底线。
 * 2. **上游错误原文必须显示。** 「配置错了」（wire ID 写成显示名）与「上游
 *    临时故障」表现相同，但前者该改配置、后者该重试。只说「调用失败」会把
 *    配置错误引向无穷重试。
 * 3. **不可重试时不给按钮。** 给一个点了没用的按钮，用户会以为是自己操作不对。
 */

import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { FallbackGate } from '@/features/wizard/FallbackGate';
import type { FailedRun, FallbackOffer, FallbackOption } from '@/types/fallback';

const fetchFallbackOffer = vi.fn();
const retryWithFallback = vi.fn();
vi.mock('@/services/fallbackClient', () => ({
  fetchFallbackOffer: (...args: unknown[]) => fetchFallbackOffer(...args),
  retryWithFallback: (...args: unknown[]) => retryWithFallback(...args),
}));

function failure(overrides: Partial<FailedRun> = {}): FailedRun {
  return {
    run_id: 'r1',
    agent_id: 'prose_writer',
    agent_name: '正文写手',
    node_name: 'write_prose',
    capability_slot: 'creative_longform',
    model_name: 'wire-model-a',
    provider: 'openai_compatible',
    status: 'model_error',
    error_type: 'provider_network',
    error_detail: '上游返回 503 No available channel for model …',
    retry_count: 2,
    created_at: '2026-08-21T13:45:00',
    ...overrides,
  };
}

function option(overrides: Partial<FallbackOption> = {}): FallbackOption {
  return {
    fallback_id: 'f1',
    model_config_id: 'm2',
    wire_model_id: 'wire-model-b',
    display_name: 'B',
    provider_display_name: '供应商甲',
    priority: 1,
    note: null,
    ...overrides,
  };
}

function offer(overrides: Partial<FallbackOffer> = {}): FallbackOffer {
  return {
    job_id: 'job-1',
    can_retry: true,
    failure: failure(),
    candidates: [option()],
    message: '正文写手 调用失败。可以换成下面 1 个候选之一重试这一个节点——换哪个由你决定，系统不会自己换。',
    ...overrides,
  };
}

beforeEach(() => {
  fetchFallbackOffer.mockReset();
  fetchFallbackOffer.mockResolvedValue(offer());
  retryWithFallback.mockReset();
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(yes => { resolve = yes; });
  return { promise, resolve };
}

describe('任务隔离与迟到响应', () => {
  it('切换任务清掉已选候选，旧读取结果不能覆盖新任务', async () => {
    const old = deferred<FallbackOffer>();
    fetchFallbackOffer.mockReturnValueOnce(old.promise).mockResolvedValueOnce(offer({ job_id: 'job-2', candidates: [option({ wire_model_id: 'new-wire' })] }));
    const view = render(<FallbackGate jobId="job-1" />);
    view.rerender(<FallbackGate jobId="job-2" />);
    await screen.findByText('new-wire');
    await act(async () => old.resolve(offer()));
    expect(screen.queryByText('wire-model-b')).toBeNull();
    expect((screen.getByRole('radio') as HTMLInputElement).checked).toBe(false);
    expect(retryWithFallback).not.toHaveBeenCalled();
  });

  it('旧任务的迟到成功不会通知新任务，重复点击只提交一次', async () => {
    const pending = deferred<any>();
    retryWithFallback.mockReturnValue(pending.promise);
    const onRetried = vi.fn();
    const view = render(<FallbackGate jobId="job-1" onRetried={onRetried} />);
    await userEvent.click(await screen.findByRole('radio'));
    await userEvent.dblClick(screen.getByRole('button', { name: '用选中的模型重试本节点' }));
    expect(retryWithFallback).toHaveBeenCalledTimes(1);
    fetchFallbackOffer.mockResolvedValue(offer({ job_id: 'job-2' }));
    view.rerender(<FallbackGate jobId="job-2" onRetried={onRetried} />);
    await screen.findByRole('radio');
    await act(async () => pending.resolve({ job: { job_id: 'job-1' }, message: '旧任务已重试' }));
    expect(onRetried).not.toHaveBeenCalled();
    expect(screen.queryByText('旧任务已重试')).toBeNull();
  });
});

describe('打开闸门不等于换模型', () => {
  it('渲染只查询，不发起重试', async () => {
    render(<FallbackGate jobId="job-1" />);
    await screen.findByText('模型调用失败');
    expect(fetchFallbackOffer).toHaveBeenCalledWith('job-1');
    // 这是整块功能的语义底线：看过候选不等于用了候选。
    expect(retryWithFallback).not.toHaveBeenCalled();
  });

  it('选中候选后仍不自动提交', async () => {
    render(<FallbackGate jobId="job-1" />);
    await userEvent.click(await screen.findByRole('radio'));
    expect(retryWithFallback).not.toHaveBeenCalled();
  });

  it('点确认才提交，且带上选中的候选', async () => {
    retryWithFallback.mockResolvedValue({
      job: { job_id: 'job-1', status: 'running' },
      agent_id: 'prose_writer', node_name: 'write_prose',
      wire_model_id: 'wire-model-b',
      message: '已把这一次任务里 正文写手 用的模型临时改为 wire-model-b，正在重跑失败的节点。',
    });
    const onRetried = vi.fn();
    render(<FallbackGate jobId="job-1" onRetried={onRetried} />);

    await userEvent.click(await screen.findByRole('radio'));
    await userEvent.click(screen.getByRole('button', { name: '用选中的模型重试本节点' }));

    expect(retryWithFallback).toHaveBeenCalledWith('job-1', 'f1');
    await waitFor(() => expect(onRetried).toHaveBeenCalled());
  });

  it('没选候选时确认按钮不可点', async () => {
    render(<FallbackGate jobId="job-1" />);
    const button = await screen.findByRole('button', { name: '用选中的模型重试本节点' });
    expect((button as HTMLButtonElement).disabled).toBe(true);
  });

  it('提交成功后不再显示选项，避免连点两次', async () => {
    retryWithFallback.mockResolvedValue({
      job: { job_id: 'job-1', status: 'running' },
      agent_id: 'prose_writer', node_name: null,
      wire_model_id: 'wire-model-b', message: '正在重跑失败的节点。',
    });
    render(<FallbackGate jobId="job-1" />);
    await userEvent.click(await screen.findByRole('radio'));
    await userEvent.click(screen.getByRole('button', { name: '用选中的模型重试本节点' }));

    await waitFor(() => expect(screen.getByText(/正在重跑失败的节点/)).toBeTruthy());
    expect(screen.queryByRole('radio')).toBeNull();
  });
});

describe('上游错误原文必须显示', () => {
  it('错误原文与错误类型都摊开，不折叠', async () => {
    /*
     * 「配置错了」（wire ID 写成显示名）与「上游临时故障」表现相同，
     * 而这段文字往往是唯一能区分两者的线索。藏起来就会让配置错误被当成
     * 临时故障反复重试——本轮那次 503 故障就是这么被拖长的。
     */
    render(<FallbackGate jobId="job-1" />);
    expect(await screen.findByText(/503 No available channel/)).toBeTruthy();
    expect(screen.getByText('provider_network')).toBeTruthy();
    // 不该有「展开详情」这种按钮。
    expect(screen.queryByRole('button', { name: /详情/ })).toBeNull();
  });

  it('显示失败的环节、节点与换之前用的模型', async () => {
    render(<FallbackGate jobId="job-1" />);
    expect(await screen.findByText('正文写手')).toBeTruthy();
    expect(screen.getByText('write_prose')).toBeTruthy();
    // 「换之前是哪个」用户要能看出来。
    expect(screen.getByText('wire-model-a')).toBeTruthy();
  });

  it('已重试次数有值时显示', async () => {
    render(<FallbackGate jobId="job-1" />);
    expect(await screen.findByText('2 次')).toBeTruthy();
  });

  it('没有错误原文时不渲染空的错误块', async () => {
    fetchFallbackOffer.mockResolvedValue(offer({
      failure: failure({ error_detail: null, error_type: null }),
    }));
    const { container } = render(<FallbackGate jobId="job-1" />);
    await screen.findByText('模型调用失败');
    expect(container.querySelector('.gate-error')).toBeNull();
  });
});

describe('不可重试时不给按钮', () => {
  it('说清为什么，并且一个选项都不渲染', async () => {
    // 给一个点了没用的按钮，用户会以为是自己操作不对。
    fetchFallbackOffer.mockResolvedValue(offer({
      can_retry: false, candidates: [],
      message: '槽位 creative_longform 还没有登记可用的备用候选。到「模型与设置 → 备用策略」里登记之后，下次失败时这里就能选。',
    }));
    render(<FallbackGate jobId="job-1" />);

    expect(await screen.findByText(/还没有登记可用的备用候选/)).toBeTruthy();
    expect(screen.queryByRole('radio')).toBeNull();
    expect(screen.queryByRole('button', { name: /重试本节点/ })).toBeNull();
  });

  it('失败不是调不通时，仍显示失败详情但不给重试', async () => {
    fetchFallbackOffer.mockResolvedValue(offer({
      can_retry: false,
      failure: failure({ status: 'schema_error', error_type: 'validation' }),
      candidates: [],
      message: '上次失败是「模型返回的内容不合契约」，不是调不通上游，换模型未必有用。',
    }));
    render(<FallbackGate jobId="job-1" />);

    expect(await screen.findByText(/不合契约/)).toBeTruthy();
    // 详情仍给：用户要能看到到底怎么了。
    expect(screen.getByText('正文写手')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /重试本节点/ })).toBeNull();
  });

  it('终态任务列出候选但不给重试按钮', async () => {
    fetchFallbackOffer.mockResolvedValue(offer({
      can_retry: false,
      message: '任务已经是终态（cancelled），不能续跑。',
    }));
    render(<FallbackGate jobId="job-1" />);
    expect(await screen.findByText(/终态/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /重试本节点/ })).toBeNull();
  });
});

describe('作用范围要说清楚', () => {
  it('说明只改这一次任务、只重跑失败节点、实际模型会留痕', async () => {
    /*
     * 三件事缺一不可：
     * - 不改全局绑定 → 否则用户以为自己永久换了主模型
     * - 只重跑失败节点 → 否则他以为要从头再烧一遍 token
     * - 实际模型留痕 → 这是「弹确认」能成立的前提，否则事后无从核对
     */
    render(<FallbackGate jobId="job-1" />);
    const note = await screen.findByText(/只改这一次任务用的模型/);
    expect(note.textContent).toContain('不改全局绑定');
    expect(note.textContent).toContain('已完成的节点不会重跑');
    expect(note.textContent).toContain('创作日志');
  });

  it('候选带备注时显示出来', async () => {
    fetchFallbackOffer.mockResolvedValue(offer({
      candidates: [option({ note: '便宜且够用' })],
    }));
    render(<FallbackGate jobId="job-1" />);
    expect(await screen.findByText('便宜且够用')).toBeTruthy();
  });
});

describe('失败路径', () => {
  it('没有 jobId 时不渲染也不发请求', () => {
    render(<FallbackGate jobId="" />);
    expect(fetchFallbackOffer).not.toHaveBeenCalled();
    expect(screen.queryByText('模型调用失败')).toBeNull();
  });

  it('查询失败时说出原因', async () => {
    fetchFallbackOffer.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    render(<FallbackGate jobId="job-1" failureDetail="原写手服务连接失败" />);
    expect(await screen.findByText(/HTTP 500/)).toBeTruthy();
    expect(screen.getByText('模型调用失败')).toBeTruthy();
    expect(screen.getByText('原写手服务连接失败')).toBeTruthy();
    fetchFallbackOffer.mockResolvedValue(offer());
    await userEvent.click(screen.getByRole('button', { name: '重新读取备用方案' }));
    expect(await screen.findByRole('radio')).toBeTruthy();
    expect(retryWithFallback).not.toHaveBeenCalled();
  });

  it('重试失败时说出原因，且不假称已在重跑', async () => {
    retryWithFallback.mockRejectedValue(new Error('调用后端接口失败：HTTP 409'));
    render(<FallbackGate jobId="job-1" />);
    await userEvent.click(await screen.findByRole('radio'));
    await userEvent.click(screen.getByRole('button', { name: '用选中的模型重试本节点' }));

    expect(await screen.findByText(/HTTP 409/)).toBeTruthy();
    // 失败了就不能显示「正在重跑」。
    expect(screen.queryByText(/正在重跑/)).toBeNull();
    // 选项仍在，用户可以换一个再试。
    expect(screen.getByRole('radio')).toBeTruthy();
  });
});
