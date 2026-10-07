/** 展示当前职责，不改变后端 Agent 的实现状态、历史分组与模型绑定。 */
export const ROLE_GROUP_LABELS: Record<string, string> = {
  plot: '剧情规划', prose: '正文写手', review: '综合审稿', revision: '定向修订',
  memory: '设定与记忆整理', conversation: '独立对话助手', specialist: '按需专项检查',
  legacy: '已有辅助与旧流程',
};
export const ROLE_GROUP_ORDER = Object.keys(ROLE_GROUP_LABELS);
export function roleName(agent: { agent_id: string; agent_name: string }): string {
  return ({ plot_planner: '剧情规划', prose_writer: '正文写手', reviewer_editor: '综合审稿',
    reviser: '定向修订', memory_extractor: '记忆提取', setting_structurer: '设定整理',
    summarizer: '摘要整理' } as Record<string, string>)[agent.agent_id] ?? agent.agent_name;
}
const ROLE_BY_AGENT: Record<string, string> = {
  plot_planner: 'plot', prose_writer: 'prose', reviewer_editor: 'review', reviser: 'revision',
  memory_extractor: 'memory', summarizer: 'memory', setting_structurer: 'memory',
  conversation_responder: 'conversation', intent_dispatcher: 'conversation',
  continuity_checker: 'specialist', redline_checker: 'specialist', ai_style_detector: 'specialist',
  reviewer_reader: 'legacy', reviewer_professional: 'legacy',
  outline_director: 'legacy', character_keeper: 'legacy', worldbuilding_keeper: 'legacy',
  pacing_controller: 'legacy', foreshadow_tracker: 'legacy', narrative_line_keeper: 'legacy',
};
export function roleGroup(agent: { agent_id: string; agent_group: string }): string {
  return ROLE_BY_AGENT[agent.agent_id] ?? (['planning', 'writing', 'review', 'memory'].includes(agent.agent_group)
    ? 'legacy' : agent.agent_group);
}
export function isWritingCore(agentId: string): boolean {
  return ['plot_planner', 'prose_writer', 'reviewer_editor', 'reviser'].includes(agentId);
}
export function roleNote(agentId: string): string {
  const group = ROLE_BY_AGENT[agentId];
  if (agentId === 'plot_planner') return '开写前综合大纲、人物动机、节奏与伏笔，形成章节蓝图；已有合格蓝图时复用。';
  if (agentId === 'prose_writer') return '根据章节蓝图写出完整正文，保持人物、叙述视角和文风连贯。';
  if (agentId === 'reviewer_editor') return '初稿完成后检查设定冲突、人物行为、情节推进和明显表达问题。';
  if (agentId === 'summarizer') return '按需总结选区或章节；定稿后整理章节摘要，草稿摘要不自动成为正式记忆。';
  if (agentId === 'setting_structurer') return '输入或讨论设定时整理结构化提案，待作者确认；可独立绑定本地小模型或 API 模型。';
  if (group === 'memory') return '定稿后整理事实与摘要，可独立绑定本地小模型，也可继续使用 API 模型。';
  if (group === 'conversation') return '作为独立对话入口按操作调用，不加入每章生成流程。';
  if (group === 'specialist') return '按需额外复核；普通综合审稿已覆盖设定与红线，未配置不阻断默认开写。';
  if (group === 'legacy') return '已有辅助能力与旧任务兼容实现，保留原模型绑定；默认精简流程不逐个调用。';
  if (group === 'revision') return '有明确修改意见时定向修订；关闭自动修订时，开写无需预先配置。';
  return '核心创作职责；已确认的蓝图可复用，正文完成后统一综合审稿。';
}
