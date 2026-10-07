/**
 * 正文编辑面（CodeMirror 6 包装层）。
 *
 * ## 这个文件也是环境哨兵
 *
 * CM6 在 jsdom 里需要 `Range.getClientRects` 垫片（见 `test/setup.ts`）。
 * 垫片一旦失效，手稿相关的三个测试文件会一起报出几十条指向 CM6 内部的
 * 未捕获异常，看不出根因。这里第一条用例直接验「能建起来、能显示行号」，
 * 红在这里就知道是环境能力问题，不是产品行为问题。
 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useRef, useState } from 'react';
import { describe, expect, it, vi } from 'vitest';

import {
  ProseSurface, type ProseMark, type ProseSurfaceHandle,
} from '@/features/manuscript/ProseSurface';
import { proseBox, proseSelection, proseValue, selectProse, setProse } from '@/test/proseSurface';

/** 受控测试台：外部 state 持有正文，与 ManuscriptPane 的接线方式一致。 */
function Bench({
  initial = '第一段\n第二段\n第三段',
  marks = [],
  readOnly = false,
  showLineNumbers = true,
  onChangeSpy,
  onSelectionSpy,
  onBlurSpy,
}: {
  initial?: string;
  marks?: ProseMark[];
  readOnly?: boolean;
  showLineNumbers?: boolean;
  onChangeSpy?: (value: string) => void;
  onSelectionSpy?: (selection: { start: number; end: number; text: string } | null) => void;
  onBlurSpy?: () => void;
}) {
  const [value, setValue] = useState(initial);
  // 文档身份。「外部改值」按钮同时换它，模拟换章那条路径。
  const [docKey, setDocKey] = useState('doc-0');
  const handle = useRef<ProseSurfaceHandle | null>(null);

  return <>
    <ProseSurface
      ref={handle}
      value={value}
      documentKey={docKey}
      marks={marks}
      readOnly={readOnly}
      showLineNumbers={showLineNumbers}
      ariaLabel="章节草稿"
      placeholder="在这里写这一章。"
      onChange={next => { setValue(next); onChangeSpy?.(next); }}
      {...(onSelectionSpy ? { onSelectionChange: onSelectionSpy } : {})}
      {...(onBlurSpy ? { onBlur: onBlurSpy } : {})}
    />
    {/* 命令式方法只能经 ref 调，测试台给几个按钮把它们暴露出来。 */}
    <button type="button" onClick={() => handle.current?.undo()}>撤销</button>
    <button type="button" onClick={() => handle.current?.redo()}>重做</button>
    <button
      type="button"
      onClick={() => { setValue('外部灌进来的内容'); setDocKey('doc-1'); }}
    >外部改值</button>
    {/* 只换 value 不换身份：这是「回声」，编辑面应当忽略。 */}
    <button type="button" onClick={() => setValue('只换值不换身份')}>只换值</button>
    <button
      type="button"
      onClick={() => { snapshotBox = handle.current?.snapshot() ?? null; }}
    >记住位置</button>
    <button
      type="button"
      onClick={() => { if (snapshotBox) handle.current?.restore(snapshotBox); }}
    >恢复位置</button>
    <button
      type="button"
      onClick={() => handle.current?.revealRange(3, 5)}
    >跳到 3-5</button>
    <span data-testid="value">{value}</span>
  </>;
}

let snapshotBox: { selectionStart: number; selectionEnd: number; scrollTop: number } | null = null;

function mark(overrides: Partial<ProseMark> = {}): ProseMark {
  return { id: 'm1', from: 0, to: 3, kind: 'pending', ...overrides };
}

describe('基本能力（兼 jsdom 环境哨兵）', () => {
  it('能建起来、显示行号、按 aria-label 找得到', () => {
    const { container } = render(<Bench />);
    expect(proseBox()).toBeTruthy();
    expect(proseValue()).toBe('第一段\n第二段\n第三段');
    expect(container.querySelector('.cm-lineNumbers')).toBeTruthy();
  });

  it('showLineNumbers=false 时不渲染行号，且可以来回切', () => {
    function Toggle() {
      const [on, setOn] = useState(false);
      return <>
        <Bench showLineNumbers={on} />
        <button type="button" onClick={() => setOn(!on)}>切行号</button>
      </>;
    }
    const { container } = render(<Toggle />);
    expect(container.querySelector('.cm-lineNumbers')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '切行号' }));
    expect(container.querySelector('.cm-lineNumbers')).toBeTruthy();
  });

  it('空文档时显示占位文案', () => {
    const { container } = render(<Bench initial="" />);
    expect(container.querySelector('.cm-placeholder')?.textContent)
      .toBe('在这里写这一章。');
  });
});

