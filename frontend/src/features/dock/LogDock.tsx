/**
 * 创作日志：本章的 AI 调用时间线（规格 18.1 底部控制台运行日志）。
 *
 * ## 与「token 用量」里那个列表的分工
 *
 * 控制台的用量分区已经有一份「最近调用」，但它是**账单**：按项目聚合、
 * 显示原始 `agent_id`、和 token 与费用排在一起。这里回答的是另一个问题——
 * 「我这一章刚才都发生了什么」。所以按章节过滤、显示 Agent 中文名、
 * 按时间倒序读，费用退到次要位置。
 *
 * ## 为什么不是一排绿对勾
 *
 * 设计稿上每条日志前面都是绿色对勾。但 `agent_runs.status` 有四态，
 * 其中 `schema_error`（模型回了东西但不合契约）与 `model_error`
 * （调用本身失败）对用户意味着完全不同的下一步：前者该重试或改 prompt，
 * 后者该看网络与配置。全画成对勾等于把失败藏起来——而失败恰好是用户
 * 最需要从日志里看到的东西。
 *
 * 状态用「形状 + 颜色」双重编码（product-ui.md §9），灰度与色盲下仍可区分。
 *
 * ## 为什么不写「发现 1 条可回收伏笔」
 *
 * 设计稿上有这类结论。它出自 Agent 的结构化输出（`agent_runs.output_payload`），
 * 而那一列可能有几万字，列表接口不返回它（规格 19.3）。所以这里给的是
 * 确实记录在案的：谁跑的、哪个节点、成没成、多久、多少 token。
 * 宁可少一句话，也不能把「AI 检查了伏笔」写成「发现 1 条可回收伏笔」——
 * 后者是编的，而用户会拿它当结论。
 */

import { useState } from 'react';

import { usePanelData } from '@/hooks/usePanelData';
import { fetchActivityLog } from '@/services/inspectorClient';
import type { ActivityLogEntry } from '@/types/inspector';

interface LogDockProps {
  chapterId: string;
  /** 补丁确认、生成完成之类的外部事件递增它，日志跟着重取。 */
  refreshKey?: number;
}

/** 一页取多少条。够看完一章的生成过程，又不至于让首屏等太久。 */
const PAGE_LIMIT = 100;

/**
 * 状态的形状符号。与 EditorialDock 的 ACTIVITY_GLYPHS 同一套视觉语言：
 * ✓ 成功、✕ 失败，同一个符号在两个面板里含义必须一致。
 */
const STATUS_GLYPHS: Record<string, string> = {
  ok: '✓',
  schema_error: '⚠',
  model_error: '✕',
  blocked: '⊘',
};

/** 筛选档位。「全部」在最前，与设计稿的「全部日志」对应。 */
const FILTERS: { value: string | null; label: string }[] = [
  { value: null, label: '全部' },
  { value: 'ok', label: '成功' },
  { value: 'model_error', label: '调用失败' },
  { value: 'schema_error', label: '不合契约' },
  { value: 'blocked', label: '被拦下' },
];

