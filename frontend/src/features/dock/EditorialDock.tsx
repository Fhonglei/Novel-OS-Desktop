/**
 * AI 编辑部：31 个 Agent 的实时状态（规格第 7 章、第 27 章、18.1）。
 *
 * ## 为什么没有进度条
 *
 * 一次 LLM 调用只有四态：没开始 / 在跑 / 完成 / 失败。它不上报
 * 「完成了 72%」，所以任何百分比都是编出来的。编出来的进度条会让用户
 * 据此判断还要等多久，而那个判断没有依据——更糟的是它会走到 90% 然后卡住。
 *
 * 这里显示真实可得的信息：
 *   - **已耗时**：秒级计时，本地每 100ms 自增，看得出确实在动；
 *   - **上次耗时**：同一个 Agent 上次跑完用了多久，这才是「还要多久」的依据；
 *   - **呼吸点**：全页唯一的连续动画（ai-console §10），只在真有 Agent 在跑时出现。
 *
 * 「已耗时 18.2 秒，上次 16.4 秒」比「72%」信息量大且不骗人。
 *
 * ## 为什么本地计时而不是轮询刷新耗时
 *
 * 耗时要平滑走动才有「在动」的观感。靠轮询实现就得每 100ms 发一次请求。
 * 所以后端只给起点（一次快照里的 elapsed_ms），前端本地累加，
 * 轮询只用于状态变化（默认 3 秒，且只在有活动任务时才轮）。
 */

import { useEffect, useRef, useState } from 'react';

import { usePanelData } from '@/hooks/usePanelData';
import { useVisiblePolling } from '@/hooks/useVisiblePolling';
import { fetchEditorialStatus } from '@/services/editorialClient';
import type { AgentCard, AgentActivity } from '@/types/editorial';

interface EditorialDockProps {
  projectId: string;
  /** 打开模型与设置。未绑定时的唯一出路。 */
  onOpenSettings: () => void;
}

/** 有活动任务时的轮询间隔。没有任务时不轮询。 */
const POLL_MS = 3000;

const ACTIVITY_LABELS: Record<AgentActivity, string> = {
  running: '工作中',
  done: '本轮已完成',
  failed: '失败',
  idle: '本轮未参与',
  never_run: '未运行过',
  unbound: '未配模型',
  unimplemented: '未实现',
};

/**
 * 形状符号。颜色之外的第二重编码，灰度与色盲下仍可区分
 * （product-ui.md §9）。
 */
const ACTIVITY_GLYPHS: Record<AgentActivity, string> = {
  running: '◐',
  done: '✓',
  failed: '✕',
  idle: '○',
  never_run: '·',
  unbound: '△',
  unimplemented: '—',
};