describe('受控同步', () => {
  it('打字上报给 onChange，且外部 state 回灌不会把内容吃掉', async () => {
    const onChangeSpy = vi.fn();
    render(<Bench initial="起始" onChangeSpy={onChangeSpy} />);
    await userEvent.click(proseBox());
    await userEvent.type(proseBox(), 'X');

    await waitFor(() => expect(onChangeSpy).toHaveBeenCalled());
    // 受控回路走完一圈后，文档里应该正好是打进去的内容，不多不少。
    await waitFor(() => expect(proseValue()).toBe('X起始'));
    expect(screen.getByTestId('value').textContent).toBe('X起始');
  });

  it('连打多字不丢字（回归锁）', async () => {
    /*
     * 缺陷原状：回灌 effect 只比较 `value !== doc`。打字快过一次 React 提交
     * 周期时，effect 拿着**旧 prop** 去覆盖已经更新的文档，把刚打的字冲掉。
     *
     * 实测日志（连打「夜里」）：
     *   onChange "夜白月光" → onChange "夜里白月光"
     *   → 回灌！prop="夜白月光" doc="夜里白月光" → 最终 "夜白月光"
     *
     * 中文输入法一次上屏两三个字就能稳定触发。修法见 ProseSurface.tsx 里
     * documentKey 那段。
     *
     * 注意这条用例的判别力**依赖真实批处理时序**：实测把 documentKey 判断
     * 删掉后，它有时仍然通过（批处理窗口够窄，prop 没滞后）。真正确定性地
     * 守住这个机制的是下面「身份没变时不采纳外部内容」那条——删掉判断它必红。
     * 两条一起留：一条描述用户看得见的现象，一条钉住机制。
     */
    render(<Bench initial="白月光" />);
    await userEvent.click(proseBox());
    await userEvent.type(proseBox(), '夜里');
    await waitFor(() => expect(proseValue()).toBe('夜里白月光'));
    expect(screen.getByTestId('value').textContent).toBe('夜里白月光');
  });

  it('换了文档身份时采纳外部内容', async () => {
    render(<Bench initial="旧内容" />);
    await userEvent.click(screen.getByRole('button', { name: '外部改值' }));
    await waitFor(() => expect(proseValue()).toBe('外部灌进来的内容'));
  });

  it('身份没变时不采纳外部内容，哪怕它与文档不一致', async () => {
    /*
     * 这一条与上一条成对，锁住 documentKey 的语义。
     *
     * 受控回路里 value 必然滞后于文档（文档是当下的，prop 是上一次提交时的）。
     * 若按内容差异回灌，滞后的旧值会覆盖用户刚打的字。所以「身份没变就是回声」
     * 这一半必须同样被守住，否则去掉 documentKey 判断后测试仍会全绿。
     */
    render(<Bench initial="用户正在写的内容" />);
    await userEvent.click(screen.getByRole('button', { name: '只换值' }));
    await act(async () => {});
    expect(proseValue()).toBe('用户正在写的内容');
  });

  it('身份变了但内容与文档相同时不派发事务', async () => {
    /*
     * 值相同还派发一次全篇替换，会把光标弹回文首——用户每次触发一次
     * 无关的重渲染，正在打的位置就丢一次。
     */
    render(<Bench initial="内容不变" />);
    setProse('打了点字');
    const before = proseSelection();
    // 触发一次重渲染但不改值。
    await userEvent.click(screen.getByRole('button', { name: '重做' }));
    expect(proseSelection()).toEqual(before);
  });
});

