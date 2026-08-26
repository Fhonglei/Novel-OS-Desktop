/**
 * 创作日志面板测试。
 *
 * ## 本文件要守的三件事
 *
 * 1. **不是一排绿对勾。** 设计稿上每条日志前面都是绿勾，实际有四态。
 *    失败必须能被一眼看出来，且四种状态说成四句不同的话——`schema_error`
 *    与 `model_error` 对用户意味着不同的下一步。
 * 2. **筛选器上的数字是总数，不是这一页的条数。** 列表被 limit 截断时，
 *    数列表长度得到的是「这一页有几条」，而用户理解成「一共有几条」。
 * 3. **不编造结论。** 界面上不该出现「发现 1 条可回收伏笔」这类话——
 *    它出自 Agent 的结构化输出，而列表接口不返回那一列。
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { LogDock } from '@/features/dock/LogDock';
import type { ActivityLog, ActivityLogEntry } from '@/types/inspector';

const fetchActivityLog = vi.fn();
vi.mock('@/services/inspectorClient', () => ({
  fetchActivityLog: (...args: unknown[]) => fetchActivityLog(...args),
}));

function entry(overrides: Partial<ActivityLogEntry> = {}): ActivityLogEntry {
  return {
    run_id: 'r1',
    job_id: 'j1',
    job_type: 'chapter_generate',
    agent_id: 'prose_writer',
    agent_name: '正文写手',
    agent_group: 'writing',
    agent_group_label: '写作',
    node_name: 'write_prose',
    capability_slot: 'creative_longform',
    model_name: 'wire-model-a',
    provider: 'openai_compatible',
    status: 'ok',
    status_label: '成功',
    succeeded: true,
    latency_ms: 8400,
    input_tokens: 1200,
    output_tokens: 2600,
    cost: 0.021,
    retry_count: 0,
    error_type: null,
    error_detail: null,
    created_at: '2026-08-21T13:45:00',
    ...overrides,
  };
}

function log(overrides: Partial<ActivityLog> = {}): ActivityLog {
  const entries = overrides.entries ?? [entry()];
  return {
    chapter_id: 'c1',
    entries,
    counts_by_status: { ok: entries.length },
    total_count: entries.length,
    truncated: false,
    message: `共 ${entries.length} 条调用记录，全部成功。`,
    ...overrides,
  };
}

beforeEach(() => {
  fetchActivityLog.mockReset();
  fetchActivityLog.mockResolvedValue(log());
});

describe('时间线呈现', () => {
  it('显示时刻、Agent 中文名、节点、模型与耗时', async () => {
    render(<LogDock chapterId="c1" />);
    // 中文名而不是 agent_id：「prose_writer」读不出「这是写正文的」。
    expect(await screen.findByText('正文写手')).toBeTruthy();
    expect(screen.getByText('13:45')).toBeTruthy();
    expect(screen.getByText('write_prose')).toBeTruthy();
    // 用户要能回答「这一段是哪个模型写的」（原则 15、16）。
    expect(screen.getByText('wire-model-a')).toBeTruthy();
    expect(screen.getByText('8.4 秒')).toBeTruthy();
    expect(screen.getByText('3,800 token')).toBeTruthy();
  });

  it('倒序由后端决定，前端按给的顺序渲染', async () => {
    fetchActivityLog.mockResolvedValue(log({
      entries: [
        entry({ run_id: 'r2', agent_name: '后发生的', created_at: '2026-08-21T13:45:00' }),
        entry({ run_id: 'r1', agent_name: '先发生的', created_at: '2026-08-21T13:42:00' }),
      ],
    }));
    const { container } = render(<LogDock chapterId="c1" />);
    await screen.findByText('后发生的');
    const names = [...container.querySelectorAll('.log-agent')].map(n => n.textContent);
    expect(names).toEqual(['后发生的', '先发生的']);
  });

  it('没选章节时不发请求，并说清这里会显示什么', () => {
    render(<LogDock chapterId="" />);
    expect(fetchActivityLog).not.toHaveBeenCalled();
    expect(screen.getByText(/先在左栏卷章树选一章/)).toBeTruthy();
  });

  it('一条都没有时说清「为什么没有」与下一步', async () => {
    // 用户分不清「功能没接」与「还没跑过」，前者是缺陷后者是事实。
    fetchActivityLog.mockResolvedValue(log({
      entries: [], counts_by_status: {}, total_count: 0,
      message: '这一章还没有 AI 调用记录。在章节生成向导里发起生成后，每一次调用都会记在这里。',
    }));
    render(<LogDock chapterId="c1" />);
    expect(await screen.findByText(/章节生成向导/)).toBeTruthy();
  });
});

describe('状态不是一排绿对勾', () => {
  it('失败的条目带失败标记与状态说明', async () => {
    fetchActivityLog.mockResolvedValue(log({
      entries: [entry({
        status: 'model_error', status_label: '调用失败', succeeded: false,
      })],
      counts_by_status: { model_error: 1 },
      message: '共 1 条调用记录，其中 1 条未成功。',
    }));
    const { container } = render(<LogDock chapterId="c1" />);

    await screen.findByText('正文写手');
    // 失败原因跟在 Agent 名后面，不藏进折叠区。
    expect(screen.getByText('调用失败')).toBeTruthy();
    expect(container.querySelector('.log-row.is-failed')).toBeTruthy();
    expect(container.querySelector('.log-glyph.is-failed')).toBeTruthy();
  });

  it('成功的条目不带失败标记', async () => {
    // 与上一条成对：只验「失败时有标记」的话，全部标成失败也能通过。
    const { container } = render(<LogDock chapterId="c1" />);
    await screen.findByText('正文写手');
    expect(container.querySelector('.log-row.is-failed')).toBeNull();
    expect(container.querySelector('.log-glyph.is-ok')).toBeTruthy();
  });

  it('四种状态用四个不同的形状符号', async () => {
    fetchActivityLog.mockResolvedValue(log({
      entries: [
        entry({ run_id: 'a', status: 'ok', status_label: '成功', succeeded: true }),
        entry({ run_id: 'b', status: 'schema_error', status_label: '输出不合契约', succeeded: false }),
        entry({ run_id: 'c', status: 'model_error', status_label: '调用失败', succeeded: false }),
        entry({ run_id: 'd', status: 'blocked', status_label: '被拦下', succeeded: false }),
      ],
      counts_by_status: { ok: 1, schema_error: 1, model_error: 1, blocked: 1 },
      total_count: 4,
    }));
    const { container } = render(<LogDock chapterId="c1" />);
    await screen.findByText('输出不合契约');

    /*
     * 形状是颜色之外的第二重编码（product-ui.md §9）。四个符号必须互不相同，
     * 否则灰度打印与色盲用户只能看到四个一样的点。
     */
    const glyphs = [...container.querySelectorAll('.log-glyph')].map(n => n.textContent);
    expect(new Set(glyphs).size).toBe(4);

    // 三种失败说成三句不同的话，因为下一步动作不同。
    expect(screen.getByText('输出不合契约')).toBeTruthy();
    expect(screen.getByText('调用失败')).toBeTruthy();
    expect(screen.getByText('被拦下')).toBeTruthy();
  });

  it('有失败时提示可以只看失败的', async () => {
    fetchActivityLog.mockResolvedValue(log({
      entries: [entry({ status: 'model_error', status_label: '调用失败', succeeded: false })],
      counts_by_status: { ok: 3, model_error: 2 },
      total_count: 5,
    }));
    render(<LogDock chapterId="c1" />);
    expect(await screen.findByText(/有 2 条未成功/)).toBeTruthy();
  });
});

