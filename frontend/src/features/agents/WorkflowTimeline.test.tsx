/**
 * 工作流时间线测试。
 *
 * ## 这里守的三件事
 *
 * 1. **不编造后端没有的数据**：设计稿画了「等待中」的节点行，而后端没有
 *    计划节点清单——时间线上一行编造的都不能有。运行中只多一行
 *    「正在执行」（来自 jobs.current_node，这是真实字段）。
 * 2. **失败的调用留在时间线上**：藏掉失败行，时间线会显示成
 *    「一路成功然后停了」，用户查不出停在哪。
 * 3. **行内只写记录在案的**：模型、token、耗时；不出现「分派 9 个 Agent」
 *    这类出自 output_payload 的结论（列表接口不返回它，规格 19.3）。
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import {
  EMPTY_WORKFLOW, WorkflowTimeline, formatLatency, workflowTitle,
} from '@/features/agents/WorkflowTimeline';
import type { ActivityLogEntry, JobNodeEvents, JobView } from '@/types/inspector';

function entryStub(overrides: Partial<ActivityLogEntry> = {}): ActivityLogEntry {
  return {
    run_id: overrides.run_id ?? 'run-1',
    job_id: 'job-1',
    job_type: 'chapter_generate',
    agent_id: 'prose_writer',
    agent_name: '正文写手',
    agent_group: 'writing',
    agent_group_label: '写作',
    node_name: 'write_prose',
    capability_slot: 'creative_longform',
    model_name: 'wire-m1',
    provider: 'openai_compatible',
    status: 'ok',
    status_label: '成功',
    succeeded: true,
    latency_ms: 9800,
    input_tokens: 1200,
    output_tokens: 340,
    cost: 0.02,
    retry_count: 0,
    error_type: null,
    error_detail: null,
    created_at: '2026-08-26T10:00:00+00:00',
    ...overrides,
  };
}

function jobStub(overrides: Partial<JobView> = {}): JobView {
  return {
    job_id: 'job-1',
    project_id: 'p1',
    chapter_id: 'c1',
    job_type: 'chapter_generate',
    status: 'running',
    current_node: 'write_prose',
    thread_id: 't1',
    progress_note: '正在生成正文',
    error_type: null,
    error_detail: null,
    tokens_used: 0,
    cost_used: 0,
    revision_round: 0,
    created_at: '2026-08-26T10:00:00+00:00',
    updated_at: '2026-08-26T10:00:00+00:00',
    finished_at: null,
    ...overrides,
  };
}

function eventsStub(
  entries: ActivityLogEntry[],
  overrides: Partial<JobNodeEvents> = {},
): JobNodeEvents {
  return {
    job_id: 'job-1',
    job_type: 'chapter_generate',
    job_status: 'running',
    current_node: 'write_prose',
    entries,
    total_count: entries.length,
    truncated: false,
    message: entries.length === 0 ? '这个任务还没有产生任何模型调用。' : `共 ${entries.length} 次调用`,
    ...overrides,
  };
}

function renderTimeline(workflow: Parameters<typeof WorkflowTimeline>[0]['workflow']) {
  const onRetry = vi.fn();
  const result = render(<WorkflowTimeline workflow={workflow} onRetry={onRetry} />);
  return { ...result, onRetry };
}

describe('不编造后端没有的数据', () => {
  it('没有任何任务时是空态，不放一条假时间线', () => {
    renderTimeline(EMPTY_WORKFLOW);
    expect(screen.getByText('还没有跑过工作流')).not.toBeNull();
    expect(document.querySelector('.ac-step')).toBeNull();
  });

  it('不画「等待中」的节点行——后端没有计划节点清单', () => {
    /*
     * 设计稿画了 wait 态（「文风 · 统一叙述 / 等待正文」），那些行的
     * 数据来源不存在。运行中的任务只允许出现：已发生的调用 + 一行
     * 「正在执行」。多一行都是编的。
     */
    renderTimeline({
      job: jobStub({ status: 'running' }),
      events: eventsStub([entryStub()]),
      loading: false,
      error: null,
    });
    const steps = document.querySelectorAll('.ac-step');
    expect(steps).toHaveLength(2);
    expect(document.querySelector('.ac-step.wait')).toBeNull();
    expect(screen.queryByText(/等待正文/)).toBeNull();
  });

  it('行内写记录在案的（模型 + token），不写编的结论', () => {
    renderTimeline({
      job: jobStub({ status: 'completed', current_node: null }),
      events: eventsStub([entryStub()]),
      loading: false,
      error: null,
    });
    expect(screen.getByText('正文写手 · write_prose')).not.toBeNull();
    expect(screen.getByText(/wire-m1/)).not.toBeNull();
    expect(screen.getByText(/1,200\+340 token/)).not.toBeNull();
    expect(screen.getByText('9.8s')).not.toBeNull();
  });
});

