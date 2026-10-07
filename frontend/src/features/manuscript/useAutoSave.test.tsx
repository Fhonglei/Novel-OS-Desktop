/**
 * 草稿自动保存。
 *
 * 这个文件的重点是**清空保护**：整章内容消失时不把空串落盘。
 * 其余路径（防抖、去重、失败保留内容）由 ManuscriptPane 的用例覆盖。
 */

import { act, render } from '@testing-library/react';
import { useRef, useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { AUTOSAVE_IDLE_MS, EMPTY_DRAFT_SAVE_ERROR, useAutoSave } from '@/features/manuscript/useAutoSave';

/**
 * 测试台。内容放 ref 而不是 state：真实调用方也是这么接的
 * （`getContent` 要拿到最新值，走 state 会抓到闭包里的旧值）。
 */
function Bench({
  initial,
  save,
  hadContentOnLoad,
  onFlushResult,
  nextContent = '改过的内容',
}: {
  initial: string;
  save: (chapterId: string, content: string) => Promise<unknown>;
  hadContentOnLoad?: () => boolean;
  /** flush 的返回值。切章保护完全靠它，所以有用例要直接断言它。 */
  onFlushResult?: (ok: boolean) => void;
  /** 「改内容」写入的文本。同一个测试里要改两次不同内容时用。 */
  nextContent?: string;
}) {
  const contentRef = useRef(initial);
  const [chapterId, setChapterId] = useState('ch-1');
  const autoSave = useAutoSave({
    chapterId,
    getContent: () => contentRef.current,
    save,
    ...(hadContentOnLoad ? { hadContentOnLoad } : {}),
  });

  /*
    模拟「章节载入完成」。

    必须有这一步，否则 `savedContentRef` 停在初值空串，于是把内容改成空时
    `content === savedContentRef.current` 命中去重直接返回，保存压根不会发起
    ——测试就会因为一个与被测行为无关的原因通过（或失败）。真实调用方在读到
    章节内容后同样会调 `reset()`（ManuscriptPane 的读章节 effect）。
  */
  const loaded = useRef(false);
  if (!loaded.current) {
    loaded.current = true;
    autoSave.reset();
  }

  return <>
    <span data-testid="state">{autoSave.state}</span>
    <span data-testid="error">{autoSave.error}</span>
    <button
      type="button"
      onClick={() => { contentRef.current = nextContent; autoSave.markDirty(); }}
    >改内容</button>
    <button
      type="button"
      onClick={() => { contentRef.current = '追加的一段'; autoSave.markDirty(); }}
    >再改一次</button>
    <button
      type="button"
      onClick={() => { contentRef.current = ''; autoSave.markDirty(); }}
    >清空</button>
    <button type="button" onClick={() => { void autoSave.flush(); }}>立即保存</button>
    {/* 切章走的就是这条：拿 flush 的返回值决定放不放行。 */}
    <button
      type="button"
      onClick={() => { void autoSave.flush().then(ok => onFlushResult?.(ok)); }}
    >切章</button>
    {/*
      不等保存就把 id 换掉。真实里对应几条不 await flush 的路径：清空章节选择、
      新建项目后跳过去、章节向导。换 id 的同时换缓冲区内容并 reset()，
      与 ManuscriptPane 读到新章正文之后做的事同形。
    */}
    <button
      type="button"
      onClick={() => {
        setChapterId('ch-2');
        contentRef.current = '第二章的正文';
        autoSave.reset();
      }}
    >换章不等保存</button>
  </>;
}

describe('自动保存的清空保护', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  /** 推进到防抖触发之后。 */
  async function runIdle() {
    await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_IDLE_MS + 50); });
  }

  function clickOn(container: HTMLElement, name: string) {
    const button = [...container.querySelectorAll('button')]
      .find(element => element.textContent === name);
    if (!button) throw new Error(`找不到按钮：${name}`);
    act(() => { button.click(); });
  }

  /*
    这是那次数据丢失的直接回归锁。

    真实链路：撤销越过「载入正文」那一步使编辑器回到空，空内容被当成用户编辑
    上报，1.2 秒后自动保存把空串写进 draft_content。而读取用
    `draft_content ?? content`——空串不是 nullish，于是赢过 content，
    整章正文被永久遮住，刷新也回不来。
  */
  it('载入时有正文的章节被清空时，不把空串发给后端', async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { container } = render(
      <Bench initial="原有正文" save={save} hadContentOnLoad={() => true} />,
    );

    clickOn(container, '清空');
    await runIdle();

    expect(save).not.toHaveBeenCalled();
  });

  it('清空被拦下后明确报告未保存，flush 不放行切章', async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const onFlushResult = vi.fn();
    const { container, getByTestId } = render(
      <Bench initial="原有正文" save={save} hadContentOnLoad={() => true} onFlushResult={onFlushResult} />,
    );

    clickOn(container, '清空');
    await runIdle();

    expect(getByTestId('state').textContent).toBe('failed');
    expect(getByTestId('error').textContent).toBe(EMPTY_DRAFT_SAVE_ERROR);
    clickOn(container, '切章');
    await act(async () => {});
    expect(onFlushResult).toHaveBeenCalledWith(false);
    expect(save).not.toHaveBeenCalled();
  });

  it('清空被拦下后继续输入，正常保存新内容并清除提示', async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { container, getByTestId } = render(
      <Bench initial="原有正文" save={save} hadContentOnLoad={() => true} />,
    );
    clickOn(container, '清空');
    await runIdle();
    expect(getByTestId('state').textContent).toBe('failed');

    clickOn(container, '改内容');
    await runIdle();
    expect(save).toHaveBeenCalledExactlyOnceWith('ch-1', '改过的内容');
    expect(getByTestId('state').textContent).toBe('saved');
    expect(getByTestId('error').textContent).toBe('');
  });

  it('清空后撤销到已保存正文也退出未保存状态，不重复写入', async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { container, getByTestId } = render(
      <Bench initial="原有正文" nextContent="原有正文" save={save} hadContentOnLoad={() => true} />,
    );
    clickOn(container, '清空');
    await runIdle();
    clickOn(container, '改内容');
    await runIdle();

    expect(save).not.toHaveBeenCalled();
    expect(getByTestId('state').textContent).toBe('clean');
    expect(getByTestId('error').textContent).toBe('');
  });

  it('Ctrl+S / 失焦这条立即保存的路径同样拦得住', async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { container } = render(
      <Bench initial="原有正文" save={save} hadContentOnLoad={() => true} />,
    );

    clickOn(container, '清空');
    clickOn(container, '立即保存');
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });

    expect(save).not.toHaveBeenCalled();
  });

  /*
    保护必须只针对「本来有、现在没了」。载入时就空的章节（新建的、或提交后
    草稿已被置 NULL）空内容是正常初始态，一律拦会让这些章节存不进东西。
  */
  it('载入时本来就空的章节，空内容照常可以保存', async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { container } = render(
      <Bench initial="先写点东西" save={save} hadContentOnLoad={() => false} />,
    );

    clickOn(container, '清空');
    await runIdle();

    expect(save).toHaveBeenCalledWith('ch-1', '');
  });

  it('非空内容不受影响，照常自动保存', async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { container } = render(
      <Bench initial="原有正文" save={save} hadContentOnLoad={() => true} />,
    );

    clickOn(container, '改内容');
    await runIdle();

    expect(save).toHaveBeenCalledWith('ch-1', '改过的内容');
  });

  /* 没传 hadContentOnLoad 时不能凭空拦——调用方没表态就按老行为走。 */
  it('调用方没提供 hadContentOnLoad 时不拦空内容', async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { container } = render(<Bench initial="原有正文" save={save} />);

    clickOn(container, '清空');
    await runIdle();

    expect(save).toHaveBeenCalledWith('ch-1', '');
  });
});

