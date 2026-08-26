/**
 * 模型中心左栏测试。
 *
 * ## 要守的三件事
 *
 * 1. **未实现的菜单项仍可点，点开要说明为什么。** 一个没有解释的置灰项，
 *    用户会当成功能坏了。
 * 2. **「0 个模型」的 Provider 要看得出来。** 只显示名字的话，用户会以为
 *    它已经可用，而实际下面还没有任何模型条目。
 * 3. **不画分母是编的进度条。** 设计稿底部是「12.8M/50M(25%)」，那个分母是
 *    预算上限，得由用户填。硬编码一个示例值当上限，比不画进度条更糟。
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { ModelCenterRail } from '@/features/settings/ModelCenterRail';
import {
  MODEL_CENTER_PAGES, pageMetaOf, type ModelCenterPage,
} from '@/features/settings/modelCenterPages';
import type { UsageSummary } from '@/types/inspector';
import type { ProviderView } from '@/types/models';

function provider(overrides: Partial<ProviderView> = {}): ProviderView {
  return {
    provider_id: 'p1',
    provider_type: 'openai_compatible',
    display_name: '供应商甲',
    base_url: 'https://example.invalid',
    enabled: true,
    has_api_key: true,
    api_key_last4: 'a1b2',
    model_count: 1,
    created_at: '2026-08-21T10:00:00',
    updated_at: '2026-08-21T10:00:00',
    ...overrides,
  } as ProviderView;
}

function usage(overrides: Partial<UsageSummary> = {}): UsageSummary {
  return {
    project_id: null,
    run_count: 12,
    input_tokens: 8_000_000,
    output_tokens: 4_800_000,
    cached_tokens: 0,
    total_tokens: 12_800_000,
    cost: 8.42,
    retry_count: 0,
    failed_runs: 0,
    runs_without_cost: 0,
    cost_is_partial: false,
    first_run_at: null,
    last_run_at: null,
    by_agent: [],
    by_day: [],
    recent_runs: [],
    message: '共 12 次调用。',
    ...overrides,
  };
}

function renderRail(overrides: {
  providers?: ProviderView[];
  usage?: UsageSummary | null;
  onPageChange?: (page: ModelCenterPage) => void;
  onSelectProvider?: (id: string) => void;
  enabledModelCount?: (id: string) => number;
} = {}) {
  const onPageChange = overrides.onPageChange ?? vi.fn();
  const onSelectProvider = overrides.onSelectProvider ?? vi.fn();
  const result = render(<ModelCenterRail
    page="models"
    onPageChange={onPageChange}
    providers={overrides.providers ?? [provider()]}
    selectedProviderId="p1"
    onSelectProvider={onSelectProvider}
    enabledModelCount={overrides.enabledModelCount ?? (() => 2)}
    usage={overrides.usage === undefined ? usage() : overrides.usage}
  />);
  return { ...result, onPageChange, onSelectProvider };
}

describe('七项菜单', () => {
  it('七项全部列出，每项的说明都能拿到', () => {
    renderRail();
    expect(MODEL_CENTER_PAGES).toHaveLength(7);
    for (const item of MODEL_CENTER_PAGES) {
      const button = screen.getByRole('button', { name: new RegExp(`^${item.label}`) });
      expect(button).toBeTruthy();
      /*
       * 说明现在挂在 title 上，不再是菜单项里的第二行。
       *
       * 设计稿的左导航是单行（`.ov-nav-item`）——八项各带一整句说明会把
       * 左栏撑得很高，而那些说明用户看一次就够了。这条断言要保的是
       * 「说明没丢」，不是「说明在哪一行」，所以查 title 而不是查文本节点。
       */
      expect(button.getAttribute('title')).toBe(item.hint);
    }
  });

  it('当前页用 aria-current 标出，不只靠颜色', () => {
    renderRail();
    const active = screen.getByRole('button', { name: /^模型管理/ });
    expect(active.getAttribute('aria-current')).toBe('page');
    expect(screen.getByRole('button', { name: /^模型路由/ }).getAttribute('aria-current'))
      .toBeNull();
  });

  it('点菜单项上报页面切换', async () => {
    const { onPageChange } = renderRail();
    await userEvent.click(screen.getByRole('button', { name: /^调用统计/ }));
    expect(onPageChange).toHaveBeenCalledWith('usage');
  });

  it('未实现的项标出来，但仍然可点', async () => {
    /*
     * 一个点不动的灰字，用户会当成功能坏了。所以标记 + 可点 + 点开有解释，
     * 三者缺一不可。解释文案本身在 modelCenterPages.ts 里，
     * 由下面「未实现的页面」那一组断言。
     */
    const { onPageChange } = renderRail();
    const verify = screen.getByRole('button', { name: /^模型验真/ });
    expect((verify as HTMLButtonElement).disabled).toBe(false);
    expect(verify.textContent).toContain('未做');

    await userEvent.click(verify);
    expect(onPageChange).toHaveBeenCalledWith('verify');
  });
});

