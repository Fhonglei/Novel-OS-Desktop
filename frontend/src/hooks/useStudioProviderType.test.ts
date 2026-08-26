import { renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { useStudioProviderType } from '@/hooks/useStudioProviderType';
import { listAgents } from '@/services/modelsClient';

vi.mock('@/services/modelsClient', () => ({ listAgents: vi.fn() }));

const agent = (providerType: string | null) => ({
  agent_id: 'intent_dispatcher', agent_name: '意图分发', agent_group: '对话', capability_slot: 'conversation_reasoning',
  requires_structured_output: true, requires_streaming: false,
  resolution: providerType ? { agent_id: 'intent_dispatcher', capability_slot: 'conversation_reasoning', resolved_by: 'capability_slot', resolved_model: { provider_type: providerType } } : null,
  error: providerType ? null : '未绑定',
});

describe('useStudioProviderType', () => {
  it.each(['local', 'anthropic', 'openai'] as const)('读取真实 Agent resolution 的 %s provider_type', async providerType => {
    vi.mocked(listAgents).mockResolvedValue([agent(providerType)] as never);
    const { result } = renderHook(() => useStudioProviderType());
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.providerType).toBe(providerType);
    expect(result.current.error).toBeNull();
  });

  it('未绑定时返回未知并保守失败', async () => {
    vi.mocked(listAgents).mockResolvedValue([agent(null)] as never);
    const { result } = renderHook(() => useStudioProviderType());
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.providerType).toBeNull();
    expect(result.current.error).toContain('未绑定');
  });

  it('读取失败时清空 provider，不保留陈旧 local', async () => {
    vi.mocked(listAgents).mockResolvedValue([agent('local')] as never);
    const { result } = renderHook(() => useStudioProviderType());
    await waitFor(() => expect(result.current.providerType).toBe('local'));
    vi.mocked(listAgents).mockRejectedValue(new Error('读取失败'));
    await result.current.refresh();
    await waitFor(() => expect(result.current.providerType).toBeNull());
    expect(result.current.error).toBe('读取失败');
  });
});
