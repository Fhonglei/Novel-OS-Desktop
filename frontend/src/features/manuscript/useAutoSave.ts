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

export const EMPTY_DRAFT_SAVE_ERROR = '清空未保存。为保护原稿，整章清空不会自动落盘；请恢复上次已保存正文，或继续输入后再保存。';

export type SaveState = 'clean' | 'dirty' | 'saving' | 'saved' | 'failed';

export interface AutoSaveController {
  state: SaveState;
  /** 上次保存成功的本地时间，形如 14:32。 */
  savedAt: string | null;
  /** 保存失败的中文原因。 */
  error: string | null;
  /** 因整章清空而阻止保存，供纸面显示恢复入口。 */
  emptyBlocked: boolean;
  /** 最近一次成功落盘的正文；恢复清空时使用，不回退到初次载入版本。 */
  getSavedContent: () => string;
  /** 内容变化时调用。 */
  markDirty: () => void;
  /**
   * 立即保存。切章、失焦、Ctrl+S、AI 命令、回滚、比对共用。
   *
   * 契约：resolve 成 true 时，此刻 `getContent()` 的内容**已经在服务端**。
   * 已有保存在飞时会等它整条链跑完（含保存期间新增的内容），不提前放行。
   * 调用方拿它当「可以安全离开这一章了吗」的判据，所以这个契约不能松。
   */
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
  /*
   * 这里曾有一个 `disabled`，手稿区在预览态传 true。已删。
   *
   * 它的语义是「纸只读，没有改动可言」，但那个判断把两件事混了：纸上显示
   * 什么，与编辑器手上有没有没落盘的字。预览换的只是纸，编辑中那一章的
   * 待保存内容仍然悬着，此时停表等于把唯一会去救它的东西关掉。
   * 「有没有可保存的对象」由 chapterId 是否为空串表达，够了。
   */
  /**
   * 这一章载入时是否本来就有内容。
   *
   * 用来判断「清空」是不是异常：见 `doSave` 里那段说明。载入时是空的章节
   * （新建的、或提交后草稿已清）传 false，此时空内容是正常的初始状态。
   */
  hadContentOnLoad?: () => boolean;
}

