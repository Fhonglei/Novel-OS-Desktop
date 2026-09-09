import { useEffect, useRef } from 'react';

interface Options {
  /** 此刻是否还有没落盘的工作。用函数而不是布尔值：关页那一刻才取，不吃闭包旧值。 */
  hasPendingWork: () => boolean;
  /** 页面真的要走时的最后一搏（keepalive 保存）。只在 hasPendingWork 为真时调。 */
  onLeave: () => void;
}

/**
 * 关页保护：有未保存内容时拦一下关闭，并尽力把内容送出去。
 *
 * 为什么需要它：自动保存是「空闲 1.2 秒 + 失焦」触发的，但 Ctrl+W、关机、
 * 关浏览器都**不保证**先触发失焦——最后一次击键后 1.2 秒内直接关页，
 * 那一段就只存在于内存里。桌面模式有窗口关闭钩子兜着，浏览器模式没有，
 * 这两个监听就是浏览器版的那道闸。
 *
 * 两个事件各管一半：
 * - `beforeunload`（preventDefault）让浏览器弹「确认离开」，把决定还给用户，
 *   顺便给保存请求争取在途时间；
 * - `pagehide` 是页面真的要走的信号（确认框点了离开、或根本没弹），
 *   此刻发出去的普通请求会被浏览器取消，所以 onLeave 里要用 keepalive 请求。
 *   用 pagehide 而不是 unload：后者在往返缓存（bfcache）场景不可靠，
 *   且主流浏览器已把它列为弃用。
 */
export function useUnloadGuard({ hasPendingWork, onLeave }: Options): void {
  // 存 ref：这两个回调的引用随调用方渲染变化，不该导致监听器反复摘挂——
  // 摘挂窗口期恰好关页的话，保护就在最需要它的那一刻缺席。
  const hasPendingRef = useRef(hasPendingWork);
  const onLeaveRef = useRef(onLeave);
  hasPendingRef.current = hasPendingWork;
  onLeaveRef.current = onLeave;

  useEffect(() => {
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      if (!hasPendingRef.current()) return;
      event.preventDefault();
      // Chrome 还要求 returnValue 非 undefined 才弹框；文案浏览器一律不显示。
      event.returnValue = '';
    };
    const onPageHide = () => {
      if (!hasPendingRef.current()) return;
      onLeaveRef.current();
    };

    window.addEventListener('beforeunload', onBeforeUnload);
    window.addEventListener('pagehide', onPageHide);
    return () => {
      window.removeEventListener('beforeunload', onBeforeUnload);
      window.removeEventListener('pagehide', onPageHide);
    };
  }, []);
}