/**
 * flush 的契约：它 resolve 成 true 时，用户为这一章打的字必须**已经在服务端**。
 *
 * 09-08 评审第 2 条。切章保护、回滚、比对、AI 命令四条通路全靠这个返回值做
 * 前置判断，而它曾经在「已有保存在飞」时直接 return true——那是一句谎话：
 * 请求还没回来，保存期间新增的字还没发出去，失败也还没发生。
 * 于是调用方带着一个假的「安全」继续往下走。
 */
describe('flush 必须等到真的落盘', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  function clickOn(container: HTMLElement, name: string) {
    const button = [...container.querySelectorAll('button')]
      .find(element => element.textContent === name);
    if (!button) throw new Error(`找不到按钮：${name}`);
    act(() => { button.click(); });
  }

  /** 手动控制何时落地的保存。返回 resolve / reject 两个把手。 */
  function deferredSave() {
    const calls: string[] = [];
    const gates: { resolve: () => void; reject: (error: Error) => void }[] = [];
    const save = vi.fn((_id: string, content: string) => {
      calls.push(content);
      return new Promise<void>((resolve, reject) => {
        gates.push({ resolve: () => resolve(), reject });
      });
    });
    return { save, calls, gates };
  }

  it('保存进行中时 flush 不提前放行，等前一次落地后把新增内容也发出去', async () => {
    /*
     * 曾经的形状：第二次 flush 撞上 savingRef 直接 return true，切章据此放行，
     * 新章载入又 reset 掉「保存期间有改动」这个标志，那几个字就没了。
     */
    const { save, calls, gates } = deferredSave();
    const results: boolean[] = [];
    const { container } = render(
      <Bench initial="原稿" save={save} onFlushResult={ok => results.push(ok)} />,
    );

    // 第一次保存起飞，卡在半空。
    clickOn(container, '改内容');
    await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_IDLE_MS + 50); });
    expect(calls).toEqual(['改过的内容']);

    // 保存还没回来，用户继续打字，然后切章。
    clickOn(container, '再改一次');
    clickOn(container, '切章');
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });

    // 关键：此刻不能已经放行。放行了就意味着「追加的一段」还没发出去而切章
    // 已经在走，新章一载入那段字就没了。
    expect(results).toEqual([]);

    // 第一次落地。
    await act(async () => { gates[0]?.resolve(); await vi.advanceTimersByTimeAsync(10); });

    // 保存期间新增的内容必须自己发一次，不能指望调用方再来一遍。
    expect(calls).toEqual(['改过的内容', '追加的一段']);
    expect(results).toEqual([]);

    await act(async () => { gates[1]?.resolve(); await vi.advanceTimersByTimeAsync(10); });

    // 全部落地之后才放行，且答案是 true。
    expect(results).toEqual([true]);
  });

  it('在飞的那次保存失败时 flush 返回 false，切章会被拦住', async () => {
    /*
     * 这条是上一条的另一半。假报成功最坏的后果不是丢字而是「失败被吞掉」：
     * 保存失败了，而切章照走，用户既没看到失败也换了章，那一章的内容
     * 只在他记忆里。
     */
    const { save, gates } = deferredSave();
    const results: boolean[] = [];
    const { container } = render(
      <Bench initial="原稿" save={save} onFlushResult={ok => results.push(ok)} />,
    );

    clickOn(container, '改内容');
    await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_IDLE_MS + 50); });

    clickOn(container, '切章');
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    expect(results).toEqual([]);

    await act(async () => {
      gates[0]?.reject(new Error('调用后端接口失败：HTTP 500'));
      await vi.advanceTimersByTimeAsync(10);
    });

    expect(results).toEqual([false]);
  });

  it('保存进行中清空正文，即使前一次落盘成功也不能放行切章', async () => {
    const { save, calls, gates } = deferredSave();
    const results: boolean[] = [];
    const { container, getByTestId } = render(
      <Bench initial="原稿" save={save} hadContentOnLoad={() => true} onFlushResult={ok => results.push(ok)} />,
    );

    clickOn(container, '改内容');
    clickOn(container, '立即保存');
    expect(calls).toEqual(['改过的内容']);
    clickOn(container, '清空');
    clickOn(container, '切章');
    expect(results).toEqual([]);

    await act(async () => { gates[0]?.resolve(); await vi.advanceTimersByTimeAsync(10); });
    expect(calls).toEqual(['改过的内容']);
    expect(results).toEqual([false]);
    expect(getByTestId('state').textContent).toBe('failed');
    expect(getByTestId('error').textContent).toBe(EMPTY_DRAFT_SAVE_ERROR);
  });

  it('两次 flush 同时等同一次保存，不会各自再发一遍请求', async () => {
    /*
     * 失焦与 Ctrl+S 撞在一起、或失焦与切章撞在一起都会走到这里。
     * 各自发一次的话，两个请求带同一个乐观锁 base，后一个必然 409，
     * 于是「什么都没做错」却弹出冲突横幅。
     */
    const { save, calls, gates } = deferredSave();
    const results: boolean[] = [];
    const { container } = render(
      <Bench initial="原稿" save={save} onFlushResult={ok => results.push(ok)} />,
    );

    clickOn(container, '改内容');
    clickOn(container, '切章');
    clickOn(container, '切章');
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });

    expect(calls).toEqual(['改过的内容']);

    await act(async () => { gates[0]?.resolve(); await vi.advanceTimersByTimeAsync(10); });

    // 两个调用方都得到答案，而请求只发了一次。
    expect(results).toEqual([true, true]);
    expect(calls).toEqual(['改过的内容']);
  });
});

