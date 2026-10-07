/**
 * 当前生效的模型：显示用的 wire ID，与闸门用的 provider 类型。
 *
 * ## 为什么需要它
 *
 * 改版前顶栏不显示模型名，用户完全不知道在跟哪个模型说话。模型决定输出
 * 质量与花费，它是这一屏最该常驻的元信息。而 AI 坞要知道 provider 类型，
 * 才能判断这次发送是否需要先过云端传输告知。
 *
 * ## 取哪个 Agent 的模型
 *
 * 取 `conversation_responder`：普通工具对话由它回答；意图分发角色不代表实际对话消费者。
 *
 * ## 为什么是一个 hook 而不是两个
 *
 * 原先是 `useActiveModel` 与 `useStudioProviderType` 两个文件，各自 `listAgents()`
 * 一次，各自在 `App.tsx` 里被调用一次——首屏因此发两遍 `/api/agents`，取回
 * 同一份数据，从同一个 Agent 里读两个字段。两边的注释都写明在读同一个
 * `conversation_responder`，也就是说这个重复是知情的，只是没人合。
 *
 * 没有走「加一层缓存让两个 hook 共享」：模型绑定会被设置面板改，缓存就得跟着
 * 每条修改路径失效，那份维护成本换不来省下的一个首屏请求。
 *
 * ## 取不到时返回 null
 *
 * 不能编一个名字出来。用户会照着显示的模型名去排查问题，
 * 一个猜出来的名字会把他引向错误的方向。
 */

import { useCallback, useEffect, useState } from 'react';

import { listAgents } from '@/services/modelsClient';
import type { ProviderType } from '@/types/models';

const PROVIDER_TYPES: readonly ProviderType[] = [
  'anthropic', 'deepseek', 'openai', 'openai_compatible', 'local', 'custom',
];

/*
 * 类型上 `resolved_model.provider_type` 已经是 `ProviderType`，这里仍然运行时校验：
 * 那个类型描述的是后端**应该**回什么，不是它实际回了什么。落到闸门上的值猜错
 * 方向就是「云端模型按本地放行」。
 */
function isProviderType(value: unknown): value is ProviderType {
  return typeof value === 'string' && PROVIDER_TYPES.includes(value as ProviderType);
}

export interface ActiveModelController {
  /** 发给上游的 wire model ID。取不到为 null。 */
  wireModelId: string | null;
  /** 解析出的 provider 类型。未绑定或无法确定为 null。 */
  providerType: ProviderType | null;
  loading: boolean;
  /**
   * 读不出来或绑定不完整的说明文本。
   *
   * 未绑定也会填这里。原先 `useActiveModel` 刻意把未绑定的 error 留空，理由是
   * 「未绑定不是错误」——那个区分是对的，但用「有没有文案」来表达它，代价是
   * 想告诉用户「为什么模型名显示成 —」时手上没有话可说。现在统一用文案区分：
   * 未绑定要用户去绑一个，读取失败要用户查 sidecar，两件事该给不同的话。
   */
  error: string | null;
  refresh: () => Promise<void>;
}

export function useActiveModel(): ActiveModelController {
  const [wireModelId, setWireModelId] = useState<string | null>(null);
  const [providerType, setProviderType] = useState<ProviderType | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    /*
     * provider 类型在读取期间先清空，wireModelId 不清。两者的错误方向不同：
     *
     * `requiresCloudConsent(null)` 为 true，也就是 null 会被当作「需要云端告知」
     * ——保守的一侧。留着旧值的风险是实打实的：用户刚把绑定从 local 换成
     * anthropic，在这次读取落地前的窗口里，闸门会拿旧的 local 放行。
     *
     * wireModelId 只是顶栏显示值，猜错的代价只是显示旧名字一瞬；跟着清会让
     * 每次刷新都闪一下「—」，那更糟。
     */
    setProviderType(null);
    try {
      const agents = await listAgents();
      const dispatcher = agents.find(agent => agent.agent_id === 'conversation_responder');
      const resolved = dispatcher?.resolution?.resolved_model;
      if (resolved === undefined) {
        setWireModelId(null);
        setError('当前 AI Studio 模型未绑定，请先在设置里为对话槽位绑定模型。');
        return;
      }
      // 显示 wire ID 而不是 display_name：wire ID 是真正发出去的那个值。
      // 显示名不保证唯一，不同 Provider 可以用相同显示名对应不同 wire ID。
      setWireModelId(resolved.wire_model_id);
      if (!isProviderType(resolved.provider_type)) {
        // 拿到了模型名却认不出 provider：模型名照显示，闸门保持在保守侧。
        setError('当前 AI Studio 模型的 Provider 类型无法确定，云端功能将按需要告知处理。');
        return;
      }
      setProviderType(resolved.is_local === true ? 'local' : resolved.provider_type === 'local' ? 'custom' : resolved.provider_type);
      setError(null);
    } catch (caught) {
      setWireModelId(null);
      setError(caught instanceof Error ? caught.message : '读取当前模型失败。');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);
  return { wireModelId, providerType, loading, error, refresh };
}
