/**
 * 审校类面板：Findings、三视角审校、AI 味整改。
 *
 * ## 三个面板都要区分「没问题」与「没跑过」
 *
 * 空列表在这三处都可能意味着两件相反的事。后端为此给了
 * `has_any_run` / `has_run` / `slot_bound` 与一句中文 `message`，
 * 前端直接显示那句话，不要自己拼「暂无数据」——那句话把原因丢掉了，
 * 而原因决定用户下一步该做什么：是可以提交了，还是还差一步没做。
 */

import { useEffect, useMemo, useState } from 'react';
import { FindingItem, PanelShell, type FindingActions } from '@/features/inspector/FindingItem';
import { FINDING_SEVERITY_ORDER } from '@/features/inspector/findingLabels';
import { ReviewScopeFilters } from '@/features/inspector/ReviewScopeFilters';
import { DEFAULT_REVIEW_SCOPE, findingMatchesScope, type ReviewScopeProps } from '@/features/inspector/reviewScope';
import { usePanelData } from '@/hooks/usePanelData';
import {
  fetchAiStyleFindings,
  fetchChapterFindings,
  fetchThreePerspectiveReview,
} from '@/services/inspectorClient';

const NO_CHAPTER = '请先在左栏或顶栏选择章节。';

/** Findings 列表：这一章全部待处理意见，跨轮次汇总。 */
export function FindingsPanel({ chapterId, refreshKey = 0, onSummary, scope: sharedScope, onScopeChange, ...actions }: {
  chapterId: string;
  refreshKey?: number;
  onSummary?: ((summary: { total: number; blockers: number; checked: boolean }) => void) | undefined;
} & FindingActions & ReviewScopeProps) {
  const [localScope, setLocalScope] = useState(DEFAULT_REVIEW_SCOPE);
  const scope = sharedScope ?? localScope;
  const setScope = onScopeChange ?? setLocalScope;
  const current = usePanelData(
    () => (chapterId ? fetchChapterFindings(chapterId) : null),
    [chapterId, refreshKey],
    '读取审校意见失败。',
  );
  const history = usePanelData(
    () => (chapterId && scope.history ? fetchChapterFindings(chapterId, { includeResolved: true }) : null),
    [chapterId, refreshKey, scope.history],
    '读取历史审校意见失败。',
  );
  const { data, loading, error, reload } = scope.history ? history : current;
  const visible = useMemo(() => (data?.items ?? [])
    .filter(item => findingMatchesScope(item, scope))
    .sort((a, b) => FINDING_SEVERITY_ORDER.indexOf(a.severity) - FINDING_SEVERITY_ORDER.indexOf(b.severity)
      || b.revision_round - a.revision_round || b.created_at.localeCompare(a.created_at)), [data, scope]);
  const blockers = visible.filter(item => item.severity === 'blocker').length;
  useEffect(() => { setLocalScope(DEFAULT_REVIEW_SCOPE); }, [chapterId]);
  useEffect(() => {
    if (current.data) onSummary?.({
      total: current.data.items.length, blockers: current.data.by_severity.blocker ?? 0,
      checked: current.data.has_any_run,
    });
  }, [current.data, onSummary]);

  return <PanelShell
    title={scope.history ? '审校历史' : '待处理意见'}
    loading={loading}
    error={error}
    onRetry={() => void reload()}
    blockedHint={chapterId ? null : NO_CHAPTER}
    controls={chapterId ? <ReviewScopeFilters scope={scope} onChange={setScope} data={data} /> : null}
    badge={scope.history ? <span className="round-tag">只读</span> : blockers > 0
      ? <span className="status-chip status-error">{blockers} 阻塞</span>
      : data && data.items.length > 0
        ? <span className="status-chip status-connecting">{data.items.length}</span>
        : null}
  >
    {data && <>
      <p className="hint">{data.message}</p>
      {data.items.length > 0 && <p className="hint">显示 {visible.length} / {data.items.length} 条 · 阻塞优先</p>}
      {data.items.length > 0 && <ul className="finding-group">
        {visible.map(item => <FindingItem key={item.finding_id} finding={item} {...actions} readOnly={scope.history} />)}
      </ul>}
      {data.items.length > 0 && visible.length === 0 && <p className="hint">没有符合筛选条件的意见。</p>}
    </>}
  </PanelShell>;
}

/** 三视角审校（规格 8.1 第 10-12 步）。三个视角恒定显示。 */
export function ReviewPanel({ chapterId, ...actions }: { chapterId: string } & FindingActions) {
  const { data, loading, error, reload } = usePanelData(
    () => (chapterId ? fetchThreePerspectiveReview(chapterId) : null),
    [chapterId],
    '读取三视角审校失败。',
  );

  return <PanelShell
    title="三视角审校"
    loading={loading}
    error={error}
    onRetry={() => void reload()}
    blockedHint={chapterId ? null : NO_CHAPTER}
  >
    {data && <>
      <p className="hint">{data.message}</p>
      {data.perspectives.map(perspective => <div
        className="review-perspective"
        key={perspective.agent_id}
      >
        <p className="review-perspective-head">
          <span className="review-perspective-label">{perspective.label}</span>
          {/* 「没跑过」和「跑过没意见」必须显示成不同的话。 */}
          {!perspective.has_run
            ? <span className="round-tag">未运行</span>
            : perspective.items.length === 0
              ? <span className="status-chip status-ready">通过</span>
              : <span className="status-chip status-connecting">
                  {perspective.items.length} 条
                </span>}
        </p>
        {perspective.items.length > 0 && <ul className="finding-group">
          {perspective.items.map(item => <FindingItem key={item.finding_id} finding={item} {...actions} />)}
        </ul>}
      </div>)}
    </>}
  </PanelShell>;
}

/** AI 味整改项。槽位未绑定时必须显示为降级，而不是「没问题」。 */
export function AiStylePanel({ chapterId, ...actions }: { chapterId: string } & FindingActions) {
  const { data, loading, error, reload } = usePanelData(
    () => (chapterId ? fetchAiStyleFindings(chapterId) : null),
    [chapterId],
    '读取 AI 味整改项失败。',
  );

  return <PanelShell
    title="AI 味整改"
    loading={loading}
    error={error}
    onRetry={() => void reload()}
    blockedHint={chapterId ? null : NO_CHAPTER}
    badge={data && !data.slot_bound
      ? <span className="round-tag">降级运行</span>
      : data && data.items.length > 0
        ? <span className="status-chip status-connecting">{data.items.length}</span>
        : null}
  >
    {data && <>
      <p className="hint">{data.message}</p>
      {data.items.length > 0 && <ul className="finding-group">
        {data.items.map(item => <FindingItem key={item.finding_id} finding={item} {...actions} />)}
      </ul>}
    </>}
  </PanelShell>;
}
