/**
 * 正文编辑面的测试辅助。
 *
 * ## 为什么需要这一层
 *
 * 正文层从 textarea 换成了 CodeMirror 6（见
 * `features/manuscript/ProseSurface.tsx` 文件头的选型理由）。textarea 时代
 * 测试直接 `fireEvent.change(box, { target: { value } })` 就能整篇替换内容，
 * 而 CM6 的编辑面是 contenteditable，没有 `value` 属性，change 事件对它无效。
 *
 * 把「怎么往编辑器里塞内容」收在这里，三个测试文件就不必各写一份 CM6 细节。
 * 断言仍落在用户可见的行为上——这一层只替换**驱动方式**，不替换被测行为。
 *
 * `EditorView.findFromDOM` 是 CM6 的公开 API，专门用于从 DOM 反查视图实例。
 */

import { act } from '@testing-library/react';
import { EditorView } from '@codemirror/view';
import { fireEvent, screen } from '@testing-library/react';

/** 编辑面的 contenteditable 元素。aria-label 与生产代码一致。 */
export function proseBox(label = '章节草稿'): HTMLElement {
  return screen.getByLabelText(label);
}

export function queryProseBox(label = '章节草稿'): HTMLElement | null {
  return screen.queryByLabelText(label);
}

function viewOf(element: HTMLElement): EditorView {
  const view = EditorView.findFromDOM(element);
  if (view === null) {
    throw new Error('没在这个元素上找到 CodeMirror 视图。检查 aria-label 是否对上。');
  }
  return view;
}

/** 编辑器里当前的正文。 */
export function proseValue(label = '章节草稿'): string {
  return viewOf(proseBox(label)).state.doc.toString();
}

/**
 * 整篇替换正文，等价于用户全选后重打一遍。
 *
 * 走 `view.dispatch` 而不是逐字 `userEvent.type`：后者对几十字的内容要发
 * 几十次事件，一个测试文件跑下来会慢出好几秒，而被测的是「内容变了之后
 * 会发生什么」，不是「逐字输入本身」。逐字输入另有专门用例覆盖。
 *
 * 包在 act 里：dispatch 会触发 updateListener → React setState。
 */
export function setProse(value: string, label = '章节草稿'): void {
  const view = viewOf(proseBox(label));
  act(() => {
    view.dispatch({
      changes: { from: 0, to: view.state.doc.length, insert: value },
    });
  });
}

/** 选中一段，用于驱动「选中即问」那条通路。 */
export function selectProse(from: number, to: number, label = '章节草稿'): void {
  const view = viewOf(proseBox(label));
  act(() => {
    view.dispatch({ selection: { anchor: from, head: to } });
  });
}

/** 当前选区，供断言切章后光标是否恢复。 */
export function proseSelection(label = '章节草稿'): { from: number; to: number } {
  const range = viewOf(proseBox(label)).state.selection.main;
  return { from: range.from, to: range.to };
}

/** CM6 自己的滚动容器。切章记住的滚动位置存在它上面，不是外层 `.manuscript`。 */
export function proseScroller(label = '章节草稿'): HTMLElement {
  return viewOf(proseBox(label)).scrollDOM;
}

/** 编辑器是否只读。预览态与载入中都应为 true。 */
export function proseReadOnly(label = '章节草稿'): boolean {
  return viewOf(proseBox(label)).state.readOnly;
}

/** 失焦。手稿区在失焦时立即保存。 */
export function blurProse(label = '章节草稿'): void {
  fireEvent.blur(proseBox(label));
}
