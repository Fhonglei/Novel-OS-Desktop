/**
 * 控制台「后台任务」分页（设计稿 `#csJobs` 的 `.job` 表，规格 18.1、26.5）。
 *
 * ## 为什么这里要有暂停 / 继续 / 取消
 *
 * 一个只能看不能停的任务列表，在任务跑飞时对用户毫无用处——他唯一的
 * 选择变成杀进程，而那会丢掉 checkpoint。
 *
 * 按钮的可用性由任务状态决定，禁用时把原因写在 title 上：
 * 画一个点了没反应的按钮比置灰更糟。
 *
 * ## 展开显示的是控制按钮，不是设计稿的节点事件时间线
 *
 * 设计稿点开一行会展开七条 `.jev`（`#7 node_started · prose_writer · 8.1s`）。
 * 那个**没有数据源**：后端只有 `/{job_id}/stream`（SSE 实时推送，断开就没有
 * 回放），没有历史事件列表端点；`JobView` 里与节点有关的只有 `current_node`
 * 一个字段。编一份事件序列出来是交接文档 3.3 禁止的。
 *
 * 所以保留设计稿的交互形态（chev、点行展开），装真实有用的内容：
 * 三个控制按钮 + 错误详情 + 进度说明。这三样在设计稿里没有位置，
 * 而它们是这一页真正能让用户做点什么的部分。
 */

import { useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { StateBlock } from '@/components/StateBlock';
import { usePanelData } from '@/hooks/usePanelData';
import { cancelJob, fetchJobs, pauseJob, resumeJob } from '@/services/inspectorClient';
import type { JobStatus, JobView } from '@/types/inspector';

const STATUS_LABEL: Record<JobStatus, string> = {
  pending: '排队中',
  running: '进行中',
  paused: '已暂停',
  awaiting_user: '等你处理',
  completed: '已完成',
  failed: '失败',
  cancelled: '已取消',
};

/** 终态任务不能再控制。列在这里而不是散在各个按钮的条件里。 */
const TERMINAL: JobStatus[] = ['completed', 'failed', 'cancelled'];

/**
 * 行栅格。设计稿 `.job` 是 6 列，这里第 7 列放常驻的控制按钮。
 *
 * 头行与数据行共用同一个值，写成常量而不是各写一遍——两处不一致时列会错位，
 * 而那种错位看起来像「表头对不上内容」，很难想到是两个字符串写歪了。
 */
const ROW_COLUMNS = '20px minmax(0,1.5fr) 92px 88px minmax(0,1fr) 74px auto';

/** 设计稿 `.st-txt` 的四档语义色。 */
function toneOf(status: JobStatus): string {
  if (status === 'failed') return 'err';
  if (status === 'awaiting_user') return 'wait';
  if (status === 'completed') return 'done';
  if (status === 'cancelled') return 'off';
  return 'run';
}

interface JobsTabProps {
  /** 只看当前项目的任务。为空时看全部——用户还没选项目时仍应能看到有任务在跑。 */
  projectId: string;
}

export function JobsTab({ projectId }: JobsTabProps) {
  const { data, loading, error, reload } = usePanelData(
    () => fetchJobs(projectId ? { projectId } : {}),
    [projectId],
    '读取后台任务失败。',
  );
  const [busyId, setBusyId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [expanded, setExpanded] = useState<string | null>(null);
  /** 状态筛选。null = 全部。 */
  const [filter, setFilter] = useState<'running' | 'failed' | 'done' | null>(null);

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
      {/*
        「正在跑的任务不受影响」这句必须说：它由后端编排器推进，
        与这个界面能不能读到无关。不说的话用户会以为任务也挂了。
      */}
      <p className="hint">
        任务状态存在数据库里。正在跑的任务不受影响——它由后端的编排器推进，
        与这个界面能不能读到无关。
      </p>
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

  return <>
    <div className="cs-toolbar">
      <button
        type="button"
        className={`chipf${filter === null ? ' on' : ''}`}
        onClick={() => setFilter(null)}
      >全部 {data.total}</button>
      <button
        type="button"
        className={`chipf${filter === 'running' ? ' on' : ''}`}
        onClick={() => setFilter('running')}
      >未结束</button>
      <button
        type="button"
        className={`chipf${filter === 'failed' ? ' on' : ''}`}
        onClick={() => setFilter('failed')}
      >失败</button>
      <button
        type="button"
        className={`chipf${filter === 'done' ? ' on' : ''}`}
        onClick={() => setFilter('done')}
      >已完成</button>
      <span className="grow" />
      <span className="hint">点任务行展开控制与详情</span>
      <button type="button" className="btn small" onClick={() => void reload()}>刷新</button>
    </div>

    {notice !== null && <p
      className={failed ? 'op-error' : 'hint'}
      role="status"
      style={{ padding: '8px 16px 0' }}
    >{notice}</p>}

    <div>
      <div className="job head" style={{ gridTemplateColumns: ROW_COLUMNS }}>
        <span />
        <span>任务</span>
        <span>状态</span>
        <span>修订轮次</span>
        <span>当前节点</span>
        <span>更新</span>
        <span>控制</span>
      </div>

      {items.length === 0
        ? <p className="empty">这一档下没有任务。点「全部」看其余的。</p>
        : items.map(job => {
          const terminal = TERMINAL.includes(job.status);
          const busy = busyId === job.job_id;
          const open = expanded === job.job_id;
          return <div key={job.job_id}>
            {/*
              行本身不是 button。设计稿把整行做成可点的 button 来展开事件，
              但控制按钮必须常驻在行上（见文件头），而 button 套 button 会让
              HTML 解析器自动闭合外层——症状是「点了没反应」而源码标签是配平的
              （交接文档 7.1）。所以：chev 单独一个小按钮管展开，
              控制按钮是它的兄弟。
            */}
            <div className="job" style={{ gridTemplateColumns: ROW_COLUMNS }}>
              <button
                type="button"
                className="chev"
                aria-expanded={open}
                aria-label={`${open ? '收起' : '展开'}任务详情`}
                onClick={() => setExpanded(open ? null : job.job_id)}
              >{open ? '▾' : '▸'}</button>
              <span>
                <b>{job.job_type}{job.chapter_id !== null ? ` · ${job.chapter_id}` : ''}</b>
                <span className="slug">{job.job_id}</span>
              </span>
              <span className={`job-st st-txt ${toneOf(job.status)}`}>
                <i className={`dot ${toneOf(job.status) === 'run' ? 'run' : ''}`} />
                {STATUS_LABEL[job.status] ?? job.status}
              </span>
              <span className="mono">
                {job.revision_round > 0 ? `第 ${job.revision_round} 轮` : '—'}
              </span>
              <span className="node">{job.current_node ?? '—'}</span>
              <span className="when">{job.updated_at}</span>
              <span style={{ display: 'flex', gap: 5, flex: 'none' }}>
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

            {/* 展开层放次要信息：进度说明、错误详情、用量。 */}
            {open && <div style={{ padding: '0 16px 14px 36px' }}>
              {job.progress_note !== null && <p className="hint">{job.progress_note}</p>}

              {job.error_detail !== null && <div className="errow" style={{
                padding: '8px 0 0', borderBottom: 0,
              }}>
                <div className="errow-h">
                  <i className="dot err" />
                  <b>{job.error_type ?? '失败'}</b>
                </div>
                <p className="trace">{job.error_detail}</p>
              </div>}

              {/* 任务自己记的 token 与费用。0 可能是没配价格，所以只在有值时显示。 */}
              {job.tokens_used > 0 && <p className="hint">
                {job.tokens_used.toLocaleString('zh-CN')} token
                {job.cost_used > 0 && ` · ${job.cost_used.toFixed(4)}`}
              </p>}
            </div>}

            {/*
              错误详情在收起态也要能看到一句。它是判断「重试还是改配置」的
              唯一线索，藏在展开层里等于要求用户先猜到「这一行有问题」。
            */}
            {!open && job.error_detail !== null && <p
              className="op-error"
              role="alert"
              style={{ padding: '0 16px 8px 36px', fontSize: 11 }}
            >{job.error_detail}</p>}
          </div>;
        })}

      <p className="hint" style={{ padding: '12px 16px' }}>
        <Icon name="restore" small />
        失败的任务可以从最后一个检查点续跑，不必从头重来——每个节点跑完都会落一个检查点。
      </p>
    </div>
  </>;
}
