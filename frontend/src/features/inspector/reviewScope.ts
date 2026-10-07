import type { FindingQuery } from '@/services/inspectorClient';
import type { Finding, FindingReviewRound } from '@/types/inspector';

export interface ReviewScope {
  history: boolean;
  source: string;
  round: string;
  version: string;
}

export interface ReviewScopeProps {
  scope?: ReviewScope;
  onScopeChange?: (scope: ReviewScope) => void;
}

export const DEFAULT_REVIEW_SCOPE: ReviewScope = { history: false, source: '', round: '', version: '' };
export const UNRECORDED_VERSION = 'unrecorded';

type VersionSource = Pick<Finding, 'source_candidate_id' | 'source_draft_hash'>;

export function reviewVersionKey(source: VersionSource): string {
  return source.source_draft_hash
    ? JSON.stringify([source.source_candidate_id ?? '', source.source_draft_hash])
    : UNRECORDED_VERSION;
}

export function reviewVersionLabel(source: VersionSource): string {
  if (!source.source_draft_hash) return '版本来源未记录';
  const id = source.source_candidate_id;
  const candidate = id ? `候选 ${id.length > 16 ? `…${id.slice(-8)}` : id}` : '正文稿';
  return `${candidate} · 稿 ${source.source_draft_hash.slice(0, 8)}`;
}

export function reviewScopeQuery(scope: ReviewScope): FindingQuery {
  const query: FindingQuery = {};
  if (scope.history) query.includeResolved = true;
  if (scope.source) query.sourceAgent = scope.source;
  if (scope.round !== '') query.revisionRound = Number(scope.round);
  if (scope.version === UNRECORDED_VERSION) query.unrecordedVersion = true;
  else if (scope.version) {
    const [candidateId, draftHash] = JSON.parse(scope.version) as [string, string];
    query.sourceCandidateId = candidateId;
    query.sourceDraftHash = draftHash;
  }
  return query;
}

export function findingMatchesScope(finding: Finding, scope: ReviewScope): boolean {
  return (scope.history || (!finding.resolved && !finding.superseded_at))
    && (!scope.source || finding.source_agent === scope.source)
    && (scope.round === '' || finding.revision_round === Number(scope.round))
    && (!scope.version || reviewVersionKey(finding) === scope.version);
}

/**
 * 这里刻意没有 `naming_normalizer`：规格 7.3 的命名归一化 Agent 没有实现，
 * 永远不会有来源是它的意见，预留标签只会让人以为有模型在查命名。
 * 设定库内的命名冲突是确定性检查，在「命名一致性」面板里，不产出意见。
 */
export function reviewSourceLabel(source: string, checkedSources: readonly string[] = []): string {
  if (source === 'reviewer_editor' && checkedSources.includes('comprehensive_review')) return '综合审稿';
  if (source === 'continuity_checker' && checkedSources.includes('fact_validation')) {
    return checkedSources.includes('continuity_checker') ? '连续性 / 事实规则检查' : '事实规则检查';
  }
  return ({ reviewer_reader: '读者视角', reviewer_professional: '专业视角', reviewer_editor: '编辑视角',
    continuity_checker: '连续性检查', redline_checker: '红线检查', ai_style_detector: 'AI 味检测',
    comprehensive_review: '综合审稿', fact_validation: '事实规则检查',
    reviser: '修订', character_keeper: '角色检查',
    pacing_controller: '节奏检查', foreshadow_tracker: '伏笔检查' } as Record<string, string>)[source] ?? source;
}

/** 只采用这条意见所属审校轮的职责标记，不能把新稿的综合身份套给旧意见。 */
export function findingSourceLabel(finding: Finding, rounds: readonly FindingReviewRound[] = []): string {
  const round = finding.review_id ? rounds.find(item => item.review_id === finding.review_id) : undefined;
  return reviewSourceLabel(finding.source_agent, round?.checked_sources);
}
