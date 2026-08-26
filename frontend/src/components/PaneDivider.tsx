/**
 * 三栏之间的拖拽分隔条（规格 18.1「三栏宽度可拖拽」）。
 *
 * 无障碍要求（规格 18.6「键盘可达，焦点可见」）：
 * 分隔条自己就是 role="separator" 的可聚焦控件，方向键按步长调宽，
 * 这是拖拽的键盘替代路径。焦点样式由 global.css 的 :focus-visible 提供，
 * 不允许用 outline:none 抹掉。
 */

import { useCallback, useEffect, useRef } from 'react';

import { rangeOf } from '@/hooks/usePersistentLayout';
import type { SidePane } from '@/types/layout';

interface PaneDividerProps {
  pane: SidePane;
  width: number;
  label: string;
  /** 显式 Grid 列，避免侧栏折叠导致条件渲染时触发自动流水线错位。 */
  gridColumn: number;
  onResize: (width: number) => void;
  onNudge: (direction: -1 | 1) => void;
}

export function PaneDivider({ pane, width, label, gridColumn, onResize, onNudge }: PaneDividerProps) {
  const dragging = useRef(false);
  /** 按下时记录起点，拖拽期间只按位移增量算宽度，避免受栏内滚动影响。 */
  const origin = useRef({ pointer: 0, width: 0 });

  const stopDragging = useCallback(() => {
    dragging.current = false;
  }, []);

  useEffect(() => {
    function handleMove(event: PointerEvent) {
      if (!dragging.current) {
        return;
      }
      const delta = event.clientX - origin.current.pointer;
      // 左栏向右拖变宽，右栏相反：右栏的分隔条在它左侧。
      const signed = pane === 'left' ? delta : -delta;
      onResize(origin.current.width + signed);
    }
    window.addEventListener('pointermove', handleMove);
    window.addEventListener('pointerup', stopDragging);
    window.addEventListener('pointercancel', stopDragging);
    return () => {
      // 卸载时一定要摘监听，否则切换视图后还在跟着鼠标改宽度。
      window.removeEventListener('pointermove', handleMove);
      window.removeEventListener('pointerup', stopDragging);
      window.removeEventListener('pointercancel', stopDragging);
    };
  }, [onResize, pane, stopDragging]);

  function handleKeyDown(event: React.KeyboardEvent<HTMLDivElement>) {
    if (event.key === 'ArrowLeft') {
      event.preventDefault();
      onNudge(pane === 'left' ? -1 : 1);
    } else if (event.key === 'ArrowRight') {
      event.preventDefault();
      onNudge(pane === 'left' ? 1 : -1);
    }
  }

  const range = rangeOf(pane);
  return <div
    className="pane-divider"
    style={{ gridColumn }}
    role="separator"
    tabIndex={0}
    aria-orientation="vertical"
    aria-label={label}
    aria-valuenow={width}
    aria-valuemin={range.min}
    aria-valuemax={range.max}
    onPointerDown={event => {
      dragging.current = true;
      origin.current = { pointer: event.clientX, width };
      event.currentTarget.setPointerCapture?.(event.pointerId);
    }}
    onKeyDown={handleKeyDown}
  />;
}
