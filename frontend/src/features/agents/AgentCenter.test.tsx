import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

/*
 * 协作区的列表视图会拉 `GET /api/prompts` 取 Prompt 版本那一列。
 * 不 mock 的话它会走真 fetch——jsdom 里那是一个没人处理的 rejection，
 * 而现象是别的用例随机变红，与被测行为无关。
 */
vi.mock('@/services/promptsClient', () => ({
  listPrompts: vi.fn(async () => [
    { agent_id: 'planner', current_version: 'v3' },
  ]),
}));

/*
 * 运行限制那一组会 PATCH `/api/agents/{id}/limits`。同上，不 mock 就走真
 * fetch。这里默认成功，需要看失败面的用例自己 mockRejectedValue。
 */
vi.mock('@/services/modelsClient', () => ({
  updateAgentLimits: vi.fn(async (agentId: string) => ({
    agent_id: agentId,
    max_cost: 1.5,
    max_retries: 3,
    message: '已更新：单次成本上限 1.5，总尝试次数 3。',
  })),
}));

import { listPrompts } from '@/services/promptsClient';
import { updateAgentLimits } from '@/services/modelsClient';

import { AgentCenter } from '@/features/agents/AgentCenter';
import type { AgentModelStatus, CapabilitySlot, ResolvedBy } from '@/types/models';


function agentStub(
  agentId: string,
  group: string,
  options: {
    resolvedBy?: ResolvedBy | null;
    slot?: CapabilitySlot;
    error?: string;
    maxCost?: number | null;
    maxRetries?: number;
    /** 给模型填上单价：不填时「上限不会生效」那条黄字会出现。 */
    priced?: boolean;
    /** 后端 `implemented`。默认 true：多数用例不关心这一维。 */
    implemented?: boolean;
  } = {},
): AgentModelStatus {
  const resolvedBy = options.resolvedBy === undefined ? 'capability_slot' : options.resolvedBy;
  return {
    agent_id: agentId,
    agent_name: `代号 ${agentId}`,
    agent_group: group,
    capability_slot: options.slot ?? 'creative_longform',
    requires_structured_output: true,
    requires_streaming: false,
    max_cost: options.maxCost ?? null,
    max_retries: options.maxRetries ?? 3,
    implemented: options.implemented ?? true,
    resolution: resolvedBy === null ? null : {
      agent_id: agentId,
      capability_slot: options.slot ?? 'creative_longform',
      resolved_model: {
        model_config_id: 'm1',
        model_name: 'wire-m1',
        wire_model_id: 'wire-m1',
        provider_id: 'prov-1',
        provider_type: 'openai_compatible',
        base_url: 'https://example.invalid',
        api_key_ref: 'ref-1',
        context_window: 128000,
        max_output_tokens: 8192,
        supports_structured: true,
        supports_streaming: true,
        supports_embedding: false,
        embedding_dimensions: null,
        price_input_per_1m: options.priced === true ? 1 : null,
        price_output_per_1m: options.priced === true ? 2 : null,
      },
      resolved_by: resolvedBy,
      warnings: [],
      max_cost: options.maxCost ?? null,
      max_attempts: options.maxRetries ?? 3,
    },
    error: options.error ?? null,
  };
}

/** 四组各给两个，模拟真实分组结构但不写死 30 个。 */
const FOUR_GROUPS: AgentModelStatus[] = [
  agentStub('chief_editor', 'planning'),
  agentStub('plot_planner', 'planning'),
  agentStub('prose_writer', 'writing'),
  agentStub('dialogue_writer', 'writing'),
  agentStub('continuity_checker', 'review'),
  agentStub('redline_checker', 'review'),
  agentStub('memory_extractor', 'memory'),
  agentStub('summary_writer', 'memory'),
];

