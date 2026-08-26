/**
 * 草稿自动保存。
 *
 * ## 为什么去掉「保存草稿」按钮
 *
 * 手动保存按钮持续制造焦虑：用户每写一段都要想一次「我存了吗」。
 * 而且它是全屏最显眼的彩色元素之一，抢了本该属于正文的注意力。
 *
 * 现在：空闲 1.2 秒自动存 + 失焦立即存 + Ctrl+S 保留给肌肉记忆。
 * 状态显示在底部状态线，不在纸上。
 *
 * ## 必须走既有草稿接口
 *
 * 不新增正文 localStorage。正文是项目数据，草稿接口已经在那儿了；
 * 在浏览器里存第二份会造出两个真相来源，而且导出项目时带不走。
 *
 * ## flush 是切章的前置条件
 *
 * 切章前必须把待保存内容落盘，失败就拦住切换。这个 hook 暴露 flush()，
 * 由 ChapterContextProvider 在切章时调用。
 */

import { useCallback, useEffect, useRef, useState } from 'react';

/** 空闲多久后自动保存。1.2 秒：够短不丢字，够长不会每敲一个字发一次。 */
export const AUTOSAVE_IDLE_MS = 1200;

export type SaveState = 'clean' | 'dirty' | 'saving' | 'saved' | 'failed';

export interface AutoSaveController {
  state: SaveState;
  /** 上次保存成功的本地时间，形如 14:32。 */
  savedAt: string | null;
  /** 保存失败的中文原因。 */
  error: string | null;
  /** 内容变化时调用。 */
  markDirty: () => void;
  /** 立即保存。切章、失焦、Ctrl+S 三条路径共用。返回是否成功。 */
  flush: () => Promise<boolean>;
  /** 载入新章节后重置状态，避免把上一章的「已保存」带过来。 */
  reset: () => void;
}

interface Options {
  /** 当前章节 id。空串表示没有可保存的对象。 */
  chapterId: string;
  /** 取当前待保存内容。用函数而不是值，避免闭包抓到旧内容。 */
  getContent: () => string;
  /** 真正的保存动作。 */
  save: (chapterId: string, content: string) => Promise<unknown>;
  /** 预览态不保存：纸是只读的，没有改动可言。 */
  disabled?: boolean;
}

export function useAutoSave({ chapterId, getContent, save, disabled = false }: Options): AutoSaveController {
  const [state, setState] = useState<SaveState>('clean');
  const [savedAt, setSavedAt] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const timerRef = useRef<number | null>(null);
  const savingRef = useRef(false);
  /** 保存进行中又有新改动时置位，落盘后再存一次，避免丢掉最后几个字。 */
  const dirtyDuringSaveRef = useRef(false);
  /** 已落盘的内容。与当前内容相同就不必再发请求。 */
  const savedContentRef = useRef('');

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const doSave = useCallback(async (): Promise<boolean> => {
    if (!chapterId || disabled) return true;
    const content = getContent();
    // 内容与已落盘的一致就不发请求。切章时这一条让「没改过」的章节
    // 不会白发一次 PUT。
    if (content === savedContentRef.current) return true;
    if (savingRef.current) {
      dirtyDuringSaveRef.current = true;
      return true;
    }
    savingRef.current = true;
    clearTimer();
    setState('saving');
    setError(null);
    try {
      await save(chapterId, content);
      savedContentRef.current = content;
      setSavedAt(new Date().toLocaleTimeString('zh-CN', {
        hour12: false, hour: '2-digit', minute: '2-digit',
      }));
      // 保存期间又改了的话，状态要回到 dirty 而不是 saved，
      // 并立刻再存一次——否则最后几个字会停在「已保存」的假象里。
      if (dirtyDuringSaveRef.current) {
        dirtyDuringSaveRef.current = false;
        setState('dirty');
        savingRef.current = false;
        return doSave();
      }
      setState('saved');
      return true;
    } catch (caught) {
      // 绝不回滚内容：请求失败时必须保留当前编辑状态。
      // 写作软件里最不能原谅的事就是弄丢用户刚写的字。
      setState('failed');
      setError(caught instanceof Error
        ? caught.message
        : '保存草稿失败，当前内容已保留，可重试。');
      return false;
    } finally {
      savingRef.current = false;
    }
  }, [chapterId, clearTimer, disabled, getContent, save]);

  const markDirty = useCallback(() => {
    if (!chapterId || disabled) return;
    setState(current => (current === 'saving' ? current : 'dirty'));
    if (savingRef.current) dirtyDuringSaveRef.current = true;
    clearTimer();
    timerRef.current = window.setTimeout(() => { void doSave(); }, AUTOSAVE_IDLE_MS);
  }, [chapterId, clearTimer, disabled, doSave]);

  const reset = useCallback(() => {
    clearTimer();
    savingRef.current = false;
    dirtyDuringSaveRef.current = false;
    savedContentRef.current = getContent();
    setState('clean');
    setSavedAt(null);
    setError(null);
  }, [clearTimer, getContent]);

  // 卸载时摘掉定时器，否则组件走了还会发一次保存。
  useEffect(() => clearTimer, [clearTimer]);

  return { state, savedAt, error, markDirty, flush: doSave, reset };
}
