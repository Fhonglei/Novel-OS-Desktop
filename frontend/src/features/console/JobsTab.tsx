/**
 * 后台任务主行展示作者可读的任务、所属章节、阶段与总历时。
 * 原始标识和完整错误保留在详情里，暂停 / 继续 / 取消始终在主行可见。
 * 后端没有历史节点事件查询接口，这里只展示真实返回的最近阶段与进度。
 */

import { useEffect, useId, useState } from 'react';

import { CopyableCode } from '@/components/CopyableCode';
import { Icon } from '@/components/IconSprite';
import { StateBlock } from '@/components/StateBlock';
import {
  JOB_NODE_LABELS, JOB_STATUS_LABELS as STATUS_LABEL, JOB_TYPE_LABELS,
} from '@/features/console/jobLabels';
import { usePanelData } from '@/hooks/usePanelData';
import { cancelJob, fetchJobs, pauseJob, resumeJob } from '@/services/inspectorClient';
import type { JobStatus, JobView } from '@/types/inspector';

/** 终态任务不能再控制。列在这里而不是散在各个按钮的条件里。 */
const TERMINAL: JobStatus[] = ['completed', 'failed', 'cancelled'];

function chapterLabel(job: JobView): string {
  if (job.chapter_id === null) return '未关联章节';
  const title = job.chapter_title?.trim();
  const number = job.chapter_number;
  if (typeof number === 'number' && Number.isInteger(number) && number > 0) {
    const label = `第 ${number} 章`;
    return title && title !== label ? `${label} · ${title}` : label;
  }
  return title || '章节名称暂不可用';
}

function stageLabel(job: JobView): string {
  if (job.current_node) return JOB_NODE_LABELS[job.current_node] ?? '阶段待核对';
  return job.status === 'pending' ? '等待开始' : '阶段未记录';
}

