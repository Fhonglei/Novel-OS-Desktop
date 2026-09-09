import { useEffect, useRef } from 'react';

/**
 * 页面可见时才跑的轮询。
 *
 * 为什么不用裸 setInterval：浏览器模式下页面是常驻标签页，切到后台之后
 * 轮询还在每几秒打一次后端；多标签同开时按标签数成倍放大，后端日志被
 * 无意义的请求刷满，真正要排查的问题反而被淹没。桌面模式没有这个问题
 * （窗口即应用），但两种模式共用同一份前端，统一走这里。
 *
 * 行为约定：
 * - 挂载时**不立即执行**。现有调用点都各自有「首次加载」的 effect，
 *   这里再执行一次会让同一请求连发两遍。
 * - 页面隐藏时停表；回到可见**立即补一次**再恢复间隔——后台期间错过的
 *   状态变化不该再让用户多等一个轮询周期才看到。
 * - callback 存 ref：调用方的取数函数引用常随渲染变化，跟着它重建定时器
 *   会把「每 N 秒一次」变成「每次渲染重新起表」，间隔就永远走不满。
 */
export function useVisiblePolling(
  callback: () => void,
  intervalMs: number,
  enabled: boolean,
): void {
  const callbackRef = useRef(callback);
  useEffect(() => {
    callbackRef.current = callback;
  }, [callback]);

  useEffect(() => {
    if (!enabled) return;

    let timer: number | null = null;
    const start = () => {
      if (timer === null) {
        timer = window.setInterval(() => callbackRef.current(), intervalMs);
      }
    };
    const stop = () => {
      if (timer !== null) {
        window.clearInterval(timer);
        timer = null;
      }
    };

    const onVisibility = () => {
      if (document.hidden) {
        stop();
        return;
      }
      callbackRef.current();
      start();
    };

    document.addEventListener('visibilitychange', onVisibility);
    // 挂载那一刻就在后台（浏览器恢复会话时很常见）则先不起表。
    if (!document.hidden) start();

    return () => {
      document.removeEventListener('visibilitychange', onVisibility);
      stop();
    };
  }, [enabled, intervalMs]);
}
