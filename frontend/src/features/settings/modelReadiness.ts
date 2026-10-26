import type { ReadinessReport } from '@/types/models';

export const OPERATION_LABELS: Record<string, string> = {
  conversation: '对话', chapter_generate: '章节生成', chapter_review: '综合审稿',
  setting_structuring: '设定整理', memory_extract: '记忆提取与摘要',
  blueprint_generate: '大纲规划',
  style_diagnosis: '文风诊断', summary: '章节摘要', chapter_revise: '章节修订',
  selection_polish: '选段润色', chapter_continue: '章节续写',
};

export interface ReadinessIssueGroup {
  modelId: string | null;
  messages: string[];
  operations: string[];
  agents: string[];
}

/** 使用服务端的归属信息合并，不能从错误文案猜模型 ID。 */
export function groupReadinessIssues(report: ReadinessReport | null): ReadinessIssueGroup[] {
  const groups = new Map<string, ReadinessIssueGroup>();
  for (const [operation, status] of Object.entries(report?.operations ?? {})) {
    if (status.ready) continue;
    const details = status.issue_details?.length ? status.issue_details
      : (status.issues.length ? status.issues : ['用途尚未配置']).map(message => ({
        model_config_id: null, agent_id: '', message,
      }));
    for (const issue of details) {
      const key = issue.model_config_id ?? `unassigned:${issue.message}`;
      const group = groups.get(key) ?? { modelId: issue.model_config_id, messages: [], operations: [], agents: [] };
      if (!group.messages.includes(issue.message)) group.messages.push(issue.message);
      if (!group.operations.includes(operation)) group.operations.push(operation);
      if (issue.agent_id && !group.agents.includes(issue.agent_id)) group.agents.push(issue.agent_id);
      groups.set(key, group);
    }
  }
  return [...groups.values()];
}
