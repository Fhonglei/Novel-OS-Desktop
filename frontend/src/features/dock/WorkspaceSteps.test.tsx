import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { WorkspaceSteps, type WorkspaceStep } from './WorkspaceSteps';
import { callSidecar } from '@/services/sidecarClient';

vi.mock('@/services/sidecarClient', () => ({ callSidecar: vi.fn(), downloadFile: vi.fn() }));
const pending: WorkspaceStep = {
  step_id: 'step-1', turn_id: 'turn-1', operation: 'DELETE /api/chapters/{chapter_id}',
  title: '删除第十章', status: 'pending', arguments: { path: { chapter_id: 'chapter-10' } }, result: null,
};

describe('助手执行记录', () => {
  beforeEach(() => vi.resetAllMocks());
  it('主助手结束后仍跟进子任务，状态改变时刷新工作台', async () => {
    const changed = vi.fn();
    const step: WorkspaceStep = { ...pending, status: 'succeeded',
      arguments: { delegation: { agent_id: 'plot_planner', task_key: 'plan', instruction: '规划', chapter_id: 'chapter-10' } },
      job: { job_id: 'job-1', status: 'running', current_node: 'plan_chapter', progress_note: '正在规划', tokens_used: 15, cost_used: 0, error_detail: null } };
    vi.mocked(callSidecar).mockResolvedValueOnce([step]).mockResolvedValue([{ ...step, job: { ...step.job, status: 'completed' } }]);
    render(<WorkspaceSteps sessionId="session-job" running={false} onChanged={changed} />);
    await screen.findByText('子任务执行中');
    await waitFor(() => expect(screen.getByText('子任务已完成')).toBeTruthy(), { timeout: 2500 });
    expect(changed).toHaveBeenCalledWith({ workspace_changed: true });
  });
  it('停止按钮只取消对应子任务，计划展示当前进度', async () => {
    const task: WorkspaceStep = { ...pending, status: 'succeeded',
      job: { job_id: 'job-1', status: 'paused', current_node: null, progress_note: null, tokens_used: 0, cost_used: 0, error_detail: null } };
    vi.mocked(callSidecar).mockResolvedValueOnce([task, { ...pending, step_id: 'plan', operation: 'PLAN workspace', status: 'succeeded',
      arguments: { steps: [{ title: '规划本章', status: 'in_progress' }] } }]).mockResolvedValueOnce({});
    render(<WorkspaceSteps sessionId="session-job" running={false} onChanged={vi.fn()} />);
    await screen.findByText('进行中 · 规划本章');
    fireEvent.click(await screen.findByRole('button', { name: '停止此子任务' }));
    await waitFor(() => expect(callSidecar).toHaveBeenCalledWith('/api/jobs/job-1/cancel', {
      method: 'POST', body: JSON.stringify({ reason: '作者在助手面板停止此子任务' }),
    }));
    await screen.findByText('子任务已取消');
  });
  it('刷新页面后继续跟进服务器待确认步骤并应用结果', async () => {
    const changed = vi.fn();
    vi.mocked(callSidecar).mockResolvedValueOnce([pending]).mockResolvedValue([
      { ...pending, status: 'succeeded', result: { data: { chapter_id: 'chapter-10' } } },
    ]);
    render(<WorkspaceSteps sessionId="session-reload" running={false} onChanged={changed} />);
    await screen.findByText('等待确认');
    await waitFor(() => expect(changed).toHaveBeenCalledWith({ chapter_id: 'chapter-10' }), { timeout: 2500 });
  });
  it('中断后可准备继续指令，不自动提交业务操作', async () => {
    const resume = vi.fn();
    vi.mocked(callSidecar).mockResolvedValue([{ ...pending, status: 'interrupted' }]);
    render(<WorkspaceSteps sessionId="session-resume" running={false} onChanged={vi.fn()} onResume={resume} />);
    fireEvent.click(await screen.findByRole('button', { name: '准备继续任务' }));
    expect(resume).toHaveBeenCalledOnce();
    expect(callSidecar).toHaveBeenCalledTimes(1);
  });
  it('展示具体操作并提交绑定当前会话的批准', async () => {
    vi.mocked(callSidecar).mockResolvedValueOnce([pending]).mockResolvedValueOnce({ status: 'approved' });
    render(<WorkspaceSteps sessionId="session-1" running onChanged={vi.fn()} />);
    fireEvent.click(await screen.findByRole('button', { name: '确认并继续' }));
    await waitFor(() => expect(callSidecar).toHaveBeenCalledWith('/api/chat/sessions/session-1/steps/step-1/decision', {
      method: 'POST', body: JSON.stringify({ approved: true }),
    }));
    expect(await screen.findByText('已确认')).toBeTruthy();
  });
  it('拒绝后移除批准按钮', async () => {
    vi.mocked(callSidecar).mockResolvedValueOnce([pending]).mockResolvedValueOnce({ status: 'rejected' });
    render(<WorkspaceSteps sessionId="session-1" running={false} onChanged={vi.fn()} />);
    fireEvent.click(await screen.findByRole('button', { name: '拒绝此操作' }));
    expect(await screen.findByText('已拒绝')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '确认并继续' })).toBeNull();
  });
  it('运行中新完成的操作刷新工作台，读取旧记录不会重放导航', async () => {
    const result = { navigation: { view: 'settings' } };
    vi.mocked(callSidecar).mockResolvedValue([{ ...pending, status: 'succeeded', result: { data: result } }]);
    const changed = vi.fn();
    const first = render(<WorkspaceSteps sessionId="session-1" running={false} onChanged={changed} />);
    await screen.findByText('已完成');
    expect(changed).not.toHaveBeenCalled();
    first.unmount();
    render(<WorkspaceSteps sessionId="session-1" running onChanged={changed} />);
    await waitFor(() => expect(changed).toHaveBeenCalledWith(result));
  });
  it('任务先于首次轮询结束时，终态补拉仍刷新并导航', async () => {
    const changed = vi.fn();
    vi.mocked(callSidecar).mockImplementationOnce(() => new Promise(() => {}));
    const view = render(<WorkspaceSteps sessionId="session-fast" running onChanged={changed} />);
    const data = { navigation: { view: 'chapter', chapter_id: 'new-chapter' } };
    vi.mocked(callSidecar).mockResolvedValue([{ ...pending, status: 'succeeded', result: { data } }]);
    view.rerender(<WorkspaceSteps sessionId="session-fast" running={false} onChanged={changed} />);
    await waitFor(() => expect(changed).toHaveBeenCalledWith(data));
  });
});
