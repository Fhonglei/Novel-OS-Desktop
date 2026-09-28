/**
 * 命令面板（Ctrl+K）。
 *
 * 改版前中栏 9 个标签里有 6 个是配置与参考面：Prompt 编辑器、写作手法参考、
 * 文风档案、修订记录、Canon 变更确认、导出与还原点。它们是「偶尔要去一次
 * 的地方」，与手稿平级是错的。命令面板正是为这种东西存在的。
 */

import { useEffect, useMemo, useRef, useState } from 'react';

export interface Command {
  id: string;
  label: string;
  /** 分组名，用于在列表里分类显示。 */
  group: string;
  /** 快捷键提示。没有就不显示。 */
  hint?: string;
  run: () => void;
  /** 不可用时的中文原因。有值则不可点，并显示原因。 */
  disabledReason?: string;
}

interface Props {
  open: boolean;
  commands: Command[];
  onClose: () => void;
}

export function CommandPalette({ open, commands, onClose }: Props) {
  const [query, setQuery] = useState('');
  const [cursor, setCursor] = useState(0);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const paletteRef = useRef<HTMLDivElement | null>(null);

  // 每次打开都清空搜索：上次搜的词留着会让用户以为列表就这么短。
  useEffect(() => {
    if (open) { setQuery(''); setCursor(0); inputRef.current?.focus(); }
  }, [open]);

  // 命令面板位于其它浮层之上，必须独立拦截 Escape 与 Tab，避免事件落到底层浮层。
  useEffect(() => {
    if (!open) return;
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopImmediatePropagation();
        onClose();
        return;
      }
      if (event.key !== 'Tab') return;
      const palette = paletteRef.current;
      if (!palette) return;
      const controls = [...palette.querySelectorAll<HTMLElement>(
        'input:not(:disabled), button:not(:disabled), [tabindex="0"]',
      )];
      if (controls.length === 0) { event.preventDefault(); palette.focus(); return; }
      const first = controls[0]!;
      const last = controls.at(-1)!;
      if (event.shiftKey && (document.activeElement === first || !palette.contains(document.activeElement))) {
        event.preventDefault(); last.focus();
      } else if (!event.shiftKey && (document.activeElement === last || !palette.contains(document.activeElement))) {
        event.preventDefault(); first.focus();
      }
    }
    window.addEventListener('keydown', handleKeyDown, true);
    return () => window.removeEventListener('keydown', handleKeyDown, true);
  }, [open, onClose]);

  const matched = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (needle === '') return commands;
    return commands.filter(item =>
      item.label.toLowerCase().includes(needle) || item.group.toLowerCase().includes(needle));
  }, [commands, query]);

  useEffect(() => {
    // 过滤后光标可能越界。
    if (cursor >= matched.length) setCursor(matched.length === 0 ? 0 : matched.length - 1);
  }, [cursor, matched.length]);

  if (!open) return null;

  function runAt(index: number) {
    const item = matched[index];
    if (item === undefined || item.disabledReason !== undefined) return;
    onClose();
    item.run();
  }

  return <div
    className="palette-backdrop"
    role="presentation"
    onPointerDown={event => { if (event.target === event.currentTarget) onClose(); }}
  >
    <div ref={paletteRef} className="palette" role="dialog" aria-modal="true" aria-label="命令面板" tabIndex={-1}>
      <input
        ref={inputRef}
        value={query}
        aria-label="搜索命令"
        placeholder="搜索命令…"
        onChange={event => { setQuery(event.target.value); setCursor(0); }}
        onKeyDown={event => {
          if (event.key === 'Escape') { event.preventDefault(); onClose(); }
          if (event.key === 'ArrowDown') {
            event.preventDefault();
            setCursor(current => Math.min(matched.length - 1, current + 1));
          }
          if (event.key === 'ArrowUp') {
            event.preventDefault();
            setCursor(current => Math.max(0, current - 1));
          }
          if (event.key === 'Enter') { event.preventDefault(); runAt(cursor); }
        }}
      />
      <div className="palette-list">
        {matched.length === 0
          ? <p className="hint" style={{ padding: 'var(--s3)' }}>没有匹配的命令。</p>
          : matched.map((item, index) => <button
              key={item.id}
              type="button"
              className={`palette-item ${index === cursor ? 'is-cursor' : ''}`}
              disabled={item.disabledReason !== undefined}
              title={item.disabledReason}
              onMouseEnter={() => setCursor(index)}
              onClick={() => runAt(index)}
            >
              <span className="item-group">{item.group}</span>
              <span>{item.label}</span>
              {item.disabledReason !== undefined
                && <span className="item-key hint">暂不可用</span>}
              {item.hint !== undefined && item.disabledReason === undefined
                && <kbd className="item-key">{item.hint}</kbd>}
            </button>)}
      </div>
    </div>
  </div>;
}