describe('未实现的页面必须给出理由', () => {
  it('模型验真的理由说清「为什么这个做法是错的」', () => {
    // 只写「暂未实现」等于没说。用户下次还会问同一个问题。
    const reason = pageMetaOf('verify').pending ?? '';
    expect(reason).toContain('能力');
    expect(reason).toContain('身份');
    expect(reason).toContain('分词器');
  });

  it('只有模型验真一项标为未做', () => {
    /*
     * 备用策略已经做了（候选登记 + 失败时弹确认）。模型验真仍未做，
     * 理由是最直观的那个做法本身是错的——见上一条用例。
     */
    const pending = MODEL_CENTER_PAGES.filter(item => item.pending !== undefined);
    expect(pending.map(item => item.id)).toEqual(['verify']);
  });
});

describe('Provider 列表', () => {
  it('显示启用的模型数，0 个时标出来', () => {
    // 只显示名字的话，用户会以为这个 Provider 已经可用。
    renderRail({
      providers: [provider(), provider({ provider_id: 'p2', display_name: '供应商乙' })],
      enabledModelCount: id => (id === 'p1' ? 2 : 0),
    });
    expect(screen.getByText('2 个')).toBeTruthy();
    expect(screen.getByText('无模型')).toBeTruthy();
  });

  it('停用的 Provider 标出来', () => {
    renderRail({ providers: [provider({ enabled: false })] });
    expect(screen.getByText('已停用')).toBeTruthy();
  });

  it('点一个 Provider 上报选择', async () => {
    const { onSelectProvider } = renderRail({
      providers: [provider(), provider({ provider_id: 'p2', display_name: '供应商乙' })],
    });
    await userEvent.click(screen.getByRole('button', { name: /供应商乙/ }));
    expect(onSelectProvider).toHaveBeenCalledWith('p2');
  });

  it('没有 Provider 时指向添加它的地方', () => {
    renderRail({ providers: [] });
    expect(screen.getByText(/到「API 管理」里添加一个/)).toBeTruthy();
  });
});

describe('本月用量', () => {
  it('显示 token、费用与调用次数', () => {
    renderRail();
    expect(screen.getByText('12.8M')).toBeTruthy();
    expect(screen.getByText(/8\.42/)).toBeTruthy();
    expect(screen.getByText('12 次')).toBeTruthy();
  });

  it('不画进度条，并说明为什么', () => {
    /*
     * 设计稿底部是「12.8M/50M(25%)」。50M 与 $50 都是设计稿里的示例值，
     * 真实上限得由用户填。硬编码一个示例当上限，用户会据此判断
     * 「我还有 75% 额度」——那个结论完全没有依据。
     */
    const { container } = renderRail();
    expect(container.querySelector('progress')).toBeNull();
    expect(screen.getByText(/不画进度条/)).toBeTruthy();
    expect(container.textContent).not.toContain('50M');
  });

  it('金额不完整时常驻标记与说明，不靠 hover', () => {
    renderRail({ usage: usage({ cost_is_partial: true, runs_without_cost: 3 }) });
    expect(screen.getByText('偏低')).toBeTruthy();
    expect(screen.getByText(/有 3 次调用没有价格配置/)).toBeTruthy();
  });

  it('0 次调用与取不到统计说成两句不同的话', () => {
    // 前者是事实，后者是故障。混成一句会让用户以为自己没花钱。
    const { unmount } = render(<ModelCenterRail
      page="models" onPageChange={vi.fn()} providers={[provider()]}
      selectedProviderId="p1" onSelectProvider={vi.fn()} enabledModelCount={() => 1}
      usage={usage({ run_count: 0 })}
    />);
    expect(screen.getByText('还没有调用记录。')).toBeTruthy();
    unmount();

    render(<ModelCenterRail
      page="models" onPageChange={vi.fn()} providers={[provider()]}
      selectedProviderId="p1" onSelectProvider={vi.fn()} enabledModelCount={() => 1}
      usage={null}
    />);
    expect(screen.getByText('用量统计还没取到。')).toBeTruthy();
  });
});
