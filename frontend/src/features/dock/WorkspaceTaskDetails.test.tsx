import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { WorkspaceTaskDetails } from './WorkspaceTaskDetails';
import { getAssistantTaskDetails, type AssistantTaskDetails } from '@/services/workspaceAssistantClient';

vi.mock('@/services/workspaceAssistantClient', () => ({ getAssistantTaskDetails: vi.fn() }));
const fixture: AssistantTaskDetails = { goals: ['只改标题'], prohibitions: ['正文不变'],
  acceptance: [{ item_id: 'title', chapter_id: 'chapter-1', chapter_label: '第 1 章 原名', field: 'title', passed: false }],
  revisions: [{ revision: 3, content: '第四章先别动', created_at: '2026-10-08' }], next_revision_cursor: 3 };
const response = (details: AssistantTaskDetails) => ({ details }) as Awaited<ReturnType<typeof getAssistantTaskDetails>>;

beforeEach(() => vi.resetAllMocks());

function expand() {
  const element = screen.getByText('目标、验收与追加记录').closest('details')!;
  element.open = true;
  fireEvent(element, new Event('toggle'));
}

it('展开时才核对目标，不把任务结束当作验收通过，并能读取更早追加要求', async () => {
  vi.mocked(getAssistantTaskDetails).mockResolvedValueOnce(response(fixture)).mockResolvedValueOnce(response({ ...fixture,
    revisions: [{ revision: 2, content: '先处理前三章', created_at: '2026-10-08' }], next_revision_cursor: null }));
  const navigate = vi.fn(async () => true);
  render(<WorkspaceTaskDetails sessionId="session" taskId="task" revision={3} status="completed" onNavigate={navigate} />);
  expect(getAssistantTaskDetails).not.toHaveBeenCalled();
  expand();
  await screen.findByText(/未满足.*第 1 章 原名/);
  expect(screen.getByText('正文不变')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: '核对章节' }));
  expect(navigate).toHaveBeenCalledWith({ view: 'chapter', chapter_id: 'chapter-1' }, expect.any(Function));
  fireEvent.click(screen.getByRole('button', { name: '加载更早追加要求' }));
  await screen.findByText('第 2 版：先处理前三章');
  expect(getAssistantTaskDetails).toHaveBeenLastCalledWith('session', 'task', 3);
  expect(screen.getByText('第 3 版：第四章先别动')).toBeTruthy();
});

it('切换任务后丢弃较晚到达的旧详情', async () => {
  let finish!: (value: Awaited<ReturnType<typeof getAssistantTaskDetails>>) => void;
  vi.mocked(getAssistantTaskDetails).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }))
    .mockResolvedValue(response({ ...fixture, goals: ['当前任务'], acceptance: [], revisions: [], next_revision_cursor: null }));
  const view = render(<WorkspaceTaskDetails sessionId="session" taskId="old" revision={3} status="completed" />);
  expand();
  await waitFor(() => expect(getAssistantTaskDetails).toHaveBeenCalledOnce());
  view.rerender(<WorkspaceTaskDetails sessionId="session" taskId="new" revision={1} status="completed" />);
  await screen.findByText('当前任务');
  await act(async () => { finish(response(fixture)); });
  expect(screen.queryByText('只改标题')).toBeNull();
});
