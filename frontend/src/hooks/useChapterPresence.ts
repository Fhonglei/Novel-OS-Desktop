import { useEffect, useState } from 'react';

/**
 * 探测「同一章是否在本机另一个标签页/窗口里打开着」。
 *
 * 为什么要有它：浏览器模式下 session restore、双开窗口都很常见，而草稿
 * 保存是「最后写入赢」——两个标签页开同一章、两边都动过，晚保存的旧正文
 * 会静默盖掉新写的。后端的乐观锁（expected_updated_at）是兜底；这个 hook
 * 是预防，在互踩发生**之前**就把警告立在纸上。
 *
 * 协议（BroadcastChannel，同源标签页广播总线）：
 * - `state`：自报「我这个标签页正在编辑哪一章」（null = 没在编辑）。
 *   挂载、切章、卸载时主动发；收到 hello 时应答式地发。
 * - `hello`：新来的标签页请求大家自报一次。只在挂载时发一次。
 * - `bye`：标签页关闭（pagehide）。收到就把它从在场名单里删掉。
 *
 * 收 `hello` 只回 `state`、收 `state` 不回任何东西——回声就此止步，
 * 不会出现两个标签页互相触发的风暴。
 *
 * Tauri 桌面模式单窗口，不存在多标签，这里探测不到同伴，横幅自然不出现；
 * 两种模式共用这份代码，无需分叉。
 */

type PresenceMessage =
  | { kind: 'hello'; tabId: string }
  | { kind: 'state'; tabId: string; chapterId: string | null }
  | { kind: 'bye'; tabId: string };

/** 与 BroadcastChannel 对齐的最小面。测试注入假总线用，生产走真的。 */
export interface PresenceChannelLike {
  postMessage(data: unknown): void;
  addEventListener(type: 'message', listener: (event: MessageEvent) => void): void;
  removeEventListener(type: 'message', listener: (event: MessageEvent) => void): void;
  close(): void;
}

const CHANNEL_NAME = 'novel-os:chapter-presence';

/**
 * 本标签页的身份。模块级：一个标签页一个，组件卸载重挂不该换身份，
 * 否则切一次章别的标签页会看到「旧人走了 + 新人来了」的假动静。
 */
const TAB_ID: string = (() => {
  try {
    return crypto.randomUUID();
  } catch {
    // 极旧环境没有 randomUUID：拼一个够用的。它只要在本机几个标签页之间
    // 不重复即可，不承担任何安全职责。
    return `tab-${Date.now()}-${Math.random().toString(36).slice(2)}`;
  }
})();

function defaultChannelFactory(): PresenceChannelLike | null {
  // BroadcastChannel 在目标浏览器（构建目标 chrome120）与 Tauri WebView2 里
  // 都存在；这里的守护只为测试环境与万一的极端场景，缺了就静默降级为
  // 「探测不到同伴」，不影响编辑本身。
  if (typeof BroadcastChannel === 'undefined') return null;
  return new BroadcastChannel(CHANNEL_NAME);
}

function isPresenceMessage(data: unknown): data is PresenceMessage {
  if (!data || typeof data !== 'object') return false;
  const candidate = data as Partial<PresenceMessage>;
  if (typeof candidate.tabId !== 'string' || !candidate.tabId) return false;
  return candidate.kind === 'hello' || candidate.kind === 'state' || candidate.kind === 'bye';
}

/**
 * 返回：`chapterId` 非空且同一章正在别的标签页打开时为 true。
 *
 * @param chapterId 本标签页正在编辑的章节；空串表示没在编辑（预览态也传空串）。
 * @param channelFactory 测试注入口。**引用必须稳定**（模块级函数或 useCallback），
 *   内联箭头会让每次渲染都重建总线、丢掉已收到的在场名单。
 */
export function useChapterPresence(
  chapterId: string,
  channelFactory: () => PresenceChannelLike | null = defaultChannelFactory,
): boolean {
  const [peers, setPeers] = useState<ReadonlyMap<string, string>>(new Map());

  useEffect(() => {
    const channel = channelFactory();
    if (channel === null) return;

    const announce = (value: string | null) => {
      channel.postMessage({ kind: 'state', tabId: TAB_ID, chapterId: value } satisfies PresenceMessage);
    };

    const onMessage = (event: MessageEvent) => {
      const message = event.data;
      if (!isPresenceMessage(message) || message.tabId === TAB_ID) return;
      if (message.kind === 'hello') {
        // 应答让新来的标签页立刻看到全景；自己的名单不因 hello 而变。
        announce(chapterId || null);
        return;
      }
      setPeers(current => {
        const next = new Map(current);
        if (message.kind === 'bye' || (message.kind === 'state' && message.chapterId === null)) {
          if (!next.delete(message.tabId)) return current;
        } else if (message.kind === 'state' && message.chapterId !== null) {
          if (next.get(message.tabId) === message.chapterId) return current;
          next.set(message.tabId, message.chapterId);
        }
        return next;
      });
    };

    const onPageHide = () => {
      channel.postMessage({ kind: 'bye', tabId: TAB_ID } satisfies PresenceMessage);
    };

    channel.addEventListener('message', onMessage);
    window.addEventListener('pagehide', onPageHide);
    announce(chapterId || null);
    // 请求在场者自报。每次 chapterId 变化都重跑这个 effect，但 hello 只需要
    // 让**别人**报状态；别人的状态不因我切章而变，所以变化时只 announce 即可。
    // 多发几次 hello 无害（应答是幂等的 state），少发一次首帧就缺人——取多发。
    channel.postMessage({ kind: 'hello', tabId: TAB_ID } satisfies PresenceMessage);

    return () => {
      // 卸载 = 本标签页不再编辑这一章（切项目、回首页）。标签页还开着，
      // 所以是 state(null) 而不是 bye。
      announce(null);
      channel.removeEventListener('message', onMessage);
      window.removeEventListener('pagehide', onPageHide);
      channel.close();
    };
  }, [chapterId, channelFactory]);

  if (chapterId === '') return false;
  for (const value of peers.values()) {
    if (value === chapterId) return true;
  }
  return false;
}
