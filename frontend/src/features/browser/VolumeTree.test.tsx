/**
 * 卷章树的两条组件级断言（自 layouts/LeftSidebar.test.tsx 迁入）。
 *
 * ## 为什么只迁这两条
 *
 * `LeftSidebar` 那份测试里绝大多数卷章树行为在活路径上已有更强的版本：
 * `app/writingChain.test.tsx` 从 App 进，用真实 state 与真实 hook 串起
 * 「选项目 → 看树 → 单击预览 → 双击编辑 → 改字 → 保存」，还覆盖了四条失败路径。
 * 重复搬过来只会多一份要同时维护的断言。
 *
 * 只有这两条在活路径上没有等价物：
 *
 * 1. **每章行末的字数与草稿标记**。它是「哪一章还没写」的唯一线索——
 *    没有它，用户要逐章点开才知道。
 * 2. **组件不擅自重排**。排序契约在 `services/novelClient.test.ts` 的
 *    「loadVolumeTree 排序契约」里（卷按 volume_number、章按 chapter_number
 *    升序，不依赖后端返回顺序）。这里锁的是另一半：加载层排好之后，
 *    渲染层不能再排一遍——两处各排一次时，只要规则有一点不同，
 *    屏幕上的顺序就既不是后端的也不是加载层的，而且两边的测试都是绿的。
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { ChapterContextProvider } from '@/features/chapter/ChapterContextProvider';
import { VolumeTree, groupChaptersByRange } from '@/features/browser/VolumeTree';
import { chapterStub, novelTreeStub, volumeStub } from '@/test/novelTreeFixture';

vi.mock('@/services/chapterContextClient', () => ({
  // 树自己不取章节上下文，但它挂在 ChapterContextProvider 下面。
  fetchChapterContext: vi.fn(async () => null),
}));

/** 刻意按「已排好」的顺序传入，用来验证组件不再动它。 */
function twoVolumeTree() {
  return [
    volumeStub({ volume_id: 'v1', volume_number: 1, title: '开篇' }, [
      chapterStub({ chapter_id: 'c1', volume_id: 'v1', chapter_number: 1, title: '起风了', word_count: 3120 }),
      chapterStub({ chapter_id: 'c2', volume_id: 'v1', chapter_number: 2, title: '入城', has_draft: true }),
    ]),
    volumeStub({ volume_id: 'v2', volume_number: 2, title: '风暴' }, [
      chapterStub({ chapter_id: 'c3', volume_id: 'v2', chapter_number: 3, title: '暗流' }),
    ]),
  ];
}

function renderTree() {
  return render(
    <ChapterContextProvider chapterId="" onChapterIdChange={vi.fn()}>
      <VolumeTree
        projectId="proj-1"
        novelTree={novelTreeStub({ tree: twoVolumeTree() })}
        createVolumeRequested={false}
        onCreateVolumeHandled={vi.fn()}
      />
    </ChapterContextProvider>,
  );
}

describe('卷章树的渲染契约', () => {
  it('每章行末给字数，有草稿的额外标出来', () => {
    renderTree();

    // 「哪一章还没写」要能不点开就看出来。
    expect(screen.getByRole('button', { name: /第 1 章 起风了/ }).textContent).toContain('3120');
    expect(screen.getByRole('button', { name: /第 2 章 入城/ }).textContent).toContain('草');
    // 没有草稿的那一章不能也带草稿标记，否则这个标记没有信息量。
    expect(screen.getByRole('button', { name: /第 3 章 暗流/ }).textContent).not.toContain('草');
  });

  it('按传入顺序渲染，排序由加载层负责', () => {
    const { container } = renderTree();
    /*
     * 按 `.chapter-row` 取而不是按 `name: /第 \d+ 章/`：每一章行旁边还有一个
     * 「移进回收站」按钮，它的可访问名里也必须带章号（否则读屏用户不知道要删
     * 哪一章），于是按名字取会把两种按钮交替取出来。
     */
    const rows = [...container.querySelectorAll('.chapter-row')];
    expect(rows.map(node => node.textContent)).toEqual([
      expect.stringContaining('第 1 章 起风了'),
      expect.stringContaining('第 2 章 入城'),
      expect.stringContaining('第 3 章 暗流'),
    ]);
    expect(screen.getByText('第 1 卷 开篇')).toBeTruthy();
    expect(screen.getByText('第 2 卷 风暴')).toBeTruthy();
  });
});

