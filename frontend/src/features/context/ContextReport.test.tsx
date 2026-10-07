/**
 * 上下文报告测试（交接文档阶段 4a）。
 *
 * ## 这里守的是规格 11.4 那一条硬要求
 *
 * 「任何裁剪必须记录到 `truncated_sources`，并在 UI 可见。」
 * `schemas/context.py:204` 引了原文。这不是可选项——排查「AI 怎么忘了
 * 第 12 章的设定」全靠这份报告，裁剪信息一旦不可见，用户就永远查不到原因。
 *
 * 所以逐条钉住：
 *
 * 1. 发生裁剪时状态显示「已裁剪」而不是「完整注入」
 * 2. 整条丢弃与截断尾部**都**算裁剪（只看前者会把「注入了一半」显示成完整）
 * 3. 被裁剪的来源逐条列出，含标题、原因、丢了多少 token
 * 4. 十类来源全列，含数量为 0 的——少列那几个 0，用户看不出「语义检索没启用」
 * 5. 「顺序即优先级」写在界面上，否则用户会以为语义检索没命中是检索坏了
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ContextReport } from '@/features/context/ContextReport';
import { fetchLatestContextPacket } from '@/services/contextClient';
import type {
  ContextPacketDetail, SourceTypeBreakdownEntry, TruncatedSource,
} from '@/features/context/contextTypes';

vi.mock('@/services/contextClient', () => ({ fetchLatestContextPacket: vi.fn() }));

const mockedFetch = vi.mocked(fetchLatestContextPacket);

beforeEach(() => { mockedFetch.mockReset(); });

/** 十类来源。顺序与 `ContextSourceType` 一致，不能重排。 */
const TEN_SOURCES: [string, string][] = [
  ['redline', '红线与禁止项'],
  ['chapter_goal', '本章目标与单章纲'],
  ['lorebook_tagged', '标签命中的设定条目'],
  ['lorebook_always_on', '常驻设定条目'],
  ['character_canon', '出场角色设定与知识状态'],
  ['world_rule', '世界规则约束'],
  ['foreshadow_due', '到期或临近到期的伏笔'],
  ['narrative_line', '叙事线状态'],
  ['rolling_summary', '前情摘要与最近正文'],
  ['semantic_search', '语义检索补充'],
];

function breakdownStub(hits: Record<string, number> = {}): SourceTypeBreakdownEntry[] {
  return TEN_SOURCES.map(([type, label], index) => ({
    source_type: type,
    label,
    order: index + 1,
    section_count: hits[type] ?? 0,
    token_count: (hits[type] ?? 0) * 100,
    truncated_count: 0,
    untrimmable: type === 'redline',
  }));
}

function packetStub(overrides: Partial<ContextPacketDetail> = {}): ContextPacketDetail {
  return {
    packet_id: 'pkt-1',
    project_id: 'proj-1',
    chapter_id: 'c35',
    sections: [],
    truncated_sources: [],
    source_manifest: [],
    total_tokens: 14120,
    budget_limit: 24000,
    budget_plan: {
      budget_limit: 24000,
      source: 'capability_slot',
      capability_slot: 'creative_longform',
      model_context_window: 128000,
      note: '取自槽位配置。',
    },
    builder_version: 'v1',
    built_at: '2026-08-24T14:10:24Z',
    ...overrides,
  };
}

function truncatedStub(overrides: Partial<TruncatedSource> = {}): TruncatedSource {
  return {
    source_type: 'semantic_search',
    source_id: 'kb-1',
    label: '魔域设定补充（语义检索命中）',
    reason: 'budget_exceeded',
    dropped_tokens: 1840,
    dropped_entirely: true,
    ...overrides,
  };
}

function renderReport(chapterId = 'c35') {
  return render(<ContextReport chapterId={chapterId} />);
}

