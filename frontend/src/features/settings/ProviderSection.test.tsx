/**
 * Provider 管理段测试。
 *
 * ## 这些用例是从左栏搬过来的
 *
 * Provider 选择曾经画在模型中心左栏里（`ModelCenterRail`），于是守卫也写在
 * 那边。左栏按设计稿 `#scrModels` 收回成八项纯导航后，选择器归到这里——
 * 这一页本来就在管 Provider。守的还是同一批事实，措辞按新宿主改过：
 *
 * 1. **「0 个模型」的 Provider 要看得出来。** 只显示名字的话，用户会以为它
 *    已经可用，而实际下面还没有任何模型条目。
 * 2. **停用的 Provider 要标出来。** 一个看起来正常的条目其实不参与任何调用。
 * 3. **点一个 Provider 要上报选择。** 这一屏后续所有步骤都以「当前 Provider」为轴。
 * 4. **一个都没有时要指向添加它的地方**，而不是只显示一句「空」。
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import {
  EMPTY_PROVIDER_FORM, ProviderSection, type ProviderFormState,
} from '@/features/settings/ProviderSection';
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
    requires_api_key: true,
    model_count: 1,
    last_test_success: null,
    last_tested_at: null,
    ...overrides,
  };
}

function renderSection(overrides: {
  providers?: ProviderView[];
  selectedProviderId?: string;
  form?: ProviderFormState;
  onSelect?: (id: string) => void;
  enabledModelCount?: (id: string) => number;
} = {}) {
  const onSelect = overrides.onSelect ?? vi.fn();
  const result = render(<ProviderSection
    providers={overrides.providers ?? [provider()]}
    selectedProviderId={overrides.selectedProviderId ?? 'p1'}
    form={overrides.form ?? EMPTY_PROVIDER_FORM}
    editingId={null}
    disabled={false}
    onFormChange={vi.fn()}
    onSelect={onSelect}
    onSubmit={vi.fn()}
    onEdit={vi.fn()}
    onCancelEdit={vi.fn()}
    onDelete={vi.fn()}
    enabledModelCount={overrides.enabledModelCount ?? (() => 2)}
  />);
  return { ...result, onSelect };
}

describe('Provider 列表', () => {
  it('显示启用的模型数，0 个也照实说', () => {
    /*
     * 只显示名字的话，用户会以为这个 Provider 已经可用。
     *
     * 数字在 `<b>` 里，与两侧文字是不同的节点，所以按 `.provider-facts`
     * 整段取 textContent 再匹配——用 getByText('0 个启用') 取不到，
     * 它默认只看元素的直接文本子节点。
     */
    const { container } = renderSection({
      providers: [provider(), provider({ provider_id: 'p2', display_name: '供应商乙' })],
      enabledModelCount: id => (id === 'p1' ? 2 : 0),
    });
    const facts = Array.from(container.querySelectorAll('.provider-facts'))
      .map(node => node.textContent ?? '');
    expect(facts).toHaveLength(2);
    /*
      文案从「2 个启用 / 共 3 个」变成表格里的「2 启用」＋副行「共 3 个」：
      列表换成了设计稿的 `.rtbl` 栅格表，这一格只有 78px。守的东西没变——
      启用数看得见，0 个照实说。
    */
    expect(facts[0]).toMatch(/2\s*启用/);
    expect(facts[1]).toMatch(/0\s*启用/);
    // 总数也还在，两个数不能只剩一个：只给启用数分不出「另外几个是停用的」。
    expect(facts[0]).toMatch(/共\s*1\s*个/);
  });

  it('停用的 Provider 标出来', () => {
    // 不标的话，它看起来和能用的一模一样，但它不参与任何调用。
    renderSection({ providers: [provider({ enabled: false })] });
    expect(screen.getByText('已停用')).toBeTruthy();
  });

  it('没配 Key 时区分「未配置」与「无需」', () => {
    /*
     * 本机无鉴权端点（Ollama / llama.cpp / LM Studio 之类）本来就不要凭据。
     * 把「无需」显示成「未配置」，用户会去找一个根本不存在的问题；
     * 而反过来把「未配置」说成「无需」，会掩盖一个真的漏填。
     */
    renderSection({
      providers: [
        provider({ has_api_key: false, requires_api_key: true }),
        provider({
          provider_id: 'p2', display_name: '本机嵌入',
          base_url: 'http://127.0.0.1:11434',
          has_api_key: false, requires_api_key: false,
        }),
      ],
    });

    expect(screen.getByText('未配置')).toBeTruthy();
    expect(screen.getByText('无需')).toBeTruthy();
  });

  it('点一个 Provider 上报选择', async () => {
    const { onSelect } = renderSection({
      providers: [provider(), provider({ provider_id: 'p2', display_name: '供应商乙' })],
      selectedProviderId: 'p1',
    });
    // 未选中的那张卡上按钮写「选中并操作」，选中的那张写「当前操作对象」。
    await userEvent.click(screen.getByRole('button', { name: '选中并操作' }));
    expect(onSelect).toHaveBeenCalledWith('p2');
  });

  it('没有 Provider 时指向添加它的地方', () => {
    renderSection({ providers: [] });
    expect(screen.getByText(/先在下面添加一个/)).toBeTruthy();
  });

  it('上次测试时间按本地时区缩短显示，不直接渲染 ISO 串', () => {
    /*
     * 后端给的是**带 Z 的 UTC** ISO 串。这一条守两件事，两件都出过问题的样子：
     *
     * 1. 不能原样渲染。状态列只有 108px 而 `.route-st` 是 nowrap，
     *    整串会压到右边三个操作钮上，把「当前操作对象」盖掉一半。
     * 2. 不能靠截字符串缩短。那样显示的是 UTC，本机 +0800 会少八个小时——
     *    一个看起来完全正常的错时间，没有人会去怀疑它。
     */
    const iso = '2026-08-19T15:27:47.686954Z';
    renderSection({
      providers: [provider({ last_test_success: true, last_tested_at: iso })],
    });

    /* 退回直接渲染会被这两条立刻抓住（年份也不该占宽度）。 */
    expect(screen.queryByText(iso)).toBeNull();
    expect(screen.queryByText(/2026/)).toBeNull();

    /*
     * 显示的必须是本地时区换算后的时分，不是 ISO 串里那个 15 点。
     * 用 `getHours()` 独立算期望值——跟着实现抄一遍 `toLocaleString`
     * 等于什么都没测。
     */
    const at = new Date(iso);
    const hhmm = `${String(at.getHours()).padStart(2, '0')}:${
      String(at.getMinutes()).padStart(2, '0')}`;
    expect(screen.getByText(new RegExp(hhmm), { selector: '.slug' })).toBeTruthy();
  });
});
