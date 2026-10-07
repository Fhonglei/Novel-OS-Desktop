/**
 * 红线管理页测试。
 *
 * 这一页的存在理由是那句槽位状态说明，不是那张表格（见 RedlinePage.tsx 文件头）。
 * 所以断言重心在「机制生不生效说清了没有」，而不只是「表格渲染出来了」：
 * 一页只列规则、不说「模型层其实没接」，会让用户以为红线已经在被 AI 检查。
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { RedlinePage } from '@/features/settings/RedlinePage';
import type { AssetView } from '@/types/inspector';
import type { ReadinessReport } from '@/types/models';

vi.mock('@/services/inspectorClient', () => ({
  fetchAssets: vi.fn(),
}));

import { fetchAssets } from '@/services/inspectorClient';

/*
 * 每个用例前清 mock。
 *
 * 不清的话调用次数会跨用例累积：「没选项目时不发请求」会看到前面用例留下的
 * 7 次调用，「刷新会重新拉取」的 1→2 变成 12→13。两条断言都会失败，
 * 而失败原因与被测行为无关——排查会被带到组件上去。
 */
beforeEach(() => {
  vi.clearAllMocks();
});

function asset(overrides: Partial<AssetView> & { payload?: Record<string, unknown> } = {}): AssetView {
  return {
    asset_id: overrides.asset_id ?? 'r1',
    project_id: 'p1',
    asset_type: 'redline',
    name: overrides.name ?? '未成年角色',
    summary: null,
    payload: overrides.payload ?? { statement: '主角不得杀害未成年角色', redline_type: '剧情', scope: 'global' },
    status: overrides.status ?? 'canon',
    lifecycle: 'active',
    proposed_by_agent: null,
    proposed_in_run: null,
    canon_since_chapter: 1,
    tags: [],
    created_at: null,
    updated_at: null,
    allowed_transitions: [],
    // 红线永远注入、不可裁剪（规格 11.2 第 1 项），所以这里恒为 true。
    affects_generation: true,
  };
}

const BOUND: ReadinessReport = {
  ready: true, unbound_required_slots: [], unbound_optional_slots: [],
  blocked_features: [], degraded_features: [], provider_issues: [],
};
const UNBOUND: ReadinessReport = {
  ready: false, unbound_required_slots: ['continuity_check'], unbound_optional_slots: [],
  blocked_features: [], degraded_features: [], provider_issues: [],
};

function renderPage(overrides: {
  projectId?: string;
  readiness?: ReadinessReport | null;
  onOpenBibleRedlines?: () => void;
} = {}) {
  const onOpen = overrides.onOpenBibleRedlines ?? vi.fn();
  const result = render(<RedlinePage
    projectId={overrides.projectId ?? 'p1'}
    readiness={overrides.readiness === undefined ? BOUND : overrides.readiness}
    onOpenBibleRedlines={onOpen}
  />);
  return { ...result, onOpen };
}

describe('槽位状态必须说清机制生不生效', () => {
  beforeEach(() => {
    vi.mocked(fetchAssets).mockResolvedValue([asset()]);
  });

  it('专项槽位未绑定不能抹去综合审稿的红线覆盖', async () => {
    renderPage({ readiness: UNBOUND });
    expect(await screen.findByText(/综合审稿覆盖质量、连续性与红线/)).toBeTruthy();
    // 专项默认不运行，配置状态不能冒充本轮已审。
    expect(screen.getByText(/主动勾选/)).toBeTruthy();
  });

  it('专项槽位已绑定仍需明确实际运行状态', async () => {
    renderPage({ readiness: BOUND });
    expect(await screen.findByText(/配置可用不代表本轮已经运行/)).toBeTruthy();
  });

  it('readiness 读不到时不得假装正常', async () => {
    /*
     * 关键一条：读不到绑定状态时，绝不能显示「已生效」。
     * 用户据此以为红线在被检查，而实际可能根本没接——
     * 这种错误的安心比一个明确的「不确定」危险得多。
     */
    renderPage({ readiness: null });
    expect(await screen.findByText(/模型是否可用按实际审稿操作检查/)).toBeTruthy();
    expect(screen.queryByText(/规则层与模型层都生效/)).toBeNull();
  });
});

