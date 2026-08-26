/**
 * 覆盖层容器。
 *
 * 所有从中栏标签移出来的界面都在这里显示：向导、Prompt 编辑器、
 * 写作手法参考、文风档案、修订记录、Canon 确认、导出与还原点、
 * 设定、上下文明细、运行日志。
 *
 * 手稿在底下继续存在——覆盖层关掉就回到原来那一段，不需要重新找章节。
 */

import { useEffect, useRef } from 'react';

import { OVERLAY_TITLES, type OverlayView } from '@/types/ui';

interface Props {
  view: OverlayView | null;
  onClose: () => void;
  /** is-wide 给设置与设定这类两栏内容，is-narrow 给单栏表单。 */
  width?: 'narrow' | 'default' | 'wide';
  children: React.ReactNode;
}

export function OverlayHost({ view, onClose, width = 'default', children }: Props) {
  const panelRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (view === null) return;
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') onClose();
    }
    window.addEventListener('keydown', handleKeyDown);
    // 打开时把焦点移进面板，否则键盘用户还留在下面的手稿里。
    panelRef.current?.focus();
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [view, onClose]);

  if (view === null) return null;

  const widthClass = width === 'wide' ? 'is-wide' : width === 'narrow' ? 'is-narrow' : '';

  return <div
    className="overlay-backdrop"
    role="presentation"
    onPointerDown={event => { if (event.target === event.currentTarget) onClose(); }}
  >
    <div
      className={`overlay-panel ${widthClass}`}
      role="dialog"
      aria-modal="true"
      aria-label={OVERLAY_TITLES[view]}
      tabIndex={-1}
      ref={panelRef}
    >
      <div className="overlay-head">
        <h2>{OVERLAY_TITLES[view]}</h2>
        <button type="button" className="btn-icon" aria-label="关闭" onClick={onClose}>×</button>
      </div>
      <div className="overlay-body">{children}</div>
    </div>
  </div>;
}