describe('只读态', () => {
  it('只读时 state.readOnly 为真且 aria-readonly 说得出来', () => {
    render(<Bench readOnly />);
    expect(proseBox().getAttribute('aria-readonly')).toBe('true');
    expect(proseBox().getAttribute('contenteditable')).not.toBe('true');
  });

  it('可编辑时 aria-readonly 是 false，不是缺这个属性', () => {
    // 缺属性时读屏软件按默认「可编辑」念，恰好也对；但预览态切回来若
    // 属性没跟着变就会念错，所以两个方向都要锁。
    render(<Bench />);
    expect(proseBox().getAttribute('aria-readonly')).toBe('false');
  });
});

describe('AI 改动标记', () => {
  it('按 offset 把区间标出来，标题给修订理由', async () => {
    render(<Bench initial="白月光照下来" marks={[mark({ from: 0, to: 1, title: '颜色冲突' })]} />);
    await waitFor(() => {
      const marked = document.querySelector('.cm-ai-pending') as HTMLElement;
      expect(marked.textContent).toBe('白');
      expect(marked.getAttribute('title')).toBe('颜色冲突');
    });
  });

  it('applied 与 pending 用不同的类，不混成一种', async () => {
    render(<Bench
      initial="白月光照下来"
      marks={[
        mark({ id: 'a', from: 0, to: 1, kind: 'pending' }),
        mark({ id: 'b', from: 1, to: 3, kind: 'applied' }),
      ]}
    />);
    await waitFor(() => {
      expect(document.querySelector('.cm-ai-pending')?.textContent).toBe('白');
      expect(document.querySelector('.cm-ai-applied')?.textContent).toBe('月光');
    });
  });

  it('越界的标记被丢掉而不是让编辑器崩掉', async () => {
    /*
     * CM6 对非法 range 会抛错。一处标不出来远好过整个手稿区白屏——
     * 后者等于用户这一章写不了。
     */
    render(<Bench initial="短" marks={[mark({ from: 0, to: 999 })]} />);
    await act(async () => {});
    expect(proseValue()).toBe('短');
    expect(document.querySelector('.cm-ai-pending')).toBeNull();
  });

  it('在标记前面插字时标记跟着挪，不留在旧偏移量上', async () => {
    /*
     * 这条锁的是 markField 里的 `current.map(transaction.changes)`。
     * 少了它，用户在标红前面插入两个字，红色仍停在原偏移量——也就是
     * 指到了别的字上。而这类错不会报错，只会让用户以为 AI 改了那里。
     */
    render(<Bench initial="白月光" marks={[mark({ from: 0, to: 1 })]} />);
    await waitFor(() => expect(document.querySelector('.cm-ai-pending')).toBeTruthy());

    await userEvent.click(proseBox());
    await userEvent.type(proseBox(), '夜里');

    await waitFor(() => expect(proseValue()).toBe('夜里白月光'));
    // 仍然标在「白」上，而不是标在「夜」上。
    await waitFor(() => {
      expect(document.querySelector('.cm-ai-pending')?.textContent).toBe('白');
    });
  });
});

describe('选区上报', () => {
  it('业务选区输出码点，编辑器的位置记忆仍保留 UTF-16', async () => {
    const onSelectionSpy = vi.fn();
    render(<Bench initial="甲😀𠮷乙丙丁" onSelectionSpy={onSelectionSpy} />);
    selectProse(3, 6);
    expect(onSelectionSpy).toHaveBeenLastCalledWith({ start: 2, end: 4, text: '𠮷乙' });
    fireEvent.click(screen.getByText('记住位置'));
    expect(snapshotBox).toEqual({ selectionStart: 3, selectionEnd: 6, scrollTop: 0 });
    selectProse(0, 0);
    fireEvent.click(screen.getByText('恢复位置'));
    expect(proseSelection()).toEqual({ from: 3, to: 6 });
  });

  it('有选区时上报起止与文本，空选区上报 null', async () => {
    const onSelectionSpy = vi.fn();
    render(<Bench initial="月亮是白的" onSelectionSpy={onSelectionSpy} />);

    const view = (await import('@codemirror/view')).EditorView.findFromDOM(proseBox());
    act(() => { view?.dispatch({ selection: { anchor: 0, head: 3 } }); });
    expect(onSelectionSpy).toHaveBeenLastCalledWith({ start: 0, end: 3, text: '月亮是' });

    act(() => { view?.dispatch({ selection: { anchor: 2, head: 2 } }); });
    expect(onSelectionSpy).toHaveBeenLastCalledWith(null);
  });
});

