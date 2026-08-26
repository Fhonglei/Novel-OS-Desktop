/**
 * 右栏面板的数据加载。
 *
 * 七个面板的加载逻辑完全一样：依赖变了就重取、请求可能乱序返回、
 * 失败不能清空已有数据。抽出来一份，避免同一段 try/catch 在七个组件里
 * 各写一遍——那样迟早有一两个漏掉竞态处理或错误分支。
 *
 * ## 为什么失败时保留旧数据
 *
 * 网络抖一下就把面板清空，用户会以为审校意见丢了。保留上次成功的数据
 * 并同时显示错误，比「变成空白」更接近事实：数据还在，只是这次没取到。
 *
 * ## 为什么要 ticket 计数
 *
 * 用户快速切章节时，先发的请求可能后回来。没有序号校验就会把上一章的
 * findings 画到当前章下面——用户据此改错地方，而且完全看不出来。
 */

import { useCallback, useEffect, useRef, useState } from 'react';

export interface PanelData<T> {
  data: T | null;
  loading: boolean;
  error: string | null;
  /** 手动重取。用于「重试」按钮与外部触发刷新。 */
  reload: () => Promise<void>;
}

/**
 * @param load 取数函数。返回 null 表示「前置条件不满足」（例如没选章节），
 *   此时不发请求、不报错，data 置空。
 * @param deps load 的依赖。变化即重取。
 * @param fallbackMessage 取数失败且异常不是 Error 时用的中文文案。
 */
export function usePanelData<T>(
  load: () => Promise<T> | null,
  deps: readonly unknown[],
  fallbackMessage: string,
): PanelData<T> {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const ticketRef = useRef(0);
  // load 每次渲染都是新函数，放进 deps 会导致无限重取。
  // 用 ref 持有最新的那一份，依赖只跟调用方声明的 deps 走。
  const loadRef = useRef(load);
  loadRef.current = load;

  const reload = useCallback(async () => {
    const pending = loadRef.current();
    if (pending === null) {
      setData(null);
      setError(null);
      setLoading(false);
      return;
    }
    const ticket = ticketRef.current + 1;
    ticketRef.current = ticket;
    setLoading(true);
    try {
      const loaded = await pending;
      if (ticketRef.current !== ticket) return;
      setData(loaded);
      setError(null);
    } catch (caught) {
      if (ticketRef.current !== ticket) return;
      setError(caught instanceof Error ? caught.message : fallbackMessage);
    } finally {
      if (ticketRef.current === ticket) setLoading(false);
    }
    // fallbackMessage 是字面量常量，不进依赖表也不会失效。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    void reload();
    // deps 由调用方声明，这里透传。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  return { data, loading, error, reload };
}
