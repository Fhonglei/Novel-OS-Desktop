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
import type { ChapterContextResponse } from '@/features/chapter/chapterContextTypes';

/** 每章的编辑位置。切回来要落在离开时的地方。 */
export interface ChapterCursor {
  selectionStart: number;
  selectionEnd: number;
  scrollTop: number;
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
  context: ChapterContextResponse | null;
  contextLoading: boolean;
  contextError: string | null;

  /** 单击 = 预览。 */
  preview: (chapterId: string) => void;
  /** 双击 / 回车 = 打开编辑，固定住。 */
  open: (chapterId: string) => Promise<void>;
  /** 退出预览，回到刚才编辑的那一章。 */
  cancelPreview: () => void;

  /** AI 上下文是否被钉住。钉住后切章不再跟随。 */
  pinned: boolean;
  togglePinned: () => void;
  /** AI 实际使用的章节：钉住时是钉住那一刻的章，否则跟随当前章。 */
  contextChapterId: string;

  /** 手稿区注册 flush 回调。返回注销函数。 */
  registerFlush: (handler: FlushHandler) => () => void;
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

interface ProviderProps {
  /** 由 App 持有的选中章节。Provider 不存第二份真相。 */
  chapterId: string;
  onChapterIdChange: (chapterId: string) => void;
  children: React.ReactNode;
}

export function ChapterContextProvider({ chapterId, onChapterIdChange, children }: ProviderProps) {
  const [previewChapterId, setPreviewChapterId] = useState('');
  const [context, setContext] = useState<ChapterContextResponse | null>(null);
  const [contextLoading, setContextLoading] = useState(false);
  const [contextError, setContextError] = useState<string | null>(null);
  const [pinned, setPinned] = useState(false);
  const [pinnedChapterId, setPinnedChapterId] = useState('');
  const [switchBlockedReason, setSwitchBlockedReason] = useState<string | null>(null);

  const flushRef = useRef<FlushHandler | null>(null);
  const cursorsRef = useRef<Map<string, ChapterCursor>>(new Map());
  const abortRef = useRef<AbortController | null>(null);

  const displayChapterId = previewChapterId || chapterId;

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
    try {
      const loaded = await fetchChapterContext(targetId, controller.signal);
      if (controller.signal.aborted) return;
      setContext(loaded);
    } catch (caught) {
      if (controller.signal.aborted) return;
      // 被取消的请求不是错误，不要报给用户。
      if (caught instanceof DOMException && caught.name === 'AbortError') return;
      // 不清 context：上一章的数据仍比空白有用，错误单独说。
      setContextError(caught instanceof Error ? caught.message : '读取本章相关内容失败。');
    } finally {
      if (!controller.signal.aborted) setContextLoading(false);
    }
  }, []);

  useEffect(() => {
    void load(displayChapterId);
    // 卸载时 abort，避免组件走了请求还在跑。
    return () => abortRef.current?.abort();
  }, [displayChapterId, load]);

  /** 切章前把待保存内容落盘。失败返回 false，调用方必须拦住切换。 */
  const flush = useCallback(async (): Promise<boolean> => {
    const handler = flushRef.current;
    if (handler === null) return true;
    return handler();
  }, []);

  const preview = useCallback((next: string) => {
    // 预览不动编辑态，也不需要 flush：纸上正在编辑的那一章还在，
    // 预览只是临时把纸换成只读的另一章。
    if (next === chapterId) {
      setPreviewChapterId('');
      return;
    }
    setPreviewChapterId(next);
  }, [chapterId]);

  const open = useCallback(async (next: string) => {
    if (next === chapterId) {
      setPreviewChapterId('');
      return;
    }
    const saved = await flush();
    if (!saved) {
      setSwitchBlockedReason('当前章节的草稿没保存成功，已停在这一章。请先处理保存失败再切换。');
      return;
    }
    setSwitchBlockedReason(null);
    setPreviewChapterId('');
    // 乐观更新：立刻交出新的 chapterId，树高亮与顶栏同一帧就变。
    onChapterIdChange(next);
  }, [chapterId, flush, onChapterIdChange]);

  const cancelPreview = useCallback(() => setPreviewChapterId(''), []);

  const togglePinned = useCallback(() => {
    setPinned(current => {
      const next = !current;
      // 钉住的那一刻记下是哪一章；解锁后回到跟随。
      setPinnedChapterId(next ? displayChapterId : '');
      return next;
    });
  }, [displayChapterId]);

  const registerFlush = useCallback((handler: FlushHandler) => {
    flushRef.current = handler;
    return () => {
      if (flushRef.current === handler) flushRef.current = null;
    };
  }, []);

  const rememberCursor = useCallback((id: string, cursor: ChapterCursor) => {
    if (!id) return;
    cursorsRef.current.set(id, cursor);
  }, []);

  const recallCursor = useCallback(
    (id: string) => cursorsRef.current.get(id) ?? null,
    [],
  );

  const refresh = useCallback(() => load(displayChapterId), [displayChapterId, load]);

  const value = useMemo<ChapterContextValue>(() => ({
    activeChapterId: chapterId,
    previewChapterId,
    displayChapterId,
    isPreview: previewChapterId !== '' && previewChapterId !== chapterId,
    context,
    contextLoading,
    contextError,
    preview,
    open,
    cancelPreview,
    pinned,
    togglePinned,
    contextChapterId: pinned && pinnedChapterId ? pinnedChapterId : displayChapterId,
    registerFlush,
    switchBlockedReason,
    clearSwitchBlocked: () => setSwitchBlockedReason(null),
    rememberCursor,
    recallCursor,
    refresh,
  }), [
    chapterId, previewChapterId, displayChapterId, context, contextLoading, contextError,
    preview, open, cancelPreview, pinned, togglePinned, pinnedChapterId,
    registerFlush, switchBlockedReason, rememberCursor, recallCursor, refresh,
  ]);

  return <ChapterContextStore.Provider value={value}>
    {children}
  </ChapterContextStore.Provider>;
}
