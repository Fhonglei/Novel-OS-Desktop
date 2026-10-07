import { describe, expect, it } from 'vitest';
import { recommendSpecialists } from './specialistRecommendations';

describe('作者选择的专项推荐', () => {
  it('普通章节不制造风险建议', () => {
    expect(recommendSpecialists('主角和朋友在街边吃饭', null)).toEqual([]);
  });
  it('根据明确的人物复杂度线索解释推荐，不推测人物数量', () => {
    const result = recommendSpecialists('群像章节，交代人物关系', null);
    expect(result).toHaveLength(1);
    expect(result[0]?.check).toBe('continuity');
    expect(result[0]?.reasons.join('')).toContain('群像');
    expect(result[0]?.reasons.join('')).toContain('各自已知信息');
  });
  it('给出具体文本依据，但不修改蓝图', () => {
    const blueprint = { chapter_goal: '次日战斗', key_beats: ['回收伏笔'], scene_list: [{ place: '城门' }], reader_pull: {} };
    const before = JSON.stringify(blueprint);
    const recommendations = recommendSpecialists('', blueprint);
    expect(recommendations.map(item => item.check)).toEqual(['continuity', 'redline']);
    expect(recommendations[0]?.reasons.join('')).toContain('次日');
    expect(recommendations[1]?.reasons.join('')).toContain('战斗');
    expect(JSON.stringify(blueprint)).toBe(before);
  });
});