function timestamp(value: string | null): string {
  if (!value || !Number.isFinite(Date.parse(value))) return '时间未记录';
  return new Date(value).toLocaleString('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  });
}

/** 总历时含排队、暂停与等待确认；不拿更新时间冒充任务结束时间。 */
function elapsedLabel(job: JobView, now: number): string {
  const start = Date.parse(job.created_at);
  const terminal = TERMINAL.includes(job.status);
  if (terminal && !job.finished_at) return '结束时间未记录';
  const end = terminal ? Date.parse(job.finished_at ?? '') : now;
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return '时间不可用';
  const seconds = Math.floor((end - start) / 1000);
  if (seconds < 60) return `${seconds} 秒`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时 ${Math.floor(seconds % 3600 / 60)} 分`;
  return `${Math.floor(seconds / 86400)} 天 ${Math.floor(seconds % 86400 / 3600)} 小时`;
}

function errorSummary(job: JobView): string | null {
  const firstLine = job.error_detail?.trim().split(/\r?\n/)[0];
  if (firstLine) return firstLine.length > 100 ? `${firstLine.slice(0, 100)}…` : firstLine;
  if (job.status === 'failed') return '任务执行失败，未记录错误详情。';
  return job.error_type ? '有错误记录，展开详情查看。' : null;
}

/** 设计稿 `.st-txt` 的四档语义色。 */
function toneOf(status: JobStatus): string {
  if (status === 'failed') return 'err';
  if (status === 'awaiting_user' || status === 'pending' || status === 'paused') return 'wait';
  if (status === 'completed') return 'done';
  if (status === 'cancelled') return 'off';
  return 'run';
}

interface JobsTabProps {
  /** 只看当前项目的任务。为空时看全部——用户还没选项目时仍应能看到有任务在跑。 */
  projectId: string;
}

export function JobsTab({ projectId }: JobsTabProps) {
  const detailsPrefix = useId();
  const { data, loading, error, reload } = usePanelData(
    () => fetchJobs(projectId ? { projectId } : {}),
    [projectId],
    '读取后台任务失败。',
  );
  const [busyId, setBusyId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [now, setNow] = useState(Date.now);
  /** 状态筛选。null = 全部。 */
  const [filter, setFilter] = useState<'running' | 'failed' | 'done' | null>(null);

  const hasUnfinishedJobs = data?.items.some(job => !TERMINAL.includes(job.status)) ?? false;
  useEffect(() => {
    if (!hasUnfinishedJobs) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [hasUnfinishedJobs]);

  async function control(
    job: JobView,
    action: (id: string) => Promise<unknown>,
    label: string,
  ) {
    setBusyId(job.job_id);
    setNotice(null);
    try {
      await action(job.job_id);
      setFailed(false);
      setNotice(`已${label}该任务。`);
      await reload();
    } catch (caught) {
      setFailed(true);
      setNotice(caught instanceof Error ? caught.message : `${label}任务失败。`);
    } finally {
      setBusyId(null);
    }
  }

  if (loading && data === null) return <p className="empty">正在读取后台任务……</p>;
  if (error !== null) {
    return <div className="error-note" role="alert">
      <p>{error}</p>
      <p className="hint">读取失败不会取消任务，可重试查看最新状态。</p>
      <button type="button" className="btn small" onClick={() => void reload()}>重试</button>
    </div>;
  }
  if (data === null || data.items.length === 0) {
    return <StateBlock
      type="empty"
      title="没有后台任务"
      description={projectId
        ? '这个项目还没有发起过任务。写第一章时会产生第一个。'
        : '还没有发起过任务。任务由章节生成、审校、摘要这些动作产生。'}
      nextStep="任务是可中断可续跑的：每个节点跑完都会落一个检查点。"
    />;
  }

  const items = data.items.filter(job => filter === null
    || (filter === 'running' && !TERMINAL.includes(job.status))
    || (filter === 'failed' && job.status === 'failed')
    || (filter === 'done' && job.status === 'completed'));

  return <section className="jobs-tab" aria-label="后台任务列表">
    <div className="cs-toolbar jobs-toolbar">
      <button
        type="button"
        className={`chipf${filter === null ? ' on' : ''}`}
        aria-pressed={filter === null}
        onClick={() => setFilter(null)}
      >全部 {data.total}</button>
      <button
        type="button"
        className={`chipf${filter === 'running' ? ' on' : ''}`}
        aria-pressed={filter === 'running'}
        onClick={() => setFilter('running')}
      >未结束</button>
      <button
        type="button"
        className={`chipf${filter === 'failed' ? ' on' : ''}`}
        aria-pressed={filter === 'failed'}
        onClick={() => setFilter('failed')}
      >失败</button>
      <button
        type="button"
        className={`chipf${filter === 'done' ? ' on' : ''}`}
        aria-pressed={filter === 'done'}
        onClick={() => setFilter('done')}
      >已完成</button>
      <span className="grow" />
      <span className="hint">当前显示 {items.length} 项</span>
      <button type="button" className="btn small" disabled={loading} onClick={() => void reload()}>
        {loading ? '刷新中…' : '刷新'}
      </button>
    </div>

    {notice !== null && <p
      className={`jobs-notice ${failed ? 'op-error' : 'hint'}`}
      role="status"
    >{notice}</p>}

    <div>
      <div className="job head" aria-hidden="true">
        <span className="job-expander" />
        <span className="job-info">任务与作品章节</span>
        <span className="job-status">状态</span>
        <span className="job-stage">最近阶段</span>
        <span className="job-elapsed">总历时</span>
        <span className="job-actions">控制</span>
      </div>

      {items.length === 0
        ? <p className="empty">这一档下没有任务。点「全部」看其余的。</p>
        : <ul className="jobs-list">{items.map(job => {
          const terminal = TERMINAL.includes(job.status);
          const busy = busyId === job.job_id;
          const open = expanded === job.job_id;
          const detailsId = `${detailsPrefix}-${job.job_id}`;
          const summary = errorSummary(job);
          return <li className="job-record" key={job.job_id}>
            {/* 展开按钮和控制按钮并列，避免嵌套 button。 */}
            <div className="job">
              <button
                type="button"
                className="chev job-expander"
                aria-expanded={open}
                aria-controls={detailsId}
                aria-label={`${open ? '收起' : '展开'}任务详情`}
                onClick={() => setExpanded(open ? null : job.job_id)}
              >{open ? '▾' : '▸'}</button>
              <span className="job-info">
                <b>{JOB_TYPE_LABELS[job.job_type] ?? '任务类型待核对'}</b>
                <span className="job-scope">
                  {job.project_title?.trim() || '作品名称暂不可用'} · {chapterLabel(job)}
                </span>
              </span>
              <span className={`job-status job-st st-txt ${toneOf(job.status)}`}>
                <i className={`dot ${toneOf(job.status) === 'run' ? 'run' : ''}`} />
                {STATUS_LABEL[job.status] ?? job.status}
              </span>
              <span className="job-stage">
                <span className="job-field-label">最近阶段</span>
                <span>{stageLabel(job)}</span>
                {job.revision_round > 0 && <small>第 {job.revision_round} 轮修订</small>}
              </span>
              <span className="job-elapsed">
                <span className="job-field-label">总历时</span>
                <span>{elapsedLabel(job, now)}</span>
              </span>
              <span className="job-actions">
                <button
                  type="button"
                  className="btn small"
                  disabled={busy || job.status !== 'running'}
                  title={job.status === 'running' ? undefined : '只有进行中的任务可以暂停'}
                  onClick={() => void control(job, pauseJob, '暂停')}
                >暂停</button>
                <button
                  type="button"
                  className="btn small"
                  disabled={busy || job.status !== 'paused'}
                  title={job.status === 'paused' ? undefined : '只有已暂停的任务可以继续'}
                  onClick={() => void control(job, resumeJob, '继续')}
                >继续</button>
                <button
                  type="button"
                  className="btn small"
                  disabled={busy || terminal}
                  title={terminal ? '任务已经结束，不能取消' : undefined}
                  onClick={() => void control(job, cancelJob, '取消')}
                >取消</button>
              </span>
            </div>

            {open && <section className="job-details" id={detailsId} aria-label="任务详情">
              {job.progress_note && <p className="job-progress">{job.progress_note}</p>}
              <dl className="job-metadata">
                <div><dt>创建时间</dt><dd>{timestamp(job.created_at)}</dd></div>
                <div><dt>最近更新</dt><dd>{timestamp(job.updated_at)}</dd></div>
                <div><dt>结束时间</dt><dd>{terminal ? timestamp(job.finished_at) : '尚未结束'}</dd></div>
                <div><dt>修订轮次</dt><dd>{job.revision_round} 轮</dd></div>
                {job.tokens_used > 0 && <div><dt>任务用量</dt><dd>{job.tokens_used.toLocaleString('zh-CN')} token</dd></div>}
                {job.cost_used > 0 && <div><dt>已记录费用</dt><dd>{job.cost_used.toFixed(4)}</dd></div>}
              </dl>

              {summary !== null && <div className="errow job-error-detail">
                <div className="errow-h">
                  <i className="dot err" />
                  <b>错误详情</b>
                </div>
                {job.error_type && <p className="hint">错误类型：<code>{job.error_type}</code></p>}
                <p className="trace">{job.error_detail || '未记录错误详情。'}</p>
              </div>}

              {/*
                这一组只有一个用途：出问题时贴给别人看。所以每个值都给复制钮
                ——job_id / thread_id 是 32 位 hex，手选漏掉首尾字符之后，
                对方按这个 id 什么也查不到，比不给更糟（报告第 212 行）。

                占位值（「未关联章节」「未记录」）不给钮：把这四个字复制走
                对谁都没用，多一个钮反而像那里有东西可拿。
              */}
              <h4>诊断标识</h4>
              <dl className="job-metadata job-identifiers">
                <div><dt>任务 ID</dt><dd><CopyableCode label="任务 ID" value={job.job_id} /></dd></div>
                <div><dt>作品 ID</dt><dd><CopyableCode label="作品 ID" value={job.project_id} /></dd></div>
                <div><dt>章节 ID</dt><dd><CopyableCode
                  label="章节 ID" value={job.chapter_id ?? '未关联章节'}
                  placeholder={job.chapter_id === null} /></dd></div>
                <div><dt>任务类型</dt><dd><CopyableCode label="任务类型" value={job.job_type} /></dd></div>
                <div><dt>最近节点</dt><dd><CopyableCode
                  label="最近节点" value={job.current_node ?? '未记录'}
                  placeholder={job.current_node === null} /></dd></div>
                <div><dt>执行线程</dt><dd><CopyableCode label="执行线程" value={job.thread_id} /></dd></div>
              </dl>
            </section>}

            {!open && summary !== null && <p
              className="op-error job-error-summary"
              role="alert"
            >
              <span>{summary}</span>
              <button type="button" className="btn small" aria-controls={detailsId} onClick={() => setExpanded(job.job_id)}>
                查看详情
              </button>
            </p>}
          </li>;
        })}</ul>}

      <p className="hint jobs-explanation">
        <Icon name="restore" small />
        总历时从创建计至当前或结束，包含排队、暂停与等待确认。点击刷新获取最新状态。
      </p>
    </div>
  </section>;
}
