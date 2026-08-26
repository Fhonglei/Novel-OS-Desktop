/**
 * 控制台「后台任务」与「token 用量」测试。
 *
 * ## 两件必须钉住的事
 *
 * 1. 任务控制按钮的可用性跟状态一致。画一个点了没反应的「暂停」，
 *    用户会以为任务卡住了而反复点。
 * 2. 金额不完整时必须说出来。把一个偏低的数字当账单显示，用户会据此
 *    判断「这功能很便宜」然后放开用——这比不显示金额更糟。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ErrorsTab } from '@/features/console/ErrorsTab';
import { JobsTab } from '@/features/console/JobsTab';
import { UsageTab } from '@/features/console/UsageTab';
import { cancelJob, fetchJobs, fetchUsageSummary, pauseJob, resumeJob } from '@/services/inspectorClient';
import type { JobStatus, JobView, UsageSummary } from '@/types/inspector';

vi.mock('@/services/inspectorClient', () => ({
  fetchJobs: vi.fn(),
  pauseJob: vi.fn(),
  resumeJob: vi.fn(),
  cancelJob: vi.fn(),
  fetchUsageSummary: vi.fn(),
}));

const mockedFetchJobs = vi.mocked(fetchJobs);
const mockedPause = vi.mocked(pauseJob);
const mockedResume = vi.mocked(resumeJob);
const mockedCancel = vi.mocked(cancelJob);
const mockedUsage = vi.mocked(fetchUsageSummary);

beforeEach(() => {
  mockedFetchJobs.mockReset();
  mockedPause.mockReset();
  mockedResume.mockReset();
  mockedCancel.mockReset();
  mockedUsage.mockReset();
});

function job(overrides: Partial<JobView> = {}): JobView {
  return {
    job_id: 'j1', project_id: 'p1', chapter_id: 'c1',
    job_type: 'chapter_generate', status: 'running', current_node: 'prose_writer',
    thread_id: 't1', progress_note: null, error_type: null, error_detail: null,
    tokens_used: 0, cost_used: 0, revision_round: 0,
    created_at: '2026-08-19T10:00:00+00:00',
    updated_at: '2026-08-19T10:01:00+00:00', finished_at: null,
    ...overrides,
  };
}

function jobList(items: JobView[]) {
  return { items, total: items.length, limit: 50, offset: 0 };
}

const emptyUsage: UsageSummary = {
  project_id: null, run_count: 0, input_tokens: 0, output_tokens: 0,
  cached_tokens: 0, total_tokens: 0, cost: 0, retry_count: 0, failed_runs: 0,
  runs_without_cost: 0, cost_is_partial: false, first_run_at: null,
  last_run_at: null, by_agent: [], by_day: [], recent_runs: [],
  message: '还没有模型调用记录。',
};

describe('后台任务分区', () => {
  it('没有任务时说明是这个项目没有，并说清任务从哪来', async () => {
    mockedFetchJobs.mockResolvedValue(jobList([]));
    render(<JobsTab projectId="p1" />);
    /*
     * 空态措辞按设计稿（`#csJobs` 的 `data-st="empty"`）。它比原来那句
     * 「当前项目还没有后台任务。」多说了两件事：任务是怎么产生的，
     * 以及任务可续跑——空态的价值就在于告诉用户下一步做什么。
     */
    await waitFor(() => expect(screen.getByText(/这个项目还没有发起过任务/)).toBeTruthy());
    expect(screen.getByText(/每个节点跑完都会落一个检查点/)).toBeTruthy();
  });

  it('按项目过滤', async () => {
    mockedFetchJobs.mockResolvedValue(jobList([]));
    render(<JobsTab projectId="p1" />);
    await waitFor(() => expect(mockedFetchJobs).toHaveBeenCalledWith({ projectId: 'p1' }));
  });

  /**
   * 按钮可用性逐状态钉住。
   *
   * 表里每一行是「这个状态下，暂停 / 继续 / 取消分别该不该能点」。
   */
  it.each<[JobStatus, boolean, boolean, boolean]>([
    ['running', true, false, true],
    ['paused', false, true, true],
    ['pending', false, false, true],
    ['awaiting_user', false, false, true],
    ['completed', false, false, false],
    ['failed', false, false, false],
    ['cancelled', false, false, false],
  ])('状态 %s 时按钮可用性正确', async (status, canPause, canResume, canCancel) => {
    mockedFetchJobs.mockResolvedValue(jobList([job({ status })]));
    render(<JobsTab projectId="p1" />);

    await waitFor(() => expect(screen.getByRole('button', { name: '暂停' })).toBeTruthy());
    const button = (name: string) =>
      screen.getByRole('button', { name }) as HTMLButtonElement;
    expect(button('暂停').disabled).toBe(!canPause);
    expect(button('继续').disabled).toBe(!canResume);
    expect(button('取消').disabled).toBe(!canCancel);
  });

  it('禁用时把原因写在 title 上', async () => {
    mockedFetchJobs.mockResolvedValue(jobList([job({ status: 'completed' })]));
    render(<JobsTab projectId="p1" />);
    await waitFor(() => expect(screen.getByRole('button', { name: '取消' })).toBeTruthy());
    expect(screen.getByRole('button', { name: '取消' }).getAttribute('title'))
      .toBe('任务已经结束，不能取消');
  });

  it('暂停成功后重新取数', async () => {
    mockedFetchJobs.mockResolvedValue(jobList([job({ status: 'running' })]));
    mockedPause.mockResolvedValue({});
    render(<JobsTab projectId="p1" />);

    await waitFor(() => expect(screen.getByRole('button', { name: '暂停' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '暂停' }));

    await waitFor(() => expect(mockedPause).toHaveBeenCalledWith('j1'));
    expect(mockedFetchJobs).toHaveBeenCalledTimes(2);
    await waitFor(() => expect(screen.getByText('已暂停该任务。')).toBeTruthy());
  });

  it('控制失败时显示中文错误，不静默', async () => {
    mockedFetchJobs.mockResolvedValue(jobList([job({ status: 'running' })]));
    mockedPause.mockRejectedValue(new Error('调用后端接口失败：任务已结束，不能暂停'));
    render(<JobsTab projectId="p1" />);

    await waitFor(() => expect(screen.getByRole('button', { name: '暂停' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '暂停' }));

    await waitFor(() => expect(screen.getByText(/不能暂停/)).toBeTruthy());
  });

  it('失败任务的错误详情显示出来', async () => {
    mockedFetchJobs.mockResolvedValue(jobList([
      job({ status: 'failed', error_detail: '模型返回了空内容，无法完成生成。' }),
    ]));
    render(<JobsTab projectId="p1" />);
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('模型返回了空内容'));
  });

  it('读取失败时给出重试', async () => {
    mockedFetchJobs.mockRejectedValue(new Error('调用后端接口失败：HTTP 503'));
    render(<JobsTab projectId="p1" />);
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('HTTP 503'));
    expect(screen.getByRole('button', { name: '重试' })).toBeTruthy();
  });
});

