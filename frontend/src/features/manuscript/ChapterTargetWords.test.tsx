import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ChapterTargetWords } from '@/features/manuscript/ChapterTargetWords';
import { useChapterContext } from '@/features/chapter/ChapterContextProvider';
import { setChapterTargetWords } from '@/services/chapterTargetWordsClient';
import { chapterContextStub } from '@/test/chapterContextFixture';

vi.mock('@/features/chapter/ChapterContextProvider', () => ({ useChapterContext: vi.fn() }));
vi.mock('@/services/chapterTargetWordsClient', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/chapterTargetWordsClient')>()),
  setChapterTargetWords: vi.fn(),
}));

const refresh = vi.fn();

function withIdentity(identity: { target_words: number | null; default_target_words?: number | null }) {
  vi.mocked(useChapterContext).mockReturnValue({
    context: chapterContextStub({ identity: { ...chapterContextStub().identity, ...identity } }),
    refresh,
  } as unknown as ReturnType<typeof useChapterContext>);
}

beforeEach(() => {
  vi.resetAllMocks();
  refresh.mockResolvedValue(undefined);
  vi.mocked(setChapterTargetWords).mockResolvedValue({
    chapter_id: 'chapter-1', target_words: 1800, default_target_words: 3000,
    effective_target_words: 1800, source: 'chapter', message: '',
  });
});

describe('本章目标字数', () => {
  it('没单独设时注明是作品默认', () => {
    withIdentity({ target_words: null });
    render(<ChapterTargetWords chapterId="chapter-1" readOnly={false} />);
    expect(screen.getByRole('button', { name: '目标 3,000 字（作品默认）' })).toBeTruthy();
  });

  it('设定后保存并刷新上下文，状态线与纸面才会一起变', async () => {
    withIdentity({ target_words: null });
    render(<ChapterTargetWords chapterId="chapter-1" readOnly={false} />);

    fireEvent.click(screen.getByRole('button', { name: /目标 3,000 字/ }));
    fireEvent.change(screen.getByRole('spinbutton', { name: /本章目标/ }), { target: { value: '1800' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => expect(setChapterTargetWords).toHaveBeenCalledWith('chapter-1', 1800));
    await waitFor(() => expect(refresh).toHaveBeenCalled());
  });

  it('超出区间不提交，并说明范围', () => {
    withIdentity({ target_words: null });
    render(<ChapterTargetWords chapterId="chapter-1" readOnly={false} />);

    fireEvent.click(screen.getByRole('button', { name: /目标 3,000 字/ }));
    fireEvent.change(screen.getByRole('spinbutton', { name: /本章目标/ }), { target: { value: '50' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));

    expect(setChapterTargetWords).not.toHaveBeenCalled();
    expect(screen.getByRole('alert').textContent).toContain('200 至 50000');
  });

  it('本章设过时可以回到跟随作品默认', async () => {
    withIdentity({ target_words: 5000 });
    render(<ChapterTargetWords chapterId="chapter-1" readOnly={false} />);

    // 设过的不带「作品默认」字样。
    fireEvent.click(screen.getByRole('button', { name: '目标 5,000 字' }));
    fireEvent.click(screen.getByRole('button', { name: '跟随作品默认' }));

    await waitFor(() => expect(setChapterTargetWords).toHaveBeenCalledWith('chapter-1', null));
  });

  it('预览（只读）时只显示，不能改', () => {
    withIdentity({ target_words: 5000 });
    render(<ChapterTargetWords chapterId="chapter-1" readOnly />);

    expect(screen.getByText('目标 5,000 字')).toBeTruthy();
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('上下文还是别的章时不显示那一章的数字', () => {
    withIdentity({ target_words: 5000 });
    const { container } = render(<ChapterTargetWords chapterId="chapter-2" readOnly={false} />);
    expect(container.textContent).toBe('');
  });
});
