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
import { StateBlock } from '@/components/StateBlock';
import { ErrorsTab } from '@/features/console/ErrorsTab';
import { JobsTab } from '@/features/console/JobsTab';
import { UsageTab } from '@/features/console/UsageTab';
import { usePanelData } from '@/hooks/usePanelData';
import { fetchJobs } from '@/services/inspectorClient';
import type { ConsoleEntry, ConsoleLevel, OperationState } from '@/types/ui';

type ConsoleTab = 'log' | 'jobs' | 'tokens' | 'error';

/**
 * 日志行末尾的标记。
 *
 * 稿（3257-3266）用这一列表达**结果**，不是级别：`✓` 已完成、`→` 发生了但
 * 还没有结果、`!` 降级但没中断。所以 `info` 走 `→` 而不是 `✓`——`useOperation`
 * 推 `info` 的两处是「开始：X」和过程提示（`useOperation.ts:83`、`:139`），
 * 两者都还没有结果。给它们打绿勾会让用户以为操作已经成功结束，而实际上
 * 请求可能还在飞。
 *
 * `error` 单独给红色：稿里没有这一档（它那份示例日志没有失败条目），但实现
 * 里有。错误和警告同色的话，「槽位未绑定」这种降级和「请求失败」这种中断
 * 在一屏里长得一样。
 */
const LOG_MARK: Record<ConsoleLevel, { glyph: string; cls: string; title: string }> = {
  info: { glyph: '→', cls: 'log-info', title: '进行中' },
  warn: { glyph: '!', cls: 'log-warn', title: '警告' },
  error: { glyph: '×', cls: 'log-err', title: '错误' },
};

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

/**
 * 「有事等你」的任务状态。徽标只数这些。
 *
 * 不数 completed / failed / cancelled：已经结束的任务不是新消息，
 * 把它们算进来的话徽标会一直挂着一个越来越大的数字，然后被无视——
 * 一个永远亮着的提示等于没有提示。
 */
const ACTIVE_JOB_STATUSES = new Set(['pending', 'running', 'paused', 'awaiting_user']);

export function ConsoleOverlay({ entries, operation, onCancel, onClear, projectId }: Props) {
  const [tab, setTab] = useState<ConsoleTab>('log');

  const errorCount = entries.filter(entry => entry.level === 'error').length;

  /*
   * 后台任务徽标（设计稿 `#csJobs` 的 `.count`）。
   *
   * 为什么在这一层单独取一次，而不是让 JobsTab 把数报上来：徽标的全部价值
   * 是**在打开那一页之前**就告诉你有任务在跑。JobsTab 只有被选中才挂载，
   * 等它报数就永远晚一步——用户得先点进去，才知道自己该点进去。
   *
   * 代价是与 JobsTab 各发一次 `fetchJobs`。本机回环上的一个 GET，
   * 换「不点开就知道有没有在跑的任务」，这个交换是值的。
   *
   * **为什么不用 `GET /api/jobs/unfinished`**（它名字看起来正是干这个的）：
   * 那个端点是为崩溃恢复设计的（规格 9.2），口径与徽标要的不是一回事——
   *   1. 它**不按项目过滤**，返回所有项目的未完成任务。控制台是看当前项目的，
   *      别的书有任务在跑不该在这里报数。
   *   2. 它的状态集是 `running/paused/awaiting_user`，**不含 `pending`**。
   *      排队中的任务对用户是「有事在等」，漏掉它徽标就会在刚提交任务时
   *      显示 0——那正是最该显示的时候。
   * 所以这里按项目拉列表再自己筛状态。别把它「简化」成那个端点。
   */
  const jobs = usePanelData(
    () => fetchJobs(projectId ? { projectId } : {}),
    [projectId],
    '读取后台任务数失败。',
  );
  /*
   * 读不到就不显示徽标（而不是显示 0 或一个问号）。
   *
   * 徽标是「有 N 件事等你」的断言。读不到的时候显示 0 是在断言「没有事」，
   * 那可能是假的；显示问号则是在一个装饰性元素上制造焦虑，而真正的错误
   * 提示应该在「后台任务」页里给（那里有重试）。所以这里安静地不显示。
   */
  const activeJobCount = (jobs.data?.items ?? [])
    .filter(job => ACTIVE_JOB_STATUSES.has(job.status)).length;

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
        {/*
          后台任务徽标。数的是「还没结束」的任务，不是任务总数——
          点进去看到的列表会更长（含已完成的），所以这里给 title 说清
          这个数是什么，避免「徽标 1、列表 20」被当成对不上。
        */}
        {item.id === 'jobs' && activeJobCount > 0 && <span
          className="count"
          title={`${activeJobCount} 个任务还没结束（等待、运行中、已暂停或等你确认）`}
        >{activeJobCount}</span>}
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
    /*
      改用 StateBlock。此前这里手搓 `.state-box`，两段文字写的是设计稿的裸类名
      `.why` / `.next`——而项目定义的是 `.state-why` / `.state-next`，裸名只在
      `.mk` 作用域内有定义（mockup.css:1012）。这一屏不在 MkScope 里，所以那两段
      **一点样式都没拿到**，和正文一个颜色一个字号。

      样式覆盖守卫查不出这一类：`.why` 在 mockup.css 里确实有定义，守卫只问
      「有没有定义」，不问「有没有匹配上这个元素」。bits.css 给子件加 state- 前缀
      就是为了避免这种误用，绕过前缀等于把那层保护关掉。
    */
    return <StateBlock
      description="日志从第一次操作开始记。这里记录你在界面上做的操作与它们的结果。"
      icon={<Icon name="file" />}
      nextStep={'日志只记操作，不记正文，也不记明文 prompt。'
        + '后端节点事件（哪个节点在跑、跑了多久）目前没有历史查询接口，'
        + '所以不在这一页——任务的当前状态在「后台任务」页。'}
      title="还没有日志"
      type="empty"
    />;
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
        : shown.map(entry => {
            const mark = LOG_MARK[entry.level];
            return <div key={entry.id} className={`log-row is-${entry.level}`}>
              <span>{entry.time}</span>
              <span>{entry.message}</span>
              {/* 标记是给眼睛扫的，含义交给 title；符号本身不进无障碍名。 */}
              <span className={mark.cls} title={mark.title} aria-hidden="true">{mark.glyph}</span>
              <span className="sr-only">{mark.title}</span>
            </div>;
          })}
    </div>
  </>;
}
