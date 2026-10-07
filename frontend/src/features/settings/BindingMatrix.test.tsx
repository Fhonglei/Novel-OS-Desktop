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
import { SLOT_LABELS, SLOT_ORDER } from '@/features/settings/slots';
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
    extra_body: null,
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
  implemented = true,
): AgentModelStatus {
  return {
    agent_id: agentId,
    agent_name: `代号 ${agentId}`,
    agent_group: 'writing',
    capability_slot: slot,
    implemented,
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
      expect(screen.getByLabelText(`${SLOT_LABELS[slot]} 模型`)).toBeTruthy();
    }
    expect(SLOT_ORDER.length).toBe(9);
  });

  it('四级解析顺序常驻显示', () => {
    renderMatrix();
    expect(screen.getByText(/槽位是主体，模型是资源/)).toBeTruthy();
    expect(screen.getByText(/本轮临时指定 → Agent 单独绑定 → 槽位绑定 → 都没有则阻断/)).toBeTruthy();
  });

  it('说明温度与 top_p 在 Agent 级而非模型级', () => {
    renderMatrix();
    expect(screen.getByText(/温度与 top_p 在/)).toBeTruthy();
    expect(screen.getByText(/不管采样参数/)).toBeTruthy();
  });

  it('未绑定的必需槽位整行标成阻断态', () => {
    const { container } = renderMatrix({ unbound: [FIRST_SLOT] });
    /*
      不再有「缺绑定」小标签：状态列已经写着「功能已停用」，
      两个都放等于同一件事说两遍。行底色负责在九行里被一眼扫到。
    */
    expect(container.querySelector('.rrow.slot.is-unbound')).not.toBeNull();
    expect(screen.getAllByText('使用时需配置').length).toBeGreaterThan(0);
  });

  it('未绑定时下拉是虚线框的「未绑定」，不长得像选了一个模型', () => {
    const { container } = renderMatrix();
    const unset = container.querySelector('select.pick.unset') as HTMLSelectElement;
    expect(unset).not.toBeNull();
    // 虚线框（`.pick.unset`）＝这里还没填，比一句灰字更快被看见。
    expect(unset.value).toBe('');
    expect(unset.querySelector('option')!.textContent).toBe('未绑定');
  });

  it('未配置槽位按使用时配置与可降级能力区分，不声称全局停用', () => {
    const { container } = renderMatrix();
    /*
      没有正在发起的操作时，不把槽位清单误当全局门禁。
      七项说明使用时需配置，两项说明已有规则或检索能力可降级运行。
    */
    expect(container.querySelectorAll('.route-st.err').length).toBe(0);
    expect(container.querySelectorAll('.route-st.wait').length).toBe(9);
    expect(screen.getAllByText('使用时需配置')).toHaveLength(7);
    expect(screen.getAllByText('降级运行')).toHaveLength(2);
  });

  it('走设计稿的 rtbl 栅格表，表头与槽位行共用同一套列模板', () => {
    const { container } = renderMatrix();
    expect(container.querySelector('.rtbl')).not.toBeNull();
    const head = container.querySelector('.rrow.head.slot');
    expect(head).not.toBeNull();
    expect([...head!.querySelectorAll('span')].map(node => node.textContent))
      .toEqual(['', '能力槽位', '绑定模型', '上下文预算', 'Agent', '覆盖', '状态']);
    /*
      表头也带 `.slot`，列宽由 mockup.css 的 `.rrow.slot` 一处给。
      两边各写一份行内列宽迟早会错开一列，而错开一列的表格只是「有点歪」，
      不容易被发现。
    */
    expect((head as HTMLElement).style.gridTemplateColumns).toBe('');
  });

  it('上下文预算没设时显示 — 而不是 0', () => {
    renderMatrix({
      bindings: [[FIRST_SLOT, {
        capability_slot: FIRST_SLOT, model_config_id: 'm1', context_budget: null,
      }]],
    });
    // 0 会被读成「不给上下文」，而实际含义是「走模型默认」。
    expect(screen.getAllByText('—').length).toBeGreaterThan(0);
  });
});

