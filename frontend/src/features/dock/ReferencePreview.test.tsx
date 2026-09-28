import { render, screen } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { ReferencePreview } from './ReferencePreview';
import { getChapter } from '@/services/chapterClient';
import type { ChapterResponse } from '@/services/chapterClient';
import type { ChapterContextResponse } from '@/features/chapter/chapterContextTypes';
vi.mock('@/services/chapterClient', () => ({ getChapter: vi.fn() }));
const context = { identity: { project_id: 'p1', chapter_id: 'c1' }, entities: [], outlines: [], foreshadows: [] } as unknown as ChapterContextResponse;
beforeEach(() => vi.mocked(getChapter).mockReset());
it('查看引用显示保存的正文，不触发写操作', async () => {
  vi.mocked(getChapter).mockResolvedValue({ project_id: 'p1', chapter_id: 'c1', draft_content: '待确认草稿内容', content: '旧正文' } as ChapterResponse);
  render(<ReferencePreview tag="chapter_id:c1" label="本章" context={context} onClose={() => {}} />);
  expect(await screen.findByText(/待确认草稿内容/)).toBeTruthy(); expect(getChapter).toHaveBeenCalledWith('c1');
});
it('跨作品引用不会泄露正文，给出重试入口', async () => {
  vi.mocked(getChapter).mockResolvedValue({ project_id: 'p2', chapter_id: 'c1', content: '其他作品的内容' } as ChapterResponse);
  render(<ReferencePreview tag="chapter_id:c1" label="本章" context={context} onClose={() => {}} />);
  expect((await screen.findByRole('alert')).textContent).toContain('不属于当前作品');
  expect(screen.queryByText('其他作品的内容')).toBeNull(); expect(screen.getByRole('button', { name: '重试' })).toBeTruthy();
});
it('选区失效明确提示，不把空字符串当作引用原文', async () => {
  render(<ReferencePreview tag="selection" label="选区" context={context} onClose={() => {}} />);
  expect((await screen.findByRole('alert')).textContent).toContain('当前选区已不可用'); expect(getChapter).not.toHaveBeenCalled();
});
