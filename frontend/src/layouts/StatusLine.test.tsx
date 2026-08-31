/**
 * 底部状态线：正在跑与跑失败必须分开说。
 *
 * ## 为什么单独给这条线开一个测试文件
 *
 * 顶栏那枚后端胶囊原先偷偷用点的颜色兼报「上一个操作失败」——文字写着
 * 「已连接」而点是红的。改成一枚胶囊只管一件事之后，操作态的常驻去处就只剩
 * 这条线（另一处是要点开的运行日志覆盖层）。所以这条线上「跑着」与「跑挂了」
 * 长得不一样，从此是必须守住的事，而不是一个观感问题。
 *
 * 原来三态共用一颗转圈的点加 `operation.label`，失败后底部仍写着
 * 「正在生成正文」配跳动的点：任务早停了，用户还在等。
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { ChapterContextProvider } from '@/features/chapter/ChapterContextProvider';
import { StatusLine } from '@/layouts/StatusLine';
import type { OperationState } from '@/types/ui';

function op(overrides: Partial<OperationState> = {}): OperationState {
  return { status: 'idle', label: null, error: null, notice: null, cancellable: false, ...overrides };
}

/**
 * 渲染这条线。
 *
 * 不给 chapterId：StatusLine 要 `useChapterContext`，而空 id 时 Provider
 * 不发请求（`load` 里对空值直接返回），省掉一整套 api mock。
 */
function renderLine(operation: OperationState) {
  return render(
    <ChapterContextProvider chapterId="" onChapterIdChange={vi.fn()}>
      <StatusLine
        draftWords={0}
        todayDelta={null}
        saveState="clean"
        savedAt={null}
        saveError={null}
        operation={operation}
        pendingCount={0}
        onOpenConsole={vi.fn()}
        onOpenContext={vi.fn()}
        onJumpToPending={vi.fn()}
        onToggleFocus={vi.fn()}
      />
    </ChapterContextProvider>,
  );
}

describe('底部状态线的操作态', () => {
  it('跑失败时说失败，不再写成「正在…」', () => {
    const { container } = renderLine(op({
      status: 'error', label: '生成正文', error: '模型调用失败：HTTP 500',
    }));

    const alert = screen.getByRole('alert');
    expect(alert.textContent).toContain('生成正文失败');
    // 原因要能查到，否则用户只知道「失败了」。
    expect(alert.getAttribute('title')).toContain('HTTP 500');
    // 失败绝不能配那颗表示「还在跑」的点。
    expect(container.querySelector('.dot-busy')).toBeNull();
    expect(container.querySelector('.dot-error')).not.toBeNull();
  });

  it('正在跑时才用跳动的点', () => {
    const { container } = renderLine(op({ status: 'running', label: '生成正文' }));

    expect(screen.getByText(/生成正文/)).toBeTruthy();
    expect(container.querySelector('.dot-busy')).not.toBeNull();
    expect(container.querySelector('.dot-error')).toBeNull();
    // 跑着不是错误，不该抢占无障碍的 alert 通道。
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('正在取消单独说，不显示成还在生成', () => {
    // 「正在取消」与「正在生成」对用户是两件事：一个在收尾，一个在产出。
    renderLine(op({ status: 'cancelling', label: '生成正文' }));
    expect(screen.getByText(/正在取消/)).toBeTruthy();
  });

  it('空闲时这一格什么都不显示', () => {
    const { container } = renderLine(op());
    expect(container.querySelector('.dot-busy')).toBeNull();
    expect(container.querySelector('.dot-error')).toBeNull();
  });
});
