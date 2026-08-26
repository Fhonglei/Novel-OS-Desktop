/**
 * Agent 中心测试（交接文档阶段 8）。
 *
 * ## 这里守的四件事
 *
 * 1. **数量与分类来自真实 API**。前端不写死一份 Agent 清单——写死的那份
 *    必然与库里漂移，而漂移的表现是「界面上有这个 Agent，实际不存在」。
 * 2. **两个折叠区独立且可同时展开**，不是互斥 Accordion。
 * 3. **不留无效按钮**：「单独运行」置灰并写明缺什么；「配置」只跳真能改的地方。
 * 4. **AI 味检测显示三层**，未绑定时是降级而非故障（黄色不是红色）。
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { AgentCenter } from '@/features/agents/AgentCenter';
import { EMPTY_WORKFLOW, type WorkflowState } from '@/features/agents/WorkflowTimeline';
import type { AgentModelStatus, CapabilitySlot, ResolvedBy } from '@/types/models';

function agentStub(
  agentId: string,
  group: string,
  options: { resolvedBy?: ResolvedBy | null; slot?: CapabilitySlot; error?: string } = {},
): AgentModelStatus {
  const resolvedBy = options.resolvedBy === undefined ? 'capability_slot' : options.resolvedBy;
  return {
    agent_id: agentId,
    agent_name: `代号 ${agentId}`,
    agent_group: group,
    capability_slot: options.slot ?? 'creative_longform',
    requires_structured_output: true,
    requires_streaming: false,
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
        price_input_per_1m: null,
        price_output_per_1m: null,
      },
      resolved_by: resolvedBy,
      warnings: [],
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
  onOpenPrompts?: () => void;
  onOpenSettings?: () => void;
  workflow?: WorkflowState;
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
    workflow={options.workflow ?? EMPTY_WORKFLOW}
    onRetryWorkflow={onRetryWorkflow}
  />);
  return { ...result, onRetry, onRetryWorkflow };
}

describe('数量与分类来自真实 API', () => {
  it('按 agent_group 分组，组名与数量都从数据算', () => {
    renderCenter();

    /*
     * 总数与组数现在在底部状态条上（设计稿 `.ov-status`），写成一句
     * 「共 N 个 Agent · M 组」——原先是中栏顶部两个独立的小标签。
     * 按容器取文本，不按整串取：这条断言要守的是「数字来自数据」，
     * 不是「这句话怎么排版」。
     */
    const status = document.querySelector('.ov-status');
    expect(status?.textContent).toContain('共 8 个 Agent');
    expect(status?.textContent).toContain('4 组');
    /*
     * getAllByText：改成三栏之后，组名在左侧分组树与中栏清单里各出现一次。
     * 这条断言只回答「四个组名都在不在」，出现几次是布局决定的，
     * 不该由这里顺手判死。
     */
    for (const label of ['规划与决策', '写作', '审校', '记忆与一致性']) {
      expect(screen.getAllByText(label).length).toBeGreaterThan(0);
    }
  });

  it('不出现 mockup 早期编的 7 分类名', () => {
    renderCenter();
    // 「战斗」类三个 Agent 在项目里不存在，7 分类与 4 组也是交叉切分。
    for (const fake of ['战斗', '战斗场面组', '情感组']) {
      expect(screen.queryByText(fake)).toBeNull();
    }
  });

  it('库里出现未知组时原样显示，不悄悄归到「其他」', () => {
    renderCenter({ agents: [...FOUR_GROUPS, agentStub('experiment', 'labs')] });
    /*
     * 原样显示才能被发现——归到「其他」就永远没人知道库里多了一组。
     * 「labs」会出现两次：组名（没有中文映射时用原值）与组的英文 key，
     * 两处都该有，所以用 getAllByText。
     */
    expect(screen.getAllByText('labs').length).toBeGreaterThanOrEqual(1);
    expect(document.querySelector('.ov-status')?.textContent).toContain('5 组');
  });

  it('清单为空时按「迁移没跑完」报，不显示成正常空态', () => {
    renderCenter({ agents: [] });
    expect(screen.getByText('Agent 清单是空的')).toBeTruthy();
    expect(screen.getByText(/迁移没有跑完/)).toBeTruthy();
  });

  it('读取失败时说明定义没丢，并给重试', async () => {
    const user = userEvent.setup();
    const { onRetry } = renderCenter({ agents: [], error: 'HTTP 500' });

    const alert = screen.getByRole('alert');
    expect(alert.textContent).toContain('HTTP 500');
    expect(alert.textContent).toContain('不代表它们没了');
    await user.click(screen.getByRole('button', { name: '重试' }));
    expect(onRetry).toHaveBeenCalled();
  });
});

