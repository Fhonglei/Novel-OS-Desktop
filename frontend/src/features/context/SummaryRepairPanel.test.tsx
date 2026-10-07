import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, expect, it, vi } from 'vitest';

import { SummaryRepairPanel } from './SummaryRepairPanel';
import { fetchSummaryHealth, rebuildSummary } from '@/services/summaryRepairClient';

vi.mock('@/services/summaryRepairClient', () => ({ fetchSummaryHealth: vi.fn(), rebuildSummary: vi.fn() }));
const health = vi.mocked(fetchSummaryHealth);
const rebuild = vi.mocked(rebuildSummary);
const items = [{ chapter_id: 'old', chapter_number: 1, title: '渡口', reason: 'unverified_summary' as const }];

beforeEach(() => { vi.resetAllMocks(); health.mockResolvedValue({ items, next_offset: null }); });

it('查看上下文不自动调用核验或生成，显式检查后才提供逐章操作', async () => {
  render(<SummaryRepairPanel projectId="p" chapterId="current" />);
  expect(health).not.toHaveBeenCalled();
  expect(rebuild).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole('button', { name: '检查前情摘要' }));
  expect(health).toHaveBeenCalledWith('p', 'current', 0);
  expect(await screen.findByText('尚未核验原文')).not.toBeNull();
  expect(screen.getByText(/可能产生费用/)).not.toBeNull();
  expect(rebuild).not.toHaveBeenCalled();
});

it('只重建作者选中的一章，成功后保留历史报告并移除重复生成按钮', async () => {
  rebuild.mockResolvedValue({ chapter_id: 'old', task_id: 't', status: 'completed', idempotent: false, message: '下一次生成会使用新摘要。' });
  render(<SummaryRepairPanel projectId="p" chapterId="current" />);
  await userEvent.click(screen.getByRole('button', { name: '检查前情摘要' }));
  await userEvent.click(await screen.findByRole('button', { name: '重新生成第 1 章摘要' }));
  expect(rebuild).toHaveBeenCalledExactlyOnceWith('old');
  expect(await screen.findByText('原文证据有效')).not.toBeNull();
  expect(screen.queryByRole('button', { name: '重新生成第 1 章摘要' })).toBeNull();
  expect(screen.getByRole('status').textContent).toContain('下一次生成');
});

it('生成失败不把摘要标为有效，允许作者明确重试', async () => {
  rebuild.mockResolvedValue({ chapter_id: 'old', task_id: 't', status: 'failed', idempotent: false, message: '引文未在原文找到。' });
  render(<SummaryRepairPanel projectId="p" chapterId="current" />);
  await userEvent.click(screen.getByRole('button', { name: '检查前情摘要' }));
  await userEvent.click(await screen.findByRole('button', { name: '重新生成第 1 章摘要' }));
  expect((await screen.findByRole('alert')).textContent).toContain('引文未在原文找到');
  expect(screen.getByText('尚未核验原文')).not.toBeNull();
  expect((screen.getByRole('button', { name: '重新生成第 1 章摘要' }) as HTMLButtonElement).disabled).toBe(false);
});

it('生成期间阻止重复点击以及分页扩大调用', async () => {
  let finish!: (value: Awaited<ReturnType<typeof rebuildSummary>>) => void;
  rebuild.mockReturnValue(new Promise(resolve => { finish = resolve; }));
  health.mockResolvedValue({ items, next_offset: 10 });
  render(<SummaryRepairPanel projectId="p" chapterId="current" />);
  await userEvent.click(screen.getByRole('button', { name: '检查前情摘要' }));
  const button = await screen.findByRole('button', { name: '重新生成第 1 章摘要' });
  await userEvent.dblClick(button);
  expect(rebuild).toHaveBeenCalledTimes(1);
  expect((button as HTMLButtonElement).disabled).toBe(true);
  expect((screen.getByRole('button', { name: '查看后面的章节' }) as HTMLButtonElement).disabled).toBe(true);
  finish({ chapter_id: 'old', task_id: 't', status: 'completed', idempotent: false, message: '完成。' });
  await waitFor(() => expect(screen.getByText('原文证据有效')).not.toBeNull());
});

it('后续分页仅检查状态，不自动重建', async () => {
  health.mockResolvedValueOnce({ items, next_offset: 10 }).mockResolvedValueOnce({ items: [], next_offset: null });
  render(<SummaryRepairPanel projectId="p" chapterId="current" />);
  await userEvent.click(screen.getByRole('button', { name: '检查前情摘要' }));
  await userEvent.click(await screen.findByRole('button', { name: '查看后面的章节' }));
  expect(health).toHaveBeenLastCalledWith('p', 'current', 10);
  expect(rebuild).not.toHaveBeenCalled();
});
