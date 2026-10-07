import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, expect, it, vi } from 'vitest';
import { CurrentCollaboration } from './CurrentCollaboration';
import { fetchCollaborations, type CollaborationItem, type CollaborationResponse } from '@/services/agentCenterClient';
import { cancelJob, fetchJobNodeEvents } from '@/services/inspectorClient';
import { getWorkflowState } from '@/services/wizardClient';
import { callSidecar } from '@/services/sidecarClient';
import type { JobView } from '@/types/inspector';

let poll: () => void;
vi.mock('@/hooks/useVisiblePolling', () => ({ useVisiblePolling: (fn: () => void) => { poll = fn; } }));
vi.mock('@/services/agentCenterClient', () => ({ fetchCollaborations: vi.fn() }));
vi.mock('@/services/inspectorClient', () => ({ fetchJobNodeEvents: vi.fn(), cancelJob: vi.fn(), pauseJob: vi.fn(), resumeJob: vi.fn() }));
vi.mock('@/services/wizardClient', () => ({ getWorkflowState: vi.fn() }));
vi.mock('@/services/sidecarClient', () => ({ callSidecar: vi.fn() }));
function item(id: string, status = 'running', delegated = true): CollaborationItem {
  return { kind: 'job', id, status, chapter_id: 'chapter-a', chapter_title: '第一章', chapter_number: 1,
    created_at: '2026-01-01', updated_at: '2026-01-01', audit_count: 0, actions: status === 'running' ? ['cancel'] : [],
    job: { job_id: id, job_type: 'chapter_generate', status, chapter_id: 'chapter-a', current_node: 'write_prose' } as JobView,
    delegation: delegated ? { session_id: 'session-a', session_title: '写作会话', turn_id: 'turn-a', step_id: id, agent_id: 'plot_planner', instruction: `要求 ${id}`, blueprint_job_id: null } : null,
  };
}
function response(items: CollaborationItem[]): CollaborationResponse { return { items, plans: {}, history_total: 0, limit: 30, offset: 0 }; }
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(fetchCollaborations).mockResolvedValue(response([item('job-a')]));
  vi.mocked(fetchJobNodeEvents).mockResolvedValue({ job_id: 'job-a', job_type: 'chapter_generate', job_status: 'running', current_node: null, entries: [], total_count: 0, truncated: false, message: '模型调用记录缺失' });
  vi.mocked(cancelJob).mockResolvedValue({});
  vi.mocked(getWorkflowState).mockResolvedValue({ job_id: 'job-a', blueprint: null, prose_draft: null, completed_nodes: [], instruction: '任务要求' } as never);
  vi.mocked(callSidecar).mockResolvedValue({ findings: [] });
});
it('只委派规划只画一个任务，没有虚构写手和审稿队列', async () => {
  const { container } = render(<CurrentCollaboration projectId="p1" />);
  await screen.findByText('要求 job-a', { selector: '.collaboration-card p' });
  expect(container.querySelectorAll('.collaboration-card')).toHaveLength(1);
  expect(screen.queryByText('正文写手')).toBeNull();
  expect(screen.queryByText('综合审稿')).toBeNull();
});
it('停止精确选中的委派，不取消同会话另一个任务', async () => {
  vi.mocked(fetchCollaborations).mockResolvedValue(response([item('job-a'), item('job-b')]));
  render(<CurrentCollaboration projectId="p1" />);
  const buttons = await screen.findAllByRole('button', { name: '查看任务详情' });
  await userEvent.click(buttons[1]!);
  await userEvent.click(screen.getByRole('button', { name: '停止任务' }));
  expect(cancelJob).toHaveBeenCalledExactlyOnceWith('job-b');
});
it('手动任务不伪造主助手关系，旧摘要可按任务读取且不猜历史模型', async () => {
  const old = item('old-summary', 'completed', false);
  old.job = { ...old.job!, job_type: 'chapter_summarize' };
  vi.mocked(fetchCollaborations).mockResolvedValue(response([old]));
  vi.mocked(callSidecar).mockResolvedValue({ summary: { summary: '已保存的历史摘要', key_points: ['要点'] } });
  render(<CurrentCollaboration projectId="p1" />);
  await screen.findByText('此任务没有主助手委派记录，按实际任务展示。');
  await userEvent.click(screen.getByRole('button', { name: '读取本任务成果' }));
  expect(await screen.findByText('已保存的历史摘要')).toBeTruthy();
  expect(callSidecar).toHaveBeenCalledWith('/api/jobs/old-summary/summary');
  expect(getWorkflowState).toHaveBeenCalledWith('old-summary');
  expect(screen.getByText(/模型未知/)).toBeTruthy();
});
it('待作者处理入口携带精确任务和章节', async () => {
  vi.mocked(fetchCollaborations).mockResolvedValue(response([item('review-a', 'awaiting_user')]));
  const open = vi.fn(); render(<CurrentCollaboration projectId="p1" onOpenJob={open} />);
  await userEvent.click(await screen.findByRole('button', { name: '打开本任务工作流' }));
  expect(open).toHaveBeenCalledWith('review-a', 'chapter-a');
});
it('选择历史任务后仍发现新任务，且保留已有选择', async () => {
  const old = item('old', 'completed');
  vi.mocked(fetchCollaborations).mockResolvedValue(response([old]));
  render(<CurrentCollaboration projectId="p1" />);
  await screen.findByText('要求 old', { selector: '.collaboration-card p' });
  vi.mocked(fetchCollaborations).mockResolvedValue(response([item('new'), old]));
  await act(async () => { poll(); });
  const detail = screen.getByLabelText('任务详情');
  expect(within(detail).getByText('要求 old')).toBeTruthy();
  expect(screen.getByText('要求 new', { selector: '.collaboration-card p' })).toBeTruthy();
});
it('关闭旧作品后迟到响应不能覆盖新作品', async () => {
  let resolve!: (data: CollaborationResponse) => void;
  vi.mocked(fetchCollaborations).mockReturnValueOnce(new Promise(r => { resolve = r; }));
  const { rerender } = render(<CurrentCollaboration key="p1" projectId="p1" />);
  vi.mocked(fetchCollaborations).mockResolvedValue(response([item('new-project')]));
  rerender(<CurrentCollaboration key="p2" projectId="p2" />);
  await screen.findByText('要求 new-project', { selector: '.collaboration-card p' });
  await act(async () => { resolve(response([item('old-project')])); });
  expect(screen.queryByText('要求 old-project')).toBeNull();
});
it('时间线保留失败与重试历史，实际模型来自记录', async () => {
  vi.mocked(fetchJobNodeEvents).mockResolvedValue({ entries: [
    { run_id: 'r1', agent_id: 'prose_writer', agent_name: '正文写手', model_name: 'historical-model', succeeded: false, status_label: '调用失败', error_type: 'timeout', retry_count: 0, input_tokens: 1, output_tokens: 0, node_name: null, latency_ms: 10 },
    { run_id: 'r2', agent_id: 'prose_writer', agent_name: '正文写手', model_name: 'historical-model', succeeded: true, retry_count: 1, input_tokens: 2, output_tokens: 3, node_name: null, latency_ms: 20 },
  ], total_count: 2, truncated: false } as never);
  render(<CurrentCollaboration projectId="p1" />);
  expect(await screen.findByText('调用失败：timeout')).toBeTruthy();
  expect(await screen.findByText(/重试 1 次/)).toBeTruthy();
  expect(screen.getByText('historical-model')).toBeTruthy();
});
it('空态不展示角色等待队列', async () => {
  vi.mocked(fetchCollaborations).mockResolvedValue(response([]));
  render(<CurrentCollaboration projectId="p1" />);
  await waitFor(() => expect(fetchCollaborations).toHaveBeenCalled());
  expect(screen.getByText('当前没有可展示的协作')).toBeTruthy();
  expect(screen.queryByLabelText('任务详情')).toBeNull();
});

