/**
 * 九种运行状态（ai-console §3）。
 *
 * product-ui 的八个交互状态描述的是**控件**；一个运行是另一种东西，
 * 需要自己的一套。九种必须肉眼可分，且在队列、运行流、历史里用同一套语言。
 *
 * ## partial 是没人做而人人需要的那个
 *
 * 处理了 2400 条里的 2481 条不叫成功。把它画成绿色，就是数据管线
 * 悄悄丢掉 81 条却六周没人发现的原因。所以它有自己的颜色槽与自己的动词。
 *
 * ## 等待审批必须无法忽略
 *
 * 整条流水线卡在用户身上。它是唯一用主色实心卡片的状态。
 */

export type RunState =
  | 'queued'
  | 'thinking'
  | 'tool'
  | 'streaming'
  | 'awaiting-input'
  | 'succeeded'
  | 'failed'
  | 'stopped'
  | 'partial'
  | 'retrying';

export interface RunStateStyle {
  label: string;
  /** 圆点的样式类。 */
  dotClass: string;
  /** 形状符号。颜色之外的第二重编码，灰度与色盲下仍可区分。 */
  glyph: string;
  /** 这个状态下该提供什么动作。文案要具体，不能是「重试」了事。 */
  action: string | null;
}

export const RUN_STATES: Record<RunState, RunStateStyle> = {
  queued: { label: '排队中', dotClass: '', glyph: '○', action: '从队列移除' },
  thinking: { label: '思考中', dotClass: 'is-needs', glyph: '◐', action: '停止' },
  tool: { label: '调用工具', dotClass: 'is-needs', glyph: '◈', action: '停止' },
  streaming: { label: '正在输出', dotClass: 'is-needs', glyph: '▸', action: '停止' },
  'awaiting-input': { label: '等待审批', dotClass: 'is-needs', glyph: '◆', action: '去处理' },
  succeeded: { label: '成功', dotClass: '', glyph: '✓', action: '重跑' },
  // 失败默认展开，原文照登。要用户点一下才看得见的失败，是你在藏它。
  failed: { label: '失败', dotClass: 'is-failed', glyph: '✕', action: '从这一步重试' },
  stopped: { label: '已取消', dotClass: '', glyph: '□', action: '继续' },
  partial: { label: '部分完成', dotClass: 'is-warn', glyph: '◑', action: '查看跳过的部分' },
  retrying: { label: '重试中', dotClass: 'is-warn', glyph: '↻', action: '停止' },
};

/** 这些状态下运行仍在进行，发送按钮要变成停止。 */
export const ACTIVE_RUN_STATES: RunState[] = ['thinking', 'tool', 'streaming', 'retrying'];

export function isRunActive(state: RunState | null): boolean {
  return state !== null && ACTIVE_RUN_STATES.includes(state);
}