describe('token 用量分区', () => {
  it('0 次调用说成「还没有调用记录」，不显示成花了 0 元', async () => {
    mockedUsage.mockResolvedValue(emptyUsage);
    render(<UsageTab projectId="" />);

    await waitFor(() => expect(screen.getByText('还没有模型调用记录。')).toBeTruthy());
    // 没有调用时不该出现任何金额栏位，否则像是「统计接上了且免费」。
    expect(screen.queryByText('费用')).toBeNull();
  });

  it('金额不完整时常驻提示，不靠 hover', async () => {
    mockedUsage.mockResolvedValue({
      ...emptyUsage,
      run_count: 5, input_tokens: 9000, output_tokens: 2000, total_tokens: 11000,
      cost: 0.03, runs_without_cost: 2, cost_is_partial: true,
      message: '共 5 次调用。其中 2 次没有价格配置，金额被低估；在设置里为对应模型填写价格后金额才完整。',
    });
    render(<UsageTab projectId="" />);

    await waitFor(() => expect(screen.getByText('不完整')).toBeTruthy());
    expect(screen.getByRole('alert').textContent).toContain('金额被低估');
  });

  it('按 Agent 分组显示 token 与费用', async () => {
    mockedUsage.mockResolvedValue({
      ...emptyUsage,
      run_count: 2, input_tokens: 5000, output_tokens: 3200, total_tokens: 8200,
      cost: 0.26,
      by_agent: [{
        agent_id: 'prose_writer', capability_slot: 'creative_longform',
        model_name: 'wire-model-a', run_count: 1, input_tokens: 4000,
        output_tokens: 3000, cached_tokens: 0, cost: 0.25, failed_runs: 0,
        avg_latency_ms: 900, last_run_at: '2026-08-19T10:00:00+00:00',
      }],
      message: '共 2 次调用。',
    });
    render(<UsageTab projectId="" />);

    await waitFor(() => expect(screen.getByText('prose_writer')).toBeTruthy());
    expect(screen.getByText('creative_longform')).toBeTruthy();
    expect(screen.getByText('8,200')).toBeTruthy();
  });

  it('按项目过滤时传 project_id', async () => {
    mockedUsage.mockResolvedValue(emptyUsage);
    render(<UsageTab projectId="p1" />);
    await waitFor(() => expect(mockedUsage).toHaveBeenCalledWith('p1'));
  });

  it('未选项目时统计全部', async () => {
    mockedUsage.mockResolvedValue(emptyUsage);
    render(<UsageTab projectId="" />);
    await waitFor(() => expect(mockedUsage).toHaveBeenCalledWith(undefined));
  });
});