describe('四种状态', () => {
  it('分类统计缺失时仍保留真实片段，不误报未注入', async () => {
    mockedFetch.mockResolvedValueOnce({
      packet: packetStub({ sections: [{ source_type: 'redline', source_id: 'rule-1',
        content: '不得更改既定事实。', token_count: 12, status: 'canon', group_priority: 1, truncated: false }] }),
      breakdown: [],
    });
    renderReport();
    expect(await screen.findByText('来源统计暂不可用')).toBeTruthy();
    expect(screen.queryByText('没有内容被注入')).toBeNull();
    expect(screen.getByText('不得更改既定事实。')).toBeTruthy();
  });

  it('未选章节时说明要先选，不发请求', () => {
    renderReport('');
    expect(screen.getByText(/还没有选中章节/)).toBeTruthy();
    expect(mockedFetch).not.toHaveBeenCalled();
  });

  it('没组装过上下文与「组装过但十类都是 0」是两件事', async () => {
    mockedFetch.mockResolvedValue(null);
    renderReport();

    expect(await screen.findByText('这一章还没组装过上下文')).toBeTruthy();
    // 这句解释为什么为空，不是「暂无数据」。
    expect(screen.getByText(/上下文在生成任务开始时组装一次/)).toBeTruthy();
  });

  it('读取失败时说明这件事为什么要紧，并给重试', async () => {
    mockedFetch.mockRejectedValue(new Error('HTTP 500'));
    renderReport();

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('HTTP 500');
    expect(alert.textContent).toContain('排查');
    expect(alert.textContent).toContain('上下文数据没有丢');
    expect(screen.getByRole('button', { name: '重试' })).toBeTruthy();
  });

  it('重试会重新发请求', async () => {
    mockedFetch.mockRejectedValueOnce(new Error('HTTP 500'));
    mockedFetch.mockResolvedValueOnce({ packet: packetStub(), breakdown: breakdownStub() });
    const user = userEvent.setup();
    renderReport();

    await user.click(await screen.findByRole('button', { name: '重试' }));
    await waitFor(() => expect(mockedFetch).toHaveBeenCalledTimes(2));
    expect(await screen.findByText('上下文为空')).toBeTruthy();
  });
});