function formatDuration(ms: number): string {
  if (ms < 1000) return `${ms} 毫秒`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} 秒`;
  const minutes = Math.floor(ms / 60_000);
  const seconds = Math.round((ms % 60_000) / 1000);
  return `${minutes} 分 ${seconds} 秒`;
}

export function EditorialDock({ projectId, onOpenSettings }: EditorialDockProps) {
  const { data, loading, error, reload } = usePanelData(
    () => fetchEditorialStatus(projectId || undefined),
    [projectId],
    '读取 AI 编辑部状态失败。',
  );

  const [expanded, setExpanded] = useState<string | null>(null);
  /*
   * 「规划中」分组默认收起：那 11 个永远不会跑，常驻展开会把真正在用的
   * 20 个挤到下面去。但不藏掉——规格里有它们，用户要能知道这一块还没做，
   * 而不是以为自己的库少了几行。
   */
  const [showPlanned, setShowPlanned] = useState(false);
  const hasActive = data?.active_job_id !== null && data?.active_job_id !== undefined;

  // 有活动任务、且页面可见才轮询。没有任务时轮询是纯浪费，且会让日志一直滚；
  // 后台标签页同理（浏览器模式多标签同开会成倍放大），回到前台立即补一次。
  useVisiblePolling(() => { void reload(); }, POLL_MS, hasActive);

  if (loading && data === null) {
    return <div className="editorial-dock" aria-busy="true">
      <div className="skeleton skeleton-line" />
      <div className="skeleton skeleton-line" />
      <div className="skeleton skeleton-line" />
    </div>;
  }

  if (error !== null && data === null) {
    return <div className="editorial-dock">
      <div className="error-note" role="alert">
        <p>{error}</p>
        <button type="button" className="btn small" onClick={() => void reload()}>重试</button>
      </div>
    </div>;
  }

  if (data === null) return null;

  return <div className="editorial-dock">
    <header className="editorial-head">
      <p className="editorial-count">
        <span className={data.running_count > 0 ? 'dot dot-busy is-live' : 'dot'} aria-hidden="true" />
        <span>AI 编辑部 {data.bound_agents}/{data.total_agents}</span>
      </p>
      {/* 当前任务的整体耗时。它和单个 Agent 的耗时是两个尺度。 */}
      {data.active_job_elapsed_ms !== null && <LiveClock
        startMs={data.active_job_elapsed_ms}
        running={data.active_job_status === 'running'}
      />}
    </header>

    <p className="editorial-message">{data.message}</p>
    <p className="hint">五类核心职责按流程调用，专项检查按需开启。上面的绑定数包含独立对话与旧流程能力，无需全部配置后才开写。</p>

    {data.bound_agents === 0 && <button
      type="button"
      className="btn small primary"
      onClick={onOpenSettings}
    >去配置模型</button>}

    {data.groups.map(group => <section className="editorial-group" key={group.group}>
      <p className="editorial-group-head">
        <span>{group.label}</span>
        {group.running_count > 0 && <span className="tag tag-accent">
          {group.running_count} 在跑
        </span>}
      </p>
      <ul className="editorial-list">
        {group.agents.map(agent => <AgentRow
          key={agent.agent_id}
          agent={agent}
          open={expanded === agent.agent_id}
          onToggle={() => setExpanded(
            expanded === agent.agent_id ? null : agent.agent_id,
          )}
        />)}
      </ul>
    </section>)}

    {data.planned_agents.length > 0 && <section className="editorial-group">
      <p className="editorial-group-head">
        <span>规划中（未实现）</span>
        <button
          type="button"
          className="btn small"
          aria-expanded={showPlanned}
          onClick={() => setShowPlanned(value => !value)}
        >{showPlanned ? '收起' : `展开 ${data.planned_agents.length} 个`}</button>
      </p>
      {/* 说明常驻，不随展开出现：分母为什么比规格少，折叠着也要答得上来。 */}
      <p className="hint">
        规格里有、代码里还没有的 Agent。编排图不会调用它们，不计入上面的
        {' '}{data.bound_agents}/{data.total_agents}。
      </p>
      {showPlanned && <ul className="editorial-list">
        {data.planned_agents.map(agent => <AgentRow
          key={agent.agent_id}
          agent={agent}
          open={expanded === agent.agent_id}
          onToggle={() => setExpanded(
            expanded === agent.agent_id ? null : agent.agent_id,
          )}
        />)}
      </ul>}
    </section>}
  </div>;
}

function AgentRow(props: { agent: AgentCard; open: boolean; onToggle: () => void }) {
  const { agent, open } = props;
  const running = agent.activity === 'running';

  return <li className={`editorial-row is-${agent.activity}`}>
    <button
      type="button"
      className="editorial-row-main"
      aria-expanded={open}
      onClick={props.onToggle}
    >
      <span className={running ? 'dot dot-busy is-live' : `dot ${dotClass(agent.activity)}`} aria-hidden="true" />
      <span className="editorial-row-name">{agent.agent_name}</span>
      <span className="editorial-row-state">
        <span aria-hidden="true">{ACTIVITY_GLYPHS[agent.activity]}</span>
        {' '}
        {ACTIVITY_LABELS[agent.activity]}
      </span>
      {/*
        运行中显示走动的耗时。这是真实经过的时间，不是进度估算——
        它会一直往上走，不会停在 90%。
      */}
      {running && agent.elapsed_ms !== null && <LiveClock
        startMs={agent.elapsed_ms}
        running
        compact
      />}
    </button>

    {open && <div className="editorial-row-detail">
      <p className="editorial-duty">{agent.duty}</p>

      <dl className="editorial-facts">
        <div>
          <dt>能力槽位</dt>
          <dd>{agent.capability_slot}</dd>
        </div>
        {/*
          未实现的只给槽位：模型、耗时、运行次数对它都没有意义，
          显示「未绑定」「没有记录」会被读成「去配一下就好」。
        */}
        {agent.implemented && <>
        <div>
          <dt>模型</dt>
          <dd>{agent.model_name === null
            ? <span className="hint">未绑定</span>
            : <span className="editorial-wire">{agent.model_name}</span>}</dd>
        </div>
        {/*
          上次耗时是「还要多久」的唯一有依据的参照。
          没跑过就如实说没有，不给一个估算值。
        */}
        <div>
          <dt>上次耗时</dt>
          <dd>{agent.last_latency_ms === null
            ? <span className="hint">没有记录</span>
            : formatDuration(agent.last_latency_ms)}</dd>
        </div>
        <div>
          <dt>累计运行</dt>
          <dd>{agent.run_count} 次{agent.failed_count > 0 && (
            <span className="editorial-failed">（失败 {agent.failed_count}）</span>
          )}</dd>
        </div>
        {agent.tokens > 0 && <div>
          <dt>本轮 token</dt>
          <dd>{agent.tokens.toLocaleString('zh-CN')}</dd>
        </div>}
        </>}
      </dl>

      {agent.note !== null && <p className={
        agent.activity === 'failed' ? 'op-error' : 'hint'
      }>{agent.note}</p>}
    </div>}
  </li>;
}

function dotClass(activity: AgentActivity): string {
  if (activity === 'failed') return 'dot-error';
  if (activity === 'done') return 'dot-ready';
  if (activity === 'unbound') return 'dot-warn';
  // 未实现不用警示色：它不是「坏了待修」，是「还没做」。
  return '';
}

/**
 * 走动的耗时。
 *
 * 起点由后端给（一次快照里的 elapsed_ms），之后本地累加。
 * 每 100ms 更新一次：再快没有可读性，再慢会显得卡顿。
 *
 * `running` 为 false 时停住不走——暂停的任务耗时不该继续累加，
 * 那会让用户以为它还在跑。
 */
function LiveClock(props: { startMs: number; running: boolean; compact?: boolean }) {
  const { startMs, running } = props;
  const [elapsed, setElapsed] = useState(startMs);
  // 后端给的起点变了就重置：轮询拿回新快照时要跟上，
  // 否则本地累加会与真实耗时越差越远。
  const anchorRef = useRef({ startMs, at: Date.now() });

  useEffect(() => {
    anchorRef.current = { startMs, at: Date.now() };
    setElapsed(startMs);
  }, [startMs]);

  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => {
      const { startMs: base, at } = anchorRef.current;
      setElapsed(base + (Date.now() - at));
    }, 100);
    return () => window.clearInterval(timer);
  }, [running]);

  return <span className={props.compact ? 'editorial-clock is-compact' : 'editorial-clock'}>
    {/* aria-live 关掉：每 100ms 播报一次耗时会把屏幕阅读器刷爆。 */}
    <span aria-hidden="true">已耗时 {formatDuration(elapsed)}</span>
    <span className="sr-only">已耗时 {Math.round(elapsed / 1000)} 秒</span>
  </span>;
}
