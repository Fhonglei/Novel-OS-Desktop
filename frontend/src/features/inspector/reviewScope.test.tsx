/** 综合审稿只是同一模型绑定的新用途，旧意见身份必须按所属审校轮判断。 */

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { ReviewScopeFilters } from '@/features/inspector/ReviewScopeFilters';
import { DEFAULT_REVIEW_SCOPE, findingSourceLabel, reviewSourceLabel } from '@/features/inspector/reviewScope';
import type { Finding, FindingReviewRound, FindingsByChapter } from '@/types/inspector';

function round(id: string, checkedSources: string[]): FindingReviewRound {
  return {
    review_id: id, job_id: 'job', completed_at: '2026-10-06', review_batch_id: id,
    source_candidate_id: id, source_draft_hash: 'a'.repeat(64), revision_round: 0,
    checked_sources: checkedSources, superseded_at: null,
  };
}

const finding: Finding = {
  finding_id: 'finding', job_id: 'job', chapter_id: 'chapter', source_agent: 'reviewer_editor',
  category: 'logic', severity: 'major', finding_kind: 'defect', span_start: null, span_end: null,
  description: '需要补充人物行动依据', evidence: null, suggestion: null, auto_fixable: false,
  resolved: false, revision_round: 0, created_at: '2026-10-06',
};

describe('综合审稿来源', () => {
  it('只把带标记审校轮中的编辑意见标为综合审稿', () => {
    const rounds = [round('old', ['reviewer_editor']), round('new', ['reviewer_editor', 'comprehensive_review'])];
    expect(findingSourceLabel({ ...finding, review_id: 'new' }, rounds)).toBe('综合审稿');
    expect(findingSourceLabel({ ...finding, review_id: 'old' }, rounds)).toBe('编辑视角');
    expect(findingSourceLabel(finding, rounds)).toBe('编辑视角');
    expect(findingSourceLabel({ ...finding, review_id: 'missing' }, rounds)).toBe('编辑视角');
  });

  it('确定性事实规则与真正运行的专项来源分别标明', () => {
    expect(reviewSourceLabel('continuity_checker', ['fact_validation'])).toBe('事实规则检查');
    expect(reviewSourceLabel('continuity_checker', ['fact_validation', 'continuity_checker']))
      .toBe('连续性 / 事实规则检查');
    expect(reviewSourceLabel('continuity_checker')).toBe('连续性检查');
  });

  it('综合审稿选项仍按真实Agent筛选，不生成无意见的伪来源', () => {
    const data: FindingsByChapter = {
      chapter_id: 'chapter', items: [{ ...finding, review_id: 'new' }],
      by_severity: { major: 1 }, by_category: { logic: 1 }, has_any_run: true, message: '已审稿',
      review_rounds: [round('new', ['reviewer_editor', 'comprehensive_review', 'fact_validation'])],
    };
    const onChange = vi.fn();
    render(<ReviewScopeFilters scope={DEFAULT_REVIEW_SCOPE} onChange={onChange} data={data} />);
    const source = screen.getByLabelText('筛选审阅来源');
    expect(screen.getByRole('option', { name: '综合审稿' }).getAttribute('value')).toBe('reviewer_editor');
    expect(screen.getByRole('option', { name: '事实规则检查' }).getAttribute('value')).toBe('continuity_checker');
    expect(source.querySelector('option[value="comprehensive_review"]')).toBeNull();
    fireEvent.change(source, { target: { value: 'reviewer_editor' } });
    expect(onChange).toHaveBeenCalledWith({ ...DEFAULT_REVIEW_SCOPE, source: 'reviewer_editor' });
  });
});
