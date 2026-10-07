import { useMemo } from 'react';

import {
  DEFAULT_REVIEW_SCOPE, findingMatchesScope, findingSourceLabel, reviewSourceLabel, reviewVersionKey, reviewVersionLabel, type ReviewScope,
} from '@/features/inspector/reviewScope';
import type { FindingsByChapter } from '@/types/inspector';

export function ReviewScopeFilters({ scope, onChange, data }: {
  scope: ReviewScope;
  onChange: (scope: ReviewScope) => void;
  data: FindingsByChapter | null;
}) {
  const options = useMemo(() => {
    const rounds = data?.review_rounds ?? [];
    const items = data?.items ?? [];
    const versions = new Map<string, string>();
    for (const item of [...rounds, ...items]) versions.set(reviewVersionKey(item), reviewVersionLabel(item));
    const relevantRounds = rounds.filter(item => (scope.round === '' || item.revision_round === Number(scope.round))
      && (!scope.version || reviewVersionKey(item) === scope.version));
    const labels = new Map<string, Set<string>>();
    const addLabel = (source: string, label: string) => {
      if (!labels.has(source)) labels.set(source, new Set());
      labels.get(source)!.add(label);
    };
    for (const item of relevantRounds) {
      for (const source of item.checked_sources) {
        const owner = source === 'comprehensive_review' ? 'reviewer_editor'
          : source === 'fact_validation' ? 'continuity_checker' : source;
        addLabel(owner, reviewSourceLabel(owner, item.checked_sources));
      }
    }
    for (const item of items.filter(value => findingMatchesScope(value, { ...scope, source: '' }))) {
      addLabel(item.source_agent, findingSourceLabel(item, rounds));
    }
    const sources = [...new Set([...rounds.flatMap(item => item.checked_sources), ...items.map(item => item.source_agent)]
      .map(source => source === 'comprehensive_review' ? 'reviewer_editor'
        : source === 'fact_validation' ? 'continuity_checker' : source))];
    return {
      sources,
      labels,
      rounds: [...new Set([...rounds.map(item => item.revision_round), ...items.map(item => item.revision_round)])]
        .filter((value): value is number => value !== null).sort((a, b) => b - a),
      versions,
    };
  }, [data, scope]);
  const narrowed = Boolean(scope.source || scope.round || scope.version);

  return <div className="review-scope">
    <div className="review-scope-mode">
      <span className="hint">{scope.history ? '含历史 · 只读回看' : '当前待处理意见'}</span>
      <button type="button" className="btn small" aria-pressed={scope.history}
        onClick={() => onChange({ ...DEFAULT_REVIEW_SCOPE, history: !scope.history })}>
        {scope.history ? '返回当前待办' : '查看历史意见'}
      </button>
    </div>
    <div className="finding-filters">
      <label>来源<select aria-label="筛选审阅来源" value={scope.source}
        onChange={event => onChange({ ...scope, source: event.target.value })}>
        <option value="">全部角色</option>
        {options.sources.map(value => <option key={value} value={value}>
          {options.labels.has(value) ? [...options.labels.get(value)!].join(' / ') : reviewSourceLabel(value)}
        </option>)}
      </select></label>
      <label>轮次<select aria-label="筛选审阅轮次" value={scope.round}
        onChange={event => onChange({ ...scope, round: event.target.value })}>
        <option value="">全部轮次</option>
        {options.rounds.map(value => <option key={value} value={value}>第 {value} 轮</option>)}
      </select></label>
      <label className="finding-version-filter">候选与稿件版本<select aria-label="筛选候选版本" value={scope.version}
        onChange={event => onChange({ ...scope, version: event.target.value })}>
        <option value="">全部已记录版本</option>
        {[...options.versions].map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></label>
      {narrowed && <button type="button" className="btn small finding-clear-filter"
        onClick={() => onChange({ ...DEFAULT_REVIEW_SCOPE, history: scope.history })}>清除筛选</button>}
    </div>
    {scope.history && <p className="hint">历史意见只供回看，不计入当前待办；定位时会重新核对原文。</p>}
  </div>;
}
