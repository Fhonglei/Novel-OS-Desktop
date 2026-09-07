/**
 * 左栏底部那条红线标记。
 *
 * ## 「没选章节」与「取不到」是两件事
 *
 * 上下文包是**按章**拉的，所以没选章节时 `context` 必然是 null——这是正常
 * 状态，不是故障。原先这一行以 `context === null` 作唯一判据，于是没选章节时
 * 显示「红线条数未取到」：读起来像接口挂了，而实际上什么都没坏，
 * 用户只是还没点一章。
 *
 * 红线是会拦住生成的硬约束（UNTRIMMABLE 第 1 项），所以「它到底生不生效」
 * 这句话不能含糊——把正常态说成故障态，会让用户去查一个不存在的问题。
 */

import { render, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ChapterContextProvider } from '@/features/chapter/ChapterContextProvider';
import { LeftRail } from '@/layouts/LeftRail';
import { chapterContextStub } from '@/test/chapterContextFixture';
import { novelTreeStub } from '@/test/novelTreeFixture';

const fetchChapterContext = vi.fn();
vi.mock('@/services/chapterContextClient', () => ({
  fetchChapterContext: (...args: unknown[]) => fetchChapterContext(...args),
}));

/* 回收站收起时不挂载，所以这个桩只是兜底，不该被调到。 */
vi.mock('@/services/recycleBinClient', () => ({
  fetchRecycleBin: vi.fn(async () => ({ project_id: 'proj-1', items: [], message: '' })),
  restoreChapter: vi.fn(),
}));

beforeEach(() => {
  vi.clearAllMocks();
  fetchChapterContext.mockResolvedValue(chapterContextStub());
});

function renderRail(chapterId: string) {
  return render(<ChapterContextProvider chapterId={chapterId} onChapterIdChange={vi.fn()}>
    <LeftRail
      projectId="proj-1"
      novelTree={novelTreeStub()}
      onOpenBible={vi.fn()}
      onOpenRedlines={vi.fn()}
      createVolumeRequested={false}
      onCreateVolumeHandled={vi.fn()}
    />
  </ChapterContextProvider>);
}

/** 底部那条红线标记的文字。 */
function redlineText(): string {
  const mark = document.querySelector('.redline-mark');
  expect(mark).not.toBeNull();
  return mark?.textContent ?? '';
}

describe('红线标记要区分「没选章节」与「取不到」', () => {
  it('没选章节时不说「未取到」——那是在报一个不存在的故障', async () => {
    renderRail('');

    /*
     * 没选章节时上下文包压根不会发请求（load 里对空 id 直接返回），
     * 所以这里不等任何异步，直接断言即可。
     */
    expect(fetchChapterContext).not.toHaveBeenCalled();
    expect(redlineText()).not.toContain('未取到');
  });

  it('选中章节后显示生效的红线条数', async () => {
    fetchChapterContext.mockResolvedValue(chapterContextStub({ redline_count: 3 }));
    renderRail('chapter-1');

    await waitFor(() => expect(redlineText()).toContain('3 条红线生效中'));
  });

  it('真的取不到时仍然要说「未取到」，不能被上一档吞掉', async () => {
    /*
     * 这一条是上一条的反向锁：如果修复的做法是「context 为 null 就一律
     * 不说未取到」，那么真实的读取失败会变成静默——用户以为红线在生效，
     * 而实际上这一章的红线一条都没注入。
     *
     * `ExtractPanel.test.tsx:319` 定过同一类判据：把读取失败显示成正常态
     * 是在陈述一个错误的事实。这里守的是它的镜像。
     */
    fetchChapterContext.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    renderRail('chapter-1');

    await waitFor(() => expect(redlineText()).toContain('未取到'));
  });
});
