import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ContextReport } from '@/features/context/ContextReport';
import { contextTruncation } from '@/features/context/contextTruncation';
import { ContextDock } from '@/features/dock/ContextDock';
import { fetchLatestContextPacket, type ContextPacketBundle } from '@/services/contextClient';

vi.mock('@/services/contextClient', () => ({ fetchLatestContextPacket: vi.fn() }));
afterEach(() => vi.mocked(fetchLatestContextPacket).mockReset());

function bundle(): ContextPacketBundle {
  return {
    packet: {
      packet_id: 'packet', project_id: 'project', chapter_id: 'chapter', built_at: '2026-09-11T00:00:00Z',
      builder_version: 'ctx-2', total_tokens: 500, budget_limit: 500, budget_plan: null,
      source_manifest: [],
      sections: [{ source_type: 'rolling_summary', source_id: 'summary', content: '保留的前情摘要',
        token_count: 500, status: 'canon', group_priority: 1, truncated: true }],
      truncated_sources: [{ source_type: 'rolling_summary', source_id: 'summary', label: '前情摘要',
        reason: 'budget_exceeded', dropped_tokens: 300, dropped_entirely: false }],
    },
    breakdown: [{ source_type: 'rolling_summary', label: '前情摘要', order: 9,
      section_count: 1, token_count: 500, truncated_count: 1, untrimmable: false }],
  };
}

describe('上下文裁剪统一计数', () => {
  it.each(['报告', '侧栏'] as const)('%s中同一来源的记录与片段只计一次', async surface => {
    vi.mocked(fetchLatestContextPacket).mockResolvedValue(bundle());
    const { container } = render(surface === '报告' ? <ContextReport chapterId="chapter" /> : <ContextDock chapterId="chapter" />);
    if (surface === '报告') {
      await screen.findByText('已裁剪');
      const summary = Array.from(container.querySelectorAll('.cx-cell')).find(cell => cell.querySelector('label')?.textContent === '被裁剪');
      expect(summary?.querySelector('b')?.textContent).toBe('1');
      expect(summary?.textContent).toContain('0 条整条丢弃 · 1 段截断');
    } else {
      await screen.findByRole('heading', { name: '被裁剪 1' });
      expect(screen.queryByRole('heading', { name: '被裁剪 2' })).toBeNull();
    }
  });

  it('兼容只有片段标记的旧记录，且不同来源类型不因相同 ID 合并', () => {
    const { packet } = bundle();
    packet.truncated_sources = [{ ...packet.truncated_sources[0]!, source_type: 'semantic_search', dropped_entirely: true }];
    expect(contextTruncation(packet)).toEqual({ count: 2, partialCount: 1, droppedEntirely: 1, droppedTokens: 300 });
  });

  it('同一来源先截尾再整条丢弃，只计一个来源并保留累计丢弃量', () => {
    const { packet } = bundle();
    packet.truncated_sources.push({ ...packet.truncated_sources[0]!, dropped_entirely: true, dropped_tokens: 500 });
    packet.sections = [];
    expect(contextTruncation(packet)).toEqual({ count: 1, partialCount: 0, droppedEntirely: 1, droppedTokens: 800 });
  });
});
