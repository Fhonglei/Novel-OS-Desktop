/**
 * 底部状态线。
 *
 * ## 为什么从一整块控制台降成一条线
 *
 * 改版前底部是可展开的控制台，默认展开，四个页签，常显「尚无运行日志」。
 * 它占着屏幕高度，内容却是空的。
 *
 * 写作时真正要反复确认的是字数与保存时间，所以这两件事上线；
 * 运行日志、后台任务、token 用量进覆盖层，从这条线上点进去。
 *
 * ## 字数要说更多
 *
 * 改版前只有「草稿 N 字」。现在：本章字数 / 目标字数 / 今日新增 / 已保存时间。
 * 目标字数没设置时不显示——不要拿一个默认值冒充用户设的目标。
 */

import { useChapterContext } from '@/features/chapter/ChapterContextProvider';
import type { SaveState } from '@/features/manuscript/useAutoSave';
import type { OperationState } from '@/types/ui';

interface Props {
  /** 当前草稿字数。去空白字符计——中文写作里「字数」指的是字。 */
  draftWords: number;
  /** 今日新增字数。取不到时为 null，显示为暂不可用而不是 0。 */
  todayDelta: number | null;
  saveState: SaveState;
  savedAt: string | null;
  saveError: string | null;
  operation: OperationState;
  /** 待确认项数量。为 0 时整个徽标不渲染。 */
  pendingCount: number;
  onOpenConsole: () => void;
  onOpenContext: () => void;
  /** 点待确认徽标跳到第一个待确认项。 */
  onJumpToPending: () => void;
  onToggleFocus: () => void;
}

/** 保存状态文案。五态各自不同，「改过没存」绝不能显示成「已保存」。 */
function saveText(state: SaveState, savedAt: string | null): string {
  if (state === 'saving') return '正在保存…';
  if (state === 'dirty') return '有改动，即将自动保存';
  if (state === 'failed') return '保存失败，内容仍在';
  if (state === 'saved') return savedAt !== null ? `已保存 ${savedAt}` : '已保存';
  return '与已保存内容一致';
}

export function StatusLine({
  draftWords, todayDelta, saveState, savedAt, saveError,
  operation, pendingCount, onOpenConsole, onOpenContext, onJumpToPending, onToggleFocus,
}: Props) {
  const chapter = useChapterContext();
  const identity = chapter.context?.identity ?? null;
  const hasChapter = chapter.displayChapterId !== '';

  return <footer className="status-line" aria-label="状态">
    {hasChapter && <>
      <span className="tabular">
        本章 {draftWords.toLocaleString('zh-CN')} 字
        {identity?.target_words != null && ` / 目标 ${identity.target_words.toLocaleString('zh-CN')}`}
      </span>
      <span className="tabular">
        今日 {todayDelta === null ? '暂不可用' : `+${todayDelta.toLocaleString('zh-CN')}`}
      </span>
      <span
        className={saveState === 'failed' ? 'op-error' : undefined}
        role={saveState === 'failed' ? 'alert' : 'status'}
        aria-live="polite"
        title={saveError ?? undefined}
      >{saveText(saveState, savedAt)}</span>
    </>}

    {!hasChapter && <span>没有打开的章节</span>}

    <span className="status-line-spacer" />

    {/* 切章被拦住时必须说出来，不能静默停在原地。 */}
    {chapter.switchBlockedReason !== null && <span className="op-error" role="alert">
      {chapter.switchBlockedReason}
      <button type="button" onClick={chapter.clearSwitchBlocked}>知道了</button>
    </span>}

    {/* 待确认不为 0 时是醒目徽标；为 0 时不显示。 */}
    {pendingCount > 0 && <button
      type="button"
      className="tag needs-badge"
      onClick={onJumpToPending}
    >{pendingCount} 项等你确认</button>}

    {operation.status !== 'idle' && <span aria-live="polite">
      <span className="dot dot-busy is-live" aria-hidden="true" />
      {' '}{operation.label ?? '正在运行'}
    </span>}

    <button type="button" className="btn-quiet" onClick={onOpenContext}>上下文</button>
    <button type="button" className="btn-quiet" onClick={onOpenConsole}>运行日志</button>
    <button
      type="button"
      className="btn-quiet"
      onClick={onToggleFocus}
      title="专注模式：只留手稿（Ctrl+Shift+F）"
    >专注</button>
  </footer>;
}
