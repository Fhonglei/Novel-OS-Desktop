/**
 * 章节为中心的联动状态。
 *
 * ## 这一层解决什么
 *
 * 「点一章，相关内容都出现」的难点不是让内容出现，而是切章时**什么被保留**。
 * 所以这里同时持有四件事：
 *   activeChapterId   编辑中的那一章（双击/回车打开，固定住）
 *   previewChapterId  预览中的那一章（单击，下一次单击替换它）
 *   context           聚合结果，所有面板订阅同一份，不各自拉数据
 *   pinnedContext     AI 上下文是否被钉住，钉住则不跟随切章
 *
 * ## 切章时序，乐观更新那一步不能省
 *
 * 点击到内容出现之间若有 200ms 空白，这个高频功能会感觉很卡。所以：
 *   1. flush 待保存内容 → 失败则拦住切换并提示，绝不静默丢字
 *   2. abort 上一次 context 请求
 *   3. 立即更新选中态（乐观更新，让点击立刻有反应）
 *   4. 拉 context，各面板显示骨架屏而不是空白
 *   5. 恢复该章的光标与滚动位置
 */

import {
  createContext, useCallback, useContext, useEffect, useMemo, useRef, useState,
} from 'react';

import { fetchChapterContext } from '@/services/chapterContextClient';
import { persistCursor, readCursors } from '@/features/chapter/cursorStorage';
import type { ChapterContextResponse } from '@/features/chapter/chapterContextTypes';

/** 每章的编辑位置。切回来要落在离开时的地方。 */
export interface ChapterCursor {
  selectionStart: number;
  selectionEnd: number;
  scrollTop: number;
  pageScrollTop?: number;
}

/**
 * 待保存内容的 flush 回调。
 *
 * 由手稿区注册。返回 false 表示保存失败——此时必须拦住切章，
 * 否则用户刚写的字会随着切换消失。
 */
export type FlushHandler = () => Promise<boolean>;

export interface ChapterContextValue {
  /** 编辑中的章节。空串表示没有。 */
  activeChapterId: string;
  /** 预览中的章节。空串表示没有。 */
  previewChapterId: string;
  /** 当前在纸上显示的章节：预览优先于编辑。 */
  displayChapterId: string;
  /** 是否处于预览态（纸只读）。 */
  isPreview: boolean;
  /**
   * AI 实际使用的聚合上下文。
   *
   * 与 `context` 分开：`context` 跟着纸面显示章走，锁定后仍会继续更新；
   * 这里在锁定期间保留钉住那一章的完整快照，避免出现「章号还是旧的、
   * 内容却已经换成新章」的混合状态。
   */
  aiContext: ChapterContextResponse | null;
  context: ChapterContextResponse | null;
  contextLoading: boolean;
  contextError: string | null;

  /** 单击 = 预览。 */
  preview: (chapterId: string) => void;
  /**
   * 双击 / 回车 = 打开编辑，固定住。传空串表示离开当前章、不打开任何章
   * （切项目、清空选择走这条）。
   *
   * 返回 false 表示**没有切过去**：待保存内容落盘失败，已停在原处。调用方
   * 若还要连带改别的选中态（例如切项目要一并换 project_id），必须看这个
   * 返回值——项目换过去而章节留在旧项目，手稿会拿别的项目的正文当这一章。
   * 异步导航可传 isCurrent，在保存完成后再次确认原来的跳转意图仍有效。
   */
  open: (chapterId: string, isCurrent?: () => boolean) => Promise<boolean>;
  /** 退出预览，回到刚才编辑的那一章。 */
  cancelPreview: () => void;

  /** AI 上下文是否被钉住。钉住后切章不再跟随。 */
  pinned: boolean;
  togglePinned: () => void;
  /** AI 实际使用的章节：钉住时是钉住那一刻的章，否则跟随当前章。 */
  contextChapterId: string;

  /** 手稿区注册 flush 回调。返回注销函数。 */
  registerFlush: (handler: FlushHandler) => () => void;
  /** 离开写作工作区前保存，保持章节选择与光标记录。 */
  prepareToLeave: () => Promise<boolean>;
  /** 切章被拦住时的中文提示。 */
  switchBlockedReason: string | null;
  clearSwitchBlocked: () => void;