/**
 * 取某一章的行。
 *
 * 不能按 `name: /第 N 章/` 取：每章行旁边的「移进回收站」按钮的可访问名里也带
 * 章号（读屏用户得知道要删哪一章），按名字取会同时命中两个。
 */
function chapterRow(container: HTMLElement, number: number): Element | undefined {
  return [...container.querySelectorAll('.chapter-row')]
    .find(node => (node.textContent ?? '').includes(`第 ${number} 章`));
}

describe('章节区间分组（K-2）', () => {
  /** 建一卷 n 章，章号从 1 连续。 */
  function longVolume(count: number, activeId = '') {
    const chapters = Array.from({ length: count }, (_, index) => chapterStub({
      chapter_id: `c${index + 1}`,
      volume_id: 'v1',
      chapter_number: index + 1,
      title: `第${index + 1}章标题`,
    }));
    return render(
      <ChapterContextProvider chapterId={activeId} onChapterIdChange={vi.fn()}>
        <VolumeTree
          projectId="proj-1"
          novelTree={novelTreeStub({
            tree: [volumeStub({ volume_id: 'v1', volume_number: 1, title: '开篇' }, chapters)],
          })}
          createVolumeRequested={false}
          onCreateVolumeHandled={vi.fn()}
        />
      </ChapterContextProvider>,
    );
  }

  it('超过 10 章时按章号折成区间', () => {
    longVolume(23);
    expect(screen.getByText('第 1-10 章')).toBeTruthy();
    expect(screen.getByText('第 11-20 章')).toBeTruthy();
    expect(screen.getByText('第 21-30 章')).toBeTruthy();
  });

  it('十章以内不分组——那只是多一层要点开的东西', () => {
    const { container } = longVolume(10);
    expect(container.querySelector('.chapter-range')).toBeNull();
    // 章节本身照常显示。
    expect(chapterRow(container, 10)).toBeTruthy();
  });

  it('第 10 与第 11 章落在不同组，第 1 章不单独成组', () => {
    /*
     * 章号从 1 起，所以分组要用 `floor((n - 1) / 10)`。
     * 写成 `floor(n / 10)` 会把第 1 章单独留一组、并把第 10 与第 11 章并在一起
     * ——两个都是差一错，而且看起来「差不多对」。
     */
    const { container } = longVolume(12);
    const ranges = [...container.querySelectorAll('.chapter-range')];
    expect(ranges).toHaveLength(2);
    expect(ranges[0]?.textContent).toContain('第 1-10 章');
    expect(ranges[0]?.textContent).toContain('第 1 章');
    expect(ranges[0]?.textContent).toContain('第 10 章');
    expect(ranges[1]?.textContent).toContain('第 11 章');
    expect(ranges[1]?.textContent).not.toContain('第 10 章');
  });

  it('组名按章号算，不按位置——删过章之后组名仍然是真的', () => {
    /*
     * 按位置分组（每 10 个条目一组）的话，删掉第 3 章之后「第 1-10 章」这一组
     * 里装的会是第 1、2、4…11 章。组名一旦撒谎，它作为导航就没用了。
     */
    const chapters = [1, 2, 15, 16, 25].map(number => chapterStub({
      chapter_id: `c${number}`,
      volume_id: 'v1',
      chapter_number: number,
      title: `第${number}章`,
    }));
    const { container } = render(
      <ChapterContextProvider chapterId="" onChapterIdChange={vi.fn()}>
        <VolumeTree
          projectId="proj-1"
          novelTree={novelTreeStub({
            tree: [volumeStub({ volume_id: 'v1', volume_number: 1, title: '开篇' }, chapters)],
          })}
          createVolumeRequested={false}
          onCreateVolumeHandled={vi.fn()}
        />
      </ChapterContextProvider>,
    );
    const ranges = [...container.querySelectorAll('.chapter-range')];
    expect(ranges).toHaveLength(3);
    // 每组条数不满 10 是允许的，组名对得上章号更重要。
    expect(ranges[0]?.textContent).toContain('第 1-10 章');
    expect(ranges[1]?.textContent).toContain('第 11-20 章');
    expect(ranges[2]?.textContent).toContain('第 21-30 章');
  });

  it('每组给条数', () => {
    const { container } = longVolume(23);
    const last = [...container.querySelectorAll('.chapter-range-count')].pop();
    // 第 21-30 章这一组只有 3 章。
    expect(last?.textContent).toBe('3');
  });

  it('折起一个区间后它的章节不再显示，其余区间不受影响', async () => {
    const user = userEvent.setup();
    const { container } = longVolume(23);
    await user.click(screen.getByRole('button', { name: '折叠第 1 到 10 章' }));

    expect(chapterRow(container, 1)).toBeUndefined();
    // 别的区间照常。
    expect(chapterRow(container, 11)).toBeTruthy();
    // 组标题留着，否则用户找不到怎么展开回来。
    expect(screen.getByText('第 1-10 章')).toBeTruthy();
  });

  it('当前章所在的区间折不起来', async () => {
    /*
     * 折了会让「我正在写的那一章」从树里消失，而左栏的主要用途就是知道自己
     * 在哪。用户仍然可以折别的区间。
     */
    const user = userEvent.setup();
    const { container } = longVolume(23, 'c5');
    await user.click(screen.getByRole('button', { name: '折叠第 1 到 10 章' }));
    expect(chapterRow(container, 5)).toBeTruthy();
  });

  it('默认全部展开', () => {
    // 一上来就折起来会让用户找不到刚写的那一章。
    const { container } = longVolume(23);
    expect(chapterRow(container, 1)).toBeTruthy();
    expect(chapterRow(container, 23)).toBeTruthy();
  });
});

