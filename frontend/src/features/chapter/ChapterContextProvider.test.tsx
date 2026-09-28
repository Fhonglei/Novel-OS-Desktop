/**
 * 章节联动状态测试。
 *
 * ## 为什么单独测这一层
 *
 * 「点一章，相关内容都出现」的难点不在让内容出现，而在切章时**什么被保留**、
 * **什么被拦住**、**哪个请求的结果算数**。这三件事都是时序问题，
 * 在组件测试里被渲染细节盖住，只有直接驱动 Provider 才看得清。
 *
 * 阶段 D 落地时这一层没有前端测试，本轮补上。
 *
 * ## 一个契约说明
 *
 * 本轮任务书把第三条写成「preview() 不改变 displayChapterId」。按生产代码
 * （`ChapterContextProvider.tsx:115`）不是这样：`displayChapterId` 是
 * `previewChapterId || chapterId`，预览**就是**要把纸换成被预览的那一章，
 * 否则单击一章什么也不会发生。预览不动的是 `activeChapterId`——
 * 正在编辑的那一章。所以这里按代码的真实契约断言：
 * 预览换纸、不换编辑对象、不回调 onChapterIdChange、不触发 flush。
 */

import { act, render } from '@testing-library/react';
import { useState } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  ChapterContextProvider,
  useChapterContext,
  type ChapterContextValue,
} from '@/features/chapter/ChapterContextProvider';
import { chapterContextStub } from '@/test/chapterContextFixture';

const fetchChapterContext = vi.fn();
vi.mock('@/services/chapterContextClient', () => ({
  fetchChapterContext: (...args: unknown[]) => fetchChapterContext(...args),
}));

/** 每次调用收到的 signal，用于验证切章时旧请求真的被取消。 */
let signals: (AbortSignal | undefined)[] = [];

beforeEach(() => {
  localStorage.removeItem('novel-os:chapter-cursors:v1');
  signals = [];
  fetchChapterContext.mockReset();
  fetchChapterContext.mockImplementation(async (id: string, signal?: AbortSignal) => {
    signals.push(signal);
    return chapterContextStub({ identity: { ...chapterContextStub().identity, chapter_id: id } });
  });
});

let captured: ChapterContextValue | null = null;

/** 把 context 值抓出来直接驱动，不必绕过某个具体组件的 DOM。 */
function Probe() {
  captured = useChapterContext();
  return null;
}

function ctx(): ChapterContextValue {
  if (captured === null) throw new Error('Provider 尚未挂载。');
  return captured;
}

/** onChapterIdChange 真的接到一个 state 上，才能测出乐观更新有没有生效。 */
function Harness({ initial = 'c1', projectId }: { initial?: string; projectId?: string }) {
  const [chapterId, setChapterId] = useState(initial);
  const scope = projectId === undefined ? {} : { projectId };
  return <ChapterContextProvider chapterId={chapterId} {...scope} onChapterIdChange={setChapterId}>
    <Probe />
  </ChapterContextProvider>;
}

/** 挂载并等首次 context 落地。 */
async function mount(initial = 'c1') {
  captured = null;
  const rendered = render(<Harness initial={initial} />);
  await act(async () => {});
  return rendered;
}

describe('useChapterContext 的使用约束', () => {
  it('在 Provider 外调用直接抛中文错误，而不是返回一个空对象', () => {
    // 返回空对象会让调用方一路 undefined 下去，报错点离真正的原因很远。
    // React 会把渲染期抛出的错误也打到 console，这里屏掉噪音但不屏掉断言。
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {});
    try {
      expect(() => render(<Probe />)).toThrow(
        'useChapterContext 必须在 ChapterContextProvider 内部使用。',
      );
    } finally {
      spy.mockRestore();
    }
  });
});

