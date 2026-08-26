/**
 * 上下文坞测试（设计稿右坞第四态）。
 *
 * ## 这里守的三件事
 *
 * 1. **裁剪必须在坞里就看得见**（规格 11.4）。坞是写作时唯一常驻可见的地方，
 *    把裁剪只放在明细屏等于要求用户主动去查才知道 AI 漏读了设定——
 *    而他不会想到要查。
 * 2. **裁剪排在来源清单之前**。排后面的话用户扫完几行来源就以为没问题了。
 * 3. **「还没构建过」与「读不到」分开**。前者是正常状态（这一章没生成过），
 *    后者是故障。显示成同一句会让用户以为数据丢了。
 */

import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ContextDock } from '@/features/dock/ContextDock';
import { fetchLatestContextPacket } from '@/services/contextClient';

vi.mock('@/services/contextClient', () => ({ fetchLatestContextPacket: vi.fn() }));

const mocked = vi.mocked(fetchLatestContextPacket);

beforeEach(() => { mocked.mockReset(); });

function packetStub(overrides: Record<string, unknown> = {}) {
  return {
    sections: [],
    truncated_sources: [],
    source_manifest: [],
    total_tokens: 14120,
    budget_limit: 24000,
    budget_plan: {
      budget_limit: 24000,
      source: 'capability_slot',
      capability_slot: 'planning_reasoning',
      note: '按槽位配置的上下文预算。',
    },
    builder_version: 'ctx-1',
    built_at: '2026-08-25T14:10:24+00:00',
    ...overrides,
  };
}

function breakdownStub() {
  return [
    {
      source_type: 'redline', label: '红线与禁止项', order: 1,
      entry_count: 6, token_count: 420, untrimmable: true, truncated_count: 0,
    },
    {
      source_type: 'semantic_search', label: '语义检索', order: 10,
      entry_count: 0, token_count: 0, untrimmable: false, truncated_count: 0,
    },
  ];
}

