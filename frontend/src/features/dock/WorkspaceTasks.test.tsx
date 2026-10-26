import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, expect, it, vi } from 'vitest';
import { WorkspaceTasks } from './WorkspaceTasks';
import { controlAssistantTask, listAssistantTaskHistory, reviseAssistantTask, type AssistantTask } from '@/services/workspaceAssistantClient';

vi.mock('@/services/workspaceAssistantClient', () => ({ listAssistantTaskHistory: vi.fn(), getAssistantTask: vi.fn(), controlAssistantTask: vi.fn(), reviseAssistantTask: vi.fn() }));
const task: AssistantTask = { task_id: 'persisted-task', session_id: 's1', revision: 1, status: 'paused', message: '进程重启，请核对后继续原任务',
  original_request: '整理前三章', final_message_id: null, usage: { calls: 4 }, budget: { max_calls: 30 } };
beforeEach(() => { vi.clearAllMocks(); vi.mocked(listAssistantTaskHistory).mockResolvedValue({ items: [task], next_cursor: null }); });

it('刷新后读取原任务且不自动调用继续接口', async () => {
  render(<WorkspaceTasks sessionId="s1" refreshKey={0} onChange={() => {}} />);
  expect(await screen.findByText('整理前三章')).toBeTruthy();
  expect(controlAssistantTask).not.toHaveBeenCalled();
  vi.mocked(controlAssistantTask).mockResolvedValue({ ...task, status: 'running' });
  await userEvent.click(screen.getByRole('button', { name: '继续原任务' }));
  expect(controlAssistantTask).toHaveBeenCalledWith('s1', 'persisted-task', 'resume');
});

it('追加要求保留原任务标识', async () => {
  vi.mocked(reviseAssistantTask).mockResolvedValue({ ...task, revision: 2 });
  render(<WorkspaceTasks sessionId="s1" refreshKey={0} onChange={() => {}} />);
  await screen.findByText('整理前三章');
  await userEvent.click(screen.getByText('追加要求'));
  await userEvent.type(screen.getByRole('textbox', { name: '追加任务要求' }), '第三章先别动');
  await userEvent.click(screen.getByRole('button', { name: '保存追加要求' }));
  await waitFor(() => expect(reviseAssistantTask).toHaveBeenCalledWith('s1', 'persisted-task', '第三章先别动', expect.any(String)));
});

it('停止原任务及所属子任务，并显示实际取消结果', async () => {
  vi.mocked(controlAssistantTask).mockResolvedValue({ ...task, status: 'cancelled', children: [
    { job_id: 'child-one', status: 'cancelled', chapter_id: 'chapter-one', progress_note: '已请求停止' },
  ] });
  render(<WorkspaceTasks sessionId="s1" refreshKey={0} onChange={() => {}} />);
  await userEvent.click(await screen.findByRole('button', { name: '停止任务及子任务' }));
  expect(controlAssistantTask).toHaveBeenCalledWith('s1', 'persisted-task', 'cancel');
  expect(await screen.findByText('已停止 · 已请求停止')).toBeTruthy();
});

it('按游标读取更早任务，保留任务选择', async () => {
  vi.mocked(listAssistantTaskHistory).mockResolvedValueOnce({ items: [task], next_cursor: 32 });
  render(<WorkspaceTasks sessionId="s1" refreshKey={0} onChange={() => {}} />);
  const load = await screen.findByRole('button', { name: '加载更早任务' });
  vi.mocked(listAssistantTaskHistory).mockResolvedValue({ items: [{ ...task, task_id: 'old-task', original_request: '旧任务' }], next_cursor: null });
  await userEvent.click(load);
  expect(listAssistantTaskHistory).toHaveBeenCalledWith('s1', 32);
  await userEvent.selectOptions(screen.getByRole('combobox', { name: '选择助手任务' }), 'old-task');
  expect(screen.getByText('旧任务')).toBeTruthy();
});

it('采用明确展示的新配置时携带其指纹继续原任务', async () => {
  vi.mocked(listAssistantTaskHistory).mockResolvedValue({ items: [{ ...task, configuration_change: {
    hash: 'reviewed-fingerprint', previous_model: '旧配置', current_model: '新配置', changes: ['模型'],
  } }], next_cursor: null });
  vi.mocked(controlAssistantTask).mockResolvedValue({ ...task, status: 'running' });
  render(<WorkspaceTasks sessionId="s1" refreshKey={0} onChange={() => {}} />);
  await userEvent.click(await screen.findByRole('button', { name: '采用当前配置继续原任务' }));
  expect(controlAssistantTask).toHaveBeenCalledWith('s1', 'persisted-task', 'resume', 'reviewed-fingerprint');
});
