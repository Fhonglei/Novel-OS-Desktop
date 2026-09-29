/**
 * AI 编辑部面板测试。
 *
 * ## 最重要的一条：不允许出现编造的进度
 *
 * 一次 LLM 调用只有四态，不上报「完成了 72%」。所以这里断言界面上
 * **没有百分号、没有进度条元素**，取而代之的是走动的已耗时。
 *
 * 其余两条：
 * - 未配模型要报「未配模型」而不是「本轮未参与」（规格 3.2、18.5）；
 * - 暂停 / 等待用户时耗时要停住不走，否则用户会以为它还在跑。
 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { EditorialDock } from '@/features/dock/EditorialDock';
import { fetchEditorialStatus } from '@/services/editorialClient';
import type { AgentCard, EditorialStatus } from '@/types/editorial';

vi.mock('@/services/editorialClient', () => ({ fetchEditorialStatus: vi.fn() }));

const mockedFetch = vi.mocked(fetchEditorialStatus);

function agentStub(overrides: Partial<AgentCard> = {}): AgentCard {
  return {
    agent_id: 'prose_writer',
    agent_name: '正文写手',
    agent_group: 'writing',
    capability_slot: 'creative_longform',
    duty: '快速模式下直接生成整章正文',
    activity: 'never_run',
    current_node: null,
    elapsed_ms: null,
    last_latency_ms: null,
    last_run_at: null,
    run_count: 0,
    failed_count: 0,
    tokens: 0,
    model_name: 'claude-opus-5',
    note: null,
    implemented: true,
    ...overrides,
  };
}

function statusStub(overrides: Partial<EditorialStatus> = {}): EditorialStatus {
  return {
    total_agents: 30,
    bound_agents: 30,
    running_count: 0,
    groups: [{
      group: 'writing',
      label: '写作',
      agents: [agentStub()],
      running_count: 0,
    }],
    planned_agents: [],
    active_job_id: null,
    active_job_node: null,
    active_job_status: null,
    active_job_elapsed_ms: null,
    message: '30/30 个 Agent 已就绪，当前没有运行中的任务。',
    ...overrides,
  };
}

function renderDock(status: EditorialStatus) {
  mockedFetch.mockResolvedValue(status);
  const onOpenSettings = vi.fn();
  const rendered = render(
    <EditorialDock projectId="p1" onOpenSettings={onOpenSettings} />,
  );
  return { ...rendered, onOpenSettings };
}

beforeEach(() => { mockedFetch.mockReset(); });
afterEach(() => { vi.useRealTimers(); });

describe('EditorialDock', () => {
  it('显示 Agent 总数与就绪数', async () => {
    renderDock(statusStub());
    expect(await screen.findByText('AI 编辑部 30/30')).toBeTruthy();
  });

  it('界面上不出现任何百分比或进度条', async () => {
    // 这是本文件的核心断言。LLM 调用没有中间进度，
    // 出现百分号就说明有人编了一个数字。
    renderDock(statusStub({
      running_count: 1,
      active_job_id: 'job-1',
      active_job_node: 'write_prose',
      active_job_status: 'running',
      active_job_elapsed_ms: 18_200,
      groups: [{
        group: 'writing',
        label: '写作',
        agents: [agentStub({
          activity: 'running',
          current_node: 'write_prose',
          elapsed_ms: 18_200,
          last_latency_ms: 16_400,
        })],
        running_count: 1,
      }],
      message: '1 个 Agent 正在工作。',
    }));

    await screen.findByText('AI 编辑部 30/30');
    const text = document.body.textContent ?? '';
    expect(text).not.toContain('%');
    // 也不该有 progressbar 语义元素。
    expect(screen.queryAllByRole('progressbar')).toHaveLength(0);
    expect(document.querySelectorAll('progress')).toHaveLength(0);
  });

  it('运行中显示走动的已耗时', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderDock(statusStub({
      running_count: 1,
      active_job_id: 'job-1',
      active_job_status: 'running',
      active_job_elapsed_ms: 18_200,
      groups: [{
        group: 'writing',
        label: '写作',
        agents: [agentStub({
          activity: 'running', current_node: 'write_prose', elapsed_ms: 18_200,
        })],
        running_count: 1,
      }],
    }));

    await waitFor(() => expect(screen.getAllByText(/已耗时 18\.2 秒/).length).toBeGreaterThan(0));

    // 本地累加：过 1 秒后应该显示 19.2 秒左右。
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(screen.getAllByText(/已耗时 19\.\d 秒/).length).toBeGreaterThan(0);
  });

  it('暂停时耗时停住不走', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderDock(statusStub({
      running_count: 0,
      active_job_id: 'job-1',
      active_job_status: 'paused',
      active_job_elapsed_ms: 30_000,
      message: '任务已暂停。',
    }));

    await waitFor(() => expect(screen.getByText(/已耗时 30\.0 秒/)).toBeTruthy());
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    // 还是 30.0：暂停的任务耗时继续累加会让用户以为它还在跑。
    expect(screen.getByText(/已耗时 30\.0 秒/)).toBeTruthy();
  });

  it('未配模型报未配模型，不报本轮未参与', async () => {
    renderDock(statusStub({
      bound_agents: 0,
      groups: [{
        group: 'writing',
        label: '写作',
        agents: [agentStub({
          activity: 'unbound',
          model_name: null,
          note: '所属能力槽位未绑定模型，这个 Agent 现在不能运行。',
        })],
        running_count: 0,
      }],
      message: '还没有 Agent 绑定到可用模型。先到「模型与设置」里配置。',
    }));

    await screen.findByText('AI 编辑部 0/30');
    expect(screen.getByText(/未配模型/)).toBeTruthy();
    expect(screen.queryByText(/本轮未参与/)).toBeNull();
  });

  it('全部未绑定时给出去配置的入口', async () => {
    const { onOpenSettings } = renderDock(statusStub({
      bound_agents: 0,
      message: '还没有 Agent 绑定到可用模型。',
    }));

    fireEvent.click(await screen.findByRole('button', { name: '去配置模型' }));
    expect(onOpenSettings).toHaveBeenCalled();
  });

  it('展开某个 Agent 显示职责、模型与上次耗时', async () => {
    renderDock(statusStub({
      groups: [{
        group: 'writing',
        label: '写作',
        agents: [agentStub({
          activity: 'done', last_latency_ms: 16_400, run_count: 12, tokens: 18_421,
        })],
        running_count: 0,
      }],
    }));

    fireEvent.click(await screen.findByRole('button', { name: /正文写手/ }));

    expect(screen.getByText('快速模式下直接生成整章正文')).toBeTruthy();
    expect(screen.getByText('claude-opus-5')).toBeTruthy();
    // 上次耗时是「还要多久」的唯一有依据的参照。
    expect(screen.getByText('16.4 秒')).toBeTruthy();
    expect(screen.getByText('18,421')).toBeTruthy();
  });

  it('没跑过时上次耗时如实说没有记录，不给估算值', async () => {
    renderDock(statusStub());
    fireEvent.click(await screen.findByRole('button', { name: /正文写手/ }));
    expect(screen.getByText('没有记录')).toBeTruthy();
  });

  it('确定性节点说明这一步不调用 Agent', async () => {
    renderDock(statusStub({
      running_count: 0,
      active_job_id: 'job-1',
      active_job_node: 'build_context',
      active_job_status: 'running',
      active_job_elapsed_ms: 1200,
      message: '正在执行 build_context，这一步由确定性代码完成，不调用 Agent。',
    }));

    // 不说明的话，用户看到「有任务在跑但没有 Agent 在动」会以为界面坏了。
    expect(await screen.findByText(/不调用 Agent/)).toBeTruthy();
  });

  it('失败的 Agent 显示错误原因', async () => {
    renderDock(statusStub({
      groups: [{
        group: 'writing',
        label: '写作',
        agents: [agentStub({
          activity: 'failed',
          note: '上游返回 429，已重试三次。',
          run_count: 5,
          failed_count: 2,
        })],
        running_count: 0,
      }],
    }));

    fireEvent.click(await screen.findByRole('button', { name: /正文写手/ }));
    expect(screen.getByText('上游返回 429，已重试三次。')).toBeTruthy();
    expect(screen.getByText(/失败 2/)).toBeTruthy();
  });

  it('没有活动任务时不轮询', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderDock(statusStub());
    await waitFor(() => expect(mockedFetch).toHaveBeenCalledTimes(1));

    await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
    // 没任务时轮询是纯浪费。
    expect(mockedFetch).toHaveBeenCalledTimes(1);
  });

  it('有活动任务时定期刷新', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderDock(statusStub({
      running_count: 1,
      active_job_id: 'job-1',
      active_job_status: 'running',
      active_job_elapsed_ms: 1000,
    }));
    await waitFor(() => expect(mockedFetch).toHaveBeenCalledTimes(1));

    await act(async () => { await vi.advanceTimersByTimeAsync(3200); });
    await waitFor(() => expect(mockedFetch.mock.calls.length).toBeGreaterThan(1));
  });

  it('读取失败时给出错误与重试', async () => {
    mockedFetch.mockRejectedValue(new Error('后端未启动'));
    render(<EditorialDock projectId="p1" onOpenSettings={vi.fn()} />);

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('后端未启动');
    expect(screen.getByRole('button', { name: '重试' })).toBeTruthy();
  });

  it('运行中的 Agent 带呼吸点，其余不带', async () => {
    renderDock(statusStub({
      running_count: 1,
      active_job_id: 'job-1',
      active_job_status: 'running',
      active_job_elapsed_ms: 5000,
      groups: [{
        group: 'writing',
        label: '写作',
        agents: [
          agentStub({ activity: 'running', elapsed_ms: 5000 }),
          agentStub({ agent_id: 'style_enforcer', agent_name: '文风', activity: 'idle' }),
        ],
        running_count: 1,
      }],
    }));

    await screen.findByText('AI 编辑部 30/30');
    // 呼吸点是全页唯一的连续动画，只在真有 Agent 在跑时出现。
    const breathing = document.querySelectorAll('.editorial-row .dot-busy.is-live');
    expect(breathing).toHaveLength(1);
  });
});

/*
 * 规划中的 Agent 放在 `planned_agents`，不在 `groups` 里，也不进
 * `bound_agents / total_agents`。这里守的是「看得到、但不误导」。
 */