describe('open()：双击 / 回车打开编辑', () => {
  it('成功时交出新 chapterId，displayChapterId 与 activeChapterId 一起变', async () => {
    await mount('c1');
    expect(ctx().displayChapterId).toBe('c1');

    await act(async () => { await ctx().open('c2'); });

    expect(ctx().activeChapterId).toBe('c2');
    expect(ctx().displayChapterId).toBe('c2');
    expect(ctx().isPreview).toBe(false);
    // 真的按新章的 id 去拉聚合数据。
    expect(fetchChapterContext).toHaveBeenCalledWith('c2', expect.anything());
  });

  it('打开当前正在编辑的那一章只退出预览，不走 flush', async () => {
    await mount('c1');
    const flush = vi.fn(async () => true);
    act(() => { ctx().registerFlush(flush); });
    await act(async () => { ctx().preview('c2'); });
    await act(async () => {});
    expect(ctx().displayChapterId).toBe('c2');

    await act(async () => { await ctx().open('c1'); });

    expect(ctx().displayChapterId).toBe('c1');
    expect(ctx().isPreview).toBe(false);
    /*
     * 早退路径：目标就是当前编辑的那一章，没有「切走」这回事，
     * 所以不该为它跑一次保存。跑了的话，用户在预览别的章之后点回来
     * 会莫名触发一次 PUT，失败时还会弹出一条与他的动作无关的错误。
     */
    expect(flush).not.toHaveBeenCalled();
  });

  it('切章前先 flush；flush 成功才放行', async () => {
    await mount('c1');
    const flush = vi.fn(async () => true);
    act(() => { ctx().registerFlush(flush); });

    await act(async () => { await ctx().open('c2'); });

    expect(flush).toHaveBeenCalledTimes(1);
    expect(ctx().activeChapterId).toBe('c2');
  });
});

describe('flush 失败时拦住切章', () => {
  it('离开前保存失败保留当前章，重试成功清除阻断提示', async () => {
    await mount('c1');
    const flush = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    act(() => { ctx().registerFlush(flush); });
    await act(async () => { expect(await ctx().prepareToLeave()).toBe(false); });
    expect(ctx().activeChapterId).toBe('c1');
    expect(ctx().switchBlockedReason).toContain('再离开');
    await act(async () => { expect(await ctx().prepareToLeave()).toBe(true); });
    expect(ctx().switchBlockedReason).toBeNull();
    expect(ctx().activeChapterId).toBe('c1');
  });

  it('displayChapterId 不变，并给出中文原因', async () => {
    await mount('c1');
    act(() => { ctx().registerFlush(vi.fn(async () => false)); });

    await act(async () => { await ctx().open('c2'); });

    // 停在原章。静默停在原地会让用户以为点击没生效，所以原因必须同时给出。
    expect(ctx().displayChapterId).toBe('c1');
    expect(ctx().activeChapterId).toBe('c1');
    expect(ctx().switchBlockedReason).toBe(
      '当前章节的草稿没保存成功，已停在这一章。请先处理保存失败再切换。',
    );
    // 被拦住时不该去拉新章的数据。
    expect(fetchChapterContext).not.toHaveBeenCalledWith('c2', expect.anything());
  });

  it('clearSwitchBlocked 清掉提示，且不顺手把用户送去别的章', async () => {
    await mount('c1');
    act(() => { ctx().registerFlush(vi.fn(async () => false)); });
    await act(async () => { await ctx().open('c2'); });

    act(() => { ctx().clearSwitchBlocked(); });

    expect(ctx().switchBlockedReason).toBeNull();
    expect(ctx().displayChapterId).toBe('c1');
  });

  it('注销 flush 后不再拦：手稿卸载了就没有待保存内容可言', async () => {
    await mount('c1');
    const flush = vi.fn(async () => false);
    let unregister = () => {};
    act(() => { unregister = ctx().registerFlush(flush); });
    act(() => { unregister(); });

    await act(async () => { await ctx().open('c2'); });

    expect(flush).not.toHaveBeenCalled();
    expect(ctx().activeChapterId).toBe('c2');
  });
});

describe('preview()：单击预览', () => {
  it('换纸但不换编辑对象，也不回调 onChapterIdChange', async () => {
    await mount('c1');

    await act(async () => { ctx().preview('c2'); });
    await act(async () => {});

    // 纸上显示被预览的那一章。
    expect(ctx().displayChapterId).toBe('c2');
    expect(ctx().previewChapterId).toBe('c2');
    expect(ctx().isPreview).toBe(true);
    // 编辑对象没动——这正是预览与打开的区别所在。
    expect(ctx().activeChapterId).toBe('c1');
  });

  it('预览不触发 flush：正在编辑的那一章还在，没有内容要落盘', async () => {
    await mount('c1');
    const flush = vi.fn(async () => true);
    act(() => { ctx().registerFlush(flush); });

    await act(async () => { ctx().preview('c2'); });
    await act(async () => {});

    expect(flush).not.toHaveBeenCalled();
  });

  it('预览当前正在编辑的那一章等于退出预览', async () => {
    await mount('c1');
    await act(async () => { ctx().preview('c2'); });
    await act(async () => {});
    expect(ctx().isPreview).toBe(true);

    await act(async () => { ctx().preview('c1'); });
    await act(async () => {});

    expect(ctx().previewChapterId).toBe('');
    expect(ctx().displayChapterId).toBe('c1');
    expect(ctx().isPreview).toBe(false);
  });

  it('cancelPreview 回到刚才编辑的那一章', async () => {
    await mount('c1');
    await act(async () => { ctx().preview('c2'); });
    await act(async () => {});

    await act(async () => { ctx().cancelPreview(); });
    await act(async () => {});

    expect(ctx().displayChapterId).toBe('c1');
    expect(ctx().isPreview).toBe(false);
  });
});

