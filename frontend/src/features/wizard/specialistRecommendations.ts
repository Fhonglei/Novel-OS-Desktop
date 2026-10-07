import type { ChapterBlueprint } from '@/types/blueprint';
import type { SpecialistCheck } from '@/services/wizardClient';

export interface SpecialistRecommendation { check: SpecialistCheck; reasons: string[] }

/** 只给作者可核对的线索，不把关键词命中当成实际风险或自动勾选的依据。 */
export function recommendSpecialists(goal: string, blueprint: ChapterBlueprint | null): SpecialistRecommendation[] {
  const text = [goal, blueprint?.chapter_goal, ...(blueprint?.key_beats ?? []),
    ...((blueprint?.scene_list ?? []).map(scene => JSON.stringify(scene)))].join('\n');
  const continuity: string[] = [];
  const redline: string[] = [];
  const character = text.match(/多人物|多人视角|群像|人物关系|认知边界|人物动机|身份互换/);
  if (character) continuity.push(`目标或蓝图出现“${character[0]}”，可复核人物关系、动机与各自已知信息。`);
  if ((blueprint?.scene_list.length ?? 0) >= 4) continuity.push(`蓝图包含 ${blueprint!.scene_list.length} 个场景，可复核场景衔接。`);
  const time = text.match(/多年后|数年后|几年后|次日|翌日|回忆|时间跳转|倒叙|穿越/);
  if (time) continuity.push(`目标或蓝图出现“${time[0]}”，可复核时间线与人物知识范围。`);
  const fact = text.match(/伏笔|前章|上一章|跨章|身世|身份揭露|新增设定|规则|能力限制/);
  if (fact) continuity.push(`目标或蓝图出现“${fact[0]}”，可复核跨章事实与设定约束。`);
  const boundary = text.match(/战斗|战争|酷刑|虐待|自杀|性暴力|未成年人|屠杀/);
  if (boundary) redline.push(`目标或蓝图出现“${boundary[0]}”，可按作品创作红线复核描写尺度。`);
  return [ ...(continuity.length ? [{ check: 'continuity' as const, reasons: continuity }] : []),
    ...(redline.length ? [{ check: 'redline' as const, reasons: redline }] : []) ];
}
