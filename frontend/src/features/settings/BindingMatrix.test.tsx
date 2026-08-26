/**
 * 绑定矩阵测试（交接文档阶段 5）。
 *
 * ## 这里守的三件事
 *
 * 1. **`resolved_by` 三级都要显示**。没有它，用户看不出某个 Agent 的模型是
 *    哪一级定的；「改了槽位却没生效」就无法定位——原因往往是有一个
 *    `run_override` 压在上面，而那一级最容易被忘掉。
 * 2. **未绑定即阻断，不回退**（规格 3.2、18.5）。解析不出模型时要说明
 *    「相关功能会被阻断，不会回退到任何内置模型」，不能只显示一个空值。
 * 3. **不硬编码模型名与 Agent 数量**。表里的槽位数来自 `SLOT_ORDER`，
 *    Agent 来自 API 返回的 `AgentModelStatus[]`，模型名一律来自入参。
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { BindingMatrix } from '@/features/settings/BindingMatrix';
import { SLOT_ORDER } from '@/features/settings/slots';
import type {
  AgentModelStatus, CapabilityBinding, CapabilitySlot, ModelConfig, ResolvedBy,
} from '@/types/models';

/** 测试用模型。名字刻意用占位串，不写任何真实模型名（规格 15、16）。 */
function modelStub(id: string, wire = `wire-${id}`): ModelConfig {
  return {
    model_config_id: id,
    provider_id: 'prov-1',
    model_name: wire,
    wire_model_id: wire,
    discovered_from: 'provider_listing',
    display_name: `显示名 ${id}`,
    context_window: 128000,
    max_output_tokens: 8192,
    supports_structured: true,
    supports_streaming: true,
    supports_embedding: false,
    embedding_dimensions: null,
    price_input_per_1m: null,
    price_output_per_1m: null,
    enabled: true,
    created_at: null,
    updated_at: null,
  };
}

function agentStub(
  agentId: string,
  slot: CapabilitySlot,
  resolvedBy: ResolvedBy | null,
  modelId = 'm1',
): AgentModelStatus {
  return {
    agent_id: agentId,
    agent_name: `代号 ${agentId}`,
    agent_group: 'writing',
    capability_slot: slot,
    resolution: resolvedBy === null ? null : {
      agent_id: agentId,
      capability_slot: slot,
      resolved_model: {
        model_config_id: modelId,
        provider_id: 'prov-1',
        provider_type: 'openai_compatible',
        wire_model_id: `wire-${modelId}`,
        base_url: 'https://example.invalid',
        api_key_ref: 'ref-1',
        context_window: 128000,
        max_output_tokens: 8192,
        supports_structured: true,
        supports_streaming: true,
        temperature: 0.9,
        top_p: 1,
      },
      resolved_by: resolvedBy,
      warnings: [],
    },
    error: null,
  } as AgentModelStatus;
}

function renderMatrix(options: {
  models?: ModelConfig[];
  bindings?: [CapabilitySlot, CapabilityBinding][];
  agents?: AgentModelStatus[];
  unbound?: CapabilitySlot[];
} = {}) {
  const onBindSlot = vi.fn();
  const onBindAgent = vi.fn();
  const result = render(<BindingMatrix
    models={options.models ?? [modelStub('m1')]}
    bindings={new Map(options.bindings ?? [])}
    agents={options.agents ?? []}
    unboundRequired={new Set(options.unbound ?? [])}
    disabled={false}
    onBindSlot={onBindSlot}
    onBindAgent={onBindAgent}
  />);
  return { ...result, onBindSlot, onBindAgent };
}

/** 取第一个必需槽位与第一个 Agent 会用到的槽位，避免写死槽位名。 */
const FIRST_SLOT = SLOT_ORDER[0]!;

describe('槽位是主体', () => {
  it('九个槽位全列出来，数量来自 SLOT_ORDER 而不是写死', () => {
    renderMatrix();
    // 每个槽位一个下拉，用 aria-label 定位。
    for (const slot of SLOT_ORDER) {
      expect(screen.getByLabelText(`${slot} 模型`)).toBeTruthy();
    }
    expect(SLOT_ORDER.length).toBe(9);
  });

  it('四级解析顺序常驻显示', () => {
    renderMatrix();
    expect(screen.getByText(/槽位是主体，模型是资源/)).toBeTruthy();
    expect(screen.getByText(/本次任务临时指定 → Agent 单独绑定 → 槽位绑定 → 都没有则阻断/)).toBeTruthy();
  });

  it('说明温度与 top_p 在 Agent 级而非模型级', () => {
    renderMatrix();
    expect(screen.getByText(/温度与 top_p 在/)).toBeTruthy();
    expect(screen.getByText(/不管采样参数/)).toBeTruthy();
  });

  it('未绑定的必需槽位标「缺绑定」并带阻断样式', () => {
    const { container } = renderMatrix({ unbound: [FIRST_SLOT] });
    expect(screen.getByText('缺绑定')).toBeTruthy();
    expect(container.querySelector('.slot-group.is-unbound')).not.toBeNull();
  });

  it('未绑定时值显示成「未绑定」且带 is-empty，不长得像一个模型名', () => {
    const { container } = renderMatrix();
    const empty = container.querySelector('.slot-bound-value.is-empty');
    expect(empty).not.toBeNull();
    expect(empty!.textContent).toBe('未绑定');
  });
});