function renderCenter(options: {
  agents?: AgentModelStatus[];
  loading?: boolean;
  error?: string | null;
  aiStyleSlotBound?: boolean;
  onOpenPrompts?: (agentId: string) => void;
  onOpenSettings?: () => void;
  initialAgentId?: string | null;
} = {}) {
  const onRetry = vi.fn();
  const onRetryWorkflow = vi.fn();
  const result = render(<AgentCenter
    agents={options.agents ?? FOUR_GROUPS}
    loading={options.loading ?? false}
    error={options.error ?? null}
    onRetry={onRetry}
    aiStyleSlotBound={options.aiStyleSlotBound ?? true}
    onOpenPrompts={options.onOpenPrompts}
    onOpenSettings={options.onOpenSettings}
    initialAgentId={options.initialAgentId ?? options.agents?.[0]?.agent_id ?? null}
  />);
  result.container.querySelectorAll('details').forEach(el => { el.open = true; });
  return { ...result, onRetry, onRetryWorkflow };
}

describe('职责目录的数据与配置边界', () => {
  it('未知分组仍展示，名称搜索兼容旧 ID，总数不随搜索变化', async () => {
    renderCenter({ agents: [agentStub('custom', '自定义'), agentStub('plot_planner', 'planning')] });
    expect(screen.getByRole('heading', { name: '自定义' })).toBeTruthy();
    await userEvent.type(screen.getByLabelText('搜索 Agent'), 'plot_planner');
    expect(screen.getByText(/共 2 个已实现/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /代号 custom/ })).toBeNull();
  });
  it('未实现角色只有说明，不能配置或修改 Prompt', () => {
    renderCenter({ agents: [agentStub('chief_editor', 'planning', { implemented: false })], onOpenSettings: vi.fn(), onOpenPrompts: vi.fn() });
    const detail = within(screen.getByLabelText('Agent 详情'));
    expect(detail.getByText('规划中，尚未实现。')).toBeTruthy();
    expect(detail.queryByRole('button', { name: '配置模型' })).toBeNull();
    expect(detail.queryByRole('button', { name: '改 Prompt' })).toBeNull();
    expect(detail.queryByLabelText('单次成本上限')).toBeNull();
  });
  it('目录只展示配置，不能把绑定成功称为任务完成', () => {
    renderCenter({ agents: [agentStub('prose_writer', 'writing')] });
    expect(screen.getByText('当前配置模型')).toBeTruthy();
    expect(screen.getByText('wire-m1')).toBeTruthy();
    expect(screen.getByText(/配置影响后续执行/)).toBeTruthy();
    expect(screen.queryByText(/任务：已完成/)).toBeNull();
  });
  it('核心绑定缺失有说明，记忆与可选能力不算开写阻断', () => {
    renderCenter({ agents: [agentStub('prose_writer', 'writing', { resolvedBy: null, error: '未绑定写作模型' }), agentStub('memory_extractor', 'memory', { resolvedBy: null })] });
    expect(screen.getByText(/1 个核心职责解析不出模型/)).toBeTruthy();
    expect(screen.getByText('未绑定写作模型')).toBeTruthy();
    expect(screen.getByText(/不会回退到任何内置模型/)).toBeTruthy();
  });
  it('没有回调时不留可点击但无作用的配置按钮', () => {
    renderCenter({ agents: [agentStub('prose_writer', 'writing')] });
    expect(screen.queryByRole('button', { name: '配置助手模型' })).toBeNull();
    expect(screen.queryByRole('button', { name: '配置模型' })).toBeNull();
    expect((screen.getByRole('button', { name: '单独运行' }) as HTMLButtonElement).disabled).toBe(true);
  });
  it('Prompt 保留版本和真实跳转', async () => {
    const open = vi.fn();
    vi.mocked(listPrompts).mockResolvedValue([{ agent_id: 'planner', current_version: 'v3' }]);
    renderCenter({ agents: [agentStub('planner', 'planning')], onOpenPrompts: open });
    expect(await screen.findByText('v3')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: '改 Prompt' }));
    expect(open).toHaveBeenCalledWith('planner');
  });
  it.each([true, false])('AI 味检测三层保留，绑定状态 %s', bound => {
    renderCenter({ agents: [agentStub('ai_style_detector', 'review', { slot: 'ai_style_detection' })], aiStyleSlotBound: bound });
    const detail = screen.getByLabelText('Agent 详情');
    for (const name of ['模型层', '规则层', '统计层']) expect(within(detail).getByText(name)).toBeTruthy();
    expect(detail.textContent).toContain(bound ? '当前模式：模型 + 规则 + 统计检测' : '当前模式：规则 + 统计检测');
    if (!bound) expect(detail.querySelector('.note.warn')).not.toBeNull();
  });
  it('空清单与读取失败给出重试', async () => {
    const { onRetry } = renderCenter({ agents: [], error: '暂时不可用' });
    expect(screen.getByText('读不到 Agent 清单')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(onRetry).toHaveBeenCalled();
  });
});

