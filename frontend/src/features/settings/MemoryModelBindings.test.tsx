import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { MemoryModelBindings } from '@/features/settings/MemoryModelBindings';
import type { AgentModelStatus, CapabilityBinding, CapabilitySlot, ModelConfig, ProviderView } from '@/types/models';

function provider(id: string, local: boolean): ProviderView {
  return {
    provider_id: id, display_name: local ? '本机服务' : 'API 服务',
    provider_type: 'openai_compatible', base_url: local ? 'http://localhost:1234' : 'https://example.invalid',
    has_api_key: !local, api_key_last4: null, requires_api_key: !local,
    enabled: true, model_count: 1, last_test_success: null, last_tested_at: null,
  };
}

function model(id: string, providerId: string): ModelConfig {
  return {
    model_config_id: id, provider_id: providerId, model_name: id, wire_model_id: id,
    discovered_from: 'manual', display_name: id, context_window: 8192, max_output_tokens: 2048,
    supports_structured: true, supports_streaming: false, supports_embedding: false,
    embedding_dimensions: null, price_input_per_1m: null, price_output_per_1m: null,
    extra_body: null, enabled: true, created_at: null, updated_at: null,
  };
}

function renderBindings({ models = [model('local-model', 'local'), model('cloud-model', 'cloud')],
  providers = [provider('local', true), provider('cloud', false)],
  boundId = 'cloud-model',
  agents = [] as AgentModelStatus[],
} = {}) {
  const bindings = new Map<CapabilitySlot, CapabilityBinding>([
    ['extraction_structured', { capability_slot: 'extraction_structured', model_config_id: boundId, context_budget: 4000 }],
  ]);
  const onBindSlot = vi.fn();
  const onOpenAssignment = vi.fn();
  render(<MemoryModelBindings providers={providers} models={models} bindings={bindings}
    agents={agents} disabled={false} onBindSlot={onBindSlot}
    onOpenProviders={vi.fn()} onOpenAssignment={onOpenAssignment} />);
  return { onBindSlot, onOpenAssignment };
}

describe('设定与记忆整理模型', () => {
  it('保留当前 API 绑定，作者选择本机模型并保存才变更', async () => {
    const { onBindSlot } = renderBindings();
    const select = screen.getByLabelText('记忆提取与摘要') as HTMLSelectElement;
    expect(select.value).toBe('cloud-model');
    expect(onBindSlot).not.toHaveBeenCalled();
    expect(within(select).getAllByRole('group').map(group => group.getAttribute('label')))
      .toEqual(['本机模型', 'API Key 模型']);
    await userEvent.selectOptions(select, 'local-model');
    expect(onBindSlot).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: '保存记忆提取与摘要' }));
    expect(onBindSlot).toHaveBeenCalledExactlyOnceWith('extraction_structured', 'local-model');
  });

  it('未绑定时不替作者自动选择本机模型，设定整理可以单独保存', async () => {
    const { onBindSlot } = renderBindings({ boundId: '' });
    const select = screen.getByLabelText('设定整理') as HTMLSelectElement;
    expect(select.value).toBe('');
    expect(onBindSlot).not.toHaveBeenCalled();
    await userEvent.selectOptions(select, 'cloud-model');
    await userEvent.click(screen.getByRole('button', { name: '保存设定整理' }));
    expect(onBindSlot).toHaveBeenCalledExactlyOnceWith('setting_structuring', 'cloud-model');
  });

  it('停用服务与缺 Key 的远程服务不可选，失效绑定仍可见', () => {
    renderBindings({ providers: [
      { ...provider('local', true), enabled: false },
      { ...provider('cloud', false), has_api_key: false },
    ] });
    const select = screen.getByLabelText('记忆提取与摘要');
    expect(within(select).queryByRole('group')).toBeNull();
    expect(within(select).getByRole('option', { name: 'cloud-model（当前不可用）' })).toBeTruthy();
    expect(screen.getByText(/记忆提取与摘要当前模型不可用/)).toBeTruthy();
  });

  it('模型未声明结构化能力时说明校验风险', async () => {
    renderBindings({ models: [{ ...model('local-model', 'local'), supports_structured: false }] });
    await userEvent.selectOptions(screen.getByLabelText('设定整理'), 'local-model');
    expect(screen.getByText(/设定整理所选模型未声明支持结构化输出/)).toBeTruthy();
  });

  it('本机槽位已保存但旧独立绑定失效时显示原因并引导检查覆盖', async () => {
    const failed: AgentModelStatus = {
      agent_id: 'summarizer', agent_name: '摘要', agent_group: 'memory',
      capability_slot: 'extraction_structured', requires_structured_output: true,
      requires_streaming: false, max_cost: null, max_retries: 3, implemented: true,
      resolution: null, error: '该 Agent 的独立绑定指向的模型已停用，不会自动改用槽位模型。',
    };
    const { onBindSlot, onOpenAssignment } = renderBindings({
      boundId: 'local-model',
      agents: [failed,
        { ...failed, agent_id: 'unused', agent_name: '尚未实现角色', implemented: false },
        { ...failed, agent_id: 'prose_writer', agent_name: '正文写手', capability_slot: 'creative_longform' },
      ],
    });
    expect((screen.getByLabelText('记忆提取与摘要') as HTMLSelectElement).value).toBe('local-model');
    expect(screen.getByText('摘要暂不可用：')).toBeTruthy();
    expect(screen.getByText(/该 Agent 的独立绑定指向的模型已停用/)).toBeTruthy();
    expect(screen.getByText(/保存槽位模型不会清除已有的独立绑定/)).toBeTruthy();
    expect(screen.queryByText('尚未实现角色暂不可用：')).toBeNull();
    expect(screen.queryByText('正文写手暂不可用：')).toBeNull();
    expect(onBindSlot).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: '检查模型覆盖' }));
    expect(onOpenAssignment).toHaveBeenCalledOnce();
  });
});
