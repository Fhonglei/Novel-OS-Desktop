/**
 * 状态类面板：伏笔到期、叙事线状态、上下文来源、故事健康、命名一致性。
 *
 * 这五个都是项目级或章节级的状态呈现，没有写操作——用户的每一次决定
 * 仍然走各自领域已有的确认入口（最高原则 11、12）。
 */

import { bibleSectionForAssetType } from '@/features/browser/bibleSections';
import { PanelShell } from '@/features/inspector/FindingItem';
import { usePanelData } from '@/hooks/usePanelData';
import {
  fetchForeshadowReminders,
  fetchLatestContextSources,
  fetchNamingConsistency,
  fetchNarrativeLineStatus,
  fetchStoryHealth,
} from '@/services/inspectorClient';
import type { NamingAssetRef, NamingIssue } from '@/types/inspector';

const NO_PROJECT = '请先在顶栏选择项目。';
const NO_CHAPTER = '请先在左栏或顶栏选择章节。';

/** 伏笔到期提醒（规格 7.1 到期告警）。已过期的排最前并标红。 */
export function ForeshadowPanel({ projectId }: { projectId: string }) {
  const { data, loading, error, reload } = usePanelData(
    () => (projectId ? fetchForeshadowReminders(projectId) : null),
    [projectId],
    '读取伏笔提醒失败。',
  );

  return <PanelShell
    title="伏笔提醒"
    loading={loading}
    error={error}
    onRetry={() => void reload()}
    blockedHint={projectId ? null : NO_PROJECT}
    badge={data && data.overdue_count > 0
      ? <span className="status-chip status-error">{data.overdue_count} 已过期</span>
      : data && data.items.length > 0
        ? <span className="status-chip status-connecting">{data.items.length}</span>
        : null}
  >
    {data && <>
      <p className="hint">{data.message}</p>
      {data.items.length > 0 && <ul className="foreshadow-list">
        {data.items.map(item => <li
          key={item.asset_id}
          className={item.is_overdue ? 'is-overdue' : ''}
        >
          <p className="foreshadow-head">
            <span className="asset-name">{item.name}</span>
            {item.is_overdue
              ? <span className="status-chip status-error">
                  已过期 {Math.abs(item.chapters_until_due ?? 0)} 章
                </span>
              : item.chapters_until_due !== null
                ? <span className="chapter-meta">还有 {item.chapters_until_due} 章到期</span>
                : <span className="chapter-meta">未设预期回收章</span>}
          </p>
          {item.hint_description && <p className="asset-summary">埋设：{item.hint_description}</p>}
          {item.payoff_description
            ? <p className="asset-summary">计划回收：{item.payoff_description}</p>
            : <p className="hint">还没写怎么回收，容易变成填不上的坑。</p>}
          {item.planted_in_chapter !== null
            && <p className="chapter-meta">埋于第 {item.planted_in_chapter} 章</p>}
        </li>)}
      </ul>}
    </>}
  </PanelShell>;
}

/** 叙事线状态（规格 12.3 停滞告警）。 */
export function NarrativeLinePanel({ projectId }: { projectId: string }) {
  const { data, loading, error, reload } = usePanelData(
    () => (projectId ? fetchNarrativeLineStatus(projectId) : null),
    [projectId],
    '读取叙事线状态失败。',
  );

  const stalledIds = new Set((data?.health.alerts ?? []).map(alert => alert.line_asset_id));

  return <PanelShell
    title="叙事线状态"
    loading={loading}
    error={error}
    onRetry={() => void reload()}
    blockedHint={projectId ? null : NO_PROJECT}
    badge={data && data.health.alerts.length > 0
      ? <span className="status-chip status-error">{data.health.alerts.length} 停滞</span>
      : null}
  >
    {data && <>
      <p className="hint">{data.health.message}</p>

      {/* 停滞的单独列在最前并带建议动作：这是需要用户处理的。 */}
      {data.health.alerts.map(alert => <div className="stall-alert" key={alert.line_asset_id}>
        <p className="asset-name">{alert.title}</p>
        <p className="asset-summary">{alert.message}</p>
        <p className="hint">{alert.suggested_action}</p>
      </div>)}

      {data.lines.length === 0
        ? <p className="hint">本项目还没有进行中的叙事线。</p>
        : <ul className="asset-items">
            {data.lines
              .filter(line => !stalledIds.has(line.asset_id))
              .map(line => <li key={line.asset_id}>
                <div className="outline-row">
                  <span className="asset-name">{line.name}</span>
                  <span className="chapter-meta">推进中</span>
                </div>
                {line.summary && <p className="asset-summary">{line.summary}</p>}
              </li>)}
          </ul>}
    </>}
  </PanelShell>;
}