  /** 光标与滚动位置。 */
  rememberCursor: (chapterId: string, cursor: ChapterCursor) => void;
  recallCursor: (chapterId: string) => ChapterCursor | null;

  /** 聚合数据变了之后重新拉一次（新建章节、改标题后）。 */
  refresh: () => Promise<void>;
}

const ChapterContextStore = createContext<ChapterContextValue | null>(null);

export function useChapterContext(): ChapterContextValue {
  const value = useContext(ChapterContextStore);
  if (value === null) {
    throw new Error('useChapterContext 必须在 ChapterContextProvider 内部使用。');
  }
  return value;
}

/**
 * 拿得到就用，拿不到返回 null。
 *
 * 给「两个地方都渲染、只有一处在 Provider 里」的部件用——目前只有顶栏：
 * 工作区那份挂在 Provider 内（需要走 `open()` 才能 flush 掉待保存的字），
 * 首页那份挂在外面（那里没有手稿区，没有待保存内容可言）。
 *
 * 不要拿它当「懒得包 Provider」的后门：真正需要联动的部件缺了 Provider
 * 应该直接报错，那是接线错误，静默降级会让缺陷藏到很晚。
 */
export function useOptionalChapterContext(): ChapterContextValue | null {
  return useContext(ChapterContextStore);
}

interface ProviderProps {
  /** 由 App 持有的选中章节。Provider 不存第二份真相。 */
  chapterId: string;
  /** 当前项目作用域。传入后拒绝把其他项目的章节上下文当作本项目数据。 */
  projectId?: string;
  onChapterIdChange: (chapterId: string) => void;
  children: React.ReactNode;
}

