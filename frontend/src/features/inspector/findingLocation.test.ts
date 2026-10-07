import { describe, expect, it } from 'vitest';
import { locateFinding } from '@/features/inspector/findingLocation';
import type { Finding } from '@/types/inspector';

const finding: Finding = {
  finding_id: 'f1', job_id: 'j1', chapter_id: 'c1', source_agent: 'reviewer_editor',
  category: 'logic', severity: 'major', finding_kind: 'defect', span_start: 3, span_end: 5,
  description: '核对物品归属', evidence: null, suggestion: null, auto_fixable: false,
  resolved: false, revision_round: 1, created_at: '2026-09-10T00:00:00Z',
};

describe('审阅原文定位', () => {
  it('依据来源稿校验位置，正确转换含表情文字的字符偏移', () => {
    expect(locateFinding('夜🌙藏铜印', finding, '夜🌙藏铜印')).toEqual({ from: 4, to: 6, moved: false });
  });
  it('同一转换规则覆盖扩展汉字及改稿后的唯一定位', () => {
    const source = '甲😀𠮷乙丙丁';
    const target = { ...finding, span_start: 2, span_end: 4 };
    expect(locateFinding(source, target, source)).toEqual({ from: 3, to: 6, moved: false });
    expect(locateFinding(`序：${source}`, target, source)).toEqual({ from: 5, to: 8, moved: true });
    expect(locateFinding(source, { ...target, span_end: 99 }, source)).toBeNull();
  });
  it('改稿后用唯一片段重定位，不套用旧偏移', () => {
    expect(locateFinding('清晨，夜色藏铜印', finding, '夜色藏铜印')).toEqual({ from: 6, to: 8, moved: true });
  });
  it('原文消失或出现多处时拒绝猜测定位', () => {
    expect(locateFinding('改成了银针', finding, '夜色藏铜印')).toBeNull();
    expect(locateFinding('铜印和铜印', finding, '夜色藏铜印')).toBeNull();
  });
  it('旧任务没有来源稿时，只接受唯一匹配的依据原文', () => {
    expect(locateFinding('夜色藏铜印', { ...finding, evidence: '铜印' }, null))
      .toEqual({ from: 3, to: 5, moved: true });
    expect(locateFinding('夜色藏铜印', finding, null)).toBeNull();
  });
});
import { locatePassage } from './findingLocation';

it('伏笔原文只定位唯一片段，不接受失配或重复内容', () => {
  expect(locatePassage('开篇😀铜印裂纹。结尾', '铜印裂纹。')).toEqual({ from: 4, to: 9 });
  expect(locatePassage('铜印裂纹。重复：铜印裂纹。', '铜印裂纹。')).toBeNull();
  expect(locatePassage('已经改写的正文', '铜印裂纹。')).toBeNull();
});