/**
 * 错误分页（设计稿 `#csErrors`）。
 *
 * 迁移前这一页是 `entries.filter(level === 'error')`——**只有前端自己的错误**。
 * 真正要排查的是模型调用层的失败（上游 503、schema 不合、槽位未绑定被阻断），
 * 那些记在 `agent_runs.error_type` / `error_detail` 里，前端此前一次都没读过。
 *
 * 所以这一组钉住三件事：真读了那个来源、两个来源分开列、blocked 不当成故障。
 */
describe('错误分页', () => {
  function runStub(overrides: Partial<UsageSummary['recent_runs'][number]> = {}) {
    return {
      run_id: 'r1', job_id: 'j1', project_id: 'p1',
      agent_id: 'summarizer', node_name: 'summarize_node', capability_slot: 'summarization',
      provider: 'provider_a', model_name: 'model-x',
      input_tokens: 100, output_tokens: 50, cached_tokens: 0, cost: 0.01,
      latency_ms: 1420, status: 'model_error',
      error_type: 'model_error',
      error_detail: '上游返回 503 Service Unavailable，重试 3 次后放弃。',
      retry_count: 3, created_at: '2026-08-19T21:52:14+00:00',
      ...overrides,
    };
  }

  it('读的是 agent_runs 的错误，不只是前端日志', async () => {
    mockedUsage.mockResolvedValue({ ...emptyUsage, run_count: 1, recent_runs: [runStub()] });
    render(<ErrorsTab projectId="p1" entries={[]} />);

    // 前端日志为空，但这一页仍然要列出调用层的失败。
    expect(await screen.findByText('model_error')).toBeTruthy();
    expect(screen.getByText(/上游返回 503/)).toBeTruthy();
    /*
     * Agent、节点、槽位三项都要标出来：定位一个失败需要「谁在跑」
     * 「跑到哪一步」「用的哪个槽位」，少一项就得去别的页拼。
     * （stub 里 agent_id 与 node_name 刻意取不同值——取同值时两个标签
     * 文本一样，断言会撞在查询写法上而不是这条约束上。）
     */
    expect(screen.getByText('summarizer')).toBeTruthy();
    expect(screen.getByText('summarize_node')).toBeTruthy();
    expect(screen.getByText('summarization')).toBeTruthy();
  });

  it('blocked 用警示色而不是错误色——它不是故障，是槽位没绑定', async () => {
    mockedUsage.mockResolvedValue({
      ...emptyUsage,
      run_count: 1,
      recent_runs: [runStub({
        run_id: 'r2', agent_id: 'continuity_checker', capability_slot: 'continuity_check',
        status: 'blocked', error_type: 'blocked',
        error_detail: 'resolve_model(agent_id=continuity_checker) → None',
      })],
    });
    render(<ErrorsTab projectId="p1" entries={[]} />);

    await screen.findByText('blocked');
    /*
     * 措辞必须说明「这不是故障」并指向规格 3.2（不回退到内置模型）。
     * 用红色 + 「失败」会让用户去查日志，而他要做的是去绑一个模型。
     */
    expect(screen.getByText(/这不是故障/)).toBeTruthy();
    expect(screen.getByText(/不回退到任何内置模型/)).toBeTruthy();
  });

  it('模型调用失败与界面操作失败分两节列，不合成一列', async () => {
    mockedUsage.mockResolvedValue({ ...emptyUsage, run_count: 1, recent_runs: [runStub()] });
    render(<ErrorsTab
      projectId="p1"
      entries={[{ id: 'e1', time: '14:08', level: 'error', message: '打开设定失败：请求超时。' }]}
    />);

    /*
     * 合成一列会让「后端调用挂了」和「我这次点击失败了」长得一样，
     * 而这两件事的下一步完全不同。
     */
    expect(await screen.findByText('模型调用失败')).toBeTruthy();
    expect(screen.getByText('界面操作失败')).toBeTruthy();
    expect(screen.getByText(/打开设定失败/)).toBeTruthy();
  });

  it('两个来源都为空时说「没有错误」，并说明这一页收录什么', async () => {
    mockedUsage.mockResolvedValue(emptyUsage);
    render(<ErrorsTab projectId="p1" entries={[]} />);

    expect(await screen.findByText('没有错误')).toBeTruthy();
    // 说明收录范围，否则用户不知道「没有错误」是真没有还是这一页没接上。
    expect(screen.getByText(/agent_runs/)).toBeTruthy();
  });

  it('这一页自己读不到时说明通常是后端整体不可用，并给不依赖后端的兜底', async () => {
    mockedUsage.mockRejectedValue(new Error('HTTP 503'));
    render(<ErrorsTab projectId="p1" entries={[]} />);

    expect(await screen.findByText('读不到错误记录')).toBeTruthy();
    // 排查工具本身也读不到时，唯一的手段是直接看日志文件。
    expect(screen.getByText(/logs/)).toBeTruthy();
  });
});