describe('切章竞态：旧请求必须被取消', () => {
  it('快速连切时上一次请求的 signal 被 abort', async () => {
    /*
     * 反向验证时实测到的一件事，记在这里免得后人误判：
     * abort 在生产代码里有两处——`load()` 开头一处，`useEffect` 的 cleanup
     * 一处。两者互为冗余，删掉任意一处这条断言仍然绿，两处都删才会红。
     * 也就是说它守的是「旧请求会被取消」这个行为，不是某一行代码。
     * 看到删掉一行没变红，不等于这条断言是空的。
     */
    await mount('c1');
    const firstSignal = signals[0];
    expect(firstSignal?.aborted).toBe(false);

    await act(async () => { await ctx().open('c2'); });

    // 先发的请求可能后回来，把上一章的数据画到新章节下。
    // 这是阶段 D 明确要防的竞态，靠 abort 上一个 controller 解决。
    expect(firstSignal?.aborted).toBe(true);
  });

  it('晚到的旧响应不覆盖新章节的数据', async () => {
    // c1 的响应卡住不返回，c2 立刻返回，然后才放 c1 过去。
    const gates: (() => void)[] = [];
    fetchChapterContext.mockImplementation(
      (id: string, signal?: AbortSignal) => new Promise(resolve => {
        signals.push(signal);
        gates.push(() => resolve(chapterContextStub({
          identity: { ...chapterContextStub().identity, chapter_id: id },
        })));
      }),
    );

    captured = null;
    render(<Harness initial="c1" />);
    await act(async () => {});

    await act(async () => { await ctx().open('c2'); });
    // 先放 c2（后发的）过，再放 c1（先发的）过。
    await act(async () => { gates[1]?.(); });
    await act(async () => { gates[0]?.(); });

    expect(ctx().context?.identity.chapter_id).toBe('c2');
  });
});

describe('context 请求失败', () => {
  it('切章失败时清掉旧章上下文，不能把旧章设定展示为当前章事实', async () => {
    await mount('c1');
    expect(ctx().context?.identity.chapter_id).toBe('c1');

    fetchChapterContext.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    await act(async () => { await ctx().open('c2'); });

    expect(ctx().contextError).toContain('HTTP 500');
    expect(ctx().context).toBeNull();
    expect(ctx().displayChapterId).toBe('c2');
  });

  it('同章刷新失败时保留当前章数据并显示错误', async () => {
    await mount('c1');
    fetchChapterContext.mockRejectedValue(new Error('暂时无法刷新'));
    await act(async () => { await ctx().refresh(); });
    expect(ctx().context?.identity.chapter_id).toBe('c1');
    expect(ctx().contextError).toBe('暂时无法刷新');
  });

  it('章节清空时 context 归零且不发请求', async () => {
    await mount('');
    expect(fetchChapterContext).not.toHaveBeenCalled();
    expect(ctx().context).toBeNull();
    expect(ctx().contextError).toBeNull();
    expect(ctx().contextLoading).toBe(false);
  });
});