describe('失败与运行中', () => {
  it('失败的调用留在时间线上并带错误类型', () => {
    renderTimeline({
      job: jobStub({ status: 'failed' }),
      events: eventsStub([
        entryStub(),
        entryStub({
          run_id: 'run-2', succeeded: false, status: 'model_error',
          status_label: '调用失败', error_type: 'upstream_5xx', latency_ms: 2100,
        }),
      ]),
      loading: false,
      error: null,
    });
    expect(screen.getByText(/调用失败：upstream_5xx/)).not.toBeNull();
    // 失败行的点标红（dot err），成功行不标。
    expect(document.querySelectorAll('.ac-step .dot.err')).toHaveLength(1);
  });

  it('运行中补一行「正在执行」，用的是 current_node 与 progress_note', () => {
    renderTimeline({
      job: jobStub({ status: 'running', current_node: 'review_editorial', progress_note: '三视角审校中' }),
      events: eventsStub([entryStub()]),
      loading: false,
      error: null,
    });
    expect(screen.getByText('review_editorial · 正在执行')).not.toBeNull();
    expect(screen.getByText('三视角审校中')).not.toBeNull();
    expect(document.querySelector('.ac-step.run')).not.toBeNull();
  });

  it('终态不画「正在执行」行——没有东西在跑', () => {
    renderTimeline({
      job: jobStub({ status: 'completed', current_node: 'finalize' }),
      events: eventsStub([entryStub()]),
      loading: false,
      error: null,
    });
    expect(document.querySelector('.ac-step.run')).toBeNull();
    expect(screen.queryByText(/正在执行/)).toBeNull();
  });

  it('截断时说出来，不让人以为这就是全部', () => {
    renderTimeline({
      job: jobStub({ status: 'completed' }),
      events: eventsStub([entryStub()], { truncated: true, total_count: 300 }),
      loading: false,
      error: null,
    });
    expect(screen.getByText(/只显示最早的 1 条，共 300 条/)).not.toBeNull();
  });

  it('读取失败给错误与重试，不显示成「没有任务」', () => {
    const { onRetry } = renderTimeline({
      job: null, events: null, loading: false, error: '网络错误',
    });
    expect(screen.getByText('读不到工作流时间线')).not.toBeNull();
    expect(screen.queryByText('还没有跑过工作流')).toBeNull();
    screen.getByRole('button', { name: '重试' }).click();
    expect(onRetry).toHaveBeenCalled();
  });
});

describe('格式化', () => {
  it('耗时统一秒一位小数，缺失显示为「—」', () => {
    expect(formatLatency(9800)).toBe('9.8s');
    expect(formatLatency(320)).toBe('0.3s');
    expect(formatLatency(null)).toBe('—');
  });

  it('折叠头标题 = 任务类型 · 状态，未知值原样显示', () => {
    expect(workflowTitle(jobStub())).toBe('章节生成 · 进行中');
    expect(workflowTitle(jobStub({ job_type: 'future_type', status: 'running' })))
      .toBe('future_type · 进行中');
  });
});
