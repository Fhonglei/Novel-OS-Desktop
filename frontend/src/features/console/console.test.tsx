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

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ConsoleOverlay } from '@/features/console/ConsoleOverlay';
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
    project_title: '星海来信', chapter_title: '雨夜来客', chapter_number: 3,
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

  it('主行显示中文任务与真实作品章节，原始标识和用量可在详情中查看', async () => {
    mockedFetchJobs.mockResolvedValue(jobList([job({
      revision_round: 2, tokens_used: 1234, cost_used: 0.025,
      progress_note: '已生成两份候选，正在完成审校。',
    })]));
    render(<JobsTab projectId="p1" />);

    expect(await screen.findByText('章节生成')).toBeTruthy();
    expect(screen.getByText('星海来信 · 第 3 章 · 雨夜来客')).toBeTruthy();
    expect(screen.getByText('撰写正文')).toBeTruthy();
    expect(screen.getByText('第 2 轮修订')).toBeTruthy();
    for (const value of ['j1', 'p1', 'c1', 't1', 'chapter_generate', 'prose_writer']) {
      expect(screen.queryByText(value)).toBeNull();
    }

    fireEvent.click(screen.getByRole('button', { name: '展开任务详情' }));
    const details = screen.getByRole('region', { name: '任务详情' });
    for (const value of ['j1', 'p1', 'c1', 't1', 'chapter_generate', 'prose_writer']) {
      expect(within(details).getByText(value)).toBeTruthy();
    }
    expect(within(details).getByText('已生成两份候选，正在完成审校。')).toBeTruthy();
    expect(within(details).getByText('1,234 token')).toBeTruthy();
    expect(within(details).getByText('0.0250')).toBeTruthy();
    expect(screen.getByRole('button', { name: '收起任务详情' }).getAttribute('aria-controls'))
      .toBe(details.id);
  });

  it('已结束任务按真实结束时间计算总历时，不把更新时间当作结束', async () => {
    mockedFetchJobs.mockResolvedValue(jobList([job({
      status: 'completed', finished_at: '2026-08-19T10:02:05+00:00',
    })]));
    render(<JobsTab projectId="p1" />);

    expect(await screen.findByText('2 分 5 秒')).toBeTruthy();
    expect(screen.queryByText('1 分 0 秒')).toBeNull();
    expect(screen.getByText(/包含排队、暂停与等待确认/)).toBeTruthy();
  });

  it.each<Partial<JobView>>([
    { finished_at: null },
    { finished_at: '无有效结束时间' },
    { finished_at: '2026-08-19T09:59:59+00:00' },
    { created_at: '无有效创建时间', finished_at: '2026-08-19T10:02:05+00:00' },
  ])('时间记录缺失或不合理时不生成误导性的耗时：%j', async values => {
    mockedFetchJobs.mockResolvedValue(jobList([job({ status: 'completed', ...values })]));
    render(<JobsTab projectId="p1" />);

    expect(await screen.findByText(values.finished_at === null ? '结束时间未记录' : '时间不可用')).toBeTruthy();
    expect(screen.queryByText('0 秒')).toBeNull();
  });

  it('未结束任务的总历时包含暂停时间，按当前时刻计算', async () => {
    const clock = vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2026-08-19T10:05:00+00:00'));
    try {
      mockedFetchJobs.mockResolvedValue(jobList([job({ status: 'paused' })]));
      render(<JobsTab projectId="p1" />);
      expect(await screen.findByText('5 分 0 秒')).toBeTruthy();
      expect(screen.getByText('已暂停')).toBeTruthy();
    } finally {
      clock.mockRestore();
    }
  });

  it('旧响应缺少作品章节名、遇到未知类型或节点时，说明缺口并保留诊断原值', async () => {
    const oldJob = job({ job_type: 'new_job_type', current_node: 'new_node' });
    delete oldJob.project_title;
    delete oldJob.chapter_title;
    delete oldJob.chapter_number;
    mockedFetchJobs.mockResolvedValue(jobList([oldJob]));
    render(<JobsTab projectId="p1" />);

    expect(await screen.findByText('任务类型待核对')).toBeTruthy();
    expect(screen.getByText('作品名称暂不可用 · 章节名称暂不可用')).toBeTruthy();
    expect(screen.getByText('阶段待核对')).toBeTruthy();
    expect(screen.queryByText('new_job_type')).toBeNull();
    expect(screen.queryByText('new_node')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '展开任务详情' }));
    expect(screen.getByText('new_job_type')).toBeTruthy();
    expect(screen.getByText('new_node')).toBeTruthy();
  });

  it('未关联章节的项目任务不冒充缺失或第一章任务', async () => {
    mockedFetchJobs.mockResolvedValue(jobList([job({
      chapter_id: null, chapter_title: null, chapter_number: null, job_type: 'import',
      current_node: null, status: 'pending',
    })]));
    render(<JobsTab projectId="p1" />);
    expect(await screen.findByText('内容导入')).toBeTruthy();
    expect(screen.getByText('星海来信 · 未关联章节')).toBeTruthy();
    expect(screen.getByText('等待开始')).toBeTruthy();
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

  it.each([
    ['paused', '继续'], ['pending', '取消'], ['awaiting_user', '取消'],
  ] as const)('%s 任务仍可通过主行执行%s', async (status, action) => {
    const request = action === '继续' ? mockedResume : mockedCancel;
    request.mockResolvedValue({});
    mockedFetchJobs.mockResolvedValue(jobList([job({ status })]));
    render(<JobsTab projectId="p1" />);
    fireEvent.click(await screen.findByRole('button', { name: action }));
    await waitFor(() => expect(request).toHaveBeenCalledWith('j1'));
    await waitFor(() => expect(mockedFetchJobs).toHaveBeenCalledTimes(2));
    expect(screen.getByText(`已${action}该任务。`)).toBeTruthy();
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

  it('收起时显示简短失败原因，展开后完整错误、类型和控制入口都保留', async () => {
    const detail = '模型返回了空内容，无法完成生成。\n尝试 3 次后停止；请核对当前模型的响应内容。';
    mockedFetchJobs.mockResolvedValue(jobList([job({
      status: 'failed', error_type: 'empty_response', error_detail: detail,
    })]));
    render(<JobsTab projectId="p1" />);
    expect((await screen.findByRole('alert')).textContent).toContain('模型返回了空内容');
    expect(screen.queryByText(/尝试 3 次后停止/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '查看详情' }));
    const details = screen.getByRole('region', { name: '任务详情' });
    expect(details.textContent).toContain(detail);
    expect(within(details).getByText('empty_response')).toBeTruthy();
    for (const name of ['暂停', '继续', '取消']) {
      expect((screen.getByRole('button', { name }) as HTMLButtonElement).disabled).toBe(true);
    }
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

    await waitFor(() => expect(screen.getByText('费用未完整计价')).toBeTruthy());
    expect(screen.getByText(/已知费用 0.0300 · 2 次未计价/)).toBeTruthy();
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

/**
 * 标签徽标（设计稿 `#csJobs` / `#csErrors` 的 `.count`）。
 *
 * 徽标的全部价值是**不点开就知道有没有事**。所以这里的断言重心是
 * 「该出现时出现、不该出现时不出现」，以及「数的是什么要说得清」——
 * 一个含义不明的数字比没有数字更容易误导。
 */
describe('控制台标签徽标', () => {
  const IDLE = {
    status: 'idle' as const, label: null, error: null, notice: null, cancellable: false,
  };

  function renderConsole(options: {
    jobs?: JobView[];
    entries?: { id: string; level: 'info' | 'warn' | 'error'; message: string; time: string }[];
  } = {}) {
    mockedFetchJobs.mockResolvedValue(jobList(options.jobs ?? []));
    mockedUsage.mockResolvedValue(emptyUsage);
    return render(<ConsoleOverlay
      entries={options.entries ?? []}
      operation={IDLE}
      onCancel={vi.fn()}
      onClear={vi.fn()}
      projectId="p1"
    />);
  }

  it('有未结束的任务时，后台任务标签显示个数', async () => {
    renderConsole({ jobs: [job({ status: 'running' }), job({ job_id: 'j2', status: 'pending' })] });
    const tab = await screen.findByRole('tab', { name: /后台任务/ });
    expect(await within(tab).findByText('2')).toBeTruthy();
  });

  it('已结束的任务不计入徽标', async () => {
    /*
     * 把已完成的算进来，徽标会一直挂着一个越来越大的数字然后被无视——
     * 一个永远亮着的提示等于没有提示。
     */
    renderConsole({
      jobs: [
        job({ status: 'completed' }),
        job({ job_id: 'j2', status: 'failed' }),
        job({ job_id: 'j3', status: 'cancelled' }),
      ],
    });
    const tab = await screen.findByRole('tab', { name: /后台任务/ });
    await waitFor(() => { expect(mockedFetchJobs).toHaveBeenCalled(); });
    expect(within(tab).queryByText(/^\d+$/)).toBeNull();
  });

  it('等你确认与已暂停都算未结束', async () => {
    // 这两种最需要提醒：它们不会自己往下走，用户不看就一直卡着。
    renderConsole({
      jobs: [job({ status: 'awaiting_user' }), job({ job_id: 'j2', status: 'paused' })],
    });
    const tab = await screen.findByRole('tab', { name: /后台任务/ });
    expect(await within(tab).findByText('2')).toBeTruthy();
  });

  it('徽标说清这个数是什么，避免与列表长度对不上被当成错', async () => {
    /*
     * 点进去看到的列表含已完成的任务，会比徽标长。徽标必须自带解释，
     * 否则「徽标 1、列表 20」看起来像数据不一致。
     */
    renderConsole({ jobs: [job({ status: 'running' }), job({ job_id: 'j2', status: 'completed' })] });
    const tab = await screen.findByRole('tab', { name: /后台任务/ });
    const badge = await within(tab).findByText('1');
    expect(badge.getAttribute('title')).toMatch(/还没结束/);
  });

  it('读不到任务时不显示徽标，也不显示 0', async () => {
    /*
     * 显示 0 是在断言「没有事」，而那可能是假的（只是读不到）。
     * 真正的错误提示归「后台任务」页——那里有重试。
     */
    mockedFetchJobs.mockRejectedValue(new Error('HTTP 503'));
    mockedUsage.mockResolvedValue(emptyUsage);
    render(<ConsoleOverlay
      entries={[]} operation={IDLE} onCancel={vi.fn()} onClear={vi.fn()} projectId="p1"
    />);
    const tab = await screen.findByRole('tab', { name: /后台任务/ });
    await waitFor(() => { expect(mockedFetchJobs).toHaveBeenCalled(); });
    expect(within(tab).queryByText('0')).toBeNull();
    expect(within(tab).queryByText(/^\d+$/)).toBeNull();
  });

  it('错误徽标只数前端错误，与任务侧的错误不合成一个数', async () => {
    /*
     * 两者口径不同（前端日志 vs agent_runs），合起来用户点进「错误」页
     * 会发现数量对不上。这条锁住既有的分开口径。
     */
    renderConsole({
      entries: [
        { id: 'e1', level: 'error', message: '前端错误', time: '10:00:00' },
        { id: 'e2', level: 'info', message: '普通日志', time: '10:00:01' },
      ],
    });
    const tab = await screen.findByRole('tab', { name: /错误/ });
    expect(within(tab).getByText('1')).toBeTruthy();
  });
});

/**
 * 日志行末尾标记。
 *
 * 钉的是**语义**而不是符号长相：这一列表达结果，`info` 那一档还没有结果，
 * 所以不能是绿勾。此前它是绿勾，于是「开始：保存草稿」看起来像「保存成功了」。
 */
describe('运行日志的结果标记', () => {
  const IDLE = {
    status: 'idle' as const, label: null, error: null, notice: null, cancellable: false,
  };

  function renderLog(
    entries: { id: string; level: 'info' | 'warn' | 'error'; message: string; time: string }[],
  ) {
    mockedFetchJobs.mockResolvedValue(jobList([]));
    mockedUsage.mockResolvedValue(emptyUsage);
    return render(<ConsoleOverlay
      entries={entries}
      operation={IDLE}
      onCancel={vi.fn()}
      onClear={vi.fn()}
      projectId="p1"
    />);
  }

  it('info 是「进行中」的箭头，不是表示已完成的绿勾', () => {
    const { container } = renderLog([
      { id: 'e1', level: 'info', message: '开始：保存草稿', time: '10:00:00' },
    ]);

    const mark = container.querySelector('.log-row .log-info');
    expect(mark).not.toBeNull();
    expect(mark!.textContent).toBe('→');
    expect(container.querySelector('.log-row .log-ok')).toBeNull();
  });

  it('警告与错误不同色——降级和中断必须能一眼分开', () => {
    const { container } = renderLog([
      { id: 'e1', level: 'warn', message: '已取消等待：生成正文', time: '10:00:00' },
      { id: 'e2', level: 'error', message: '保存草稿 失败：连接被拒绝', time: '10:00:01' },
    ]);

    expect(container.querySelector('.log-warn')!.textContent).toBe('!');
    expect(container.querySelector('.log-err')!.textContent).toBe('×');
  });

  it('符号本身不进可访问树，含义由文字承载', () => {
    const { container } = renderLog([
      { id: 'e1', level: 'error', message: '保存失败', time: '10:00:00' },
    ]);

    expect(container.querySelector('.log-err')!.getAttribute('aria-hidden')).toBe('true');
    /*
      读屏拿到的是「错误」这两个字，而不是一个念不出来的 ×。
      按 `.sr-only` 取而不是按文字取：「错误」也是标签页的名字，
      全局按文字会抓到两个。
    */
    const spoken = container.querySelector('.log-row .sr-only');
    expect(spoken!.textContent).toBe('错误');
  });

  it('三列的顺序是时间 · 内容 · 标记', () => {
    const { container } = renderLog([
      { id: 'e1', level: 'info', message: '开始：读取章节', time: '10:00:00' },
    ]);

    const row = container.querySelector('.log-row')!;
    const cells = [...row.querySelectorAll(':scope > span')];
    expect(cells[0]!.textContent).toBe('10:00:00');
    expect(cells[1]!.textContent).toBe('开始：读取章节');
    /*
      第三格必须是标记。顺序错了不会报错，只会让 panels.css 的
      `43px minmax(0,1fr) 16px` 把正文压进 16px 那一列。
    */
    expect(cells[2]!.textContent).toBe('→');
  });
});
