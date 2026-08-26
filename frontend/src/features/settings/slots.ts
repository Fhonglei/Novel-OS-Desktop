/**
 * 九个能力槽位的中文标签与顺序（规格 3.1）。
 *
 * 数量是九个，不是别的数。新增槽位必须同步改规格 3.1 表格、
 * `001_initial_schema.sql` 的 CHECK 约束、`003_seed_agents.sql` 的种子行，
 * 以及这里。
 */

import type { CapabilitySlot } from '@/types/models';

export const SLOT_LABELS: Record<CapabilitySlot, string> = {
  conversation_reasoning: '对话与剧情讨论',
  setting_structuring: '设定整理',
  creative_longform: '正文生成与精修',
  planning_reasoning: '规划推理',
  review_reasoning: '审校推理',
  extraction_structured: '结构化提取',
  continuity_check: '连续性检查',
  ai_style_detection: 'AI 味检测',
  embedding: '向量检索',
};

export const SLOT_ORDER: CapabilitySlot[] = [
  'conversation_reasoning', 'setting_structuring', 'creative_longform',
  'planning_reasoning', 'review_reasoning', 'extraction_structured',
  'continuity_check', 'ai_style_detection', 'embedding',
];

/**
 * 可选槽位。未绑定时降级运行并在 UI 明示，不静默跳过（规格 3.1、3.2）。
 */
export const OPTIONAL_SLOTS: CapabilitySlot[] = ['ai_style_detection', 'embedding'];

export function isOptionalSlot(slot: CapabilitySlot): boolean {
  return OPTIONAL_SLOTS.includes(slot);
}

/** 槽位留空时的降级说明。只有可选槽位有。 */
export const SLOT_DEGRADE_NOTE: Partial<Record<CapabilitySlot, string>> = {
  ai_style_detection: '留空时降级为规则层加统计层，模型层不启用。检测结果会标注为未启用模型层。',
  embedding: '留空时标签检索仍可用，语义检索不可用。向量库是可重建的索引，不是事实源。',
};