describe('上下文坞', () => {
  it('未选章节时说明上下文是按章节组装的', () => {
    render(<ContextDock chapterId="" />);
    expect(screen.getByText(/上下文是按章节组装的/)).toBeTruthy();
    expect(mocked).not.toHaveBeenCalled();
  });

  it('没构建过时说「这一章还没构建过」，不说成读取失败', async () => {
    mocked.mockResolvedValue(null);
    render(<ContextDock chapterId="c35" />);
    expect(await screen.findByText('这一章还没构建过上下文')).toBeTruthy();
    // 这是正常状态，不该出现故障措辞。
    expect(screen.queryByText(/读不到/)).toBeNull();
  });

  it('读取失败时说明数据没丢，与「还没构建过」区分开', async () => {
    mocked.mockRejectedValue(new Error('HTTP 500'));
    render(<ContextDock chapterId="c35" />);
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('HTTP 500');
    expect(alert.textContent).toContain('没有丢');
  });

  it('预算占用与上限都显示，来源翻成中文', async () => {
    mocked.mockResolvedValue({ packet: packetStub(), breakdown: breakdownStub() } as never);
    render(<ContextDock chapterId="c35" />);
    await waitFor(() => expect(screen.getByText('14,120')).toBeTruthy());
    expect(screen.getByText('24,000')).toBeTruthy();
    // 英文枚举值要翻成中文（规格 30.5）。
    expect(screen.queryByText('capability_slot')).toBeNull();
  });

  it('没有上限时不画占用条——没有分母的进度条是假信息', async () => {
    mocked.mockResolvedValue({
      packet: packetStub({ budget_limit: null, budget_plan: null }),
      breakdown: breakdownStub(),
    } as never);
    const { container } = render(<ContextDock chapterId="c35" />);
    await waitFor(() => expect(screen.getByText('未设上限')).toBeTruthy());
    expect(container.querySelector('.mini-bar')).toBeNull();
  });

  it('发生裁剪时逐条列出，且给出可执行的两条路', async () => {
    mocked.mockResolvedValue({
      packet: packetStub({
        truncated_sources: [{
          source_type: 'semantic_search',
          source_id: 's1',
          label: '语义检索补充 3 条',
          reason: 'budget_exceeded',
          dropped_tokens: 3100,
          dropped_entirely: true,
        }],
      }),
      breakdown: breakdownStub(),
    } as never);
    render(<ContextDock chapterId="c35" />);

    // 规格 11.4：裁剪必须在 UI 可见。坞是写作时唯一常驻可见的地方。
    expect(await screen.findByText('语义检索补充 3 条')).toBeTruthy();
    expect(screen.getByText(/整条丢弃/)).toBeTruthy();
    expect(screen.getByText(/−3,100 token/)).toBeTruthy();
    /*
     * 光说「丢了」没用，要给出怎么让它进去。补救分两处，刻意不重复：
     * 逐条的建议来自 `EXCLUDED_REASON_TEXT`（按原因不同而不同），
     * 组末那句只补它没有的「改成常驻」。
     */
    expect(screen.getByText(/提高该槽位的上下文预算/)).toBeTruthy();
    expect(screen.getByText(/always_on/)).toBeTruthy();
    expect(screen.getByText(/常驻不参与裁剪/)).toBeTruthy();
  });

  it('裁剪那一组排在命中来源之前', async () => {
    mocked.mockResolvedValue({
      packet: packetStub({
        truncated_sources: [{
          source_type: 'semantic_search', source_id: 's1', label: '语义检索',
          reason: 'budget_exceeded', dropped_tokens: 3100, dropped_entirely: true,
        }],
      }),
      breakdown: breakdownStub(),
    } as never);
    const { container } = render(<ContextDock chapterId="c35" />);
    await screen.findByText(/被裁剪/);

    /*
     * 顺序是这一屏的实质：裁剪排在来源清单后面的话，用户扫完几行来源
     * 就以为没问题了，而「AI 漏读了什么」恰恰是他真正要知道的。
     */
    const heads = [...container.querySelectorAll('.ctx-grp h4')]
      .map(node => node.textContent ?? '');
    const truncAt = heads.findIndex(text => text.includes('被裁剪'));
    const hitAt = heads.findIndex(text => text.includes('命中来源'));
    expect(truncAt).toBeGreaterThanOrEqual(0);
    expect(hitAt).toBeGreaterThanOrEqual(0);
    expect(truncAt).toBeLessThan(hitAt);
  });

  it('未裁剪时不出现裁剪那一组', async () => {
    mocked.mockResolvedValue({ packet: packetStub(), breakdown: breakdownStub() } as never);
    render(<ContextDock chapterId="c35" />);
    await waitFor(() => expect(screen.getByText(/命中来源/)).toBeTruthy());
    expect(screen.queryByText(/被裁剪/)).toBeNull();
  });

  it('只列命中的来源，并说明顺序即优先级', async () => {
    mocked.mockResolvedValue({ packet: packetStub(), breakdown: breakdownStub() } as never);
    render(<ContextDock chapterId="c35" />);

    await waitFor(() => expect(screen.getByText('红线与禁止项')).toBeTruthy());
    // 命中 1 类、共 2 类：未命中的不占坞里的行，细节在明细屏。
    expect(screen.getByText('命中来源 1 / 2')).toBeTruthy();
    /*
     * 「顺序即优先级」要在坞里也出现一次：它解释了「为什么语义检索总是
     * 没命中」——不写的话用户会以为检索坏了。
     */
    expect(screen.getByText(/顺序即优先级/)).toBeTruthy();
  });

  it('一类都没命中时明说上下文是空的', async () => {
    mocked.mockResolvedValue({
      packet: packetStub(),
      breakdown: [{
        source_type: 'redline', label: '红线与禁止项', order: 1,
        entry_count: 0, token_count: 0, untrimmable: true, truncated_count: 0,
      }],
    } as never);
    render(<ContextDock chapterId="c35" />);

    // 空列表会被当成「还在加载」，必须说清后果。
    expect(await screen.findByText(/生成时 AI 只有 Prompt/)).toBeTruthy();
  });

  it('给了回调才渲染「打开完整报告」，避免点了没反应', async () => {
    mocked.mockResolvedValue({ packet: packetStub(), breakdown: breakdownStub() } as never);
    const { rerender } = render(<ContextDock chapterId="c35" />);
    await waitFor(() => expect(screen.getByText(/命中来源/)).toBeTruthy());
    expect(screen.queryByRole('button', { name: /打开完整报告/ })).toBeNull();

    const onOpenReport = vi.fn();
    rerender(<ContextDock chapterId="c35" onOpenReport={onOpenReport} />);
    screen.getByRole('button', { name: /打开完整报告/ }).click();
    expect(onOpenReport).toHaveBeenCalled();
  });
});