describe('列表内容', () => {
  it('规则那一列显示 statement，不是资产名', async () => {
    /*
     * 名字是给人索引用的短标签（「未成年角色」），而要判定的是那句完整的
     * 禁止陈述。显示名字会让这一页看起来像一份标签列表，失去判定依据。
     */
    vi.mocked(fetchAssets).mockResolvedValue([asset()]);
    renderPage();
    expect(await screen.findByText('主角不得杀害未成年角色')).toBeTruthy();
  });

  it('待确认的提案不得显示成「启用」', async () => {
    /*
     * 提案还没有约束力。显示成「启用」会让用户以为已经在拦了，
     * 于是不去确认它——而不确认它就永远不生效。
     */
    vi.mocked(fetchAssets).mockResolvedValue([
      asset({ asset_id: 'r2', status: 'candidate' }),
    ]);
    renderPage();
    expect(await screen.findByText('待确认')).toBeTruthy();
    expect(screen.queryByText('启用')).toBeNull();
  });

  it('缺 statement 时退回名字，不渲染空行', async () => {
    vi.mocked(fetchAssets).mockResolvedValue([
      asset({ asset_id: 'r3', name: '兜底名', payload: {} }),
    ]);
    renderPage();
    expect(await screen.findByText('兜底名')).toBeTruthy();
  });

  it('scope 未知时原样显示，不谎报「全书」', async () => {
    // 把范围不明的红线说成全局生效，是比显示原值更危险的猜测。
    vi.mocked(fetchAssets).mockResolvedValue([
      asset({ asset_id: 'r4', payload: { statement: 'x', scope: 'weird_scope' } }),
    ]);
    renderPage();
    expect(await screen.findByText('weird_scope')).toBeTruthy();
  });
});

describe('空态与错误态', () => {
  it('没选项目时说清红线是项目级的', async () => {
    renderPage({ projectId: '' });
    expect(await screen.findByText(/先选一个项目/)).toBeTruthy();
    // 没选项目时不该发请求。
    expect(fetchAssets).not.toHaveBeenCalled();
  });

  it('没有红线时给出去添加的入口', async () => {
    vi.mocked(fetchAssets).mockResolvedValue([]);
    const { onOpen } = renderPage();
    const button = await screen.findByRole('button', { name: '去设定页添加' });
    await userEvent.click(button);
    expect(onOpen).toHaveBeenCalled();
  });

  it('读取失败时给中文原因与重试', async () => {
    vi.mocked(fetchAssets).mockRejectedValue(new Error('调用后端接口失败：数据库忙'));
    renderPage();
    expect(await screen.findByText(/数据库忙/)).toBeTruthy();
    expect(screen.getByRole('button', { name: '重试' })).toBeTruthy();
  });
});

describe('增删改回设定页做', () => {
  beforeEach(() => {
    vi.mocked(fetchAssets).mockResolvedValue([asset()]);
  });

  it('「添加红线」跳设定页，不在本页开表单', async () => {
    /*
     * 红线是 Canon 资产，写入必须经 State Manager 且必须带变更原因
     * （最高原则 11、12）。在这里做一套编辑表单等于把那条通路复制一份，
     * 两份迟早分叉。
     */
    const { onOpen } = renderPage();
    await userEvent.click(await screen.findByRole('button', { name: '添加红线' }));
    expect(onOpen).toHaveBeenCalled();
  });

  it('「编辑」也跳设定页', async () => {
    const { onOpen } = renderPage();
    await userEvent.click(await screen.findByRole('button', { name: '编辑' }));
    expect(onOpen).toHaveBeenCalled();
  });

  it('刷新会重新拉取', async () => {
    renderPage();
    await waitFor(() => { expect(fetchAssets).toHaveBeenCalledTimes(1); });
    await userEvent.click(screen.getByRole('button', { name: '刷新' }));
    await waitFor(() => { expect(fetchAssets).toHaveBeenCalledTimes(2); });
  });

  it('取全部状态，不过滤掉待确认的提案', async () => {
    // 一条等着确认的红线和一条已生效的，在「机制是否生效」上意义不同，
    // 所以不能只取 canon。
    renderPage();
    await waitFor(() => {
      expect(fetchAssets).toHaveBeenCalledWith('p1', 'redline');
    });
  });
});
