import { useEffect, useRef } from 'react';

/** 收起侧栏保留输入，保存和取消仍由原表单处理。 */
export function ModelEditorDrawer({ children, onClose, disabled }: {
  children: React.ReactNode; onClose: () => void; disabled: boolean;
}) {
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    panel.current?.focus();
    return () => { if (previous?.isConnected) previous.focus(); };
  }, []);
  return <div className="model-editor-backdrop" onPointerDown={event => event.stopPropagation()}>
    <div className="model-editor-drawer" role="dialog" aria-modal="true" aria-label="模型配置表单"
      tabIndex={-1} ref={panel} onKeyDown={event => {
        if (event.key === 'Escape') {
          event.preventDefault(); event.stopPropagation();
          if (!disabled) onClose();
        }
        if (event.key !== 'Tab') return;
        const controls = [...event.currentTarget.querySelectorAll<HTMLElement>(
          'button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), summary, [tabindex="0"]',
        )];
        const first = controls[0], last = controls.at(-1);
        if (!first || !last) { event.preventDefault(); panel.current?.focus(); }
        else if (event.shiftKey && (document.activeElement === first || document.activeElement === panel.current)) {
          event.preventDefault(); last.focus();
        } else if (!event.shiftKey && (document.activeElement === last || document.activeElement === panel.current)) {
          event.preventDefault(); first.focus();
        }
      }}>
      <div className="model-editor-toolbar"><span>模型配置 · 对所有作品生效</span>
        <button type="button" className="btn small" disabled={disabled} onClick={onClose}>收起表单</button>
      </div>
      {children}
    </div>
  </div>;
}