/** 只显示时分。日志读的是「刚才」，年月日是噪音。 */
function clockOf(iso: string): string {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return '--:--';
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${pad(at.getHours())}:${pad(at.getMinutes())}`;
}

function formatLatency(ms: number): string {
  return ms < 1000 ? `${ms} 毫秒` : `${(ms / 1000).toFixed(1)} 秒`;
}

function LogRow({ entry }: { entry: ActivityLogEntry }) {
  const [open, setOpen] = useState(false);
  const tokens = entry.input_tokens + entry.output_tokens;

  return <li className={`log-row ${entry.succeeded ? '' : 'is-failed'}`}>
    <span className="log-clock">{clockOf(entry.created_at)}</span>

    {/*
      形状 + 颜色双重编码。aria-hidden 是因为状态已经由下面的
      log-status 文本承载，读屏软件不该把符号再念一遍。
    */}
    <span
      className={`log-glyph ${entry.succeeded ? 'is-ok' : 'is-failed'}`}
      aria-hidden="true"
    >{STATUS_GLYPHS[entry.status] ?? '·'}</span>

    <div className="log-main">
      <p className="log-line">
        <span className="log-agent">{entry.agent_name}</span>
        {/* 失败时状态必须在第一行，不能藏进折叠区。 */}
        {!entry.succeeded && <span className="log-status">{entry.status_label}</span>}
        {entry.node_name !== null && <span className="log-node">{entry.node_name}</span>}
      </p>

      <p className="log-meta">
        {entry.agent_group_label !== null && <span>{entry.agent_group_label}</span>}
        {/* 用户要能回答「这一段是哪个模型写的」（原则 15、16）。 */}
        <span className="model-wire">{entry.model_name}</span>
        {entry.latency_ms !== null && <span>{formatLatency(entry.latency_ms)}</span>}
        {tokens > 0 && <span>{tokens.toLocaleString('zh-CN')} token</span>}
        {entry.retry_count > 0 && <span className="log-retry">重试 {entry.retry_count} 次</span>}
      </p>

      {/*
        错误详情默认折叠但**可展开**。上游错误文本可能很长，平铺会把
        时间线冲散；完全不给则用户无法排错。
      */}
      {entry.error_detail !== null && entry.error_detail !== '' && <>
        <button
          type="button"
          className="log-more"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
        >{open ? '收起错误详情' : '查看错误详情'}</button>
        {open && <p className="log-error">
          {entry.error_type !== null && <span className="log-error-type">{entry.error_type}</span>}
          {entry.error_detail}
        </p>}
      </>}
    </div>
  </li>;
}

export function LogDock({ chapterId, refreshKey = 0 }: LogDockProps) {
  const [filter, setFilter] = useState<string | null>(null);

  const { data, loading, error, reload } = usePanelData(
    // 没选章节时返回 null：这是 usePanelData 约定的「前置条件不满足」，
    // 不发请求也不报错。直接调用会白发一次带空 id 的请求，然后拿到 404。
    () => (chapterId === '' ? null : fetchActivityLog(chapterId, {
      limit: PAGE_LIMIT,
      ...(filter === null ? {} : { status: filter }),
    })),
    [chapterId, filter, refreshKey],
    '读取创作日志失败。',
  );

  if (chapterId === '') {
    return <div className="log-dock">
      <p className="empty">先在左栏卷章树选一章，这里显示那一章的 AI 调用记录。</p>
    </div>;
  }

  if (loading && data === null) {
    return <div className="log-dock" aria-busy="true">
      <div className="skeleton skeleton-line" />
      <div className="skeleton skeleton-line" />
      <div className="skeleton skeleton-line" />
    </div>;
  }

  if (error !== null && data === null) {
    return <div className="log-dock">
      <div className="error-note" role="alert">
        <p>{error}</p>
        {/* `.btn small` 与 UsageTab / EditorialDock 的同款「错误+重试」对齐。
            注意下面筛选行的「刷新」刻意仍是 `.btn-sm`：那一行被
            `.log-filters button` 覆写成 22px，是筛选片而非动作钮。 */}
        <button type="button" className="btn small" onClick={() => void reload()}>重试</button>
      </div>
    </div>;
  }

  if (data === null) return null;

  const counts = data.counts_by_status;
  const okCount = counts.ok ?? 0;

  return <div className="log-dock">
    <div className="log-head">
      {/*
        筛选档位带计数。计数来自后端的全量统计而不是当前列表长度——
        列表被 limit 截断时，数列表长度得到的是「这一页有几条」，
        而筛选器旁边的数字，用户理解成「一共有几条」。
      */}
      <div className="log-filters" role="group" aria-label="日志筛选">
        {FILTERS.map(item => {
          const count = item.value === null ? data.total_count : (counts[item.value] ?? 0);
          // 一条都没有的档位不渲染：五个按钮里三个是 0，筛选器本身就成了噪音。
          if (count === 0 && item.value !== null) return null;
          return <button
            key={item.label}
            type="button"
            className={filter === item.value ? 'is-active' : ''}
            aria-pressed={filter === item.value}
            onClick={() => setFilter(item.value)}
          >{item.label} {count}</button>;
        })}
      </div>
      <button type="button" className="btn-sm" onClick={() => void reload()}>刷新</button>
    </div>

    {/* 后端已经区分了「还没跑过」与「筛掉了」，直接显示那句话。 */}
    <p className="log-message" role="status">{data.message}</p>

    {data.total_count > 0 && okCount < data.total_count && filter === null
      && <p className="log-hint">
        有 {data.total_count - okCount} 条未成功。点上面的档位只看它们。
      </p>}

    {data.entries.length > 0 && <ul className="log-list">
      {data.entries.map(entry => <LogRow key={entry.run_id} entry={entry} />)}
    </ul>}

    {/* 截断了要说出来，否则用户以为这就是全部。 */}
    {data.truncated && <p className="log-hint">
      只显示最近 {data.entries.length} 条。更早的记录在运行日志里查。
    </p>}
  </div>;
}