describe('resolved_by 三级都要看得出来', () => {
  it('继承槽位 / 单独绑定 / 本轮指定各有独立标记', async () => {
    const user = userEvent.setup();
    const { container } = renderMatrix({
      agents: [
        agentStub('a-inherit', FIRST_SLOT, 'capability_slot'),
        agentStub('a-agent', FIRST_SLOT, 'agent_binding'),
        agentStub('a-run', FIRST_SLOT, 'run_override'),
      ],
    });

    await user.click(screen.getByRole('button', { name: /展开 3 个 Agent/ }));

    /*
      按 `.src-pill` 取，不用 `getByText`：「继承槽位」四个字同时也是
      覆盖下拉里那个空值 option 的文案，`getByText` 会一次撞上两个。
    */
    const pills = [...container.querySelectorAll('.src-pill')].map(node => node.textContent);
    expect(pills).toEqual(expect.arrayContaining(['继承槽位', 'Agent 绑定', '本轮指定']));
    /*
      三档各有自己的类，颜色不同——只靠文字在扫读时看不出层级。
      用的是设计稿 `.src-pill` 的三个变体（mockup.css:457-459）：
      灰＝继承、紫＝Agent 自己绑的、青＝本轮临时压着的。
    */
    expect(container.querySelector('.src-pill.slot')).not.toBeNull();
    expect(container.querySelector('.src-pill.agent')).not.toBeNull();
    expect(container.querySelector('.src-pill.run')).not.toBeNull();
  });

  it('槽位主行就报出「几个本轮临时指定」——那一级最容易被忘掉', () => {
    renderMatrix({
      agents: [
        agentStub('a1', FIRST_SLOT, 'capability_slot'),
        agentStub('a2', FIRST_SLOT, 'run_override'),
      ],
    });
    /*
      不展开就要能看到，而且要说清它压过槽位绑定：
      症状是「我在这行改了槽位，跑出来的还是别的模型」。
    */
    expect(screen.getByText(/1 个本轮临时指定/)).toBeTruthy();
    expect(screen.getByText(/优先级高于槽位绑定/)).toBeTruthy();
  });

  it('Agent 行显示 wire_model_id 而不是显示名——那一串才是真正发给上游的', async () => {
    const user = userEvent.setup();
    renderMatrix({ agents: [agentStub('a1', FIRST_SLOT, 'capability_slot', 'm1')] });

    await user.click(screen.getByRole('button', { name: /展开 1 个 Agent/ }));
    /*
      继承槽位时下拉显示的是「继承槽位」四个字，所以解析到的 wire ID 必须
      单独排在来源标记下面（`.slug`）。只挂 title 的话，整行看不到任何模型名，
      「这个 Agent 现在到底用哪个模型」得靠悬停才能回答。
    */
    const slug = [...document.querySelectorAll('.rrow.agent .slug')]
      .map(node => node.textContent);
    expect(slug).toContain('wire-m1');
    // display_name 永不参与请求，所以不该出现在这一格。
    expect(slug).not.toContain('显示名 m1');
  });
});

describe('未绑定即阻断，不回退（规格 3.2）', () => {
  it('解析不出模型时说明会阻断，且不回退到任何内置模型', async () => {
    const user = userEvent.setup();
    const { container } = renderMatrix({ agents: [agentStub('a1', FIRST_SLOT, null)] });

    await user.click(screen.getByRole('button', { name: /展开 1 个 Agent/ }));
    const text = screen.getByText(/解析不出可用模型/).textContent ?? '';
    expect(text).toContain('阻断');
    expect(text).toContain('不会回退到任何内置模型');
    /*
      这句话跨整行，不在四列的栅格里：来源那一格装不下，
      而「为什么这个 Agent 点不动」是用户此刻唯一想知道的事。
      同时来源格给一个红色 `.src-pill.blocked`——稿只画了解析成功的三种来源，
      第四种「都没有」是补的，而它恰恰必须最显眼。
    */
    expect(container.querySelector('.src-pill.blocked')).not.toBeNull();
    expect(container.querySelector('.rrow.agent-error-row')).not.toBeNull();
  });

  it('槽位主行统计解析不出模型的 Agent 数，不用展开就能看到', () => {
    renderMatrix({
      agents: [agentStub('a1', FIRST_SLOT, null), agentStub('a2', FIRST_SLOT, 'capability_slot')],
    });
    expect(screen.getByText(/1 个 Agent 解析不出模型/)).toBeTruthy();
  });
});

