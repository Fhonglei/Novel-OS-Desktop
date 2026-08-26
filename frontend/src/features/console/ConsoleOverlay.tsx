/**
 * 控制台（设计稿 `#scrConsole`，第 3233–3451 行）。
 *
 * 四个分页：运行日志 / 后台任务 / token 用量 / 错误。
 *
 * 数据分区只在切到对应页签时挂载：任务列表与用量统计各自要发请求，
 * 常驻挂载等于每次打开应用都白发两个请求，而用户根本没看。
 *
 * ## 与设计稿的两处偏差
 *
 * 1. **运行日志只有前端操作，没有后端节点事件。** 设计稿把两者混在一条流里
 *    （`node.prose_writer 开始`、`context.build 完成`）。前端拿不到那些：
 *    后端没有「历史节点事件列表」端点（`/{job_id}/stream` 是 SSE 实时推送，
 *    断开就没有回放），只有 `JobView.progress_note` 这一个当前状态字段。
 *    所以这一页写明它记的是什么，不假装有节点事件。
 * 2. **后台任务不展开节点事件时间线。** 同一个缺口：`.jev` 那七行
 *    （`#7 node_started · prose_writer`）没有数据源。与 Agent 中心的工作流
 *    时间线是同一类，`docs/mockup-migration.md` 里已记为暂缓。
 *    换来的是设计稿没画但真实可用的三个控制按钮（暂停 / 继续 / 取消）。
 */

import { useState } from 'react';

import { Icon } from '@/components/IconSprite';
import { ErrorsTab } from '@/features/console/ErrorsTab';
import { JobsTab } from '@/features/console/JobsTab';
import { UsageTab } from '@/features/console/UsageTab';
import type { ConsoleEntry, OperationState } from '@/types/ui';

type ConsoleTab = 'log' | 'jobs' | 'tokens' | 'error';

interface Props {
  entries: ConsoleEntry[];
  operation: OperationState;
  onCancel: () => void;
  onClear: () => void;
  /** 后台任务与用量按当前项目过滤；为空时显示全部。 */
  projectId: string;
}

const TABS: { id: ConsoleTab; label: string }[] = [
  { id: 'log', label: '运行日志' },
  { id: 'jobs', label: '后台任务' },
  { id: 'tokens', label: 'token 用量' },
  { id: 'error', label: '错误' },
];

export function ConsoleOverlay({ entries, operation, onCancel, onClear, projectId }: Props) {
  const [tab, setTab] = useState<ConsoleTab>('log');

  const errorCount = entries.filter(entry => entry.level === 'error').length;

  return <section
    className="mk"
    aria-label="控制台"
    style={{ display: 'flex', flexDirection: 'column', minHeight: 0, height: '100%' }}
  >
    <div className="cs-tabs" role="tablist" aria-label="控制台分页">
      {TABS.map(item => <button
        key={item.id}
        type="button"
        className={tab === item.id ? 'on' : ''}
        role="tab"
        aria-selected={tab === item.id}
        onClick={() => setTab(item.id)}
      >
        {item.label}
        {/*
          错误计数只统计前端日志里的错误条目。任务侧的错误在「错误」页里
          按 agent_runs 统计，两者口径不同，所以不在这里合成一个数——
          合起来的话用户点进去会发现数量对不上。
        */}
        {item.id === 'error' && errorCount > 0
          && <span className="count red">{errorCount}</span>}
      </button>)}
    </div>

    {/* 统一的进度、取消与错误承载，生成向导复用同一处。 */}
    <div className="cs-toolbar" role="status" aria-live="polite">
      {operation.status === 'running' && <><i className="dot run" />正在执行：{operation.label}</>}
      {operation.status === 'cancelling' && <><i className="dot wait" />正在取消：{operation.label}</>}
      {operation.status === 'idle' && operation.error === null && <span className="hint">空闲</span>}
      {operation.error !== null && <span className="op-error" role="alert">{operation.error}</span>}
      <span className="grow" />
      {operation.cancellable && <button type="button" className="btn small" onClick={onCancel}>
        取消
      </button>}
    </div>

    <div className="cs-page on" style={{ flex: 1, minHeight: 0, overflow: 'auto' }}>
      {tab === 'log' && <ConsoleLog entries={entries} onClear={onClear} />}
      {tab === 'jobs' && <JobsTab projectId={projectId} />}
      {tab === 'tokens' && <UsageTab projectId={projectId} />}
      {tab === 'error' && <ErrorsTab projectId={projectId} entries={entries} />}
    </div>
  </section>;
}

/**
 * 运行日志（设计稿 `.cs-body.logs` 的三列 `.log-row`）。
 *
 * 三列：时刻 · 内容 · 级别符号。级别用符号而不是文字，是设计稿的选择——
 * 一列 `info / warn / error` 会把内容挤窄，而符号加颜色已经够区分。
 * 但符号本身带 `title`，读屏与鼠标悬停都能拿到文字级别。
 */
function ConsoleLog({ entries, onClear }: {
  entries: ConsoleEntry[];
  onClear: () => void;
}) {
  /** 全部 / 仅错误。设计稿还有「仅节点事件」，但前端没有节点事件（见文件头）。 */
  const [onlyErrors, setOnlyErrors] = useState(false);
  const shown = onlyErrors ? entries.filter(entry => entry.level === 'error') : entries;

  if (entries.length === 0) {
    return <div className="state-box">
      <div className="state-ico"><Icon name="file" /></div>
      <h3>还没有日志</h3>
      <p className="why">
        日志从第一次操作开始记。这里记录你在界面上做的操作与它们的结果。
      </p>
      <p className="next">
        日志只记操作，不记正文，也不记明文 prompt。
        后端节点事件（哪个节点在跑、跑了多久）目前没有历史查询接口，
        所以不在这一页——任务的当前状态在「后台任务」页。
      </p>
    </div>;
  }

  return <>
    <div className="cs-toolbar">
      <button
        type="button"
        className={`chipf${onlyErrors ? '' : ' on'}`}
        onClick={() => setOnlyErrors(false)}
      >全部 {entries.length}</button>
      <button
        type="button"
        className={`chipf${onlyErrors ? ' on' : ''}`}
        onClick={() => setOnlyErrors(true)}
      >仅错误 {entries.filter(entry => entry.level === 'error').length}</button>
      <span className="grow" />
      <span className="hint">只记操作，不记正文与明文 prompt</span>
      <button type="button" className="btn small" onClick={onClear}>清空日志</button>
    </div>

    {/*
      外层的 `console-log` 不是装饰：`.log-row` 这个类名创作日志（LogDock）
      也在用，两者结构不同。样式表按容器区分（panels.css 与 dock.css 各限定
      一个祖先类），去掉这个类名会让这里的日志套上创作日志的时间线栅格。
    */}
    <div className="console-log logs" style={{ padding: '10px 16px' }}>
      {shown.length === 0
        ? <p className="empty">没有错误条目。点「全部」看其余日志。</p>
        : shown.map(entry => <div key={entry.id} className={`log-row is-${entry.level}`}>
            <span>{entry.time}</span>
            <span>{entry.message}</span>
            <span
              className={entry.level === 'error' ? 'log-warn'
                : entry.level === 'warn' ? 'log-warn' : 'log-ok'}
              title={entry.level}
            >
              {entry.level === 'error' ? '×' : entry.level === 'warn' ? '!' : '✓'}
            </span>
          </div>)}
    </div>
  </>;
}
