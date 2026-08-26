import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { PaneDivider } from '@/components/PaneDivider';

describe('PaneDivider', () => {
  it('作为可聚焦 separator 提供方向键调整宽度', () => {
    const onResize = vi.fn();
    const onNudge = vi.fn();
    render(<PaneDivider pane="left" width={248} label="调整左栏宽度" gridColumn={2} onResize={onResize} onNudge={onNudge} />);
    const divider = screen.getByRole('separator', { name: '调整左栏宽度' });

    expect(divider.getAttribute('tabindex')).toBe('0');
    expect(divider.getAttribute('aria-valuenow')).toBe('248');
    fireEvent.keyDown(divider, { key: 'ArrowRight' });
    fireEvent.keyDown(divider, { key: 'ArrowLeft' });
    expect(onNudge).toHaveBeenNthCalledWith(1, 1);
    expect(onNudge).toHaveBeenNthCalledWith(2, -1);
  });

  it('用 Pointer Events 把左栏拖拽位移转为新宽度', () => {
    const onResize = vi.fn();
    render(<PaneDivider pane="left" width={248} label="调整左栏宽度" gridColumn={2} onResize={onResize} onNudge={vi.fn()} />);
    const divider = screen.getByRole('separator');
    fireEvent.pointerDown(divider, { pointerId: 1, clientX: 100 });
    fireEvent.pointerMove(window, { pointerId: 1, clientX: 140 });
    fireEvent.pointerUp(window, { pointerId: 1, clientX: 140 });
    expect(onResize).toHaveBeenCalledWith(288);
  });
});