describe('resolved_by 三级都要看得出来', () => {
  it('继承槽位 / 单独绑定 / 本次任务临时指定各有独立标记', async () => {
    const user = userEvent.setup();
    const { container } = renderMatrix({
      agents: [
        agentStub('a-inherit', FIRST_SLOT, 'capability_slot'),
        agentStub('a-agent', FIRST_SLOT, 'agent_binding'),
        agentStub('a-run', FIRST_SLOT, 'run_override'),
      ],
    });

    await user.click(screen.getByRole('button', { name: /展开 3 个 Agent/ }));

    expect(screen.getByText('继承槽位绑定')).toBeTruthy();
    expect(screen.getByText('Agent 单独绑定')).toBeTruthy();
    expect(screen.getByText('本次任务临时指定')).toBeTruthy();
    // 三档各有自己的类，颜色不同——只靠括号里的文字在扫读时看不出层级。
    expect(container.querySelector('.agent-resolved-by.is-capability_slot')).not.toBeNull();
    expect(container.querySelector('.agent-resolved-by.is-agent_binding')).not.toBeNull();
    expect(container.querySelector('.agent-resolved-by.is-run_override')).not.toBeNull();
  });

  it('槽位主行就报出「几个临时指定」——那一级最容易被忘掉', () => {
    renderMatrix({
      agents: [
        agentStub('a1', FIRST_SLOT, 'capability_slot'),
        agentStub('a2', FIRST_SLOT, 'run_override'),
      ],
    });
    expect(screen.getByText(/1 个本次任务临时指定/)).toBeTruthy();
  });

  it('显示 wire_model_id 而不是显示名——那一串才是真正发给上游的', async () => {
    const user = userEvent.setup();
    renderMatrix({ agents: [agentStub('a1', FIRST_SLOT, 'capability_slot', 'm1')] });

    await user.click(screen.getByRole('button', { name: /展开 1 个 Agent/ }));
    expect(screen.getByText('wire-m1')).toBeTruthy();
    // display_name 永不参与请求，所以不该出现在「当前解析」这一行。
    expect(screen.queryByText(/当前解析 显示名/)).toBeNull();
  });
});

describe('未绑定即阻断，不回退（规格 3.2）', () => {
  it('解析不出模型时说明会阻断，且不回退到任何内置模型', async () => {
    const user = userEvent.setup();
    renderMatrix({ agents: [agentStub('a1', FIRST_SLOT, null)] });

    await user.click(screen.getByRole('button', { name: /展开 1 个 Agent/ }));
    const text = screen.getByText(/解析不出可用模型/).textContent ?? '';
    expect(text).toContain('阻断');
    expect(text).toContain('不会回退到任何内置模型');
  });

  it('槽位主行统计解析不出模型的 Agent 数', () => {
    renderMatrix({
      agents: [agentStub('a1', FIRST_SLOT, null), agentStub('a2', FIRST_SLOT, 'capability_slot')],
    });
    expect(screen.getByText(/1 个解析不出模型/)).toBeTruthy();
  });
});

describe('绑定动作', () => {
  it('选一个模型会带槽位与 model_config_id 回调', async () => {
    const user = userEvent.setup();
    const { onBindSlot } = renderMatrix({ models: [modelStub('m9')] });

    await user.selectOptions(screen.getByLabelText(`${FIRST_SLOT} 模型`), 'm9');
    expect(onBindSlot).toHaveBeenCalledWith(FIRST_SLOT, 'm9');
  });

  it('解除绑定回传 null 而不是空串', async () => {
    const user = userEvent.setup();
    const { onBindSlot } = renderMatrix({
      models: [modelStub('m9')],
      bindings: [[FIRST_SLOT, {
        capability_slot: FIRST_SLOT, model_config_id: 'm9', context_budget: null,
      }]],
    });

    await user.selectOptions(screen.getByLabelText(`${FIRST_SLOT} 模型`), '');
    expect(onBindSlot).toHaveBeenCalledWith(FIRST_SLOT, null);
  });

  it('停用的模型不出现在下拉里——它不参与解析', () => {
    const off = { ...modelStub('m-off'), enabled: false };
    renderMatrix({ models: [modelStub('m-on'), off] });

    const select = screen.getByLabelText(`${FIRST_SLOT} 模型`);
    const values = [...select.querySelectorAll('option')].map(node => node.getAttribute('value'));
    expect(values).toContain('m-on');
    expect(values).not.toContain('m-off');
  });

  it('embedding 槽位只列支持 embedding 的模型', () => {
    const embed = { ...modelStub('m-embed'), supports_embedding: true };
    renderMatrix({ models: [modelStub('m-chat'), embed] });

    const select = screen.getByLabelText('embedding 模型');
    const values = [...select.querySelectorAll('option')].map(node => node.getAttribute('value'));
    expect(values).toContain('m-embed');
    // 让用户选一个必然被后端拒绝的选项，是把校验当交互用。
    expect(values).not.toContain('m-chat');
  });
});