describe('AI 上下文钉住', () => {
  it('钉住后切章，contextChapterId 停在钉住那一刻的章', async () => {
    await mount('c1');
    expect(ctx().contextChapterId).toBe('c1');
    expect(ctx().aiContext?.identity.chapter_id).toBe('c1');

    act(() => { ctx().togglePinned(); });
    expect(ctx().pinned).toBe(true);

    await act(async () => { await ctx().open('c2'); });

    // 纸跟着走，AI 引用的章节不跟着走——这正是「锁定」按钮的意义。
    expect(ctx().displayChapterId).toBe('c2');
    expect(ctx().contextChapterId).toBe('c1');
    // 不能只锁章节 ID：AI 面板实际拿到的内容也必须仍然来自被钉住的章节。
    expect(ctx().aiContext?.identity.chapter_id).toBe('c1');
    expect(ctx().context?.identity.chapter_id).toBe('c2');
  });

  it('解锁后回到跟随当前章', async () => {
    await mount('c1');
    act(() => { ctx().togglePinned(); });
    await act(async () => { await ctx().open('c2'); });
    expect(ctx().contextChapterId).toBe('c1');
    expect(ctx().aiContext?.identity.chapter_id).toBe('c1');

    act(() => { ctx().togglePinned(); });

    expect(ctx().pinned).toBe(false);
    expect(ctx().contextChapterId).toBe('c2');
    expect(ctx().aiContext?.identity.chapter_id).toBe('c2');
  });

  it('锁定后的显示章刷新不会替换 AI 快照内容', async () => {
    const original = chapterContextStub({
      identity: { ...chapterContextStub().identity, chapter_id: 'c1' },
      entities: [{
        asset_id: 'old', asset_type: 'character', name: '旧稿角色',
        source: 'truth_event', mentions: 1,
      }],
    });
    fetchChapterContext.mockImplementation(async (id: string) => id === 'c1'
      ? original
      : chapterContextStub({ identity: { ...chapterContextStub().identity, chapter_id: id } }));
    await mount('c1');
    // 首次读取已落地，锁定时应把这份内容冻结下来。
    act(() => { ctx().togglePinned(); });

    fetchChapterContext.mockImplementation(async (id: string) => chapterContextStub({
      identity: { ...chapterContextStub().identity, chapter_id: id },
      entities: [{
        asset_id: 'new', asset_type: 'character', name: '新稿角色',
        source: 'truth_event', mentions: 2,
      }],
    }));

    await act(async () => { await ctx().open('c2'); });
    await act(async () => { await ctx().open('c1'); });

    expect(ctx().context?.entities[0]?.name).toBe('新稿角色');
    expect(ctx().aiContext?.entities[0]?.name).toBe('旧稿角色');
  });

  it('切换项目时清掉旧项目的锁定快照，不把旧章发给新项目', async () => {
    const view = await mount('c1');
    act(() => { ctx().togglePinned(); });
    expect(ctx().pinned).toBe(true);

    view.rerender(<Harness initial="c1" projectId="project-2" />);
    await act(async () => {});

    expect(ctx().pinned).toBe(false);
    expect(ctx().aiContext).toBeNull();
    expect(ctx().contextChapterId).toBe('c1');
  });
});

describe('光标与滚动位置', () => {
  it('回首页卸载再打开时恢复同一章的位置', async () => {
    const view = await mount('c1');
    const position = { selectionStart: 30, selectionEnd: 35, scrollTop: 240, pageScrollTop: 560 };
    act(() => { ctx().rememberCursor('c1', position); });
    view.unmount();
    await mount('c1');
    expect(ctx().recallCursor('c1')).toEqual(position);
    expect(ctx().recallCursor('c2')).toBeNull();
  });

  it('损坏的持久位置不阻止编辑器打开', async () => {
    localStorage.setItem('novel-os:chapter-cursors:v1', '{broken');
    await mount('c1');
    expect(ctx().recallCursor('c1')).toBeNull();
  });
  it('未访问过的章节返回 null，不返回一个 0 位置冒充', async () => {
    await mount('c1');
    // 返回 {0,0,0} 的话，手稿区会把光标强设到开头——那不是「没有记录」，
    // 而是一条错误的记录。
    expect(ctx().recallCursor('never-visited')).toBeNull();
  });

  it('记下的位置能按章节取回，各章互不干扰', async () => {
    await mount('c1');
    act(() => {
      ctx().rememberCursor('c1', { selectionStart: 2, selectionEnd: 3, scrollTop: 240 });
      ctx().rememberCursor('c2', { selectionStart: 9, selectionEnd: 9, scrollTop: 810 });
    });

    expect(ctx().recallCursor('c1')).toEqual({
      selectionStart: 2, selectionEnd: 3, scrollTop: 240,
    });
    expect(ctx().recallCursor('c2')).toEqual({
      selectionStart: 9, selectionEnd: 9, scrollTop: 810,
    });
  });

  it('空 chapterId 不记：那不是一章，记下来只会污染取回逻辑', async () => {
    await mount('c1');
    act(() => {
      ctx().rememberCursor('', { selectionStart: 5, selectionEnd: 5, scrollTop: 100 });
    });
    expect(ctx().recallCursor('')).toBeNull();
  });
});

describe('refresh()', () => {
  it('按当前显示的章节重新拉一次（新建章节、改标题后要用）', async () => {
    await mount('c1');
    const before = fetchChapterContext.mock.calls.length;

    await act(async () => { await ctx().refresh(); });

    expect(fetchChapterContext.mock.calls.length).toBe(before + 1);
    expect(fetchChapterContext).toHaveBeenLastCalledWith('c1', expect.anything());
  });
});