describe('裁剪必须可见（规格 11.4）', () => {
  it.each(['no_data', 'unverified_summary', 'stale_summary'] as const)(
    '摘要因 %s 未注入时，不把预算充足显示成记忆完整', async (reason) => {
      mockedFetch.mockResolvedValue({
        packet: packetStub({ source_manifest: [{
          source_type: 'chapter_summary', source_id: 'c1', label: '第一章', status: 'canon',
          original_tokens: 0, injected: false, section_index: null,
          excluded_reason: reason, excluded_detail: null,
        }] }),
        breakdown: breakdownStub({ redline: 1 }),
      });
      renderReport();
      expect(await screen.findByText('前情记忆有缺口')).toBeTruthy();
      expect(screen.queryByText('完整注入')).toBeNull();
      expect(screen.queryByText('没有内容被裁剪')).toBeNull();
      expect(screen.getByText('未裁剪，仍有记忆缺口')).toBeTruthy();
      expect(screen.getByRole('button', { name: '检查前情摘要' })).toBeTruthy();
    },
  );

  it('未裁剪时状态是「完整注入」', async () => {
    mockedFetch.mockResolvedValue({
      packet: packetStub(), breakdown: breakdownStub({ redline: 6, chapter_goal: 4 }),
    });
    renderReport();

    expect(await screen.findByText('完整注入')).toBeTruthy();
    expect(screen.queryByText('已裁剪')).toBeNull();
    expect(screen.getByText('预算充足')).toBeTruthy();
  });

  /*
   * 真浏览器里实测到过「10 类来源里命中的 0 类全部完整注入」。
   * 那句话字面没错，但配上绿色和「没有内容被裁剪」会读成「该注入的都注进去了」，
   * 实际是一条都没注入——恰好相反。所以这一档单独走空态。
   */
  it('一类都没命中时不许报「没有内容被裁剪」', async () => {
    mockedFetch.mockResolvedValue({
      packet: packetStub(), breakdown: breakdownStub(),
    });
    renderReport();

    expect(await screen.findByText('没有内容被注入')).toBeTruthy();
    expect(screen.getByText('上下文为空')).toBeTruthy();
    expect(screen.queryByText('完整注入')).toBeNull();
    expect(screen.queryByText('没有内容被裁剪')).toBeNull();
    // 别只报坏消息，给出下一步该去查什么。
    expect(screen.getByText(/标签与 Canon 绑定是否为空/)).toBeTruthy();
  });

  it('有命中且未裁剪时才是「没有内容被裁剪」', async () => {
    mockedFetch.mockResolvedValue({
      packet: packetStub(), breakdown: breakdownStub({ redline: 6 }),
    });
    renderReport();

    expect(await screen.findByText('没有内容被裁剪')).toBeTruthy();
    expect(screen.queryByText('没有内容被注入')).toBeNull();
  });

  it('整条丢弃时状态变「已裁剪」，并逐条列出被裁的来源', async () => {
    mockedFetch.mockResolvedValue({
      packet: packetStub({ truncated_sources: [truncatedStub()] }),
      breakdown: breakdownStub({ redline: 6 }),
    });
    renderReport();

    expect(await screen.findByText('已裁剪')).toBeTruthy();
    // 逐条：标题、整条丢弃还是截断、原因、丢了多少 token。
    expect(screen.getByText(/魔域设定补充（语义检索命中）/)).toBeTruthy();
    // 「整条丢弃」在概览格与逐条清单里各出现一次，两处都该有。
    expect(screen.getAllByText(/整条丢弃/).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('−1,840')).toBeTruthy();
  });

  it('只截断尾部也算裁剪——不能显示成「完整注入」', async () => {
    mockedFetch.mockResolvedValue({
      packet: packetStub({
        // truncated_sources 是空的，但有一段被截了尾部。
        sections: [{
          source_type: 'rolling_summary', source_id: null, content: '……',
          token_count: 900, status: 'canon', group_priority: 1, truncated: true,
        }],
      }),
      breakdown: breakdownStub({ rolling_summary: 1 }),
    });
    renderReport();

    expect(await screen.findByText('已裁剪')).toBeTruthy();
    expect(screen.queryByText('完整注入')).toBeNull();
    expect(screen.getByText(/1 段只注入了一部分/)).toBeTruthy();
  });

  it('截断尾部与整条丢弃的措辞要区分——前者仍注入了一部分', async () => {
    mockedFetch.mockResolvedValue({
      packet: packetStub({
        truncated_sources: [truncatedStub({ dropped_entirely: false, dropped_tokens: 300 })],
      }),
      breakdown: breakdownStub(),
    });
    renderReport();

    expect(await screen.findByText(/截断尾部，仍注入了前半/)).toBeTruthy();
  });

  it('告警给出可执行的两条路，不只是报告坏消息', async () => {
    mockedFetch.mockResolvedValue({
      packet: packetStub({ truncated_sources: [truncatedStub()] }),
      breakdown: breakdownStub(),
    });
    renderReport();

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('提高该槽位的上下文预算');
    expect(alert.textContent).toContain('always_on');
  });
});

