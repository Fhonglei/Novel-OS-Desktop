/*
 * 本文件由 `useStudioProviderType.test.ts` 合并而来（两个 hook 合成了一个）。
 * provider 类型那三条断言是从那里原样搬过来的，它们守的是云端告知闸门的输入。
 */

import { renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { useActiveModel } from '@/hooks/useActiveModel';
import { listAgents } from '@/services/modelsClient';

vi.mock('@/services/modelsClient', () => ({ listAgents: vi.fn() }));

const agent = (providerType: string | null, wireModelId = 'wire-model-id') => ({
  agent_id: 'conversation_responder', agent_name: '意图分发', agent_group: '对话',
  capability_slot: 'conversation_reasoning',
  requires_structured_output: true, requires_streaming: false,
  implemented: true,
  resolution: providerType
    ? {
      agent_id: 'conversation_responder', capability_slot: 'conversation_reasoning',
      resolved_by: 'capability_slot',
      resolved_model: { provider_type: providerType, is_local: providerType === 'local', wire_model_id: wireModelId },
    }
    : null,
  error: providerType ? null : '未绑定',
});

describe('useActiveModel', () => {
  it.each(['local', 'anthropic', 'openai'] as const)('读取真实 Agent resolution 的 %s provider_type', async providerType => {
    vi.mocked(listAgents).mockResolvedValue([agent(providerType)] as never);
    const { result } = renderHook(() => useActiveModel());
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.providerType).toBe(providerType);
    expect(result.current.error).toBeNull();
  });

  it('未绑定时返回未知并保守失败', async () => {
    vi.mocked(listAgents).mockResolvedValue([agent(null)] as never);
    const { result } = renderHook(() => useActiveModel());
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.providerType).toBeNull();
    expect(result.current.wireModelId).toBeNull();
    expect(result.current.error).toContain('未绑定');
  });

  it('读取失败时清空 provider，不保留陈旧 local', async () => {
    vi.mocked(listAgents).mockResolvedValue([agent('local')] as never);
    const { result } = renderHook(() => useActiveModel());
    await waitFor(() => expect(result.current.providerType).toBe('local'));
    vi.mocked(listAgents).mockRejectedValue(new Error('读取失败'));
    await result.current.refresh();
    await waitFor(() => expect(result.current.providerType).toBeNull());
    expect(result.current.error).toBe('读取失败');
  });

  it('显示的是 wire ID', async () => {
    vi.mocked(listAgents).mockResolvedValue([agent('anthropic', 'some-wire-id')] as never);
    const { result } = renderHook(() => useActiveModel());
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.wireModelId).toBe('some-wire-id');
  });

  /*
   * 合并的动机就是这一条：原先两个 hook 各拉一次，首屏发两遍 `/api/agents`。
   * 断言调用次数，否则将来有人把其中一个字段拆回独立 hook 时不会有任何提示。
   */
  it('一次挂载只读一次 Agent 列表', async () => {
    vi.mocked(listAgents).mockResolvedValue([agent('anthropic')] as never);
    vi.mocked(listAgents).mockClear();
    const { result } = renderHook(() => useActiveModel());
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(listAgents).toHaveBeenCalledTimes(1);
  });

  it('认不出 provider 类型时照显示模型名，但闸门保持保守', async () => {
    vi.mocked(listAgents).mockResolvedValue([agent('未来新增的类型', 'still-shown')] as never);
    const { result } = renderHook(() => useActiveModel());
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.wireModelId).toBe('still-shown');
    expect(result.current.providerType).toBeNull();
  });
});


it('对话与分发独立绑定时只取实际回复者，本机兼容协议无需云端告知', async () => {
  const local = agent('openai_compatible', 'local-response');
  local.resolution!.resolved_model.is_local = true;
  vi.mocked(listAgents).mockResolvedValue([{ ...agent('anthropic', 'cloud-dispatch'), agent_id: 'intent_dispatcher' }, local] as never);
  const { result } = renderHook(() => useActiveModel());
  await waitFor(() => expect(result.current.loading).toBe(false));
  expect(result.current.wireModelId).toBe('local-response');
  expect(result.current.providerType).toBe('local');
});
