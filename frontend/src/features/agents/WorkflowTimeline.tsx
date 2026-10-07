/**
 * 工作流时间线（设计稿 `.flow` 里的 `.ac-step` 序列）。
 *
 * ## 数据全部来自 `agent_runs`，不编「等待中」的节点
 *
 * 设计稿画了三种行：done / run / wait。前两种有真实数据——
 * 已发生的调用在 `/api/jobs/{id}/node-events` 里（每次调用结束落库），
 * 「正在跑」由 `jobs.current_node` 给出。第三种 **wait 没有数据来源**：
 * 后端没有「这个任务计划要跑哪些节点」的清单，编一份等待列表出来
 * 是交接文档明令禁止的。所以这里只画前两种，一行都不编。
 *
 * 设计稿自己也在旁边写了：「不显示百分比：后端没有可信的中间进度，
 * 只有阶段与耗时。」
 *
 * ## 行的第二行写「记录在案的」，不写结论
 *
 * 设计稿的描述行是「分派 9 个 Agent」「6 场景 3 冲突」——那类结论出自
 * Agent 的结构化输出（`output_payload`），列表接口不返回它（规格 19.3）。
 * 这里写确实记录了的：哪个模型、多少 token；失败时写状态与错误类型。
 */

import { StateBlock } from '@/components/StateBlock';
import { JOB_NODE_LABELS, JOB_STATUS_LABELS, JOB_TYPE_LABELS } from '@/features/console/jobLabels';
import type { JobNodeEvents, JobStatus, JobView } from '@/types/inspector';

export interface WorkflowState {
  /** 展示哪个任务。null = 这个项目还没有任何任务。 */
  job: JobView | null;
  /** 该任务的节点事件（正序）。job 非 null 且已加载时才有。 */
  events: JobNodeEvents | null;
  loading: boolean;
  error: string | null;
}

/** 外壳还没取到数据时的初始形态。测试与加载态共用。 */
export const EMPTY_WORKFLOW: WorkflowState = {
  job: null, events: null, loading: false, error: null,
};

/**
 * 耗时格式化：毫秒 → 「9.8s」。
 *
 * 统一用秒一位小数，不做「毫秒/秒/分钟」三级换算——时间线一列里
 * 单位混用会让长短没法一眼比出来。null（记录里没有耗时）显示为「—」。
 */
export function formatLatency(ms: number | null): string {
  if (ms === null) return '—';
  return `${(ms / 1000).toFixed(1)}s`;
}

/** 这些状态下任务还会往前走，「正在执行」行才有意义。 */
const ACTIVE_STATUSES: JobStatus[] = ['pending', 'running'];

export function WorkflowTimeline({ workflow, onRetry }: {
  workflow: WorkflowState;
  onRetry: () => void;
}) {
  const { job, events, loading, error } = workflow;

  if (error !== null) {
    return <StateBlock
      size="mini"
      type="error"
      title="读不到工作流时间线"
      description={`${error} 任务记录在本地数据库里，读取失败不代表任务丢了。`}
      action={<button type="button" className="btn primary small" onClick={onRetry}>重试</button>}
    />;
  }
  if (job === null) {
    if (loading) {
      return <StateBlock size="mini" type="loading" title="正在读取任务记录……" />;
    }
    return <StateBlock
      size="mini"
      type="empty"
      title="还没有跑过工作流"
      description="工作流由章节生成发起，这里显示每个节点的执行顺序与耗时。"
      nextStep="在写作区点「生成本章」跑一次，回到这里就能看到节点链路。"
    />;
  }

  const entries = events?.entries ?? [];
  const running = ACTIVE_STATUSES.includes(job.status);

  return <div>
    {entries.map(entry => <div
      key={entry.run_id}
      className="ac-step done"
      data-status={entry.status}
    >
      <span className="rail">
        {/* 失败的调用留在时间线上并标红——它是执行历史的一部分，
            藏掉会显示成「一路成功然后停了」，用户查不出停在哪。 */}
        <i className={`dot${entry.succeeded ? '' : ' err'}`} aria-hidden="true" />
      </span>
      <span className="tx">
        <b>{entry.agent_name}{entry.node_name !== null && ` · ${entry.node_name}`}</b>
        <span>
          {entry.succeeded
            ? `${entry.model_name} · ${entry.input_tokens.toLocaleString('zh-CN')}+${
                entry.output_tokens.toLocaleString('zh-CN')} token`
            : `${entry.status_label}${entry.error_type !== null ? `：${entry.error_type}` : ''}`}
          {entry.retry_count > 0 && ` · 重试 ${entry.retry_count} 次`}
          {entry.prompt_version && ` · 指令版本 ${entry.prompt_version}`}
        </span>
      </span>
      <span className="dur">{formatLatency(entry.latency_ms)}</span>
    </div>)}

    {/*
      「正在执行」行。运行中的节点还没有调用记录（记录在调用结束时落库），
      只能靠 jobs.current_node 画。终态与暂停态不画：没有东西在跑。
    */}
    {running && <div className="ac-step run">
      <span className="rail"><i className="dot run" aria-hidden="true" /></span>
      <span className="tx">
        <b>{job.current_node ? JOB_NODE_LABELS[job.current_node] ?? job.current_node : '等待开始'} · 正在执行</b>
        <span>{job.progress_note ?? '等待下一条调用记录'}</span>
      </span>
      <span className="dur">…</span>
    </div>}

    {entries.length === 0 && !running && <p className="hint">
      {loading ? '正在读取调用记录……' : events?.message ?? '没有关联的模型调用记录，无法推断实际使用的模型。'}
    </p>}

    {events !== null && events.truncated && <p className="hint">
      只显示最早的 {entries.length} 条，共 {events.total_count} 条。
    </p>}
  </div>;
}

/**
 * 折叠头上的任务标题：「章节生成 · 进行中」。
 *
 * 未知的 job_type / status 原样显示（与 GROUP_LABEL 同一约定）。
 */
export function workflowTitle(job: JobView): string {
  const type = JOB_TYPE_LABELS[job.job_type] ?? job.job_type;
  const status = JOB_STATUS_LABELS[job.status] ?? job.status;
  return `${type} · ${status}`;
}
