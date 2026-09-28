/**
 * 调用统计页测试。
 *
 * ## 这些用例是从左栏搬过来的
 *
 * 用量摘要曾经画在模型中心左栏底部（`ModelCenterRail`），于是守卫也写在那边。
 * 左栏按设计稿 `#scrModels` 收回成八项纯导航后，用量只剩这一页一个来源，
 * 守卫跟着搬到这里。守的还是同一批事实：
 *
 * 1. **token、费用、调用次数都要显示。**
 * 2. **不画分母是编的进度条。** 设计稿底部写的是「12.8M/50M(25%)」，那个
 *    50M 是稿里的示例值，真实上限得由用户填。硬编码一个示例当上限，用户会
 *    据此判断「我还有 75% 额度」——那个结论完全没有依据。
 * 3. **金额不完整要常驻标记与说明，不靠 hover。** 他不会去 hover 一个自己
 *    不知道有问题的数字。
 * 4. **「0 次调用」与「取不到统计」说成两句不同的话。** 前者是事实，后者是
 *    故障；混成一句会让用户以为自己没花钱。
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { UsagePage } from '@/features/settings/UsagePage';
import type { UsageSummary } from '@/types/inspector';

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

function renderPage(overrides: {
  usage?: UsageSummary | null;
  loading?: boolean;
  error?: string | null;
} = {}) {
  return render(<UsagePage
    usage={overrides.usage === undefined ? usage() : overrides.usage}
    loading={overrides.loading ?? false}
    error={overrides.error ?? null}
    onReload={vi.fn()}
  />);
}

describe('用量数字', () => {
  it('三个头条数字在设计稿的 metric 卡片里', () => {
    /*
     * 次数取一个别处不会出现的值（7），否则「12 次」和「12,800,000」
     * 里的 12 会让断言自己通过。
     *
     * 断言落在 `.metric-grid` 上而不是整屏文本上：这三个数字是这一页的头条，
     * 设计稿给它们的是卡片（mockup.css:897）。只查「页面里有这个数字」的话，
     * 它们退回明细列表里挤成一团时测试照样绿。
     */
    const { container } = renderPage({ usage: usage({ run_count: 7 }) });
    const cards = container.querySelectorAll('.metric-grid .metric');
    expect(cards.length).toBe(3);
    const text = container.querySelector('.metric-grid')?.textContent ?? '';
    expect(text).toContain('12,800,000');
    expect(text).toContain('8.42');
    expect(text).toContain('调用次数');
    expect(text).toContain('7');
  });

  it('不画分母是编的进度条', () => {
    /*
     * 50M 与 $50 都是设计稿里的示例值。要画进度条得先有一个用户填的预算上限，
     * 而现在没有这个字段——所以整条都不画，而不是先拿示例值顶上。
     */
    const { container } = renderPage();
    expect(container.querySelector('progress')).toBeNull();
    expect(container.textContent).not.toContain('50M');
    expect(container.textContent).not.toContain('%');
  });

  it('金额不完整时常驻标记与说明，不靠 hover', () => {
    const { container } = renderPage({
      usage: usage({ cost_is_partial: true, runs_without_cost: 3 }),
    });
    /*
     * 标记从 `.round-tag` 换到了费用卡片的 `.metric-note.warn`（数字最显眼的
     * 位置就该带着这句），但守的还是同一件事：说明常驻可见、不藏在 hover 里。
     * 顺带钉住它是警示色而不是中性色——中性色等于默认那个偏低的金额是准的。
     */
    const note = container.querySelector('.metric-note.warn');
    expect(container.querySelector('.metric-value.is-text')?.textContent).toBe('费用未完整计价');
    expect(note?.textContent).toContain('已知费用 $8.42');
    expect(note?.textContent).toContain('3 次未计价');
    expect(screen.getByText(/有 3 次调用未计价，已知费用不代表总花费/)).toBeTruthy();
  });

  it('金额完整时不摆警示色', () => {
    // 反面：没有这一条的话，上一条只要求「有个 warn」，把它写成常亮也能过。
    const { container } = renderPage({ usage: usage({ cost_is_partial: false }) });
    expect(container.querySelector('.metric-note.warn')).toBeNull();
    expect(container.querySelectorAll('.metric-note.neutral').length).toBe(2);
  });

  it('「金额被低估」只说一次完整解释，不重复转述后端那句', () => {
    /*
     * 实测截图里这一屏曾把同一件事说了三遍：后端 `message` 的转述、费用卡的注、
     * 下面那段 .warning。三段挨着放，读起来像界面出了 bug。
     *
     * 这里钉的是「完整解释只有一处」：卡片上的注是短标记（它得贴着数字），
     * 完整的那句带次数与下一步，只许出现一次。
     */
    const { container } = renderPage({
      usage: usage({
        cost_is_partial: true,
        runs_without_cost: 3,
        // 后端在这个情形下真的会把整句话放进 message（inspector_router.py:1204）。
        message: '共 12 次调用。其中 3 次没有价格配置，金额被低估；在设置里为对应模型填写价格后金额才完整。',
      }),
    });
    const full = (container.textContent ?? '').match(/已知费用不代表总花费/g) ?? [];
    expect(full.length).toBe(1);
    expect(container.textContent).not.toContain('其中 3 次没有价格配置');
  });
});

describe('0 次调用与取不到统计是两件事', () => {
  it('0 次调用说成事实，并给出下一步', () => {
    renderPage({ usage: usage({ run_count: 0, message: '还没有任何调用记录。' }) });
    expect(screen.getByText(/还没有调用记录/)).toBeTruthy();
    // 光说「没有」不够：得让用户知道怎么才会有。
    expect(screen.getByText(/跑一次/)).toBeTruthy();
  });

  it('取不到统计时报错，不显示成 0', () => {
    // 显示成 0 会让用户以为自己没花钱，而实际是这一页坏了。
    const { container } = renderPage({ usage: null, error: '读取用量统计失败。' });
    expect(screen.getByRole('alert').textContent).toContain('读取用量统计失败');
    expect(container.querySelector('.mc-usage-totals')).toBeNull();
    expect(container.textContent).not.toContain('还没有调用记录');
  });
});