describe('撤销重做', () => {
  it('撤销回到上一步，重做再回来', async () => {
    render(<Bench initial="原文" />);
    await userEvent.click(proseBox());
    await userEvent.type(proseBox(), '新');
    await waitFor(() => expect(proseValue()).toBe('新原文'));

    await userEvent.click(screen.getByRole('button', { name: '撤销' }));
    await waitFor(() => expect(proseValue()).toBe('原文'));

    await userEvent.click(screen.getByRole('button', { name: '重做' }));
    await waitFor(() => expect(proseValue()).toBe('新原文'));
  });

  /*
    数据丢失回归锁。

    原先「外部载入正文」是一次普通事务，于是它进了撤销栈。挂载时文档是空的
    （外层 state 初值是空串，正文要等请求回来），所以连按撤销能越过那一步回到
    空文档——而撤销出来的空内容会被当成用户编辑上报，自动保存随即把空串写进
    draft_content，整章正文就此被遮住。

    这里按次数远超实际编辑步数地撤销（用户慌了就会这么按），断言最坏情况也只
    退到「载入进来的那份正文」，绝不退到空。
  */
  it('撤销不会越过外部载入的正文（整章清空回归锁）', async () => {
    render(<Bench initial="" />);
    // 换文档身份 = 载入一份正文，与换章那条路径同形。
    await userEvent.click(screen.getByRole('button', { name: '外部改值' }));
    await waitFor(() => expect(proseValue()).toBe('外部灌进来的内容'));

    await userEvent.click(proseBox());
    await userEvent.type(proseBox(), '新');
    await waitFor(() => expect(proseValue()).toBe('新外部灌进来的内容'));

    for (let i = 0; i < 12; i += 1) {
      await userEvent.click(screen.getByRole('button', { name: '撤销' }));
    }

    expect(proseValue()).toBe('外部灌进来的内容');
    expect(proseValue()).not.toBe('');
  });
});

describe('位置快照与恢复', () => {
  it('记住选区与滚动位置，恢复时都回到原值', async () => {
    render(<Bench initial={'一段\n'.repeat(200)} />);
    const view = (await import('@codemirror/view')).EditorView.findFromDOM(proseBox());
    act(() => { view?.dispatch({ selection: { anchor: 4, head: 6 } }); });
    view!.scrollDOM.scrollTop = 320;

    await userEvent.click(screen.getByRole('button', { name: '记住位置' }));
    act(() => { view?.dispatch({ selection: { anchor: 0, head: 0 } }); });
    view!.scrollDOM.scrollTop = 0;

    await userEvent.click(screen.getByRole('button', { name: '恢复位置' }));
    expect(proseSelection()).toEqual({ from: 4, to: 6 });
    expect(view!.scrollDOM.scrollTop).toBe(320);
  });

  it('恢复越界位置时钳到文档长度内，不抛错', async () => {
    // 换章后同一份光标位置可能已越界；越界 selection 会让 CM6 抛错。
    snapshotBox = { selectionStart: 9999, selectionEnd: 9999, scrollTop: 0 };
    render(<Bench initial="短文档" />);
    await userEvent.click(screen.getByRole('button', { name: '恢复位置' }));
    expect(proseSelection()).toEqual({ from: 3, to: 3 });
  });
});

describe('revealRange', () => {
  it('把区间选中并聚焦，供「跳到这处改动」用', async () => {
    render(<Bench initial="月亮是血红的。" />);
    await userEvent.click(screen.getByRole('button', { name: '跳到 3-5' }));
    expect(proseSelection()).toEqual({ from: 3, to: 5 });
  });

  it('越界区间被忽略，不改动选区', async () => {
    render(<Bench initial="短" />);
    await userEvent.click(screen.getByRole('button', { name: '跳到 3-5' }));
    expect(proseSelection()).toEqual({ from: 0, to: 0 });
  });
});

describe('失焦', () => {
  it('失焦时通知外层（手稿区靠它立即保存）', async () => {
    const onBlurSpy = vi.fn();
    render(<Bench onBlurSpy={onBlurSpy} />);
    fireEvent.blur(proseBox());
    expect(onBlurSpy).toHaveBeenCalled();
  });
});