/** 上下文来源清单（规格 11.2 十类来源、11.3 可溯源）。 */
export function ContextSourcePanel({ chapterId }: { chapterId: string }) {
  const { data, loading, error, reload } = usePanelData(
    () => (chapterId ? fetchLatestContextSources(chapterId) : null),
    [chapterId],
    '读取上下文来源失败。',
  );

  return <PanelShell
    title="上下文来源"
    loading={loading}
    error={error}
    onRetry={() => void reload()}
    blockedHint={chapterId ? null : NO_CHAPTER}
  >
    {/* data 为 null 且没报错，说明这一章还没组装过上下文——
        与「组装过但十类都是 0」是两件事。 */}
    {data === null
      ? <p className="hint">这一章还没有组装过上下文，因此没有来源可显示。</p>
      : <>
          <p className="hint">
            最近一次组装于 {data.packet.built_at}，
            共 {data.packet.total_tokens} token
            {data.packet.budget_limit !== null && `，预算上限 ${data.packet.budget_limit}`}。
          </p>
          {data.packet.truncated_count > 0 && <p className="op-error" role="alert">
            有 {data.packet.truncated_count} 处来源因预算被截断。
          </p>}
          <ul className="source-list">
            {/* 十类全列，含 0 的——用户要能看出「语义检索这次没启用」。 */}
            {[...data.breakdown].sort((a, b) => a.order - b.order).map(entry => <li
              key={entry.source_type}
              className={entry.section_count === 0 ? 'is-absent' : ''}
            >
              <span className="source-label">{entry.label}</span>
              <span className="source-count">
                {entry.section_count === 0 ? '未注入' : `${entry.section_count} 段`}
              </span>
              <span className="source-tokens">{entry.token_count} token</span>
              {entry.truncated_count > 0
                && <span className="round-tag">截断 {entry.truncated_count}</span>}
            </li>)}
          </ul>
        </>}
  </PanelShell>;
}

/** 故事健康报告：确定性计数，不是模型诊断。 */
export function HealthPanel({ projectId }: { projectId: string }) {
  const { data, loading, error, reload } = usePanelData(
    () => (projectId ? fetchStoryHealth(projectId) : null),
    [projectId],
    '读取故事健康报告失败。',
  );

  return <PanelShell
    title="故事健康"
    loading={loading}
    error={error}
    onRetry={() => void reload()}
    blockedHint={projectId ? null : NO_PROJECT}
    badge={data && data.attention_items.length > 0
      ? <span className="status-chip status-connecting">
          {data.attention_items.length} 项待处理
        </span>
      : null}
  >
    {data && <>
      <p className="hint">{data.message}</p>

      {/* 这句必须显示：确定性计数被当成模型评估会让用户过度信任它。 */}
      <p className="hint">以下是按库内数据统计的计数，不是模型给出的评价。</p>

      {data.attention_items.length > 0 && <ul className="attention-list">
        {data.attention_items.map(item => <li key={item}>{item}</li>)}
      </ul>}

      <dl className="health-grid">
        <div><dt>已提交章节</dt><dd>{data.committed_chapters} / {data.total_chapters}</dd></div>
        <div><dt>已提交字数</dt><dd>{data.committed_words.toLocaleString('zh-CN')}</dd></div>
        <div><dt>待处理冲突</dt><dd>{data.open_conflicts}</dd></div>
        <div><dt>有效事实</dt><dd>{data.active_assertions}</dd></div>
        <div><dt>待确认提案</dt><dd>{data.pending_proposals}</dd></div>
        <div><dt>停滞叙事线</dt><dd>{data.stalled_line_count}</dd></div>
      </dl>

      {data.recent_metrics.length > 0 && <>
        <p className="rail-title">最近章节指标</p>
        <ul className="metric-list">
          {data.recent_metrics.map(metric => <li key={metric.chapter_number}>
            <span className="asset-name">第 {metric.chapter_number} 章 {metric.title}</span>
            <span className="chapter-meta">
              {metric.word_count} 字
              {metric.scene_count !== null && ` · ${metric.scene_count} 场景`}
              {metric.has_hook !== null && (metric.has_hook ? ' · 有钩子' : ' · 无钩子')}
            </span>
          </li>)}
        </ul>
      </>}
    </>}
  </PanelShell>;
}