describe('分组函数本身', () => {
  it('章号从 1 起，每 10 章一组', () => {
    const grouped = groupChaptersByRange(
      [1, 10, 11, 20, 21].map(chapter_number => ({ chapter_number })),
    );
    expect(grouped.map(range => [range.start, range.end])).toEqual([
      [1, 10], [11, 20], [21, 30],
    ]);
    expect(grouped[0]?.items.map(item => item.chapter_number)).toEqual([1, 10]);
  });

  it('空列表给空数组，不给一个空组', () => {
    expect(groupChaptersByRange([])).toEqual([]);
  });

  it('章号有断档时中间的空组不出现', () => {
    // 第 11-20 章一章都没有，就不该有那个标题。
    const grouped = groupChaptersByRange([{ chapter_number: 1 }, { chapter_number: 25 }]);
    expect(grouped.map(range => range.start)).toEqual([1, 21]);
  });

  it('乱序传入也按区间升序返回', () => {
    const grouped = groupChaptersByRange([{ chapter_number: 25 }, { chapter_number: 3 }]);
    expect(grouped.map(range => range.start)).toEqual([1, 21]);
  });
});

describe('导入旧稿入口', () => {
  function renderWith(tree: ReturnType<typeof twoVolumeTree>, onImportManuscript?: () => void) {
    return render(
      <ChapterContextProvider chapterId="" onChapterIdChange={vi.fn()}>
        <VolumeTree
          projectId="proj-1"
          novelTree={novelTreeStub({ tree })}
          createVolumeRequested={false}
          onCreateVolumeHandled={vi.fn()}
          {...(onImportManuscript === undefined ? {} : { onImportManuscript })}
        />
      </ChapterContextProvider>,
    );
  }

  it('标题栏有导入按钮', async () => {
    const onImport = vi.fn();
    renderWith(twoVolumeTree(), onImport);
    await userEvent.click(screen.getByRole('button', { name: '导入旧稿' }));
    expect(onImport).toHaveBeenCalledTimes(1);
  });

  it('空树的空态里也给导入入口：新项目最常见的起点之一', () => {
    renderWith([], vi.fn());
    expect(screen.getAllByRole('button', { name: '导入旧稿' })).toHaveLength(2);
  });

  it('不传回调就不显示入口', () => {
    renderWith(twoVolumeTree());
    expect(screen.queryByRole('button', { name: '导入旧稿' })).toBeNull();
  });
});
