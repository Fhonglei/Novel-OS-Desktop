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
import { EMPTY_WORKFLOW, type WorkflowState } from '@/features/agents/WorkflowTimeline';
import type { AgentModelStatus, CapabilitySlot, ResolvedBy } from '@/types/models';
import type { ActivityLogEntry, JobView } from '@/types/inspector';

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
  workflow?: WorkflowState;
  activeAgentIds?: string[] | null;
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
    workflow={options.workflow ?? EMPTY_WORKFLOW}
    onRetryWorkflow={onRetryWorkflow}
    activeAgentIds={options.activeAgentIds ?? null}
    initialAgentId={options.initialAgentId ?? null}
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
    expect(status?.textContent).toContain('5 组');
    /*
     * getAllByText：改成三栏之后，组名在左侧分组树与中栏清单里各出现一次。
     * 这条断言只回答「四个组名都在不在」，出现几次是布局决定的，
     * 不该由这里顺手判死。
     */
    /*
     * 组名以后端为准：`inspector_router.py` / `editorial_service.py` /
     * 规格书 27.4 / 迁移 003 / 设计稿 GROUP_CN 全写「记忆与后处理」。
     */
    for (const label of ['剧情规划', '正文写手', '按需专项检查', '设定与记忆整理', '已有辅助与旧流程']) {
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
    expect(document.querySelector('.ov-status')?.textContent).toContain('6 组');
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

/*
 * 规格 31 个 Agent 里有 11 个只有种子行（后端 `implemented: false`）。
 * 它们永远不会跑：算进统计、画进泳道、给绑定入口，都会让用户以为有一批没配好。
 * 判据只认后端字段，这里的桩用的 id 与真实清单一致只是为了读着顺，
 * 组件本身不认 id。
 */
describe('未实现的 Agent', () => {
  const WITH_PLANNED: AgentModelStatus[] = [
    agentStub('chief_editor', 'planning', { implemented: false, resolvedBy: null }),
    agentStub('plot_planner', 'planning'),
    agentStub('prose_writer', 'writing'),
    agentStub('dialogue_writer', 'writing', { implemented: false, resolvedBy: null }),
    agentStub('continuity_checker', 'review'),
    agentStub('memory_extractor', 'memory'),
    agentStub('agent_router', 'memory', { implemented: false, resolvedBy: null }),
  ];

  it('不计入总数与阻断数，状态条单独报规划中的个数', () => {
    renderCenter({ agents: WITH_PLANNED });
    const status = document.querySelector('.ov-status')?.textContent ?? '';
    expect(status).toContain('共 4 个 Agent');
    expect(status).toContain('另有 3 个规划中（未实现）');
    /* 三个未实现的都解析不出模型，但不能因此报「3 个解析不出模型」。 */
    expect(status).not.toMatch(/解析不出模型/);
    expect(document.querySelector('.ov-nav-head .count')?.textContent).toBe('4');
  });

  it('左栏收进一个默认收起的「规划中（未实现）」分组', async () => {
    const user = userEvent.setup();
    renderCenter({ agents: WITH_PLANNED });

    const toggle = screen.getByRole('button', { name: /规划中（未实现）/ });
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(toggle.closest('.ag-cat')?.classList.contains('shut')).toBe(true);
    /* 四个已知组里不再出现它们。 */
    const tree = screen.getByRole('navigation', { name: 'Agent 分组' });
    const planning = within(tree).getByRole('button', { name: /剧情规划/ }).closest('.ag-cat')!;
    expect(within(planning as HTMLElement).queryByText('代号 chief_editor')).toBeNull();

    await user.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    const kids = toggle.closest('.ag-cat')!.querySelector('.ag-kids') as HTMLElement;
    expect(within(kids).getByText('代号 agent_router')).toBeTruthy();
  });

  it('「调度」泳道两个都未实现时整道不画，列表视图也不列它们', async () => {
    const user = userEvent.setup();
    renderCenter({ agents: WITH_PLANNED });

    const lanes = [...document.querySelectorAll('.lane-lbl')].map(node => node.textContent);
    expect(lanes).not.toContain('调度');
    expect(lanes).toContain('剧情规划');
    expect(document.querySelector('.lanes')?.textContent).not.toContain('chief_editor');

    await user.click(screen.getByRole('button', { name: '列表' }));
    const table = screen.getByRole('table', { name: 'Agent 列表' });
    expect(within(table).queryByText('代号 dialogue_writer')).toBeNull();
    expect(within(table).getByText('代号 prose_writer')).toBeTruthy();
  });

  it('开屏自动选中第一个已实现的，而不是排在最前的未实现者', () => {
    renderCenter({ agents: WITH_PLANNED });
    const detail = screen.getByRole('complementary', { name: 'Agent 详情' });
    expect(within(detail).getByRole('heading', { level: 2 }).textContent).toBe('代号 plot_planner');
  });

  it('选中未实现的只给说明，不给配置模型、运行限制与改 Prompt 的入口', () => {
    renderCenter({
      agents: WITH_PLANNED,
      initialAgentId: 'agent_router',
      onOpenPrompts: vi.fn(),
      onOpenSettings: vi.fn(),
    });
    const detail = screen.getByRole('complementary', { name: 'Agent 详情' });
    expect(detail.textContent).toContain('规划中，尚未实现');
    expect(detail.textContent).toContain('绑定模型不会生效');
    expect(within(detail).queryByRole('button', { name: '配置模型' })).toBeNull();
    expect(within(detail).queryByRole('button', { name: '改 Prompt' })).toBeNull();
    expect(within(detail).queryByText('运行限制')).toBeNull();
    expect(within(detail).getByText(/配置：未实现/)).toBeTruthy();
  });

  it('搜到规划中的 Agent 时分组自动展开', async () => {
    const user = userEvent.setup();
    renderCenter({ agents: WITH_PLANNED });
    await user.type(screen.getByRole('textbox', { name: '搜索 Agent' }), 'router');
    const toggle = screen.getByRole('button', { name: /规划中（未实现）/ });
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
  });
});

describe('两个折叠区独立', () => {
  /*
   * 默认**展开**，与设计稿一致（稿的 `aria-expanded="true"`，收起靠加
   * `.shut` 类）。之前初值是收起，于是泳道图、图例、视图切换器全藏在
   * 折叠的 body 里——屏幕上只剩两行折叠头。
   */
  it('默认都展开，与设计稿一致', () => {
    renderCenter();
    expect(screen.getByRole('button', { name: /当前工作流/ })
      .getAttribute('aria-expanded')).toBe('true');
    expect(screen.getByRole('button', { name: /Agent 协作关系/ })
      .getAttribute('aria-expanded')).toBe('true');
  });

  it('可分别收起，不是互斥 Accordion', async () => {
    const user = userEvent.setup();
    renderCenter();

    const workflow = screen.getByRole('button', { name: /当前工作流/ });
    const collab = screen.getByRole('button', { name: /Agent 协作关系/ });

    // 收起第一个不会连带收起第二个——用户经常要同时看这两块。
    await user.click(workflow);
    expect(workflow.getAttribute('aria-expanded')).toBe('false');
    expect(collab.getAttribute('aria-expanded')).toBe('true');

    await user.click(collab);
    expect(workflow.getAttribute('aria-expanded')).toBe('false');
    expect(collab.getAttribute('aria-expanded')).toBe('false');
  });

  it('工作流那一区不显示百分比，没有任务时给空态而不是假进度', () => {
    renderCenter();

    /*
     * 设计稿在这块旁边写着「不显示百分比——后端只给阶段与耗时」。
     * 算一个百分比出来会被读成「还剩多久」，而它并不是那个意思。
     * 没有任务在跑时给空态，也不画一条 0% 的进度槽。
     */
    expect(screen.getByText('还没有跑过工作流')).toBeTruthy();
    expect(screen.getByText(/不显示百分比/)).toBeTruthy();
    expect(document.querySelector('.home-progress-track')).toBeNull();
  });

  it('协作关系那一区说明写入 Canon 必须经用户确认', () => {
    renderCenter();
    expect(screen.getByText(/写入 Canon 必须经/)).toBeTruthy();
  });

  /*
   * 收起用 CSS（`.fsec.shut .fbody{display:none}`）而不是条件渲染。
   * jsdom 不算样式，所以这里断言的是「DOM 里仍在」——它保证了读屏的
   * 浏览顺序不随折叠变化，展开也不会重新挂载一遍。
   */
  it('收起是加 .shut 类，内容仍在 DOM 里', async () => {
    const user = userEvent.setup();
    const { container } = renderCenter();
    expect(container.querySelectorAll('.fsec.shut')).toHaveLength(0);

    await user.click(screen.getByRole('button', { name: /当前工作流/ }));
    expect(container.querySelectorAll('.fsec.shut')).toHaveLength(1);
    expect(screen.getByText('还没有跑过工作流')).toBeTruthy();
  });
});

describe('只读边界与无效按钮', () => {
  /*
   * 「权限只读」在右栏详情的「权限（只读）」分组里（设计稿如此）。
   * 之前它是右栏顶部一个常驻方框，占掉右栏第一屏——而右栏顶部该给
   * 「这个 Agent 用哪个模型」。这里连带守住那个分组默认收起时内容
   * 仍在 DOM（同 `.dgrp.shut` 的 CSS 收起）。
   *
   * 措辞从「这一页只读」改成「权限只读」是有意的：运行限制那一组现在真能
   * 改（有库表）。留着「这一页只读」会与屏幕上的输入框直接矛盾，而用户会
   * 相信那句话、以为自己改的东西存不进去。
   */
  it('权限分组里写明权限只读，且权限编辑不在这里', () => {
    renderCenter();
    expect(screen.getByText(/权限只读/)).toBeTruthy();
    expect(screen.getByText(/改完存不进去/)).toBeTruthy();
    expect(document.querySelector('.dgrp.shut')).not.toBeNull();
  });

  it('没有创建、删除、权限编辑的入口', () => {
    renderCenter();
    for (const name of [/新建 Agent/, /^删除$/, /编辑权限/, /权限设置/]) {
      expect(screen.queryByRole('button', { name })).toBeNull();
    }
  });

  /*
   * 动作按钮只在**右栏详情**里出现，对选中的那一个出现一次。
   *
   * 原先每一行都带一组「改 Prompt / 改模型绑定 / 单独运行」，三十行就是
   * 同一组按钮重复三十遍：屏幕被按钮塞满，真正要读的信息（谁被阻断了）
   * 反而看不见。设计稿把动作放右栏，正是这个原因。
   *
   * 不再需要先点一下选中：清单载入后自动选中第一个（设计稿的
   * `let acSel='plot_planner'` 也是开屏就有选中项）。
   */
  it('「单独运行」置灰并说明缺什么，而不是留一个点了会失败的按钮', () => {
    renderCenter();

    // 置灰而非消失，并且说明缺什么（规格 18.5、23.1）。
    const button = screen.getByRole('button', { name: '单独运行' });
    expect(button.hasAttribute('disabled')).toBe(true);
    expect(screen.getByText(/单独运行某个 Agent 暂不可用/)).toBeTruthy();
    expect(screen.getByText(/没有对应端点/)).toBeTruthy();
  });

  it('不给回调时不渲染跳转按钮，避免点了没反应', () => {
    renderCenter();
    expect(screen.queryByRole('button', { name: '改 Prompt' })).toBeNull();
    expect(screen.queryByRole('button', { name: '配置模型' })).toBeNull();
    expect(screen.queryByRole('button', { name: /查看模型路由/ })).toBeNull();
  });

  it('给了回调则「改 Prompt」跳 Prompt 编辑器', async () => {
    const onOpenPrompts = vi.fn();
    const user = userEvent.setup();
    renderCenter({ onOpenPrompts });

    await user.click(within(screen.getByRole('navigation', { name: 'Agent 分组' }))
      .getByRole('button', { name: '代号 prose_writer' }));
    await user.click(screen.getByRole('button', { name: '改 Prompt' }));
    expect(onOpenPrompts).toHaveBeenCalledWith('prose_writer');
  });

  it('动作按钮只出现一次，不在每行重复', () => {
    /*
     * 回归锁。把动作搬回行里会让这条红：三十行 × 两个按钮 = 六十个，
     * 而屏幕上真正需要的是「选中的那一个能做什么」。
     */
    renderCenter({ onOpenPrompts: vi.fn(), onOpenSettings: vi.fn() });

    expect(screen.getAllByRole('button', { name: '改 Prompt' })).toHaveLength(1);
    expect(screen.getAllByRole('button', { name: '配置模型' })).toHaveLength(1);
  });
});

describe('解析状态', () => {
  it('设定整理归入第五职责，并说明在输入设定时生成待确认提案', () => {
    renderCenter({ agents: [agentStub('setting_structurer', 'memory')] });
    const tree = screen.getByRole('navigation', { name: 'Agent 分组' });
    expect(within(tree).getByRole('button', { name: /设定与记忆整理/ })).toBeTruthy();
    expect(within(tree).queryByRole('button', { name: /独立对话助手/ })).toBeNull();
    const detail = screen.getByRole('complementary', { name: 'Agent 详情' });
    expect(within(detail).getByText(/输入或讨论设定时整理结构化提案，待作者确认/)).toBeTruthy();
    expect(within(detail).queryByText(/定稿后整理事实与摘要/)).toBeNull();
  });

  it('记忆与旧流程未配置不计入开写核心缺失数，也不改成未实现', () => {
    renderCenter({ agents: [
      agentStub('memory_extractor', 'memory', { resolvedBy: null }),
      agentStub('narrative_line_keeper', 'planning', { resolvedBy: null }),
      agentStub('prose_writer', 'writing'),
    ] });
    expect(document.querySelector('.ov-status')?.textContent).not.toContain('个核心职责解析不出模型');
    expect(screen.getByRole('navigation', { name: 'Agent 分组' }).textContent).toContain('设定与记忆整理');
    expect(screen.queryByRole('button', { name: /规划中（未实现）/ })).toBeNull();
  });

  it('解析不出模型的说明会阻断，且不回退内置模型', () => {
    renderCenter({ agents: [agentStub('blocked_one', 'writing', { resolvedBy: null })] });
    /*
     * 按右栏整体断言，不锁在某一个元素上：设计稿把「未绑定哪个槽位」、
     * 「影响是什么」、「不会回退」分成三块（`.note red` / `.kv` / `.dnote`），
     * 要求它们同处一个节点就等于要求实现别照设计稿排版。
     */
    const detail = document.querySelector('.ov-side');
    const text = detail?.textContent ?? '';
    expect(text).toContain('未绑定模型');
    expect(text).toContain('需配置模型');
    expect(text).toContain('不会回退到任何内置模型');
  });

  it('顶部汇总解析不出模型的个数', () => {
    renderCenter({
      agents: [
        agentStub('prose_writer', 'writing', { resolvedBy: null }),
        agentStub('b', 'writing'),
      ],
    });
    expect(screen.getByText(/1 个核心职责解析不出模型/)).toBeTruthy();
  });

  it('显示 wire_model_id 与解析来源', () => {
    renderCenter({ agents: [agentStub('a', 'writing', { resolvedBy: 'run_override' })] });
    /*
     * 必须限定在右栏详情里查。
     *
     * 清单载入后会自动选中第一个 Agent（设计稿开屏就有选中项），于是
     * wire_model_id 在中栏的 Agent 行与右栏详情里各出现一次，
     * 不限定作用域的 getByText 会报「找到多个」——那个报错看起来像
     * 组件渲染了重复节点，排查方向会被带偏。
     */
    const detail = document.querySelector('.ov-side');
    expect(detail).not.toBeNull();
    expect(within(detail as HTMLElement).getByText('wire-m1')).toBeTruthy();
    expect(within(detail as HTMLElement).getByText('本次任务临时指定')).toBeTruthy();
  });

  it('不显示没有数据源的温度与 top_p', () => {
    const { container } = renderCenter();
    // 这两个字段存在 agents 表里但没有 API 出口，编一个数出来是假信息。
    expect(container.textContent).not.toMatch(/温度\s*[\d.]/);
    expect(container.textContent).not.toMatch(/top_p/i);
  });
});

/**
 * AI 味检测三层（可选槽位降级）。
 *
 * 三层状态是 `ai_style_detector` 这一个 Agent 的属性，所以按设计稿它在右栏
 * 详情的「当前模型」分组里，只在选中它时出现——不是常驻中栏的卡片。
 * 于是每条都得先把它选中。
 */
describe('任务执行与模型配置分开', () => {
  function workflow(
    results: boolean[],
    overrides: Partial<JobView> = {},
  ): WorkflowState {
    const job: JobView = {
      job_id: 'job-1', project_id: 'p1', chapter_id: 'c1', job_type: 'chapter_generate',
      status: 'completed', current_node: 'write_prose', thread_id: 'thread-1',
      progress_note: null, error_type: null, error_detail: null,
      tokens_used: 10, cost_used: 0, revision_round: 0,
      created_at: '2026-09-10T00:00:00Z', updated_at: '2026-09-10T00:01:00Z',
      finished_at: '2026-09-10T00:01:00Z', ...overrides,
    };
    const entries: ActivityLogEntry[] = results.map((succeeded, index) => ({
      run_id: `run-${index}`, job_id: job.job_id, job_type: job.job_type,
      agent_id: 'prose_writer', agent_name: '正文写手', agent_group: 'writing',
      agent_group_label: '写作', node_name: 'write_prose', capability_slot: 'creative_longform',
      model_name: 'wire-model', provider: 'openai_compatible',
      status: succeeded ? 'ok' : 'model_error', status_label: succeeded ? '成功' : '调用失败',
      succeeded, latency_ms: 100, input_tokens: 5, output_tokens: 5, cost: 0,
      retry_count: index, error_type: succeeded ? null : 'upstream_5xx', error_detail: null,
      created_at: `2026-09-10T00:00:0${index}Z`,
    }));
    return {
      job,
      events: {
        job_id: job.job_id, job_type: job.job_type, job_status: job.status,
        current_node: job.current_node, entries, total_count: entries.length,
        truncated: false, message: '',
      },
      loading: false, error: null,
    };
  }

  function detail() { return screen.getByRole('complementary', { name: 'Agent 详情' }); }

  it('模型可运行但没有任务记录时，不显示成任务已完成', () => {
    renderCenter({ agents: [agentStub('prose_writer', 'writing')] });
    expect(within(detail()).getByText('配置：可运行')).toBeTruthy();
    expect(within(detail()).getByText('本次任务：未参与')).toBeTruthy();
    expect(within(detail()).queryByText(/本次任务：已完成/)).toBeNull();
  });

  it('配置后来缺失，不抹掉已有任务的真实成功记录', () => {
    renderCenter({
      agents: [agentStub('prose_writer', 'writing', { resolvedBy: null })],
      workflow: workflow([true]),
    });
    expect(within(detail()).getByText('配置：需配置模型')).toBeTruthy();
    expect(within(detail()).getByText('本次任务：已完成')).toBeTruthy();
  });

  it('用后端运行角色快照识别 write_prose，不把节点名当 Agent id', () => {
    renderCenter({
      agents: [agentStub('prose_writer', 'writing')],
      workflow: workflow([], { status: 'running', current_node: 'write_prose' }),
      activeAgentIds: ['prose_writer'],
    });
    expect(within(detail()).getByText('本次任务：运行中')).toBeTruthy();
  });

  it('任务已结束，即便 current_node 仍有值，也不显示运行中', () => {
    renderCenter({
      agents: [agentStub('prose_writer', 'writing')],
      workflow: workflow([true], { status: 'completed', current_node: 'prose_writer' }),
      activeAgentIds: ['prose_writer'],
    });
    expect(within(detail()).getByText('本次任务：已完成')).toBeTruthy();
    expect(within(detail()).queryByText('本次任务：运行中')).toBeNull();
  });

  it('重试成功显示最近结果，先前失败仍留在时间线', () => {
    renderCenter({
      agents: [agentStub('prose_writer', 'writing')],
      workflow: workflow([false, true]),
    });
    expect(within(detail()).getByText('本次任务：已完成')).toBeTruthy();
    expect(screen.getByText(/调用失败：upstream_5xx/)).toBeTruthy();
  });

  it('调用失败显示任务失败，不把模型配置一起说成失败', () => {
    renderCenter({
      agents: [agentStub('prose_writer', 'writing')],
      workflow: workflow([false], { status: 'failed' }),
    });
    expect(within(detail()).getByText('配置：可运行')).toBeTruthy();
    expect(within(detail()).getByText('本次任务：失败')).toBeTruthy();
  });

  it('记录加载失败时明确未知，不回落成未参与或已完成', () => {
    renderCenter({
      agents: [agentStub('prose_writer', 'writing')],
      workflow: { ...workflow([true]), error: '连接失败' },
    });
    expect(within(detail()).getByText('本次任务：状态未知')).toBeTruthy();
  });

  it('可选能力未配置不计入必需模型阻断数', () => {
    renderCenter({ agents: [agentStub('optional_agent', 'review', {
      resolvedBy: null, slot: 'ai_style_detection',
    })] });
    expect(document.querySelector('.ov-status')?.textContent).toContain('1 个可选能力未配置');
    expect(document.querySelector('.ov-status')?.textContent).not.toContain('会被阻断');
  });

  it('返回 Agent 中心时保留原角色', () => {
    renderCenter({ initialAgentId: 'prose_writer' });
    expect(within(detail()).getByRole('heading', { name: '代号 prose_writer' })).toBeTruthy();
  });
});

describe('AI 味检测三层（可选槽位降级）', () => {
  const AI_STYLE = agentStub('ai_style_detector', 'review', { slot: 'ai_style_detection' });

  /** 选中 AI 味检测那一个，返回右栏详情节点。 */
  async function openAiStyle(bound: boolean) {
    const user = userEvent.setup();
    renderCenter({ aiStyleSlotBound: bound, agents: [...FOUR_GROUPS, AI_STYLE] });
    /*
     * 限定在左栏分组树里点：同一个 Agent 在左树（`.ag-item`）与协作区泳道
     * （`.node`）各有一个按钮，不限定作用域会报「找到多个」。
     */
    const tree = document.querySelector('.ag-tree') as HTMLElement;
    await user.click(within(tree).getByRole('button', { name: /代号 ai_style_detector/ }));
    return document.querySelector('.ov-side') as HTMLElement;
  }

  it('已绑定时三层全通，模式是三项检测', async () => {
    const detail = await openAiStyle(true);
    /*
     * 文案被 `<b>` 切成了几段（设计稿就是这么排的），所以按整块文本断言，
     * 不用 getByText——那个会因为「文字被多个元素分隔」而失败。
     */
    expect(detail.textContent).toContain('当前模式：模型 + 规则 + 统计检测');
    expect(detail.textContent).toContain('已绑定');
  });

  it('未绑定时三层分别标注，模式降为两项', async () => {
    const detail = await openAiStyle(false);
    expect(detail.textContent).toContain('当前模式：规则 + 统计检测');
    expect(detail.textContent).toContain('未绑定');
    // 三层都要在，不能只显示一句「不可用」。
    for (const layer of ['模型层', '规则层', '统计层']) {
      expect(within(detail).getByText(layer)).toBeTruthy();
    }
  });

  it('未绑定是降级不是故障——用警示色，并说明结论仍有效', async () => {
    const detail = await openAiStyle(false);
    /*
     * 降级用设计稿的 `.note.warn`（黄）承载，不是自造的 `.is-degraded`。
     * 这里锁「是 warn 不是 red」：红色会让用户去排查一个不存在的故障。
     */
    expect(detail.querySelector('.note.warn')).not.toBeNull();
    expect(detail.querySelector('.note.red')).toBeNull();
    expect(detail.textContent).toContain('降级运行');
    expect(detail.textContent).toContain('规则层与统计层的结论仍然有效');
  });
});

/**
 * 左栏搜索（设计稿 `.tree-search`）。
 *
 * 31 个 Agent 分四组，找某一个得先猜它在哪组。这一组钉住两件事：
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
    expect(screen.getByText(/1 个核心职责解析不出模型/)).toBeTruthy();
  });
});

/**
 * 协作区的「关系图 / 列表」双视图（设计稿 `#acSeg`）。
 *
 * 之前只有关系图，稿里的列表视图与切换器都没实现——而列表那五列
 * （槽位、Prompt 版本）在关系图的节点上放不下，缺了它就没有地方逐项看。
 */
describe('协作区双视图', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(listPrompts).mockResolvedValue([{ agent_id: 'planner', current_version: 'v3' }]);
  });

  /** 展开协作区。它默认折叠，不展开看不到视图切换器。 */
  async function openCollab(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole('button', { name: /系统中的 Agent 长期怎么协作/ }));
  }

  it('默认是关系图，切换器两项都在', async () => {
    const user = userEvent.setup();
    renderCenter();
    await openCollab(user);

    const group = screen.getByRole('group', { name: '协作视图' });
    const graph = within(group).getByRole('button', { name: '关系图' });
    const list = within(group).getByRole('button', { name: '列表' });
    // 用 aria-pressed 而不是只靠 class：当前视图必须对读屏可见。
    expect(graph.getAttribute('aria-pressed')).toBe('true');
    expect(list.getAttribute('aria-pressed')).toBe('false');
  });

  it('切到列表后五列表头与稿一致', async () => {
    const user = userEvent.setup();
    renderCenter();
    await openCollab(user);
    await user.click(screen.getByRole('button', { name: '列表' }));

    const table = screen.getByRole('table', { name: 'Agent 列表' });
    const heads = within(table).getAllByRole('columnheader').map(cell => cell.textContent);
    expect(heads).toEqual(['Agent', '组', '配置 / 本次任务', '能力槽位', 'Prompt 版本']);
  });

  it('切视图不丢选中的 Agent', async () => {
    /*
     * 两个视图共用 selectedId。切一下视图就把用户刚选的 Agent 清掉、
     * 右栏详情跟着空掉，是这类双视图最常见的缺陷。
     */
    const user = userEvent.setup();
    renderCenter({ agents: [agentStub('prose_writer', 'writing')] });
    await openCollab(user);

    /*
     * 必须限定在关系图容器里点。左栏的分组树也有一个同名按钮，
     * 不限定的话 getByRole 会报「找到多个」——而那个报错看起来像
     * 组件渲染了重复节点，排查方向会被带偏。
     */
    const lanes = document.querySelector('.lanes');
    expect(lanes).not.toBeNull();
    await user.click(within(lanes as HTMLElement)
      .getByRole('button', { name: /代号 prose_writer/ }));

    await user.click(screen.getByRole('button', { name: '列表' }));
    const table = screen.getByRole('table', { name: 'Agent 列表' });
    const nameButton = within(table).getByRole('button', { name: '代号 prose_writer' });
    expect(nameButton.getAttribute('aria-pressed')).toBe('true');
  });

  it('在列表里点一行也能选中', async () => {
    const user = userEvent.setup();
    renderCenter({ agents: [agentStub('prose_writer', 'writing')] });
    await openCollab(user);
    await user.click(screen.getByRole('button', { name: '列表' }));

    const table = screen.getByRole('table', { name: 'Agent 列表' });
    await user.click(within(table).getByRole('button', { name: '代号 prose_writer' }));
    expect(within(table).getByRole('button', { name: '代号 prose_writer' })
      .getAttribute('aria-pressed')).toBe('true');
  });

  it('Prompt 版本取自真实接口，不写死', async () => {
    const user = userEvent.setup();
    vi.mocked(listPrompts).mockResolvedValue([
      { agent_id: 'prose_writer', current_version: 'v7' },
    ]);
    renderCenter({ agents: [agentStub('prose_writer', 'writing')] });
    await openCollab(user);
    await user.click(screen.getByRole('button', { name: '列表' }));

    /*
     * 列表那一列与右栏详情的「Prompt」分组读的是同一份数据，所以两处都要
     * 出现同一个版本号。不限定作用域会报「找到多个」——那个报错看起来像
     * 组件渲染了重复节点，排查方向会被带偏。
     */
    const table = screen.getByRole('table', { name: 'Agent 列表' });
    expect(await within(table).findByText('v7')).toBeTruthy();
    const detail = document.querySelector('.ov-side') as HTMLElement;
    expect(within(detail).getByText('v7')).toBeTruthy();
  });

  it('Prompt 版本读不到时那一列显示「—」，其余四列照常', async () => {
    /*
     * 为一列的可选信息把整张表判死是不合适的取舍：槽位、状态、分组
     * 这四列的数据都还在，用户仍然能用这张表。
     */
    const user = userEvent.setup();
    vi.mocked(listPrompts).mockRejectedValue(new Error('读不到 prompts'));
    renderCenter({ agents: [agentStub('prose_writer', 'writing')] });
    await openCollab(user);
    await user.click(screen.getByRole('button', { name: '列表' }));

    const table = screen.getByRole('table', { name: 'Agent 列表' });
    expect(await within(table).findByText('—')).toBeTruthy();
    // 其余列没被连带清掉。
    expect(within(table).getByText('creative_longform')).toBeTruthy();
  });

  it('开屏就拉一次 prompts，因为右栏详情也要版本号', async () => {
    /*
     * 上一版是懒加载（只在切到列表视图时拉）。改成开屏拉，是因为按设计稿
     * 右栏详情有「Prompt」分组、而右栏开屏就有内容（自动选中第一个）——
     * 懒加载会让那一行长期显示「—」，看起来像版本号丢了。
     *
     * 代价是每次打开 Agent 中心多一个请求。这是一次只读列表查询，
     * 换掉的是一处会被当成缺陷来排查的假空值。
     */
    renderCenter();
    await waitFor(() => { expect(listPrompts).toHaveBeenCalledTimes(1); });
  });

  it('来回切视图不重复拉 prompts', async () => {
    // 版本号在一次会话里不会自己变，重复拉是白发请求。
    const user = userEvent.setup();
    renderCenter();
    await openCollab(user);
    await waitFor(() => { expect(listPrompts).toHaveBeenCalledTimes(1); });
    await user.click(screen.getByRole('button', { name: '列表' }));
    await user.click(screen.getByRole('button', { name: '关系图' }));
    await user.click(screen.getByRole('button', { name: '列表' }));
    expect(listPrompts).toHaveBeenCalledTimes(1);
  });
});

/**
 * 运行限制（`agents.max_cost` / `max_retries`，规格 3.3）。
 *
 * 这一组盯的是「防线真的能被设上」：这两列此前有列无接口，`max_cost` 恒为
 * NULL，后端那道成本闸门永远不可能触发。做成可编辑之后最要紧的一条不是
 * 「能填」，而是**缺单价时必须说出上限不会生效**——静默接受一个无效的上限，
 * 用户会以为自己设了防线。
 */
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
    return document.querySelector('.ov-side') as HTMLElement;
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
    const tree = screen.getByRole('navigation', { name: 'Agent 分组' });
    await user.click(within(tree).getByRole('button', { name: /代号 summarizer/ }));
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
