import { useCallback, useEffect, useState } from 'react';

import { listAgents } from '@/services/modelsClient';
import type { ProviderType } from '@/types/models';

const PROVIDER_TYPES: readonly ProviderType[] = [
  'anthropic', 'deepseek', 'openai', 'openai_compatible', 'local', 'custom',
];

function isProviderType(value: unknown): value is ProviderType {
  return typeof value === 'string' && PROVIDER_TYPES.includes(value as ProviderType);
}

export interface StudioProviderTypeController {
  providerType: ProviderType | null;
  loading: boolean;
  error: string | null;
  refresh: () => Promise<void>;
}

export function useStudioProviderType(): StudioProviderTypeController {
  const [providerType, setProviderType] = useState<ProviderType | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    setProviderType(null);
    try {
      const agents = await listAgents();
      const intentDispatcher = agents.find(agent => agent.agent_id === 'intent_dispatcher');
      const candidate = intentDispatcher?.resolution?.resolved_model.provider_type;
      if (!isProviderType(candidate)) {
        setError('当前 AI Studio 模型 Provider 未绑定或无法确定。');
        return;
      }
      setProviderType(candidate);
      setError(null);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '读取 AI Studio Provider 类型失败。');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);
  return { providerType, loading, error, refresh };
}