it('记忆后处理读取自己的审计，没有普通 Job 控制', async () => {
  const memory = { ...item('memory-a', 'completed'), kind: 'postcommit', job: null, actions: [], audit_count: null } as CollaborationItem;
  vi.mocked(fetchCollaborations).mockResolvedValue(response([memory]));
  render(<CurrentCollaboration projectId="p1" />);
  await userEvent.click(await screen.findByRole('button', { name: '读取本任务成果' }));
  expect(callSidecar).toHaveBeenCalledWith('/api/postcommit-tasks/audits?task_id=memory-a');
  expect(fetchJobNodeEvents).not.toHaveBeenCalled();
  expect(screen.queryByRole('button', { name: '停止任务' })).toBeNull();
  expect(screen.getByText(/提取完成不等于正式记忆已更新/)).toBeTruthy();
});
it('请求失败保留快照并提示，不把旧任务说成消失', async () => {
  render(<CurrentCollaboration projectId="p1" />);
  await screen.findByText('要求 job-a', { selector: '.collaboration-card p' });
  vi.mocked(fetchCollaborations).mockRejectedValue(new Error('读取失败'));
  await act(async () => { poll(); });
  expect(screen.getByRole('alert').textContent).toContain('保留上次读取的记录');
  expect(screen.getByText('要求 job-a', { selector: '.collaboration-card p' })).toBeTruthy();
});
it('抽屉 Escape 返回原任务按钮', async () => {
  render(<CurrentCollaboration projectId="p1" />);
  const button = await screen.findByRole('button', { name: '查看任务详情' });
  await userEvent.click(button);
  expect(document.activeElement).toBe(screen.getByLabelText('任务详情'));
  await userEvent.keyboard('{Escape}');
  expect(document.activeElement).toBe(button);
});
