/**
 * 上下文条。
 *
 * 输入框上方常驻一行。切章时跟随变化，点锁定则钉住不再跟随。
 *
 * ## 为什么这里只显示「你引用的」
 *
 * 「实际注入的」是另一件事，它在上下文明细覆盖层里，因为它有十类、
 * 有顺序、有排除原因、有截断告警——一行放不下。但这一行必须给出入口，
 * 否则用户永远不会知道自己引用的和实际进去的可能不一样。
 */

import { useChapterContext } from '@/features/chapter/ChapterContextProvider';

interface Props {
  onOpenDetail: () => void;
}

export function ContextBar({ onOpenDetail }: Props) {
  const chapter = useChapterContext();
  const identity = chapter.aiContext?.identity ?? null;

  return <div className="context-bar">
    <span className="context-bar-label">上下文</span>

    {identity === null
      ? <span className="hint">没有选中章节</span>
      : <span className="mention-chip">
          @第 {identity.chapter_number} 章
        </span>}

    <button
      type="button"
      className={`context-lock ${chapter.pinned ? 'is-locked' : ''}`}
      aria-pressed={chapter.pinned}
      title={chapter.pinned
        ? '已钉住：切章时上下文不再跟随'
        : '钉住后切换章节，这里引用的章节不变'}
      onClick={chapter.togglePinned}
    >{chapter.pinned ? '已锁定' : '锁定'}</button>

    {/*
      刻意留在 `.btn-quiet`，没跟着全局统一到 `.btn` 那套：下面的内联样式
      已经把它压到 20px（这条是上下文摘要行，不是动作区），而 `.btn` 是 34px、
      `.btn small` 是 29px，套上去就得靠内联样式逐条覆盖掉，等于两套打架。
    */}
    <button
      type="button"
      className="btn-quiet"
      style={{ minHeight: 20, padding: '1px 6px', fontSize: 'var(--fs-1)' }}
      onClick={onOpenDetail}
    >实际注入了什么</button>
  </div>;
}