describe('十类来源与优先级', () => {
  it('十类全列，含命中数为 0 的', async () => {
    mockedFetch.mockResolvedValue({
      packet: packetStub(), breakdown: breakdownStub({ redline: 6 }),
    });
    renderReport();

    await waitFor(() => expect(screen.getByText('红线与禁止项')).toBeTruthy());
    // 少列那几个 0，用户就看不出「语义检索这次没启用」。
    for (const [, label] of TEN_SOURCES) {
      expect(screen.getByText(label)).toBeTruthy();
    }
    expect(screen.getAllByText('未注入').length).toBe(9);
  });

  it('「顺序即优先级」写在界面上，并说明语义检索最先被丢', async () => {
    mockedFetch.mockResolvedValue({
      packet: packetStub(), breakdown: breakdownStub({ redline: 6 }),
    });
    renderReport();

    await waitFor(() => expect(screen.getByText(/顺序即优先级/)).toBeTruthy());
    expect(screen.getByText(/语义检索最后进/)).toBeTruthy();
  });

  it('不可裁剪的那一类要标出来', async () => {
    mockedFetch.mockResolvedValue({
      packet: packetStub(), breakdown: breakdownStub({ redline: 6 }),
    });
    renderReport();

    expect(await screen.findByText('不可裁剪')).toBeTruthy();
  });
});

describe('预算口径', () => {
  it('实际用量与上限分开显示，不把上限当花费', async () => {
    mockedFetch.mockResolvedValue({
      packet: packetStub({ total_tokens: 14120 }), breakdown: breakdownStub(),
    });
    renderReport();

    /*
     * 用量在两处各出现一次：概览的「预算占用」格与右栏「预算」组的「已用」行。
     * 设计稿也是这么排的，是正当重复——读主区那张表时预算要一直在视野里。
     * 所以用 getAllByText，并且断言右栏那一处确实在。
     */
    await waitFor(() => expect(screen.getAllByText('14,120').length).toBeGreaterThanOrEqual(1));
    const side = screen.getByLabelText('预算与警告');
    expect(side.textContent).toContain('14,120');
    expect(screen.getByText(/上限只是天花板，不是这次的花费/)).toBeTruthy();
  });

  it('没有上限时不画预算条——没有分母的进度条是假信息', async () => {
    mockedFetch.mockResolvedValue({
      packet: packetStub({ budget_limit: null, budget_plan: null }),
      breakdown: breakdownStub(),
    });
    const { container } = render(<ContextReport chapterId="c35" />);

    await waitFor(() => expect(container.textContent).toContain('未设上限'));
    // 设计稿的占用条是 `.mini-bar`（迁移前这里叫 `.cx-budget-bar`）。
    expect(container.querySelector('.mini-bar')).toBeNull();
  });
});

describe('不可用理由要给具体说明（规格 23.1）', () => {
  /**
   * `excluded_reason` 只有四个枚举字面量，`reasonText` 把它们各译成一句话。
   * 问题是同一个 `no_data` 在十类来源上译出来完全一样，而用户要做的事不同：
   * 语义检索的 `no_data` 可能是「这一章还没写目标」，也可能是「索引里有几条
   * 已经过期、重建一次能清掉」。后端一直在算这段具体说明，此前没有字段带出来。
   */
  function excludedPacket(detail: string | null) {
    return {
      packet: packetStub({
        source_manifest: [{
          source_type: 'semantic_search',
          source_id: null,
          label: '语义检索补充',
          status: null,
          original_tokens: 0,
          injected: false,
          section_index: null,
          excluded_reason: 'no_data' as const,
          excluded_detail: detail,
        }],
      }),
      breakdown: breakdownStub(),
    };
  }

  it('有具体说明时显示它，而不是枚举的通用译文', async () => {
    mockedFetch.mockResolvedValue(excludedPacket(
      '这一章既没有章节目标也没有标签，没有可用的检索词。先写一句本章目标。',
    ));
    renderReport();

    expect(await screen.findByText(/先写一句本章目标/)).toBeTruthy();
  });

  it('没有具体说明时退回枚举译文，不显示空白', async () => {
    mockedFetch.mockResolvedValue(excludedPacket(null));
    const { container } = render(<ContextReport chapterId="c35" />);

    // 兜底必须有内容：空白的「原因」列等于静默失败。
    await waitFor(() => {
      const why = container.querySelector('.why');
      expect(why?.textContent?.trim()).toBeTruthy();
    });
  });
});