/**
 * 在飞的保存链遇上「没等它就换了章」。
 *
 * 链里的 `save(chapterId, ...)` 用的是链创建时那个 id，而 `getContent()` 读的是
 * 当前缓冲区。换章之后两者指的不再是同一章，于是链的下一轮会把**新章的正文**
 * 写进**旧章**。它不报错、两边都是 200，坏掉的是数据本身。
 *
 * 走 `chapter.open()` 的切章不会到这里（那条 await 过 flush），但清空章节选择、
 * 新建项目后跳过去、章节向导这几条都不 await。
 */
describe('保存链不跨章写', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  function clickOn(container: HTMLElement, name: string) {
    const button = [...container.querySelectorAll('button')]
      .find(element => element.textContent === name);
    if (!button) throw new Error(`找不到按钮：${name}`);
    act(() => { button.click(); });
  }

  function deferredSave() {
    const calls: [string, string][] = [];
    const gates: { resolve: () => void }[] = [];
    const save = vi.fn((id: string, content: string) => {
      calls.push([id, content]);
      return new Promise<void>(resolve => { gates.push({ resolve: () => resolve() }); });
    });
    return { save, calls, gates };
  }

  it('保存在飞时换了章，不把新章的正文写到旧章上', async () => {
    const { save, calls, gates } = deferredSave();
    const { container } = render(<Bench initial="第一章原稿" save={save} />);

    // 第一章的保存起飞，卡在半空。
    clickOn(container, '改内容');
    await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_IDLE_MS + 50); });
    expect(calls).toEqual([['ch-1', '改过的内容']]);

    // 还没落地就换到第二章。
    clickOn(container, '换章不等保存');

    // 第一章那次落地。链会再看一眼缓冲区——此刻里面是第二章的正文。
    await act(async () => { gates[0]?.resolve(); await vi.advanceTimersByTimeAsync(10); });

    // 只能有第一章那一次。多出来的一定是 ['ch-1', '第二章的正文']。
    expect(calls).toEqual([['ch-1', '改过的内容']]);
  });

  it('换章后第二章自己的保存照常发，且带的是第二章的 id', async () => {
    // 上一条只证明「不写错」，这条证明「没把人关在门外」：
    // 拦跨章写不能顺手把新章的保存一起停掉。
    const { save, calls, gates } = deferredSave();
    const { container } = render(<Bench initial="第一章原稿" save={save} />);

    clickOn(container, '改内容');
    await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_IDLE_MS + 50); });
    clickOn(container, '换章不等保存');
    await act(async () => { gates[0]?.resolve(); await vi.advanceTimersByTimeAsync(10); });

    // 第二章上打字。
    clickOn(container, '再改一次');
    await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_IDLE_MS + 50); });

    expect(calls).toEqual([['ch-1', '改过的内容'], ['ch-2', '追加的一段']]);
  });
});