export function useAutoSave({
  chapterId, getContent, save, hadContentOnLoad,
}: Options): AutoSaveController {
  const [state, setState] = useState<SaveState>('clean');
  const [savedAt, setSavedAt] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const timerRef = useRef<number | null>(null);
  /**
   * 正在跑的保存链。null 表示没有保存在飞。
   *
   * 是 Promise 而不是布尔量，这一点是 flush 契约的关键：调用方要能**等**它。
   * 曾经这里是 `savingRef: boolean`，flush 撞上它就 `return true` 走人，
   * 于是「请求还没回来」被当成了「已经存好了」。
   */
  const runningRef = useRef<Promise<boolean> | null>(null);
  /** 已落盘的内容。与当前内容相同就不必再发请求。 */
  const savedContentRef = useRef('');
  /**
   * 当前章节 id 的 ref 镜像。
   *
   * 在飞的保存链要用它判断「章节是不是已经换走了」。不能读闭包里的
   * `chapterId`：那是链创建时的值，正是要拿来比对的一侧。
   */
  const chapterIdRef = useRef(chapterId);
  chapterIdRef.current = chapterId;

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  /**
   * 「这一份内容能不能落盘」的闸门。true 表示不该发请求。
   *
   * 整章被清空时不自动落盘，这是数据丢失的最后一道闸。触发过一次真事故：
   * 撤销越过「载入正文」那一步使文档回到空，自动保存随即把空串写进
   * `draft_content`，而读取用的是 `draft_content ?? content`——空串不是
   * nullish，于是赢过 `content`，整章正文被永久遮住，刷新也回不来。
   *
   * 为什么按「载入时有内容」判断而不是一律禁止存空：新建章节、提交后草稿已清
   * （`state_manager` 提交时把 `draft_content` 置 NULL）这些情况下空内容是
   * 正常的初始态，一律拦会让「本来就空」的章节保存不了。
   *
   * 拦截后必须明确提示未保存，并阻止切章。用户可以恢复最近一次已保存正文，
   * 或继续输入后正常保存；不能把被拦截的清空报告成 clean 或保存成功。
   */
  const blockedAsEmpty = useCallback(
    (content: string) => content === '' && (hadContentOnLoad?.() ?? false),
    [hadContentOnLoad],
  );

  /**
   * 连续落盘直到「当前内容已经在服务端」。
   *
   * 循环而不是「存完发现脏了再递归调一次」：递归那版靠 `dirtyDuringSaveRef`
   * 这个标志位传递「保存期间又改了」，而新章载入时的 `reset()` 会把标志清掉，
   * 于是那几个字静默消失。循环每轮重新 `getContent()`，不依赖任何标志位。
   *
   * 只被 `doSave` 调用，且同一时刻只有一条在跑（由 `runningRef` 保证）。
   */
  const runSaveChain = useCallback(async (): Promise<boolean> => {
    for (;;) {
      /*
       * 章节已经换走：这条链属于上一章，到此为止。
       *
       * 不加这道会写错章。链里的 `save(chapterId, ...)` 用的是创建时那个 id，
       * 而 `getContent()` 读的是**当前**缓冲区——换章之后它返回的是新那一章的
       * 正文。于是下一轮会把新章的字写进旧章，两章一起坏，且不报任何错。
       * 走 `open()` 的切章不会到这里（它 await 过 flush），但清空选择、
       * 新建项目、向导那几条路不 await。
       *
       * 返回 true 而不是 false：旧章能救的已经救了（缓冲区里已经没有它的字），
       * 再报失败只会让调用方拦住一次已经发生的切换。
       */
      if (chapterIdRef.current !== chapterId) return true;
      const content = getContent();
      // 与已落盘的一致就不发请求。切章时这一条让「没改过」的章节不白发一次 PUT。
      if (content === savedContentRef.current) {
        setState('clean');
        setError(null);
        return true;
      }
      if (blockedAsEmpty(content)) {
        setState('failed');
        setError(EMPTY_DRAFT_SAVE_ERROR);
        return false;
      }
      setState('saving');
      setError(null);
      try {
        await save(chapterId, content);
      } catch (caught) {
        // 绝不回滚内容：请求失败时必须保留当前编辑状态。
        // 写作软件里最不能原谅的事就是弄丢用户刚写的字。
        /*
         * 即使此刻已经换章也照样报失败。归属会不准（状态线现在说的是新那一章），
         * 但静默是更坏的一头：那几个字确实没到服务端，而缓冲区里也已经没有了。
         */
        setState('failed');
        setError(caught instanceof Error
          ? caught.message
          : '保存草稿失败，当前内容已保留，可重试。');
        return false;
      }
      /*
       * 请求飞的这段时间里可能已经换章了。`savedContentRef` 此时已被新章的
       * `reset()` 设成新章的内容，写下去会把旧章的正文当成新章的落盘基线，
       * 让新章白发一次请求。
       */
      if (chapterIdRef.current !== chapterId) return true;
      savedContentRef.current = content;
      setSavedAt(new Date().toLocaleTimeString('zh-CN', {
        hour12: false, hour: '2-digit', minute: '2-digit',
      }));
      /*
       * 请求飞在天上时用户还在打字，所以要再看一眼。
       *
       * 还有新内容就继续下一轮（状态回 dirty 而不是 saved——停在「已保存」
       * 会让最后几个字看起来安全，其实还在内存里）。这也是 flush 能守住契约
       * 的地方：它等的这条链会把新增内容一并送走，而不是把问题丢回调用方。
       */
      if (getContent() === savedContentRef.current) {
        setState('saved');
        return true;
      }
      setState('dirty');
    }
  }, [blockedAsEmpty, chapterId, getContent, save]);

  /**
   * 落盘一次，返回「用户为这一章打的字是否已经在服务端」。
   *
   * 已有保存在飞时**等它**，而不是假报成功。这是 flush 契约的实现处：
   * 切章、回滚、比对、AI 命令都拿这个返回值当前置判断，返回早了就等于
   * 骗调用方「可以安全往下走了」。
   */
  const doSave = useCallback(async (): Promise<boolean> => {
    if (!chapterId) return true;
    clearTimer();

    const running = runningRef.current;
    if (running !== null) {
      const ok = await running;
      if (!ok) return false;
      /*
       * 那条链结束的同一拍可能又来了新字（它做完最后一次比对之后、
       * resolve 之前）。所以再核一次；确实还有就自己起一条新链。
       * 不无限循环：这里最多再起一条，之后就是普通的落盘路径。
       */
      const content = getContent();
      if (content === savedContentRef.current) return true;
    }

    const chain = runSaveChain();
    runningRef.current = chain;
    try {
      return await chain;
    } finally {
      // 只清自己那条：期间可能已经有别的链接上来了。
      if (runningRef.current === chain) runningRef.current = null;
    }
  }, [blockedAsEmpty, chapterId, clearTimer, getContent, runSaveChain]);

  const markDirty = useCallback(() => {
    if (!chapterId) return;
    setState(current => (current === 'saving' ? current : 'dirty'));
    setError(null);
    // 不必再记「保存期间改过」：runSaveChain 每轮重新读内容，标志位已删。
    clearTimer();
    timerRef.current = window.setTimeout(() => { void doSave(); }, AUTOSAVE_IDLE_MS);
  }, [chapterId, clearTimer, doSave]);

  const reset = useCallback(() => {
    clearTimer();
    /*
     * 不动 runningRef：在飞的那次保存属于**上一章**，把它置 null 只会让新章
     * 的保存与它并发，而不会让它停下。正常路径也不需要——切章前 flush 已经
     * 等它跑完了（见 flush 的契约）。
     *
     * 曾经这里清的是 `dirtyDuringSaveRef`，那才是丢字的一环：上一章「保存期间
     * 新增的字」全靠那个标志位记着，被这里清掉就再也没人去存了。
     */
    savedContentRef.current = getContent();
    setState('clean');
    setSavedAt(null);
    setError(null);
  }, [clearTimer, getContent]);

  // 卸载时摘掉定时器，否则组件走了还会发一次保存。
  useEffect(() => clearTimer, [clearTimer]);

  const getSavedContent = useCallback(() => savedContentRef.current, []);

  return {
    state, savedAt, error, emptyBlocked: error === EMPTY_DRAFT_SAVE_ERROR,
    getSavedContent, markDirty, flush: doSave, reset,
  };
}