export function ChapterContextProvider({ chapterId, projectId, onChapterIdChange, children }: ProviderProps) {
  const [previewChapterId, setPreviewChapterId] = useState('');
  const [context, setContext] = useState<ChapterContextResponse | null>(null);
  const [contextLoading, setContextLoading] = useState(false);
  const [contextError, setContextError] = useState<string | null>(null);
  const [pinned, setPinned] = useState(false);
  const [pinnedChapterId, setPinnedChapterId] = useState('');
  /** 锁定期间给 AI 使用的上下文快照；显示章的读取不会覆盖它。 */
  const [pinnedContext, setPinnedContext] = useState<ChapterContextResponse | null>(null);
  const [switchBlockedReason, setSwitchBlockedReason] = useState<string | null>(null);

  const flushRef = useRef<FlushHandler | null>(null);
  const [initialCursors] = useState(readCursors);
  const cursorsRef = useRef(initialCursors);
  const abortRef = useRef<AbortController | null>(null);
  const pinnedAbortRef = useRef<AbortController | null>(null);
  const pinnedRequestRef = useRef(0);
  const projectScope = projectId ?? '';

  const displayChapterId = previewChapterId || chapterId;

  /** 测试替身和旧调用方可能没有 projectId；生产壳传入后才启用项目隔离。 */
  const belongsToProject = useCallback((candidate: ChapterContextResponse) => (
    projectScope === '' || candidate.identity.project_id === projectScope
  ), [projectScope]);

  /** 项目换了以后，旧项目的预览、锁定快照和请求都不能继续存活。 */
  const previousProjectRef = useRef(projectScope);
  useEffect(() => {
    if (previousProjectRef.current === projectScope) return;
    previousProjectRef.current = projectScope;
    abortRef.current?.abort();
    pinnedAbortRef.current?.abort();
    pinnedRequestRef.current += 1;
    setPreviewChapterId('');
    setPinned(false);
    setPinnedChapterId('');
    setPinnedContext(null);
    setContext(null);
    setContextError(null);
    setContextLoading(false);
  }, [projectScope]);

  /**
   * 拉聚合上下文。
   *
   * 每次都先 abort 上一个请求：切章切得快时先发的请求可能后回来，
   * 把上一章的数据画到新章节下。这是本轮明确要防的竞态。
   */
  const load = useCallback(async (targetId: string) => {
    abortRef.current?.abort();
    if (!targetId) {
      abortRef.current = null;
      setContext(null);
      setContextError(null);
      setContextLoading(false);
      return;
    }
    const controller = new AbortController();
    abortRef.current = controller;
    setContextLoading(true);
    setContextError(null);
    // 同章刷新可以保留已读内容；换章时旧章的设定不能冒充当前上下文。
    setContext(previous => previous?.identity.chapter_id === targetId ? previous : null);
    try {
      const loaded = await fetchChapterContext(targetId, controller.signal);
      if (controller.signal.aborted) return;
      if (!belongsToProject(loaded)) return;
      setContext(loaded);
    } catch (caught) {
      if (controller.signal.aborted) return;
      // 被取消的请求不是错误，不要报给用户。
      if (caught instanceof DOMException && caught.name === 'AbortError') return;
      setContextError(caught instanceof Error ? caught.message : '读取本章相关内容失败。');
    } finally {
      if (!controller.signal.aborted) setContextLoading(false);
    }
  }, [belongsToProject]);

  useEffect(() => {
    void load(displayChapterId);
    // 卸载时 abort，避免组件走了请求还在跑。
    return () => abortRef.current?.abort();
  }, [displayChapterId, load]);

  /**
   * 锁定时单独读取被钉住的章节。
   *
   * 显示章的请求在切章时会被取消；如果用户恰好在那一刻锁定，不能依赖
   * 那个请求把快照送回来，否则 AI 坞会一直拿到 null。这里用独立控制器
   * 保证被钉住的读取不受显示章切换影响，且每次重新锁定都有新的序号。
   */
  useEffect(() => {
    pinnedAbortRef.current?.abort();
    const target = pinned && pinnedChapterId ? pinnedChapterId : '';
    if (!target || pinnedContext?.identity.chapter_id === target) {
      pinnedAbortRef.current = null;
      return;
    }
    const controller = new AbortController();
    const request = ++pinnedRequestRef.current;
    pinnedAbortRef.current = controller;
    void fetchChapterContext(target, controller.signal).then(loaded => {
      if (controller.signal.aborted || request !== pinnedRequestRef.current) return;
      if (loaded.identity.chapter_id !== target) return;
      if (!belongsToProject(loaded)) return;
      setPinnedContext(loaded);
    }).catch(caught => {
      if (controller.signal.aborted || request !== pinnedRequestRef.current) return;
      // 锁定章暂时读不到时保留 null；不能拿显示章的内容冒充它。
      // 错误由显示章的 contextError 通路呈现，AI 坞只会显示未加载状态。
      void caught;
    }).finally(() => {
      if (pinnedAbortRef.current === controller) pinnedAbortRef.current = null;
    });
    return () => controller.abort();
  }, [belongsToProject, pinned, pinnedChapterId, pinnedContext]);

  /** 切章前把待保存内容落盘。失败返回 false，调用方必须拦住切换。 */
  const flush = useCallback(async (): Promise<boolean> => {
    const handler = flushRef.current;
    if (handler === null) return true;
    return handler();
  }, []);

  const prepareToLeave = useCallback(async () => {
    const saved = await flush();
    setSwitchBlockedReason(saved ? null : '当前章节的草稿没保存成功，已停在这一章。请先处理保存失败再离开。');
    return saved;
  }, [flush]);

  const preview = useCallback((next: string) => {
    // 预览不动编辑态，也不需要 flush：纸上正在编辑的那一章还在，
    // 预览只是临时把纸换成只读的另一章。
    if (next === chapterId) {
      setPreviewChapterId('');
      return;
    }
    setPreviewChapterId(next);
  }, [chapterId]);

  const open = useCallback(async (next: string, isCurrent?: () => boolean): Promise<boolean> => {
    if (isCurrent?.() === false) return false;
    if (next === chapterId) {
      setPreviewChapterId('');
      return true;
    }
    const saved = await flush();
    // 外部导航在等保存时可能已经换了项目；过期意图不能再写回章节选择。
    if (isCurrent?.() === false) return false;
    if (!saved) {
      setSwitchBlockedReason('当前章节的草稿没保存成功，已停在这一章。请先处理保存失败再切换。');
      return false;
    }
    setSwitchBlockedReason(null);
    setPreviewChapterId('');
    // 乐观更新：立刻交出新的 chapterId，树高亮与顶栏同一帧就变。
    onChapterIdChange(next);
    return true;
  }, [chapterId, flush, onChapterIdChange]);

  const cancelPreview = useCallback(() => setPreviewChapterId(''), []);

  const togglePinned = useCallback(() => {
    const next = !pinned;
    // 钉住的那一刻记下是哪一章及其已读快照；解锁后回到跟随。
    setPinned(next);
    setPinnedChapterId(next ? displayChapterId : '');
    setPinnedContext(
      next && context?.identity.chapter_id === displayChapterId ? context : null,
    );
  }, [context, displayChapterId, pinned]);

  /*
   * 钉住时如果当下仍在读取，`togglePinned()` 只能先记下 null；同一个显示章
   * 的请求完成后再把它补进快照。切到别章时 identity 不匹配，因此不会覆盖
   * 已钉住的内容。
   */
  useEffect(() => {
    if (!pinned || !pinnedChapterId) return;
    // 只补齐「锁定瞬间尚未读完」的快照；已经锁定的内容不能因再次预览/刷新
    // 同一章而悄悄换版本。
    if (pinnedContext === null && context?.identity.chapter_id === pinnedChapterId) {
      setPinnedContext(context);
    }
  }, [context, pinned, pinnedChapterId, pinnedContext]);

  const registerFlush = useCallback((handler: FlushHandler) => {
    flushRef.current = handler;
    return () => {
      if (flushRef.current === handler) flushRef.current = null;
    };
  }, []);

  const rememberCursor = useCallback((id: string, cursor: ChapterCursor) => {
    if (!id) return;
    persistCursor(cursorsRef.current, id, cursor);
  }, []);

  const recallCursor = useCallback(
    (id: string) => cursorsRef.current.get(id) ?? null,
    [],
  );

  const refresh = useCallback(() => load(displayChapterId), [displayChapterId, load]);

  // 在项目切换提交到 React 的第一帧，清理 effect 还没执行；这里也做同步
  // 作用域校验，避免旧项目的快照短暂泄漏给 AI 或右栏。
  const displayContext = context?.identity.chapter_id === displayChapterId
    && belongsToProject(context) ? context : null;
  const pinnedScopeValid = Boolean(
    pinned && pinnedChapterId && (
      (pinnedContext !== null && pinnedContext.identity.chapter_id === pinnedChapterId
        && belongsToProject(pinnedContext))
      || (pinnedContext === null && context?.identity.chapter_id === pinnedChapterId
        && belongsToProject(context))
    ),
  );

  const value = useMemo<ChapterContextValue>(() => ({
    activeChapterId: chapterId,
    previewChapterId,
    displayChapterId,
    isPreview: previewChapterId !== '' && previewChapterId !== chapterId,
    aiContext: pinned
      ? pinnedScopeValid ? pinnedContext : null
      : displayContext,
    context: displayContext,
    contextLoading,
    contextError,
    preview,
    open,
    cancelPreview,
    // 锁定按钮的状态反映用户动作；快照尚未加载时也必须显示「已锁定」。
    pinned,
    togglePinned,
    /*
     * 锁定时只认锁住的那一章，与快照读没读到无关。
     *
     * 曾经这里也看 `pinnedScopeValid`：锁定第 3 章后切到第 9 章，若第 3 章那次
     * 上下文请求失败（sidecar 抖一下），判据为 false 就回落到 `displayChapterId`
     * ——而这个值正是发给后端的 `chapter_id`，也是选区归属的比对基准。于是 AI
     * 打向纸面这一章，锁按钮却仍写着「已锁定」，且这条 effect 失败后不重试，
     * 状态是粘住的。快照缺失只该让 `aiContext` 为 null（坞里显示未加载），
     * 不该悄悄换掉目标章。
     */
    contextChapterId: pinned && pinnedChapterId ? pinnedChapterId : displayChapterId,
    registerFlush,
    prepareToLeave,
    switchBlockedReason,
    clearSwitchBlocked: () => setSwitchBlockedReason(null),
    rememberCursor,
    recallCursor,
    refresh,
  }), [
    chapterId, previewChapterId, displayChapterId, context, contextLoading, contextError,
    belongsToProject, displayContext, pinnedContext, pinnedScopeValid, preview, open,
    cancelPreview, pinned, togglePinned, pinnedChapterId, registerFlush, prepareToLeave,
    switchBlockedReason, rememberCursor, recallCursor, refresh,
  ]);

  return <ChapterContextStore.Provider value={value}>
    {children}
  </ChapterContextStore.Provider>;
}