describe('筛选', () => {
  it('档位上的计数来自后端全量统计，不是当前列表长度', async () => {
    /*
     * 这一条是本文件最容易写错的地方。列表只给了 2 条（被 limit 截断），
     * 而实际有 5 条成功、2 条失败。筛选器旁边的数字必须是后者。
     */
    fetchActivityLog.mockResolvedValue(log({
      entries: [entry({ run_id: 'a' }), entry({ run_id: 'b' })],
      counts_by_status: { ok: 5, model_error: 2 },
      total_count: 7,
      truncated: true,
    }));
    render(<LogDock chapterId="c1" />);

    expect(await screen.findByRole('button', { name: '全部 7' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '成功 5' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '调用失败 2' })).toBeTruthy();
  });

  it('一条都没有的档位不渲染', async () => {
    // 五个按钮里三个是 0，筛选器本身就成了噪音。
    render(<LogDock chapterId="c1" />);
    await screen.findByText('正文写手');
    expect(screen.queryByRole('button', { name: /被拦下/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /不合契约/ })).toBeNull();
  });

  it('点档位后按该状态重新取数', async () => {
    fetchActivityLog.mockResolvedValue(log({
      counts_by_status: { ok: 3, model_error: 1 }, total_count: 4,
    }));
    render(<LogDock chapterId="c1" />);
    await screen.findByRole('button', { name: '调用失败 1' });

    await userEvent.click(screen.getByRole('button', { name: '调用失败 1' }));
    await waitFor(() => expect(fetchActivityLog).toHaveBeenLastCalledWith(
      'c1', { limit: 100, status: 'model_error' },
    ));
  });

  it('「全部」档位不带 status 参数', async () => {
    render(<LogDock chapterId="c1" />);
    await screen.findByText('正文写手');
    expect(fetchActivityLog).toHaveBeenLastCalledWith('c1', { limit: 100 });
  });

  it('筛出 0 条时显示后端给的那句话，而不是「还没跑过」', async () => {
    fetchActivityLog.mockResolvedValue(log({
      counts_by_status: { ok: 3 }, total_count: 3,
    }));
    render(<LogDock chapterId="c1" />);
    await screen.findByRole('button', { name: '成功 3' });

    fetchActivityLog.mockResolvedValue(log({
      entries: [], counts_by_status: { ok: 3 }, total_count: 3,
      message: '这一章有 3 条调用记录，但没有状态为「调用失败」的。',
    }));
    await userEvent.click(screen.getByRole('button', { name: '成功 3' }));

    await waitFor(() => expect(screen.getByText(/但没有状态为/)).toBeTruthy());
  });
});

