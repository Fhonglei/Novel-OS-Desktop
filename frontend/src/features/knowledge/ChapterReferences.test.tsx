import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, expect, it, vi } from 'vitest';
import { ChapterReferences } from './ChapterReferences';
import { listChapterReferences, removeChapterReference } from '@/services/chapterReferencesClient';

vi.mock('@/services/chapterReferencesClient', () => ({ listChapterReferences: vi.fn(), removeChapterReference: vi.fn() }));
beforeEach(() => { vi.resetAllMocks(); vi.mocked(removeChapterReference).mockResolvedValue({}); });

it('显示失效参考并可移除，刷新真实列表', async () => {
  vi.mocked(listChapterReferences).mockResolvedValueOnce([{
    reference_id: 'r1', document_id: 'd1', title: '救援资料', excerpt: '救援', state: 'stale', source_hash: 'hash',
  }]).mockResolvedValue([]);
  const user = userEvent.setup();
  render(<ChapterReferences projectId="p1" chapterId="c1" refresh={0} onOpenDocument={vi.fn()} />);
  await user.click(await screen.findByText('本章参考 · 1'));
  expect(screen.getByText(/原文已变化或删除/)).toBeTruthy();
  await user.click(screen.getByRole('button', { name: '移除' }));
  expect(removeChapterReference).toHaveBeenCalledWith('p1', 'c1', 'r1');
  await waitFor(() => expect(screen.getByText('本章参考 · 0')).toBeTruthy());
});

it('读取失败可重试', async () => {
  vi.mocked(listChapterReferences).mockRejectedValueOnce(new Error('读取失败')).mockResolvedValue([]);
  const user = userEvent.setup();
  render(<ChapterReferences projectId="p1" chapterId="c1" refresh={0} onOpenDocument={vi.fn()} />);
  await user.click(screen.getByText('本章参考 · 0'));
  expect((await screen.findByRole('alert')).textContent).toContain('读取失败');
  await user.click(screen.getByRole('button', { name: '重试' }));
  await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
});
