/**
 * 当前生效的模型。
 *
 * ## 为什么需要它
 *
 * 改版前顶栏不显示模型名，用户完全不知道在跟哪个模型说话。模型决定输出
 * 质量与花费，它是这一屏最该常驻的元信息。
 *
 * ## 取哪个 Agent 的模型
 *
 * 取 `intent_dispatcher`：AI 坞里发出的每一句话都先过它。这与
 * `useStudioProviderType` 取同一个 Agent，两者说的是同一件事的两个面
 * （一个要 provider_type 判断是否需要云端告知，一个要 wire ID 显示）。
 *
 * ## 取不到时返回 null
 *
 * 不能编一个名字出来。用户会照着显示的模型名去排查问题，
 * 一个猜出来的名字会把他引向错误的方向。
 */

import { useCallback, useEffect, useState } from 'react';

import { listAgents } from '@/services/modelsClient';

export interface ActiveModelController {
  /** 发给上游的 wire model ID。取不到为 null。 */
  wireModelId: string | null;
  loading: boolean;
  error: string | null;
  refresh: () => Promise<void>;
}

export function useActiveModel(): ActiveModelController {
  const [wireModelId, setWireModelId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const agents = await listAgents();
      const dispatcher = agents.find(agent => agent.agent_id === 'intent_dispatcher');
      const resolved = dispatcher?.resolution?.resolved_model;
      if (resolved === undefined) {
        // 未绑定不是错误，是一个正常状态。区别在于文案。
        setWireModelId(null);
        setError(null);
        return;
      }
      // 显示 wire ID 而不是 display_name：wire ID 是真正发出去的那个值。
      // 显示名不保证唯一，不同 Provider 可以用相同显示名对应不同 wire ID。
      setWireModelId(resolved.wire_model_id);
      setError(null);
    } catch (caught) {
      setWireModelId(null);
      setError(caught instanceof Error ? caught.message : '读取当前模型失败。');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);
  return { wireModelId, loading, error, refresh };
}