describe('绑定动作', () => {
  it('选一个模型会带槽位与 model_config_id 回调', async () => {
    const user = userEvent.setup();
    const { onBindSlot } = renderMatrix({ models: [modelStub('m9')] });

    await user.selectOptions(screen.getByLabelText(`${SLOT_LABELS[FIRST_SLOT]} 模型`), 'm9');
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

    await user.selectOptions(screen.getByLabelText(`${SLOT_LABELS[FIRST_SLOT]} 模型`), '');
    expect(onBindSlot).toHaveBeenCalledWith(FIRST_SLOT, null);
  });

  it('停用的模型不出现在下拉里——它不参与解析', () => {
    const off = { ...modelStub('m-off'), enabled: false };
    renderMatrix({ models: [modelStub('m-on'), off] });

    const select = screen.getByLabelText(`${SLOT_LABELS[FIRST_SLOT]} 模型`);
    const values = [...select.querySelectorAll('option')].map(node => node.getAttribute('value'));
    expect(values).toContain('m-on');
    expect(values).not.toContain('m-off');
  });

  it('embedding 槽位只列支持 embedding 的模型', () => {
    const embed = { ...modelStub('m-embed'), supports_embedding: true };
    renderMatrix({ models: [modelStub('m-chat'), embed] });

    const select = screen.getByLabelText(`${SLOT_LABELS.embedding} 模型`);
    const values = [...select.querySelectorAll('option')].map(node => node.getAttribute('value'));
    expect(values).toContain('m-embed');
    // 让用户选一个必然被后端拒绝的选项，是把校验当交互用。
    expect(values).not.toContain('m-chat');
  });
});

/*
 * 未实现的 Agent（后端 `implemented: false`）：规格里有，代码里没有。
 * 编排图不调用它们，所以不给单独绑定的下拉、不进槽位的计数与阻断提示。
 */
describe('未实现的 Agent', () => {
  it('不计入槽位的 Agent 数与阻断数，展开后列出但没有绑定下拉', async () => {
    const user = userEvent.setup();
    renderMatrix({
      agents: [
        agentStub('a-live', FIRST_SLOT, 'capability_slot'),
        agentStub('a-planned', FIRST_SLOT, null, 'm1', false),
      ],
    });

    /* 计数只含已实现的那 1 个；未实现者解析不出模型也不触发「解析不出模型」提示。 */
    await user.click(screen.getByRole('button', { name: /展开 1 个 Agent/ }));
    expect(screen.queryByText(/个 Agent 解析不出模型/)).toBeNull();

    expect(screen.getByLabelText('a-live 模型覆盖')).toBeTruthy();
    expect(screen.queryByLabelText('a-planned 模型覆盖')).toBeNull();
    expect(screen.getByText('代号 a-planned')).toBeTruthy();
    expect(screen.getByText('未实现，绑定模型不会生效')).toBeTruthy();
  });

  it('库里留着旧的单独绑定时给清除钮，点了发的是清除而不是新绑定', async () => {
    const user = userEvent.setup();
    const { onBindAgent } = renderMatrix({
      agents: [agentStub('a-planned', FIRST_SLOT, 'agent_binding', 'm1', false)],
    });

    await user.click(screen.getByRole('button', { name: /展开 0 个 Agent/ }));
    await user.click(screen.getByRole('button', { name: '清除旧绑定' }));
    expect(onBindAgent).toHaveBeenCalledWith('a-planned', null);
  });
});