/** 一条命名问题的标题：重名只有一个写法，其余两类是「这个写法 → 应统一到」。 */
function namingIssueHeadline(issue: NamingIssue): string {
  if (issue.kind === 'duplicate_primary_name') return `「${issue.original}」`;
  if (issue.kind === 'ambiguous_alias') return `别名「${issue.original}」`;
  return `「${issue.original}」→「${issue.normalized}」`;
}

/**
 * 设定库命名一致性：重名、同人异名、别名冲突。
 *
 * 只查设定库的登记，不读正文、不调模型——规格 7.3 的命名归一化 Agent
 * 没有实现，面板上必须把这个范围写出来，否则「未发现冲突」会被读成
 * 「正文里的名字也都对」。
 *
 * 三种结果要分开说：库里没有可比对的名字 ≠ 比对过没问题。前者由后端的
 * `checked_asset_count === 0` 表达，这里不自己推断。
 */
export function NamingPanel({ projectId, onOpenAsset }: {
  projectId: string;
  onOpenAsset?: ((asset: NamingAssetRef) => void) | undefined;
}) {
  const { data, loading, error, reload } = usePanelData(
    () => (projectId ? fetchNamingConsistency(projectId) : null),
    [projectId],
    '读取命名一致性检查结果失败。',
  );

  const counted = (data?.checked_by_type ?? []).filter(item => item.count > 0);

  return <PanelShell
    title="命名一致性"
    loading={loading}
    error={error}
    onRetry={() => void reload()}
    blockedHint={projectId ? null : NO_PROJECT}
    badge={data && data.issues.length > 0
      ? <span className="status-chip status-error">{data.issues.length} 处冲突</span>
      : null}
  >
    {data && <>
      <p className="hint">{data.message}</p>
      {counted.length > 0 && <p className="chapter-meta">
        参与检查：{counted.map(item => `${item.asset_type_label} ${item.count}`).join(' · ')}
      </p>}

      {data.issues.length > 0 && <ul className="asset-items">
        {data.issues.map(issue => <li key={`${issue.kind}:${issue.original}:${issue.normalized}:${issue.assets[0]?.asset_type ?? ''}`}>
          <div className="outline-row">
            <span className="asset-name">{namingIssueHeadline(issue)}</span>
            <span className="status-chip status-error">{issue.kind_label}</span>
          </div>
          <p className="asset-summary">{issue.reason}</p>
          <p className="hint">建议：{issue.suggestion}</p>
          <div className="actions">
            {issue.assets.map(asset => {
              const openable = onOpenAsset !== undefined
                && bibleSectionForAssetType(asset.asset_type) !== undefined;
              const label = `${asset.asset_type_label}「${asset.name}」`;
              return openable
                ? <button key={asset.asset_id} type="button" className="btn small"
                    title="在设定库中打开这条设定"
                    onClick={() => onOpenAsset(asset)}>
                    {label}
                  </button>
                /* 物品、术语没有独立分类页，给不出能落地的跳转，只列名字。 */
                : <span key={asset.asset_id} className="chapter-meta">{label}</span>;
            })}
          </div>
        </li>)}
      </ul>}

      {data.skipped_candidate_count > 0 && data.checked_asset_count > 0 && <p className="hint">
        另有 {data.skipped_candidate_count} 条待确认的设定没有参与检查。
      </p>}
      <p className="hint">{data.scope_note}</p>
    </>}
  </PanelShell>;
}
