/**
 * 可复制的内部标识（报告第 212 行：「精确时间与内部 ID 可复制」）。
 *
 * ## 为什么值得做成组件
 *
 * 诊断标识只有一个用途：出问题时贴给别人看。而 job_id / thread_id 是 32 位
 * hex，手选容易漏首尾字符，漏了之后对方按这个 id 什么也查不到——比不给更糟。
 * 控制台一屏就有六个这样的字段（JobsTab 的「诊断标识」），逐个写复制逻辑
 * 会得到六份略有差异的实现。
 *
 * ## 兜底而不是假设 clipboard 一定在
 *
 * `navigator.clipboard` 要求安全上下文。浏览器模式跑在 `127.0.0.1`，算安全
 * 上下文，所以正常路径可用；但反向代理、旧 WebView、或用户把入口换成局域网
 * IP 之后就不是了。此时不能静默失败——用户点了没反应会以为软件坏了。
 * 所以失败时退回 `document.execCommand('copy')`，两条都不行才明说「复制不了，
 * 请手动选中」。
 *
 * `execCommand` 已废弃但仍是唯一的同步兜底，注释在这里说明它为什么还在。
 */

import { useCallback, useEffect, useRef, useState } from 'react';

/** 「已复制」提示停留多久。够看见，又不至于让用户以为卡住了。 */
export const COPY_FEEDBACK_MS = 1600;

type CopyState = 'idle' | 'done' | 'failed';

/**
 * 把文本放进剪贴板。返回是否成功。
 *
 * 导出是为了让别处（比如带时间戳的诊断块）复用同一套兜底顺序，
 * 而不是各写一份 try/catch。
 */
export async function copyText(value: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(value);
      return true;
    }
  } catch {
    // 落到下面的兜底。权限被拒、非安全上下文都会抛在这里。
  }
  try {
    /*
     * 已废弃的同步兜底。保留理由见文件头：非安全上下文下它是唯一选择。
     * 临时 textarea 必须在文档里且可聚焦，否则 execCommand 拿不到选区。
     */
    const holder = document.createElement('textarea');
    holder.value = value;
    holder.setAttribute('readonly', '');
    // 移出视口而不是 display:none —— 后者会让它不可聚焦，选区就建不起来。
    holder.style.position = 'fixed';
    holder.style.top = '-1000px';
    holder.style.opacity = '0';
    document.body.appendChild(holder);
    holder.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(holder);
    return ok;
  } catch {
    return false;
  }
}

export interface CopyableCodeProps {
  /** 要显示且复制的值。 */
  value: string;
  /** 无障碍标签里的字段名，例如「任务 ID」。 */
  label: string;
  /**
   * 这个值是不是「没有内容」的占位（「未关联章节」「未记录」）。
   *
   * 占位不给复制按钮：复制一句「未记录」到剪贴板对谁都没用，而多出来的按钮
   * 会让用户以为这里有东西可拿。
   */
  placeholder?: boolean;
}

export function CopyableCode({ value, label, placeholder = false }: CopyableCodeProps) {
  const [state, setState] = useState<CopyState>('idle');
  const timer = useRef<number | null>(null);

  // 卸载时清掉定时器：详情块可以随时折叠，回调落在已卸载组件上会报警告。
  useEffect(() => () => {
    if (timer.current !== null) window.clearTimeout(timer.current);
  }, []);

  const copy = useCallback(async () => {
    const ok = await copyText(value);
    setState(ok ? 'done' : 'failed');
    if (timer.current !== null) window.clearTimeout(timer.current);
    // 失败提示不自动消失：它要求用户改用手选，收掉就等于没说。
    if (ok) timer.current = window.setTimeout(() => setState('idle'), COPY_FEEDBACK_MS);
  }, [value]);

  if (placeholder) return <code>{value}</code>;

  return <span className="copyable">
    <code>{value}</code>
    <button
      type="button"
      className="btn-icon copyable-btn"
      // 按钮上只有一个图标字符，读屏要靠这里念出「复制哪个字段」。
      aria-label={`复制${label}`}
      onClick={() => { void copy(); }}
    >
      {state === 'done' ? '✓' : '⧉'}
    </button>
    {/*
      状态用文字播报而不是只换图标：读屏用户看不到勾变化。
      role=status 让它在变化时被念出来，而不需要焦点移过去。
    */}
    {state !== 'idle' && <span className="copyable-note" role="status">
      {state === 'done' ? '已复制' : '复制不了，请手动选中这段文字。'}
    </span>}
  </span>;
}