describe('EditorialDock 规划中的 Agent', () => {
  const planned = agentStub({
    agent_id: 'agent_router',
    agent_name: 'Agent Router',
    agent_group: 'memory',
    capability_slot: 'planning_reasoning',
    duty: '根据章节难度决定启用哪些 Agent',
    activity: 'unimplemented',
    model_name: null,
    implemented: false,
    note: '规划中，尚未实现：编排图不会调用它，给它绑定模型不会生效。',
  });

  it('单独一组、默认收起，并说明不计入分母', async () => {
    renderDock(statusStub({ total_agents: 20, bound_agents: 20, planned_agents: [planned] }));

    expect(await screen.findByText('AI 编辑部 20/20')).toBeTruthy();
    expect(screen.getByText('规划中（未实现）')).toBeTruthy();
    expect(screen.getByText(/不计入上面的/)).toBeTruthy();
    const toggle = screen.getByRole('button', { name: '展开 1 个' });
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(screen.queryByText('Agent Router')).toBeNull();

    fireEvent.click(toggle);
    expect(screen.getByText('Agent Router')).toBeTruthy();
    expect(screen.getByText('未实现')).toBeTruthy();
  });

  it('展开详情只给职责与槽位，不显示「未绑定」「没有记录」', async () => {
    renderDock(statusStub({ planned_agents: [planned] }));
    fireEvent.click(await screen.findByRole('button', { name: '展开 1 个' }));
    fireEvent.click(screen.getByText('Agent Router'));

    expect(screen.getByText('根据章节难度决定启用哪些 Agent')).toBeTruthy();
    expect(screen.getByText('planning_reasoning')).toBeTruthy();
    expect(screen.getByText(/尚未实现/)).toBeTruthy();
    expect(screen.queryByText('未绑定')).toBeNull();
    expect(screen.queryByText('没有记录')).toBeNull();
  });

  it('没有规划中的 Agent 时不画这一组', async () => {
    renderDock(statusStub());
    await screen.findByText('AI 编辑部 30/30');
    expect(screen.queryByText('规划中（未实现）')).toBeNull();
  });
});
