/**
 * 草稿自动保存。
 *
 * 这个文件的重点是**清空保护**：整章内容消失时不把空串落盘。
 * 其余路径（防抖、去重、失败保留内容）由 ManuscriptPane 的用例覆盖。
 */

import { act, render } from '@testing-library/react';
import { useRef } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { AUTOSAVE_IDLE_MS, useAutoSave } from '@/features/manuscript/useAutoSave';

/**
 * 测试台。内容放 ref 而不是 state：真实调用方也是这么接的
 * （`getContent` 要拿到最新值，走 state 会抓到闭包里的旧值）。
 */
function Bench({
  initial,
  save,
  hadContentOnLoad,
}: {
  initial: string;
  save: (chapterId: string, content: string) => Promise<unknown>;
  hadContentOnLoad?: () => boolean;
}) {
  const contentRef = useRef(initial);
  const autoSave = useAutoSave({
    chapterId: 'ch-1',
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
    <button
      type="button"
      onClick={() => { contentRef.current = '改过的内容'; autoSave.markDirty(); }}
    >改内容</button>
    <button
      type="button"
      onClick={() => { contentRef.current = ''; autoSave.markDirty(); }}
    >清空</button>
    <button type="button" onClick={() => { void autoSave.flush(); }}>立即保存</button>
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

  it('拦下之后状态回到 clean，不停在「即将保存」上', async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { container, getByTestId } = render(
      <Bench initial="原有正文" save={save} hadContentOnLoad={() => true} />,
    );

    clickOn(container, '清空');
    await runIdle();

    // 留在 dirty 会让状态线一直说「有改动，即将自动保存」而那件事永不发生。
    expect(getByTestId('state').textContent).toBe('clean');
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
