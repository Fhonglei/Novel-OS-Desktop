import type { WorkspaceNavigation } from '@/services/workspaceCommandClient';
import type { WorkspaceStep } from './WorkspaceSteps';

export function workspaceResultTargets(step: WorkspaceStep): { label: string; target: WorkspaceNavigation }[] {
  if (step.job) return [{ label: step.job.status === 'awaiting_user' ? '打开任务人审' : '查看任务成果',
    target: { view: 'wizard', chapter_id: null, job_id: step.job.job_id } }];
  if (!['succeeded', 'started', 'unverified'].includes(step.status)) return [];
  const result = step.result?.data;
  if (!result) return [];
  const values = [result, result.document, ...(step.result?.affected_entities ?? [])];
  const targets = new Map<string, { label: string; target: WorkspaceNavigation }>();
  for (const value of values) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) continue;
    const row = value as Record<string, unknown>;
    const chapterId = row.chapter_id ?? (row.type === 'chapter' ? row.id : undefined);
    const documentId = row.document_id ?? (row.type === 'document' ? row.id : undefined);
    const assetId = row.asset_id ?? (row.type === 'asset' ? row.id : undefined);
    if (typeof chapterId === 'string') targets.set(`chapter:${chapterId}`, {
      label: '打开章节', target: { view: 'chapter', chapter_id: chapterId },
    });
    if (typeof documentId === 'string') targets.set(`document:${documentId}`, {
      label: '查看资料原文', target: { view: 'knowledge', chapter_id: null, document_id: documentId },
    });
    const assetType = row.asset_type ?? step.arguments.path?.asset_type;
    if (typeof assetId === 'string' && typeof assetType === 'string') targets.set(`asset:${assetId}`, {
      label: '打开设定成果', target: { view: 'bible', chapter_id: null, asset_id: assetId, asset_type: assetType },
    });
  }
  return [...targets.values()];
}