describe('运行限制可编辑', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(listPrompts).mockResolvedValue([{ agent_id: 'planner', current_version: 'v3' }]);
    vi.mocked(updateAgentLimits).mockResolvedValue({
      agent_id: 'prose_writer',
      max_cost: 1.5,
      max_retries: 3,
      message: '已更新。',
    });
  });

  /** 右栏详情。选中项开屏就有（自动选第一个）。 */
  function side(): HTMLElement {
    return document.querySelector('.agent-directory-detail') as HTMLElement;
  }

  it('开屏就显示库里的当前值，不是空框', () => {
    renderCenter({ agents: [agentStub('prose_writer', 'writing', { maxCost: 2.5, maxRetries: 4 })] });

    expect((within(side()).getByLabelText('单次成本上限') as HTMLInputElement).value).toBe('2.5');
    expect((within(side()).getByLabelText('总尝试次数') as HTMLInputElement).value).toBe('4');
  });

  it('没设上限时成本框是空的，placeholder 说明这意味着不限', () => {
    renderCenter({ agents: [agentStub('prose_writer', 'writing')] });

    const input = within(side()).getByLabelText('单次成本上限') as HTMLInputElement;
    expect(input.value).toBe('');
    expect(input.placeholder).toBe('不限');
  });

  it('保存把两个值都发出去，并触发重拉清单', async () => {
    const user = userEvent.setup();
    const { onRetry } = renderCenter({
      agents: [agentStub('prose_writer', 'writing', { priced: true })],
    });

    const cost = within(side()).getByLabelText('单次成本上限');
    await user.clear(cost);
    await user.type(cost, '0.75');
    await user.click(within(side()).getByRole('button', { name: '保存' }));

    await waitFor(() => {
      expect(updateAgentLimits).toHaveBeenCalledWith(
        'prose_writer', { max_cost: 0.75, max_retries: 3 });
    });
    /*
     * 重拉而不是只改本地状态：真正生效的是库里的值，两者不一致时
     * （比如被夹过边界）用户该看到后者。
     */
    expect(onRetry).toHaveBeenCalled();
  });

  it('缺单价时明说上限不会生效，并指出去哪补', () => {
    /*
     * 这是这一组最要紧的一条。闸门按「真实 usage 乘单价」累计，没单价时
     * 每次算出来都是 0，上限永远不触发。静默接受＝用户以为自己设了防线。
     */
    renderCenter({ agents: [agentStub('prose_writer', 'writing', { priced: false })] });

    const warning = within(side()).getByText(/成本上限不会生效/);
    expect(warning).toBeTruthy();
    expect(warning.closest('.note')?.className).toContain('warn');
    expect(within(side()).getByText(/单价/)).toBeTruthy();
  });

  it('单价齐备时不出那条黄字', () => {
    renderCenter({ agents: [agentStub('prose_writer', 'writing', { priced: true })] });

    expect(within(side()).queryByText(/成本上限不会生效/)).toBeNull();
  });

  it('未绑定模型时也能改，且不叠加「单价缺失」那条', () => {
    /*
     * 运行限制与绑定无关。只在解析成功时才让改，会让「先配限额再绑模型」
     * 这条顺序走不通；而未绑定时更要紧的问题是「没绑模型」，右栏顶部已经
     * 在说了，这里再叠一条黄字只是噪音。
     */
    renderCenter({ agents: [agentStub('prose_writer', 'writing', { resolvedBy: null })] });

    expect(within(side()).getByLabelText('总尝试次数')).toBeTruthy();
    expect(within(side()).queryByText(/成本上限不会生效/)).toBeNull();
  });

  it('「取消上限」发的是显式清空开关，不是空值', async () => {
    /*
     * 传 null 表示「这一项不改」。若取消也走 null，取消上限就做不到——
     * 而「以为取消了实际还在」比「没有上限」更糟。
     */
    const user = userEvent.setup();
    renderCenter({ agents: [agentStub('prose_writer', 'writing', { maxCost: 3 })] });

    await user.click(within(side()).getByRole('button', { name: '取消上限' }));

    await waitFor(() => {
      expect(updateAgentLimits).toHaveBeenCalledWith('prose_writer', { clear_max_cost: true });
    });
  });

  it('本来没有上限时「取消上限」置灰并说明原因', () => {
    renderCenter({ agents: [agentStub('prose_writer', 'writing', { maxCost: null })] });

    const button = within(side()).getByRole('button', { name: '取消上限' });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(button.getAttribute('title')).toContain('无需取消');
  });

  it('保存失败时报出原因，不假装成功', async () => {
    const user = userEvent.setup();
    vi.mocked(updateAgentLimits).mockRejectedValue(new Error('成本上限必须大于 0。'));
    const { onRetry } = renderCenter({ agents: [agentStub('prose_writer', 'writing')] });

    const cost = within(side()).getByLabelText('单次成本上限');
    await user.type(cost, '5');
    await user.click(within(side()).getByRole('button', { name: '保存' }));

    expect(await within(side()).findByText(/必须大于 0/)).toBeTruthy();
    // 没成功就别去重拉：那会把用户填的字冲掉，看起来像「保存了但没变」。
    expect(onRetry).not.toHaveBeenCalled();
  });

  it('两个框都空时保存置灰，不发空请求', async () => {
    const user = userEvent.setup();
    renderCenter({ agents: [agentStub('prose_writer', 'writing')] });

    await user.clear(within(side()).getByLabelText('总尝试次数'));
    expect((within(side()).getByRole('button', { name: '保存' }) as HTMLButtonElement)
      .disabled).toBe(true);
  });

  it('切到另一个 Agent 时输入框跟着换，不留上一个的值', async () => {
    /*
     * 限额是**每个 Agent 各自**的。输入框不跟着切，用户会对着 A 的数字
     * 按下保存却写到 B 上。
     */
    const user = userEvent.setup();
    renderCenter({
      agents: [
        agentStub('prose_writer', 'writing', { maxCost: 1 }),
        agentStub('summarizer', 'memory', { maxCost: 9 }),
      ],
    });

    expect((within(side()).getByLabelText('单次成本上限') as HTMLInputElement).value).toBe('1');
    /*
     * 限定在左栏树里点：同一个 Agent 在树、泳道图两处都有按钮，
     * 不限定作用域会报「找到多个」，而那个报错看起来像组件渲染了重复节点。
     */
    await user.click(screen.getByRole('button', { name: /摘要整理.*定稿后/ }));
    expect((within(side()).getByLabelText('单次成本上限') as HTMLInputElement).value).toBe('9');
  });

  it('说清上限拦的是重试，不是让任务失败', () => {
    /*
     * 后端的行为是「超限后不再重试」，已经拿到的合格产出不作废。文案说成
     * 「超支就失败」会让用户把上限设得过高来「保证任务能完成」。
     */
    renderCenter({ agents: [agentStub('prose_writer', 'writing')] });

    expect(within(side()).getByText(/失败后的重试/)).toBeTruthy();
    expect(within(side()).getByText(/总次数/)).toBeTruthy();
  });
});
