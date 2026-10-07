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
import { saveStatusText } from '@/features/manuscript/saveStatusText';
import type { OperationState } from '@/types/ui';

interface Props {
  /** 当前草稿字数。由手稿用 `countWords` 上报，与后端 `count_chinese_words` 同口径。 */
  draftWords: number;
  /** 今日新增字数。取不到时为 null，显示为暂不可用而不是 0。 */
  todayDelta: number | null;
  /**
   * 是否显示字数（设置 · 编辑器 · 显示 · 当前字数）。
   *
   * 只藏「本章 N 字 / 目标 M」这一段，不藏「今日 +N」：关掉字数的人想躲的是
   * 「离目标还差多少」那种压力，而今日增量是产量记录，两回事。
   */
  showWordCount?: boolean;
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
  /**
   * 窄窗口（1280px 以下）下开关 AI 坞抽屉。
   *
   * 只有那种宽度才传：那时右坞不在栅格里，屏幕上既没有坞也没有折叠图标带，
   * 不给一个常驻入口的话「坞在哪」只剩 Ctrl+J 与命令面板两条看不见的路。
   * 宽屏不传——图标带就在屏幕右边，再加一个是重复入口。
   */
  dockToggle?: { open: boolean; onToggle: () => void };
}

export function StatusLine({
  draftWords, todayDelta, showWordCount = true, saveState, savedAt, saveError,
  operation, pendingCount, onOpenConsole, onOpenContext, onJumpToPending, onToggleFocus,
  dockToggle,
}: Props) {
  const chapter = useChapterContext();
  const identity = chapter.context?.identity ?? null;
  const hasChapter = chapter.displayChapterId !== '';

  return <footer className="status-line" aria-label="状态">
    {hasChapter && <>
      {showWordCount && <span className="tabular">
        本章 {draftWords.toLocaleString('zh-CN')} 字
        {/*
          本章设过就显示本章的；没设过显示作品默认并注明，两者分得清（迁移 027）。
          绝不拿当前字数冒充目标：「本章 2340 / 目标 2340」会让人以为写完了。
        */}
        {identity?.target_words != null
          ? ` / 目标 ${identity.target_words.toLocaleString('zh-CN')}`
          : identity?.default_target_words != null
            && ` / 目标 ${identity.default_target_words.toLocaleString('zh-CN')}（作品默认）`}
      </span>}
      <span className="tabular">
        今日 {todayDelta === null ? '暂不可用' : `+${todayDelta.toLocaleString('zh-CN')}`}
      </span>
      <span
        className={saveState === 'failed' ? 'op-error' : undefined}
        role={saveState === 'failed' ? 'alert' : 'status'}
        aria-live="polite"
        title={saveError ?? undefined}
      >{saveStatusText(saveState, savedAt, saveError)}</span>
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

    {/*
      正在跑 / 跑失败要分开说。原来这里三态共用一个转圈的点加 `operation.label`，
      于是任务失败后底部写的还是「正在生成正文」配一颗跳动的点——用户以为还在跑，
      实际早停了。失败是本行唯一需要用户动作的状态，用报警色并把原因挂在 title 上。
    */}
    {operation.status === 'error' && <span className="op-error" role="alert" title={operation.error ?? undefined}>
      <span className="dot dot-error" aria-hidden="true" />
      {' '}{operation.label === null ? '上一个操作失败' : `${operation.label}失败`}
    </span>}

    {(operation.status === 'running' || operation.status === 'cancelling') && <span aria-live="polite">
      <span className="dot dot-busy is-live" aria-hidden="true" />
      {' '}{operation.status === 'cancelling' ? '正在取消' : operation.label ?? '正在运行'}
    </span>}

    {/*
      这三个钮**刻意留在 `.btn-quiet`**，没跟着全局统一到 `.btn` 那套：
      `shell.css` 把 `.status-line button` 显式压到 20px，而 `.btn` 是 34px——
      换过去会把这条底栏撑到近两倍高。设计稿里也没有状态线可参照
      （它是改版时把整块控制台降级成一条线的产物，见 shell.css 那段注释）。
    */}
    {/* 窄窗口专属：坞的常驻入口。aria-pressed 说出它现在是开还是关。 */}
    {dockToggle !== undefined && <button
      type="button"
      className="btn-quiet"
      aria-pressed={dockToggle.open}
      onClick={dockToggle.onToggle}
      title="AI 编辑部面板（Ctrl+J）"
    >AI 坞</button>}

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