describe('错误详情', () => {
  it('默认折叠，可展开，展开后能看到原始错误', async () => {
    // 上游错误文本可能很长，平铺会把时间线冲散；完全不给则无法排错。
    fetchActivityLog.mockResolvedValue(log({
      entries: [entry({
        status: 'model_error', status_label: '调用失败', succeeded: false,
        error_type: 'HTTPError',
        error_detail: '上游返回 404。实际请求 URL：https://example.invalid/v1/v1/messages',
      })],
      counts_by_status: { model_error: 1 },
    }));
    render(<LogDock chapterId="c1" />);

    const toggle = await screen.findByRole('button', { name: '查看错误详情' });
    expect(screen.queryByText(/上游返回 404/)).toBeNull();

    await userEvent.click(toggle);
    expect(screen.getByText(/上游返回 404/)).toBeTruthy();
    expect(screen.getByText('HTTPError')).toBeTruthy();
  });

  it('没有错误详情时不给展开按钮', async () => {
    render(<LogDock chapterId="c1" />);
    await screen.findByText('正文写手');
    expect(screen.queryByRole('button', { name: '查看错误详情' })).toBeNull();
  });

  it('重试次数大于 0 时显示出来', async () => {
    fetchActivityLog.mockResolvedValue(log({
      entries: [entry({ retry_count: 2 })],
    }));
    render(<LogDock chapterId="c1" />);
    expect(await screen.findByText('重试 2 次')).toBeTruthy();
  });
});

describe('截断与刷新', () => {
  it('截断时说出来，不让用户以为这就是全部', async () => {
    fetchActivityLog.mockResolvedValue(log({
      entries: [entry({ run_id: 'a' }), entry({ run_id: 'b' })],
      counts_by_status: { ok: 300 }, total_count: 300, truncated: true,
    }));
    render(<LogDock chapterId="c1" />);
    expect(await screen.findByText(/只显示最近 2 条/)).toBeTruthy();
  });

  it('外部信号变化时重取', async () => {
    // 确认补丁会产生新的 run 记录，日志要跟着更新。
    const { rerender } = render(<LogDock chapterId="c1" refreshKey={0} />);
    await screen.findByText('正文写手');
    expect(fetchActivityLog).toHaveBeenCalledTimes(1);

    rerender(<LogDock chapterId="c1" refreshKey={1} />);
    await waitFor(() => expect(fetchActivityLog).toHaveBeenCalledTimes(2));
  });

  it('取数失败时给原因与重试', async () => {
    fetchActivityLog.mockRejectedValue(new Error('调用后端接口失败：HTTP 500'));
    render(<LogDock chapterId="c1" />);

    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.getByText(/HTTP 500/)).toBeTruthy();

    fetchActivityLog.mockResolvedValue(log());
    await userEvent.click(screen.getByRole('button', { name: '重试' }));
    await waitFor(() => expect(screen.getByText('正文写手')).toBeTruthy());
  });
});

describe('不编造结论', () => {
  it('界面上不出现任何未记录在案的结论式文案', async () => {
    /*
     * 设计稿上写着「伏笔检查完成，发现 1 条可回收伏笔」「正文生成完成(2,842字)」。
     * 这类结论出自 `agent_runs.output_payload`，而列表接口不返回那一列
     * （规格 19.3）。编一句出来，用户会拿它当结论。
     */
    const { container } = render(<LogDock chapterId="c1" />);
    await screen.findByText('正文写手');
    const text = container.textContent ?? '';
    expect(text).not.toMatch(/发现\s*\d+\s*条/);
    expect(text).not.toMatch(/可回收伏笔/);
    expect(text).not.toMatch(/\d+\s*字\b/);
  });
});