describe('两个折叠区独立', () => {
  it('可同时展开，不是互斥 Accordion', async () => {
    const user = userEvent.setup();
    renderCenter();

    const workflow = screen.getByRole('button', { name: /当前工作流/ });
    const collab = screen.getByRole('button', { name: /Agent 协作关系/ });
    expect(workflow.getAttribute('aria-expanded')).toBe('false');
    expect(collab.getAttribute('aria-expanded')).toBe('false');

    await user.click(workflow);
    await user.click(collab);
    // 打开第二个不会关掉第一个——用户经常要同时看这两块。
    expect(workflow.getAttribute('aria-expanded')).toBe('true');
    expect(collab.getAttribute('aria-expanded')).toBe('true');
  });

  it('工作流那一区不显示百分比，没有任务时给空态而不是假进度', async () => {
    const user = userEvent.setup();
    renderCenter();
    await user.click(screen.getByRole('button', { name: /当前工作流/ }));

    /*
     * 设计稿在这块旁边写着「不显示百分比——后端只给阶段与耗时」。
     * 算一个百分比出来会被读成「还剩多久」，而它并不是那个意思。
     * 没有任务在跑时给空态，也不画一条 0% 的进度槽。
     */
    expect(screen.getByText('还没有跑过工作流')).toBeTruthy();
    expect(screen.getByText(/不显示百分比/)).toBeTruthy();
    expect(document.querySelector('.home-progress-track')).toBeNull();
  });

  it('协作关系那一区说明写入 Canon 必须经用户确认', async () => {
    const user = userEvent.setup();
    renderCenter();
    await user.click(screen.getByRole('button', { name: /Agent 协作关系/ }));
    expect(screen.getByText(/写入 Canon 必须经/)).toBeTruthy();
  });
});

describe('只读边界与无效按钮', () => {
  it('顶部写明这一页只读，且权限编辑不在这里', () => {
    renderCenter();
    expect(screen.getByText(/这一页只读/)).toBeTruthy();
    expect(screen.getByText(/改完存不进去/)).toBeTruthy();
  });

  it('没有创建、删除、权限编辑的入口', () => {
    renderCenter();
    for (const name of [/新建 Agent/, /^删除$/, /编辑权限/, /权限设置/]) {
      expect(screen.queryByRole('button', { name })).toBeNull();
    }
  });

  /**
   * 动作按钮只在**右栏详情**里出现，对选中的那一个出现一次。
   *
   * 原先每一行都带一组「改 Prompt / 改模型绑定 / 单独运行」，三十行就是
   * 同一组按钮重复三十遍：屏幕被按钮塞满，真正要读的信息（谁被阻断了）
   * 反而看不见。设计稿把动作放右栏，正是这个原因。
   */
  async function selectFirstAgent(user: ReturnType<typeof userEvent.setup>) {
    const rows = document.querySelectorAll('.ov-nav .ag-item');
    await user.click(rows[0] as Element);
  }

  it('「单独运行」说明缺什么，而不是留一个点了会失败的按钮', async () => {
    const user = userEvent.setup();
    renderCenter();
    await selectFirstAgent(user);

    // 置灰或不给，都要说明缺什么，不能只是消失（规格 18.5、23.1）。
    expect(screen.getByText(/单独运行某个 Agent 暂不可用/)).toBeTruthy();
    expect(screen.getByText(/没有对应端点/)).toBeTruthy();
  });

  it('不给回调时不渲染跳转按钮，避免点了没反应', async () => {
    const user = userEvent.setup();
    renderCenter();
    await selectFirstAgent(user);
    expect(screen.queryByRole('button', { name: '改 Prompt' })).toBeNull();
    expect(screen.queryByRole('button', { name: '改模型绑定' })).toBeNull();
  });

  it('给了回调则「改 Prompt」跳 Prompt 编辑器', async () => {
    const onOpenPrompts = vi.fn();
    const user = userEvent.setup();
    renderCenter({ onOpenPrompts });
    await selectFirstAgent(user);

    await user.click(screen.getByRole('button', { name: '改 Prompt' }));
    expect(onOpenPrompts).toHaveBeenCalled();
  });

  it('动作按钮只出现一次，不在每行重复', async () => {
    /*
     * 回归锁。把动作搬回行里会让这条红：三十行 × 两个按钮 = 六十个，
     * 而屏幕上真正需要的是「选中的那一个能做什么」。
     */
    const user = userEvent.setup();
    renderCenter({ onOpenPrompts: vi.fn(), onOpenSettings: vi.fn() });
    await selectFirstAgent(user);

    expect(screen.getAllByRole('button', { name: '改 Prompt' })).toHaveLength(1);
    expect(screen.getAllByRole('button', { name: '改模型绑定' })).toHaveLength(1);
  });
});

describe('解析状态', () => {
  it('解析不出模型的说明会阻断，且不回退内置模型', () => {
    renderCenter({ agents: [agentStub('blocked_one', 'writing', { resolvedBy: null })] });
    const text = screen.getByText(/解析不出可用模型/).textContent ?? '';
    expect(text).toContain('阻断');
    expect(text).toContain('不会回退到任何内置模型');
  });

  it('顶部汇总解析不出模型的个数', () => {
    renderCenter({
      agents: [
        agentStub('a', 'writing', { resolvedBy: null }),
        agentStub('b', 'writing'),
      ],
    });
    expect(screen.getByText(/1 个解析不出模型/)).toBeTruthy();
  });

  it('显示 wire_model_id 与解析来源', () => {
    renderCenter({ agents: [agentStub('a', 'writing', { resolvedBy: 'run_override' })] });
    expect(screen.getByText('wire-m1')).toBeTruthy();
    expect(screen.getByText('本次任务临时指定')).toBeTruthy();
  });

  it('不显示没有数据源的温度与 top_p', () => {
    const { container } = renderCenter();
    // 这两个字段存在 agents 表里但没有 API 出口，编一个数出来是假信息。
    expect(container.textContent).not.toMatch(/温度\s*[\d.]/);
    expect(container.textContent).not.toMatch(/top_p/i);
  });
});

describe('AI 味检测三层（可选槽位降级）', () => {
  it('已绑定时三层全通，模式是三项检测', () => {
    renderCenter({ aiStyleSlotBound: true });
    expect(screen.getByText(/当前模式：模型 \+ 规则 \+ 统计检测/)).toBeTruthy();
    expect(screen.getByText(/已绑定，用模型判断 AI 味/)).toBeTruthy();
  });

  it('未绑定时三层分别标注，模式降为两项', () => {
    renderCenter({ aiStyleSlotBound: false });
    expect(screen.getByText(/当前模式：规则 \+ 统计检测/)).toBeTruthy();
    expect(screen.getByText(/未绑定 —— 这一层不启用/)).toBeTruthy();
    // 三层都要在，不能只显示一句「不可用」。
    for (const layer of ['模型层', '规则层', '统计层']) {
      expect(screen.getByText(layer)).toBeTruthy();
    }
  });

  it('未绑定是降级不是故障——用警示色，并说明结论仍有效', () => {
    const { container } = renderCenter({ aiStyleSlotBound: false });
    expect(container.querySelector('.ac-aistyle.is-degraded')).not.toBeNull();
    expect(screen.getByText(/降级运行/)).toBeTruthy();
    expect(screen.getByText(/规则层与统计层的结论仍然有效/)).toBeTruthy();
  });
});

/**
 * 左栏搜索（设计稿 `.tree-search`）。
 *
 * 30 个 Agent 分四组，找某一个得先猜它在哪组。这一组钉住两件事：
 * 过滤真的收窄了树，以及**状态条的总数不跟着搜索变**——
 * 搜索时状态条报的是「这个项目有多少 Agent」，跟着变会让人以为 Agent 少了。
 */
describe('左栏搜索', () => {
  it('按 Agent 名过滤，不匹配的不显示', async () => {
    const user = userEvent.setup();
    renderCenter({
      agents: [
        agentStub('prose_writer', 'writing'),
        agentStub('plot_planner', 'planning'),
      ],
    });

    const nav = screen.getByLabelText('Agent 分组');
    expect(within(nav).getByText('代号 plot_planner')).toBeTruthy();

    await user.type(screen.getByLabelText('搜索 Agent'), 'prose');
    expect(within(nav).queryByText('代号 plot_planner')).toBeNull();
    expect(within(nav).getByText('代号 prose_writer')).toBeTruthy();
  });

  it('也能按 agent_id 搜——用户常记得 id 而不是中文名', async () => {
    const user = userEvent.setup();
    renderCenter({
      agents: [
        agentStub('continuity_checker', 'review'),
        agentStub('prose_writer', 'writing'),
      ],
    });

    await user.type(screen.getByLabelText('搜索 Agent'), 'continuity');
    const nav = screen.getByLabelText('Agent 分组');
    expect(within(nav).getByText('代号 continuity_checker')).toBeTruthy();
    expect(within(nav).queryByText('代号 prose_writer')).toBeNull();
  });

  it('搜索不改状态条的总数——那报的是项目有多少 Agent，不是搜到几个', async () => {
    const user = userEvent.setup();
    renderCenter({
      agents: [
        agentStub('prose_writer', 'writing'),
        agentStub('plot_planner', 'planning'),
        agentStub('continuity_checker', 'review'),
      ],
    });

    await user.type(screen.getByLabelText('搜索 Agent'), 'prose');
    /*
     * 跟着搜索变会让人以为 Agent 变少了。搜到几个已经体现在树里，
     * 两个数字都叫「共 N 个」是两个互相矛盾的事实。
     */
    expect(screen.getByText(/共 3 个 Agent/)).toBeTruthy();
  });

  it('搜索也不改阻断数——它是全局的就绪结论', async () => {
    const user = userEvent.setup();
    renderCenter({
      agents: [
        agentStub('prose_writer', 'writing'),
        agentStub('plot_planner', 'planning', { resolvedBy: null }),
      ],
    });

    // 搜 prose 时 plot_planner 不在树里，但它仍然是被阻断的那一个。
    await user.type(screen.getByLabelText('搜索 Agent'), 'prose');
    expect(screen.getByText(/1 个解析不出模型/)).toBeTruthy();
  });
});
